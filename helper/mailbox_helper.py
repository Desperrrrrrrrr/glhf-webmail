#!/usr/bin/env python3
"""Служебная программа: заводит почтовый ящик на сервере с dovecot и postfix.

Веб-почта работает без прав и сама файлы почтового сервера не трогает. Когда человек создаёт ящик
по ссылке-приглашению, она присылает сюда имя и готовый хэш пароля, а эта программа (от root)
дописывает строку в файл паролей dovecot и в таблицу ящиков postfix.

Слушает только 127.0.0.1, каждый запрос проверяет по общему ключу. Нужен только Python 3.8+.
Настройки - переменные HELPER_* (см. deploy/helper.env.example).
"""
import fcntl
import hmac
import json
import os
import re
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def env(name, default=''):
    return os.environ.get('HELPER_' + name, default).strip()


KEY = env('KEY')
DOMAIN = env('DOMAIN').lower()
HOST, PORT = env('HOST', '127.0.0.1'), int(env('PORT', '3003'))
USERS = env('USERS', '/etc/dovecot/users')                       # файл паролей dovecot (passwd-file)
USERS_LINE = env('USERS_LINE', '{email}:{hash}')                 # строка в нём
VMAPS = env('VMAPS', '/etc/postfix/virtual_mailbox_maps')        # таблица ящиков postfix; "-" - не трогать
VMAPS_LINE = env('VMAPS_LINE', '{email}  {domain}/{local}/')     # строка в ней
POSTMAP = env('POSTMAP', 'postmap')                              # "-" - не запускать
MAILDIR = env('MAILDIR')                 # напр. /var/mail/vhosts/{domain}/{local}: если папка уже есть, имя занято
AFTER = env('AFTER')                     # команда после создания; получает адрес в MAILBOX_EMAIL
LOCK = env('LOCK', '/run/glhf-mail-helper.lock')
if VMAPS == '-':
    VMAPS = ''
if POSTMAP == '-':
    POSTMAP = ''

NAME_RE = re.compile(r'[a-z0-9](?:[a-z0-9._-]{1,30}[a-z0-9])')
HASH_RE = re.compile(r'\{SHA512-CRYPT\}\$6\$(?:rounds=\d{4,9}\$)?[A-Za-z0-9./]{1,16}\$[A-Za-z0-9./]{86}')


def fill(tpl, local):
    return tpl.replace('{email}', local + '@' + DOMAIN).replace('{local}', local).replace('{domain}', DOMAIN)


def taken(path, email):
    """Есть ли уже строка с этим адресом (без учёта регистра)."""
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                if re.split(r'[:\s]', line.strip(), maxsplit=1)[0].lower() == email:
                    return True
    except FileNotFoundError:
        pass
    return False


def append(path, line):
    with open(path, 'rb+') as f:
        f.seek(0, os.SEEK_END)
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b'\n':
                f.write(b'\n')
        f.write(line.encode() + b'\n')
        f.flush()
        os.fsync(f.fileno())


def drop_last(path, line):
    """Откат: убрать только что дописанную строку."""
    with open(path, encoding='utf-8') as f:
        lines = f.read().split('\n')
    for i in range(len(lines) - 1, -1, -1):
        if lines[i] == line:
            del lines[i]
            break
    st = os.stat(path)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    os.chmod(tmp, st.st_mode & 0o7777)
    os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)


def create(local, hashed):
    """-> (код ответа, словарь)."""
    email = local + '@' + DOMAIN
    with open(LOCK, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if taken(USERS, email) or (VMAPS and taken(VMAPS, email)):
            return 409, {'error': 'exists'}
        if MAILDIR and os.path.exists(fill(MAILDIR, local)):
            return 409, {'error': 'exists'}
        uline = fill(USERS_LINE, local).replace('{hash}', hashed)
        append(USERS, uline)
        if VMAPS:
            vline = fill(VMAPS_LINE, local)
            try:
                append(VMAPS, vline)
                if POSTMAP:
                    subprocess.run([POSTMAP, VMAPS], check=True, timeout=30, capture_output=True)
            except Exception as e:
                log('ERROR postfix', email, type(e).__name__, str(getattr(e, 'stderr', b'') or e)[:300])
                for path, line in ((USERS, uline), (VMAPS, vline)):
                    try:
                        drop_last(path, line)
                    except Exception:
                        pass
                if POSTMAP:
                    subprocess.run([POSTMAP, VMAPS], timeout=30, capture_output=True)
                return 500, {'error': 'postfix'}
    if AFTER:
        try:
            subprocess.run(AFTER, shell=True, timeout=60,
                           env={**os.environ, 'MAILBOX_EMAIL': email, 'MAILBOX_LOCAL': local})
        except Exception as e:
            log('WARN after', email, type(e).__name__)
    return 200, {'ok': True, 'email': email}


def log(*a):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), *a, flush=True)


class H(BaseHTTPRequestHandler):
    server_version = 'mailbox-helper'

    def log_message(self, *a):
        pass

    def reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not hmac.compare_digest(self.headers.get('X-Internal-Key', '').encode(), KEY.encode()):
            return self.reply(403, {'error': 'key'})
        if self.path.rstrip('/') != '/register':
            return self.reply(404, {'error': 'not found'})
        try:
            n = int(self.headers.get('Content-Length', '0'))
            if not 0 < n < 4096:
                raise ValueError
            d = json.loads(self.rfile.read(n))
            local, hashed = str(d['local']), str(d['hash'])
        except Exception:
            return self.reply(400, {'error': 'bad request'})
        if not NAME_RE.fullmatch(local) or re.search(r'[._-]{2}', local):
            return self.reply(400, {'error': 'bad name'})
        if not HASH_RE.fullmatch(hashed):
            return self.reply(400, {'error': 'bad hash'})
        try:
            code, data = create(local, hashed)
        except Exception as e:
            log('ERROR', local, type(e).__name__, str(e)[:300])
            code, data = 500, {'error': 'internal'}
        log('create', local + '@' + DOMAIN, code, 'from', str(d.get('ip', ''))[:45])
        self.reply(code, data)

    def do_GET(self):
        self.reply(404, {'error': 'not found'})


if __name__ == '__main__':
    if len(KEY) < 24:
        sys.exit('HELPER_KEY: нужен случайный ключ от 24 знаков')
    if not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', DOMAIN):
        sys.exit('HELPER_DOMAIN: укажите почтовый домен, например example.com')
    if not os.path.isfile(USERS):
        sys.exit('HELPER_USERS: файл паролей dovecot не найден: ' + USERS)
    if VMAPS and not os.path.isfile(VMAPS):
        sys.exit('HELPER_VMAPS: таблица ящиков postfix не найдена: ' + VMAPS + ' (не нужна - задайте HELPER_VMAPS=-)')
    log('listen', HOST, PORT, DOMAIN)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
