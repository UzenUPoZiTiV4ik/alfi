import { S, isRead, visible, inTab, ofArea, ofDue, FEED_STEP, byId } from './state.js';
import { syncDateFilter, rangeLabel } from './deadlines.js';
import { esc, cut, kindOf, safeUrl, icon, KIND, plural, ago, $, reduce, $$, fmt, toast } from './ui.js';
import { ALFI, mount } from './people.js';
import { fabFit, chat } from './chat.js';
import { writeFilters, readFilters } from './url.js';
import { API, assertCurrent } from './api.js';
import { renderChats } from './chats.js';
import { renderDigests } from './digest.js';
import { renderHero } from './summary.js';
import { saveWarm } from './warm.js';

/* ---------- Карточка ленты ----------
   Наверху событие и первоисточник. Ниже то, что читается за пару секунд: сколько это может стоить компании
   (оценка AI) и до какого срока, затем что сделать сейчас и что думает Альфа-Банк (ссылка на страницу PDF). */
const IMPACT = { negative: 'is-neg', positive: 'is-pos', mixed: 'is-mix' };
const IMPACT_T = { negative: 'во вред', positive: 'на пользу', mixed: 'и плюс, и минус' };
// Знак влияния: линия тренда вверх или вниз, «±» когда событие и помогает, и мешает
const TREND = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
const SIGN = {
  negative: ['is-neg', TREND('M4 7l6 6 3.5-3.5L20 16M20 10.5V16h-5.5'), 'во вред'],
  positive: ['is-pos', TREND('M4 17l6-6 3.5 3.5L20 8M20 13.5V8h-5.5'), 'на пользу'],
  mixed: ['is-mix', TREND('M12 4.5v8M8 8.5h8M8 18.5h8'), 'и плюс, и минус']
};
// Цвет оценки влияния: сначала по знаку в самой оценке («−30 млн», «+2%»), иначе по типу события
const KIND_SIGN = { risk: 'is-neg', chance: 'is-pos', mixed: 'is-mix' };
function impactClass(text, kind) {
  // дефис внутри диапазона («30-50») не минус, поэтому смотрим только на начало и на настоящий знак «−»
  const startsNegative = /^\s*(≈\s*)?[−-]/.test(text);
  const startsPositive = /^\s*(≈\s*)?\+/.test(text);
  const hasTrueMinus = /−\s*\d/.test(text);
  if (startsNegative || (hasTrueMinus && !startsPositive)) return 'is-neg';
  if (startsPositive) return 'is-pos';
  return KIND_SIGN[kind] || '';
}

/* Срок на карточке: «до 15 декабря» и сколько осталось. Откуда срок, честно подписываем:
   из новости, оценка AI или просто ориентир по срочности */
const MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
const DUE_SOURCE = { news: 'из новости', ai: 'оценка AI', rule: 'ориентир' };
const SOON_DAYS = 7;

function dueDate(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
  if (!match) return '';
  const [, year, month, day] = match;
  const sameYear = +year === new Date().getFullYear();
  return `${+day} ${MONTHS_GEN[+month - 1]}${sameYear ? '' : ` ${year}`}`;
}

function dueLeft(days) {
  if (days == null || days < 0) return '';
  if (days === 0) return 'сегодня';
  if (days === 1) return 'завтра';
  return `через ${days} ${plural(days, 'день', 'дня', 'дней')}`;
}

function keysHTML(it) {
  const impact = String(it.impact || '').trim();
  const due = dueDate(it.due_date || it.effective_date);
  if (!impact && !due) return '';
  const left = dueLeft(it.due_days);
  const soon = it.due_days != null && it.due_days <= SOON_DAYS;
  const note = String(it.due_note || it.deadline_label || '').trim();
  const impactCell = impact ? `<div class="f-key ${impactClass(impact, it.kind)}">
      <p class="f-key__k">Влияние на компанию <span>оценка AI</span></p>
      <p class="f-key__v">${esc(impact)}</p>
    </div>` : '';
  const dueCell = due ? `<div class="f-key f-key--due${soon ? ' is-soon' : ''}">
      <p class="f-key__k">Дедлайн <span>${DUE_SOURCE[it.due_source] || ''}</span></p>
      <p class="f-key__v">до ${esc(due)}${left ? ` <small>· ${left}</small>` : ''}</p>
      ${note ? `<p class="f-key__n">${esc(note)}</p>` : ''}
    </div>` : '';
  return `<div class="f-keys${impactCell && dueCell ? ' is-two' : ''}">${impactCell}${dueCell}</div>`;
}

