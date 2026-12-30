#!/usr/bin/env python3
"""glhf-mail - лёгкий веб-интерфейс к своему почтовому серверу (IMAP + SMTP).

Один файл на Python (aiohttp) + статика без сборки. Своей базы писем нет: всё читается и
пишется прямо в почтовый сервер под логином и паролем ящика.
По умолчанию слушает только 127.0.0.1 - наружу его отдаёт nginx (или другой обратный прокси) по HTTPS.
Все настройки - из переменных окружения MAILUI_* (см. README и deploy/mailui.env.example).
"""
import asyncio
import base64
import email
import email.header
import hashlib
import hmac
import html as htmllib
import ipaddress
import socket
import json
import mimetypes
import os
import re
import secrets
import smtplib
import ssl
import sys
import threading
import time
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import aiohttp
from aiohttp import web
from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientError, LoginError
import nh3
try:
    from cryptography.fernet import Fernet
except ImportError:                     # без пакета вход просто не переживает перезапуск
    Fernet = None

try:                                  # хэш пароля при регистрации (SHA512-CRYPT, как в dovecot)
    import crypt                      # есть в Python до 3.12 включительно
except ImportError:
    try:
        import crypt_r as crypt       # Python 3.13+: pip install crypt-r
    except ImportError:
        crypt = None

def env(name, default=''):
    return os.environ.get('MAILUI_' + name, default).strip()


BASE = ('/' + env('BASE', '/mail').strip('/')).rstrip('/')      # адрес на сайте: /mail; пусто - корень
CPATH = BASE or '/'
HERE = Path(__file__).resolve().parent
STATIC = HERE / 'static'
BRAND = env('BRAND', 'GL·HF')                   # название в шапке: «<BRAND> Почта»
DOMAIN = env('DOMAIN').lower()                  # основной домен ящиков: example.com
ANY_DOMAIN = env('ANY_DOMAIN') == '1'           # пускать ящики любых доменов этого почтового сервера
LISTEN, PORT = env('HOST', '127.0.0.1'), int(env('PORT', '3002'))
SECRET = env('SECRET').encode()
GATE_HASH = env('GATE_HASH')                    # пусто - без общего «пароля доступа» к странице
DATA = Path(env('DATA', '/var/lib/glhf-mail'))
IMAP_HOST, IMAP_PORT, IMAP_TLS = env('IMAP_HOST', '127.0.0.1'), int(env('IMAP_PORT', '143')), env('IMAP_TLS', 'starttls')
SMTP_HOST, SMTP_PORT, SMTP_TLS = env('SMTP_HOST', '127.0.0.1'), int(env('SMTP_PORT', '587')), env('SMTP_TLS', 'starttls')
GATE_TTL = 30 * 86400
SESS_IDLE = 7 * 86400
MAX_SEND = int(env('MAX_SEND_MB', '18')) * 1024 * 1024
# Страница администратора (ссылки-приглашения): хэш пароля; пусто - страницы нет
ADMIN_HASH = env('ADMIN_HASH')
ADMIN_TTL = 12 * 3600
# Кто заводит ящик на почтовом сервере: служебная программа helper/mailbox_helper.py (см. docs/REGISTRATION.md)
REG_API = env('REG_API').rstrip('/')
REG_KEY = env('REG_KEY') or env('SITE_KEY')
VERSION = str(int(max(f.stat().st_mtime for f in [HERE / 'app.py', *STATIC.glob('app.*')])))

# Проверка сертификата почтового сервера: по умолчанию выключена только для соединения с этой же машиной
LOCAL = {'127.0.0.1', 'localhost', '::1'}
TLS_VERIFY = env('TLS_VERIFY', '0' if IMAP_HOST in LOCAL and SMTP_HOST in LOCAL else '1') == '1'
TLS = ssl.create_default_context()
if not TLS_VERIFY:
    TLS.check_hostname = False
    TLS.verify_mode = ssl.CERT_NONE

ROLES = {'inbox': 'INBOX', 'sent': 'Sent', 'drafts': 'Drafts', 'junk': 'Junk', 'trash': 'Trash'}
ROLE_BY_FLAG = {b'\\Sent': 'sent', b'\\Drafts': 'drafts', b'\\Junk': 'junk', b'\\Trash': 'trash', b'\\Archive': 'archive'}
ROLE_BY_NAME = {'inbox': 'inbox', 'sent': 'sent', 'sent items': 'sent', 'sent messages': 'sent', 'отправленные': 'sent',
                'drafts': 'drafts', 'черновики': 'drafts', 'junk': 'junk', 'spam': 'junk', 'спам': 'junk',
                'trash': 'trash', 'deleted items': 'trash', 'deleted messages': 'trash', 'корзина': 'trash',
                'archive': 'archive', 'архив': 'archive'}
ROLE_ORDER = ['inbox', 'drafts', 'sent', 'archive', 'junk', 'trash']


# ---------- пароль доступа к странице ----------
def gate_hash(pw: str, salt: bytes = None) -> str:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return salt.hex() + '$' + h.hex()


def pw_check(pw: str, hashed: str) -> bool:
    try:
        salt, h = hashed.split('$')
        return hmac.compare_digest(gate_hash(pw, bytes.fromhex(salt)), hashed)
    except Exception:
        return False


def gate_check(pw: str) -> bool:
    return pw_check(pw, GATE_HASH)


def sign(val: str) -> str:
    return hmac.new(SECRET, val.encode(), hashlib.sha256).hexdigest()


# пропуск привязан к текущему паролю доступа: сменили пароль - старые пропуска перестают действовать
GATE_TAG = 'gate:' + hashlib.sha256(GATE_HASH.encode()).hexdigest()[:16] + ':'


def gate_cookie() -> str:
    exp = str(int(time.time()) + GATE_TTL)
    return exp + '.' + sign(GATE_TAG + exp)


def gate_ok(request) -> bool:
    if not GATE_HASH:
        return True
    c = request.cookies.get('mg', '')
    try:
        exp, sig = c.split('.')
        return int(exp) > time.time() and hmac.compare_digest(sig, sign(GATE_TAG + exp))
    except Exception:
        return False


# ---------- защита от подбора ----------
FAILS = {}


def blocked(ip, kind):
    now = time.time()
    lst = [t for t in FAILS.get((ip, kind), []) if now - t < 900]
    FAILS[(ip, kind)] = lst
    return len(lst) >= 8


def fail(ip, kind):
    FAILS.setdefault((ip, kind), []).append(time.time())
    if len(FAILS) > 5000:
        FAILS.clear()


def client_ip(request):
    return request.headers.get('X-Real-IP') or request.remote or '?'


# ---------- сессии ----------
class Sess:
    def __init__(self, user, pw):
        self.user, self.pw = user, pw
        self.conn = None
        self.lock = threading.Lock()
        self.last = self.saved = time.time()
        self.cache = {}          # (folder, критерии) -> (время, uids)
        self.raw = {}            # (folder, uid) -> письмо целиком (последние несколько)
        self.preview = True
        self.roles = {}

    def connect(self):
        c = IMAPClient(IMAP_HOST, port=IMAP_PORT, ssl=IMAP_TLS == 'ssl', ssl_context=TLS if IMAP_TLS == 'ssl' else None,
                       timeout=45)
        if IMAP_TLS == 'starttls':
            c.starttls(ssl_context=TLS)
        c.login(self.user, self.pw)
        self.conn = c
        return c

    def run(self, fn):
        """Выполнить fn(conn) под замком; при обрыве соединения - один раз переподключиться."""
        with self.lock:
            for attempt in (0, 1):
                try:
                    c = self.conn or self.connect()
                    return fn(c)
                except LoginError:
                    raise
                except (IMAPClientError, OSError, ssl.SSLError, EOFError) as e:
                    self.close()
                    if attempt:
                        raise

    def close(self):
        try:
            if self.conn:
                self.conn.shutdown()
        except Exception:
            pass
        self.conn = None


