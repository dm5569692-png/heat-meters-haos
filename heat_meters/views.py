from html import escape

from store import COLUMNS, display_row, display_time


ICONS = {
    "meters": '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    "controllers": '<rect x="3" y="3" width="18" height="7" rx="1"/><rect x="3" y="14" width="18" height="7" rx="1"/><path d="M7 6.5h.01M7 17.5h.01M11 6.5h6M11 17.5h6"/>',
    "settings": '<path d="m10 3-.7 2.4-2 .9L5 5.2 3.2 8.3l1.7 1.8v2.3L3.2 14l1.8 3.1 2.3-.6 2 1.1L10 20h4l.7-2.4 2-1.1 2.3.6 1.8-3.1-1.7-1.6v-2.3l1.7-1.8L19 5.2l-2.3 1.1-2-.9L14 3z"/><circle cx="12" cy="11.5" r="3"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>',
    "refresh": '<path d="M20 6v5h-5M4 18v-5h5"/><path d="M4.6 9a8 8 0 0 1 13.2-3.3L20 11M4 13l2.2 5.3A8 8 0 0 0 19.4 15"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
    "edit": '<path d="m14 5 5 5M5 15l-1 5 5-1L20 8l-4-4z"/>',
    "delete": '<path d="M4 7h16M9 7V4h6v3m-9 0 1 13h10l1-13M10 10v6m4-6v6"/>',
    "close": '<path d="m6 6 12 12M6 18 18 6"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m4 7 8 6 8-6"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "check": '<path d="m4 12 5 5 11-11"/>',
}


