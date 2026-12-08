from html import escape

from store import COLUMNS, display_row, display_time


def e(value):
    return escape(str(value), quote=True)


def hidden(name, value):
    return f'<input type="hidden" name="{name}" value="{e(value)}">'


def form(action, csrf, content, css="", live=False):
    status = '<p class="form-status" role="status" hidden></p>' if live else ""
    marker = " data-live" if live else ""
    return f'<form class="{css}" method="post" action="{action}"{marker}>{hidden("csrf", csrf)}{content}{status}</form>'


def field(label, name, value="", kind="text", attrs="", hint=""):
    help_text = f"<small>{e(hint)}</small>" if hint else ""
    return f'<label>{e(label)}<input name="{name}" type="{kind}" value="{e(value)}" {attrs}>{help_text}</label>'


def toggle(label, name, active):
    return (f'<label class="toggle"><input name="{name}" type="checkbox" value="1"'
            f'{" checked" if active else ""}>{e(label)}</label>')


def password_field(label, name, configured):
    attrs = 'autocomplete="new-password"'
    if configured:
        attrs += ' placeholder="***"'
    hint = "Пароль задан. Введите новый для замены" if configured else ""
    return field(label, name, kind="password", attrs=attrs, hint=hint)


def select(label, name, options, selected):
    choices = "".join(f'<option value="{key}"{" selected" if key == selected else ""}>'
                      f'{e(value)}</option>' for key, value in options)
    return f'<label>{e(label)}<select name="{name}">{choices}</select></label>'


def button(label="Сохранить", css=""):
    return f'<button class="{css}">{e(label)}</button>'


def panel(title, body):
    return f'<section class="card"><h2>{e(title)}</h2>{body}</section>'


def editor(id_, title, body):
    return (f'<details id="{id_}" class="editor"><summary class="button secondary">{e(title)}</summary>'
            f'<div class="card">{body}</div></details>')


def delete_control(action, csrf, identity, question, note):
    key, value = identity
    content = hidden(key, value) + f"<strong>{e(question)}</strong><p>{e(note)}</p>"
    content += button("Подтвердить удаление", "danger")
    return (f'<details class="inline deletion"><summary>Удалить</summary>'
            f'{form(action, csrf, content, live=True)}</details>')


def table(columns, rows, empty):
    if not rows:
        return f'<p class="empty">{e(empty)}</p>'
    headers = "".join(f'<th scope="col">{e(title)}</th>' for title in columns)
    return ('<div class="table-wrap" tabindex="0"><table><thead><tr>' + headers +
            '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>')


def row_html(cells, controls=""):
    return "<tr>" + "".join(f"<td>{e(value) if value != '' else '—'}</td>" for value in cells) + controls + "</tr>"


def page(body, selected, role, logout_csrf):
    tabs = [("meters", "Счётчики")] if role else []
    if role == "admin":
        tabs.extend((("controllers", "Контролеры"), ("settings", "Настройки")))
    links = "".join(f'<a href="{key}"{" aria-current=page" if key == selected else ""}>{label}</a>'
                    for key, label in tabs)
    nav = f'<nav aria-label="Разделы">{links}</nav>' if links else ""
    logout = form("logout", logout_csrf, button("Выйти", "light")) if logout_csrf else ""
    return ('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Счётчики тепла</title><link rel="stylesheet" href="style.css">'
            '<script defer src="ui.js"></script></head><body><header><div class="header-inner">'
            f'<strong>Счётчики тепла</strong>{nav}{logout}</div></header>'
            f'<main>{body}</main></body></html>')


def error(code, message):
    return f'<h1>Ошибка {code}</h1><p class="notice">{e(message)}</p><a href="meters">К счётчикам</a>'


def login(csrf, message=""):
    notice = f'<p class="notice" role="alert">{e(message)}</p>' if message else ""
    inputs = field("Логин", "login", attrs="required autocomplete=username maxlength=32")
    inputs += field("Пароль", "password", kind="password", attrs="required autocomplete=current-password maxlength=256")
    return f'<section class="card login"><h1>Вход</h1>{notice}{form("login", csrf, inputs + button("Войти"), "stack")}</section>'


