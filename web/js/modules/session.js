import { $, esc, cut, DEBUG, reduce, $$, toast } from './ui.js';
import { createLoginPicker } from './login-picker.js';
import { showAccount, sessionChanged, onSessionChange } from './account-bar.js';
import { S, resetGeneration, loadRead } from './state.js';
import { API, assertCurrent } from './api.js';
import { resetSummary } from './summary.js';
import { maybeHow, resetTour } from './tour.js';
import { resetFeed, loadFeed } from './feed.js';
import { resetChats } from './chats.js';
import { resetDigests } from './digest.js';
import { resetChat } from './chat.js';
import { resetInsight } from './insight.js';
import { writeFilters, readFilters } from './url.js';
import { readWarm, dropWarm } from './warm.js';

/* ---------- Роль и бизнес вместо «Альфа Босс» ----------
   Кнопка аккаунта показывает компанию и роль. Меню: смена роли в один клик, текущий бизнес и его смена,
   профиль, «Как работает» и метрики. «Мои компании» сразу открывает выбор компании.
   В продуктиве компанию и роль передаёт вход в Альфа-Бизнес, здесь они меняются для проверки. */
const accBtn = $('.topbar .account');
const accMenu = document.createElement('div');
accMenu.className = 'acc-menu'; accMenu.id = 'accMenu'; accMenu.hidden = true;
accMenu.setAttribute('role', 'dialog'); accMenu.setAttribute('aria-label', 'Роль и компания');
document.body.appendChild(accMenu);
if (accBtn) { accBtn.setAttribute('aria-haspopup', 'dialog'); accBtn.setAttribute('aria-expanded', 'false'); accBtn.setAttribute('aria-controls', 'accMenu'); }
const compBtn = $('.topbar .companies');
if (compBtn) compBtn.setAttribute('data-login', '');
function renderBar() {
  const me = S.me;
  if (!accBtn) return;
  showAccount(me);
  if (!me) {
    accMenu.innerHTML = '';
    return;
  }
  const c = me.company, roles = (S.meta && S.meta.roles) || {};
  accMenu.innerHTML = `
    <p class="acc-menu__h">Ваша роль</p>
    <div class="acc-roles" ${S.meta?.demo ? '' : 'hidden'} role="radiogroup" aria-label="Роль в бизнесе">${Object.entries(roles).map(([k, v]) => `<button type="button" role="radio" aria-checked="${k === me.role}" data-role="${esc(k)}" title="${esc(v.focus)}">${esc(v.label)}</button>`).join('')}</div>
    <p class="acc-menu__f">${esc(roles[me.role] ? roles[me.role].focus : '')}</p>
    <p class="acc-menu__h">Ваша компания</p>
    <button type="button" class="acc-biz" data-prof>
      <b>${esc(c.title)}</b>
      <span>${esc(c.sector_label)}${c.revenue_label && !/^0\s/.test(c.revenue_label) ? ` · ${esc(c.revenue_label)}` : ''}${c.region ? ` · ${esc(c.region)}` : ''}</span>
      <small>Профиль: на чём строится лента</small>
    </button>
    <button type="button" class="acc-i is-main" data-login><svg class="ic"><use href="#i-refresh"/></svg>Сменить компанию<small>${S.meta?.demo ? 'из списка или по описанию' : 'по токену'}</small></button>
    <button type="button" class="acc-i" data-logout>Выйти</button>
    <div class="acc-row">
      <button type="button" class="acc-i" data-how><svg class="ic"><use href="#i-layers"/></svg>Как работает</button>
      ${DEBUG ? '<button type="button" class="acc-i" data-metrics><svg class="ic"><use href="#i-chart"/></svg>Метрики</button>' : ''}
    </div>`;
}
function placeAcc() {
  if (!accBtn) return;
  const r = accBtn.getBoundingClientRect(), w = Math.min(380, innerWidth - 24);
  accMenu.style.width = w + 'px';
  accMenu.style.top = Math.round(r.bottom + 8) + 'px';
  accMenu.style.left = Math.round(Math.max(12, Math.min(r.right - w, innerWidth - w - 12))) + 'px';
}
function toggleMenu(open) {
  if (!accBtn) return;
  open = open ?? accMenu.hidden;
  if (open && !S.me) { openLogin(); return; }
  accMenu.hidden = !open; accBtn.setAttribute('aria-expanded', String(open));
  if (open) { placeAcc(); if (!reduce) accMenu.animate([{ opacity: 0, transform: 'translateY(-6px) scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 180, easing: 'cubic-bezier(.2,.9,.3,1)' }); }
}
if (accBtn) accBtn.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); toggleMenu(); });
document.addEventListener('click', (e) => {
  if (accMenu.hidden || e.target.closest('.topbar .account')) return;
  if (!e.target.closest('#accMenu') || e.target.closest('[data-prof], [data-login], [data-how], [data-metrics]')) toggleMenu(false);
}, true);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !accMenu.hidden) { toggleMenu(false); accBtn.focus(); } });
addEventListener('resize', () => { if (!accMenu.hidden) placeAcc(); });
accMenu.addEventListener('click', async (e) => {
  const b = e.target.closest('[data-role]'); if (!b || !S.me || b.dataset.role === S.me.role) return;
  $$('[data-role]', accMenu).forEach((x) => x.setAttribute('aria-checked', String(x === b)));
  try { await API.login(S.me.uid, b.dataset.role); toggleMenu(false); if (!S.me) return; toast(`Лента собрана для роли «${S.me.role_label}»`); maybeHow(); }
  catch (x) { if (x.name !== 'AbortError') toast(x.message); }
});
const { login, openLogin, resetPicker } = createLoginPicker({ loginDemo, exchangeToken, afterLogin: maybeHow });

