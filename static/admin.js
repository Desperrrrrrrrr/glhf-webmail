'use strict';
(() => {
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const root = $('#root');
const BRAND = document.body.dataset.brand || 'Mail';
let DOMAIN = document.body.dataset.domain || '';
const MAIL = location.href.replace(/admin\/?(?:[?#].*)?$/, '');   // адрес самой почты, от него строятся ссылки
const STATUS = {active: 'Действует', used: 'Использована', revoked: 'Отозвана', expired: 'Истекла'};
const HOURS = [[3, '3 часа'], [24, 'Сутки'], [168, 'Неделя']];
let fresh = null;       // только что созданная ссылка: целиком её видно один раз

async function api(path, body) {
  const o = {method: body === undefined ? 'GET' : 'POST', headers: {'X-Requested-With': 'glhf-mail'}, credentials: 'same-origin'};
  if (body !== undefined) { o.body = JSON.stringify(body); o.headers['Content-Type'] = 'application/json'; }
  let r;
  try { r = await fetch('../api/admin/' + path, o); } catch (e) { throw new Error('Нет связи с сервером'); }
  let d = {};
  try { d = await r.json(); } catch (e) {}
  if (r.status === 401) { loginScreen(); throw new Error('Нужно войти заново'); }
  if (!r.ok) throw new Error(d.error || 'Ошибка ' + r.status);
  return d;
}
function toast(text, bad) {
  const t = document.createElement('div');
  t.className = 'toast' + (bad ? ' bad' : ''); t.textContent = text;
  $('#toasts').append(t);
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 300); }, bad ? 5000 : 2600);
}
const p2 = n => String(n).padStart(2, '0');
function when(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  return p2(d.getDate()) + '.' + p2(d.getMonth() + 1) + ' ' + p2(d.getHours()) + ':' + p2(d.getMinutes());
}
async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast('Ссылка скопирована'); }
  catch (e) { const i = $('#link'); if (i) { i.focus(); i.select(); } toast('Выделите ссылку и скопируйте вручную', true); }
}

function loginScreen(note) {
  root.innerHTML = `<div class="auth"><form class="card" autocomplete="off">
   <div class="logo">${esc(BRAND)} <b>Почта</b></div>
   <p>Страница администратора. Введите пароль администратора.</p>
   <label class="fld"><span>Пароль администратора</span><input class="inp" type="password" name="pw" autocomplete="off" autofocus required></label>
   <button class="big" type="submit">Войти</button>
   <div class="err">${esc(note || '')}</div>
   <div class="alt"><a class="lnk" href="../">К почте</a></div></form></div>`;
  const f = $('form', root);
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const b = $('.big', f);
    b.disabled = true;
    try { await api('login', {password: f.pw.value}); panel(); }
    catch (err) {
      if (!f.isConnected) return;
      $('.err', f).textContent = err.message === 'Нужно войти заново' ? 'Неверный пароль администратора' : err.message;
      f.classList.remove('shake'); void f.offsetWidth; f.classList.add('shake'); b.disabled = false;
    }
  });
}