def meter_form(csrf, row=None):
    serial, apartment, active = (row["serial"], row["apartment"], row["active"]) if row else ("", "", True)
    inputs = hidden("previous", serial)
    inputs += field("Серийный номер счётчика", "serial", serial, attrs="required maxlength=80")
    inputs += field("Паспортный номер", "passport_number", row["passport_number"] if row else "",
                    attrs="readonly", hint="Заполняется по серийному номеру")
    inputs += field("Номер квартиры", "apartment", apartment, attrs="maxlength=80" if row else "required maxlength=80")
    inputs += toggle("Активен", "active", active)
    return form("save-meter", csrf, inputs + button(), "fields", live=True)


def meters(records, search, order, admin, csrf):
    sort = select("Сортировка", "sort", (("apartment", "По квартире"), ("serial", "По серийному номеру")), order)
    query = field("Серийный номер", "q", search, "search", 'maxlength=80 placeholder="Поиск по номеру"')
    filters = f'<form class="filters" action="meters" method="get">{sort}{query}{button("Найти", "secondary")}</form>'
    actions = form("refresh-meters", csrf, button("Обновить данные"), "refresh", live=True)
    actions += '<a class="button secondary" href="export.csv">Скачать CSV</a>'
    data = []
    for row in records:
        cells = display_row(row)
        status = cells[-1]
        style = {"ОК": "ok", "Ожидает опроса": "neutral"}.get(status, "issue")
        cells = (*cells[:2], "Активен" if row["active"] else "Отключён", *cells[3:])
        controls = f'<td><span class="badge {style}">{e(status)}</span></td>'
        if admin:
            remove = delete_control("delete-meter", csrf, ("serial", row["serial"]),
                                    f'Удалить счётчик {row["serial"]}?',
                                    "Показания будут удалены. Чтобы снова опрашивать счётчик, добавьте его вручную.")
            controls += (f'<td><details class="inline"><summary>Изменить</summary>'
                         f'{meter_form(csrf, row)}</details>{remove}</td>')
        data.append(row_html(cells[:-1], controls))
    add = editor("add-meter", "Добавить счётчик", meter_form(csrf)) if admin else ""
    columns = COLUMNS + (("Действия",) if admin else ())
    empty = "По запросу ничего не найдено" if search else "В реестре пока нет счётчиков"
    return f'<h1>Счётчики</h1><div class="toolbar">{filters}<div class="actions">{actions}</div></div>{add}{table(columns, data, empty)}'


def controller_form(csrf, row=None):
    current = row or {"id": "", "name": "", "url": "", "login": "", "active": True, "interval": 60}
    inputs = hidden("id", current["id"])
    inputs += field("Наименование", "name", current["name"], attrs="required maxlength=120")
    inputs += field("IP-адрес с портом", "url", current["url"], "url", "required placeholder=http://192.168.10.200")
    inputs += field("Логин", "login", current["login"])
    has_password = row and row["password"]
    inputs += password_field("Пароль", "password", has_password)
    if has_password:
        inputs += toggle("Очистить пароль", "clear_password", False)
    inputs += toggle("Опрос активен", "active", current["active"])
    inputs += field("Интервал, мин", "interval", current["interval"], "number", "required min=1 max=525600")
    actions = ('<div class="actions form-actions">' + button() +
               '<button class="secondary" formaction="check-controller" formnovalidate>'
               'Проверить авторизацию</button></div>')
    return form("save-controller", csrf, inputs + actions, "fields", live=True)


def controllers(records, csrf):
    data = []
    for controller in records:
        cells = (controller["name"], controller["url"], controller["login"],
                 "***" if controller["password"] else "", "Да" if controller["active"] else "Нет",
                 controller["interval"], display_time(controller["last_sync"]), controller["status"])
        remove = delete_control("delete-controller", csrf, ("id", controller["id"]),
                                f'Удалить контролер «{controller["name"]}»?',
                                "Опрос этого контролера прекратится. Счётчики и их последние показания сохранятся.")
        controls = (f'<td><details class="inline"><summary>Изменить</summary>'
                    f'{controller_form(csrf, controller)}</details>{remove}</td>')
        data.append(row_html(cells, controls))
    columns = ("Наименование", "IP-адрес с портом", "Логин", "Пароль", "Опрос активен",
               "Интервал, мин", "Последняя синхронизация (МСК)", "Состояние", "Действия")
    add = editor("add-controller", "Добавить контролер", controller_form(csrf))
    return f'<h1>Контролеры</h1>{add}{table(columns, data, "Добавьте контролер uMeter")}'


