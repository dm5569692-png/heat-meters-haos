import calendar
import logging
import smtplib
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP

from store import MOSCOW, passport_number
from umeter import UMeter

LOG = logging.getLogger(__name__)


class Poller:
    def __init__(self, store, client=UMeter):
        self.store = store
        self.client = client
        self.known = {}
        self.deadlines = {}
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=8)

    def tick(self, force=False, refresh=False):
        if not self.lock.acquire(blocking=refresh):
            return False
        try:
            return self.poll_due(force, refresh)
        finally:
            self.lock.release()

    def poll_due(self, force, refresh):
        with self.store.open() as db:
            active = {c["id"]: c for c in self.store.controllers(db) if c["active"]}
            registry = db.execute("SELECT serial, active FROM meters").fetchall()
            wanted = {row["serial"] for row in registry if row["active"]}
            excluded = {row["serial"] for row in registry if not row["active"]}
            deleted = {row[0] for row in db.execute("SELECT serial FROM deleted_meters")}
        restore = deleted if refresh else set()
        excluded |= deleted - restore
        for key in set(self.deadlines) - set(active):
            self.deadlines.pop(key)
            self.known.pop(key, None)
        pending = {}
        now = time.monotonic()
        for key, controller in active.items():
            saved_revision, due = self.deadlines.get(key, (-1, 0))
            if saved_revision != controller["revision"]:
                self.known.pop(key, None)
            if not force and controller["interval"] == 0:
                continue
            if force or saved_revision != controller["revision"] or now >= due:
                previous = self.known[key].serials if key in self.known else ()
                pending[key] = self.pool.submit(self.client(controller).scan, wanted, previous, refresh,
                                                inactive=excluded)
        if not pending:
            return False
        fresh = {key: task.result() for key, task in pending.items()}
        with self.store.open() as db:
            db.execute("BEGIN IMMEDIATE")
            current = {c["id"]: c for c in self.store.controllers(db) if c["active"]}
            # Controller edits during the requests invalidate this batch.
            if current.keys() != active.keys() or any(
                c["revision"] != active[key]["revision"] for key, c in current.items()
            ):
                return False
            for key, observation in fresh.items():
                self.known[key] = observation
                self.deadlines[key] = (active[key]["revision"],
                                       max(now + active[key]["interval"] * 60, time.monotonic() + 1))
                synced = None if observation.failure else datetime.now(timezone.utc).isoformat()
                db.execute("UPDATE controllers SET status=?, last_sync=COALESCE(?, last_sync) WHERE id=?",
                           (observation.failure or "ОК", synced, key))
            self.update_meters(db, current, fresh, wanted, excluded, restore)
        return True

    def update_meters(self, db, current, fresh, wanted, excluded, restore):
        deleted = {row[0] for row in db.execute("SELECT serial FROM deleted_meters")}
        still_excluded = deleted - restore
        discovered = {
            serial for observation in fresh.values() if not observation.failure for serial in observation.serials
        } - wanted - excluded - still_excluded
        wanted = wanted | discovered
        owners = {}
        for key, observation in self.known.items():
            for serial in observation.serials & wanted:
                owners.setdefault(serial, []).append(key)
        for serial in sorted(discovered):
            candidates = owners[serial]
            controller_id = candidates[0] if len(candidates) == 1 else None
            db.execute(
                "INSERT INTO meters(serial, apartment, active, controller_id, passport_number) VALUES(?, '', 1, ?, ?) "
                "ON CONFLICT(serial) DO NOTHING", (serial, controller_id, passport_number(serial)))
        db.executemany("DELETE FROM deleted_meters WHERE serial=?", ((serial,) for serial in discovered & restore))
        complete = all(key in self.known and not self.known[key].failure for key in current)
        for row in db.execute("SELECT serial, controller_id, measured FROM meters WHERE active=1").fetchall():
            serial = row["serial"]
            if serial not in wanted:
                continue
            candidates = owners.get(serial, [])
            status = self.status_for(row, candidates, current, fresh, complete)
            if len(candidates) == 1 and status == "ОК":
                key = candidates[0]
                value, measured = fresh[key].readings[serial]
                if row["measured"] and datetime.fromisoformat(measured) < datetime.fromisoformat(row["measured"]):
                    status = "Контролер вернул более раннее показание"
                else:
                    db.execute(
                        "UPDATE meters SET controller_id=?, value=?, measured=?, status=? WHERE serial=?",
                        (key, value, measured, status, serial))
                    continue
            if status:
                db.execute("UPDATE meters SET status=? WHERE serial=?", (status, serial))

    def status_for(self, row, candidates, current, fresh, complete):
        serial, previous = row["serial"], row["controller_id"]
        if len(candidates) > 1:
            names = ", ".join(current[key]["name"] for key in candidates)
            return "Серийный номер найден на нескольких контролерах: " + names
        if len(candidates) == 1:
            key = candidates[0]
            if key not in fresh:
                return None
            observation = fresh[key]
            return observation.failure or observation.errors.get(serial) or "ОК"
        if previous in fresh and fresh[previous].failure:
            return fresh[previous].failure
        if complete:
            return "Счётчик не найден"
        if previous in fresh:
            return "Счётчик отсутствует в списке прежнего контролера"
        return None


