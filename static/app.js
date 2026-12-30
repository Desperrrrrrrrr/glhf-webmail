'use strict';
(() => {
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const ico = n => `<svg><use href="#i-${n}"/></svg>`;
const root = $('#root'), layer = $('#layer');
const THEMES = {'glhf-dark': 'Тёмная', 'glhf-light': 'Светлая', 'sea': 'Морская', 'amber': 'Графит и янтарь'};
const TH_BG = {'glhf-dark': ['linear-gradient(135deg,#1a1e45,#2a1848)', '#1c2030'], 'glhf-light': ['linear-gradient(135deg,#4f6ff0,#8b5cf6)', '#fff'],
  'sea': ['linear-gradient(140deg,#0b5f7a,#19b39a)', '#fff'], 'amber': ['linear-gradient(135deg,#3a2a12,#111214)', '#28292e']};
const ROLE_RU = {inbox: 'Входящие', sent: 'Отправленные', drafts: 'Черновики', junk: 'Спам', trash: 'Корзина', archive: 'Архив'};
const GRAD = [['#34c38f', '#1e9e8a'], ['#6b8afd', '#8b5cf6'], ['#f6a623', '#f2703a'], ['#ff6b81', '#d6336c'], ['#55d0e0', '#2f8fd6'],
  ['#a77bde', '#7b5bd6'], ['#ff8a5c', '#ea4c89'], ['#8e96ad', '#5d6680'], ['#4fb0ff', '#3a6df0'], ['#9bd04f', '#4ea63c']];
const S = {user: null, prefs: {}, folders: [], folder: 'INBOX', filter: '', q: '', items: [], next: null, total: 0,
  cur: null, picks: new Set(), loading: false, seq: 0, deep: false, domain: document.body.dataset.domain || ''};
const BRAND = document.body.dataset.brand || 'Mail';

/* ---------- запросы ---------- */
async function api(path, opt = {}) {
  const o = {method: opt.method || (opt.body !== undefined || opt.form ? 'POST' : 'GET'), headers: {'X-Requested-With': 'glhf-mail'}, credentials: 'same-origin'};
  if (opt.form) o.body = opt.form;
  else if (opt.body !== undefined) { o.body = JSON.stringify(opt.body); o.headers['Content-Type'] = 'application/json'; }
  let r;
  try { r = await fetch('api/' + path, o); } catch (e) { throw new Error('Нет связи с сервером'); }
  let d = {};
  try { d = await r.json(); } catch (e) {}
  if (r.status === 401 && !opt.auth) { const kept = S.flush && S.flush(); S.flush = null; S.user = null; closeLayer(); boot(); throw new Error(kept ? 'Нужно войти заново. Письмо сохранено и откроется после входа' : 'Нужно войти заново'); }
  if (r.status === 413) throw new Error('Файлы слишком большие (вместе до 18 МБ)');
  if (!r.ok) throw new Error(d.error || 'Ошибка ' + r.status);
  return d;
}
const qs = o => Object.entries(o).filter(([, v]) => v !== '' && v != null).map(([k, v]) => k + '=' + encodeURIComponent(v)).join('&');

/* ---------- мелочи ---------- */
function toast(text, bad) {
  const t = document.createElement('div');
  t.className = 'toast' + (bad ? ' bad' : ''); t.textContent = text;
  $('#toasts').append(t);
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 300); }, bad ? 5000 : 2600);
}
function setTheme(t, save) {
  if (!THEMES[t]) t = 'glhf-dark';
  document.body.dataset.t = t;
  try { localStorage.setItem('glhf-mail-theme', t); } catch (e) {}
  if (save && S.user) { S.prefs.theme = t; api('prefs', {body: {theme: t}}).catch(() => {}); }
}
function hash(s) { let h = 0; for (const c of s) h = (h * 31 + c.charCodeAt(0)) >>> 0; return h; }
function ava(p, cls = '') {
  const name = (p && (p.name || p.email)) || '?';
  const w = name.replace(/[«»"'()<>]/g, '').trim().split(/[\s._@-]+/).filter(Boolean);
  const ini = ((w[0] || '?')[0] + (w.length > 1 && !(p.name === '' ) ? (w[1] || '')[0] || '' : '')).toUpperCase();
  const g = GRAD[hash((p && p.email || name).toLowerCase()) % GRAD.length];
  return `<div class="ava ${cls}" style="background:linear-gradient(135deg,${g[0]},${g[1]})">${esc(ini)}</div>`;
}
const MON = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];
const p2 = n => String(n).padStart(2, '0');
function when(ts, full) {
  if (!ts) return '';
  const d = new Date(ts * 1000), n = new Date();
  const hm = p2(d.getHours()) + ':' + p2(d.getMinutes());
  const day0 = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day0(n) - day0(d)) / 864e5);
  if (full) return (diff === 0 ? 'сегодня' : diff === 1 ? 'вчера' : d.getDate() + ' ' + MON[d.getMonth()] + (d.getFullYear() !== n.getFullYear() ? ' ' + d.getFullYear() : '')) + ', ' + hm;
  if (diff === 0) return hm;
  if (diff === 1) return 'Вчера';
  if (d.getFullYear() === n.getFullYear()) return d.getDate() + ' ' + MON[d.getMonth()];
  return p2(d.getDate()) + '.' + p2(d.getMonth() + 1) + '.' + String(d.getFullYear()).slice(2);
}
function size(n) { return n > 1048576 ? (n / 1048576).toFixed(1).replace('.', ',') + ' МБ' : n > 1024 ? Math.round(n / 1024) + ' КБ' : n + ' Б'; }
const who = p => p ? (p.name || p.email) : '';
const addr = p => p.name ? `${p.name} <${p.email}>` : p.email;
function fname(f) { return f.role ? ROLE_RU[f.role] : f.name; }
function curFolder() { return S.folders.find(f => f.name === S.folder) || {name: S.folder, role: S.folder === 'INBOX' ? 'inbox' : null, unseen: 0, total: 0}; }
function byRole(r) { return S.folders.find(f => f.role === r); }
function linkify(t) {
  return esc(t).replace(/(https?:\/\/[^\s<]+[^\s<.,;:!?)\]»"'])/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
}
function closeLayer() { layer.innerHTML = ''; }
function menu(anchor, html, onPick) {
  closeLayer();
  const m = document.createElement('div');
  m.className = 'menu scroll'; m.innerHTML = html;
  layer.append(m);
  const r = anchor.getBoundingClientRect(), w = m.offsetWidth, h = m.offsetHeight;
  let x = Math.min(r.left, innerWidth - w - 10), y = r.bottom + 6;
  if (r.left < 80 && innerWidth > 760) { x = r.right + 8; y = r.top; }
  if (y + h > innerHeight - 10) y = Math.max(10, r.top - h - 6);
  m.style.left = Math.max(10, x) + 'px'; m.style.top = y + 'px';
  m.addEventListener('click', e => { const b = e.target.closest('[data-v]'); if (b) { closeLayer(); onPick(b.dataset.v); } });
  setTimeout(() => document.addEventListener('pointerdown', function h(e) {
    if (!m.contains(e.target)) { if (m.isConnected) closeLayer(); document.removeEventListener('pointerdown', h); }
  }), 0);
}
function dialog(html, cls = '') {
  closeLayer();
  const s = document.createElement('div');
  s.className = 'shade'; s.innerHTML = `<div class="dlg ${cls}">${html}</div>`;
  layer.append(s);
  return s.firstChild;
}
function confirmBox(text, yes) {
  return new Promise(res => {
    const d = dialog(`<div class="dh">${esc(text)}</div><div class="df"><div class="sp"></div><button class="btn" data-a="n">Отмена</button><button class="btn pri" data-a="y">${esc(yes)}</button></div>`, 'sm');
    d.addEventListener('click', e => { const b = e.target.closest('[data-a]'); if (b) { closeLayer(); res(b.dataset.a === 'y'); } });
  });
}

/* ---------- вход ---------- */
function inviteToken() { const m = /^#invite=([\w-]{16,100})$/.exec(location.hash); return m ? m[1] : ''; }
function dropInvite() { try { history.replaceState(null, '', location.pathname + location.search); } catch (e) { location.hash = ''; } }
function goneScreen(text) {
  root.innerHTML = `<div class="auth"><div class="card"><div class="logo">${esc(BRAND)} <b>Почта</b></div><p>${esc(text)}</p><button class="big" id="to-login">На страницу входа</button></div></div>`;
  $('#to-login').onclick = () => { dropInvite(); boot(); };
}
function left(exp) {
  const m = Math.max(1, Math.round((exp * 1000 - Date.now()) / 60000));
  return m < 90 ? m + ' мин' : m < 2880 ? Math.round(m / 60) + ' ч' : Math.round(m / 1440) + ' дн';
}
function regScreen(token, inv) {
  document.body.classList.remove('reading');
  const dom = inv.domain || S.domain;
  root.innerHTML = `<div class="auth"><form class="card" autocomplete="off" novalidate>
   <div class="logo">${esc(BRAND)} <b>Почта</b></div>
   <p>Вас пригласили завести ящик. ${inv.name ? 'Придумайте пароль.' : 'Выберите имя и придумайте пароль.'} Ссылка действует ещё ${left(inv.exp)} и годится для одного ящика.</p>
   <label class="fld"><span>Имя ящика</span><div class="inp-sfx"><input class="inp" type="text" name="rn" maxlength="32" autocapitalize="off" spellcheck="false" autocomplete="off" placeholder="ivan.petrov" ${inv.name ? `value="${esc(inv.name)}" readonly` : 'autofocus'}><i>@${esc(dom)}</i></div></label>
   <label class="fld"><span>Как вас зовут <em>- увидят получатели, можно позже</em></span><input class="inp" type="text" name="fn" maxlength="100" autocomplete="name"></label>
   <label class="fld"><span>Пароль</span><input class="inp" type="password" name="p1" autocomplete="new-password" maxlength="128"></label>
   <label class="fld"><span>Пароль ещё раз</span><input class="inp" type="password" name="p2" autocomplete="new-password" maxlength="128"></label>
   <button class="big" type="submit">Создать ящик</button>
   <div class="err"></div></form></div>`;
  const f = $('form', root), err = t => { $('.err', f).textContent = t; f.classList.remove('shake'); void f.offsetWidth; f.classList.add('shake'); };
  f.rn.addEventListener('input', () => { const v = f.rn.value.toLowerCase().replace(/@.*$/, '').replace(/[^a-z0-9._-]/g, ''); if (v !== f.rn.value) f.rn.value = v; });
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const name = f.rn.value.trim();
    if (name.length < 3) return err('Имя ящика - от 3 знаков: латинские буквы, цифры, точка, дефис');
    if (f.p1.value.length < 8) return err('Пароль - от 8 знаков');
    if (f.p1.value !== f.p2.value) return err('Пароли не совпадают');
    const b = $('.big', f), old = b.innerHTML;
    b.disabled = true; b.innerHTML = '<div class="spin"></div>';
    let r, d = {};
    try {
      r = await fetch('api/register', {method: 'POST', credentials: 'same-origin', headers: {'X-Requested-With': 'glhf-mail', 'Content-Type': 'application/json'},
        body: JSON.stringify({token, name, fullname: f.fn.value.trim(), password: f.p1.value})});
      try { d = await r.json(); } catch (ex) {}
    } catch (ex) { b.disabled = false; b.innerHTML = old; return err('Нет связи с сервером'); }
    if (r.status === 410) return goneScreen(d.error || 'Ссылка больше не действует.');
    if (!r.ok) { b.disabled = false; b.innerHTML = old; return err(d.error || 'Ошибка ' + r.status); }
    dropInvite();
    if (d.login) { await boot(); toast('Ящик ' + d.user + ' создан'); }
    else authScreen('login', 'Ящик ' + d.user + ' создан - войдите');
  });
}
function authScreen(kind, note) {
  document.body.classList.remove('reading');
  const gate = kind === 'gate';
  root.innerHTML = `<div class="auth"><form class="card" autocomplete="on">
   <div class="logo">${esc(BRAND)} <b>Почта</b></div>
   <p>${gate ? 'Страница закрыта. Введите пароль доступа.' : 'Войдите адресом и паролем своего ящика.'}</p>
   ${gate ? `<label class="fld"><span>Пароль доступа</span><input class="inp" type="password" name="gp" autocomplete="off" autofocus required></label>`
    : `<label class="fld"><span>Адрес</span><input class="inp" type="text" name="username" autocomplete="username" placeholder="имя@${esc(S.domain)}" autocapitalize="off" spellcheck="false" autofocus required></label>
       <label class="fld"><span>Пароль</span><input class="inp" type="password" name="password" autocomplete="current-password" required></label>`}
   <button class="big" type="submit">${gate ? ico('lock') + 'Открыть' : 'Войти'}</button>
   <div class="err">${esc(note || '')}</div></form></div>`;
  const f = $('form', root);
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const b = $('.big', f), old = b.innerHTML;
    b.disabled = true; b.innerHTML = '<div class="spin"></div>';
    try {
      if (gate) await api('gate', {body: {password: f.gp.value}, auth: 1});
      else await api('login', {body: {email: f.username.value, password: f.password.value}, auth: 1});
      boot();
    } catch (err) {
      $('.err', f).textContent = err.message;
      f.classList.remove('shake'); void f.offsetWidth; f.classList.add('shake');
      b.disabled = false; b.innerHTML = old;
    }
  });
}

