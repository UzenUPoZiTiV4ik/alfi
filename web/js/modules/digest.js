import { $, $$, esc, cut, plural, toast, modal, reduce, KIND, ago, safeUrl } from './ui.js';
import { S } from './state.js';
import { API } from './api.js';
import { ALFI, mount } from './people.js';
import { SIGN } from './feed.js';
import { deskSVG } from './insight-desk.js';
import { yieldInsight, dayLabel } from './insight.js';
import { afterDoc, paintFoot, beforeRepaint, dropEdit, closeSide } from './insight-side.js';
import { offerButton } from './offers.js';

/* ---------- Сводки за день и неделю ----------
   Справа под котом: список готовых сводок, кнопки «За день» и «За неделю» и шестерёнка расписания.
   Сводка открывается в том же окне, что и разбор: общая картина, темы из нескольких событий,
   что сделать, сами события со ссылкой на их разбор и что отслеживать.
   Внизу те же «Задать вопрос», «Редактировать» и «Поделиться», что у разбора (insight-side.js). */
const box = $('#aDig');
const listEl = $('#aDigList');
const planEl = $('#aDigPlan');
const setDialog = $('#aDigSet');
const setForm = $('#aDigSetForm');
const ins = $('#aIns');
const insBody = $('#aInsBody');
const insFoot = $('#aInsFoot');

const PERIOD_T = {
  day: { label: 'Ежедневная сводка', short: 'За день', badge: 'День', making: 'Собираю сводку за день' },
  week: { label: 'Еженедельная сводка', short: 'За неделю', badge: 'Неделя', making: 'Собираю сводку за неделю' },
  range: { label: 'Сводка по дедлайнам', short: 'За период', badge: 'Период', making: 'Собираю сводку по дедлайнам' }
};
const MONTHS_SHORT = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];
const IMPACT_CLASS = { negative: 'is-neg', positive: 'is-pos', mixed: 'is-mix' };
const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
const WEEKDAYS_ON = ['по понедельникам', 'по вторникам', 'по средам', 'по четвергам', 'по пятницам', 'по субботам', 'по воскресеньям'];
const URG_ORDER = ['now', 'week', 'month', 'quarter'];
const URG = { now: 'Сейчас', week: 'На этой неделе', month: 'В течение месяца', quarter: 'В этом квартале' };
const KIND_IMPACT = { risk: 'negative', chance: 'positive', mixed: 'mixed' };
const RUN_STAGES = [
  'Собираем новые события за период',
  'Убираем то, что не касается компании',
  'Группируем события по темам',
  'Ищем, что сделать в первую очередь',
  'Пишем сводку',
  'Сводка готова'
];
const SHOWN_ROWS = 3;
const POLL_BUILDING_MS = 2500;
const POLL_IDLE_MS = 60000;
const RUN_STEP_MS = 2600;
const MSK_OFFSET_MS = 3 * 3600e3;

let state = { settings: null, next: {}, building: [], items: [] };
let loading = 0;
let pollTimer = 0;
let runTimer = 0;
let expanded = false;
let openId = null;
// Ждём сборку, чтобы открыть её в окне, как только будет готова
let waiting = null;
let spy = null;
const docs = new Map();

/* --- Прочитанные сводки: на устройстве, для компании и роли --- */
const seenKey = () => `alfi:dig-seen:${S.me ? S.me.uid + ':' + S.me.role : ''}`;

function readSeen() {
  try {
    return new Set(JSON.parse(localStorage.getItem(seenKey()) || '[]'));
  } catch (_) {
    return new Set();
  }
}

function markSeen(id) {
  const seen = readSeen();
  if (seen.has(id)) return;
  seen.add(id);
  try {
    localStorage.setItem(seenKey(), JSON.stringify([...seen].slice(-60)));
  } catch (_) { /* хранилище может быть отключено */ }
}

/* --- Даты --- */
const timeFmt = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Moscow' });
const madeAt = (iso) => {
  const date = new Date(iso);
  return isNaN(date) ? '' : timeFmt.format(date);
};

function shortDay(iso) {
  const date = new Date(iso);
  if (isNaN(date)) return '';
  return new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', timeZone: 'Europe/Moscow' }).format(date).replace('.', '');
}

// «сегодня в 09:00», «завтра в 09:00», «в пн, 7 декабря в 09:00» (время московское)
function whenNext(iso) {
  const date = new Date(iso);
  if (isNaN(date)) return '';
  const moscow = (value) => new Date(value.getTime() + MSK_OFFSET_MS);
  const target = moscow(date);
  const today = moscow(new Date());
  const dayDiff = Math.round((Date.UTC(target.getUTCFullYear(), target.getUTCMonth(), target.getUTCDate()) - Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate())) / 864e5);
  const time = `${String(target.getUTCHours()).padStart(2, '0')}:${String(target.getUTCMinutes()).padStart(2, '0')}`;
  if (date - Date.now() < 90e3) return 'прямо сейчас';
  if (dayDiff === 0) return `сегодня в ${time}`;
  if (dayDiff === 1) return `завтра в ${time}`;
  const weekday = WEEKDAYS[(target.getUTCDay() + 6) % 7].toLowerCase();
  return `в ${weekday}, ${shortDay(date.toISOString())} в ${time}`;
}