def settings(config, delivery, csrf, message=""):
    smtp = field("Сервер", "smtp_host", config["smtp_host"])
    smtp += field("Порт", "smtp_port", config["smtp_port"], "number", "required min=1 max=65535")
    smtp += select("Шифрование", "smtp_security",
                   (("starttls", "STARTTLS"), ("tls", "TLS"), ("none", "Внутренний SMTP без TLS")),
                   config["smtp_security"])
    smtp += field("Логин", "smtp_user", config["smtp_user"])
    smtp += password_field("Пароль SMTP", "smtp_password", config["smtp_password"])
    smtp += field("Адрес отправителя", "sender", config["sender"], "email")
    smtp += field("Имя отправителя", "sender_name", config["sender_name"],
                  attrs='maxlength="120" placeholder="Счётчики тепла"')
    for label, key in (("Получатели (To)", "to"), ("Копия (CC)", "cc")):
        smtp += (f'<label>{label}<textarea name="{key}" rows="2" placeholder="По адресу на строку">'
                 f'{e(chr(10).join(config[key]))}</textarea></label>')
    if config["smtp_password"]:
        smtp += toggle("Очистить пароль SMTP", "clear_smtp_password", False)
    schedule = toggle("Рассылка активна", "mail_enabled", config["mail_enabled"])
    schedule += field("День месяца", "mail_day", config["mail_day"], "number", "required min=1 max=31")
    schedule += field("Время (МСК)", "mail_time", config["mail_time"], "time", "required")
    latest = f'<p class="muted">{e(delivery["month"])} · {e(delivery["detail"])}</p>' if delivery else ""

    external = toggle("Включить внешний доступ", "external", config["external"])
    external += field("Внешний URL", "external_url", config["external_url"], "url",
                      'placeholder="http://192.168.10.100:8080"',
                      "Укажите адрес и порт входа. Приложение добавит путь /meters.")
    for label, key in (
        ("Проверять адрес и порт запроса", "external_check_host"),
        ("Требовать HTTPS для публичного URL", "external_require_https"),
    ):
        external += hidden(key, "0") + toggle(label, key, config[key])
    for role in ("admin", "user"):
        external += password_field(f"Пароль {role}", role + "_password", config[role + "_hash"])
    links = ('<p class="muted external-help">Кабинет открывается по пути <code>/meters</code>. '
             'Для прямого входа назначьте порт хоста для <code>8080/tcp</code> в настройках сети дополнения. '
             'Например, <code>http://192.168.10.100:8080/meters</code>. '
             'При входе через HTTPS-прокси укажите его внешний адрес с портом, если он отличается от 443.</p>')
    if config["external_url"]:
        address = e(config["external_url"].rstrip("/") + "/meters")
        links += (f'<p class="external-address"><strong>Адрес кабинета</strong> <a href="{address}" '
                  f'target="_blank" rel="noopener">{address}</a></p>'
                  f'<div class="actions"><a class="button secondary" href="{address}" target="_blank" rel="noopener">'
                  f'Открыть кабинет</a><button type="button" class="secondary" data-copy="{address}">Скопировать ссылку</button></div>')

    notice = f'<p class="notice" role="status">{e(message)}</p>' if message else ""
    test = ('<div class="actions"><button class="secondary" formaction="test-mail" formnovalidate>'
            'Тестовая отправка</button></div>')
    content = panel("SMTP", f'<div class="fields">{smtp}</div>{test}')
    content += panel("Расписание отправки", f'<div class="fields">{schedule}</div>{latest}')
    content += panel("Внешний доступ", f'<div class="fields">{external}</div>{links}')
    return f'<h1>Настройки</h1>{notice}{form("save-settings", csrf, content + button(), "settings-form", live=True)}'
