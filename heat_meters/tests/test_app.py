import csv
import http.client
import io
import json
import re
import socketserver
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import datetime
from email import policy
from email.parser import BytesParser
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode

from examples.mock_umeter import MockServer
from services import MailSchedule, Poller, send_csv
from store import COLUMNS, MOSCOW, SCHEMA, Store
from umeter import UMeter
from web import Server, State


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .03}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class Browser:
    def __init__(self, server):
        self.port = server.server_address[1]
        self.cookies = {}
        self.csrf = ""

    def request(self, path, values=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        incoming = {"Cookie": "; ".join(f"{key}={value}" for key, value in self.cookies.items())}
        body = None
        if values is not None:
            body = urlencode({"csrf": self.csrf} | values).encode()
            incoming["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            connection.request("GET" if values is None else "POST", path, body, incoming | (headers or {}))
            response = connection.getresponse()
            contents = response.read()
            for name, value in response.getheaders():
                if name.lower() == "set-cookie":
                    for key, morsel in SimpleCookie(value).items():
                        self.cookies[key] = morsel.value
            match = re.search(rb'name="csrf" value="([a-f0-9]+)"', contents)
            if match:
                self.csrf = match[1].decode()
            return response.status, contents
        finally:
            connection.close()


class CaptureSMTP(socketserver.StreamRequestHandler):
    def send(self, value):
        self.wfile.write(value + b"\r\n")

    def handle(self):
        envelope_sender = b""
        recipients = []
        self.send(b"220 localhost mock")
        while raw := self.rfile.readline():
            line = raw.rstrip(b"\r\n")
            command, _, value = line.partition(b" ")
            command = command.upper()
            if command in {b"EHLO", b"HELO"}:
                self.send(b"250 OK")
            elif command == b"MAIL":
                envelope_sender = value
                self.send(b"250 OK")
            elif command == b"RCPT":
                recipients.append(value)
                self.send(b"250 OK")
            elif command == b"DATA":
                self.send(b"354 go ahead")
                lines = []
                while (line := self.rfile.readline()) not in {b".\r\n", b""}:
                    lines.append(line[1:] if line.startswith(b"..") else line)
                self.server.received.append((envelope_sender, recipients, b"".join(lines)))
                self.send(b"250 accepted")
            else:
                self.send(b"500 unsupported")


class AppTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "heat.sqlite3")

    def add_controller(self, server, name, password=""):
        with self.store.open() as db:
            db.execute("INSERT INTO controllers(name,url,login,password,active,interval) VALUES (?,?,?,?,1,60)",
                       (name, f"http://127.0.0.1:{server.server_port}", "admin", password))

    def add_meter(self, serial="25123456", apartment="24", active=1):
        with self.store.open() as db:
            db.execute("INSERT INTO meters(serial,apartment,active) VALUES (?,?,?)", (serial, apartment, active))

    def poller(self):
        poller = Poller(self.store)
        self.addCleanup(poller.pool.shutdown)
        return poller

    def test_api_precision_index_and_failure(self):
        self.add_meter()
        self.add_meter("00007", "25", 0)
        with serving(MockServer(("127.0.0.1", 0))) as controller:
            controller.password = "fixture"
            self.add_controller(controller, "УС 1", "fixture")
            poller = self.poller()
            poller.tick()
            rows = list(csv.reader(io.StringIO(self.store.csv_bytes().decode("utf-8-sig")), delimiter=";"))
            self.assertEqual(list(COLUMNS[:2] + COLUMNS[3:]), rows[0])
            self.assertEqual(["25123456", "24", "УС 1", "0.624634566", "08.12.2026 13:08:24", "ОК"], rows[1])
            self.assertEqual(2, len(rows))
            self.assertFalse(poller.tick())
            controller.index = 4
            poller.tick(force=True)
            self.assertEqual("ОК", self.store.meters()[0]["status"])
            with self.store.open() as db:
                before_failure = self.store.controllers(db)[0]["last_sync"]
            self.assertIsNotNone(before_failure)
            controller.fail = True
            poller.tick(force=True)
            meter = self.store.meters()[0]
            self.assertEqual("0.624634566", meter["value"])
            self.assertEqual("2026-12-08T10:08:24+00:00", meter["measured"])
            self.assertIn("503", meter["status"])
            with self.store.open() as db:
                self.assertEqual(before_failure, self.store.controllers(db)[0]["last_sync"])

    def test_existing_database_migration_preserves_data(self):
        old_path = self.store.path.with_name("old.sqlite3")
        connection = sqlite3.connect(old_path)
        try:
            with connection:
                connection.executescript(SCHEMA)
                connection.execute(
                    "INSERT INTO meters(serial,apartment,active,value,measured,status) VALUES "
                    "('25123456','42',1,'0.625','2026-12-08T10:08:24+00:00','ОК'),('00007','43',0,NULL,NULL,'Ожидает опроса')")
                connection.execute(
                    "INSERT INTO controllers(name,url,login,password,active,interval) VALUES "
                    "('УС 1','http://192.168.10.200','admin','fixture',1,5)")
                connection.execute("INSERT INTO settings VALUES (1,?)",
                                   (json.dumps({"mail_day": 24, "external_url": "http://192.168.10.100:8080"}),))
                connection.execute("INSERT INTO deliveries VALUES ('2026-12','sent','Тест')")
        finally:
            connection.close()
        upgraded = Store(old_path)
        meter, short = upgraded.meters()
        self.assertEqual(("25-123456", "42", "0.625"), (meter["passport_number"], meter["apartment"], meter["value"]))
        self.assertEqual("00007", short["passport_number"])
        self.assertEqual(24, upgraded.settings()["mail_day"])
        self.assertEqual("http://192.168.10.100:8080", upgraded.settings()["external_url"])
        with Store(old_path).open() as db:
            self.assertEqual("fixture", upgraded.controllers(db)[0]["password"])
            self.assertIsNone(upgraded.controllers(db)[0]["last_sync"])
            self.assertEqual("sent", db.execute("SELECT state FROM deliveries").fetchone()[0])

    def test_passport_and_duplicate_validation(self):
        headers = {"Accept": "application/json"}
        with serving(Server(("127.0.0.1", 0), State(self.store), "127.0.0.1")) as ingress:
            browser = Browser(ingress)
            self.assertEqual(200, browser.request("/meters")[0])
            fields = {"serial": "25123456", "apartment": "24", "active": "1", "passport_number": "forged"}
            self.assertEqual(200, browser.request("/save-meter", fields, headers)[0])
            self.assertEqual("25-123456", self.store.meters()[0]["passport_number"])
            code, data = browser.request("/save-meter", fields | {"apartment": "25"}, headers)
            self.assertEqual(409, code)
            self.assertEqual("serial", json.loads(data)["field"])
            self.assertEqual("24", self.store.meters()[0]["apartment"])
            changed = fields | {"serial": "01123456", "previous": "25123456"}
            self.assertEqual(200, browser.request("/save-meter", changed, headers)[0])
            self.assertEqual("01-123456", self.store.meters()[0]["passport_number"])
            self.assertEqual(200, browser.request("/save-meter", changed | {"previous": "01123456"}, headers)[0])
            self.add_meter("00007", "25", 0)
            self.assertEqual(409, browser.request("/save-meter", changed | {"serial": "00007",
                                                                           "previous": "01123456"}, headers)[0])
            self.assertNotIn(b"01-123456", self.store.csv_bytes())

    def test_api_rejected_password_reports_login_failure(self):
        with serving(MockServer(("127.0.0.1", 0))) as controller:
            controller.password = "fixture"
            config = {"url": f"http://127.0.0.1:{controller.server_port}", "login": "admin",
                      "password": "wrong"}
            result = UMeter(config).scan({"25123456"})
            self.assertIn("Проверьте логин и пароль", result.failure)
            self.assertFalse(result.readings)

    def test_zero_interval_skips_scheduled_poll_but_allows_manual_refresh(self):
        state = State(self.store, poller=self.poller())
        self.add_meter()
        with serving(MockServer(("127.0.0.1", 0))) as controller, serving(
            Server(("127.0.0.1", 0), state, "127.0.0.1")
        ) as ingress:
            browser = Browser(ingress)
            self.assertEqual(200, browser.request("/controllers")[0])
            fields = {"name": "УС 1", "url": f"http://127.0.0.1:{controller.server_port}",
                      "active": "1", "interval": "0"}
            self.assertEqual(303, browser.request("/save-controller", fields)[0])
            _, page = browser.request("/controllers")
            self.assertIn("0 · Вручную".encode(), page)
            self.assertFalse(state.poller.tick())
            self.assertIsNone(self.store.meters()[0]["value"])

            headers = {"Accept": "application/json"}
            self.assertEqual(202, browser.request("/refresh-meters", {}, headers)[0])
            for _ in range(60):
                _, data = browser.request("/refresh-status", headers=headers)
                result = json.loads(data)
                if result["state"] != "running":
                    break
                time.sleep(.025)
            self.assertEqual("done", result["state"])
            self.assertEqual(1, controller.refreshes)
            self.assertEqual("0.624634566", self.store.meters()[0]["value"])
            self.assertFalse(state.poller.tick())

    def test_user_manual_refresh_and_controller_diagnostic(self):
        self.add_meter()
        state = State(self.store, poller=self.poller())
        json_headers = {"Accept": "application/json"}
        with serving(MockServer(("127.0.0.1", 0))) as controller, serving(
            Server(("127.0.0.1", 0), state)
        ) as external, serving(
            Server(("127.0.0.1", 0), state, "127.0.0.1")
        ) as ingress:
            controller.password = "fixture"
            self.add_controller(controller, "УС 1", "fixture")
            browser = Browser(ingress)
            code, page = browser.request("/controllers")
            self.assertEqual(200, code)
            self.assertIn(b'placeholder="***"', page)
            self.assertNotIn(b"fixture", page)
            values = {"id": "1", "url": f"http://127.0.0.1:{controller.server_port}", "login": "admin"}
            code, data = browser.request("/check-controller", values, json_headers)
            self.assertEqual(200, code)
            self.assertIn("Авторизация прошла", json.loads(data)["message"])
            self.assertEqual(0, controller.refreshes)
            self.assertEqual(422, browser.request("/check-controller", values | {"password": "bad"}, json_headers)[0])
            self.assertEqual(200, browser.request("/settings")[0])
            self.assertEqual(303, browser.request("/save-settings", {
                "external": "1", "external_url": f"http://127.0.0.1:{external.server_port}",
                "admin_password": "admin-fixture", "user_password": "user-fixture",
                "smtp_security": "starttls", "smtp_port": "587", "mail_day": "1", "mail_time": "08:00",
            })[0])
            user = Browser(external)
            self.assertEqual(401, user.request("/refresh-status", headers=json_headers)[0])
            self.assertEqual(200, user.request("/login")[0])
            self.assertEqual(403, user.request("/refresh-meters", {}, json_headers)[0])
            self.assertEqual(303, user.request("/login", {"login": "user", "password": "user-fixture"})[0])
            code, page = user.request("/meters")
            self.assertEqual(200, code)
            self.assertIn(b'action="refresh-meters"', page)
            self.assertNotIn(b'action="save-meter"', page)
            self.assertEqual(202, user.request("/refresh-meters", {}, json_headers)[0])
            for _ in range(40):
                code, data = user.request("/refresh-status", headers=json_headers)
                self.assertEqual(200, code)
                if json.loads(data)["state"] != "running":
                    break
                time.sleep(.025)
            self.assertEqual("done", json.loads(data)["state"])
            self.assertEqual("Показания обновлены", json.loads(data)["message"])
            self.assertEqual(1, controller.refreshes)
            self.assertEqual("2026-12-08T10:09:24+00:00", self.store.meters()[0]["measured"])

    def test_discovers_new_meter_and_preserves_assigned_apartment(self):
        state = State(self.store, poller=self.poller())
        with serving(MockServer(("127.0.0.1", 0))) as controller, serving(
            Server(("127.0.0.1", 0), state, "127.0.0.1")
        ) as ingress:
            self.add_controller(controller, "УС 1")
            self.assertTrue(state.poller.tick())
            meter, = self.store.meters()
            self.assertEqual("25123456", meter["serial"])
            self.assertEqual("25-123456", meter["passport_number"])
            self.assertEqual("", meter["apartment"])
            self.assertEqual(1, meter["active"])
            self.assertEqual("УС 1", meter["controller"])
            self.assertEqual("0.624634566", meter["value"])
            self.assertEqual("ОК", meter["status"])

            browser = Browser(ingress)
            self.assertEqual(200, browser.request("/meters")[0])
            fields = {"previous": meter["serial"], "serial": meter["serial"], "apartment": "", "active": "1"}
            self.assertEqual(303, browser.request("/save-meter", fields)[0])
            fields["apartment"] = "51"
            self.assertEqual(303, browser.request("/save-meter", fields)[0])
            self.assertTrue(state.poller.tick(force=True))
            meter, = self.store.meters()
            self.assertEqual("51", meter["apartment"])

            fields.pop("active")
            self.assertEqual(303, browser.request("/save-meter", fields)[0])
            self.assertTrue(state.poller.tick(force=True))
            meter, = self.store.meters()
            self.assertEqual(("51", 0), (meter["apartment"], meter["active"]))

    def test_discovers_only_one_meter_when_reported_by_two_controllers(self):
        with serving(MockServer(("127.0.0.1", 0))) as first, serving(MockServer(("127.0.0.1", 0))) as second:
            self.add_controller(first, "УС 1")
            self.add_controller(second, "УС 2")
            self.assertTrue(self.poller().tick())
            meter, = self.store.meters()
            self.assertEqual("", meter["apartment"])
            self.assertIsNone(meter["controller"])
            self.assertIsNone(meter["value"])
            self.assertIn("УС 1, УС 2", meter["status"])

    def test_manual_refresh_rediscovers_deleted_meter_in_empty_registry(self):
        state = State(self.store, poller=self.poller())
        with serving(MockServer(("127.0.0.1", 0))) as controller, serving(
            Server(("127.0.0.1", 0), state, "127.0.0.1")
        ) as ingress:
            self.add_controller(controller, "УС 1")
            self.assertTrue(state.poller.tick())
            serial = self.store.meters()[0]["serial"]
            browser = Browser(ingress)
            code, page = browser.request("/meters")
            self.assertEqual(200, code)
            self.assertIn(b'action="delete-meter"', page)
            self.assertEqual(400, browser.request("/delete-meter", {"serial": serial, "csrf": "bad"})[0])
            self.assertEqual(303, browser.request("/delete-meter", {"serial": serial})[0])
            self.assertEqual([], self.store.meters())
            self.assertNotIn(serial.encode(), self.store.csv_bytes())

            restarted = Poller(Store(self.store.path))
            self.addCleanup(restarted.pool.shutdown)
            self.assertTrue(restarted.tick())
            self.assertEqual([], self.store.meters())
            code, page = browser.request("/meters")
            self.assertEqual(200, code)
            self.assertIn(b'id="meter-results"', page)
            self.assertIn(b'class="empty"', page)
            json_headers = {"Accept": "application/json"}
            self.assertEqual(202, browser.request("/refresh-meters", {}, json_headers)[0])
            for _ in range(60):
                _, data = browser.request("/refresh-status", headers=json_headers)
                result = json.loads(data)
                if result["state"] != "running":
                    break
                time.sleep(.025)
            self.assertEqual("done", result["state"])
            rediscovered, = self.store.meters()
            self.assertEqual("", rediscovered["apartment"])
            self.assertEqual("0.624634566", rediscovered["value"])
            self.assertEqual(303, browser.request("/delete-meter", {"serial": serial})[0])
            fields = {"serial": serial, "apartment": "51", "active": "1"}
            self.assertEqual(303, browser.request("/save-meter", fields)[0])
            self.assertTrue(restarted.tick(force=True))
            meter, = self.store.meters()
            self.assertEqual(("51", "0.624634566"), (meter["apartment"], meter["value"]))

    def test_deleting_controller_preserves_last_reading(self):
        state = State(self.store, poller=self.poller())
        with serving(MockServer(("127.0.0.1", 0))) as controller, serving(
            Server(("127.0.0.1", 0), state, "127.0.0.1")
        ) as ingress:
            self.add_controller(controller, "УС 1", "fixture")
            controller.password = "fixture"
            self.assertTrue(state.poller.tick())
            before, = self.store.meters()
            browser = Browser(ingress)
            code, page = browser.request("/controllers")
            self.assertEqual(200, code)
            self.assertIn(b'action="delete-controller"', page)
            table_header = page.split(b"<thead>", 1)[1].split(b"</thead>", 1)[0]
            self.assertNotIn("Логин".encode(), table_header)
            self.assertNotIn("Пароль".encode(), table_header)
            self.assertIn(b'name="login"', page)
            self.assertIn(b'name="password"', page)
            self.assertEqual(303, browser.request("/delete-controller", {"id": before["controller_id"]})[0])
            with self.store.open() as db:
                self.assertEqual([], self.store.controllers(db))
            self.assertFalse(state.poller.tick(force=True))
            after, = self.store.meters()
            self.assertEqual(before["value"], after["value"])
            self.assertEqual(before["measured"], after["measured"])
            self.assertIsNone(after["controller_id"])
            self.assertEqual("Контролер удалён", after["status"])

    def test_multiple_controllers_and_duplicate(self):
        self.add_meter()
        self.add_meter("00007", "25")
        with serving(MockServer(("127.0.0.1", 0))) as first, serving(MockServer(("127.0.0.1", 0))) as second:
            self.add_controller(first, "УС 1")
            self.add_controller(second, "УС 2")
            second.fail = True
            poller = self.poller()
            poller.tick()
            serial, unknown = self.store.meters()
            self.assertEqual("ОК", serial["status"])
            self.assertEqual("Ожидает опроса", unknown["status"])
            second.fail = False
            poller.tick(force=True)
            serial, unknown = self.store.meters()
            self.assertIn("УС 2", serial["status"])
            self.assertEqual("0.624634566", serial["value"])
            self.assertEqual("Счётчик не найден", unknown["status"])

    def test_ingress_settings_external_roles_and_export(self):
        captured = []
        state = State(self.store, lambda *args, **kw: captured.append((args, kw)))
        with serving(Server(("127.0.0.1", 0), state)) as external, serving(
            Server(("127.0.0.1", 0), state, "127.0.0.1")
        ) as ingress:
            admin = Browser(ingress)
            user = Browser(external)
            external_url = f"http://127.0.0.1:{external.server_port}"
            self.assertEqual(403, user.request("/login")[0])
            self.assertEqual(200, admin.request("/settings")[0])
            settings = {"external": "1", "external_url": external_url + "/meters", "admin_password": "admin-fixture",
                        "user_password": "user-fixture", "smtp_security": "starttls", "smtp_port": "587",
                        "mail_time": "08:00", "mail_day": "31", "to": "to@example.com", "cc": "cc@example.com"}
            self.assertEqual(303, admin.request("/save-settings", settings)[0])
            self.assertEqual(external_url, self.store.settings()["external_url"])
            code, html = admin.request("/settings")
            self.assertEqual(200, code)
            self.assertEqual(2, html.count(b'placeholder="***"'))
            self.assertNotIn(b"user-fixture", html)
            self.assertIn(f'href="{external_url}/meters"'.encode(), html)
            self.assertIn(f'data-copy="{external_url}/meters"'.encode(), html)
            code, data = admin.request("/save-settings", settings | {"mail_day": "40"},
                                       {"Accept": "application/json"})
            self.assertEqual(400, code)
            self.assertIn("день месяца", json.loads(data)["message"])
            self.assertEqual(31, self.store.settings()["mail_day"])
            self.assertEqual(400, admin.request("/save-meter", {"csrf": "bad"})[0])
            self.assertEqual(303, admin.request("/save-meter", {"serial": "00001", "apartment": "24", "active": "1"})[0])
            self.assertEqual(303, admin.request("/save-meter", {"previous": "00001", "serial": "00001",
                                                               "apartment": "34", "active": "1"})[0])
            self.add_meter("00002", "28")
            self.add_meter("00003", "29", 0)
            self.assertEqual(303, user.request("/export.csv")[0])
            self.assertEqual(303, user.request("/meters")[0])
            self.assertEqual(303, user.request("/meters/")[0])
            self.assertEqual(403, user.request("/meters", headers={"Host": "invalid.example.ru"})[0])
            self.assertEqual(200, user.request("/login")[0])
            self.assertEqual(401, user.request("/login", {"login": "user", "password": "improper"})[0])
            self.assertEqual(303, user.request("/login", {"login": "user", "password": "user-fixture"})[0])
            code, page = user.request("/meters?q=00001")
            self.assertEqual(200, code)
            self.assertIn(b"00001", page)
            self.assertNotIn(b"00002", page)
            self.assertNotIn(b"save-meter", page)
            self.assertNotIn(b"delete-meter", page)
            self.assertNotIn(b"<nav ", page)
            self.assertIn(b'action="logout"', page)
            self.assertEqual(403, user.request("/settings")[0])
            self.assertEqual(403, user.request("/controllers")[0])
            self.assertEqual(403, user.request("/save-meter", {"serial": "88", "apartment": "1"})[0])
            self.assertEqual(403, user.request("/delete-meter", {"serial": "00001"})[0])
            self.assertEqual(403, user.request("/delete-controller", {"id": "1"})[0])
            code, export = user.request("/export.csv?q=00001")
            self.assertEqual(200, code)
            self.assertIn(b"00001;34", export)
            self.assertIn(b"00002;28", export)
            self.assertNotIn(b"00003", export)
            self.assertEqual(200, admin.request("/test-mail", {})[0])
            self.assertEqual(export, captured[0][0][1])
            self.assertTrue(captured[0][1]["is_test"])
            external_admin = Browser(external)
            self.assertEqual(200, external_admin.request("/login")[0])
            self.assertEqual(303, external_admin.request("/login", {"login": "admin", "password": "admin-fixture"})[0])
            code, page = external_admin.request("/settings")
            self.assertEqual(200, code)
            self.assertIn(b"<nav ", page)
            self.assertNotIn(b"admin-fixture", page)
            self.assertEqual(303, admin.request("/save-settings", settings | {"admin_password": "",
                                                                              "user_password": "new-user-password"})[0])
            self.assertEqual(303, user.request("/export.csv")[0])
            self.assertEqual(200, external_admin.request("/controllers")[0])

    def test_external_host_and_https_checks_are_independent(self):
        state = State(self.store)
        with serving(Server(("127.0.0.1", 0), state)) as external, serving(
            Server(("127.0.0.1", 0), state, "127.0.0.1")
        ) as ingress:
            admin = Browser(ingress)
            visitor = Browser(external)
            code, page = admin.request("/settings")
            self.assertEqual(200, code)
            for key in ("external_check_host", "external_require_https"):
                self.assertIn(f'name="{key}" type="checkbox" value="1" checked'.encode(), page)
            alternate = {"Host": "another.example.net:9010"}
            public = {"Host": "meters.example.net:2144"}
            settings = {
                "external": "1", "external_url": f"http://127.0.0.1:{external.server_port}",
                "admin_password": "admin-fixture", "user_password": "user-fixture",
                "smtp_security": "starttls", "smtp_port": "587", "mail_day": "1", "mail_time": "08:00",
            }
            self.assertEqual(303, admin.request("/save-settings", settings)[0])
            self.assertEqual(403, visitor.request("/login", headers=alternate)[0])
            settings.update({"admin_password": "", "user_password": "", "external_check_host": "0"})
            self.assertEqual(303, admin.request("/save-settings", settings)[0])
            self.assertEqual(303, visitor.request("/meters", headers=alternate)[0])
            self.assertEqual(200, visitor.request("/login", headers=alternate)[0])
            self.assertEqual(303, visitor.request("/login", {"login": "user", "password": "user-fixture"}, alternate)[0])
            self.assertEqual(200, visitor.request("/meters", headers=alternate)[0])

            settings["external_url"] = "http://meters.example.net:2144"
            self.assertEqual(400, admin.request("/save-settings", settings)[0])
            settings.update({"external_check_host": "1", "external_require_https": "0"})
            self.assertEqual(303, admin.request("/save-settings", settings)[0])
            self.assertEqual(settings["external_url"], self.store.settings()["external_url"])
            self.assertEqual(403, visitor.request("/login", headers=alternate)[0])
            self.assertEqual(200, visitor.request("/login", headers=public)[0])
            self.assertEqual(303, visitor.request("/login", {"login": "user", "password": "user-fixture"}, public)[0])
            self.assertEqual(200, visitor.request("/meters", headers=public)[0])

    def test_ingress_checks_actual_peer(self):
        with serving(Server(("127.0.0.1", 0), State(self.store), "172.30.32.2")) as ingress:
            self.assertEqual(403, Browser(ingress).request("/settings", headers={"X-Forwarded-For": "172.30.32.2"})[0])

    def test_sender_name_is_optional_and_stored_separately(self):
        with serving(Server(("127.0.0.1", 0), State(self.store), "127.0.0.1")) as ingress:
            browser = Browser(ingress)
            code, page = browser.request("/settings")
            self.assertEqual(200, code)
            self.assertIn(b'name="sender_name"', page)
            settings = {
                "sender": "sender@example.com", "sender_name": "Счётчики тепла",
                "smtp_security": "starttls", "smtp_port": "587", "mail_day": "1", "mail_time": "08:00",
            }
            self.assertEqual(303, browser.request("/save-settings", settings)[0])
            self.assertEqual(("sender@example.com", "Счётчики тепла"),
                             (self.store.settings()["sender"], self.store.settings()["sender_name"]))
            self.assertEqual(400, browser.request("/save-settings", settings | {"sender_name": "Имя\nСтрока"})[0])
            self.assertEqual("Счётчики тепла", self.store.settings()["sender_name"])
            self.assertEqual(303, browser.request("/save-settings", settings | {"sender_name": ""})[0])
            self.assertEqual("", self.store.settings()["sender_name"])

    def test_real_smtp_envelope_attachment_and_restart_deduplication(self):
        self.add_meter()
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), CaptureSMTP)
        server.received = []
        with serving(server):
            settings = self.store.settings() | {
                "smtp_host": "127.0.0.1", "smtp_port": server.server_address[1], "smtp_security": "none",
                "sender": "sender@example.com", "sender_name": "Счётчики тепла",
                "to": ["to@example.com"], "cc": ["cc@example.com"],
                "mail_enabled": True, "mail_day": 31, "mail_time": "08:00",
            }
            with self.store.open() as db:
                db.execute("INSERT INTO settings VALUES (1,?)", (json.dumps(settings),))
            date = datetime(2026, 2, 28, 8, 0, tzinfo=MOSCOW)
            scheduler = MailSchedule(self.store)
            scheduler.tick(date.replace(hour=7))
            self.assertFalse(server.received)
            scheduler.tick(date)
            MailSchedule(Store(self.store.path)).tick(date)
            self.assertEqual(1, len(server.received))
            envelope, recipients, data = server.received[0]
            self.assertEqual(b"FROM:<sender@example.com>", envelope[:5].upper() + envelope[5:])
            self.assertEqual([b"TO:<to@example.com>", b"TO:<cc@example.com>"], [r[:3].upper() + r[3:] for r in recipients])
            message = BytesParser(policy=policy.default).parsebytes(data)
            self.assertEqual("Счётчики тепла", message["From"].addresses[0].display_name)
            self.assertEqual("sender@example.com", message["From"].addresses[0].addr_spec)
            self.assertEqual("cc@example.com", message["Cc"])
            self.assertEqual(self.store.csv_bytes(), next(message.iter_attachments()).get_payload(decode=True))
            send_csv(settings, self.store.csv_bytes(), is_test=True)
            self.assertEqual(2, len(server.received))
            test_message = BytesParser(policy=policy.default).parsebytes(server.received[1][2])
            self.assertEqual("Счётчики тепла", test_message["From"].addresses[0].display_name)


if __name__ == "__main__":
    unittest.main()