SESS = {}
# Чтобы вход не слетал при перезапуске программы, сессия лежит ещё и на диске в зашифрованном виде.
# Ключ шифра получается из cookie браузера и MAILUI_SECRET: по одному файлу с диска пароль не восстановить.
KEEP = bool(Fernet) and env('KEEP_LOGIN', '1') != '0'
SESS_DIR = DATA / 'sessions'


def sess_file(sid):
    return SESS_DIR / hashlib.sha256(b'file:' + sid.encode()).hexdigest()[:40]


def sess_box(sid):
    return Fernet(base64.urlsafe_b64encode(hmac.new(SECRET, b'sess-key:' + sid.encode(), hashlib.sha256).digest()))


def sess_store(sid, s):
    if not KEEP:
        return
    try:
        SESS_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(SESS_DIR, 0o700)
        p = sess_file(sid)
        tmp = p.with_suffix('.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(sess_box(sid).encrypt(json.dumps({'u': s.user, 'p': s.pw}).encode()))
        tmp.replace(p)
    except Exception as e:
        print('ERR sess_store', type(e).__name__, str(e)[:200], flush=True)


def sess_drop(sid):
    if sid:
        try:
            sess_file(sid).unlink()
        except OSError:
            pass


def sess_restore(sid):
    if not KEEP or not re.fullmatch(r'[A-Za-z0-9_-]{20,100}', sid or ''):
        return None
    p = sess_file(sid)
    try:
        mt = p.stat().st_mtime
        if time.time() - mt > SESS_IDLE:
            p.unlink()
            return None
        d = json.loads(sess_box(sid).decrypt(p.read_bytes()))
        s = Sess(d['u'], d['p'])
        s.last = s.saved = mt
        return SESS.setdefault(sid, s)
    except Exception:
        return None


def get_sess(request):
    sid = request.cookies.get('ms', '')
    s = SESS.get(sid) or sess_restore(sid)
    if not s:
        return None
    now = time.time()
    if now - s.last > SESS_IDLE:
        s.close()
        SESS.pop(sid, None)
        sess_drop(sid)
        return None
    s.last = now
    if KEEP and now - s.saved > 3600:   # отметка "недавно заходил" для срока жизни файла
        s.saved = now
        try:
            os.utime(sess_file(sid))
        except OSError:
            sess_store(sid, s)
    return s


async def io(sess, fn):
    return await asyncio.get_running_loop().run_in_executor(None, sess.run, fn)


def jerr(status, msg, **kw):
    return web.json_response({'error': msg, **kw}, status=status)


# ---------- разбор заголовков ----------
def dh(v):
    """Раскодировать заголовок (=?utf-8?...?=) в обычную строку."""
    if v is None:
        return ''
    if isinstance(v, bytes):
        v = v.decode('utf-8', 'replace')
    try:
        parts = email.header.decode_header(v)
        out = ''
        for txt, cs in parts:
            if isinstance(txt, bytes):
                try:
                    out += txt.decode(cs or 'utf-8', 'replace')
                except LookupError:
                    out += txt.decode('utf-8', 'replace')
            else:
                out += txt
        return re.sub(r'\s+', ' ', out).strip()
    except Exception:
        return str(v)


def env_addrs(lst):
    res = []
    for a in lst or ():
        mb = (a.mailbox or b'').decode('utf-8', 'replace')
        host = (a.host or b'').decode('utf-8', 'replace')
        if not mb:
            continue
        res.append({'name': dh(a.name), 'email': mb + ('@' + host if host else '')})
    return res


def hdr_addrs(msg, name):
    res = []
    for n, a in getaddresses([str(x) for x in msg.get_all(name, [])]):
        if a:
            res.append({'name': dh(n), 'email': a})
    return res


def has_attach(bs):
    if isinstance(bs, (tuple, list)):
        return any(has_attach(x) for x in bs)
    return isinstance(bs, bytes) and bs.lower() == b'attachment'


def flags_of(fl):
    fl = {f.lower() if isinstance(f, bytes) else str(f).encode().lower() for f in fl or ()}
    return {'seen': b'\\seen' in fl, 'flagged': b'\\flagged' in fl, 'answered': b'\\answered' in fl,
            'draft': b'\\draft' in fl}


# ---------- папки ----------
def list_folders(c, sess):
    raw = c.list_folders()
    names = {n for _, _, n in raw}
    missing = [v for k, v in ROLES.items() if k != 'inbox' and not any(
        ROLE_BY_NAME.get(n.lower()) == k or any(ROLE_BY_FLAG.get(f) == k for f in fl) for fl, _, n in raw)]
    for m in missing:
        if m not in names:
            try:
                c.create_folder(m)
                c.subscribe_folder(m)
            except Exception:
                pass
    if missing:
        raw = c.list_folders()
    out, roles = [], {}
    for fl, delim, name in raw:
        if b'\\Noselect' in fl or b'\\NonExistent' in fl:
            continue
        role = next((ROLE_BY_FLAG[f] for f in fl if f in ROLE_BY_FLAG), None) or ROLE_BY_NAME.get(name.lower())
        if role in roles:
            role = None
        if role:
            roles[role] = name
        try:
            st = c.folder_status(name, ['MESSAGES', 'UNSEEN'])
            total, unseen = st.get(b'MESSAGES', 0), st.get(b'UNSEEN', 0)
        except Exception:
            total = unseen = 0
        out.append({'name': name, 'role': role, 'total': total, 'unseen': unseen})
    out.sort(key=lambda f: (ROLE_ORDER.index(f['role']) if f['role'] in ROLE_ORDER else 99, f['name'].lower()))
    sess.roles = roles
    return out


def role_folder(c, sess, role):
    if role not in sess.roles:
        list_folders(c, sess)
    return sess.roles.get(role, ROLES[role])


# ---------- список писем ----------
def criteria_for(flt, q, deep=False):
    cr = []
    if flt == 'unread':
        cr.append('UNSEEN')
    elif flt == 'flagged':
        cr.append('FLAGGED')
    q = (q or '').strip()
    if q:
        if deep:      # поиск по тексту писем - медленный на больших ящиках, только по явной просьбе
            cr += ['OR', 'FROM', q, 'OR', 'SUBJECT', q, 'OR', 'TO', q, 'BODY', q]
        else:
            cr += ['OR', 'FROM', q, 'OR', 'SUBJECT', q, 'OR', 'TO', q, 'CC', q]
    return cr or ['ALL']


def sorted_uids(c, sess, folder, flt, q, deep=False):
    key = (folder, flt, q, deep)
    hit = sess.cache.get(key)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    cr = criteria_for(flt, q, deep)
    try:
        uids = c.sort(['REVERSE ARRIVAL'], cr, 'UTF-8')
    except Exception:
        uids = sorted(c.search(cr, 'UTF-8'), reverse=True)
    if len(sess.cache) > 30:
        sess.cache.clear()
    sess.cache[key] = (time.time(), uids)
    return uids


def fetch_rows(c, sess, uids):
    if not uids:
        return {}
    items = ['FLAGS', 'INTERNALDATE', 'RFC822.SIZE', 'ENVELOPE', 'BODYSTRUCTURE']
    if sess.preview:
        try:
            return c.fetch(uids, items + ['PREVIEW'])
        except Exception:
            sess.preview = False
            raise
    return c.fetch(uids, items)


def row(uid, d):
    e = d.get(b'ENVELOPE')
    pv = d.get(b'PREVIEW') or b''
    if isinstance(pv, (tuple, list)):
        pv = pv[-1] if pv else b''
    if isinstance(pv, bytes):
        pv = pv.decode('utf-8', 'replace')
    idt = d.get(b'INTERNALDATE')
    return {'uid': uid, 'subject': dh(e.subject) if e else '', 'from': env_addrs(e.from_) if e else [],
            'to': env_addrs(e.to) if e else [], 'ts': int(idt.timestamp()) if idt else 0,
            'size': d.get(b'RFC822.SIZE', 0), 'attach': has_attach(d.get(b'BODYSTRUCTURE')),
            'preview': re.sub(r'\s+', ' ', pv or '')[:160], **flags_of(d.get(b'FLAGS'))}


def list_messages(c, sess, folder, flt, q, offset, limit, deep=False):
    c.select_folder(folder, readonly=True)
    only_att = flt == 'attach'
    uids = sorted_uids(c, sess, folder, '' if only_att else flt, q, deep)
    items, pos = [], offset
    scanned = 0
    while pos < len(uids) and len(items) < limit and scanned < 800:
        chunk = uids[pos:pos + (limit if not only_att else 100)]
        try:
            data = fetch_rows(c, sess, chunk)
        except Exception:
            data = fetch_rows(c, sess, chunk)      # второй заход - уже без предпросмотра
        for u in chunk:
            pos += 1
            scanned += 1
            if u not in data:
                continue
            r = row(u, data[u])
            if only_att and not r['attach']:
                continue
            items.append(r)
            if len(items) >= limit:
                break
    return {'items': items, 'next': pos if pos < len(uids) else None, 'total': len(uids)}


# ---------- чтение письма ----------
TAGS = set(nh3.ALLOWED_TAGS) | {'style', 'font', 'center', 'u', 's', 'strike', 'section', 'header', 'footer', 'main',
                                'article', 'aside', 'nav', 'figure', 'figcaption', 'address', 'big', 'small', 'label'}
GEN = {'style', 'class', 'id', 'align', 'valign', 'width', 'height', 'bgcolor', 'color', 'border', 'cellpadding',
       'cellspacing', 'dir', 'lang', 'title'}
ATTRS = {'*': GEN, 'a': {'href', 'name'}, 'img': {'src', 'alt'}, 'td': {'colspan', 'rowspan', 'nowrap'},
         'th': {'colspan', 'rowspan', 'nowrap'}, 'font': {'face', 'size'}, 'table': {'summary'},
         'ol': {'start', 'type'}, 'ul': {'type'}, 'li': {'value'}}
SAFE_INLINE = {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}


def clean_html(src, cids, allow_images):
    out = nh3.clean(src, tags=TAGS, attributes=ATTRS, clean_content_tags={'script', 'title', 'noscript', 'iframe', 'object', 'embed', 'svg', 'math', 'template'},
                    url_schemes={'http', 'https', 'mailto', 'tel', 'cid'}, link_rel='noopener noreferrer nofollow',
                    strip_comments=True)
    out = re.sub(r'@import[^;]*;?', '', out, flags=re.I)
    out = re.sub(r'(expression|behavior|-moz-binding)\s*[:(]', 'x-off(', out, flags=re.I)

    def cid(m):
        data = cids.get(m.group(2).strip('<>').lower())
        return f'{m.group(1)} src="{data}"' if data else f'{m.group(1)} alt=""'
    out = re.sub(r'(<img\b[^>]*?)\ssrc="cid:([^"]*)"', cid, out, flags=re.I)
    has_ext = bool(re.search(r'<img\b[^>]*?\ssrc="https?:', out, flags=re.I)) or bool(
        re.search(r'url\s*\(\s*[\'"]?\s*(https?:|//)', out, flags=re.I))
    if not allow_images:
        out = re.sub(r'(<img\b[^>]*?)\ssrc="(https?:[^"]*)"', r'\1 data-off="1"', out, flags=re.I)
        out = re.sub(r'url\s*\([^)]*\)', 'none', out, flags=re.I)
    else:
        out = re.sub(r'(<img\b[^>]*?\ssrc=")(https?:[^"]*)(")',
                     lambda m: m.group(1) + htmllib.escape(img_link(htmllib.unescape(m.group(2)))) + m.group(3), out, flags=re.I)

        def css(m):
            u = htmllib.unescape(m.group(1)).strip().strip('\'"').strip()
            if u.startswith('//'):
                u = 'https:' + u
            if not re.match(r'https?://', u, flags=re.I):
                return m.group(0) if u.lower().startswith('data:image/') else 'none'
            return "url('%s')" % htmllib.escape(img_link(u))
        out = re.sub(r'url\s*\(([^)]*)\)', css, out, flags=re.I)
    return out, has_ext


# ---------- картинки из интернета ----------
# Браузер не ходит за картинками письма сам: их скачивает сервер и отдаёт со своего адреса.
# Отправитель не видит адрес и браузер читателя, а картинки по http не режутся на странице https.
IMG_MAX = 8 * 1024 * 1024
IMG_TYPES = {'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/bmp', 'image/x-icon', 'image/vnd.microsoft.icon', 'image/avif'}
IMG_SEM = asyncio.Semaphore(12)


def img_sig(url: str) -> str:
    return sign('img:' + url)[:32]


def img_link(url: str) -> str:
    return '%s/api/img?u=%s&k=%s' % (BASE, quote(url, safe=''), img_sig(url))


def public_ip(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split('%')[0])
    except ValueError:
        return False
    if getattr(ip, 'ipv4_mapped', None):
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


class PublicResolver(aiohttp.abc.AbstractResolver):
    """Отдаёт только адреса из интернета: к себе, в локальную сеть и на служебные адреса сервер не пойдёт."""

    async def resolve(self, host, port=0, family=socket.AF_INET):
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM, family=family)
        out = []
        for fam, _, proto, _, sa in infos:
            if public_ip(sa[0]):
                out.append({'hostname': host, 'host': sa[0], 'port': sa[1], 'family': fam, 'proto': proto,
                            'flags': socket.AI_NUMERICHOST})
        if not out:
            raise OSError('адрес вне интернета')
        return out

    async def close(self):
        pass


