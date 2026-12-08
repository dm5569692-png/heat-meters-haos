import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException
from http.cookies import CookieError, SimpleCookie
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from store import valid_serial


class PollError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass
class Observation:
    serials: set
    readings: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    failure: str = ""


class UMeter:
    def __init__(self, config, timeout=6):
        self.config = config
        self.timeout = timeout
        self.sid = ""
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, path, data=None):
        headers = {"Accept": "application/json"}
        if self.sid:
            headers["Cookie"] = "SID=" + self.sid
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = Request(self.config["url"] + path, data=data, headers=headers)
        try:
            return self.http.open(request, timeout=self.timeout)
        except HTTPError as exc:
            if path == "/login" and exc.code in (302, 303, 400, 401, 403):
                return exc
            exc.close()
            if exc.code in (301, 302, 303, 307, 308, 401, 403):
                message = ("Контролер отклонил сессию SID" if self.sid else
                           "Контролер требует входа. Укажите логин и пароль")
                raise PollError(message) from None
            raise PollError(f"Контролер вернул HTTP {exc.code}") from None
        except (URLError, OSError, HTTPException):
            raise PollError("Нет связи с контролером") from None

    def login(self):
        # uMeter expects the form fields login and pass.
        data = urlencode({"login": self.config["login"], "pass": self.config["password"]}).encode()
        with self.request("/login", data) as response:
            status = response.getcode()
            if status == 400:
                raise PollError("Контролер вернул HTTP 400 при входе. Проверьте, что логин и пароль заполнены")
            if status in (401, 403):
                raise PollError(f"Контролер отказал во входе (HTTP {status}). Проверьте логин и пароль")
            if response.headers.get("Location", "").split("?", 1)[0].rstrip("/").endswith("/login"):
                raise PollError("Контролер вернул страницу входа. Проверьте логин и пароль")
            cookies = SimpleCookie()
            try:
                for header in response.headers.get_all("Set-Cookie", []):
                    cookies.load(header)
            except CookieError:
                raise PollError("Контролер вернул некорректную cookie сессии") from None
            if "SID" not in cookies or not cookies["SID"].value:
                raise PollError("Контролер не выдал cookie SID при входе")
            self.sid = cookies["SID"].coded_value

    def get(self, path):
        try:
            with self.request(path) as response:
                body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise PollError("Слишком большой ответ контролера")
            value = json.loads(body, parse_float=Decimal, parse_int=Decimal)
        except (ValueError, UnicodeError, RecursionError):
            raise PollError("Некорректный JSON контролера") from None
        except (OSError, HTTPException):
            raise PollError("Нет связи с контролером") from None
        if not isinstance(value, dict):
            raise PollError("Неожиданный формат ответа контролера")
        return value

    def list_entries(self):
        response = self.get("/rest/mlist")
        entries = response.get("list")
        if not isinstance(entries, list):
            raise PollError("В ответе отсутствует список счётчиков")
        count = response.get("count")
        if isinstance(count, Decimal) and count.is_finite() and count > len(entries):
            offset = len(entries)
            while offset < count:
                page = self.get("/rest/mlist?" + urlencode({"from": offset, "count": 10, "sn": 1}))
                batch = page.get("list")
                if page.get("from") != offset or not isinstance(batch, list) or not batch or offset >= 10000:
                    raise PollError("Контролер вернул неполный список счётчиков")
                entries.extend(batch)
                offset += len(batch)
        return entries

    def connect(self):
        if self.config["password"]:
            self.login()

    def check_connection(self):
        self.connect()
        if not isinstance(self.get("/rest/mlist").get("list"), list):
            raise PollError("В ответе отсутствует список счётчиков")

    def scan(self, wanted, previous=None, refresh=False, *, inactive=None):
        try:
            self.connect()
            entries = self.list_entries()
        except PollError as exc:
            return Observation(set(previous or ()), failure=str(exc))
        selected = wanted
        if inactive is not None:
            selected = {serial_text(entry.get("sn")) for entry in entries if isinstance(entry, dict)} - inactive
        observed = self.observe(entries, selected)
        if refresh and observed.serials & wanted:
            self.refresh(entries, observed, wanted)
        return observed

    def refresh(self, entries, observed, wanted):
        waiting = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            serial = serial_text(entry.get("sn"))
            if serial not in wanted or observed.errors.get(serial) == "Серийный номер повторяется на контролере":
                continue
            baseline = observed.readings.pop(serial, ("", ""))[1]
            try:
                index = meter_index(entry)
                with self.request("/rest/meter-refresh?" + urlencode({"i": index})):
                    waiting[serial] = baseline
            except PollError as exc:
                observed.errors[serial] = str(exc)
        deadline = time.monotonic() + 16
        while waiting:
            try:
                latest = self.observe(self.list_entries(), set(waiting))
            except PollError as exc:
                observed.errors.update(dict.fromkeys(waiting, str(exc)))
                break
            for serial, reading in latest.readings.items():
                if reading[1] > waiting[serial]:
                    observed.errors.pop(serial, None)
                    observed.readings[serial] = reading
                    del waiting[serial]
            if waiting and time.monotonic() >= deadline:
                for serial in waiting:
                    observed.errors[serial] = latest.errors.get(serial, "Контролер ещё не вернул новое показание")
                break
            if waiting:
                time.sleep(2)

    def observe(self, entries, wanted):
        result = Observation(set())
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            serial = serial_text(entry.get("sn"))
            if not valid_serial(serial):
                continue
            if serial in result.serials and serial in wanted:
                result.readings.pop(serial, None)
                result.errors[serial] = "Серийный номер повторяется на контролере"
                continue
            result.serials.add(serial)
            if serial in wanted:
                try:
                    result.readings[serial] = self.reading(serial, entry)
                except PollError as exc:
                    result.errors[serial] = str(exc)
        return result

    def reading(self, serial, entry):
        index = meter_index(entry)
        value = as_decimal(entry.get("total"), "В списке отсутствует корректное значение total")
        if abs(value.adjusted()) > 100 or len(value.as_tuple().digits) > 200:
            raise PollError("Значение total вне поддерживаемого диапазона")
        state = self.get("/rest/mstate?" + urlencode({"i": index}))
        if serial_text(state.get("sn")) != serial:
            raise PollError("Не совпал серийный номер")
        try:
            measured = datetime.fromisoformat(state["rupdate"])
            if measured.utcoffset() is None:
                raise ValueError()
            measured = measured.astimezone(timezone.utc).isoformat()
        except (TypeError, KeyError, ValueError, OverflowError):
            raise PollError("Нет корректной даты значения") from None
        return format(value, "f"), measured


def meter_index(entry):
    index = as_decimal(entry.get("index"), "Некорректный index счётчика")
    if index < 0 or index > 100000 or index != index.to_integral_value():
        raise PollError("Некорректный index счётчика")
    return int(index)


def as_decimal(value, message):
    try:
        number = Decimal(value) if isinstance(value, str) else value
        if isinstance(number, Decimal) and number.is_finite():
            return number
    except ArithmeticError:
        pass
    raise PollError(message)


def serial_text(value):
    if isinstance(value, str):
        return value.strip()
    if (isinstance(value, Decimal) and value.is_finite() and 0 <= value <= 10**80
            and value == value.to_integral_value()):
        return str(int(value))
    return ""
