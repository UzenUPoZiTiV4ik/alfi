import { API } from './modules/api.js';
import { S, resetGeneration } from './modules/state.js';
import { createLoginPicker } from './modules/login-picker.js';
import { showAccount, sessionChanged, onSessionChange } from './modules/account-bar.js';
import { saveWarm, dropWarm, FIRST_PAGE } from './modules/warm.js';

const home = document.querySelector('.home');
const amounts = [...home.querySelectorAll('[data-amount]')].map(node => ({ node, value: node.textContent }));
const visibilityButtons = home.querySelectorAll('[data-visibility]');

for (const button of visibilityButtons) {
  button.addEventListener('click', () => {
    const visible = button.dataset.visibility === 'show';
    for (const { node, value } of amounts) node.textContent = visible ? value : '••••';
    for (const option of visibilityButtons) option.setAttribute('aria-pressed', String(option === button));
  });
}

home.addEventListener('click', event => {
  if (event.target.closest('[data-demo]')) window.shellToast('Это действие недоступно в демо');
});

const deadlineStatus = home.querySelector('.deadline-news__status');
const deadlineList = home.querySelector('.deadline-news__list');
const dateFormat = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', timeZone: 'UTC' });
const countdown = new Intl.RelativeTimeFormat('ru-RU', { numeric: 'auto' });

function deadlineRow(item) {
  const row = document.createElement('li');
  const date = document.createElement('time');
  date.dateTime = item.due_date;
  date.textContent = `Срок ${countdown.format(item.due_days, 'day')} · ${dateFormat.format(new Date(item.due_date))}`;
  date.title = item.evidence;

  const link = document.createElement('a');
  link.textContent = item.title;
  link.title = item.title;
  if (/^https?:\/\//i.test(item.url || '')) {
    link.href = item.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
  } else {
    link.href = 'alfi?' + new URLSearchParams({ q: item.title.slice(0, 200) });
  }
  row.append(date, link);
  return row;
}

let listRequest = 0;

async function loadDeadlines() {
  const current = ++listRequest;
  deadlineList.hidden = true;
  deadlineList.replaceChildren();
  deadlineStatus.hidden = false;
  deadlineStatus.textContent = 'Загружаю новости…';
  try {
    const { items } = await API.get('/api/home/deadlines');
    if (current !== listRequest) return;
    if (!items.length) {
      deadlineStatus.textContent = 'На ближайшую неделю подтверждённых дедлайнов нет.';
      return;
    }
    deadlineList.replaceChildren(...items.map(deadlineRow));
    deadlineList.hidden = false;
    deadlineStatus.hidden = true;
  } catch (error) {
    if (current !== listRequest || error.name === 'AbortError') return;
    if ([401, 403].includes(error.status)) {
      deadlineStatus.textContent = 'Выбери компанию и роль, чтобы увидеть её дедлайны. ';
      const choose = document.createElement('button');
      choose.type = 'button';
      choose.textContent = 'Выбрать';
      choose.addEventListener('click', chooseProfile);
      deadlineStatus.append(choose);
      return;
    }
    deadlineStatus.textContent = 'Не удалось загрузить сроки. ';
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.textContent = 'Повторить';
    retry.addEventListener('click', loadDeadlines, { once: true });
    deadlineStatus.append(retry);
  }
}

const { login, openLogin, resetPicker } = createLoginPicker({
  loginDemo: (uid, role) => switchSession(() => API.post('/api/session', { uid, role })),
  exchangeToken: token => switchSession(() => API.post('/api/auth/cookie', undefined, { headers: { Authorization: 'Bearer ' + token } }))
});

let profileRequest = 0;

async function readProfile() {
  const current = ++profileRequest;
  let me;
  try {
    me = await API.get('/api/me');
  } catch (error) {
    if (current !== profileRequest || error.name === 'AbortError') return;
    if (![401, 403].includes(error.status)) throw error;
    me = null;
  }
  if (current !== profileRequest) return;
  S.me = me;
  showAccount(me);
  document.querySelector('#balance-title').textContent = me ? `Демо-баланс · ${me.company.title}` : 'В 7 компаниях';
}

/* ---------- Переход в «Все новости» без ожидания ----------
   Пока человек смотрит главную, в фоне берём справочник, профиль и первую страницу ленты.
   /alfi рисует их сразу, а в Chrome страница ещё и целиком готовится заранее (заголовок Speculation-Rules у главной). */
const allLink = home.querySelector('.deadline-news__all');
const allCount = home.querySelector('.deadline-news__count');
let warmRequest = 0;

const plural = (n, one, few, many) => {
  const last = n % 10;
  const lastTwo = n % 100;
  if (last === 1 && lastTwo !== 11) return one;
  if (last >= 2 && last <= 4 && (lastTwo < 12 || lastTwo > 14)) return few;
  return many;
};

function paintCount(feed) {
  if (!allCount) return;
  const total = feed.total ?? feed.items.length;
  if (!total) {
    allCount.textContent = '';
    return;
  }
  // На кнопке только число, полная фраза в подсказке
  const more = feed.has_more && total <= feed.items.length ? '+' : '';
  allCount.textContent = `${total}${more}`;
  allLink?.setAttribute('title', `${total}${more} ${plural(total, 'событие', 'события', 'событий')} для компании`);
}

async function warmNews() {
  if (!S.me) return;
  const current = ++warmRequest;
  try {
    const [meta, feed] = await Promise.all([API.get('/api/meta'), API.get(FIRST_PAGE)]);
    if (current !== warmRequest || !S.me) return;
    saveWarm({ meta, me: S.me, feed });
    paintCount(feed);
  } catch (_) { /* без прогрева /alfi просто загрузится как обычно */ }
}

const idle = (callback) => (window.requestIdleCallback ? requestIdleCallback(callback, { timeout: 1500 }) : setTimeout(callback, 300));
// Навели на кнопку, а данные успели устареть: обновляем прогрев
allLink?.addEventListener('pointerenter', () => idle(warmNews), { once: true });

function refreshHome() {
  readProfile().then(() => idle(warmNews)).catch(() => window.shellToast('Не удалось обновить профиль компании'));
  loadDeadlines();
}

async function switchSession(authenticate) {
  await authenticate();
  resetGeneration();
  resetPicker();
  sessionChanged();
  loadDeadlines();
  await readProfile();
  if (!S.me) throw new Error('Сервер не подтвердил вход');
  login.close();
  idle(warmNews);
}

async function chooseProfile() {
  try {
    S.meta ||= await API.get('/api/meta');
    await readProfile();
    await openLogin();
  } catch (error) {
    if (error.name !== 'AbortError') window.shellToast('Не удалось открыть выбор компании. Попробуй ещё раз.');
  }
}

for (const button of document.querySelectorAll('.topbar .account, .topbar .companies')) {
  button.setAttribute('aria-haspopup', 'dialog');
  button.setAttribute('aria-controls', 'aLogin');
  button.addEventListener('click', chooseProfile);
}

login.querySelector('[data-close]').addEventListener('click', () => login.close());
window.addEventListener('pageshow', event => { if (event.persisted) refreshHome(); });
onSessionChange(() => {
  dropWarm();
  resetGeneration();
  resetPicker();
  login.close();
  refreshHome();
});
refreshHome();