// Одинаковую цитату банка у соседних карточек показываем один раз
function bankKey(it) {
  const bank = it.bank_refs?.[0];
  if (!bank || S.gone.has(it.id)) return '';
  return JSON.stringify([bank.id || `${bank.doc_title}|${bank.page}`, bank.note || bank.text]);
}

function card(it, noBank) {
  if (S.gone.has(it.id)) {
    return `<div class="a-gone" data-id="${esc(it.id)}"><span>Новость «${esc(cut(it.headline || it.title, 90))}» скрыта. Похожие будем показывать реже.</span><button data-undo="${esc(it.id)}">Вернуть</button></div>`;
  }
  const k = kindOf(it), src = safeUrl(it.url);
  const bank = noBank ? null : (it.bank_refs || [])[0], bankUrl = bank && safeUrl(bank.url);
  const step = it.action && !/^(Разобрать|Не требуется)/i.test(it.action) ? it.action : '';
  const keys = keysHTML(it);
  // Если оценки ещё нет (новость только пришла), показываем короткий лид, чтобы карточка не была пустой
  const showLead = !it.impact && !step && it.lead;
  return `
    <article class="a-card f-card is-${k}${it.user ? ' is-user' : ''}" data-id="${esc(it.id)}">
      <header class="f-head">
        <span class="f-ic is-${k}" title="${esc(it.icon_label || it.main_factor_label || '')}">${icon(it)}</span>
        <p class="f-meta">
          ${it.urgency >= 3 ? `<span class="f-badge is-urgent">Срочно${S.tab === k ? '' : ` · ${KIND[k]}`}</span>` : S.tab === k ? '' : `<span class="f-badge is-${k}">${KIND[k]}</span>`}
          <span class="f-meta__s">${src ? `<a href="${esc(src)}" target="_blank" rel="noopener noreferrer">${esc(it.source)}</a>` : esc(it.source)}${it.n_sources > 1 ? ` <span class="f-meta__n" title="Ещё ${it.n_sources - 1} ${plural(it.n_sources - 1, 'источник', 'источника', 'источников')}">+${it.n_sources - 1}</span>` : ''}</span>
          <time class="f-date" datetime="${esc(it.published || '')}">${esc(ago(it.published))}</time>${it.user ? '<span class="c-mine">ваша новость</span>' : ''}
        </p>
        ${isRead(it) ? `<button class="f-read is-back" data-unread="${esc(it.id)}" aria-label="Вернуть в ленту" title="Вернуть в ленту"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 7 4.5 11.5 9 16M5 11.5h9.5a5 5 0 0 1 0 10H12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg><span class="f-read__t">Вернуть</span></button>`
          : `<button class="f-read" data-read="${esc(it.id)}" aria-label="Отметить прочитанным" title="Отметить прочитанным"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12.5 4.2 4.2L19 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg><span class="f-read__t">Прочитано</span></button>`}
        <h3 class="a-card__title f-title">${esc(it.headline || it.title)}</h3>
      </header>
      <div class="f-body">
        ${showLead ? `<p class="f-lead">${esc(cut(it.lead, 220))}</p>` : ''}
        ${keys}
        ${step || bankUrl ? `<div class="f-panel${step && bankUrl ? ' is-two' : ''}">
          ${step ? `<div class="f-panel__c"><p class="f-panel__k">Что сделать сейчас <span>вывод AI</span></p><p class="f-panel__t">${esc(step)}</p></div>` : ''}
          ${bankUrl ? `<a class="f-panel__c f-panel__bank" href="${esc(bankUrl)}" target="_blank" rel="noopener noreferrer" title="${esc(bank.doc_title)}">
            <p class="f-panel__k"><svg class="ic" aria-hidden="true"><use href="#i-bank"/></svg>Мнение Альфа-Банка <span>стр.&nbsp;${esc(bank.page)}</span></p>
            <p class="f-panel__q">${esc(bank.note || bank.text)}</p></a>` : ''}
        </div>` : ''}
      </div>
      <footer class="a-card__acts f-acts">
        ${insightButton(it)}
        <button class="f-ask" type="button" data-askabout="${esc(it.id)}" aria-label="Задать вопрос Альфи об этой новости"><span class="f-ask__ava" data-ava="alfi"></span><span class="f-ask__t">Задать вопрос</span><span class="f-ask__s" aria-hidden="true">Спросить</span></button>
      </footer>
    </article>`;
}
/* Кнопка разбора: готовый открывается красной кнопкой со стрелкой, ещё не готовый - светлой кнопкой «Подготовить разбор» */
// Черновик разбора: лист с недописанными строками, при наведении строки дописываются (pathLength=1 для анимации в CSS)
const DRAFT_IC = '<svg class="ic f-go__doc" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/><path class="f-go__ln" pathLength="1" d="M9 11h6"/><path class="f-go__ln" pathLength="1" d="M9 14h6"/><path class="f-go__ln" pathLength="1" d="M9 17h4"/></svg>';
// Готовый разбор: тот же лист, но строки дописаны. При наведении они по очереди подсвечиваются, как будто разбор читают
const DOC_IC = '<svg class="ic f-go__doc" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/><path class="f-go__rd" d="M9 11h6"/><path class="f-go__rd" d="M9 14h6"/><path class="f-go__rd" d="M9 17h4"/></svg>';
const GO_IC = '<svg class="ic f-go__arr" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