/* ---------- Список справа ---------- */
function planText(settings) {
  if (!settings) return '';
  const parts = [];
  if (settings.day?.on) parts.push(`каждый день в ${settings.day.time}`);
  if (settings.week?.on) parts.push(`${WEEKDAYS_ON[settings.week.weekday || 0]} в ${settings.week.time}`);
  if (!parts.length) return '';
  const text = parts.join(', ');
  return text[0].toUpperCase() + text.slice(1);
}

// «22-29 ноя», «28 окт - 3 ноя», для дневной «29 ноя» (даты московские)
function shortRange(window) {
  const start = new Date(window?.from);
  const end = new Date(window?.to);
  if (isNaN(start) || isNaN(end)) return '';
  const parts = (date) => {
    const moscow = new Date(date.getTime() + MSK_OFFSET_MS);
    return { day: moscow.getUTCDate(), month: moscow.getUTCMonth(), year: moscow.getUTCFullYear() };
  };
  const from = parts(start);
  const to = parts(end);
  const sameDay = from.day === to.day && from.month === to.month && from.year === to.year;
  if (sameDay) return `${to.day} ${MONTHS_SHORT[to.month]}`;
  if (from.month === to.month) return `${from.day}-${to.day} ${MONTHS_SHORT[to.month]}`;
  return `${from.day} ${MONTHS_SHORT[from.month]} - ${to.day} ${MONTHS_SHORT[to.month]}`;
}

function rowHTML(meta, seen) {
  const period = PERIOD_T[meta.period] || PERIOD_T.day;
  const total = meta.stats?.total || 0;
  const isNew = !seen.has(meta.id) && meta.reason === 'schedule';
  const isCurrent = openId === meta.id && ins.open;
  const count = total ? `${total} ${plural(total, 'событие', 'события', 'событий')}` : 'без новых событий';
  const range = shortRange(meta.window) || ago(meta.created) || shortDay(meta.created);
  return `<li>
    <button class="a-thread g-row" type="button" data-dig="${esc(meta.id)}"${isCurrent ? ' aria-current="true"' : ''}>
      <span class="g-row__badge is-${esc(meta.period)}">${period.badge}</span>
      <span class="a-thread__txt">
        <span class="a-thread__t">${esc(meta.headline || period.label)}</span>
        <span class="a-thread__s">${esc(range)} · ${count}</span>
      </span>
      ${isNew ? '<i class="g-row__new" aria-label="Новая"></i>' : ''}
    </button>
  </li>`;
}

function buildingRowHTML(period) {
  return `<li><button class="a-thread g-row is-building" type="button" data-dig-wait="${period}">
      <span class="f-spin" aria-hidden="true"></span>
      <span class="a-thread__txt">
        <span class="a-thread__t">${PERIOD_T[period].making}…</span>
        <span class="a-thread__s">Обычно до полуминуты</span>
      </span>
    </button></li>`;
}

