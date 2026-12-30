"""Проверка всех действий под настоящим ящиком. Запускать на сервере, где работает glhf-mail:
   GP=<пароль доступа или пусто> MU=<ящик> MP=<пароль ящика> [URL=http://127.0.0.1:3002/mail] python3 tests/api_test.py
Шлёт письмо самому себе, проверяет все действия и убирает за собой. Трогает только свои письма (ищет их по метке)."""
import json, os, sys, time, urllib.request, uuid
A = os.environ.get('URL', 'http://127.0.0.1:3002/mail').rstrip('/') + '/api/'
GP, U, P = os.environ.get('GP', ''), os.environ['MU'], os.environ['MP']
ck = {}
def call(path, body=None, form=None, raw=False):
    h = {'X-Requested-With': 'glhf-mail', 'Cookie': '; '.join(f'{k}={v}' for k, v in ck.items())}
    data = None
    if body is not None:
        data = json.dumps(body).encode(); h['Content-Type'] = 'application/json'
    if form is not None:
        bd = uuid.uuid4().hex; parts = []
        for k, v in form:
            if isinstance(v, tuple):
                parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="{k}"; filename="{v[0]}"\r\nContent-Type: {v[1]}\r\n\r\n'.encode() + v[2] + b'\r\n')
            else:
                parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        data = b''.join(parts) + f'--{bd}--\r\n'.encode(); h['Content-Type'] = 'multipart/form-data; boundary=' + bd
    try:
        r = urllib.request.urlopen(urllib.request.Request(A + path, data=data, headers=h), timeout=90)
    except urllib.error.HTTPError as e:
        return {'_status': e.code, **json.loads(e.read() or b'{}')}
    for c in r.headers.get_all('Set-Cookie') or []:
        k, v = c.split(';')[0].split('=', 1); ck[k] = v
    return r.read() if raw else json.loads(r.read())
ok = lambda name, cond, extra='': print(('OK   ' if cond else 'FAIL ') + name, extra)
from urllib.parse import quote
if GP:
    ok('gate', call('gate', {'password': GP}).get('ok'))