def img_url_ok(url: str) -> bool:
    try:
        u = urlsplit(url)
        host = u.hostname or ''
        port = u.port
    except ValueError:
        return False
    if u.scheme not in ('http', 'https') or not host or u.username or u.password:
        return False
    if port not in (None, 80, 443, 8080, 8443):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True                     # имя - проверит PublicResolver при соединении
    return public_ip(host)


async def img_fetch(url: str):
    conn = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False, limit=4)
    async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=15, connect=6), trust_env=False,
                                     cookie_jar=aiohttp.DummyCookieJar()) as cs:
        for _ in range(4):
            if not img_url_ok(url):
                return None
            async with cs.get(url, allow_redirects=False, max_field_size=16384, headers={
                    'User-Agent': 'Mozilla/5.0 (compatible; mail image fetcher)', 'Accept': 'image/*'}) as r:
                if r.status in (301, 302, 303, 307, 308):
                    loc = r.headers.get('Location', '')
                    if not loc:
                        return None
                    url = urljoin(url, loc)
                    continue
                ctype = (r.headers.get('Content-Type') or '').split(';')[0].strip().lower()
                if r.status != 200 or ctype not in IMG_TYPES:
                    return None
                data = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    data += chunk
                    if len(data) > IMG_MAX:
                        return None
                return ctype, bytes(data)
    return None


def body_text(part):
    try:
        return part.get_content()
    except Exception:
        try:
            return (part.get_payload(decode=True) or b'').decode('utf-8', 'replace')
        except Exception:
            return ''