function paintList() {
  if (!box) return;
  if (!S.me) {
    listEl.replaceChildren();
    planEl.hidden = true;
    return;
  }
  const plan = planText(state.settings);
  planEl.hidden = !plan;
  planEl.innerHTML = plan ? `<svg class="ic" aria-hidden="true"><use href="#i-cal"/></svg><span>${esc(plan)}</span>` : '';
  const seen = readSeen();
  const rows = state.building.map(buildingRowHTML);
  const visible = expanded ? state.items : state.items.slice(0, SHOWN_ROWS);
  for (const meta of visible) rows.push(rowHTML(meta, seen));
  const hiddenCount = state.items.length - visible.length;
  if (hiddenCount > 0) rows.push(`<li><button class="g-more" type="button" data-dig-more>Все сводки · ${state.items.length}</button></li>`);
  if (expanded && state.items.length > SHOWN_ROWS) rows.push('<li><button class="g-more" type="button" data-dig-more>Свернуть</button></li>');
  if (!rows.length) {
    rows.push(`<li class="a-threads__empty">Альфи соберёт новые события за день или неделю в короткий обзор: главное, темы и что сделать. ${plan ? '' : '<button class="g-link-inline" type="button" data-dig-settings>Настроить расписание</button>'}</li>`);
  }
  listEl.innerHTML = rows.join('');
  for (const button of $$('[data-dig-make]', box)) {
    const isBuilding = state.building.includes(button.dataset.digMake);
    button.disabled = isBuilding;
    button.setAttribute('aria-busy', String(isBuilding));
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (!S.me) return;
  const delay = state.building.length || waiting ? POLL_BUILDING_MS : POLL_IDLE_MS;
  pollTimer = setTimeout(renderDigests, delay);
}

async function renderDigests() {
  if (!S.me || !box) return;
  const gen = S.sessionGen;
  const my = ++loading;
  const wasBuilding = state.building;
  if (!readSynced) {
    readSynced = true;
    syncRead();
  }
  try {
    const response = await API.get('/api/digests');
    if (gen !== S.sessionGen || my !== loading) return;
    state = response;
    // Сводка обновилась на месте (тот же id, новая версия): старую копию в памяти выбрасываем
    for (const meta of state.items) {
      const cached = docs.get(meta.id);
      if (cached && cached.created !== meta.created) docs.delete(meta.id);
    }
    for (const [period, message] of Object.entries(response.errors || {})) {
      toast(`${PERIOD_T[period]?.label || 'Сводка'} не собралась: ${message}`);
      if (waiting?.period === period) failWaiting(message);
    }
    announceFinished(wasBuilding);
  } catch (_) {
    if (gen !== S.sessionGen) return;
  }
  paintList();
  schedulePoll();
}

// Сборка закончилась: открываем сводку, которую ждали, или просто сообщаем о новой
function announceFinished(wasBuilding) {
  const finished = wasBuilding.filter((period) => !state.building.includes(period));
  if (waiting && !state.building.includes(waiting.period)) {
    const fresh = state.items.find((meta) => meta.period === waiting.period && new Date(meta.created).getTime() >= waiting.since - 5000);
    if (fresh) {
      const shouldOpen = ins.open && insBody.dataset.view === 'dig-run:' + waiting.period;
      waiting = null;
      if (shouldOpen) openDigest(fresh.id, true);
      else toast(`${PERIOD_T[fresh.period].label} готова`);
      return;
    }
  }
  for (const period of finished) {
    if (waiting?.period === period) continue;
    toast(`${PERIOD_T[period].label} готова, она в панели справа`);
  }
}

/* ---------- Сборка ----------
   Сводка за сегодня уже есть: сервер отвечает exists, и кнопка просто открывает её.
   force («Обновить» в окне): сервер обновляет сводку на месте новыми событиями и без прочитанных. */
let calendarRequest = 0;

async function calendarDigest(from, to, force = false) {
  if (!S.me || !from || !to) return;
  const gen = S.sessionGen;
  const view = 'calendar-digest:' + (++calendarRequest);
  takeDialog();
  openId = null;
  waiting = null;
  insBody.dataset.view = view;
  setHead(PERIOD_T.range.label, shortRange({ from, to }));
  insBody.innerHTML = '<p class="tr-lead r-wait" role="status"><span class="f-spin" aria-hidden="true"></span>Собираю сводку по дедлайнам…</p>';
  try {
    const result = await API.post('/api/digests', { period: 'range', date_from: from, date_to: to, force, read: [...S.read] });
    if (gen !== S.sessionGen) return;
    if (result.status === 'ready') docs.delete(result.id);
    if (ins.open && insBody.dataset.view === view) await openDigest(result.id);
    renderDigests();
  } catch (error) {
    if (gen !== S.sessionGen || !ins.open || insBody.dataset.view !== view) return;
    insBody.innerHTML = `<p class="c-err" role="alert">Не удалось собрать сводку: ${esc(error.message)}</p>`;
  }
}

document.addEventListener('alfi:calendar-digest', ({ detail }) => calendarDigest(detail?.from, detail?.to));

async function makeDigest(period, force = false) {
  if (!S.me) {
    document.dispatchEvent(new Event('alfi:login'));
    return;
  }
  if (state.building.includes(period)) {
    waiting = { period, since: Date.now() - 120e3 };
    showRun(period);
    schedulePoll();
    return;
  }
  const since = Date.now();
  let response;
  try {
    response = await API.post('/api/digests', { period, force, read: [...S.read] });
  } catch (error) {
    if (error.name !== 'AbortError') toast(error.message);
    return;
  }
  if (response.status === 'exists') {
    openDigest(response.id);
    return;
  }
  waiting = { period, since };
  showRun(period);
  state.building = [...new Set([...state.building, period])];
  paintList();
  schedulePoll();
}

// «Прочитано» живёт в браузере: отдаём список серверу, чтобы сводки по расписанию его тоже не брали
let readTimer = 0;
let readSynced = false;

function syncRead() {
  clearTimeout(readTimer);
  readTimer = setTimeout(() => {
    if (!S.me) return;
    API.put('/api/digests/read', { ids: [...S.read] }).catch(() => {});
  }, 800);
}

document.addEventListener('alfi:read-changed', syncRead);

function failWaiting(message) {
  waiting = null;
  clearInterval(runTimer);
  const run = insBody.querySelector('.b-run');
  if (!run || !insBody.dataset.view.startsWith('dig-run:')) return;
  run.classList.add('is-stopped');
  const msg = run.querySelector('[data-rmsg]');
  msg.hidden = false;
  msg.innerHTML = `<p class="b-text">Сводка не собралась: ${esc(message)}. Лента и готовые сводки работают, попробуйте ещё раз через минуту.</p>`;
}

function setHead(kicker, title) {
  $('#aInsKicker').innerHTML = kicker;
  $('#aInsTitle').textContent = title;
}

// Пока сводка собирается: тот же рабочий лист, что у разбора, этапы идут по таймеру
function showRun(period) {
  takeDialog();
  const text = PERIOD_T[period];
  insBody.dataset.view = 'dig-run:' + period;
  setHead(`${text.label}<span> · ${esc(S.me?.company?.title || '')}</span>`, text.label);
  insBody.innerHTML = `<div class="b-run" data-cur="0">
    <div class="b-run__head">
      <span class="b-run__ava" data-rava></span>
      <div class="b-run__hd"><p class="b-run__t">${text.making}</p><p class="b-run__n">Смотрю все новые события ленты ${period === 'week' ? 'за неделю' : 'за сутки'}</p></div>
    </div>
    <div class="ink-work">
      <ol class="b-run__bar" aria-hidden="true">${RUN_STAGES.map((_, index) => `<li data-st="${index}"><i></i></li>`).join('')}</ol>
      <p class="b-run__s" data-rstage role="status"></p>
      <div class="ink-space">${deskSVG}</div>
    </div>
    <div class="b-run__msg" data-rmsg role="alert" hidden></div>
  </div>`;
  mount(insBody.querySelector('[data-rava]'), ALFI.kind, 96);
  let stage = 0;
  const paintStage = () => {
    const run = insBody.querySelector('.b-run');
    if (!run) return;
    run.dataset.cur = stage;
    $$('[data-st]', run).forEach((li, index) => {
      li.classList.toggle('is-done', index < stage);
      li.classList.toggle('is-on', index === stage);
    });
    run.querySelector('[data-rstage]').textContent = RUN_STAGES[stage];
  };
  paintStage();
  clearInterval(runTimer);
  // Последний этап («Пишем сводку») держится, пока сервер не ответит
  runTimer = setInterval(() => {
    if (stage >= RUN_STAGES.length - 2) return;
    stage++;
    paintStage();
  }, RUN_STEP_MS);
}

/* ---------- Документ сводки ---------- */
const sign = (kind) => {
  const impact = KIND_IMPACT[kind];
  return SIGN[impact] ? `<i class="b-sign ${SIGN[impact][0]}" aria-hidden="true">${SIGN[impact][1]}</i>` : '';
};

function statsHTML(doc) {
  const stats = doc.stats || {};
  const chips = [];
  if (stats.total) chips.push(`<li><b>${stats.total}</b> ${plural(stats.total, 'событие', 'события', 'событий')} за период</li>`);
  if (stats.risk) chips.push(`<li class="is-risk"><b>${stats.risk}</b> ${plural(stats.risk, 'риск', 'риска', 'рисков')}</li>`);
  if (stats.chance) chips.push(`<li class="is-chance"><b>${stats.chance}</b> ${plural(stats.chance, 'возможность', 'возможности', 'возможностей')}</li>`);
  if (stats.mixed) chips.push(`<li class="is-mixed"><b>${stats.mixed}</b> двояко</li>`);
  if (stats.sources) chips.push(`<li><b>${stats.sources}</b> ${plural(stats.sources, 'источник', 'источника', 'источников')}</li>`);
  if (stats.read) chips.push(`<li class="is-read"><b>${stats.read}</b> ${plural(stats.read, 'прочитанное не вошло', 'прочитанных не вошли', 'прочитанных не вошли')}</li>`);
  return chips.length ? `<ul class="g-stats">${chips.join('')}</ul>` : '';
}

// Номера событий кнопками: по клику документ прокручивается к событию
function refsHTML(ids, order) {
  const known = (ids || []).filter((id) => order.has(id));
  if (!known.length) return '';
  const buttons = known.map((id) => `<button type="button" class="g-ref" data-dig-goto="${esc(id)}" title="${esc(cut(order.get(id).headline, 120))}">${order.get(id).n}</button>`).join('');
  return `<span class="g-refs"><span class="g-refs__k">${known.length === 1 ? 'Событие' : 'События'}</span>${buttons}</span>`;
}

const cap = (text) => String(text || '').replace(/^./, (letter) => letter.toUpperCase());

// Влияние в деньгах и дедлайн: те же карточки, что в разборе события
function keysHTML(item) {
  const impact = item.impact && typeof item.impact === 'object' ? item.impact : null;
  const deadline = item.deadline && typeof item.deadline === 'object' ? item.deadline : null;
  const day = deadline ? dayLabel(deadline.date) : null;
  const impactCell = impact?.estimate ? `<div class="b-key ${IMPACT_CLASS[impact.direction] || ''}">
      <p class="b-key__k">Влияние на компанию <span class="b-tag-ai">оценка AI</span></p>
      <p class="b-key__v">${esc(impact.estimate)}</p>
      ${impact.basis ? `<p class="b-key__n">${esc(impact.basis)}</p>` : ''}
    </div>` : '';
  const hasDeadline = day || deadline?.text;
  const deadlineValue = day
    ? `до ${esc(day.text)}${day.left ? ` <small>· ${esc(day.left)}</small>` : ''}`
    : esc(cap(deadline?.text));
  const deadlineCell = hasDeadline ? `<div class="b-key b-key--due${day?.soon ? ' is-soon' : ''}">
      <p class="b-key__k">Дедлайн</p>
      <p class="b-key__v">${deadlineValue}</p>
      ${day && deadline.text ? `<p class="b-key__n">${esc(cap(deadline.text))}</p>` : ''}
    </div>` : '';
  if (!impactCell && !deadlineCell) return '';
  return `<div class="b-keys${impactCell && deadlineCell ? ' is-two' : ''}">${impactCell}${deadlineCell}</div>`;
}

// Шаги с кнопками сервисов Альфа-Бизнеса: проверка контрагента, факторинг, форвард и другие
function actsHTML(actions, order) {
  const sorted = [...actions].sort((first, second) => URG_ORDER.indexOf(first.urgency) - URG_ORDER.indexOf(second.urgency));
  return `<ol class="b-acts">${sorted.map((action) => `<li${action.offer ? ' class="has-offer"' : ''}>
      <p class="b-acts__when${action.urgency === 'now' ? ' is-now' : ''}">${esc(URG[action.urgency] || '')}</p>
      <div><p class="b-acts__t">${esc(action.title)}</p>${action.text ? `<p class="b-acts__x">${esc(action.text)}</p>` : ''}${order ? refsHTML(action.news, order) : ''}</div>
      ${offerButton(action.offer)}
    </li>`).join('')}</ol>`;
}

function itemHTML(item, index) {
  const kind = KIND[item.kind] ? item.kind : 'risk';
  const url = safeUrl(item.url);
  const source = item.source ? esc(item.source) : '';
  const sourceHTML = source && url
    ? `<a class="g-src" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="Открыть новость в источнике">${source}</a>`
    : source;
  const meta = [sourceHTML, esc(shortDay(item.published))].filter(Boolean).join('<span aria-hidden="true"> · </span>');
  // Старые сводки без разбора события: вместо «что случилось» показываем их короткий вывод
  const what = item.what || item.take || '';
  const legacyImpact = typeof item.impact === 'string' && item.impact ? { estimate: item.impact, direction: KIND_IMPACT[kind] } : null;
  const keys = keysHTML(legacyImpact ? { ...item, impact: legacyImpact } : item);
  const actions = (item.actions || []).filter((action) => action && action.title);
  return `<li class="g-news__i" id="g-n-${esc(item.id)}">
    <span class="g-news__n" aria-hidden="true">${index + 1}</span>
    <div class="g-news__b">
      <p class="g-news__m"><span class="c-kind is-${kind}">${KIND[kind]}</span>${meta ? `<span class="g-news__src">${meta}</span>` : ''}</p>
      <h5 class="g-news__t">${esc(item.headline || item.title)}</h5>
      ${what ? `<p class="b-text g-news__x">${esc(what)}</p>` : ''}
      ${item.why ? `<div class="b-why"><p class="b-why__k">Почему это касается вас</p><p class="b-text">${esc(item.why)}</p></div>` : ''}
      ${keys ? `<div class="g-news__keys">${keys}</div>` : ''}
      ${actions.length ? `<div class="g-news__acts"><p class="g-news__k">Что сделать <span class="b-tag-ai">Вывод AI</span></p>${actsHTML(actions, null)}</div>` : ''}
      ${item.bank ? `<p class="g-news__bank"><svg class="ic" aria-hidden="true"><use href="#i-bank"/></svg><span><b>Альфа-Банк:</b> ${esc(item.bank)}</span></p>` : ''}
    </div>
  </li>`;
}

function digestHTML(doc) {
  const items = doc.items || [];
  const order = new Map(items.map((item, index) => [item.id, { n: index + 1, headline: item.headline || item.title }]));
  const window = doc.window || {};
  const period = PERIOD_T[doc.period] || PERIOD_T.day;
  const made = madeAt(doc.created);
  const staleNote = window.stale
    ? `<p class="b-note g-stale">Свежих новостей ${doc.period === 'week' ? 'за неделю' : 'за сутки'} не было, поэтому сводка за последний период с новостями: ${esc(window.text || '')}.</p>`
    : '';

  const cover = `<header class="b-cover b-part" data-key="cover">
      <p class="b-kind"><span class="g-badge is-${esc(doc.period)}">${period.badge}</span>${esc(window.text || '')}${made ? `<span class="b-kind__at"><span>${doc.updated ? 'Обновлена' : 'Собрана'} </span>${esc(made)}</span>` : ''}</p>
      <h3 class="b-title">${esc(doc.headline || period.label)}</h3>
      ${doc.summary ? `<p class="b-lead">${esc(doc.summary)}</p>` : ''}
      ${statsHTML(doc)}
      ${staleNote}
      ${doc.demo ? '<p class="b-demo">Сервис анализа ответил не по всем событиям, часть сводки собрана по шаблону из карточек ленты. Пересоберите её позже кнопкой «Обновить».</p>' : ''}
    </header>`;

  const themes = (doc.themes || []).length ? `<section class="b-sec b-part" data-key="themes">
      <h4 class="b-h">Главные темы</h4>
      <div class="g-themes">${doc.themes.map((theme) => `<article class="g-theme is-${esc(theme.kind)}">
          <p class="g-theme__k">${sign(theme.kind)}${esc(KIND[theme.kind] || 'Тема')}</p>
          <h5 class="g-theme__t">${esc(theme.title)}</h5>
          ${theme.text ? `<p class="g-theme__x">${esc(theme.text)}</p>` : ''}
          ${refsHTML(theme.news, order)}
        </article>`).join('')}</div>
    </section>` : '';

  const actions = (doc.actions || []).length ? `<section class="b-sec b-part" data-key="actions">
      <h4 class="b-h">Что сделать <span class="b-tag-ai">Вывод AI</span></h4>
      ${actsHTML(doc.actions, order)}
    </section>` : '';

  const news = items.length ? `<section class="b-sec b-part" data-key="items">
      <h4 class="b-h">Разбор событий <span class="g-count">${items.length}${doc.stats?.total > items.length ? ` из ${doc.stats.total}` : ''}</span></h4>
      <ol class="g-news">${items.map(itemHTML).join('')}</ol>
    </section>` : `<section class="b-sec b-part" data-key="items">
      <h4 class="b-h">События за период</h4>
      <p class="b-text b-text--muted">Ничего заметного для компании за этот период. Лента обновляется сама, а важное Альфи поднимет наверх.</p>
    </section>`;

  return `<article class="b-doc g-doc">${cover}${themes}${actions}${news}</article>`;
}

// Окно разбора переходит к сводке: разборы в нём больше не рисуют, таймер сборки сброшен
function takeDialog() {
  closeSide(true);
  yieldInsight();
  clearInterval(runTimer);
  spy?.disconnect();
  insFoot.hidden = true;
  if (!ins.open) modal(ins);
}

function showDigest(doc, animate) {
  clearInterval(runTimer);
  beforeRepaint(doc.id, 'digest');
  const period = PERIOD_T[doc.period] || PERIOD_T.day;
  insBody.dataset.view = 'digest:' + doc.id;
  setHead(`${esc(doc.label || period.label)}${doc.window?.text ? `<span> · ${esc(doc.window.text)}</span>` : ''}`, cut(doc.headline || period.label, 140));
  insBody.innerHTML = digestHTML(doc);
  insBody.scrollTop = 0;
  insFoot.hidden = false;
  afterDoc(doc.id, doc.created, 'digest');
  paintFoot();
  if (animate && !reduce) {
    $$('.b-part', insBody).forEach((part, index) => part.animate(
      [{ opacity: 0, transform: 'translateY(10px)' }, { opacity: 1, transform: 'none' }],
      { duration: 360, delay: 40 + index * 60, easing: 'cubic-bezier(.2,.9,.3,1)', fill: 'backwards' }
    ));
  }
  // Заголовок переезжает в шапку, когда уходит за верхний край, как у разбора
  spy?.disconnect();
  ins.classList.remove('is-scrolled');
  const title = insBody.querySelector('.b-title');
  if (title) {
    spy = new IntersectionObserver(([entry]) => ins.classList.toggle('is-scrolled', !entry.isIntersecting), { root: insBody });
    spy.observe(title);
  }
}

async function openDigest(id, animate = true) {
  const gen = S.sessionGen;
  takeDialog();
  openId = id;
  waiting = null;
  markSeen(id);
  paintList();
  let doc = docs.get(id);
  if (!doc) {
    insBody.dataset.view = 'dig-load:' + id;
    insBody.innerHTML = '<p class="tr-lead r-wait"><span class="f-spin" aria-hidden="true"></span>Открываем сводку…</p>';
    try {
      doc = await API.get(`/api/digests/${encodeURIComponent(id)}`);
    } catch (error) {
      if (gen !== S.sessionGen || openId !== id) return;
      insBody.innerHTML = `<p class="c-err">${esc(error.message)}</p>`;
      return;
    }
    if (gen !== S.sessionGen || openId !== id || !ins.open) return;
    docs.set(id, doc);
  }
  showDigest(doc, animate);
}

function scrollToItem(id) {
  const target = insBody.querySelector(`#g-n-${CSS.escape(id)}`);
  if (!target) return;
  const top = target.getBoundingClientRect().top - insBody.getBoundingClientRect().top + insBody.scrollTop - 16;
  insBody.scrollTo({ top, behavior: reduce ? 'auto' : 'smooth' });
  target.classList.add('is-flash');
  setTimeout(() => target.classList.remove('is-flash'), 1600);
}

function currentDoc() {
  return openId ? docs.get(openId) : null;
}

async function deleteCurrent(button) {
  const doc = currentDoc();
  if (!doc) return;
  if (!button.dataset.armed) {
    button.dataset.armed = '1';
    toast('Нажмите ещё раз, чтобы удалить сводку');
    setTimeout(() => { delete button.dataset.armed; }, 3000);
    return;
  }
  try {
    await API.del(`/api/digests/${encodeURIComponent(doc.id)}`);
  } catch (error) {
    if (error.name !== 'AbortError') toast(error.message);
    return;
  }
  dropEdit(doc.id);
  docs.delete(doc.id);
  state.items = state.items.filter((meta) => meta.id !== doc.id);
  openId = null;
  ins.close();
  paintList();
  toast('Сводка удалена');
}

/* ---------- События ---------- */
box?.addEventListener('click', (event) => {
  const row = event.target.closest('[data-dig]');
  if (row) {
    openDigest(row.dataset.dig);
    return;
  }
  const make = event.target.closest('[data-dig-make]');
  if (make) {
    makeDigest(make.dataset.digMake);
    return;
  }
  const wait = event.target.closest('[data-dig-wait]');
  if (wait) {
    waiting = { period: wait.dataset.digWait, since: Date.now() - 120e3 };
    showRun(wait.dataset.digWait);
    schedulePoll();
    return;
  }
  if (event.target.closest('[data-dig-more]')) {
    expanded = !expanded;
    paintList();
    return;
  }
  if (event.target.closest('#aDigGear, #aDigPlan, [data-dig-settings]')) openSettings();
});

ins.addEventListener('click', (event) => {
  const view = insBody.dataset.view || '';
  const back = event.target.closest('[data-dig-back]');
  if (back) {
    openDigest(back.dataset.digBack, false);
    return;
  }
  if (!view.startsWith('digest:')) return;
  const goTo = event.target.closest('[data-dig-goto]');
  if (goTo) {
    scrollToItem(goTo.dataset.digGoto);
    return;
  }
  if (event.target.closest('[data-dig-redo]')) {
    const doc = currentDoc();
    if (doc) {
      docs.delete(doc.id);
      if (doc.period === 'range') calendarDigest(doc.window.from.slice(0, 10), doc.window.to.slice(0, 10), true);
      else makeDigest(doc.period, true);
    }
    return;
  }
  const remove = event.target.closest('[data-dig-del]');
  if (remove) deleteCurrent(remove);
});

ins.addEventListener('close', () => {
  clearInterval(runTimer);
  spy?.disconnect();
  openId = null;
  paintList();
});

// «Вернуть исходный»: та же сводка без сохранённых правок
document.addEventListener('alfi:digest-repaint', (event) => {
  const doc = docs.get(event.detail?.id);
  if (doc && ins.open && openId === doc.id) showDigest(doc, false);
});

/* ---------- Выбор времени ----------
   Вместо системного <input type="time">: быстрые варианты сверху и две колонки, часы и минуты.
   Клик по часу меняет час, клик по минутам или быстрому варианту выбирает и закрывает. */
const tpPop = $('#aDigTp');
const TIME_PRESETS = ['08:00', '09:00', '12:00', '18:00'];
const HOURS = Array.from({ length: 24 }, (_, hour) => String(hour).padStart(2, '0'));
const MINUTES = Array.from({ length: 12 }, (_, step) => String(step * 5).padStart(2, '0'));
let tpField = null;

function syncTimeButtons() {
  for (const field of $$('[data-tp]', setDialog)) {
    field.querySelector('.g-tp__v').textContent = field.querySelector('input').value;
  }
}

function setTime(field, value) {
  field.querySelector('input').value = value;
  syncTimeButtons();
  paintSettings();
}

function paintPicker() {
  const [hour, minute] = tpField.querySelector('input').value.split(':');
  const column = (values, current, kind) => values.map((value) => (
    `<button type="button" role="option" data-tp-${kind}="${value}" aria-selected="${value === current}">${value}</button>`
  )).join('');
  tpPop.innerHTML = `
    <div class="g-tp__quick">${TIME_PRESETS.map((value) => `<button type="button" data-tp-set="${value}" aria-pressed="${value === `${hour}:${minute}`}">${value}</button>`).join('')}</div>
    <div class="g-tp__cols">
      <div class="g-tp__col"><p class="g-tp__k">Часы</p><div class="g-tp__list" role="listbox" aria-label="Часы">${column(HOURS, hour, 'h')}</div></div>
      <div class="g-tp__col"><p class="g-tp__k">Минуты</p><div class="g-tp__list" role="listbox" aria-label="Минуты">${column(MINUTES, minute, 'm')}</div></div>
    </div>
    <p class="g-tp__f">Время московское</p>`;
}

// Выбранные час и минуты стоят по центру своих колонок
function centerSelected() {
  for (const list of $$('.g-tp__list', tpPop)) {
    const selected = list.querySelector('[aria-selected="true"]');
    if (!selected) continue;
    const top = selected.offsetTop - list.clientHeight / 2 + selected.offsetHeight / 2;
    list.scrollTo({ top, behavior: 'instant' });
  }
}

function placePicker(button) {
  const box = button.getBoundingClientRect();
  const width = tpPop.offsetWidth;
  const height = tpPop.offsetHeight;
  const roomBelow = innerHeight - box.bottom - 12;
  const top = roomBelow >= height ? box.bottom + 8 : Math.max(12, box.top - height - 8);
  const left = Math.min(Math.max(12, box.right - width), innerWidth - width - 12);
  tpPop.style.top = Math.round(top) + 'px';
  tpPop.style.left = Math.round(left) + 'px';
}

function openPicker(field) {
  if (tpField === field) {
    closePicker();
    return;
  }
  closePicker();
  tpField = field;
  const button = field.querySelector('.g-tp__btn');
  button.setAttribute('aria-expanded', 'true');
  paintPicker();
  tpPop.showPopover();
  placePicker(button);
  centerSelected();
  if (!reduce) tpPop.animate([{ opacity: 0, transform: 'translateY(-4px) scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 160, easing: 'cubic-bezier(.2,.9,.3,1)' });
  tpPop.querySelector('.g-tp__list [aria-selected="true"]')?.focus({ preventScroll: true });
}

function closePicker(returnFocus = false) {
  if (!tpField) return;
  const button = tpField.querySelector('.g-tp__btn');
  button.setAttribute('aria-expanded', 'false');
  tpField = null;
  if (tpPop.matches(':popover-open')) tpPop.hidePopover();
  if (returnFocus) button.focus({ preventScroll: true });
}

setDialog.addEventListener('click', (event) => {
  const button = event.target.closest('.g-tp__btn');
  if (button) {
    openPicker(button.closest('[data-tp]'));
    return;
  }
  if (!tpField) return;
  const [hour, minute] = tpField.querySelector('input').value.split(':');
  const preset = event.target.closest('[data-tp-set]');
  const hourButton = event.target.closest('[data-tp-h]');
  const minuteButton = event.target.closest('[data-tp-m]');
  if (preset) {
    setTime(tpField, preset.dataset.tpSet);
    closePicker(true);
  } else if (hourButton) {
    setTime(tpField, `${hourButton.dataset.tpH}:${minute}`);
    paintPicker();
    centerSelected();
    tpPop.querySelector(`[data-tp-h="${hourButton.dataset.tpH}"]`)?.focus({ preventScroll: true });
  } else if (minuteButton) {
    setTime(tpField, `${hour}:${minuteButton.dataset.tpM}`);
    closePicker(true);
  } else if (!event.target.closest('#aDigTp')) {
    closePicker();
  }
});

// Стрелки двигают выбор в колонке, Esc закрывает только выбор времени, а не всё окно
setDialog.addEventListener('keydown', (event) => {
  if (!tpField) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    closePicker(true);
    return;
  }
  const option = event.target.closest?.('[data-tp-h], [data-tp-m]');
  if (!option || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
  event.preventDefault();
  const next = event.key === 'ArrowDown' ? option.nextElementSibling : option.previousElementSibling;
  if (!next) return;
  const [hour, minute] = tpField.querySelector('input').value.split(':');
  const isHour = 'tpH' in next.dataset;
  const value = isHour ? `${next.dataset.tpH}:${minute}` : `${hour}:${next.dataset.tpM}`;
  const selector = isHour ? `[data-tp-h="${next.dataset.tpH}"]` : `[data-tp-m="${next.dataset.tpM}"]`;
  setTime(tpField, value);
  paintPicker();
  centerSelected();
  tpPop.querySelector(selector)?.focus({ preventScroll: true });
});
setDialog.addEventListener('close', () => closePicker());
setForm.addEventListener('scroll', () => closePicker(), { passive: true });
addEventListener('resize', () => closePicker());

/* ---------- Расписание ---------- */
function paintDays(selected) {
  $('#aDigDays').innerHTML = WEEKDAYS.map((label, index) => `<button type="button" role="radio" data-weekday="${index}" aria-checked="${index === selected}">${label}</button>`).join('');
}

function selectedWeekday() {
  const checked = setDialog.querySelector('[data-weekday][aria-checked="true"]');
  return checked ? +checked.dataset.weekday : 0;
}

function formSettings() {
  return {
    day: { on: setForm.day_on.checked, time: setForm.day_time.value || '09:00' },
    week: { on: setForm.week_on.checked, time: setForm.week_time.value || '09:00', weekday: selectedWeekday() }
  };
}

// Подпись внизу окна: когда придёт следующая сводка при текущих настройках (время московское)
function previewNext(settings) {
  const now = new Date(Date.now() + MSK_OFFSET_MS);
  const lines = [];
  for (const period of ['day', 'week']) {
    const cfg = settings[period];
    if (!cfg.on) continue;
    const [hours, minutes] = cfg.time.split(':').map(Number);
    const target = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), hours, minutes));
    if (period === 'week') {
      const todayIndex = (now.getUTCDay() + 6) % 7;
      target.setUTCDate(target.getUTCDate() + ((cfg.weekday - todayIndex + 7) % 7));
      if (target <= now) target.setUTCDate(target.getUTCDate() + 7);
    } else if (target <= now) {
      target.setUTCDate(target.getUTCDate() + 1);
    }
    const iso = new Date(target.getTime() - MSK_OFFSET_MS).toISOString();
    lines.push(`${PERIOD_T[period].label}: ${whenNext(iso)}`);
  }
  return lines;
}

function paintSettings() {
  const settings = formSettings();
  setDialog.querySelector('#aDigOptDay').classList.toggle('is-on', settings.day.on);
  setDialog.querySelector('#aDigOptWeek').classList.toggle('is-on', settings.week.on);
  const lines = previewNext(settings);
  $('#aDigNext').innerHTML = lines.length
    ? `${lines.map((line) => `<span>${esc(line)}</span>`).join('')}<small>Время московское. Если время уже прошло, первая сводка соберётся сразу после сохранения</small>`
    : '<span>Расписание выключено. Сводку всегда можно собрать вручную кнопками «За день» и «За неделю»</span>';
}

function openSettings() {
  if (!S.me) {
    document.dispatchEvent(new Event('alfi:login'));
    return;
  }
  const settings = state.settings || { day: { on: false, time: '09:00' }, week: { on: false, time: '09:00', weekday: 0 } };
  setForm.day_on.checked = !!settings.day.on;
  setForm.day_time.value = settings.day.time;
  setForm.week_on.checked = !!settings.week.on;
  setForm.week_time.value = settings.week.time;
  syncTimeButtons();
  paintDays(settings.week.weekday || 0);
  paintSettings();
  modal(setDialog);
}

setDialog.addEventListener('click', (event) => {
  const day = event.target.closest('[data-weekday]');
  if (!day) return;
  for (const button of $$('[data-weekday]', setDialog)) button.setAttribute('aria-checked', String(button === day));
  if (!setForm.week_on.checked) setForm.week_on.checked = true;
  paintSettings();
});
setForm.addEventListener('input', paintSettings);
setForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const submit = setForm.querySelector('button[type="submit"]');
  submit.disabled = true;
  try {
    const before = state.items.length;
    state = await API.put('/api/digests/settings', formSettings());
    setDialog.close();
    paintList();
    const plan = planText(state.settings);
    if (state.building.length) toast('Расписание сохранено. Первая сводка уже собирается');
    else if (plan) toast(`Расписание сохранено: ${plan.toLowerCase()}`);
    else toast('Расписание выключено');
    if (state.items.length !== before || state.building.length) schedulePoll();
  } catch (error) {
    if (error.name !== 'AbortError') toast(error.message);
  } finally {
    submit.disabled = false;
  }
});

function resetDigests() {
  clearTimeout(pollTimer);
  clearInterval(runTimer);
  spy?.disconnect();
  loading++;
  state = { settings: null, next: {}, building: [], items: [] };
  docs.clear();
  openId = null;
  waiting = null;
  expanded = false;
  listEl?.replaceChildren();
  if (planEl) planEl.hidden = true;
}

export { renderDigests, resetDigests, openDigest };