ok('login', call('login', {'email': U, 'password': P}).get('ok'))
tag = 'проверка-' + uuid.uuid4().hex[:6]
blob = os.urandom(300000)
r = call('send', form=[('to', U), ('subject', 'Тест ' + tag), ('text', 'Привет!\nЭто проверка нового интерфейса.'), ('file', ('отчёт тест.bin', 'application/octet-stream', blob)), ('file', ('note.txt', 'text/plain', 'текст'.encode()))])
ok('send', r.get('ok'), r)
time.sleep(3)
lst = call('messages?folder=INBOX&fresh=1&q=' + quote(tag))
ok('search finds in INBOX', len(lst['items']) == 1, lst.get('total'))
m0 = lst['items'][0]; uid = m0['uid']
ok('list row', m0['attach'] and not m0['seen'] and 'Привет' in m0['preview'], m0)
ok('filter attach', any(i['uid'] == uid for i in call('messages?folder=INBOX&filter=attach&fresh=1')['items']))
ok('filter unread', any(i['uid'] == uid for i in call('messages?folder=INBOX&filter=unread&fresh=1')['items']))
m = call(f'message?folder=INBOX&uid={uid}')
ok('read', m['text'].startswith('Привет') and len(m['attachments']) == 2 and m['seen'], [a['name'] for a in m['attachments']])
a = m['attachments'][0]
ok('attachment bytes', call(f"att?folder=INBOX&uid={uid}&i={a['i']}", raw=True) == blob)
ok('star', call('flags', {'folder': 'INBOX', 'uids': [uid], 'flag': 'flagged', 'on': True}).get('ok') and any(i['uid'] == uid for i in call('messages?folder=INBOX&filter=flagged&fresh=1')['items']))
ok('unread', call('flags', {'folder': 'INBOX', 'uids': [uid], 'flag': 'seen', 'on': False}).get('ok') and not call('messages?folder=INBOX&fresh=1&q=' + quote(tag))['items'][0]['seen'])
sent = call('messages?folder=Sent&fresh=1&q=' + quote(tag))
ok('copy in Sent', len(sent['items']) == 1 and sent['items'][0]['seen'])
# ответ с пересылкой вложения из исходного письма
r = call('send', form=[('to', U), ('subject', 'Fwd: ' + tag), ('text', 'см. файл'), ('fwd_uid', str(uid)), ('fwd_folder', 'INBOX'), ('fwd_parts', str(a['i'])), ('reply_uid', str(uid)), ('reply_folder', 'INBOX'), ('in_reply_to', m['message_id'])])
ok('forward with original file', r.get('ok'), r)
time.sleep(3)
fw = [i for i in call('messages?folder=INBOX&fresh=1&q=' + quote(tag))['items'] if i['uid'] != uid]
ok('forward arrived with file', len(fw) == 1 and fw[0]['attach'])
ok('answered flag', [i for i in call('messages?folder=INBOX&fresh=1&q=' + quote(tag))['items'] if i['uid'] == uid][0]['answered'])
# черновики
d1 = call('draft', form=[('to', 'кто-то без адреса'), ('subject', 'Черновик ' + tag), ('text', 'набросок'), ('file', ('d.txt', 'text/plain', b'abc'))])
ok('draft saved', d1.get('uid') and len(d1['attachments']) == 1, d1)
d2 = call('draft', form=[('to', U), ('subject', 'Черновик2 ' + tag), ('text', 'набросок 2'), ('draft_uid', str(d1['uid'])), ('fwd_uid', str(d1['uid'])), ('fwd_folder', d1['folder']), ('fwd_parts', str(d1['attachments'][0]['i']))])
dl = call('messages?folder=Drafts&fresh=1&q=' + quote(tag))['items']
ok('draft replaced, file kept', d2.get('uid') and len(dl) == 1 and dl[0]['attach'] and 'Черновик2' in dl[0]['subject'], [x['subject'] for x in dl])
ok('draft delete', call('delete', {'folder': 'Drafts', 'uids': [d2['uid']]}).get('ok') and not call('messages?folder=Drafts&fresh=1&q=' + quote(tag))['items'])
# перенос, корзина, удаление
ok('move to Junk', call('move', {'folder': 'INBOX', 'uids': [uid], 'role': 'junk'}).get('ok'))
j = call('messages?folder=Junk&fresh=1&q=' + quote(tag))['items']
ok('in Junk', len(j) == 1)
ok('back to INBOX', call('move', {'folder': 'Junk', 'uids': [j[0]['uid']], 'role': 'inbox'}).get('ok'))
ids = [i['uid'] for i in call('messages?folder=INBOX&fresh=1&q=' + quote(tag))['items']]
ok('delete -> Trash', len(ids) == 2 and call('delete', {'folder': 'INBOX', 'uids': ids}).get('ok'))
t = [i['uid'] for i in call('messages?folder=Trash&fresh=1&q=' + quote(tag))['items']]      # только свои письма
ok('in Trash', len(t) == 2)
ok('delete forever', call('delete', {'folder': 'Trash', 'uids': t}).get('ok') and not call('messages?folder=Trash&fresh=1&q=' + quote(tag))['items'])
s = [i['uid'] for i in call('messages?folder=Sent&fresh=1&q=' + quote(tag))['items']]
ok('cleanup Sent', len(s) == 2 and call('delete', {'folder': 'Sent', 'uids': s, 'forever': True}).get('ok'))
pr = call('state').get('prefs') or {}
ok('prefs', call('prefs', {'theme': 'sea'}).get('prefs', {}).get('theme') == 'sea'
   and call('prefs', {'theme': pr.get('theme', 'glhf-dark')}).get('prefs') is not None)
ct = [x['email'].lower() for x in call('contacts')['items']]
ok('contacts remember recipient', U.lower() in ct, ct[:5])
ok('contacts forget', call('contacts/forget', {'email': U}).get('ok')
   and U.lower() not in [x['email'].lower() for x in call('contacts')['items']])
ok('bad address', call('send', form=[('to', 'не адрес'), ('subject', 'x'), ('text', 'x')]).get('_status') == 400)
f = {x['name']: (x['total'], x['unseen']) for x in call('folders')['folders']}
print('folders at end:', f)
ok('logout', call('logout', {}).get('ok') and call('folders').get('_status') == 401)