def parse_message(raw):
    msg = email.message_from_bytes(raw, policy=policy.default)
    html_part = text_part = None
    try:
        html_part = msg.get_body(preferencelist=('html',))
        text_part = msg.get_body(preferencelist=('plain',))
    except Exception:
        pass
    parts = []
    for i, p in enumerate(msg.walk()):
        if p.is_multipart() or p is html_part or p is text_part:
            continue
        ctype = p.get_content_type()
        if ctype in ('application/pgp-signature',):
            continue
        try:
            payload = p.get_payload(decode=True) or b''
        except Exception:
            payload = b''
        name = p.get_filename()
        cid = (p.get('Content-ID') or '').strip().strip('<>').lower()
        disp = (p.get_content_disposition() or '')
        if not name:
            if ctype == 'message/rfc822':
                name = 'Вложенное письмо.eml'
                try:
                    payload = p.get_payload(0).as_bytes()
                except Exception:
                    pass
            else:
                name = 'файл' + (mimetypes.guess_extension(ctype) or '')
        parts.append({'i': i, 'name': dh(name), 'type': ctype, 'size': len(payload), 'cid': cid, 'disp': disp,
                      'data': payload})
    return msg, html_part, text_part, parts


def get_raw(c, sess, folder, uid):
    key = (folder, uid)
    if key in sess.raw:
        return sess.raw[key]
    c.select_folder(folder, readonly=True)
    d = c.fetch([uid], ['BODY.PEEK[]', 'FLAGS', 'INTERNALDATE'])
    if uid not in d:
        raise web.HTTPNotFound()
    raw = d[uid].get(b'BODY[]') or b''
    val = (raw, d[uid].get(b'FLAGS'), d[uid].get(b'INTERNALDATE'))
    if len(sess.raw) >= 4:
        sess.raw.pop(next(iter(sess.raw)))
    sess.raw[key] = val
    return val


def read_message(c, sess, folder, uid, allow_images, mark_seen=True):
    raw, flags, idt = get_raw(c, sess, folder, uid)
    msg, html_part, text_part, parts = parse_message(raw)
    html = None
    has_ext = False
    used = set()
    if html_part is not None:
        src = body_text(html_part)
        cids = {}
        budget = 6 * 1024 * 1024
        for p in parts:
            if p['cid'] and p['type'] in SAFE_INLINE and ('cid:' + p['cid']) in src.lower() and len(p['data']) < budget:
                budget -= len(p['data'])
                cids[p['cid']] = 'data:%s;base64,%s' % (p['type'], base64.b64encode(p['data']).decode())
                used.add(p['i'])
        html, has_ext = clean_html(src, cids, allow_images)
    text = body_text(text_part) if text_part is not None else ''
    fl = flags_of(flags)
    if mark_seen and not fl['seen']:
        try:
            c.select_folder(folder)
            c.add_flags([uid], [b'\\Seen'])
            fl['seen'] = True
            sess.raw.pop((folder, uid), None)
            sess.cache.clear()
        except Exception:
            pass
    return {'uid': uid, 'folder': folder, 'subject': dh(msg.get('Subject', '')),
            'from': hdr_addrs(msg, 'From'), 'to': hdr_addrs(msg, 'To'), 'cc': hdr_addrs(msg, 'Cc'),
            'bcc': hdr_addrs(msg, 'Bcc'), 'reply_to': hdr_addrs(msg, 'Reply-To'),
            'ts': int(idt.timestamp()) if idt else 0, 'html': html, 'text': text,
            'ext_images': has_ext, 'images_shown': bool(allow_images),
            'message_id': str(msg.get('Message-ID', '') or '').strip(),
            'references': str(msg.get('References', '') or '').strip(),
            'attachments': [{k: p[k] for k in ('i', 'name', 'type', 'size')} for p in parts if p['i'] not in used],
            **fl}


# ---------- настройки пользователя ----------
def prefs_path(user):
    return DATA / 'prefs' / (hashlib.sha256(user.encode()).hexdigest()[:32] + '.json')


def load_prefs(user):
    try:
        return json.loads(prefs_path(user).read_text('utf-8'))
    except Exception:
        return {}


def save_prefs(user, upd):
    p = load_prefs(user)
    for k in ('name', 'signature', 'theme', 'images'):
        if k in upd:
            v = upd[k]
            p[k] = bool(v) if k == 'images' else str(v)[:2000 if k == 'signature' else 100]
    path = prefs_path(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(p, ensure_ascii=False), 'utf-8')
    tmp.replace(path)
    return p


# ---------- адреса для подсказок ----------
CT_MAX = 500
CT_SEED = 300
CT_LOCK = threading.Lock()
ADDR_RE = r'[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+'


def contacts_path(user):
    return DATA / 'contacts' / (hashlib.sha256(user.encode()).hexdigest()[:32] + '.json')


def load_contacts(user):
    """Словарь адресов или None, если список ещё не собирался."""
    try:
        d = json.loads(contacts_path(user).read_text('utf-8'))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def save_contacts(user, d):
    if len(d) > CT_MAX:
        for k in sorted(d, key=lambda k: d[k].get('t', 0))[:len(d) - CT_MAX]:
            del d[k]
    path = contacts_path(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(d, ensure_ascii=False), 'utf-8')
    tmp.replace(path)


def add_contact(d, name, addr, ts):
    addr = (addr or '').strip()
    if not re.fullmatch(ADDR_RE, addr) or len(addr) > 200:
        return
    x = d.setdefault(addr.lower(), {'e': addr, 'n': '', 'c': 0, 't': 0})
    x['c'] += 1
    if ts >= x['t']:
        x['t'] = ts
        x['e'] = addr
        if name:
            x['n'] = str(name)[:100]
    elif name and not x['n']:
        x['n'] = str(name)[:100]


def note_contacts(c, sess, pairs):
    """Запомнить адресатов отправленного письма."""
    seeded = seed_contacts(c, sess) if load_contacts(sess.user) is None else None
    with CT_LOCK:
        d = load_contacts(sess.user)
        if d is None:
            d = seeded or {}
        for n, a in pairs:
            add_contact(d, n, a, int(time.time()))
        save_contacts(sess.user, d)


def seed_contacts(c, sess):
    """Первый раз список берётся из последних отправленных писем."""
    d = {}
    try:
        c.select_folder(role_folder(c, sess, 'sent'), readonly=True)
        uids = sorted(c.search(['ALL']))[-CT_SEED:]
        for uid, x in (c.fetch(uids, ['ENVELOPE', 'INTERNALDATE']) if uids else {}).items():
            e, idt = x.get(b'ENVELOPE'), x.get(b'INTERNALDATE')
            if not e:
                continue
            for a in env_addrs(e.to) + env_addrs(e.cc) + env_addrs(e.bcc):
                add_contact(d, a['name'], a['email'], int(idt.timestamp()) if idt else 0)
    except Exception:
        pass
    return d


# ---------- обработчики ----------
routes = web.RouteTableDef()


def need(request):
    s = get_sess(request)
    if not s:
        raise web.HTTPUnauthorized(text=json.dumps({'error': 'login'}), content_type='application/json')
    return s


def qfolder(request):
    f = request.query.get('folder') or 'INBOX'
    if len(f) > 200 or '\r' in f or '\n' in f:
        raise web.HTTPBadRequest()
    return f


@routes.get(BASE + '/api/state')
async def state(request):
    if not gate_ok(request):
        return web.json_response({'gate': False})
    s = get_sess(request)
    if not s:
        return web.json_response({'gate': True, 'user': None, 'domain': DOMAIN})
    return web.json_response({'gate': True, 'user': s.user, 'prefs': load_prefs(s.user)})