async function panel() {
  let d;
  try { d = await api('invites'); } catch (e) { if (e.message !== 'Нужно войти заново') toast(e.message, true); return; }
  if (d.domain) DOMAIN = d.domain;
  const rows = d.items.map(x => `<tr class="st-${x.status}">
     <td><b>${esc(x.note || 'без пометки')}</b>${x.name ? `<small>имя задано: ${esc(x.name)}@${esc(DOMAIN)}</small>` : ''}</td>
     <td><span class="tag ${x.status}">${STATUS[x.status]}</span>${x.status === 'used' ? `<small>${esc(x.used_by)}, ${when(x.used_at)}</small>` : ''}</td>
     <td>${when(x.created)}</td><td>${when(x.exp)}</td>
     <td>${x.status === 'active' ? `<button class="btn" data-revoke="${esc(x.id)}">Отозвать</button>` : ''}</td></tr>`).join('');
  root.innerHTML = `<div class="adm">
   <div class="adm-top"><div class="logo">${esc(BRAND)} <b>Почта</b></div><span>администратор</span><div class="sp"></div>
     <div class="adm-th" title="Расцветка">${Object.entries(THEMES).map(([k, n]) => `<button type="button" class="t-${k}${document.body.dataset.t === k ? ' on' : ''}" data-theme="${k}" title="${n}" aria-label="${n}"></button>`).join('')}</div>
     <a class="btn" href="../">К почте</a><button class="btn" id="out">Выйти</button></div>
   ${d.ready ? '' : '<div class="adm-warn">Создание ящиков не настроено: не заданы MAILUI_REG_API и MAILUI_REG_KEY. Пока это так, ссылки выдавать нельзя. Как подключить - в docs/REGISTRATION.md.</div>'}
   <form class="adm-box" autocomplete="off">
     <h2>Новая ссылка-приглашение</h2>
     <p>По одной ссылке человек создаст один ящик. Открыть её можно сколько угодно раз, но после создания ящика или по истечении срока она перестаёт работать.</p>
     <div class="adm-row">
       <label class="fld"><span>Для кого <em>- пометка для себя</em></span><input class="inp" type="text" name="note" maxlength="80" placeholder="Иван, бухгалтерия"></label>
       <label class="fld"><span>Имя ящика <em>- пусто: выберет сам</em></span><div class="inp-sfx"><input class="inp" type="text" name="name" maxlength="32" autocapitalize="off" spellcheck="false" placeholder="ivan.petrov"><i>@${esc(DOMAIN)}</i></div></label>
       <label class="fld sm"><span>Действует</span><select class="inp" name="hours">${HOURS.map(h => `<option value="${h[0]}">${h[1]}</option>`).join('')}</select></label>
       <button class="btn pri" type="submit" ${d.ready ? '' : 'disabled'}>Создать ссылку</button>
     </div>
     ${fresh ? `<div class="adm-new"><span>Ссылка готова, действует до ${when(fresh.exp)}. Целиком она показывается только сейчас - скопируйте и отправьте.</span>
       <div class="adm-link"><input class="inp" id="link" readonly value="${esc(fresh.url)}"><button class="btn pri" type="button" id="copy">Скопировать</button></div></div>` : ''}
   </form>
   <div class="adm-box">
     <h2>Выданные ссылки</h2>
     ${rows ? `<div class="adm-tbl"><table><thead><tr><th>Для кого</th><th>Состояние</th><th>Создана</th><th>Действует до</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
       : '<p class="none">Пока ни одной.</p>'}
   </div></div>`;
  const f = $('form', root);
  f.name.addEventListener('input', () => { const v = f.name.value.toLowerCase().replace(/@.*$/, '').replace(/[^a-z0-9._-]/g, ''); if (v !== f.name.value) f.name.value = v; });
  if (fresh) { $('#copy').onclick = () => copy(fresh.url); $('#link').onfocus = e => e.target.select(); }
  root.querySelectorAll('[data-theme]').forEach(b => b.onclick = () => { setTheme(b.dataset.theme); root.querySelectorAll('[data-theme]').forEach(x => x.classList.toggle('on', x === b)); });
  $('#out').onclick = async () => { try { await api('logout', {}); } catch (e) {} fresh = null; loginScreen(); };
  f.addEventListener('submit', async e => {
    e.preventDefault();
    try {
      const r = await api('invite', {note: f.note.value, name: f.name.value, hours: +f.hours.value});
      fresh = {url: MAIL + '#invite=' + r.token, exp: r.item.exp};
      panel();
    } catch (err) { if (err.message !== 'Нужно войти заново') toast(err.message, true); }
  });
  root.querySelectorAll('[data-revoke]').forEach(b => b.onclick = async () => {
    if (!confirm('Отозвать ссылку? Создать по ней ящик будет нельзя.')) return;
    try { await api('revoke', {id: b.dataset.revoke}); toast('Ссылка отозвана'); } catch (err) { toast(err.message, true); }
    fresh = null; panel();
  });
}

const THEMES = {'glhf-dark': 'Тёмная', 'glhf-light': 'Светлая', 'sea': 'Морская', 'amber': 'Графит и янтарь'};
function setTheme(t) {
  if (!THEMES[t]) t = 'glhf-dark';
  document.body.dataset.t = t;
  try { localStorage.setItem('glhf-mail-theme', t); } catch (e) {}
}
(async () => {
  let t0 = 'glhf-dark';
  try { t0 = localStorage.getItem('glhf-mail-theme') || t0; } catch (e) {}
  setTheme(t0);
  let st;
  try { st = await api('state'); } catch (e) { root.innerHTML = `<div class="auth"><div class="card"><p>${esc(e.message)}</p></div></div>`; return; }
  if (st.ok) panel(); else loginScreen();
})();
})();