/* ---------- каркас ---------- */
function shell() {
  root.innerHTML = `<div class="app">
   <nav class="rail" id="rail"></nav>
   <header class="top"><div class="logo">${esc(BRAND)} <b>Почта</b></div><div class="crumb" id="crumb"></div><div class="sp"></div>
    <button class="tb" id="b-refresh" title="Проверить почту">${ico('refresh')}</button>
    <button class="tb" id="b-theme" title="Оформление">${ico('palette')}</button>
    <button class="me" id="b-me"><span>${esc(S.user)}</span>${ava({name: S.prefs.name, email: S.user})}</button></header>
   <main class="work">
    <section class="list">
     <div class="lh"><label class="search">${ico('search')}<input id="q" placeholder="Найти письмо или человека" autocomplete="off"><button class="ib" id="q-x" hidden title="Сбросить">${ico('x')}</button></label></div>
     <button class="compose" id="b-new">${ico('pen')}Написать письмо</button>
     <div class="chips" id="chips"></div>
     <div class="items scroll" id="items"></div>
     <div id="bulk"></div>
    </section>
    <section class="view" id="view"></section>
   </main></div>`;
  $('#b-new').onclick = () => compose({});
  $('#b-refresh').onclick = () => refresh(true);
  $('#b-theme').onclick = e => menu(e.currentTarget, '<div class="mh">Оформление</div>' + Object.entries(THEMES).map(([k, v]) =>
    `<button class="mi ${document.body.dataset.t === k ? 'act' : ''}" data-v="${k}"><i style="width:18px;height:18px;border-radius:6px;background:${TH_BG[k][0]};flex:none"></i><span>${v}</span></button>`).join(''), t => setTheme(t, true));
  $('#b-me').onclick = e => menu(e.currentTarget, `<div class="mh">${esc(S.user)}</div><button class="mi" data-v="set">${ico('gear')}<span>Настройки</span></button><button class="mi" data-v="out">${ico('out')}<span>Выйти</span></button>`,
    v => v === 'set' ? settings() : logout());
  let t;
  $('#q').addEventListener('input', e => { clearTimeout(t); t = setTimeout(() => { S.q = e.target.value.trim(); S.deep = false; $('#q-x').hidden = !S.q; loadList(); }, 350); });
  $('#q-x').onclick = () => { $('#q').value = ''; S.q = ''; S.deep = false; $('#q-x').hidden = true; loadList(); };
  let scrollTick = false;
  $('#items').addEventListener('scroll', e => {
    if (scrollTick) return;
    scrollTick = true;
    const el = e.currentTarget;
    requestAnimationFrame(() => {
      scrollTick = false;
      if (S.next != null && !S.loading && el.scrollTop + el.clientHeight > el.scrollHeight - 300) loadList(true);
    });
  }, { passive: true });
  $('#items').addEventListener('click', e => {
    const it = e.target.closest('.it'); if (!it) return;
    const uid = +it.dataset.uid;
    if (e.target.closest('.ava') || S.picks.size) { S.picks.has(uid) ? S.picks.delete(uid) : S.picks.add(uid); it.classList.toggle('pick', S.picks.has(uid)); bulkBar(); return; }
    openMessage(uid);
  });
  renderView();
}

function renderRail() {
  const btn = (f, icon) => `<button class="rb ${S.folder === f.name && S.filter !== 'flagged' ? 'act' : ''}" data-f="${esc(f.name)}" data-tip="${esc(fname(f))}">${ico(icon)}${f.unseen && f.role !== 'sent' && f.role !== 'trash' && f.role !== 'drafts' ? `<span class="cnt">${f.unseen > 99 ? '99+' : f.unseen}</span>` : f.role === 'drafts' && f.total ? `<span class="cnt" style="background:#7a829b">${f.total}</span>` : ''}</button>`;
  const r = k => byRole(k);
  const other = S.folders.filter(f => !['inbox', 'sent', 'drafts', 'junk', 'trash'].includes(f.role));
  $('#rail').innerHTML = `<div class="grp">
    ${r('inbox') ? btn(r('inbox'), 'inbox') : ''}
    <button class="rb ${S.filter === 'flagged' ? 'act' : ''}" data-star="1" data-tip="Важные">${ico('star')}</button>
    ${r('sent') ? btn(r('sent'), 'sent') : ''}${r('drafts') ? btn(r('drafts'), 'drafts') : ''}</div>
    ${r('junk') ? btn(r('junk'), 'junk').replace('class="rb', 'class="rb hid') : ''}${r('trash') ? btn(r('trash'), 'trash').replace('class="rb', 'class="rb hid') : ''}
    <button class="rb ${other.some(f => f.name === S.folder) ? 'act' : ''}" id="b-folders" data-tip="Все папки">${ico('folder')}</button>
    <div class="sp"></div><button class="rb hid" id="b-set" data-tip="Настройки">${ico('gear')}</button>`;
  $$('#rail [data-f]').forEach(b => b.onclick = () => openFolder(b.dataset.f));
  $('#rail [data-star]').onclick = () => { S.folder = (byRole('inbox') || {name: 'INBOX'}).name; S.filter = 'flagged'; afterFolder(); };
  $('#b-set').onclick = settings;
  $('#b-folders').onclick = e => menu(e.currentTarget, '<div class="mh">Папки</div>' + S.folders.map(f =>
    `<button class="mi ${f.name === S.folder ? 'act' : ''}" data-v="${esc(f.name)}">${ico(f.role && f.role !== 'archive' ? f.role : f.role || 'folder')}<span>${esc(fname(f))}</span><small>${f.unseen || ''}</small></button>`).join(''), openFolder);
  const f = curFolder();
  $('#crumb').textContent = S.filter === 'flagged' ? 'Важные' : fname(f);
  document.title = (byRole('inbox') && byRole('inbox').unseen ? `(${byRole('inbox').unseen}) ` : '') + BRAND + ' Почта';
}
function renderChips() {
  const f = curFolder();
  const c = [['', 'Все'], ['unread', 'Непрочитанные' + (f.unseen ? ' <b>' + f.unseen + '</b>' : '')], ['attach', 'С файлами'], ['flagged', 'Важные']];
  $('#chips').innerHTML = c.map(([k, v]) => `<button class="chip ${S.filter === k ? 'act' : ''}" data-k="${k}">${v}</button>`).join('');
  $$('#chips .chip').forEach(b => b.onclick = () => { S.filter = b.dataset.k; afterFolder(); });
}
function openFolder(name) { S.folder = name; S.filter = ''; afterFolder(); }
function afterFolder() { S.cur = null; S.picks.clear(); document.body.classList.remove('reading'); renderRail(); renderChips(); renderView(); bulkBar(); loadList(); }

async function loadFolders() {
  const d = await api('folders');
  S.folders = d.folders;
  if (!S.folders.some(f => f.name === S.folder)) S.folder = (byRole('inbox') || S.folders[0] || {name: 'INBOX'}).name;
  renderRail(); renderChips();
}

/* ---------- список ---------- */
function itemHtml(m) {
  const sent = ['sent', 'drafts'].includes(curFolder().role);
  const p = sent ? (m.to[0] || {name: '', email: '(без получателя)'}) : (m.from[0] || {name: '', email: '(неизвестно)'});
  return `<div class="it ${m.seen ? 'read' : ''} ${S.cur && S.cur.uid === m.uid ? 'sel' : ''} ${S.picks.has(m.uid) ? 'pick' : ''}" data-uid="${m.uid}">
   ${ava(p)}<div><div class="fr">${sent ? '<span style="opacity:.6;font-weight:400">Кому: </span>' : ''}${esc(who(p))}${m.to.length > 1 && sent ? ' и ещё ' + (m.to.length - 1) : ''}</div>
   <div class="sb">${esc(m.subject || '(без темы)')}</div><div class="pv">${m.attach ? '<svg class="clip"><use href="#i-clip"/></svg>' : ''}${esc(m.preview)}</div></div>
   <div><div class="tm">${when(m.ts)}</div>${m.flagged ? '<svg class="st"><use href="#i-starf"/></svg>' : !m.seen ? '<div class="un"></div>' : ''}</div></div>`;
}
const skeleton = n => Array(n).fill('<div class="sk"><i></i><div><b></b><b></b></div></div>').join('');
async function loadList(more, quiet) {
  const my = ++S.seq, box = $('#items');
  if (!box) return;
  S.loading = true;
  if (!more && !quiet) { box.innerHTML = skeleton(8); box.scrollTop = 0; }
  if (more) box.insertAdjacentHTML('beforeend', '<div class="more">Загружаю ещё…</div>');
  try {
    const d = await api('messages?' + qs({folder: S.folder, filter: S.filter, q: S.q, deep: S.q && S.deep ? 1 : '', offset: more ? S.next : 0, limit: 40, fresh: quiet || !more ? 1 : ''}));
    if (my !== S.seq) return;
    S.items = more ? S.items.concat(d.items) : d.items;
    S.next = d.next; S.total = d.total;
    if (more) { $('.more', box)?.remove(); box.insertAdjacentHTML('beforeend', d.items.map(itemHtml).join('')); }
    else if (!S.items.length) box.innerHTML = `<div class="empty">${ico(S.q ? 'search' : 'inbox')}<div>${S.q ? (S.deep ? 'Ничего не нашлось' : 'В именах, адресах и темах не нашлось') : S.filter ? 'Таких писем нет' : 'Здесь пока пусто'}</div>${deepBtn()}</div>`;
    else {
      const top = box.scrollTop;
      box.innerHTML = deepBtn() + S.items.map(itemHtml).join('');
      if (quiet) { box.scrollTop = top; $$('.it', box).forEach(e => e.style.animation = 'none'); }
    }
  } catch (e) { if (my === S.seq && !quiet) { box.innerHTML = `<div class="empty"><div>${esc(e.message)}</div></div>`; } }
  finally { if (my === S.seq) S.loading = false; }
  const db = $('#deep');
  if (db) db.onclick = () => { S.deep = true; loadList(); };
}
const deepBtn = () => S.q && !S.deep ? `<button class="deep" id="deep">${ico('search')}Искать ещё и в тексте писем</button>` : S.q ? '<div class="deep on">Искал и в тексте писем</div>' : '';
async function refresh(manual) {
  const b = $('#b-refresh');
  if (manual && b) b.classList.add('busy');
  try {
    await loadFolders();
    if (manual || ($('#items') && $('#items').scrollTop < 40 && S.items.length <= 40 && !S.picks.size)) await loadList(false, !manual);
  } catch (e) { if (manual) toast(e.message, true); }
  if (b) setTimeout(() => b.classList.remove('busy'), 400);
}
function bulkBar() {
  const box = $('#bulk'); if (!box) return;
  if (!S.picks.size) { box.innerHTML = ''; return; }
  box.innerHTML = `<div class="bulk"><b>Выбрано: ${S.picks.size}</b>
   <button class="ib" data-a="read" title="Прочитано">${ico('check')}</button><button class="ib" data-a="unread" title="Не прочитано">${ico('unread')}</button>
   <button class="ib" data-a="star" title="Важное">${ico('star')}</button><button class="ib" data-a="move" title="В папку">${ico('move')}</button>
   <button class="ib" data-a="del" title="Удалить">${ico('trash')}</button><button class="ib" data-a="x" title="Снять выбор">${ico('x')}</button></div>`;
  $$('[data-a]', box).forEach(b => b.onclick = e => {
    const uids = [...S.picks], a = b.dataset.a;
    if (a === 'x') { S.picks.clear(); $$('.it.pick').forEach(i => i.classList.remove('pick')); return bulkBar(); }
    if (a === 'move') return moveMenu(e.currentTarget, uids);
    act(a, uids);
  });
}

/* ---------- действия с письмами ---------- */
function dropFromList(uids) {
  const set = new Set(uids);
  $$('#items .it').forEach(el => { if (set.has(+el.dataset.uid)) { el.classList.add('gone'); setTimeout(() => el.remove(), 240); } });
  S.items = S.items.filter(m => !set.has(m.uid));
  uids.forEach(u => S.picks.delete(u));
  if (S.cur && set.has(S.cur.uid)) { S.cur = null; document.body.classList.remove('reading'); renderView(); }
  bulkBar();
  setTimeout(() => { if (!S.items.length) loadList(); loadFolders().catch(() => {}); }, 300);
}
function patch(uids, ch) {
  uids.forEach(u => {
    const m = S.items.find(x => x.uid === u); if (!m) return;
    Object.assign(m, ch);
    const el = $(`#items .it[data-uid="${u}"]`);
    if (el) { const t = document.createElement('div'); t.innerHTML = itemHtml(m); t.firstChild.style.animation = 'none'; el.replaceWith(t.firstChild); }
  });
  if (S.cur && uids.includes(S.cur.uid)) { Object.assign(S.cur, ch); renderHead(); }
}
async function act(a, uids) {
  const folder = S.folder;
  try {
    if (a === 'read' || a === 'unread') { await api('flags', {body: {folder, uids, flag: 'seen', on: a === 'read'}}); patch(uids, {seen: a === 'read'}); loadFolders().catch(() => {}); }
    else if (a === 'star' || a === 'unstar') { await api('flags', {body: {folder, uids, flag: 'flagged', on: a === 'star'}}); patch(uids, {flagged: a === 'star'}); if (S.filter === 'flagged' && a === 'unstar') dropFromList(uids); }
    else if (a === 'del') {
      const role = curFolder().role, forever = ['trash', 'junk', 'drafts'].includes(role);
      if (forever && !(await confirmBox(uids.length > 1 ? `Удалить ${uids.length} писем навсегда?` : 'Удалить письмо навсегда?', 'Удалить'))) return;
      await api('delete', {body: {folder, uids}}); dropFromList(uids); toast(forever ? 'Удалено' : 'Перенесено в корзину');
    } else if (a === 'spam') { await api('move', {body: {folder, uids, role: 'junk'}}); dropFromList(uids); toast('Перенесено в спам'); }
    else if (a === 'notspam') { await api('move', {body: {folder, uids, role: 'inbox'}}); dropFromList(uids); toast('Возвращено во входящие'); }
    if (S.picks.size && (a === 'read' || a === 'unread' || a === 'star')) { S.picks.clear(); $$('.it.pick').forEach(i => i.classList.remove('pick')); bulkBar(); }
  } catch (e) { toast(e.message, true); }
}
function moveMenu(anchor, uids) {
  menu(anchor, '<div class="mh">Перенести в папку</div>' + S.folders.filter(f => f.name !== S.folder && f.role !== 'drafts').map(f =>
    `<button class="mi" data-v="${esc(f.name)}">${ico(f.role || 'folder')}<span>${esc(fname(f))}</span></button>`).join(''), async to => {
    try { await api('move', {body: {folder: S.folder, uids, to}}); dropFromList(uids); toast('Перенесено'); } catch (e) { toast(e.message, true); }
  });
}

/* ---------- чтение ---------- */
function renderView() {
  const v = $('#view'); if (!v) return;
  if (!S.cur) {
    v.innerHTML = `<div class="hello">${ico('inbox')}<h2>${esc(S.filter === 'flagged' ? 'Важные' : fname(curFolder()))}</h2><div>Выберите письмо слева</div></div><a class="egg" href="https://gl-hf.ru/?utm_source=glhf-webmail" target="_blank" rel="noopener" title="Открыть сайт gl-hf.ru"><b>gl-hf.ru</b><i>good luck, have fun ↗</i></a>`;
    const egg = v.querySelector('.egg');
    if (egg) {
      let hoverStart = 0, dwell = 0;
      egg.addEventListener('mouseenter', () => { hoverStart = Date.now(); });
      egg.addEventListener('mouseleave', () => { if (hoverStart) { dwell += Date.now() - hoverStart; hoverStart = 0; } });
      egg.addEventListener('click', () => {
        const total = dwell + (hoverStart ? Date.now() - hoverStart : 0);
        const sec = Math.round(total / 100) / 10;
        egg.href = 'https://gl-hf.ru/?utm_source=glhf-webmail' + (sec > 0 ? '&utm_content=hover' + sec : '');
      });
    }
    return;
  }
}
function renderHead() {
  const m = S.cur, vh = $('#view .vh'); if (!m || !vh || m.loading) return;
  const role = curFolder().role;
  vh.innerHTML = `<button class="ib back" data-a="back" title="Назад">${ico('back')}</button>
   ${role === 'drafts' ? `<button class="btn pri" data-a="edit">${ico('pen')}<span class="lbl">Продолжить</span></button>` :
    `<button class="btn pri" data-a="reply">${ico('reply')}<span class="lbl">Ответить</span></button>
     ${m.to.length + m.cc.length > 1 ? `<button class="btn" data-a="replyall">${ico('replyall')}<span class="lbl">Всем</span></button>` : ''}
     <button class="btn" data-a="fwd">${ico('fwd')}<span class="lbl">Переслать</span></button>`}
   <div class="sp"></div>
   <button class="ib ${m.flagged ? 'on' : ''}" data-a="${m.flagged ? 'unstar' : 'star'}" title="${m.flagged ? 'Убрать из важных' : 'В важные'}">${ico(m.flagged ? 'starf' : 'star')}</button>
   <button class="ib" data-a="unread" title="Отметить непрочитанным">${ico('unread')}</button>
   <button class="ib" data-a="move" title="В папку">${ico('move')}</button>
   ${role === 'junk' ? `<button class="ib" data-a="notspam" title="Не спам">${ico('inbox')}</button>` : role !== 'drafts' && role !== 'sent' ? `<button class="ib" data-a="spam" title="Спам">${ico('junk')}</button>` : ''}
   <button class="ib" data-a="del" title="Удалить">${ico('trash')}</button>`;
  $$('[data-a]', vh).forEach(b => b.onclick = e => {
    const a = b.dataset.a;
    if (a === 'back') { document.body.classList.remove('reading'); S.cur = null; $$('.it.sel').forEach(i => i.classList.remove('sel')); return renderView(); }
    if (a === 'reply' || a === 'replyall' || a === 'fwd') return compose({mode: a, src: m});
    if (a === 'edit') return compose({mode: 'draft', src: m});
    if (a === 'move') return moveMenu(e.currentTarget, [m.uid]);
    act(a, [m.uid]);
  });
}
const EXT = {pdf: '#e5484d', doc: '#3a6df0', docx: '#3a6df0', xls: '#2f9e60', xlsx: '#2f9e60', csv: '#2f9e60', zip: '#8e6bd6', rar: '#8e6bd6', '7z': '#8e6bd6', png: '#ea4c89', jpg: '#ea4c89', jpeg: '#ea4c89', gif: '#ea4c89', webp: '#ea4c89', txt: '#7a829b', mp4: '#f2703a', mp3: '#f2703a', eml: '#6b8afd'};
function fileHtml(a, href, rm) {
  const ext = (a.name.split('.').pop() || '').toLowerCase().slice(0, 4);
  const inner = `<i style="background:${EXT[ext] || '#6b8afd'}">${esc(ext.toUpperCase() || '?')}</i><div>${esc(a.name)}<small>${size(a.size)}</small></div>`;
  return href ? `<a class="file" href="${href}" ${/^(png|jpe?g|gif|webp|pdf)$/.test(ext) ? 'target="_blank" rel="noopener"' : 'download'} title="${esc(a.name)}">${inner}</a>`
    : `<div class="file" title="${esc(a.name)}">${inner}<button class="rm" data-rm="${rm}" title="Убрать">${ico('x')}</button></div>`;
}
function frameDoc(html) {
  return `<!doctype html><html><head><meta charset="utf-8"><base target="_blank"><style>html{overflow-y:hidden}body{margin:0;padding:18px 20px;font:14.5px/1.55 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#1d2440;background:#fff;overflow-wrap:anywhere}img{max-width:100%;height:auto}table{max-width:100%}a{color:#4b63d6}blockquote{margin:8px 0 8px 4px;padding-left:12px;border-left:3px solid #d5d9ea;color:#5a6280}pre{white-space:pre-wrap}@media(max-width:520px){body{padding:12px 10px}}img[data-off]{display:inline-block;min-width:24px;min-height:24px;background:#eef0f7;border-radius:6px}</style></head><body>${html}</body></html>`;
}
async function openMessage(uid, images) {
  const v = $('#view'), row = S.items.find(m => m.uid === uid);
  S.cur = {uid, loading: true};
  $$('.it.sel').forEach(i => i.classList.remove('sel'));
  $(`#items .it[data-uid="${uid}"]`)?.classList.add('sel');
  document.body.classList.add('reading');
  if (!images) v.innerHTML = `<div class="vh"><button class="ib back" id="bk">${ico('back')}</button></div><div class="mail">${skeleton(1)}<div class="sk" style="grid-template-columns:1fr"><div><b></b><b></b><b style="margin-top:9px;width:70%"></b></div></div></div>`;
  $('#bk') && ($('#bk').onclick = () => { document.body.classList.remove('reading'); S.cur = null; renderView(); });
  let m;
  try { m = await api('message?' + qs({folder: S.folder, uid, images: images ? 1 : ''})); }
  catch (e) { if (S.cur && S.cur.uid === uid) { v.innerHTML = `<div class="hello"><div>${esc(e.message)}</div></div>`; } return; }
  if (!S.cur || S.cur.uid !== uid) return;
  S.cur = m;
  if (row && !row.seen) { patch([uid], {seen: true}); $(`#items .it[data-uid="${uid}"]`)?.classList.add('sel'); loadFolders().catch(() => {}); }
  const role = curFolder().role, p = m.from[0] || {name: '', email: ''};
  const rc = m.to.concat(m.cc).map(x => x.email === S.user ? 'мне' : who(x));
  v.innerHTML = `<div class="vh"></div><div class="mail scroll">
    <h1>${esc(m.subject || '(без темы)')}</h1>
    <div class="from">${ava(p)}<div><b>${esc(who(p))}</b><br><span>${esc(p.email)}${rc.length ? ' → ' + esc(rc.slice(0, 4).join(', ')) + (rc.length > 4 ? ' и ещё ' + (rc.length - 4) : '') : ''}</span></div><div class="sp"></div><span class="dt">${when(m.ts, true)}</span></div>
    ${m.html && m.ext_images && !m.images_shown ? `<div class="note">Картинки в письме скрыты, чтобы отправитель не узнал, что вы его открыли.<button class="btn" id="b-img">Показать</button></div>` : ''}
    ${m.html ? '<div class="paper"><iframe id="fr" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer"></iframe></div>' : `<div class="body txt">${linkify(m.text || '')}</div>`}
    ${m.attachments.length ? `<div class="att">${m.attachments.map(a => fileHtml(a, 'api/att?' + qs({folder: S.folder, uid, i: a.i}) + (/\.(png|jpe?g|gif|webp|pdf)$/i.test(a.name) ? '&inline=1' : ''))).join('')}</div>` : ''}
   </div>
   ${role === 'drafts' ? '' : `<div class="reply"><textarea id="qr" rows="1" placeholder="Быстрый ответ…"></textarea><button class="send" id="qs" title="Отправить">${ico('sent')}</button></div>`}`;
  renderHead();
  $('#b-img') && ($('#b-img').onclick = () => openMessage(uid, true));
  const fr = $('#fr');
  if (fr) {
    const fit = () => { try { const d = fr.contentDocument; if (d && d.body) fr.style.height = Math.max(80, d.documentElement.scrollHeight) + 'px'; } catch (e) {} };
    fr.addEventListener('load', () => { fit(); try { new ResizeObserver(fit).observe(fr.contentDocument.body); $$('img', fr.contentDocument).forEach(i => i.addEventListener('load', fit)); } catch (e) {} setTimeout(fit, 400); });
    fr.srcdoc = frameDoc(m.html);
  }
  const qr = $('#qr');
  if (qr) {
    const qk = 'glhf-mail-quick:' + S.user + ':' + m.folder + ':' + uid, grow = () => { qr.style.height = '38px'; qr.style.height = Math.min(180, qr.scrollHeight) + 'px'; };
    const was = LS.get(qk); if (was) { qr.value = was; grow(); }
    qr.addEventListener('input', () => { grow(); qr.value.trim() ? LS.set(qk, qr.value) : LS.del(qk); });
    qr.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) $('#qs').click(); });
    $('#qs').onclick = async () => {
      const text = qr.value.trim(); if (!text) return qr.focus();
      const d = draftFrom('reply', m); d.text = text + sign() + d.quote;
      $('#qs').disabled = true;
      try { await sendMail(d, []); qr.value = ''; LS.del(qk); qr.style.height = '38px'; toast('Ответ отправлен'); patch([uid], {answered: true}); }
      catch (e) { toast(e.message, true); }
      $('#qs').disabled = false;
    };
  }
}

/* ---------- новое письмо ---------- */
const sign = () => S.prefs.signature ? '\n\n-- \n' + S.prefs.signature : '';
function plain(m) {
  if (m.text && m.text.trim()) return m.text.trim();
  if (!m.html) return '';
  const d = new DOMParser().parseFromString(m.html.replace(/<(br|\/p|\/div|\/tr|\/h\d|\/li)\b[^>]*>/gi, '$&\n'), 'text/html');
  $$('style', d).forEach(s => s.remove());
  return (d.body.textContent || '').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}
function draftFrom(mode, m) {
  const re = (p, s) => new RegExp('^' + p + ':', 'i').test(s || '') ? s : p + ': ' + (s || '');
  const from = m.from[0] || {name: '', email: ''};
  const head = `${when(m.ts, true)}, ${addr(from)}:`;
  const d = {to: '', cc: '', bcc: '', subject: '', text: '', quote: '', fwd: []};
  if (mode === 'draft') return {...d, to: m.to.map(addr).join(', '), cc: m.cc.map(addr).join(', '), bcc: (m.bcc || []).map(addr).join(', '), subject: m.subject, text: m.text || '', draft_uid: m.uid, fwd: m.attachments.slice(), fwd_uid: m.uid, fwd_folder: m.folder};
  if (mode === 'fwd') {
    d.subject = re('Fwd', m.subject);
    d.quote = `\n\n-------- Пересылаемое письмо --------\nОт: ${addr(from)}\nДата: ${when(m.ts, true)}\nТема: ${m.subject}\nКому: ${m.to.map(addr).join(', ')}\n\n${plain(m)}`;
    d.fwd = m.attachments.slice(); d.fwd_uid = m.uid; d.fwd_folder = m.folder;
    return d;
  }
  const back = m.reply_to.length ? m.reply_to : m.from;
  d.to = back.map(addr).join(', ');
  if (mode === 'replyall') d.cc = m.to.concat(m.cc).filter(x => x.email.toLowerCase() !== S.user && !back.some(b => b.email === x.email)).map(addr).join(', ');
  d.subject = re('Re', m.subject);
  d.quote = `\n\n${head}\n` + plain(m).split('\n').map(l => '> ' + l).join('\n');
  d.in_reply_to = m.message_id; d.references = (m.references + ' ' + m.message_id).trim();
  d.reply_uid = m.uid; d.reply_folder = m.folder;
  return d;
}
function formOf(d, files) {
  const f = new FormData();
  for (const k of ['to', 'cc', 'bcc', 'subject', 'text', 'in_reply_to', 'references', 'reply_uid', 'reply_folder', 'draft_uid', 'fwd_uid', 'fwd_folder']) if (d[k] != null && d[k] !== '') f.append(k, d[k]);
  if (d.fwd && d.fwd.length) f.append('fwd_parts', d.fwd.map(a => a.i).join(','));
  files.forEach(x => f.append('file', x, x.name));
  return f;
}
async function sendMail(d, files) {
  const r = await api('send', {form: formOf(d, files)});
  if (r.warn) toast(r.warn, true);
  loadFolders().catch(() => {});
  if (['sent', 'drafts'].includes(curFolder().role)) loadList(false, true);
  return r;
}
/* ---------- недописанное письмо хранится в браузере, пока не отправлено или не убрано в черновики ---------- */
const draftKey = () => 'glhf-mail-draft:' + (S.user || '');
const LS = {
  get(k) { try { return JSON.parse(localStorage.getItem(k) || 'null'); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (e) { return false; } },
  del(k) { try { localStorage.removeItem(k); } catch (e) {} },
};
function restoreDraft() {
  const v = LS.get(draftKey());
  if (!v || layer.firstChild) return;
  if (Date.now() - (v.ts || 0) > 30 * 86400e3) return LS.del(draftKey());
  compose({mode: 'local', src: v});
  toast('Открыл письмо, которое вы не дописали' + (v.files ? '. Файлы нужно прикрепить заново' : ''));
}
/* ---------- подсказка адресов ---------- */
let CT = null;
async function loadContacts() {
  if (!CT) { try { CT = (await api('contacts')).items || []; } catch (e) { return []; } }
  return CT;
}
function suggest(inp, host) {
  let box = null, items = [], act = 0;
  const caret = () => inp.selectionStart ?? inp.value.length;
  const tok = () => { const v = inp.value.slice(0, caret()), i = Math.max(v.lastIndexOf(','), v.lastIndexOf(';')) + 1; return {from: i, text: v.slice(i).trim().toLowerCase()}; };
  const hide = () => { if (box) box.remove(); box = null; items = []; };
  const mark = () => $$('.si', box).forEach((el, i) => el.classList.toggle('on', i === act));
  const pick = c => {
    const head = inp.value.slice(0, tok().from), tail = inp.value.slice(caret()).replace(/^[^,;]*[,;]?\s*/, '');
    const start = head + (head ? ' ' : '') + c.email + ', ';
    inp.value = start + tail; inp.setSelectionRange(start.length, start.length);
    hide(); inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const show = () => {
    const t = tok().text;
    if (!t || !CT || document.activeElement !== inp) return hide();
    const have = new Set(inp.value.toLowerCase().split(/[,;]/).map(x => (x.match(/[^\s<>"]+@[^\s<>"]+/) || [''])[0]));
    const rank = c => { const e = c.email.toLowerCase(), n = (c.name || '').toLowerCase(); return e.startsWith(t) ? 0 : n.startsWith(t) ? 1 : e.includes('@' + t) || n.includes(' ' + t) ? 2 : e.includes(t) || n.includes(t) ? 3 : 9; };
    items = CT.filter(c => !have.has(c.email.toLowerCase())).map((c, i) => [rank(c), i, c]).filter(x => x[0] < 9).sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, 6).map(x => x[2]);
    if (!items.length) return hide();
    if (!box) { box = document.createElement('div'); box.className = 'sug'; host.append(box); }
    act = 0;
    box.innerHTML = items.map((c, i) => `<div class="si" data-i="${i}">${ava(c)}<div class="st"><div class="sn">${esc(c.name || c.email)}</div>${c.name ? `<div class="se">${esc(c.email)}</div>` : ''}</div><button class="sx" type="button" title="Больше не подсказывать этот адрес">${ico('x')}</button></div>`).join('');
    const r = inp.getBoundingClientRect(), w = Math.min(Math.max(r.width, 260), 440, innerWidth - 20);
    box.style.width = w + 'px'; box.style.left = Math.max(10, Math.min(r.left - 8, innerWidth - w - 10)) + 'px'; box.style.top = r.bottom + 4 + 'px';
    mark();
    box.onpointermove = e => { const el = e.target.closest('.si'); if (el && +el.dataset.i !== act) { act = +el.dataset.i; mark(); } };
    box.onpointerdown = e => {
      e.preventDefault();
      const el = e.target.closest('.si'); if (!el) return;
      const c = items[+el.dataset.i];
      if (e.target.closest('.sx')) { CT = CT.filter(x => x !== c); api('contacts/forget', {body: {email: c.email}}).catch(() => {}); return show(); }
      pick(c);
    };
  };
  inp.addEventListener('input', show);
  inp.addEventListener('blur', hide);
  inp.addEventListener('keydown', e => {
    if (!box) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); act = (act + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length; mark(); }
    else if ((e.key === 'Enter' || e.key === 'Tab') && !e.ctrlKey && !e.metaKey && !e.shiftKey) { e.preventDefault(); e.stopPropagation(); pick(items[act]); }
    else if (e.key === 'Escape') { e.stopPropagation(); hide(); }
  });
  return hide;
}
function compose({mode, src}) {
  const local = mode === 'local';
  const d = local ? {to: '', cc: '', bcc: '', subject: '', text: '', quote: '', ...src, fwd: src.fwd || []} : mode ? draftFrom(mode, src) : {to: '', cc: '', bcc: '', subject: '', text: '', quote: '', fwd: []};
  if (mode !== 'draft' && !local) d.text = sign() + (d.quote || '');
  if (!local) d.kind = mode || '';
  let files = [], sent = false, dirty = local, over = false, lt = 0;
  const lkey = draftKey();
  const dl = dialog(`<div class="dh">${d.kind === 'fwd' ? 'Пересылка' : d.kind === 'draft' ? 'Черновик' : d.kind ? 'Ответ' : 'Новое письмо'}<div class="sp"></div><button class="ib" data-a="close" title="Закрыть">${ico('x')}</button></div>
   <div class="db scroll">
    <div class="row"><label>Кому</label><input id="c-to" autocomplete="off" spellcheck="false" inputmode="email"><button class="lnk" id="c-more" type="button">Копия</button></div>
    <div class="row" id="r-cc" hidden><label>Копия</label><input id="c-cc" autocomplete="off" spellcheck="false"></div>
    <div class="row" id="r-bcc" hidden><label>Скрытая</label><input id="c-bcc" autocomplete="off" spellcheck="false"></div>
    <div class="row"><label>Тема</label><input id="c-sub" autocomplete="off"></div>
    <textarea class="ctext scroll" id="c-text" placeholder="Текст письма"></textarea>
    <div class="att" id="c-att" style="margin:0 0 8px"></div>
   </div>
   <div class="df"><button class="btn pri" data-a="send">${ico('sent')}Отправить</button><button class="btn" data-a="file">${ico('clip')}<span class="lbl">Прикрепить</span></button>
    <div class="sp"></div><button class="btn" data-a="save">${ico('drafts')}<span class="lbl">В черновики</span></button><button class="ib" data-a="drop" title="Удалить черновик">${ico('trash')}</button>
    <input type="file" id="c-file" multiple hidden></div>`, 'full');
  const g = id => $('#' + id, dl);
  g('c-to').value = d.to; g('c-cc').value = d.cc; g('c-bcc').value = d.bcc; g('c-sub').value = d.subject; g('c-text').value = d.text;
  if (d.cc || d.bcc) { g('r-cc').hidden = g('r-bcc').hidden = false; g('c-more').hidden = true; }
  g('c-more').onclick = () => { g('r-cc').hidden = g('r-bcc').hidden = false; g('c-more').hidden = true; g('c-cc').focus(); };
  const keepNow = () => {
    clearTimeout(lt);
    if (over || !dirty || !dl.isConnected) return false;
    const c = collect();
    if (!(c.to || c.subject || c.text.replace(sign(), '').trim() || files.length || c.fwd.length)) { LS.del(lkey); return false; }
    return LS.set(lkey, {...c, quote: '', files: files.length, ts: Date.now()});
  };
  const keep = () => { clearTimeout(lt); lt = setTimeout(keepNow, 400); };
  const forget = () => { over = true; clearTimeout(lt); LS.del(lkey); if (S.flush === keepNow) S.flush = null; };
  S.flush = keepNow;
  dl.addEventListener('input', () => { dirty = true; keep(); });
  loadContacts();
  const hides = ['c-to', 'c-cc', 'c-bcc'].map(id => suggest(g(id), dl.parentNode));
  $('.db', dl).addEventListener('scroll', () => hides.forEach(h => h()));
  const drawAtt = () => {
    g('c-att').innerHTML = d.fwd.map((a, i) => fileHtml(a, null, 'w' + i)).join('') + files.map((f, i) => fileHtml({name: f.name, size: f.size}, null, 'f' + i)).join('');
    $$('[data-rm]', dl).forEach(b => b.onclick = () => { const k = b.dataset.rm; (k[0] === 'w' ? d.fwd : files).splice(+k.slice(1), 1); drawAtt(); });
  };
  const addFiles = list => {
    for (const f of list) files.push(f);
    if (files.reduce((s, f) => s + f.size, 0) > 18 * 1048576) { toast('Файлы вместе больше 18 МБ - часть придётся убрать', true); }
    dirty = true; drawAtt(); keep();
  };
  g('c-file').onchange = e => { addFiles(e.target.files); e.target.value = ''; };
  dl.addEventListener('dragover', e => e.preventDefault());
  dl.addEventListener('drop', e => { e.preventDefault(); if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files); });
  drawAtt();
  setTimeout(() => { const t = g('c-text'); if (d.to) { t.focus(); t.setSelectionRange(0, 0); t.scrollTop = 0; } else g('c-to').focus(); }, 60);
  const collect = () => ({...d, to: g('c-to').value, cc: g('c-cc').value, bcc: g('c-bcc').value, subject: g('c-sub').value, text: g('c-text').value});
  const saveDraft = async quiet => {
    const c = collect();
    try {
      const r = await api('draft', {form: formOf(c, files)});
      d.draft_uid = r.uid; dirty = false;
      if (r.uid && r.attachments) { d.fwd = r.attachments; d.fwd_uid = r.uid; d.fwd_folder = r.folder; files = []; drawAtt(); }
      if (!quiet) toast(files.length || d.fwd.length ? 'Черновик сохранён вместе с файлами' : 'Сохранено в черновиках');
      loadFolders().catch(() => {}); if (curFolder().role === 'drafts') loadList(false, true);
      if (dl.isConnected) { dirty = true; keepNow(); }
      return true;
    } catch (e) { toast(e.message, true); return false; }
  };
  const close = async () => {
    const c = collect();
    const has = dirty && (c.to || c.subject || c.text.replace(sign(), '').trim() || files.length);
    if (sent || !has) { forget(); return closeLayer(); }
    keepNow(); over = true; if (S.flush === keepNow) S.flush = null;
    closeLayer();
    if (await saveDraft(true)) { LS.del(lkey); toast('Письмо сохранено в черновиках'); }   // не вышло - копия в браузере остаётся
  };
  dl.parentNode.addEventListener('pointerdown', e => { if (e.target === dl.parentNode) close(); });
  dl.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) $('[data-a=send]', dl).click(); });
  dl.addEventListener('click', async e => {
    const b = e.target.closest('[data-a]'); if (!b) return;
    const a = b.dataset.a;
    if (a === 'close') return close();
    if (a === 'file') return g('c-file').click();
    if (a === 'save') return saveDraft();
    if (a === 'drop') {
      if (d.draft_uid) { try { await api('delete', {body: {folder: (byRole('drafts') || {name: 'Drafts'}).name, uids: [d.draft_uid]}}); } catch (e) {} if (curFolder().role === 'drafts') dropFromList([d.draft_uid]); loadFolders().catch(() => {}); }
      sent = true; forget(); return closeLayer();
    }
    if (a === 'send') {
      const c = collect();
      if (!c.to.trim() && !c.cc.trim() && !c.bcc.trim()) { toast('Укажите, кому отправить письмо', true); return g('c-to').focus(); }
      if (!c.subject.trim() && !(await confirmKeep('Отправить письмо без темы?'))) return;
      const old = b.innerHTML; b.disabled = true; b.innerHTML = '<div class="spin"></div>Отправляю…';
      try {
        await sendMail(c, files); sent = true; CT = null; forget(); closeLayer(); toast('Письмо отправлено');
        if (d.kind === 'draft' && d.draft_uid && curFolder().role === 'drafts') dropFromList([d.draft_uid]);
        if (d.reply_uid && (d.kind === 'reply' || d.kind === 'replyall')) patch([d.reply_uid], {answered: true});
      } catch (err) { toast(err.message, true); b.disabled = false; b.innerHTML = old; }
    }
  });
  function confirmKeep(text) { return Promise.resolve(window.confirm(text)); }
}

/* ---------- настройки ---------- */
function settings() {
  const dl = dialog(`<div class="dh">Настройки<div class="sp"></div><button class="ib" data-a="close">${ico('x')}</button></div>
   <div class="db scroll">
    <div class="fld"><span>Оформление</span></div>
    <div class="themes">${Object.entries(THEMES).map(([k, v]) => `<button class="th ${document.body.dataset.t === k ? 'act' : ''}" data-t="${k}"><i style="background:${TH_BG[k][0]};--p:${TH_BG[k][1]}"></i>${v}</button>`).join('')}</div>
    <label class="fld"><span>Имя, которое видят получатели</span><input class="inp" id="s-name" maxlength="80" placeholder="Например: Илья"></label>
    <label class="fld"><span>Подпись в конце писем</span><textarea class="inp" id="s-sign" rows="3" maxlength="1500"></textarea></label>
    <label class="sw"><input type="checkbox" id="s-img"><u></u><span>Сразу показывать картинки в письмах</span></label>
   </div>
   <div class="df"><button class="btn" data-a="out">${ico('out')}Выйти из ящика</button><div class="sp"></div><button class="btn pri" data-a="save">Сохранить</button></div>`, 'sm');
  $('#s-name', dl).value = S.prefs.name || ''; $('#s-sign', dl).value = S.prefs.signature || ''; $('#s-img', dl).checked = !!S.prefs.images;
  $$('.th', dl).forEach(b => b.onclick = () => { setTheme(b.dataset.t, true); $$('.th', dl).forEach(x => x.classList.toggle('act', x === b)); });
  dl.parentNode.addEventListener('pointerdown', e => { if (e.target === dl.parentNode) closeLayer(); });
  dl.addEventListener('click', async e => {
    const a = e.target.closest('[data-a]')?.dataset.a;
    if (a === 'close') closeLayer();
    if (a === 'out') { closeLayer(); logout(); }
    if (a === 'save') {
      try {
        const r = await api('prefs', {body: {name: $('#s-name', dl).value.trim(), signature: $('#s-sign', dl).value.trim(), images: $('#s-img', dl).checked}});
        S.prefs = r.prefs; closeLayer(); toast('Сохранено');
        $('#b-me').innerHTML = `<span>${esc(S.user)}</span>${ava({name: S.prefs.name, email: S.user})}`;
      } catch (err) { toast(err.message, true); }
    }
  });
}
async function logout() { try { await api('logout', {body: {}}); } catch (e) {} S.user = null; S.items = []; S.cur = null; closeLayer(); authScreen('login'); }

/* ---------- запуск ---------- */
async function boot() {
  const token = inviteToken();
  if (token) {             // ссылка-приглашение: форма создания ящика вместо входа
    try { return regScreen(token, await api('invite', {body: {token}, auth: 1})); }
    catch (e) { return goneScreen(e.message); }
  }
  let st;
  try { st = await api('state', {auth: 1}); } catch (e) { root.innerHTML = `<div class="auth"><div class="card"><div class="logo">${esc(BRAND)} <b>Почта</b></div><p>${esc(e.message)}</p><button class="big" id="again">Повторить</button></div></div>`; $('#again').onclick = boot; return; }
  if (!st.gate) return authScreen('gate');
  if (st.domain) S.domain = st.domain;
  if (!st.user) return authScreen('login');
  S.user = st.user; S.prefs = st.prefs || {};
  if (S.prefs.theme) setTheme(S.prefs.theme);
  shell();
  try { await loadFolders(); } catch (e) { toast(e.message, true); }
  loadList();
  restoreDraft();
}
try { setTheme(localStorage.getItem('glhf-mail-theme') || 'glhf-dark'); } catch (e) {}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && layer.firstChild && !$('.dlg.full', layer)) closeLayer();
  if (e.key === 'Delete' && S.cur && !S.cur.loading && !layer.firstChild && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) act('del', [S.cur.uid]);
});
setInterval(() => { if (S.user && !document.hidden && !layer.firstChild) refresh(false); }, 60000);
document.addEventListener('visibilitychange', () => { if (S.user && !document.hidden && !layer.firstChild) refresh(false); });
window.addEventListener('hashchange', () => { if (inviteToken()) { closeLayer(); boot(); } });
boot();
})();