@routes.post(BASE + '/api/gate')
async def gate(request):
    ip = client_ip(request)
    if blocked(ip, 'gate'):
        return jerr(429, 'Слишком много попыток. Подождите 15 минут.')
    body = await request.json()
    ok = await asyncio.get_running_loop().run_in_executor(None, gate_check, str(body.get('password', ''))[:200])
    if not ok:
        fail(ip, 'gate')
        await asyncio.sleep(0.6)
        return jerr(403, 'Неверный пароль доступа')
    r = web.json_response({'ok': True})
    r.set_cookie('mg', gate_cookie(), max_age=GATE_TTL, path=CPATH, httponly=True, secure=True, samesite='Strict')
    return r


@routes.post(BASE + '/api/login')
async def login(request):
    ip = client_ip(request)
    if blocked(ip, 'login'):
        return jerr(429, 'Слишком много попыток. Подождите 15 минут.')
    body = await request.json()
    user = str(body.get('email', '')).strip().lower()[:120]
    pw = str(body.get('password', ''))[:200]
    if '@' not in user:
        user += '@' + DOMAIN
    dom = r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?' if ANY_DOMAIN else re.escape(DOMAIN)
    if not re.fullmatch(r'[a-z0-9][a-z0-9._+-]{0,63}@' + dom, user) or not pw:
        fail(ip, 'login')
        return jerr(403, 'Неверный адрес или пароль')
    s = Sess(user, pw)
    try:
        await asyncio.get_running_loop().run_in_executor(None, s.run, lambda c: c.noop())
    except LoginError:
        fail(ip, 'login')
        await asyncio.sleep(0.6)
        return jerr(403, 'Неверный адрес или пароль')
    except Exception:
        return jerr(502, 'Почтовый сервер не отвечает, попробуйте ещё раз')
    sid = secrets.token_urlsafe(32)
    SESS[sid] = s
    sess_store(sid, s)
    r = web.json_response({'ok': True, 'user': user, 'prefs': load_prefs(user)})
    r.set_cookie('ms', sid, max_age=SESS_IDLE if body.get('remember', True) else None, path=CPATH, httponly=True,
                 secure=True, samesite='Strict')
    return r


# ---------- администратор ----------
ADMIN_TAG = 'admin:' + hashlib.sha256(ADMIN_HASH.encode()).hexdigest()[:16] + ':'


def admin_ok(request) -> bool:
    if not ADMIN_HASH:
        return False
    try:
        exp, sig = request.cookies.get('ma', '').split('.')
        return int(exp) > time.time() and hmac.compare_digest(sig, sign(ADMIN_TAG + exp))
    except Exception:
        return False


def need_admin(request):
    if not admin_ok(request):
        raise web.HTTPUnauthorized(text=json.dumps({'error': 'admin'}), content_type='application/json')


def reg_ready() -> bool:
    return bool(REG_API and REG_KEY and crypt)


@routes.get(BASE + '/api/admin/state')
async def admin_state(request):
    return web.json_response({'enabled': bool(ADMIN_HASH), 'ok': admin_ok(request), 'ready': reg_ready(),
                              'domain': DOMAIN})


@routes.post(BASE + '/api/admin/login')
async def admin_login(request):
    ip = client_ip(request)
    if not ADMIN_HASH:
        return jerr(404, 'Страница администратора выключена')
    if blocked(ip, 'admin'):
        return jerr(429, 'Слишком много попыток. Подождите 15 минут.')
    body = await request.json()
    pw = str(body.get('password', ''))[:200]
    ok = await asyncio.get_running_loop().run_in_executor(None, pw_check, pw, ADMIN_HASH)
    if not ok:
        fail(ip, 'admin')
        await asyncio.sleep(0.6)
        return jerr(403, 'Неверный пароль администратора')
    exp = str(int(time.time()) + ADMIN_TTL)
    r = web.json_response({'ok': True})
    r.set_cookie('ma', exp + '.' + sign(ADMIN_TAG + exp), max_age=ADMIN_TTL, path=CPATH, httponly=True, secure=True,
                 samesite='Strict')
    return r


@routes.post(BASE + '/api/admin/logout')
async def admin_logout(request):
    r = web.json_response({'ok': True})
    r.del_cookie('ma', path=CPATH)
    return r


# ---------- ссылки-приглашения: по одной ссылке можно создать один ящик, пока она не истекла ----------
REG_BUSY = {'admin', 'administrator', 'info', 'support', 'postmaster', 'abuse', 'root', 'no-reply', 'noreply',
            'mailer-daemon', 'hostmaster', 'webmaster', 'security', 'billing', 'sales', 'help', 'helpdesk', 'mail',
            'www', 'ftp', 'glhf', 'gl-hf', 'owner', 'office', 'director', 'bank', 'pay', 'payment', 'service',
            'system', 'robot', 'bot', 'null', 'test', 'vpn', 'api', 'moderator', 'staff', 'team', 'contact'}
NAME_RE = r'[a-z0-9](?:[a-z0-9._-]{1,30}[a-z0-9])'
INV_HOURS = (3, 24, 168)
INV_KEEP = 30 * 86400           # сколько хранить в списке отработавшие ссылки
INV_MAX_ACTIVE = 200
INV_LOCK = asyncio.Lock()


def name_ok(local: str) -> bool:
    return bool(re.fullmatch(NAME_RE, local)) and not re.search(r'[._-]{2}', local)


def inv_load():
    try:
        lst = json.loads((DATA / 'invites.json').read_text('utf-8'))
    except Exception:
        lst = []
    now = time.time()
    return [x for x in lst if now - max(x.get('exp', 0), x.get('used_at', 0), x.get('revoked', 0)) < INV_KEEP]


def inv_save(lst):
    tmp = DATA / 'invites.tmp'
    tmp.write_text(json.dumps(lst, ensure_ascii=False), 'utf-8')
    os.chmod(tmp, 0o600)
    tmp.replace(DATA / 'invites.json')


def inv_status(x, now=None) -> str:
    if x.get('used_by'):
        return 'used'
    if x.get('revoked'):
        return 'revoked'
    return 'active' if x.get('exp', 0) > (now or time.time()) else 'expired'


def inv_find(lst, token: str):
    """В файле лежит только хэш ссылки: по самому файлу приглашение не восстановить."""
    h = hashlib.sha256(token.encode()).hexdigest()
    for x in lst:
        if hmac.compare_digest(x.get('h', ''), h):
            return x
    return None


def inv_public(x):
    return {'id': x['h'][:16], 'note': x.get('note', ''), 'name': x.get('name', ''), 'created': x.get('created', 0),
            'exp': x.get('exp', 0), 'status': inv_status(x), 'used_by': x.get('used_by', ''),
            'used_at': x.get('used_at', 0)}


@routes.get(BASE + '/api/admin/invites')
async def admin_invites(request):
    need_admin(request)
    lst = sorted(inv_load(), key=lambda x: -x.get('created', 0))
    return web.json_response({'items': [inv_public(x) for x in lst], 'ready': reg_ready(), 'domain': DOMAIN})