class MailError(Exception):
    def __init__(self, message, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


def send_csv(settings, attachment, is_test=False):
    recipients = list(dict.fromkeys(settings["to"] + settings["cc"]))
    if not settings["smtp_host"] or not settings["sender"] or not settings["to"]:
        raise MailError("Задайте сервер SMTP, отправителя и хотя бы одного получателя")
    now = datetime.now(MOSCOW)
    message = EmailMessage(policy=SMTP)
    message["Subject"] = ("Тест — " if is_test else "") + "Показания счётчиков тепла"
    message["From"] = Address(display_name=settings["sender_name"], addr_spec=settings["sender"])
    message["To"] = ", ".join(settings["to"])
    if settings["cc"]:
        message["Cc"] = ", ".join(settings["cc"])
    message.set_content("Последние показания активных счётчиков в приложенном CSV.")
    message.add_attachment(attachment, maintype="text", subtype="csv",
                           filename=f"heat-meters-{now:%Y-%m-%d}.csv")

    host, port = settings["smtp_host"], settings["smtp_port"]
    security = settings["smtp_security"]
    tls = ssl.create_default_context()
    data_started = False
    connection = None
    try:
        if security == "tls":
            connection = smtplib.SMTP_SSL(host, port, timeout=15, context=tls)
        else:
            connection = smtplib.SMTP(host, port, timeout=15)
        connection.ehlo_or_helo_if_needed()
        if security == "starttls":
            connection.starttls(context=tls)
            connection.ehlo()
        if settings["smtp_user"]:
            connection.login(settings["smtp_user"], settings["smtp_password"])
        code, _ = connection.mail(settings["sender"])
        if code != 250:
            raise MailError(f"SMTP отклонил отправителя (код {code})")
        for address in recipients:
            code, _ = connection.rcpt(address)
            if code not in (250, 251):
                raise MailError(f"SMTP отклонил адрес получателя (код {code})")
        data_started = True
        code, _ = connection.data(message.as_bytes())
        if code != 250:
            raise MailError(f"SMTP отклонил письмо (код {code})")
    except smtplib.SMTPResponseException as exc:
        raise MailError(f"Ошибка SMTP (код {exc.smtp_code})") from None
    except (smtplib.SMTPException, OSError):
        raise MailError("SMTP не подтвердил приём письма" if data_started else
                        "Не удалось подключиться к SMTP или настроить соединение",
                        uncertain=data_started) from None
    finally:
        if connection:
            connection.close()


class MailSchedule:
    def __init__(self, store, send=send_csv):
        self.store = store
        self.send = send
        self.next_attempt = 0

    def tick(self, now=None):
        now = (now or datetime.now(MOSCOW)).astimezone(MOSCOW)
        settings = self.store.settings()
        if not settings["mail_enabled"] or time.monotonic() < self.next_attempt:
            return
        month = now.strftime("%Y-%m")
        day = min(settings["mail_day"], calendar.monthrange(now.year, now.month)[1])
        hour, minute = map(int, settings["mail_time"].split(":"))
        due = now.replace(day=day, hour=hour, minute=minute, second=0, microsecond=0)
        if now < due:
            return
        with self.store.open() as db:
            cursor = db.execute(
                "INSERT INTO deliveries VALUES (?, 'sending', ?) "
                "ON CONFLICT(month) DO UPDATE SET state='sending', detail=excluded.detail "
                "WHERE deliveries.state='failed'", (month, "Результат SMTP ещё не подтверждён"))
            if not cursor.rowcount:
                return
        try:
            self.send(settings, self.store.csv_bytes())
        except MailError as exc:
            state, detail = ("uncertain" if exc.uncertain else "failed"), str(exc)
            self.next_attempt = time.monotonic() + 900
        else:
            state, detail = "sent", "Письмо принято SMTP"
        with self.store.open() as db:
            db.execute("UPDATE deliveries SET state=?, detail=? WHERE month=?", (state, detail, month))


def background(job, interval):
    def loop():
        while True:
            try:
                job()
            except Exception:
                LOG.error("Фоновая операция завершилась внутренней ошибкой", exc_info=False)
            time.sleep(interval)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread
