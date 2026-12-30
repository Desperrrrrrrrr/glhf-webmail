# Самостоятельная регистрация ящиков

По умолчанию регистрации нет: ящики заводит администратор на почтовом сервере, а в интерфейс
люди просто входят. Но можно дать людям кнопку «Создать ящик» на странице входа.

## Почему для этого нужен отдельный маленький сервис

Чтобы завести ящик, надо писать в настройки почтового сервера (файл пользователей dovecot,
таблицы postfix, папка для писем). Это права root. Сам интерфейс работает от бесправного
пользователя и таких прав получать не должен - он смотрит в интернет.

Поэтому создание ящика вынесено: интерфейс проверяет имя и пароль, превращает пароль в хэш и
просит **ваш** внутренний сервис завести ящик. Сервис вы пишете сами под свой почтовый сервер:
это два адреса, строк на пятьдесят, пример есть ниже.

**Админки в этом репозитории нет.** Здесь только интерфейс почты. Заводить, удалять ящики и
менять им пароли вы продолжаете так же, как делали до установки: средствами своего почтового
сервера или своей панели. Открыть и закрыть регистрацию тоже решает ваш сервис (в примере ниже
это наличие файла-флажка).

## Настройка

```bash
MAILUI_REG_API=http://127.0.0.1:3010      # где слушает ваш сервис
MAILUI_REG_KEY=<длинная случайная строка> # общий секрет: openssl rand -hex 32
```

Обе переменные заданы → интерфейс начинает спрашивать сервис, открыта ли регистрация.
Сервис должен слушать только `127.0.0.1` и не быть доступен из интернета.

На Python 3.13+ дополнительно нужен пакет `crypt-r` (есть в `requirements.txt`).

## Что должен уметь сервис

Каждый запрос приходит с заголовком `X-Internal-Key: <MAILUI_REG_KEY>`. Нет заголовка или он
не совпал - отвечайте 404.

### `GET /registration`

Открыта ли регистрация сейчас.

```json
{"open": true}
```

Интерфейс спрашивает это не чаще раза в 15 секунд и по ответу показывает или прячет ссылку
«Создать ящик». Любая ошибка = закрыта.

### `POST /register`

```json
{"local": "ivan", "hash": "{SHA512-CRYPT}$6$…", "ip": "203.0.113.7"}
```

- `local` - имя ящика без домена, уже проверенное: 3-32 знака, `a-z 0-9 . - _`, начинается и
  кончается буквой или цифрой, не из списка служебных имён (admin, postmaster, support…).
- `hash` - готовая строка для файла паролей dovecot. Сам пароль сервис не получает.
- `ip` - адрес того, кто регистрируется (для журнала).

Ответы:

| Код | Тело | Значение |
|---|---|---|
| 200 | `{"ok": true}` | ящик создан, почтовый сервер его уже видит (или увидит через секунду-две) |
| 409 | любое | имя занято |
| 403 | любое | регистрация закрыта |
| иное | любое | ошибка - человек увидит «не получилось, попробуйте ещё раз» |

Имя стоит проверить ещё раз на своей стороне (не доверять одному слою) и отказать, если папка
с письмами для такого имени уже существует: иначе новый хозяин получит чужую старую почту.

После ответа 200 интерфейс сам входит в новый ящик.

## Что интерфейс делает сам

- проверяет имя и пароль (от 8 знаков, не совпадает с именем, не из одних цифр и т. п.);
- ограничивает число новых ящиков: 3 в сутки с одного адреса и 30 в сутки всего
  (`MAILUI_REG_PER_IP_DAY`, `MAILUI_REG_PER_DAY`), не больше 8 попыток за 15 минут;
- если стоит общий пароль доступа (`MAILUI_GATE_HASH`), регистрация тоже за ним.

## Пример сервиса (dovecot с файлом паролей + postfix с виртуальными ящиками)

Набросок, чтобы было понятно, о чём речь. Пути и формат строк - как у вас на сервере.

```python
#!/usr/bin/env python3
# Запускать от root, слушает только 127.0.0.1
import json, os, re, subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer

KEY, DOMAIN = os.environ['REG_KEY'], 'example.com'
USERS, VMAPS, MAILDIR = '/etc/dovecot/users', '/etc/postfix/virtual_mailbox_maps', '/var/mail/vhosts'
OPEN_FLAG = '/etc/glhf-mail/registration-open'      # есть файл - регистрация открыта

class H(BaseHTTPRequestHandler):
    def reply(self, code, obj):
        self.send_response(code); self.send_header('Content-Type', 'application/json'); self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def allowed(self):
        return self.headers.get('X-Internal-Key') == KEY

    def do_GET(self):
        if not self.allowed() or self.path != '/registration':
            return self.reply(404, {})
        self.reply(200, {'open': os.path.exists(OPEN_FLAG)})

    def do_POST(self):
        if not self.allowed() or self.path != '/register':
            return self.reply(404, {})
        if not os.path.exists(OPEN_FLAG):
            return self.reply(403, {})
        d = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        local, hashed = d['local'], d['hash']
        if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,30}[a-z0-9]', local) or not hashed.startswith('{SHA512-CRYPT}$6$'):
            return self.reply(400, {})
        email = f'{local}@{DOMAIN}'
        if email + ':' in open(USERS).read() or os.path.exists(f'{MAILDIR}/{DOMAIN}/{local}'):
            return self.reply(409, {})
        with open(USERS, 'a') as f:
            f.write(f'{email}:{hashed}\n')
        with open(VMAPS, 'a') as f:
            f.write(f'{email}  {DOMAIN}/{local}/\n')
        subprocess.run(['postmap', VMAPS], check=True)
        self.reply(200, {'ok': True})

HTTPServer(('127.0.0.1', 3010), H).serve_forever()
```