@routes.post(BASE + '/api/admin/invite')
async def admin_invite(request):
    need_admin(request)
    if not reg_ready():
        return jerr(409, 'Создание ящиков не настроено: см. docs/REGISTRATION.md')
    body = await request.json()
    note = ' '.join(str(body.get('note', '')).split())[:80]
    name = str(body.get('name', '')).strip().lower()
    if name.endswith('@' + DOMAIN):
        name = name[:-len(DOMAIN) - 1]
    if name and not name_ok(name):
        return jerr(400, 'Имя ящика: от 3 до 32 знаков, латинские буквы, цифры, точка, дефис')
    try:
        hours = int(body.get('hours', INV_HOURS[0]))
    except Exception:
        hours = 0
    if hours not in INV_HOURS:
        return jerr(400, 'Неверный срок действия')
    token = secrets.token_urlsafe(24)
    now = int(time.time())
    async with INV_LOCK:
        lst = inv_load()
        if sum(1 for x in lst if inv_status(x) == 'active') >= INV_MAX_ACTIVE:
            return jerr(409, 'Слишком много действующих ссылок, отзовите лишние')
        x = {'h': hashlib.sha256(token.encode()).hexdigest(), 'note': note, 'name': name, 'created': now,
             'exp': now + hours * 3600}
        lst.append(x)
        inv_save(lst)
    print('INVITE new', x['h'][:16], name or '*', hours, flush=True)
    return web.json_response({'ok': True, 'token': token, 'item': inv_public(x)})


@routes.post(BASE + '/api/admin/revoke')
async def admin_revoke(request):
    need_admin(request)
    body = await request.json()
    iid = str(body.get('id', ''))
    async with INV_LOCK:
        lst = inv_load()
        for x in lst:
            if x['h'][:16] == iid and inv_status(x) == 'active':
                x['revoked'] = int(time.time())
                inv_save(lst)
                return web.json_response({'ok': True})
    return jerr(404, 'Ссылка уже не действует')


GONE = 'Ссылка больше не действует. Попросите новую у администратора.'


@routes.post(BASE + '/api/invite')
async def invite_info(request):
    """Открытие ссылки её не тратит: она гаснет только когда по ней создан ящик."""
    ip = client_ip(request)
    if blocked(ip, 'inv'):
        return jerr(429, 'Слишком много попыток. Подождите 15 минут.')
    body = await request.json()
    x = inv_find(inv_load(), str(body.get('token', ''))[:100])
    if not x or inv_status(x) != 'active':
        fail(ip, 'inv')
        return jerr(410, GONE)
    return web.json_response({'ok': True, 'name': x.get('name', ''), 'domain': DOMAIN, 'exp': x['exp']})


async def helper_create(local, hashed, ip):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as cs:
        async with cs.post(REG_API + '/register', json={'local': local, 'hash': hashed, 'ip': ip},
                           headers={'X-Internal-Key': REG_KEY}) as r:
            try:
                data = await r.json()
            except Exception:
                data = {}
            return r.status, data


@routes.post(BASE + '/api/register')
async def register(request):
    ip = client_ip(request)
    if blocked(ip, 'reg') or blocked(ip, 'inv'):
        return jerr(429, 'Слишком много попыток. Подождите 15 минут.')
    if not reg_ready():
        return jerr(403, 'Создание ящиков не настроено')
    body = await request.json()
    token = str(body.get('token', ''))[:100]
    local = str(body.get('name', '')).strip().lower()
    if local.endswith('@' + DOMAIN):
        local = local[:-len(DOMAIN) - 1]
    pw = str(body.get('password', ''))
    loop = asyncio.get_running_loop()
    async with INV_LOCK:                 # двое по одной ссылке одновременно: ящик достанется одному
        lst = inv_load()
        x = inv_find(lst, token)
        if not x or inv_status(x) != 'active':
            fail(ip, 'inv')
            return jerr(410, GONE)
        if x.get('name'):
            local = x['name']            # имя задал администратор
        elif not name_ok(local):
            return jerr(400, 'Имя: от 3 до 32 знаков - латинские буквы, цифры, точка, дефис', field='name')
        elif local in REG_BUSY:
            return jerr(409, 'Это имя занято, попробуйте другое', field='name')
        if not 8 <= len(pw) <= 128 or pw != pw.strip() or not pw.isprintable():
            return jerr(400, 'Пароль: от 8 знаков, без пробелов по краям', field='password')
        if pw.lower() in (local, local + '@' + DOMAIN) or len(set(pw)) < 4 or pw.isdigit() and len(pw) < 10:
            return jerr(400, 'Пароль слишком простой', field='password')
        fail(ip, 'reg')                  # и удачные, и неудачные попытки считаем: не больше 8 за 15 минут
        hashed = '{SHA512-CRYPT}' + await loop.run_in_executor(
            None, lambda: crypt.crypt(pw, crypt.mksalt(crypt.METHOD_SHA512)))
        try:
            st, d = await helper_create(local, hashed, ip)
        except Exception as e:
            print('REG helper error', type(e).__name__, str(e)[:200], flush=True)
            return jerr(502, 'Не получилось создать ящик, попробуйте ещё раз')
        if st == 409:
            return jerr(409, 'Это имя занято' + ('. Попросите у администратора другую ссылку.' if x.get('name')
                                                 else ', попробуйте другое'), field='name')
        if st != 200 or not d.get('ok'):
            print('REG fail', st, str(d)[:200], flush=True)
            return jerr(502, 'Не получилось создать ящик, попробуйте ещё раз')
        user = local + '@' + DOMAIN
        x['used_by'], x['used_at'], x['ip'] = user, int(time.time()), ip
        inv_save(lst)
    print('REG ok', user, ip, x['h'][:16], flush=True)
    s = Sess(user, pw)
    logged = False
    for attempt in range(3):          # почтовый сервер подхватывает новый ящик за секунду-другую
        try:
            await loop.run_in_executor(None, s.run, lambda c: c.noop())
            logged = True
            break
        except Exception:
            await asyncio.sleep(1.2)
    name = str(body.get('fullname', '')).strip()[:100]
    if name:
        save_prefs(user, {'name': name})
    r = web.json_response({'ok': True, 'user': user, 'login': logged})
    if GATE_HASH:                     # приглашённый получает пропуск на этом устройстве, сам пароль доступа ему не нужен
        r.set_cookie('mg', gate_cookie(), max_age=GATE_TTL, path=CPATH, httponly=True, secure=True, samesite='Strict')
    if logged:
        sid = secrets.token_urlsafe(32)
        SESS[sid] = s
        sess_store(sid, s)
        r.set_cookie('ms', sid, max_age=SESS_IDLE, path=CPATH, httponly=True, secure=True, samesite='Strict')
    return r


@routes.post(BASE + '/api/logout')
async def logout(request):
    s = SESS.pop(request.cookies.get('ms', ''), None)
    if s:
        s.close()
    sess_drop(request.cookies.get('ms', ''))
    r = web.json_response({'ok': True})
    r.del_cookie('ms', path=CPATH)
    return r


@routes.get(BASE + '/api/folders')
async def folders(request):
    s = need(request)
    return web.json_response({'folders': await io(s, lambda c: list_folders(c, s))})


@routes.get(BASE + '/api/messages')
async def messages(request):
    s = need(request)
    folder = qfolder(request)
    flt = request.query.get('filter', '')
    q = request.query.get('q', '')[:100]
    offset = max(0, int(request.query.get('offset', '0') or 0))
    limit = min(100, max(1, int(request.query.get('limit', '40') or 40)))
    if request.query.get('fresh'):
        s.cache.clear()
    deep = request.query.get('deep') == '1'
    return web.json_response(await io(s, lambda c: list_messages(c, s, folder, flt, q, offset, limit, deep)))


@routes.get(BASE + '/api/message')
async def message(request):
    s = need(request)
    folder = qfolder(request)
    uid = int(request.query['uid'])
    img = request.query.get('images') == '1' or bool(load_prefs(s.user).get('images'))
    return web.json_response(await io(s, lambda c: read_message(c, s, folder, uid, img)))


@routes.get(BASE + '/api/img')
async def img(request):
    need(request)
    url, key = request.query.get('u', ''), request.query.get('k', '')
    if not url or len(url) > 4000 or not hmac.compare_digest(key, img_sig(url)):
        raise web.HTTPForbidden()
    try:
        async with IMG_SEM:
            got = await img_fetch(url)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        got = None
    if not got:
        raise web.HTTPNotFound()
    return web.Response(body=got[1], headers={
        'Content-Type': got[0], 'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "sandbox; default-src 'none'", 'Cache-Control': 'private, max-age=86400'})


@routes.get(BASE + '/api/att')
async def att(request):
    s = need(request)
    folder = qfolder(request)
    uid, idx = int(request.query['uid']), int(request.query['i'])

    def f(c):
        raw, _, _ = get_raw(c, s, folder, uid)
        return next((p for p in parse_message(raw)[3] if p['i'] == idx), None)
    p = await io(s, f)
    if not p:
        raise web.HTTPNotFound()
    inline = request.query.get('inline') == '1' and p['type'] in SAFE_INLINE | {'application/pdf'}
    name = re.sub(r'[\r\n"\\/]', '_', p['name'])[:180] or 'file'
    return web.Response(body=p['data'], headers={
        'Content-Type': p['type'] if inline else 'application/octet-stream',
        'Content-Disposition': "%s; filename*=UTF-8''%s" % ('inline' if inline else 'attachment', quote(name)),
        'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "sandbox; default-src 'none'",
        'Cache-Control': 'private, max-age=300'})


def uids_of(body):
    u = body.get('uids') or []
    if not isinstance(u, list) or not u or len(u) > 2000:
        raise web.HTTPBadRequest()
    return [int(x) for x in u]


def do_move(c, folder, uids, dest):
    c.select_folder(folder)
    try:
        c.move(uids, dest)
    except Exception:
        c.copy(uids, dest)
        c.add_flags(uids, [b'\\Deleted'])
        try:
            c.uid_expunge(uids)
        except Exception:
            c.expunge()


@routes.post(BASE + '/api/flags')
async def flags(request):
    s = need(request)
    b = await request.json()
    uids = uids_of(b)
    flag = {'seen': b'\\Seen', 'flagged': b'\\Flagged'}.get(b.get('flag'))
    if not flag:
        raise web.HTTPBadRequest()

    def f(c):
        c.select_folder(str(b.get('folder') or 'INBOX'))
        (c.add_flags if b.get('on') else c.remove_flags)(uids, [flag])
        s.cache.clear()
        s.raw.clear()
    await io(s, f)
    return web.json_response({'ok': True})


@routes.post(BASE + '/api/move')
async def move(request):
    s = need(request)
    b = await request.json()
    uids = uids_of(b)
    folder = str(b.get('folder') or 'INBOX')

    def f(c):
        role = b.get('role')
        dest = role_folder(c, s, role) if role in ROLES else str(b.get('to') or '')
        if not dest or dest == folder:
            raise web.HTTPBadRequest()
        do_move(c, folder, uids, dest)
        s.cache.clear()
        s.raw.clear()
    await io(s, f)
    return web.json_response({'ok': True})


@routes.post(BASE + '/api/delete')
async def delete(request):
    s = need(request)
    b = await request.json()
    uids = uids_of(b)
    folder = str(b.get('folder') or 'INBOX')

    def f(c):
        trash = role_folder(c, s, 'trash')
        if folder in (trash, role_folder(c, s, 'junk'), role_folder(c, s, 'drafts')) or b.get('forever'):
            c.select_folder(folder)
            c.add_flags(uids, [b'\\Deleted'])
            try:
                c.uid_expunge(uids)
            except Exception:
                c.expunge()
        else:
            do_move(c, folder, uids, trash)
        s.cache.clear()
        s.raw.clear()
    await io(s, f)
    return web.json_response({'ok': True})


@routes.post(BASE + '/api/prefs')
async def prefs(request):
    s = need(request)
    return web.json_response({'prefs': save_prefs(s.user, await request.json())})


@routes.get(BASE + '/api/contacts')
async def contacts(request):
    s = need(request)

    def go(c):
        d = load_contacts(s.user)
        if d is None:
            d = seed_contacts(c, s)
            with CT_LOCK:
                if load_contacts(s.user) is None:
                    save_contacts(s.user, d)
        return d
    d = await io(s, go)
    items = sorted(d.values(), key=lambda x: (-x.get('t', 0), -x.get('c', 0)))
    return web.json_response({'items': [{'email': x['e'], 'name': x.get('n', '')} for x in items]})


@routes.post(BASE + '/api/contacts/forget')
async def contacts_forget(request):
    s = need(request)
    addr = str((await request.json()).get('email') or '').strip().lower()
    with CT_LOCK:
        d = load_contacts(s.user)
        if d and d.pop(addr, None):
            save_contacts(s.user, d)
    return web.json_response({'ok': True})


# ---------- отправка и черновики ----------
def split_addrs(v):
    out = []
    for n, a in getaddresses([v or '']):
        a = a.strip()
        if a and re.fullmatch(ADDR_RE, a):
            out.append((n, a))
        elif a:
            raise ValueError(a)
    return out


def build(sess, f, files, fwd_parts):
    pr = load_prefs(sess.user)
    m = EmailMessage(policy=policy.SMTP)
    m['From'] = formataddr((pr.get('name', ''), sess.user))
    rcpt = []
    for h in ('To', 'Cc', 'Bcc'):
        lst = split_addrs(f.get(h.lower(), ''))
        if lst:
            m[h] = ', '.join(formataddr(x) for x in lst)
            rcpt += [a for _, a in lst]
    m['Subject'] = (f.get('subject') or '').replace('\r', ' ').replace('\n', ' ')[:500]
    m['Date'] = formatdate(localtime=True)
    m['Message-ID'] = make_msgid(domain=DOMAIN)
    for h, k in (('In-Reply-To', 'in_reply_to'), ('References', 'references')):
        v = re.sub(r'[\r\n]+', ' ', f.get(k) or '').strip()
        if v:
            m[h] = v[:3000]
    m.set_content(f.get('text') or '', subtype='plain', charset='utf-8')
    for name, ctype, data in list(files) + list(fwd_parts):
        mt, st = (ctype or 'application/octet-stream').split('/', 1) if '/' in (ctype or '') else ('application', 'octet-stream')
        if mt in ('text', 'message', 'multipart'):
            mt, st = 'application', 'octet-stream'
        m.add_attachment(data, maintype=mt, subtype=st, filename=name)
    return m, rcpt


async def read_form(request):
    f, files, size = {}, [], 0
    reader = await request.multipart()
    async for part in reader:
        if part.filename:
            data = await part.read(decode=False)
            size += len(data)
            if size > MAX_SEND:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_SEND, actual_size=size)
            files.append((part.filename[:200], part.headers.get('Content-Type', ''), bytes(data)))
        else:
            f[part.name] = (await part.read(decode=True)).decode('utf-8', 'replace')
    return f, files


def fwd_from(c, sess, f):
    if not f.get('fwd_uid') or not f.get('fwd_parts'):
        return []
    raw, _, _ = get_raw(c, sess, f.get('fwd_folder') or 'INBOX', int(f['fwd_uid']))
    want = {int(x) for x in f['fwd_parts'].split(',') if x.strip().isdigit()}
    return [(p['name'], p['type'], p['data']) for p in parse_message(raw)[3] if p['i'] in want]


def drop_draft(c, sess, f):
    if f.get('draft_uid'):
        try:
            c.select_folder(role_folder(c, sess, 'drafts'))
            c.add_flags([int(f['draft_uid'])], [b'\\Deleted'])
            try:
                c.uid_expunge([int(f['draft_uid'])])
            except Exception:
                c.expunge()
        except Exception:
            pass


@routes.post(BASE + '/api/send')
async def send(request):
    s = need(request)
    f, files = await read_form(request)

    def go(c):
        try:
            m, rcpt = build(s, f, files, fwd_from(c, s, f))
        except ValueError as e:
            return {'error': 'Не похоже на адрес: %s' % e}
        if not rcpt:
            return {'error': 'Укажите, кому отправить письмо'}
        raw = m.as_bytes()
        if len(raw) > 24 * 1024 * 1024:
            return {'error': 'Письмо с файлами больше 18 МБ - уменьшите вложения'}
        try:
            smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=60, context=TLS) if SMTP_TLS == 'ssl' \
                else smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=60)
            with smtp as sm:
                if SMTP_TLS == 'starttls':
                    sm.starttls(context=TLS)
                sm.login(s.user, s.pw)
                refused = sm.send_message(m, from_addr=s.user, to_addrs=rcpt)
        except smtplib.SMTPRecipientsRefused as e:
            return {'error': 'Сервер не принял адреса: ' + ', '.join(e.recipients)}
        except smtplib.SMTPException as e:
            return {'error': 'Не удалось отправить: ' + str(e)[:200]}
        del m['Bcc']
        warn = None
        copy = m.as_bytes()
        for attempt in (0, 1):      # письмо уже ушло: при сбое копию кладём ещё раз через новое соединение
            try:
                sent = role_folder(c, s, 'sent')
                mid = str(m['Message-ID'] or '').strip()
                dup = False
                if attempt and mid:     # первая попытка могла дойти, а оборваться уже на ответе сервера
                    c.select_folder(sent, readonly=True)
                    dup = bool(c.search(['HEADER', 'Message-ID', mid]))
                if not dup:
                    c.append(sent, copy, flags=[b'\\Seen'])
                warn = None
                break
            except Exception as e:
                print('ERR sent copy', attempt, type(e).__name__, str(e)[:300], flush=True)
                warn = 'Письмо ушло, но копию в «Отправленные» положить не удалось'
                try:
                    s.close()
                    s.roles = {}
                    c = s.connect()
                except Exception as e2:
                    print('ERR sent copy reconnect', type(e2).__name__, str(e2)[:200], flush=True)
                    break
        if f.get('reply_uid'):
            try:
                c.select_folder(f.get('reply_folder') or 'INBOX')
                c.add_flags([int(f['reply_uid'])], [b'\\Answered'])
            except Exception:
                pass
        drop_draft(c, s, f)
        s.cache.clear()
        try:
            note_contacts(c, s, [x for h in ('to', 'cc', 'bcc') for x in split_addrs(f.get(h, ''))
                                   if x[1] not in (refused or {})])
        except Exception:
            pass
        return {'ok': True, 'warn': warn, 'refused': list(refused or {})}
    res = await io(s, go)
    return web.json_response(res, status=400 if res.get('error') else 200)


