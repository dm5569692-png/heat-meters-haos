import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from email.errors import HeaderParseError
from email.headerregistry import Address
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import views
from services import MailError, MailSchedule, Poller, background, send_csv
from store import Store, passport_number, password_hash, valid_serial, verify_password
from umeter import PollError, UMeter

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger(__name__)
SESSION = "heat_meters_session"
FORM = "heat_meters_form"


class Invalid(ValueError):
    def __init__(self, message, field=None, status=400):
        super().__init__(message)
        self.field = field
        self.status = status


def require(condition, message, field=None):
    if not condition:
        raise Invalid(message, field)


def number(value, lower, upper, message, field=None):
    require(bool(re.fullmatch(r"[0-9]{1,8}", value)) and lower <= int(value) <= upper, message, field)
    return int(value)


def endpoint(value, external=False, require_https=True):
    try:
        parsed = urlsplit(value)
        paths = ("", "/", "/meters", "/meters/") if external else ("", "/")
        require(parsed.scheme in ("http", "https") and bool(parsed.hostname)
                and "@" not in parsed.netloc and not re.search(r"[\s\\]", value)
                and parsed.path in paths and not parsed.query and not parsed.fragment
                and parsed.port != 0, "Укажите полный URL без пути")
        if external and require_https and parsed.scheme == "http":
            try:
                address = ipaddress.ip_address(parsed.hostname)
            except ValueError:
                raise Invalid("Для публичного входа требуется HTTPS", "external_url") from None
            require(address.is_private and not address.is_unspecified, "Для публичного входа требуется HTTPS",
                    "external_url")
        host = parsed.hostname.lower()
        if ":" in host:
            host = f"[{host}]"
        default_port = 443 if parsed.scheme == "https" else 80
        suffix = f":{parsed.port}" if parsed.port and parsed.port != default_port else ""
        return f"{parsed.scheme}://{host}{suffix}"
    except Invalid:
        raise
    except ValueError:
        raise Invalid("Укажите корректный URL", "external_url" if external else "url") from None


def emails(raw):
    result = []
    for candidate in re.split(r"[\n,;]+", raw):
        candidate = candidate.strip()
        if candidate:
            try:
                address = Address(addr_spec=candidate)
                require(candidate.isascii() and address.domain and address.username,
                        "Укажите корректные адреса электронной почты")
            except (ValueError, HeaderParseError):
                raise Invalid("Укажите корректные адреса электронной почты") from None
            result.append(address.addr_spec)
    return list(dict.fromkeys(result))


class State:
    def __init__(self, store, sender=send_csv, poller=None):
        self.store = store
        self.sender = sender
        self.secret = secrets.token_bytes(32)
        self.attempts = []
        self.attempt_lock = threading.Lock()
        self.mail_lock = threading.Lock()
        self.poller = poller or Poller(store)
        self.refresh_lock = threading.Lock()
        self.refresh_status = {"state": "idle", "message": ""}

    def start_refresh(self):
        if not self.refresh_lock.acquire(blocking=False):
            return False
        self.refresh_status = {"state": "running", "message": "Контролеры считывают показания…"}
        threading.Thread(target=self.refresh, daemon=True).start()
        return True

    def refresh(self):
        try:
            if self.poller.tick(force=True, refresh=True):
                rows = self.store.meters(active_only=True)
                ok = sum(row["status"] == "ОК" for row in rows)
                if not rows:
                    message = "Контролеры не вернули счётчики"
                elif ok == len(rows):
                    message = "Показания обновлены"
                elif ok:
                    message = f"Показания обновлены частично ({ok}/{len(rows)})"
                else:
                    message = "Показания не обновились. Проверьте статусы счётчиков"
                self.refresh_status = {"state": "done", "message": message}
            else:
                self.refresh_status = {"state": "error",
                                       "message": "Опрос пропущен. Проверьте активность и настройки контролеров"}
        except Exception:
            LOG.error("Внутренняя ошибка при ручном опросе")
            self.refresh_status = {"state": "error", "message": "Не удалось выполнить опрос"}
        finally:
            self.refresh_lock.release()

    def allow_login(self, login):
        now = time.monotonic()
        with self.attempt_lock:
            self.attempts = [(when, name) for when, name in self.attempts if now - when < 60]
            if len(self.attempts) >= 24 or sum(name == login for _, name in self.attempts) >= 6:
                return False
            self.attempts.append((now, login))
            return True


