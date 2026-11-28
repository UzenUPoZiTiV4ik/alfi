import { $, reduce, cut, safeUrl, esc, toast, $$ } from './ui.js';
import { ALFI, mount } from './people.js';
import { scene, stageEl } from './scene.js';
import { S, byId } from './state.js';
import { API } from './api.js';
import { refreshChats, markChat, onOpenThread } from './chats.js';
import { offerChips } from './offers.js';

/* ---------- Чат: сцена с прошлыми чатами переезжает в панель чата ----------
   Панель широкая: слева узкая колонка с Альфи и прошлыми чатами, справа сама переписка.
   Ту же панель (без сцены) окно разбора может забрать к себе: справа и для вопросов, и при правке текста. */
const chat = $('#aChat'), log = $('#aLog');
const chatTitle = $('#aChatTitle'), chatSt = $('#aChatSt'), chatAva = $('#aChatAva');
let chatAgent = ALFI;
const sideEl = $('#aSide'), dock = $('#aChatDock'), chatPanel = $('#aChatPanel'), plate = chat.querySelector('.a-chat__plate');
const holder = document.createElement('div');
holder.className = 'a-side-holder';
holder.setAttribute('aria-hidden', 'true');
const feedEl = $('#aFeed'), PIN = matchMedia('(min-width: 1025px)');
function pinSide() {
  const on = PIN.matches;
  sideEl.classList.toggle('is-pinned', on); holder.classList.toggle('is-pinned', on);
  if (!on) return;
  const r = feedEl.getBoundingClientRect(), cols = getComputedStyle(feedEl).gridTemplateColumns.split(' ');
  const col = parseFloat(cols[cols.length - 1]) || 304;
  const top = Math.max(r.top + scrollY, (parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--topbar-h')) || 64) + 16);
  const root = document.documentElement.style;
  root.setProperty('--side-top', Math.round(top) + 'px');
  root.setProperty('--side-left', Math.round(r.right - col) + 'px');
  root.setProperty('--side-col', Math.round(col) + 'px');
}
pinSide();
new ResizeObserver(pinSide).observe(feedEl);
PIN.addEventListener('change', pinSide);
addEventListener('resize', pinSide);
const DOCK_MIN = 1100, EASE = 'cubic-bezier(.22,1,.36,1)', MOVE_MS = 560;
let docked = false, closing = null, moveAnim = null;
// Высота сцены с котом на странице до перелёта в док: при закрытии чата кот плавно вырастает обратно до неё
let petPageHeight = 0;
const dur = (ms) => (reduce ? 0 : ms);
function moving(anim, ms, holdScene = true) {
  moveAnim = anim;
  chat.classList.add('is-moving');
  if (holdScene && scene && scene.hold) scene.hold(ms);
  anim.finished.catch(() => {}).then(() => { if (moveAnim === anim) { chat.classList.remove('is-moving'); moveAnim = null; } });
}
// В доке колонка уже, чем на странице: перелёт двигает её и плавно сужает, сцена с котом тоже ниже
function flight(from, to) {
  const petFrom = from.pet, petTo = sideEl.querySelector('.a-pet')?.getBoundingClientRect();
  const keyframes = [
    { transform: `translate(${from.box.left - to.left}px, ${from.box.top - to.top}px)`, width: from.box.width + 'px' },
    { transform: 'none', width: to.width + 'px' }
  ];
  const pet = sideEl.querySelector('.a-pet');
  if (pet && petFrom && petTo) pet.animate([{ height: petFrom.height + 'px' }, { height: petTo.height + 'px' }], { duration: dur(MOVE_MS), easing: EASE });
  return sideEl.animate(keyframes, { duration: dur(MOVE_MS), easing: EASE });
}
function openShell(holdScene) {
  if (chat.open) return;
  docked = innerWidth >= DOCK_MIN;
  chat.classList.toggle('is-docked', docked);
  if (!docked) { chat.showModal(); return; }
  const from = { box: sideEl.getBoundingClientRect(), pet: sideEl.querySelector('.a-pet')?.getBoundingClientRect() };
  petPageHeight = from.pet?.height || 0;
  holder.style.height = from.box.height + 'px';
  sideEl.after(holder);
  chat.classList.add('is-moving');
  dock.appendChild(sideEl);
  chat.showModal();
  dock.scrollTop = 0;
  const to = sideEl.getBoundingClientRect();
  moving(flight(from, to), dur(MOVE_MS) + 40, holdScene);
  plate.animate([{ transform: 'translateX(100%)' }, { transform: 'none' }], { duration: dur(MOVE_MS), easing: EASE });
  chatPanel.animate([{ transform: 'translateX(48px)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: dur(460), delay: dur(120), easing: EASE, fill: 'backwards' });
}
function undock() {
  if (!docked) return;
  moveAnim = null;
  chat.classList.remove('is-docked', 'is-moving');
  if (holder.isConnected) holder.replaceWith(sideEl);
  docked = false;
}
async function closeChat(instant) {
  if (!chat.open || closing) return;
  if (!docked || instant || reduce) { undock(); chat.close(); return; }
  const from = sideEl.getBoundingClientRect(), to = holder.getBoundingClientRect();
  const dx = to.left - from.left, dy = to.top - from.top;
  const opts = { duration: 460, easing: 'cubic-bezier(.45,0,.2,1)', fill: 'forwards' };
  chat.classList.add('is-closing');
  const anims = [
    sideEl.animate([{ transform: 'none', width: from.width + 'px' }, { transform: `translate(${dx}px, ${dy}px)`, width: to.width + 'px' }], opts),
    plate.animate([{ transform: 'none' }, { transform: 'translateX(100%)' }], opts),
    chatPanel.animate([{ transform: 'none', opacity: 1 }, { transform: 'translateX(48px)', opacity: 0 }], { ...opts, duration: 260 })
  ];
  const pet = sideEl.querySelector('.a-pet');
  const petNow = pet?.getBoundingClientRect().height || 0;
  if (pet && petPageHeight && petNow) {
    anims.push(pet.animate([{ height: petNow + 'px' }, { height: petPageHeight + 'px' }], opts));
  }
  moving(anims[0], opts.duration + 200);
  closing = Promise.all(anims.map((a) => a.finished)).catch(() => {});
  const gen = S.sessionGen;
  await closing;
  if (gen !== S.sessionGen) {
    anims.forEach(animation => animation.cancel());
    return;
  }
  closing = null;
  undock();
  anims.forEach((a) => a.cancel());
  chat.close();
  chat.classList.remove('is-closing');
}
chat.addEventListener('close', () => {
  undock();
  markChat(undefined);
});
chat.addEventListener('cancel', (e) => { e.preventDefault(); closeChat(); });

/* ---------- Чат с агентом ----------
   Ответ приходит потоком: видно, какие инструменты агент вызвал. Ссылки [news:…], [bank:…] превращаются
   в номера источников, внизу ответа список с первоисточниками и страницами PDF. */
const TOOL_T = {
  get_company_profile: 'профиль компании', get_counterparties: 'поставщики и покупатели', get_group_structure: 'группа компаний',
  get_linked_companies: 'связанные компании', search_news: 'поиск по новостям', get_news: 'текст новости',
  search_bank_analytics: 'аналитика Альфа-Банка', get_bank_forecasts: 'прогнозы банка', fetch_page: 'чтение страницы'
};
const toolT = (t) => TOOL_T[t] || t;
const REF_RX = /\[((?:news|bank|web|feat|data|user):[^\]\s]+)\]/g;
function refLabel(id, r) {
  const [kind] = id.split(':');
  if (kind === 'bank') return `Альфа-Банк${r && r.page ? `, стр. ${r.page}` : ''}`;
  if (kind === 'news') return (r && (r.source || (r.title && cut(r.title, 26)))) || 'новость';
  if (kind === 'web') return r && r.url ? (() => { try { return new URL(r.url).hostname.replace(/^www\./, ''); } catch (_) { return 'интернет'; } })() : 'интернет';
  if (kind === 'user') return 'уточнение пользователя';
  if (kind === 'feat') return (r && r.title) || 'данные компании';
  return (r && r.title) || 'данные банка';
}
const KIND_T = { news: 'Новость', bank: 'Аналитика Альфа-Банка', web: 'Интернет', feat: 'Данные о компании', data: 'Данные банка о компании', user: 'Уточнение пользователя' };
function srcList(refs, ids, scope) {
  return `<ol class="c-srcs">${ids.map((id, i) => {
    const r = refs[id] || {}, kind = id.split(':')[0], url = safeUrl(r.url);
    return `<li id="${esc(scope)}-${i + 1}" class="c-srcs__i is-${esc(kind)}"><span class="c-srcs__n">${i + 1}</span><span class="c-srcs__b"><span class="c-srcs__k">${esc(KIND_T[kind] || kind)}${r.verified === false ? ' · цитата не подтверждена' : r.verified ? ' · цитата сверена с PDF' : ''}</span>
      ${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(r.title || id)}</a>` : `<span>${esc(r.title || id)}</span>`}
      ${r.quote ? `<q>${esc(cut(r.quote, 240))}</q>` : r.text && kind !== 'news' ? `<small>${esc(cut(r.text, 200))}</small>` : ''}</span></li>`;
  }).join('')}</ol>`;
}
// Ответ модели: экранируем, размечаем **жирный** и списки. Ссылки, идущие подряд, склеиваются в одну метку,
// а список источников свёрнут под «Источники · N»: в ответе остаётся текст, первоисточник открывается по клику
function answerHTML(text, refs) {
  refs = refs || {};
  const scope = 'm' + Math.random().toString(36).slice(2, 8), order = [];
  const num = (id) => { let i = order.indexOf(id); if (i < 0) { order.push(id); i = order.length - 1; } return i + 1; };
  const group = (ids) => {
    const real = ids.filter((id) => refs[id]);
    if (!real.length) return '';
    const ns = real.map(num), bank = real.some((id) => id.startsWith('bank:'));
    const label = ns.length === 1 ? ns[0] : ns.length === 2 ? `${ns[0]}, ${ns[1]}` : `${ns[0]}–${ns[ns.length - 1]}`;
    return `<button class="c-ref${bank ? ' is-bank' : ''}" type="button" data-ref="${scope}-${ns[0]}" title="${esc(real.map((id) => refLabel(id, refs[id])).join(', '))}" aria-label="Источник: ${esc(real.map((id) => refLabel(id, refs[id])).join(', '))}">${label}</button>`;
  };
  const inline = (s) => esc(s)
    .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
    .replace(/(?:\s*\[(?:news|bank|web|feat|data|user):[^\]\s]+\])+/g, (m) => {
      const ids = [...m.matchAll(/\[((?:news|bank|web|feat|data|user):[^\]\s]+)\]/g)].map((x) => x[1].replace(/&amp;/g, '&'));
      const g = group(ids); return g ? ' ' + g : '';
    })
    .replace(/^(Альфа-Банк|Позиция банка):/, '<b class="c-bankline">$1:</b>')
    .replace(/^(?:<b>)?(?:Вывод AI|Вывод Альфи)[.:]?(?:<\/b>)?[.:]?\s*/, '<b>Вывод Альфи:</b>')
    .replace(/(Вывод|оценке|мнению) AI(?![A-Za-z])/g, '$1 Альфи')
    .replace(/ +([.,;:!?])/g, '$1')
    .replace(/([^.])\.\.(?!\.)/g, '$1.');
  // Короткий жирный ярлык в начале абзаца («Позиция банка.», «Вывод Альфи:») выносим подписью над абзацем
  const KICK = /^<b(?: class="c-bankline")?>([^<]{2,40}?)(?:[.:]<\/b>|<\/b>[.:])\s*/;
  // Длинный абзац делим по границам предложений примерно на равные части по ~300 знаков: слова не меняются, только переносы
  const split = (h) => {
    const plain = h.replace(/<[^>]+>/g, '');
    if (plain.length < 380) return [h];
    const ss = h.split(/(?<=[^\s.]{3}[.!?](?:<\/b>)?(?:\s*<button[^>]*>[^<]*<\/button>)?)\s+(?=[«"(]?[А-ЯЁA-Z])/);
    if (ss.length < 2) return [h];
    const n = Math.min(ss.length, Math.ceil(plain.length / 320)), per = plain.length / n, parts = [];
    let cur = '', len = 0;
    for (const s of ss) {
      cur += (cur ? ' ' : '') + s; len += s.replace(/<[^>]+>/g, '').length;
      if (len >= per * 0.85 && parts.length < n - 1) { parts.push(cur); cur = ''; len = 0; }
    }
    if (cur) parts.push(cur);
    // если разрез пришёлся внутрь жирного, оставляем абзац целым
    return parts.every((x) => (x.match(/<b[ >]/g) || []).length === (x.match(/<\/b>/g) || []).length) ? parts : [h];
  };
  const ps = (h) => split(h).map((x) => `<p>${x}</p>`).join('');
  const para = (h) => {
    const k = h.match(KICK), body = k ? h.slice(k[0].length) : h;
    if (!k || !body) return ps(h);
    const take = /^Вывод Альфи$/.test(k[1]);
    return `<div class="c-block${take ? ' c-take' : ''}"><p class="c-kick">${k[1]}</p>${ps(body)}</div>`;
  };
  const out = []; let list = null, ord = false;
  const flush = () => { if (list) out.push(ord ? `<ol>${list.join('')}</ol>` : `<ul>${list.join('')}</ul>`); list = null; };
  for (const raw of String(text || '').split('\n')) {
    const line = raw.trim();
    const m = line.match(/^([-*•]|\d+[.)])\s+(.*)$/);
    if (m) {
      const o = /\d/.test(m[1]);
      if (list && o !== ord) flush();
      if (!list) { list = []; ord = o; }
      list.push(`<li>${inline(m[2])}</li>`); continue;
    }
    flush();
    if (line) out.push(para(inline(line.replace(/^#+\s*/, ''))));
  }
  flush();
  return out.join('') + (order.length ? `<details class="c-srcbox"><summary>Источники · ${order.length}</summary>${srcList(refs, order, scope)}</details>` : '');
}
/* У общего чата и у каждого события своя переписка с Альфи (news_id).
   Переключили событие - показали его панель, ответ, который ещё идёт у другого, дописывается в фоне.
   В режиме правки разбора своя панель «edit::id»: она живёт только на устройстве и отвечает правками в документе. */
const panes = new Map(), runs = new Map();
let editor = null;
const chatId = (a, ctxId = S.chatCtx) => (editor ? 'edit::' + editor.id : 'alfi' + (ctxId ? '::' + ctxId : ''));
// Переписка по сводке: контекст 'dg:<id>', а не id новости
const DIGEST_PREFIX = 'dg:';
const isDigestCtx = (ctxId) => typeof ctxId === 'string' && ctxId.startsWith(DIGEST_PREFIX);
const digestOf = (ctxId) => ctxId.slice(DIGEST_PREFIX.length);
function chatQuery(a, ctxId = S.chatCtx) {
  const qs = new URLSearchParams();
  if (isDigestCtx(ctxId)) qs.set('digest_id', digestOf(ctxId));
  else if (ctxId) qs.set('news_id', ctxId);
  const s = qs.toString();
  return '/api/chat' + (s ? '?' + s : '');
}
function pane(a, ctxId = S.chatCtx) {
  const id = chatId(a, ctxId);
  let p = panes.get(id);
  if (!p) {
    p = document.createElement('div');
    p.className = 'c-pane';
    p.dataset.pane = id;
    p.dataset.news = ctxId || '';
    if (editor) p.dataset.edit = editor.id;
    p.hidden = true;
    log.appendChild(p);
    panes.set(id, p);
  }
  return p;
}
const scrollLog = () => { log.scrollTop = log.scrollHeight; };
function bot(html, p = pane(chatAgent)) {
  const el = document.createElement('div');
  el.className = 'a-msg a-msg--bot';
  el.innerHTML = `<div class="a-msg__b">${html}</div>`;
  p.appendChild(el);
  return el;
}

/* ---------- Вложения к сообщению ----------
   Новость или разбор («Прикреплено: …») и выделенный фрагмент текста (строки с «> »).
   В тексте сообщения они хранятся простыми строками, поэтому и история с сервера показывается так же, плашками. */
const attEl = $('#aChatAtt');
let attachments = [];
const ATTACH_LINE = /^Прикреплено:\s*(.+)$/;
const QUOTE_LINE = /^>\s?(.*)$/;
const DOC_IC = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M13.5 3.5H8A2.5 2.5 0 0 0 5.5 6v12A2.5 2.5 0 0 0 8 20.5h8a2.5 2.5 0 0 0 2.5-2.5V8.5z M13.5 3.5v5h5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>';
const QUOTE_IC = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7h14M5 12h9M5 17h11" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>';

function chipHTML(att, removable, index) {
  const isQuote = att.kind === 'quote';
  const label = isQuote ? 'Фрагмент' : att.label || 'Новость';
  const text = isQuote ? cut(att.text, 160) : att.title;
  const remove = removable ? `<button type="button" class="c-chip__x" data-att-x="${index}" aria-label="Убрать вложение"><svg class="ic"><use href="#i-close"/></svg></button>` : '';
  return `<span class="c-chip${isQuote ? ' is-quote' : ''}"><span class="c-chip__ic">${isQuote ? QUOTE_IC : DOC_IC}</span><span class="c-chip__b"><span class="c-chip__k">${esc(label)}</span><span class="c-chip__t">${esc(text)}</span></span>${remove}</span>`;
}
function paintAttachments(animateIndex = -1) {
  attEl.hidden = !attachments.length;
  attEl.innerHTML = attachments.map((att, index) => chipHTML(att, true, index)).join('');
  if (animateIndex < 0 || reduce) return;
  const chip = attEl.children[animateIndex];
  if (chip) chip.animate([{ opacity: 0, transform: 'translateY(10px) scale(.96)' }, { opacity: 1, transform: 'none' }], { duration: 360, delay: 180, easing: 'cubic-bezier(.2,.9,.3,1.2)', fill: 'backwards' });
}
function focusInput() {
  const gen = S.sessionGen;
  setTimeout(() => {
    if (gen === S.sessionGen && isShown()) $('#aChatInput').focus({ preventScroll: true });
  }, reduce ? 0 : 380);
}
// Новость или разбор прикрепляется один раз: повторный клик не плодит одинаковые плашки
function attachNews(id, label = 'Новость') {
  const it = byId(id);
  if (!it) return;
  attachments = attachments.filter((att) => att.kind !== 'news');
  attachments.unshift({ kind: 'news', id, label, title: cut(it.headline || it.title, 120) });
  paintAttachments(0);
  focusInput();
}
function attachDigest(id, title) {
  attachments = attachments.filter((att) => att.kind !== 'news');
  attachments.unshift({ kind: 'news', id, label: 'Сводка', title: cut(title || 'Сводка новостей', 120) });
  paintAttachments(0);
  focusInput();
}
function attachQuote(text) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim().slice(0, 700);
  if (!clean) return;
  attachments = attachments.filter((att) => !(att.kind === 'quote' && att.text === clean));
  attachments.push({ kind: 'quote', text: clean });
  paintAttachments(attachments.length - 1);
  focusInput();
}
function clearAttachments() {
  attachments = [];
  paintAttachments();
}
attEl.addEventListener('click', (event) => {
  const remove = event.target.closest('[data-att-x]');
  if (!remove) return;
  attachments.splice(+remove.dataset.attX, 1);
  paintAttachments();
  $('#aChatInput').focus({ preventScroll: true });
});

function composeMessage(question) {
  const lines = [];
  for (const att of attachments) {
    if (att.kind === 'news') lines.push(`Прикреплено: ${att.label} «${att.title}»`);
    else lines.push('> ' + att.text);
  }
  lines.push(question);
  return lines.join('\n');
}
function splitMessage(text) {
  const chips = [];
  const rest = [];
  for (const line of String(text || '').split('\n')) {
    const attached = line.match(ATTACH_LINE);
    const quoted = line.match(QUOTE_LINE);
    if (attached) {
      const parts = attached[1].match(/^(\S+)\s+«(.*)»$/);
      chips.push({ kind: 'news', label: parts ? parts[1] : 'Новость', title: parts ? parts[2] : attached[1] });
    } else if (quoted) chips.push({ kind: 'quote', text: quoted[1] });
    else rest.push(line);
  }
  return { chips, text: rest.join('\n').trim() };
}
function me(q, p = pane(chatAgent)) {
  const { chips, text } = splitMessage(q);
  const chipsHTML = chips.length ? `<div class="a-msg__att">${chips.map((att) => chipHTML(att, false)).join('')}</div>` : '';
  p.insertAdjacentHTML('beforeend', `<div class="a-msg a-msg--me">${chipsHTML}${text ? `<div class="a-msg__q">${esc(text)}</div>` : ''}</div>`);
}

const agentStatus = (a) => (editor ? `Правит текст ${isDigestCtx(editor.id) ? 'сводки' : 'разбора'} по вашей просьбе` : a.all ? 'По данным компании и аналитике банка' : a.watch);
function paintSugg() {
  const onDigest = isDigestCtx(S.chatCtx);
  const ctx = onDigest ? { digest: true } : S.chatCtx ? byId(S.chatCtx) : null, a = chatAgent;
  const editHints = onDigest
    ? ['Добавь пункт в «Что сделать»', 'Сократи общую картину до двух предложений', 'Перепиши темы проще для руководителя']
    : ['Добавь пункт в «Что сделать»', 'Сократи раздел «Что случилось»', 'Перепиши проще для руководителя'];
  const list = editor ? editHints
    : onDigest ? ['Что из этого самое срочное?', 'Как это вместе скажется на наших деньгах?', 'Что поручить команде на этой неделе?']
    : ctx ? ['Что это меняет для нас?', 'Что говорит Альфа-Банк?', 'Что сделать в первую очередь?']
    : a.all ? ['Что важно на этой неделе?', 'Как ставка ЦБ влияет на наши кредиты?', 'Какие риски у наших контрагентов?']
    : [`Что нового по теме «${a.name}»?`, 'Какой главный риск сейчас?', 'Что говорит аналитика банка?'];
  const used = !!pane(a, S.chatCtx).querySelector('.a-msg--me');
  $('#aChatSugg').hidden = used && !ctx && !editor;
  $('#aChatSugg').innerHTML = list.map((s) => `<button type="button" data-q="${esc(s)}">${esc(s)}</button>`).join('');
  $('#aChatInput').placeholder = editor ? 'Попросите добавить, переписать или сократить текст'
    : onDigest ? 'Спросите про события сводки' : 'Спросите или уточните факт о компании';
}
async function loadHistory(a, ctxId = S.chatCtx) {
  const gen = S.sessionGen;
  const p = pane(a, ctxId);
  if (p.dataset.loaded) return;
  p.dataset.loaded = '1';
  if (p.dataset.edit) {
    const what = p.dataset.edit.startsWith(DIGEST_PREFIX) ? 'сводки' : 'разбора';
    bot(`<p>Помогу с текстом ${what}: попросите добавить пункт, переписать абзац или сократить раздел. Текст можно править и самому, прямо в документе.</p>`, p);
    return;
  }
  try {
    const h = await API.get(chatQuery(a, ctxId));
    if (gen !== S.sessionGen) return;
    for (const m of h.items || []) {
      if (m.role === 'user') me(String(m.content || ''), p);
      else bot(answerHTML(String(m.content || ''), m.refs || {}) + offerChips(m.offers), p);
    }
    if ((h.items || []).length) p.insertAdjacentHTML('afterbegin', '<p class="c-sep">Прошлая переписка</p>');
  } catch (_) {}
  if (gen !== S.sessionGen) return;
  // У чата по событию нет приветствия: новость прикреплена к полю ввода, первый вопрос пишет человек
  if (!p.children.length && !ctxId) {
    bot(a.all
      ? `<p>Альфи отвечает с учётом профиля «${esc(S.me ? S.me.company.title : 'компании')}»: отрасль, ВЭД, продукты банка, контрагенты и группа. В ответах есть ссылки на новости и аналитику Альфа-Банка.</p>`
      : `<p><b>${esc(a.name)}</b> ${a.task ? `отвечает за тему: ${esc(a.task)}.` : `следит за темой: ${esc(a.watch)}.`}</p>`, p);
  }
  if (p === pane(chatAgent, S.chatCtx)) scrollLog();
}

/* ---------- Где показана панель чата ----------
   Обычно в своём окне. Разбор может забрать её к себе (host), тогда окно чата не открывается и сцены нет. */
let host = null;
const isShown = () => chat.open || !!host;
function hostChat(container) {
  host = container;
  container.appendChild(chatPanel);
  chatPanel.classList.add('is-hosted');
}
function releaseChat() {
  if (!host) return;
  host = null;
  editor = null;
  chatPanel.classList.remove('is-hosted');
  chat.appendChild(chatPanel);
  clearAttachments();
}
// editor: { id, run(question, quote) → Promise<{ reply, ops }> }. Пока он задан, сообщения уходят ему, а не в обычный чат
function setEditor(next) {
  editor = next;
}

function paintHead() {
  chatTitle.textContent = editor ? `${chatAgent.name} · правка текста` : chatAgent.name;
  chatSt.textContent = agentStatus(chatAgent);
  mount(chatAva, chatAgent.kind);
  $('#aChatClear').hidden = !!editor;
}

function openChat(person, ctxId) {
  if (!S.me) { document.dispatchEvent(new Event('alfi:login')); return; }
  const opening = !chat.open && !host;
  const previous = chatId(chatAgent, S.chatCtx);
  if (person) chatAgent = person;
  if (ctxId !== undefined) S.chatCtx = ctxId;
  // Другая переписка: вложения от прошлой не переезжают
  if (!opening && previous !== chatId(chatAgent, S.chatCtx)) clearAttachments();
  paintHead();
  if (!host) mount($('#aFabBuddy'), chatAgent.kind, 160);
  const cur = pane(chatAgent, S.chatCtx);
  panes.forEach((p) => { p.hidden = p !== cur; });
  if (!reduce) cur.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200 });
  paintSugg();
  markChat(S.chatCtx);
  if (!host && opening) openShell(true);
  loadHistory(chatAgent, S.chatCtx);
  scrollLog();
  focusInput();
}
onOpenThread((agent, newsId) => openChat(agent, newsId));

function waitingBubble(p) {
  const t = bot('<span class="a-typing"><i></i><i></i><i></i></span><p class="c-tools"></p>', p);
  return t.querySelector('.a-msg__b');
}

async function askEditor(q, p, id) {
  const current = editor;
  const quote = attachments.filter((att) => att.kind === 'quote').map((att) => att.text).join('\n');
  const message = composeMessage(q);
  me(message, p);
  clearAttachments();
  const b = waitingBubble(p);
  b.querySelector('.c-tools').textContent = isDigestCtx(current.id) ? 'Правлю текст сводки' : 'Правлю текст разбора';
  scrollLog();
  const run = { done: null };
  runs.set(id, run);
  try {
    const result = await current.run(q, quote);
    const applied = result.applied || 0;
    const note = applied ? `<p class="c-meta">Изменений в тексте: ${applied}. Они подсвечены в документе</p>` : '';
    b.innerHTML = `<p>${esc(result.reply || 'Готово')}</p>${note}`;
  } catch (error) {
    b.innerHTML = `<p class="c-err">Не получилось внести правку: ${esc(error.message)}. Текст можно поправить вручную.</p>`;
  } finally {
    runs.delete(id);
    scrollLog();
  }
}

function say(q) {
  if (!S.me) return;
  const a = chatAgent, ctxId = S.chatCtx || null, id = chatId(a, ctxId);
  if (runs.get(id)) { toast(`${a.name} ещё отвечает на прошлый вопрос`); return; }
  if (!isShown()) openChat();
  const p = pane(a, ctxId);
  if (editor) { askEditor(q, p, id); return; }
  const message = composeMessage(q);
  me(message, p);
  clearAttachments();
  if (!ctxId) $('#aChatSugg').hidden = true;
  const b = waitingBubble(p), tl = () => b.querySelector('.c-tools');
  const follow = () => { if (!p.hidden) scrollLog(); };
  follow();
  const used = [];
  const body = isDigestCtx(ctxId)
    ? { message: message.slice(0, 2000), news_id: null, digest_id: digestOf(ctxId) }
    : { message: message.slice(0, 2000), news_id: ctxId };
  const run = API.stream('/api/chat', { method: 'POST', body, onEvent: (type, ev) => {
    const d = ev.data || {};
    if (type === 'tool' && tl()) { used.push(toolT(d.tool)); tl().textContent = 'Смотрим: ' + used.join(', '); }
    else if (type === 'guard' && tl()) tl().textContent = ev.title + (d.text ? `. ${d.text}` : '');
    else if (type === 'final') {
      const clarNote = d.clarification_saved && ctxId && !isDigestCtx(ctxId)
        ? `<p class="c-clar"><button type="button" class="btn btn--secondary" data-ins-refresh="${esc(ctxId)}">Обновить разбор с учётом уточнения</button></p>`
        : '';
      b.innerHTML = answerHTML(d.text, d.refs) + offerChips(d.offers) + clarNote;
      if (p.hidden) toast(`Ответ готов: ${a.name}`);
      refreshChats();
    } else if (type === 'error') b.innerHTML = `<p class="c-err">Не получилось ответить: ${esc(d.message || ev.title)}. Попробуйте ещё раз.</p>`;
    follow();
  } });
  runs.set(id, run);
  run.done.catch((e) => { b.innerHTML = `<p class="c-err">${esc(e.message)}</p>`; }).finally(() => { if (runs.get(id) === run) { runs.delete(id); follow(); } });
}
chat.addEventListener('click', (e) => {
  if (e.target === chat) closeChat();
});
chatPanel.addEventListener('click', (e) => {
  if (e.target.closest('.a-chat__x')) {
    if (host) document.dispatchEvent(new Event('alfi:chat-hide'));
    else closeChat();
    return;
  }
  const refBtn = e.target.closest('[data-ins-refresh]');
  if (refBtn) {
    const nid = refBtn.dataset.insRefresh;
    if (!host) closeChat(true);
    document.dispatchEvent(new CustomEvent('alfi:open-insight', { detail: { id: nid, force: true } }));
  }
});
$('#aChatClear').addEventListener('click', async (e) => {
  const btn = e.currentTarget, a = chatAgent, ctxId = S.chatCtx || null, p = pane(a, ctxId);
  if (!btn.dataset.armed) { btn.dataset.armed = '1'; toast('Нажмите ещё раз, чтобы удалить переписку'); setTimeout(() => { delete btn.dataset.armed; }, 3000); return; }
  delete btn.dataset.armed;
  try { await API.del(chatQuery(a, ctxId)); } catch (error) { if (error.name !== 'AbortError') toast(error.message); return; }
  p.innerHTML = ''; delete p.dataset.loaded; loadHistory(a, ctxId);
  refreshChats();
  toast('Переписка удалена');
});
$('#aChatForm').addEventListener('submit', (e) => {
  e.preventDefault();
  const input = $('#aChatInput');
  let question = input.value.trim();
  // Только фрагмент без вопроса: тоже можно отправить, вопрос подставляется по смыслу
  if (!question && attachments.some((att) => att.kind === 'quote')) question = editor ? 'Перепиши этот фрагмент понятнее' : 'Объясни этот фрагмент';
  if (!question) return;
  say(question);
  input.value = '';
});
$('#aFab').addEventListener('click', () => openChat(ALFI, null));
new IntersectionObserver(([e]) => { $('#aFab').hidden = e.isIntersecting; }, { threshold: 0.15 }).observe(stageEl);
/* Плавающий Альфи не ложится на кнопки карточек. Листают вниз: уезжает. Остановились или листают вверх: возвращается,
   а если под ним оказалась кнопка («Прочитано», «Задать вопрос»), приподнимается над ней или прячется */
const fabEl = $('#aFab');
const fabFit = (() => {
  let lastY = scrollY, down = false, t = 0;
  const hits = (r) => $$('#aCards button, #aCards a, #fMore, .f-tools button, .a-tab').some((el) => {
    const b = el.getBoundingClientRect();
    return b.width && b.right > r.left - 6 && b.left < r.right + 6 && b.bottom > r.top - 6 && b.top < r.bottom + 6;
  });
  const fit = () => {
    if (fabEl.hidden) { fabEl.classList.remove('is-away'); fabEl.style.removeProperty('--lift'); return; }
    // Базовое место кнопки без сдвига: offset* не учитывает translate и идущую анимацию
    const r0 = { left: fabEl.offsetLeft, top: fabEl.offsetTop, right: fabEl.offsetLeft + fabEl.offsetWidth, bottom: fabEl.offsetTop + fabEl.offsetHeight };
    let lift = 0;
    while (lift <= 120 && hits({ left: r0.left, right: r0.right, top: r0.top - lift, bottom: r0.bottom - lift })) lift += 12;
    if (lift > 120) { fabEl.classList.add('is-away'); return; }
    fabEl.classList.toggle('is-away', down);
    if (lift) fabEl.style.setProperty('--lift', `-${lift}px`); else fabEl.style.removeProperty('--lift');
  };
  addEventListener('scroll', () => {
    const y = scrollY, dy = y - lastY;
    if (Math.abs(dy) >= 6) { down = dy > 0 && y > 240 && y + innerHeight < document.documentElement.scrollHeight - 80; lastY = y; fabEl.classList.toggle('is-away', down); }
    clearTimeout(t); t = setTimeout(() => { down = false; fit(); }, 160);
  }, { passive: true });
  addEventListener('resize', () => { clearTimeout(t); t = setTimeout(fit, 160); });
  return () => { clearTimeout(t); t = setTimeout(fit, 60); };
})();
new MutationObserver(fabFit).observe(fabEl, { attributes: true, attributeFilter: ['hidden'] });

function resetChat() {
  closing = null;
  chat.classList.remove('is-closing');
  undock();
  releaseChat();
  if (chat.open) chat.close();
  chatAgent = ALFI;
  panes.clear();
  runs.clear();
  log.replaceChildren();
  clearAttachments();
  $('#aChatInput').value = '';
  $('#aChatSugg').replaceChildren();
  chatTitle.textContent = ALFI.name;
  chatSt.textContent = '';
  mount(chatAva, 'alfi');
  mount($('#aFabBuddy'), 'alfi', 160);
  delete $('#aChatClear').dataset.armed;
}

export { openChat, say, chat, closeChat, fabFit, KIND_T, resetChat, attachNews, attachDigest, attachQuote, hostChat, releaseChat, setEditor, clearAttachments };