@routes.post(BASE + '/api/draft')
async def draft(request):
    s = need(request)
    f, files = await read_form(request)

    def go(c):
        try:
            m, _ = build(s, f, files, fwd_from(c, s, f))
        except ValueError:
            f2 = dict(f, to='', cc='', bcc='')
            m, _ = build(s, f2, files, [])
        folder = role_folder(c, s, 'drafts')
        raw = m.as_bytes()
        res = c.append(folder, raw, flags=[b'\\Seen', b'\\Draft'])
        uid = None
        mm = re.search(rb'APPENDUID \d+ (\d+)', res if isinstance(res, bytes) else str(res).encode())
        if mm:
            uid = int(mm.group(1))
        drop_draft(c, s, f)
        s.cache.clear()
        s.raw.clear()
        atts = [{k: p[k] for k in ('i', 'name', 'type', 'size')} for p in parse_message(raw)[3]]
        return {'ok': True, 'uid': uid, 'folder': folder, 'attachments': atts}
    return web.json_response(await io(s, go))


# ---------- страница и статика ----------
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self'; "
       "script-src 'self'; frame-src 'self' about:; object-src 'none'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'")


async def page(request, name='index.html'):
    import html
    page = (STATIC / name).read_text('utf-8').replace('{{V}}', VERSION) \
        .replace('{{BRAND}}', html.escape(BRAND, quote=True)).replace('{{DOMAIN}}', html.escape(DOMAIN, quote=True))
    return web.Response(text=page, content_type='text/html', headers={
        'Cache-Control': 'no-store', 'Content-Security-Policy': CSP, 'X-Frame-Options': 'DENY',
        'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
        'X-Robots-Tag': 'noindex, nofollow'})


async def index(request):
    return await page(request)


async def admin_page(request):
    if not ADMIN_HASH:
        raise web.HTTPNotFound()
    return await page(request, 'admin.html')


async def admin_redirect(request):
    raise web.HTTPFound(BASE + '/admin/')


async def redirect(request):
    raise web.HTTPFound(BASE + '/')


# без пароля доступа: сам пароль, состояние, приглашение (у него своя защита - ссылка) и страница администратора
OPEN_API = {BASE + '/api/gate', BASE + '/api/state', BASE + '/api/invite', BASE + '/api/register'}


@web.middleware
async def guard(request, handler):
    p = request.path
    if p.startswith(BASE + '/api/'):
        if request.method == 'POST':
            origin = request.headers.get('Origin')
            if request.headers.get('X-Requested-With') != 'glhf-mail' or (
                    origin and origin.split('://', 1)[-1] != request.host):
                return jerr(403, 'Запрос отклонён')
        if p not in OPEN_API and not p.startswith(BASE + '/api/admin/') and not gate_ok(request):
            return jerr(401, 'gate')
    try:
        resp = await handler(request)
    except web.HTTPException:
        raise
    except LoginError:                  # пароль ящика сменили - сохранённый вход больше не годится
        sid = request.cookies.get('ms', '')
        s = SESS.pop(sid, None)
        if s:
            s.close()
        sess_drop(sid)
        return jerr(401, 'login')
    except Exception as e:
        print('ERR', p, type(e).__name__, str(e)[:300], flush=True)
        return jerr(500, 'Что-то пошло не так. Попробуйте ещё раз.')
    if p.startswith(BASE + '/api/'):
        resp.headers.setdefault('Cache-Control', 'no-store')
    return resp


async def sweeper(app):
    async def loop():
        while True:
            await asyncio.sleep(600)
            now = time.time()
            for sid, s in list(SESS.items()):
                if now - s.last > SESS_IDLE:
                    s.close()
                    SESS.pop(sid, None)
                    sess_drop(sid)
                elif now - s.last > 900 and s.lock.acquire(blocking=False):
                    try:
                        s.close()          # простаивающее соединение с почтовым сервером закрываем
                    finally:
                        s.lock.release()
            try:
                for f in SESS_DIR.iterdir():
                    if now - f.stat().st_mtime > SESS_IDLE:
                        f.unlink()
            except OSError:
                pass
    t = asyncio.create_task(loop())
    yield
    t.cancel()


def make_app():
    app = web.Application(middlewares=[guard], client_max_size=26 * 1024 * 1024)
    app.add_routes(routes)
    if BASE:
        app.router.add_get(BASE, redirect)
    app.router.add_get(BASE + '/', index)
    app.router.add_get(BASE + '/admin', admin_redirect)
    app.router.add_get(BASE + '/admin/', admin_page)
    app.router.add_static(BASE + '/s/', STATIC, append_version=False)
    app.cleanup_ctx.append(sweeper)
    return app


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'hash':
        print(gate_hash(sys.argv[2]))
        sys.exit(0)
    if len(SECRET) < 16 or not DOMAIN:
        sys.exit('Задайте MAILUI_SECRET (случайная строка от 16 знаков) и MAILUI_DOMAIN (домен ящиков)')
    web.run_app(make_app(), host=LISTEN, port=PORT, access_log=None)
