import csv
import hashlib
import io
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    MOSCOW = ZoneInfo("Europe/Moscow")
except ZoneInfoNotFoundError:
    MOSCOW = timezone(timedelta(hours=3), "МСК")

COLUMNS = (
    "Серийный номер счётчика", "Номер квартиры", "Признак активности",
    "Контролер", "Значение, Гкал", "Дата значения", "Состояние обновления",
)
DEFAULTS = {
    "smtp_host": "", "smtp_port": 587, "smtp_security": "starttls",
    "smtp_user": "", "smtp_password": "", "sender": "", "sender_name": "", "to": [], "cc": [],
    "mail_enabled": False, "mail_day": 1, "mail_time": "08:00",
    "external": False, "external_url": "", "admin_hash": "", "user_hash": "",
    "external_check_host": True, "external_require_https": True,
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS meters (
    serial TEXT PRIMARY KEY, apartment TEXT NOT NULL, active INTEGER NOT NULL,
    controller_id INTEGER, value TEXT, measured TEXT, status TEXT NOT NULL DEFAULT 'Ожидает опроса'
);
CREATE TABLE IF NOT EXISTS deleted_meters (serial TEXT PRIMARY KEY NOT NULL);
CREATE TABLE IF NOT EXISTS controllers (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL UNIQUE,
    login TEXT NOT NULL, password TEXT NOT NULL, active INTEGER NOT NULL,
    interval INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'Ожидает опроса',
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deliveries (month TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, role TEXT NOT NULL, expires INTEGER NOT NULL);
"""


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.execute("ALTER TABLE meters ADD COLUMN passport_number TEXT NOT NULL DEFAULT ''")
                db.execute("ALTER TABLE controllers ADD COLUMN last_sync TEXT")
                serials = db.execute("SELECT serial FROM meters").fetchall()
                db.executemany("UPDATE meters SET passport_number=? WHERE serial=?",
                               ((passport_number(row[0]), row[0]) for row in serials))
                db.execute("PRAGMA user_version = 1")

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def settings(self, db=None):
        if db is None:
            with self.open() as connection:
                return self.settings(connection)
        row = db.execute("SELECT body FROM settings WHERE id=1").fetchone()
        return DEFAULTS | (json.loads(row[0]) if row else {})

    def controllers(self, db):
        return [dict(row) for row in db.execute("SELECT * FROM controllers ORDER BY id")]

    def meters(self, search="", order="apartment", active_only=False):
        with self.open() as db:
            rows = db.execute(
                "SELECT m.*, c.name AS controller FROM meters m "
                "LEFT JOIN controllers c ON m.controller_id=c.id").fetchall()
        rows = [r for r in rows if (not active_only or r["active"])
                and search.casefold() in r["serial"].casefold()]
        if order == "serial":
            return sorted(rows, key=lambda r: natural_key(r["serial"]))
        return sorted(rows, key=lambda r: (natural_key(r["apartment"]), natural_key(r["serial"])))

    def csv_bytes(self):
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow(COLUMNS[:2] + COLUMNS[3:])
        for row in self.meters(active_only=True):
            serial, apartment, _, controller, value, measured, status = display_row(row)
            writer.writerow((csv_text(serial), csv_text(apartment), csv_text(controller),
                             value, measured, csv_text(status)))
        return output.getvalue().encode("utf-8-sig")

    def session(self, token):
        if not token or len(token) != 43:
            return ""
        with self.open() as db:
            row = db.execute("SELECT role FROM sessions WHERE key=? AND expires>?",
                             (token_key(token), int(time.time()))).fetchone()
        return row["role"] if row else ""

    def new_session(self, role, expected_hash):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.settings(db)
            if not current["external"] or current[role + "_hash"] != expected_hash:
                return ""
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (token_key(token), role, now + 28800))
        return token

    def logout(self, token):
        with self.open() as db:
            db.execute("DELETE FROM sessions WHERE key=?", (token_key(token),))


def natural_key(value):
    return tuple((0, int(part)) if part.isascii() and part.isdigit() else (1, part.casefold())
                 for part in re.split(r"([0-9]+)", value))


def valid_serial(serial):
    return bool(re.fullmatch(r"[\w.-]{1,80}", serial))


def passport_number(serial):
    return serial[:2] + "-" + serial[2:] if re.fullmatch(r"[0-9]{8}", serial) else serial


def display_time(value):
    return datetime.fromisoformat(value).astimezone(MOSCOW).strftime("%d.%m.%Y %H:%M:%S") if value else ""


def display_row(row):
    return (
        row["serial"], row["apartment"], "Да" if row["active"] else "Нет",
        row["controller"] or "", row["value"] or "", display_time(row["measured"]), row["status"],
    )


def csv_text(value):
    # Protect spreadsheet consumers from treating stored text as a formula.
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def token_key(token):
    return hashlib.sha256(token.encode()).hexdigest()


def password_hash(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return salt.hex() + ":" + digest.hex()


def verify_password(password, encoded):
    salt, expected = (encoded or "00" * 16 + ":" + "00" * 64).split(":")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return secrets.compare_digest(actual.hex(), expected)