def icon(name):
    return ('<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            f'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>')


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
    return (f'<label><span class="field-label">{e(label)}</span>'
            f'<input name="{name}" type="{kind}" value="{e(value)}" {attrs}>{help_text}</label>')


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
    return f'<label><span class="field-label">{e(label)}</span><select name="{name}">{choices}</select></label>'


def button(label="Сохранить", css="", glyph=None):
    return f'<button class="{css}">{icon(glyph) if glyph else ""}{e(label)}</button>'


def panel(title, body, glyph, css=""):
    return (f'<section class="card settings-panel {css}"><h2>{icon(glyph)}{e(title)}</h2>'
            f'<div class="panel-body">{body}</div></section>')


def open_dialog(dialog_id, label, glyph, compact=False):
    css = "row-button " + glyph if compact else "button"
    text = "" if compact else e(label)
    return (f'<button type="button" class="{css}" data-dialog="{e(dialog_id)}" '
            f'aria-label="{e(label)}" title="{e(label)}">{icon(glyph)}{text}</button>')


def dialog(dialog_id, title, body, css=""):
    return (f'<dialog id="{e(dialog_id)}" class="modal {css}" aria-labelledby="{e(dialog_id)}-title">'
            f'<div class="modal-header"><h2 id="{e(dialog_id)}-title">{e(title)}</h2>'
            f'<button type="button" class="row-button" data-close-dialog aria-label="Закрыть">{icon("close")}</button>'
            f'</div><div class="modal-body">{body}</div></dialog>')


def delete_dialog(dialog_id, action, csrf, identity, question, note):
    key, value = identity
    content = (hidden(key, value) + f'<p class="delete-note">{e(note)}</p>'
               '<div class="actions confirm-actions"><button type="button" class="secondary" '
               'data-close-dialog autofocus>Отмена</button>' + button("Удалить", "danger", "delete") + "</div>")
    return dialog(dialog_id, question, form(action, csrf, content, live=True), "confirmation")


def row_actions(edit, remove, edit_form, delete_form):
    return (f'<td class="action-cell"><div class="row-actions">{open_dialog(edit, "Изменить", "edit", True)}'
            f'{open_dialog(remove, "Удалить", "delete", True)}</div>{edit_form}{delete_form}</td>')


def activity_cell(active):
    label = "Активен" if active else "Отключён"
    state = "on" if active else "off"
    return f'<td><span class="activity {state}">{label}</span></td>'


def status_cell(status):
    tone = {"ОК": "ok", "Ожидает опроса": "neutral"}.get(status, "issue")
    return f'<td><span class="badge {tone}">{e(status)}</span></td>'


def table(columns, rows, empty):
    if not rows:
        return f'<p class="empty">{e(empty)}</p>'
    headers = "".join(f'<th scope="col">{e(title)}</th>' for title in columns)
    return ('<div class="table-wrap" tabindex="0"><table><thead><tr>' + headers +
            '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>')


def row_html(cells, controls=""):
    return "<tr>" + "".join(f"<td>{e(value) if value != '' else '—'}</td>" for value in cells) + controls + "</tr>"


def page(body, selected, role, logout_csrf):
    tabs = (("meters", "Счётчики"), ("controllers", "Контролеры"), ("settings", "Настройки")) if role == "admin" else ()
    links = "".join(f'<a href="{key}"{" aria-current=page" if key == selected else ""}>{icon(key)}{label}</a>'
                    for key, label in tabs)
    nav = f'<div class="nav-bar"><nav aria-label="Разделы">{links}</nav></div>' if links else ""
    logout = form("logout", logout_csrf, button("Выйти", "light")) if logout_csrf else ""
    return ('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Счётчики тепла</title><link rel="stylesheet" href="style.css">'
            '<script defer src="ui.js"></script></head><body><header><div class="header-inner">'
            f'<strong class="brand">Счётчики тепла</strong>{logout}</div></header>{nav}'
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
    query = field("Серийный номер", "q", search, "search", 'maxlength=80 placeholder="Поиск по серийному номеру"')
    filters = (f'<form class="filters" action="meters" method="get">{sort}{query}'
               f'{button("Найти", "secondary", "search")}</form>')
    actions = form("refresh-meters", csrf, button("Обновить данные", "secondary", "refresh"), "refresh", live=True)
    if admin:
        actions += open_dialog("add-meter", "Добавить счётчик", "plus")
    actions += f'<a class="button secondary" href="export.csv">{icon("download")}Скачать CSV</a>'
    data = []
    for index, row in enumerate(records):
        cells = display_row(row)
        reading = "".join(f"<td>{e(value) if value else '—'}</td>" for value in cells[3:6])
        controls = activity_cell(row["active"]) + reading + status_cell(row["status"])
        if admin:
            edit_id, remove_id = f"edit-meter-{index}", f"remove-meter-{index}"
            edit = dialog(edit_id, "Изменить счётчик", meter_form(csrf, row))
            remove = delete_dialog(remove_id, "delete-meter", csrf, ("serial", row["serial"]),
                                   f'Удалить счётчик {row["serial"]}?',
                                   "Счётчик пропадёт из списка. «Обновить данные» снова добавит его, если он найдётся на контролере.")
            controls += row_actions(edit_id, remove_id, edit, remove)
        data.append(row_html(cells[:2], controls))
    add = dialog("add-meter", "Добавить счётчик", meter_form(csrf)) if admin else ""
    columns = COLUMNS + (("Действия",) if admin else ())
    empty = "По запросу ничего не найдено" if search else "В реестре пока нет счётчиков"
    return (f'<h1 class="sr-only">Счётчики</h1><div class="toolbar">{filters}<div class="actions">{actions}</div>'
            f'</div>{add}<section id="meter-results" aria-label="Список счётчиков">{table(columns, data, empty)}</section>')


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
    inputs += field("Интервал, мин", "interval", current["interval"], "number", "required min=0 max=525600",
                    "0 — опрос только по кнопке «Обновить данные»")
    actions = ('<div class="actions form-actions">' + button() +
               '<button class="secondary" formaction="check-controller" formnovalidate>'
               'Проверить авторизацию</button></div>')
    return form("save-controller", csrf, inputs + actions, "fields", live=True)


def controllers(records, csrf):
    data = []
    for controller in records:
        edit_id, remove_id = f'edit-controller-{controller["id"]}', f'remove-controller-{controller["id"]}'
        edit = dialog(edit_id, "Изменить контролер", controller_form(csrf, controller))
        remove = delete_dialog(remove_id, "delete-controller", csrf, ("id", controller["id"]),
                               f'Удалить контролер «{controller["name"]}»?',
                               "Опрос прекратится. Счётчики и их последние показания сохранятся.")
        last_sync = display_time(controller["last_sync"]) or "—"
        interval = "0 · Вручную" if controller["active"] and controller["interval"] == 0 else str(controller["interval"])
        controls = (activity_cell(controller["active"]) + f'<td>{interval}</td><td>{e(last_sync)}</td>'
                    + status_cell(controller["status"]) + row_actions(edit_id, remove_id, edit, remove))
        data.append(row_html((controller["name"], controller["url"]), controls))
    columns = ("Наименование", "IP-адрес с портом", "Опрос активен",
               "Интервал, мин", "Последняя синхронизация (МСК)", "Состояние", "Действия")
    add = dialog("add-controller", "Добавить контролер", controller_form(csrf))
    return (f'<h1 class="sr-only">Контролеры</h1><div class="toolbar">'
            f'{open_dialog("add-controller", "Добавить контролер", "plus")}</div>'
            f'{add}{table(columns, data, "Добавьте контролер uMeter")}')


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
        smtp += (f'<label><span class="field-label">{label}</span><textarea name="{key}" rows="2" placeholder="По адресу на строку">'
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
    passwords = "".join(password_field(f"Пароль {role}", role + "_password", config[role + "_hash"])
                        for role in ("admin", "user"))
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
    test = ('<div class="actions"><button class="secondary test-mail" formaction="test-mail" formnovalidate>'
            f'{icon("mail")}Тестовая отправка</button></div>')
    content = panel("SMTP", f'<div class="settings-fields">{smtp}</div>', "mail")
    content += panel("Расписание отправки", f'<div class="settings-fields">{schedule}</div>{test}{latest}', "clock")
    content += panel("Внешний доступ", '<div class="external-grid">'
                     f'<div class="settings-fields">{external}</div>'
                     f'<div><h3>Учётные записи</h3><div class="settings-fields">{passwords}</div></div>'
                     f'</div>{links}', "settings", "wide")
    controls = f'<div class="settings-grid">{content}</div>' + button(glyph="check")
    return f'<h1 class="sr-only">Настройки</h1>{notice}{form("save-settings", csrf, controls, "settings-form", live=True)}'