function insightButton(it) {
  if (it.has_insight) return `<button class="f-go f-go--open" type="button" data-ins="${esc(it.id)}">${DOC_IC}<span>Открыть разбор</span>${GO_IC}</button>`;
  return `<button class="f-go f-go--make" type="button" data-ins="${esc(it.id)}">${DRAFT_IC}<span>Подготовить разбор</span></button>`;
}

const sigOf = (it) => [S.gone.has(it.id), isRead(it), it.has_insight, it.insight_readiness || '', it.urgency, it.impact, it.icon, it.due_date, it.relevance, it.action, it.kind].join('|');

// Лента не перерисовывается целиком: карточки переиспользуются, новые проявляются, остальные съезжают (FLIP)
function renderFeed(quiet) {
  const wrap = $('#aCards');
  const list = visible();
  const more = $('#fMore');
  more.hidden = !S.feed?.has_more;
  more.textContent = 'Показать ещё';
  const animate = !quiet && !reduce;
  $$('.a-empty', wrap).forEach((el) => el.remove());
  wrap.removeAttribute('aria-busy');
  const wrapTop = wrap.getBoundingClientRect().top;
  const prev = new Map();
  for (const el of wrap.querySelectorAll('[data-id]')) prev.set(el.dataset.id, el.getBoundingClientRect());
  const have = new Map([...wrap.querySelectorAll('[data-id]')].map((el) => [el.dataset.id, el]));
  const want = new Set(list.map((it) => it.id));

  for (const [id, el] of [...have]) {
    if (want.has(id)) continue;
    have.delete(id);
    if (!animate) { el.remove(); continue; }
    const r = prev.get(id);
    el.style.cssText += `position:absolute;left:0;top:${r.top - wrapTop}px;width:${r.width}px;height:${r.height}px;margin:0;pointer-events:none;z-index:0;`;
    const a = el.animate([{ opacity: 1 }, { opacity: 0, transform: 'translateY(-4px)' }], { duration: 130, easing: 'cubic-bezier(.4,0,.7,1)', fill: 'both' });
    a.finished.then(() => el.remove(), () => el.remove());
  }
  const entering = [];
  let previousBank = '';
  list.forEach((it) => {
    const key = bankKey(it);
    const noBank = Boolean(key) && key === previousBank;
    previousBank = key;
    const sig = JSON.stringify(it) + sigOf(it) + (noBank ? '|nb' : '') + '|' + S.tab;
    let el = have.get(it.id);
    have.delete(it.id);
    if (el && el.dataset.sig === sig) { wrap.appendChild(el); return; }
    const tmp = document.createElement('div');
    tmp.innerHTML = card(it, noBank);
    const fresh = tmp.firstElementChild;
    fresh.dataset.sig = sig;
    if (el) el.replaceWith(fresh); else wrap.appendChild(fresh);
    wrap.appendChild(fresh);
    if (!el) entering.push(fresh);
  });
  if (!list.length) {
    wrap.insertAdjacentHTML('beforeend', S.feed && S.dueFrom ? `<div class="a-empty">Со сроком ${esc(rangeLabel(S.dueFrom, S.dueTo))} в этой вкладке событий нет. <button type="button" class="a-empty__link" id="fDateEmptyX">Снять фильтр по сроку</button></div>` : S.feed ? `<div class="a-empty">${S.tab === 'read' ? 'Прочитанных пока нет. Отмечайте новости кнопкой «Прочитано», и они соберутся здесь.' : 'Новых событий в этой вкладке нет.'}</div>` : '<div class="a-empty">Загружаем ленту…</div>');
  }
  for (const el of wrap.querySelectorAll('[data-ava]')) if (!el.firstChild) mount(el, ALFI.kind);
  if (animate) {
    for (const el of wrap.querySelectorAll('[data-id]')) {
      const r0 = prev.get(el.dataset.id), r1 = el.getBoundingClientRect();
      if (!r0) { el.animate([{ opacity: 0, transform: 'translateY(8px)' }, { opacity: 1, transform: 'none' }], { duration: 260, easing: 'cubic-bezier(.2,0,0,1)', fill: 'both' }); continue; }
      const dy = r0.top - r1.top;
      if (Math.abs(dy) >= 1) el.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }], { duration: 240, easing: 'cubic-bezier(.2,0,0,1)' });
    }
  }
  $$('.a-tab').forEach((t) => {
    const n = S.items.filter((it) => inTab(it, t.dataset.tab) && ofArea(it) && ofDue(it) && !S.gone.has(it.id)).length;
    t.hidden = t.dataset.tab === 'read' && S.tab !== 'read' && !S.items.some(isRead);
    t.querySelector('sup').textContent = n;
    t.setAttribute('aria-label', `${t.firstChild.textContent}, ${n}`);
    t.setAttribute('aria-selected', String(t.dataset.tab === S.tab));
    t.tabIndex = t.dataset.tab === S.tab ? 0 : -1;
  });
  const f = $('#aFilter'), tok = [];
  if (S.area) tok.push(`<button class="a-token" data-cleararea aria-label="Снять фильтр: ${esc(S.areaLabel || '')}">${esc(S.areaLabel || '')}<svg class="ic ic--sm"><use href="#i-close"/></svg></button>`);
  f.hidden = !tok.length; f.innerHTML = tok.join('');
  syncDateFilter();
  fabFit();
}

/* ---------- Плавная смена ленты: другой помощник или вкладка ----------
   Если вы ниже начала ленты, страница сначала плавно доезжает до вкладок, и только потом карточки меняются.
   Старые гаснут, новые проявляются по очереди. Высота ленты держится, пока идёт прокрутка,
   поэтому короткий список не обрывает страницу под вами. */
let swapping = 0;
const waitScroll = (y) => new Promise((res) => {
  if (reduce || Math.abs(scrollY - y) < 4) { scrollTo(0, y); res(); return; }
  scrollTo({ top: y, behavior: 'smooth' });
  let last = scrollY, still = 0;
  const t0 = performance.now();
  const tick = () => {
    if (Math.abs(scrollY - last) < 0.5) still++; else still = 0;
    last = scrollY;
    if (still > 4 || Math.abs(scrollY - y) < 2 || performance.now() - t0 > 900) res(); else requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
});
async function swapFeed(apply) {
  const wrap = $('#aCards'), bar = $('.a-feed__bar');
  const my = ++swapping;
  apply();
  writeFilters();
  // вкладки и счётчики отвечают сразу, карточки догоняют
  $$('.a-tab').forEach((t) => { t.setAttribute('aria-selected', String(t.dataset.tab === S.tab)); t.tabIndex = t.dataset.tab === S.tab ? 0 : -1; });
  if (reduce || chat.open) { renderFeed(true); return; }
  const old = $$('[data-id]', wrap);
  wrap.style.minHeight = wrap.offsetHeight + 'px';
  const top = bar.getBoundingClientRect().top + scrollY - (parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--topbar-h')) || 64) - 12;
  const fade = Promise.all(old.filter((el) => { const r = el.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; })
    .map((el) => el.animate([{ opacity: 1 }, { opacity: 0, transform: 'translateY(-6px) scale(.99)' }], { duration: 160, easing: 'ease-in', fill: 'forwards' }).finished.catch(() => {})));
  await Promise.all([scrollY > top + 40 ? waitScroll(top) : Promise.resolve(), fade]);
  if (my !== swapping) return;
  old.forEach((el) => el.remove());
  renderFeed(true);
  const fresh = $$('[data-id], .a-empty', wrap);
  fresh.forEach((el, i) => {
    if (i > 7) return;
    el.animate([{ opacity: 0, transform: 'translateY(14px)' }, { opacity: 1, transform: 'none' }], { duration: 320, delay: i * 45, easing: 'cubic-bezier(.2,.9,.3,1)', fill: 'backwards' });
  });
  // высота плавно доезжает до новой
  const from = parseFloat(wrap.style.minHeight) || 0;
  wrap.style.minHeight = '';
  const to = wrap.offsetHeight;
  if (to < from) wrap.animate([{ minHeight: from + 'px' }, { minHeight: to + 'px' }], { duration: 360, easing: 'cubic-bezier(.4,0,.2,1)' });
}

/* ---------- Фоновая работа сервера: крутим иконку обновления и озвучиваем для скринридера ---------- */
function renderLive() {
  const feed = S.feed;
  if (!feed) return;

  // Статус виден, только пока сервер действительно собирает новости или оценивает их. Очередь на оценку без идущей работы не загрузка
  let busyText = '';
  if (feed.ingest_running) busyText = 'Обновляем ленту';
  else if (feed.triage_running) busyText = 'Альфи уточняет оценки новых событий';

  $('#fLive').textContent = busyText;
}

let requestId = 0;
let searchTimer;
let failures = 0;
let statusKey = '';
const statusSignature = status => JSON.stringify([status.triage_running,
  status.ingest_running, status.ingest?.finished, status.ingest?.new, status.ingest?.sources, status.demo_published]);

function resetFeed() {
  requestId++;
  swapping++;
  clearTimeout(searchTimer);
  failures = 0;
  statusKey = '';
  $('#aCards').style.minHeight = '';
  $('#fMore').disabled = false;
}

function reportFeedError(error) {
  failures++;
  $('#fNotice').textContent = error.status === 403 ? 'Нет доступа к ленте' : 'Не удалось обновить ленту, пробуем снова…';
  if (!S.feed) $('#aCards').innerHTML = '<div class="a-empty"><button class="btn btn--ghost" type="button" data-retry>Повторить</button></div>';
}

function schedulePoll(retryFeed = false) {
  clearTimeout(S.pollT);
  const gen = S.sessionGen;
  const id = requestId;
  const delay = Math.min(60000, 5000 * 2 ** Math.max(0, failures - 1));
  S.pollT = setTimeout(async () => {
    try {
      const status = await API.get('/api/feed/status');
      if (gen !== S.sessionGen || id !== requestId) return;
      if (retryFeed || statusSignature(status) !== statusKey) {
        await loadFeed(true);
        return;
      }
      failures = 0;
      $('#fNotice').textContent = '';
    } catch (error) {
      if (gen !== S.sessionGen || id !== requestId) return;
      reportFeedError(error);
    }
    schedulePoll(retryFeed);
  }, delay);
}

/** @returns {Promise<import('./types.js').FeedResponse>} */
async function fetchPage(offset, force, gen) {
  const url = '/api/feed?' + new URLSearchParams({ q: S.q, offset, limit: FEED_STEP });
  // Первая страница, прогретая с главной: отдаём сразу, свежая придёт фоновым обновлением
  if (S.warmFeed && offset === 0 && !S.q) {
    const warmPage = S.warmFeed;
    S.warmFeed = null;
    return warmPage;
  }
  const feedbackRevision = S.feedbackRevision;
  const key = gen + ':' + url;
  const cached = S.etags.get(key);
  const page = await API.get(url, { envelope: true,
    headers: !force && cached?.etag ? { 'If-None-Match': cached.etag } : {} });
  assertCurrent(gen);
  const fresh = page.data === null ? cached.data : page.data;
  // Свежая первая страница становится прогревом: следующий заход в ленту (в т.ч. «Назад» и снова сюда) рисуется сразу
  if (offset === 0 && !S.q && S.me && S.meta) saveWarm({ meta: S.meta, me: S.me, feed: fresh });
  if (page.data === null) return fresh;
  if (S.etags.size >= 80) S.etags.delete(S.etags.keys().next().value);
  if (feedbackRevision === S.feedbackRevision) S.etags.set(key, page);
  return page.data;
}

async function loadFeed(quiet = false, { force = false, append = false } = {}) {
  if (!S.me) return;
  const gen = S.sessionGen;
  const id = ++requestId;
  clearTimeout(S.pollT);
  const sameQuery = S.feed && S.loadedQuery === S.q;
  const pages = append && sameQuery ? [...S.pages] : [];
  const feedbackRevision = S.feedbackRevision;
  let count = sameQuery && !append ? S.pages.length : 1;
  $('#fMore').disabled = true;
  try {
    for (let i = 0; i < count; i++) {
      const last = pages.at(-1);
      if (last && !last.has_more) break;
      const offset = last ? last.offset + last.limit : 0;
      const page = await fetchPage(offset, force, gen);
      if (gen !== S.sessionGen || id !== requestId) return;
      pages.push(page);
      if (!append && !S.q && page.accumulating && i === 0 && page.has_more) count = Math.max(count, 2);
    }
    if (feedbackRevision !== S.feedbackRevision) return loadFeed(true, { force: true, append });
    failures = 0;
    $('#fNotice').textContent = '';
    if (!sameQuery || pages.length !== S.pages.length || pages.some((page, i) => page !== S.pages[i])) {
      S.pages = pages;
      S.loadedQuery = S.q;
      const last = pages.at(-1);
      S.feed = last;
      S.items = [...new Map(pages.flatMap(page => page.items.map(item => [item.id, {...item}]))).values()];
      S.gone.clear();
      S.useful.clear();
      for (const item of S.items) applyFeedback(item.id, S.feedbackPending.has(item.id) ? S.feedbackPending.get(item.id).next : item.feedback_state);
      statusKey = statusSignature(last);
      S.areaLabel = S.items.flatMap(item => item.areas || []).find(area => area.id === S.area)?.label || S.area;
      renderChats();
      renderDigests();
      renderFeed(quiet);
      renderLive();
      renderHero();
      writeFilters();
    }
    schedulePoll();
  } catch (error) {
    if (gen !== S.sessionGen || id !== requestId) return;
    reportFeedError(error);
    schedulePoll(true);
  } finally {
    if (id === requestId) $('#fMore').disabled = false;
  }
}

function applyFeedback(id, value) {
  const item = byId(id);
  if (item) item.feedback_state = value;
  S.gone[value === 'not_relevant' ? 'add' : 'delete'](id);
  S.useful[value === 'useful' ? 'add' : 'delete'](id);
}

async function rateItem(id, kind) {
  const item = byId(id);
  if (!item || S.feedbackPending.has(id)) return;
  const gen = S.sessionGen;
  const previous = item.feedback_state;
  const next = kind.startsWith('undo') ? null : kind;
  S.feedbackPending.set(id, { next });
  const paint = value => {
    applyFeedback(id, value);
    renderFeed(true);
    renderHero();
  };
  paint(next);
  try {
    const response = await API.post('/api/feedback', { news_id: id, kind });
    if (gen !== S.sessionGen) return;
    S.feedbackRevision++;
    S.etags.clear();
    paint(response.state);
  } catch (error) {
    if (gen !== S.sessionGen) return;
    paint(previous);
    toast('Оценку не удалось сохранить: ' + error.message);
  } finally {
    if (gen === S.sessionGen) S.feedbackPending.delete(id);
  }
}

$('#aCards').addEventListener('click', event => {
  if (event.target.closest('[data-retry]')) loadFeed();
});
$('#fMore').addEventListener('click', () => loadFeed(false, { append: true }));
if ('IntersectionObserver' in window) {
  new IntersectionObserver(([entry]) => {
    if (entry.isIntersecting && S.feed?.accumulating && S.feed.has_more && !$('#fMore').disabled) {
      loadFeed(true, { append: true });
    }
  }, { rootMargin: '240px' }).observe($('#fMore'));
}
$('#aFeedQ').addEventListener('input', event => {
  S.q = event.target.value.trim();
  writeFilters();
  requestId++;
  clearTimeout(S.pollT);
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadFeed(true), 250);
});
const searchInput = $('#aFeedQ');

$('#aFeedClear').addEventListener('click', () => {
  searchInput.value = '';
  searchInput.dispatchEvent(new Event('input'));
  searchInput.focus();
});

// «/» с любого места страницы ставит курсор в поиск, но не мешает печатать в полях и диалогах
document.addEventListener('keydown', event => {
  const hasModifier = event.metaKey || event.ctrlKey || event.altKey;
  if (event.key !== '/' || hasModifier) return;

  const isTyping = event.target.closest?.('input, textarea, select, [contenteditable="true"]');
  const hasOpenDialog = document.querySelector('dialog[open]');
  if (isTyping || hasOpenDialog) return;

  event.preventDefault();
  searchInput.focus();
});

window.addEventListener('popstate', () => {
  clearTimeout(searchTimer);
  readFilters();
  if (!S.me) return;
  renderFeed(true);
  renderHero();
  loadFeed(true);
});

export { loadFeed, renderFeed, rateItem, swapFeed, SIGN, IMPACT_T, resetFeed, IMPACT };