class Server(ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self, address, state, ingress_peer=None):
        self.state = state
        self.ingress_peer = ingress_peer
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(12)
        super().setup()

    def log_message(self, *_):
        return

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        self.state = self.server.state
        self.store = self.state.store
        self.settings = self.store.settings()
        self.ingress = self.server.ingress_peer is not None
        self.json_mode = self.headers.get("Accept") == "application/json"
        self.role = ""
        self.out_cookies = []
        try:
            self.cookies = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            self.cookies = SimpleCookie()
        self.session = self.cookie(SESSION)
        if self.ingress:
            if self.client_address[0] != self.server.ingress_peer:
                return self.error(403, "Этот порт предназначен для Home Assistant Ingress")
            self.role = "admin"
        else:
            authority = urlsplit(self.settings["external_url"]).netloc
            if not self.settings["external"]:
                return self.error(403, "Включите внешний доступ в настройках «Счётчиков тепла» через Home Assistant")
            if self.settings["external_check_host"] and authority != self.headers.get("Host", "").lower():
                return self.error(403, "Адрес запроса отличается от «Внешнего URL». Проверьте адрес и порт")
            self.role = self.store.session(self.session)

        try:
            parts = urlsplit(self.path)
            route = parts.path.strip("/")
            if self.command == "POST":
                form = self.form()
                supplied = form.get("csrf", "")
                require(bool(re.fullmatch(r"[0-9a-f]{64}", supplied)) and
                        hmac.compare_digest(supplied, self.csrf(create=False)),
                        "Форма устарела. Обновите страницу")
                return self.post(route, form)
            if parts.path == "/meters/":
                query = f"?{parts.query}" if parts.query else ""
                return self.redirect("../meters" + query)
            return self.get(route, parts.query)
        except Invalid as exc:
            return self.error(exc.status, str(exc), exc.field)
        except sqlite3.IntegrityError:
            return self.error(409, "Запись с таким серийным номером или URL уже существует")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception:
            LOG.error("Внутренняя ошибка при обработке запроса")
            return self.error(500, "Внутренняя ошибка. Проверьте журнал дополнения")

    def get(self, route, raw_query):
        if route in {"style.css", "ui.js"}:
            content_type = "text/css" if route == "style.css" else "text/javascript"
            return self.respond(200, (ROOT / route).read_bytes(), content_type)
        if not self.role:
            if self.json_mode:
                return self.error(401, "Сеанс завершён. Откройте страницу входа")
            if route == "login":
                return self.page(views.login(self.csrf()))
            return self.redirect("login")
        if route in {"", "meters", "login"}:
            query = parse_qs(raw_query, max_num_fields=12)
            search, order = query.get("q", [""])[0][:80], query.get("sort", ["apartment"])[0]
            return self.page(views.meters(self.store.meters(search, order), search, order,
                                          self.role == "admin", self.csrf()), "meters")
        if route == "export.csv":
            return self.respond(200, self.store.csv_bytes(), "text/csv; charset=utf-8",
                                {"Content-Disposition": 'attachment; filename="heat-meters.csv"'})
        if route == "refresh-status":
            return self.json_response(200, self.state.refresh_status)
        if route in {"controllers", "settings"}:
            if self.role != "admin":
                return self.error(403, "Эта страница доступна администратору")
            if route == "settings":
                return self.configuration()
            with self.store.open() as db:
                records = self.store.controllers(db)
            return self.page(views.controllers(records, self.csrf()), route)
        return self.error(404, "Страница не найдена")

    def post(self, route, form):
        if route == "login" and not self.ingress and not self.role:
            return self.login(form)
        if route == "logout" and not self.ingress and self.role:
            self.store.logout(self.session)
            self.set_cookie(SESSION, "", 0)
            return self.redirect("login")
        if route == "refresh-meters" and self.role in {"admin", "user"}:
            self.state.start_refresh()
            return self.json_response(202, self.state.refresh_status) if self.json_mode else self.redirect("meters")
        if self.role != "admin":
            return self.error(403, "Это действие доступно администратору")
        if route == "check-controller":
            try:
                return self.json_response(200, {"message": self.check_controller(form)})
            except PollError as exc:
                return self.error(422, str(exc))
        if route == "save-meter":
            self.save_meter(form)
            return self.redirect("meters")
        if route == "delete-meter":
            self.delete_meter(form.get("serial", ""))
            return self.redirect("meters")
        if route == "save-controller":
            self.save_controller(form)
            return self.redirect("controllers")
        if route == "delete-controller":
            self.delete_controller(form.get("id", ""))
            return self.redirect("controllers")
        if route == "save-settings":
            self.save_settings(form)
            new_settings = self.store.settings()
            if not self.ingress and (not new_settings["external"] or not self.store.session(self.session)):
                if self.json_mode:
                    return self.json_response(200, {"message": "Настройки сохранены. Войдите по актуальному адресу"})
                return self.page('<h1>Настройки сохранены</h1><p>Откройте приложение через Home Assistant '
                                 'или войдите по обновлённому адресу.</p>')
            return self.redirect("settings")
        if route == "test-mail":
            if not self.state.mail_lock.acquire(blocking=False):
                return self.error(409, "Тестовое письмо уже отправляется")
            try:
                self.state.sender(self.store.settings(), self.store.csv_bytes(), is_test=True)
                message = "Тестовое письмо принято SMTP"
            except MailError as exc:
                if self.json_mode:
                    return self.error(422, str(exc))
                message = str(exc)
            finally:
                self.state.mail_lock.release()
            if self.json_mode:
                return self.json_response(200, {"message": message})
            return self.configuration(message)
        return self.error(404, "Действие не найдено")

    def login(self, form):
        username = form.get("login", "")
        role = username if username in {"admin", "user"} else ""
        if not self.state.allow_login(role):
            return self.page(views.login(self.csrf(), "Слишком много попыток. Повторите через минуту"), code=429)
        stored = self.settings.get(role + "_hash", "")
        password = form.get("password", "")
        valid = len(password) <= 256 and verify_password(password, stored)
        if not (role and stored and valid):
            return self.page(views.login(self.csrf(), "Неверный логин или пароль"), code=401)
        token = self.store.new_session(role, stored)
        if not token:
            return self.page(views.login(self.csrf(), "Настройки изменились. Повторите вход"), code=401)
        self.set_cookie(SESSION, token, 28800)
        return self.redirect("meters")

    def save_meter(self, form):
        serial, apartment = (form.get(key, "").strip() for key in ("serial", "apartment"))
        previous = form.get("previous", "")
        require(valid_serial(serial), "Введите серийный номер до 80 символов", "serial")
        require((bool(previous) or bool(apartment)) and len(apartment) <= 80 and apartment.isprintable(),
                "Введите номер квартиры до 80 символов", "apartment")
        active = int("active" in form)
        with self.store.open() as db:
            db.execute("BEGIN IMMEDIATE")
            duplicate = serial != previous and db.execute("SELECT 1 FROM meters WHERE serial=?", (serial,)).fetchone()
            if duplicate:
                raise Invalid("Счётчик с таким серийным номером уже есть", "serial", status=409)
            if not previous:
                db.execute("INSERT INTO meters(serial,apartment,active,passport_number) VALUES(?,?,?,?)",
                           (serial, apartment, active, passport_number(serial)))
            elif previous == serial:
                updated = db.execute("UPDATE meters SET apartment=?, active=? WHERE serial=?",
                                     (apartment, active, serial))
                require(updated.rowcount, "Счётчик не найден")
            else:
                updated = db.execute(
                    "UPDATE meters SET serial=?, passport_number=?, apartment=?, active=?, controller_id=NULL,"
                    "value=NULL, measured=NULL, status='Ожидает опроса' WHERE serial=?",
                    (serial, passport_number(serial), apartment, active, previous))
                require(updated.rowcount, "Счётчик не найден")
            db.execute("DELETE FROM deleted_meters WHERE serial=?", (serial,))

    def delete_meter(self, serial):
        with self.store.open() as db:
            deleted = db.execute("DELETE FROM meters WHERE serial=?", (serial,))
            require(deleted.rowcount, "Счётчик не найден")
            db.execute("INSERT INTO deleted_meters(serial) VALUES(?) ON CONFLICT(serial) DO NOTHING", (serial,))

    def check_controller(self, form):
        target = endpoint(form.get("url", "").strip())
        login = form.get("login", "").strip()
        password = form.get("password", "")
        require(len(login) <= 256 and len(password) <= 256, "Слишком длинные учётные данные")
        if "clear_password" in form:
            password = ""
        elif not password and form.get("id"):
            with self.store.open() as db:
                previous = db.execute("SELECT url,password FROM controllers WHERE id=?", (form["id"],)).fetchone()
            if previous and previous["password"]:
                require(previous["url"] == target, "Введите пароль для нового адреса контролера")
                password = previous["password"]
        UMeter({"url": target, "login": login, "password": password}).check_connection()
        return ("Авторизация прошла. Контролер вернул список счётчиков" if password else
                "Контролер вернул список счётчиков без авторизации")

    def save_controller(self, form):
        name, login = (form.get(key, "").strip() for key in ("name", "login"))
        target = endpoint(form.get("url", "").strip())
        require(0 < len(name) <= 120 and name.isprintable(), "Введите наименование контролера")
        interval = number(form.get("interval", ""), 0, 525600,
                          "Введите целое число от 0 до 525600 минут", "interval")
        password = form.get("password", "")
        require(len(login) <= 256 and len(password) <= 256, "Слишком длинные учётные данные")
        active = int("active" in form)
        with self.store.open() as db:
            if form.get("id"):
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT password FROM controllers WHERE id=?", (form["id"],)).fetchone()
                require(row is not None, "Контролер не найден")
                password = "" if "clear_password" in form else password or row["password"]
                db.execute("UPDATE controllers SET name=?, url=?, login=?, password=?, active=?, interval=?,"
                           "last_sync=CASE WHEN url=? THEN last_sync ELSE NULL END,"
                           "revision=revision+1, status='Ожидает опроса' WHERE id=?",
                           (name, target, login, password, active, interval, target, form["id"]))
            else:
                db.execute("INSERT INTO controllers(name,url,login,password,active,interval) VALUES(?,?,?,?,?,?)",
                           (name, target, login, password, active, interval))

    def delete_controller(self, controller_id):
        with self.store.open() as db:
            deleted = db.execute("DELETE FROM controllers WHERE id=?", (controller_id,))
            require(deleted.rowcount, "Контролер не найден")
            db.execute("UPDATE meters SET controller_id=NULL, status='Контролер удалён' WHERE controller_id=?",
                       (controller_id,))

    def save_settings(self, form):
        host = form.get("smtp_host", "").strip()
        require(not re.search(r"[\s/:\\]", host) and len(host) <= 253, "Введите имя или IPv4-адрес SMTP")
        security = form.get("smtp_security")
        require(security in {"starttls", "tls", "none"}, "Выберите режим шифрования SMTP")
        sender = emails(form.get("sender", ""))
        require(len(sender) <= 1, "Введите один адрес отправителя")
        clock = form.get("mail_time", "")
        require(bool(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)), "Укажите время в формате ЧЧ:ММ")
        address = form.get("external_url", "").strip()
        external = "external" in form
        smtp_user = form.get("smtp_user", "").strip()
        require(security != "none" or not smtp_user, "Для SMTP с логином выберите TLS или STARTTLS")
        changes = {
            "smtp_host": host, "smtp_port": number(form.get("smtp_port", ""), 1, 65535, "Некорректный порт SMTP", "smtp_port"),
            "smtp_security": security, "smtp_user": smtp_user, "sender": sender[0] if sender else "",
            "to": emails(form.get("to", "")), "cc": emails(form.get("cc", "")),
            "mail_enabled": "mail_enabled" in form, "mail_time": clock,
            "mail_day": number(form.get("mail_day", ""), 1, 31, "Укажите день месяца от 1 до 31", "mail_day"),
            "external": external,
        }
        if "sender_name" in form:
            name = form["sender_name"].strip()
            require(len(name) <= 120 and name.isprintable(),
                    "Введите имя отправителя до 120 символов в одну строку", "sender_name")
            changes["sender_name"] = name
        for key in ("external_check_host", "external_require_https"):
            if key in form:
                require(form[key] in ("0", "1"), "Некорректное значение проверки внешнего доступа", key)
                changes[key] = form[key] == "1"
        require(not changes["mail_enabled"] or (host and sender and changes["to"]),
                "Для расписания заполните SMTP, отправителя и получателей")
        new_hashes = {}
        for role in ("admin", "user"):
            password = form.get(role + "_password", "")
            if password:
                require(8 <= len(password) <= 256, "Задайте пароль длиной от 8 до 256 символов", role + "_password")
                new_hashes[role + "_hash"] = password_hash(password)
        with self.store.open() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.store.settings(db)
            updated = current | changes | new_hashes
            updated["external_url"] = (
                endpoint(address, external=True, require_https=updated["external_require_https"]) if address else ""
            )
            smtp_password = form.get("smtp_password", "")
            if smtp_password or "clear_smtp_password" in form:
                updated["smtp_password"] = "" if "clear_smtp_password" in form else smtp_password
            require(not external or all(updated[key] for key in ("external_url", "admin_hash", "user_hash")),
                    "Задайте внешний URL и оба пароля", "external_url" if not updated["external_url"] else None)
            db.execute("INSERT INTO settings VALUES (1,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                       (json.dumps(updated, ensure_ascii=False),))
            if not external or current["external_url"] != updated["external_url"]:
                db.execute("DELETE FROM sessions")
            for key in new_hashes:
                db.execute("DELETE FROM sessions WHERE role=?", (key.removesuffix("_hash"),))

    def form(self):
        require(self.headers.get_content_type() == "application/x-www-form-urlencoded",
                "Неподдерживаемый тип формы")
        length = number(self.headers.get("Content-Length", ""), 1, 65536, "Некорректный размер формы")
        try:
            fields = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True, max_num_fields=40)
        except ValueError:
            raise Invalid("Некорректная форма") from None
        return {key: values[-1] for key, values in fields.items()}

    def cookie(self, name):
        item = self.cookies.get(name)
        return item.value if item else ""

    def set_cookie(self, name, value, age=None):
        secure = "; Secure" if self.settings["external_url"].startswith("https:") else ""
        lifetime = f"; Max-Age={age}" if age is not None else ""
        self.out_cookies.append(f"{name}={value}; Path=/; HttpOnly; SameSite=Strict{secure}{lifetime}")

    def csrf(self, create=True):
        if self.ingress:
            return hmac.digest(self.state.secret, b"ingress", "sha256").hex()
        seed = self.session or self.cookie(FORM)
        if not seed and create:
            seed = secrets.token_urlsafe(32)
            self.set_cookie(FORM, seed, 900)
            self.cookies[FORM] = seed
        return hmac.digest(self.state.secret, seed.encode(), "sha256").hex() if seed else ""

    def configuration(self, notice=""):
        with self.store.open() as db:
            delivery = db.execute("SELECT * FROM deliveries ORDER BY month DESC LIMIT 1").fetchone()
        return self.page(views.settings(self.store.settings(), delivery, self.csrf(), notice), "settings")

    def page(self, body, selected="", code=200):
        logout = self.csrf() if self.role and not self.ingress else ""
        return self.respond(code, views.page(body, selected, self.role, logout).encode(), "text/html; charset=utf-8")

    def error(self, code, message, field=None):
        if self.json_mode:
            return self.json_response(code, {"message": message, "field": field})
        return self.page(views.error(code, message), code=code)

    def redirect(self, destination):
        if self.json_mode:
            return self.json_response(200, {"location": destination})
        return self.respond(303, b"", "text/plain", {"Location": destination})

    def json_response(self, code, value):
        return self.respond(code, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def respond(self, code, body, content_type, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        ancestors = "'self'" if self.ingress else "'none'"
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; "
                         f"frame-ancestors {ancestors}; object-src 'none'; form-action 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        for value in self.out_cookies:
            self.send_header("Set-Cookie", value)
        self.end_headers()
        self.wfile.write(body)


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    store = Store(Path(os.environ.get("HEAT_METERS_DATA", "/data")) / "heat_meters.sqlite3")
    state = State(store)
    ingress = Server(("0.0.0.0", 8099), state, "172.30.32.2")
    external = Server(("0.0.0.0", 8080), state)
    background(state.poller.tick, 2)
    background(MailSchedule(store).tick, 15)
    threading.Thread(target=ingress.serve_forever, daemon=True).start()
    LOG.info("Счётчики тепла запущены. Ingress: 8099, отдельный вход: 8080")
    external.serve_forever()


if __name__ == "__main__":
    main()
