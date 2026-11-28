import { $, $$, esc, ago } from './ui.js';
import { S } from './state.js';
import { API } from './api.js';
import { ALFI } from './people.js';

/* ---------- Прошлые чаты в правой колонке ----------
   Последние переписки с Альфи, свежие сверху: общая и по каждому событию.
   Клик открывает ту же переписку. */
const listEl = $('#aChats');
const MAX_SHOWN = 12;
let items = [];
let loading = 0;
let refreshTimer = 0;
let currentId = '';
let openHandler = null;

const threadId = (ctxId) => 'alfi::' + (ctxId || '');
// Переписка по сводке живёт в контексте 'dg:<id>', по новости в контексте id новости
const ctxOf = (chatItem) => (chatItem.digest_id ? 'dg:' + chatItem.digest_id : chatItem.news_id || '');

function kindLabel(chatItem) {
  if (chatItem.digest_id) return 'По сводке';
  if (chatItem.news_id) return 'По новости';
  return 'Общий чат';
}

function rowHTML(chatItem) {
  const ctx = ctxOf(chatItem);
  const id = threadId(ctx);
  const isCurrent = id === currentId;
  const when = ago(chatItem.ts);
  return `<li>
    <button class="a-thread" type="button" data-thread="${esc(id)}" data-thread-news="${esc(ctx)}"${isCurrent ? ' aria-current="true"' : ''}>
      <span class="a-thread__txt">
        <span class="a-thread__t">${esc(chatItem.title)}</span>
        <span class="a-thread__s">${kindLabel(chatItem)}${when ? ` · ${esc(when)}` : ''}</span>
      </span>
    </button>
  </li>`;
}

function paint() {
  if (!listEl) return;
  if (!S.me) {
    listEl.replaceChildren();
    return;
  }
  if (!items.length) {
    listEl.innerHTML = '<li class="a-threads__empty">Здесь появятся переписки с Альфи. Начните с кнопки «Спросить Альфи» или «Задать вопрос» у новости</li>';
    return;
  }
  listEl.innerHTML = items.slice(0, MAX_SHOWN).map(rowHTML).join('');
}

async function renderChats() {
  if (!S.me) return;
  const gen = S.sessionGen;
  const my = ++loading;
  try {
    const response = await API.get('/api/chats');
    if (gen !== S.sessionGen || my !== loading) return;
    items = response.items || [];
  } catch (_) {
    if (gen !== S.sessionGen) return;
  }
  paint();
}

// После ответа агента список обновляется не сразу: несколько ответов подряд дают один запрос
function refreshChats() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(renderChats, 400);
}

// undefined: чат закрыт, ничего не подсвечиваем
function markChat(newsId) {
  currentId = newsId === undefined ? '' : threadId(newsId);
  for (const row of $$('[data-thread]', listEl)) {
    if (row.dataset.thread === currentId) row.setAttribute('aria-current', 'true');
    else row.removeAttribute('aria-current');
  }
}

function onOpenThread(handler) {
  openHandler = handler;
}

listEl?.addEventListener('click', (event) => {
  const row = event.target.closest('[data-thread]');
  if (!row || !openHandler) return;
  openHandler(ALFI, row.dataset.threadNews || null);
});

function resetChats() {
  clearTimeout(refreshTimer);
  loading++;
  items = [];
  currentId = '';
  listEl?.replaceChildren();
}

export { renderChats, refreshChats, resetChats, markChat, onOpenThread };