function resetSessionState() {
  const hadCompany = !!S.me;
  dropWarm();
  resetGeneration();
  resetPicker();
  resetFeed();
  resetChats();
  resetDigests();
  resetChat();
  resetInsight();
  resetSummary();
  resetTour();
  for (const dialog of $$('dialog[open]')) dialog.close();
  for (const form of $$('#aSubmitForm, #aLoginForm, #aChatForm, #aDigSetForm')) form.reset();
  for (const node of $$('#aCards, #aChats, #fLive, #fNotice, #aFilter, #aProfBody, #aMetBody, #aLoginList, #aLoginTpls, #aLoginRoles, #aSubErr')) node.replaceChildren();
  $('#aSubmitForm button[type=submit]').disabled = false;
  $('#aSubmitForm button[type=submit]').textContent = 'Оценить для компании';
  $('#aFilter').hidden = true;
  $('#fMore').hidden = true;
  $('#aFeedQ').value = '';
  for (const tab of $$('.a-tab')) {
    tab.setAttribute('aria-selected', String(tab.dataset.tab === 'all'));
    tab.tabIndex = tab.dataset.tab === 'all' ? 0 : -1;
    tab.querySelector('sup').textContent = '';
    tab.hidden = tab.dataset.tab === 'read';
  }
  if (hadCompany) writeFilters();
  renderBar();
  toggleMenu(false);
}

let changingSession = false;
async function changeSession(authenticate) {
  if (changingSession) throw new Error('Вход уже выполняется');
  changingSession = true;
  resetSessionState();
  try {
    const { uid, role } = await authenticate();
    sessionChanged();
    await boot();
    if (S.me?.uid !== uid || S.me?.role !== role) throw new Error('Сервер не подтвердил вход');
    return { uid, role };
  } catch (error) {
    await openLogin();
    throw error;
  } finally {
    changingSession = false;
  }
}

async function loginDemo(uid, role) {
  S.meta ||= await API.get('/api/meta');
  if (S.meta.demo !== true) throw new Error('Требуется вход по токену');
  return changeSession(() => API.post('/api/session', { uid, role }));
}

function exchangeToken(token) {
  return changeSession(() => API.post('/api/auth/cookie', undefined, { headers: { Authorization: 'Bearer ' + token } }));
}

async function logoutSession() {
  if (changingSession) return;
  changingSession = true;
  resetSessionState();
  try {
    await API.post('/api/auth/logout');
    sessionChanged();
  } catch (error) {
    toast('Сервер не подтвердил выход: ' + error.message);
  } finally {
    changingSession = false;
    await openLogin();
  }
}

onSessionChange(() => {
  dropWarm();
  location.reload();
});
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
document.addEventListener('alfi:login', () => openLogin());

document.addEventListener('alfi:auth', () => {
  resetSessionState();
  $('#aCards').innerHTML = '<div class="a-empty"><button class="btn btn--ghost" type="button" data-login>Войти и выбрать компанию</button></div>';
  openLogin();
});

// Прогретые данные с главной: лента рисуется сразу, потом тихо сверяем профиль и обновляем страницу
async function revalidateWarm(gen, warmMe) {
  try {
    const me = await API.get('/api/me');
    if (gen !== S.sessionGen) return;
    if (me.uid !== warmMe.uid || me.role !== warmMe.role) {
      dropWarm();
      location.reload();
      return;
    }
    S.me = me;
    renderBar();
    await loadFeed(true, { force: true });
  } catch (_) { /* обычный опрос ленты продолжит работу */ }
}

async function boot() {
  const gen = S.sessionGen;
  const warm = readWarm();
  try {
    S.meta ||= warm?.meta || await API.get('/api/meta');
    S.me = warm?.me || await API.get('/api/me');
    assertCurrent(gen);
    readFilters();
    S.read = loadRead();
    renderBar();
    if (login.open) login.close();
    if (warm?.feed && !S.q) S.warmFeed = warm.feed;
    await loadFeed(!!S.warmFeed);
    if (warm) setTimeout(() => revalidateWarm(gen, warm.me), 800);
  } catch (error) {
    if (gen !== S.sessionGen) return;
    $('#aCards').innerHTML = '<div class="a-empty"><button class="btn btn--ghost" type="button" data-boot>Повторить вход</button></div>';
    toast(error.message);
    if (error.status === 403) {
      await openLogin();
      $('#aLoginErr').textContent = 'Нет доступа к компании или роли';
    }
  }
}
$('#aCards').addEventListener('click', event => {
  if (event.target.closest('[data-boot]')) boot();
});

export { logoutSession, openLogin, loginDemo, boot, resetSessionState };
