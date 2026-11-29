import { esc, KIND, kindOf, plural, reduce, $ } from './ui.js';
import { S, isRead, inTab, visible } from './state.js';
import { swapFeed } from './feed.js';

/* ---------- Календарь сроков ----------
   До какого дня нужно что-то сделать по риску или возможности.
   Один и тот же календарь живёт в двух местах:
   - в сводке (тёмная плитка): клик по дню или протягивание по датам открывает плашку с событиями
     и кнопкой «Показать в ленте»;
   - в фильтре ленты рядом с поиском (светлое выпадающее окно): выбор сразу ставит фильтр.
   Масштаб «Месяц» или «Год»; стартует там, где реально есть сроки, а не на пустом месяце. */

const MONTHS = ['Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь', 'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь'];
const MONTHS_SHORT = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];
const MONTHS_GRID = ['янв', 'фев', 'март', 'апр', 'май', 'июнь', 'июль', 'авг', 'сен', 'окт', 'ноя', 'дек'];
const MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
const MONTHS_LOC = ['январе', 'феврале', 'марте', 'апреле', 'мае', 'июне', 'июле', 'августе', 'сентябре', 'октябре', 'ноябре', 'декабре'];
const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
// Риски раньше возможностей: при одном сроке сначала то, что может навредить
const KIND_ORDER = {
  risk: 0,
  mixed: 1,
  chance: 2,
  neutral: 3,
};
const MAX_MARKS = 3;
const POP_LIMIT = 4;
const MONTHS_PER_YEAR = 12;

/* ---------- Даты ---------- */
const pad = (n) => String(n).padStart(2, '0');
const dayKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const monthKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
const monthStart = (d) => new Date(d.getFullYear(), d.getMonth(), 1);
const monthEnd = (d) => new Date(d.getFullYear(), d.getMonth() + 1, 0);

function startOfToday() {
  const now = new Date();
  return new Date(now.getFullYear(), now.getMonth(), now.getDate());
}

function addDays(d, n) {
  const next = new Date(d);
  next.setDate(next.getDate() + n);
  return next;
}

function addMonths(d, n) {
  return new Date(d.getFullYear(), d.getMonth() + n, 1);
}

function monthsBetween(from, to) {
  return (to.getFullYear() - from.getFullYear()) * MONTHS_PER_YEAR + to.getMonth() - from.getMonth();
}

// Годовые страницы идут от текущего месяца, а не от января.
function yearPageStart(day, today = startOfToday()) {
  const monthsAhead = Math.max(0, monthsBetween(today, day));
  const pageOffset = Math.floor(monthsAhead / MONTHS_PER_YEAR) * MONTHS_PER_YEAR;
  return addMonths(today, pageOffset);
}

function parseDay(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
  if (!m) return null;
  const d = new Date(+m[1], +m[2] - 1, +m[3]);
  return isNaN(d) ? null : d;
}

// Срок действия от сервера; у старого ответа без него берём дату события
const dueDay = (it) => parseDay(it.due_date) || parseDay(it.effective_date);

// «30 ноября», «30 ноя - 4 дек», «декабрь 2026», «дек 2026 - фев 2027»
function rangeLabel(from, to) {
  const a = parseDay(from);
  const b = parseDay(to);
  if (!a || !b) return '';
  const wholeMonths = a.getDate() === 1 && dayKey(b) === dayKey(monthEnd(b));
  if (wholeMonths && monthKey(a) === monthKey(b)) return `${MONTHS[a.getMonth()].toLowerCase()} ${a.getFullYear()}`;
  if (wholeMonths) return `${MONTHS_SHORT[a.getMonth()]} ${a.getFullYear()} - ${MONTHS_SHORT[b.getMonth()]} ${b.getFullYear()}`;
  if (from === to) return `${a.getDate()} ${MONTHS_GEN[a.getMonth()]}`;
  const sameYear = a.getFullYear() === b.getFullYear();
  const yearTail = sameYear && a.getFullYear() === new Date().getFullYear() ? '' : ` ${b.getFullYear()}`;
  return `${a.getDate()} ${MONTHS_SHORT[a.getMonth()]} - ${b.getDate()} ${MONTHS_SHORT[b.getMonth()]}${yearTail}`;
}

function kindsSummary(entries) {
  const counts = { risk: 0, chance: 0, mixed: 0, neutral: 0 };
  for (const e of entries) counts[e.kind]++;
  const parts = [];
  if (counts.risk) parts.push(`${counts.risk} ${plural(counts.risk, 'риск', 'риска', 'рисков')}`);
  if (counts.chance) parts.push(`${counts.chance} ${plural(counts.chance, 'возможность', 'возможности', 'возможностей')}`);
  if (counts.mixed) parts.push(`${counts.mixed} двояко`);
  if (counts.neutral) parts.push(`${counts.neutral} к сведению`);
  return parts.join(', ');
}

const countLabel = (n) => `${n} ${plural(n, 'срок', 'срока', 'сроков')}`;

function sortEntries(a, b) {
  return (a.day - b.day)
    || ((KIND_ORDER[a.kind] ?? 3) - (KIND_ORDER[b.kind] ?? 3))
    || ((b.it.urgency || 0) - (a.it.urgency || 0));
}

function toEntries(list) {
  const today = startOfToday();
  return list
    .map((it) => ({ it, day: dueDay(it), kind: kindOf(it) }))
    .filter((e) => e.day && e.day >= today)
    .sort(sortEntries);
}

const inRange = (e, from, to) => {
  const key = dayKey(e.day);
  return key >= from && key <= to;
};

/* ---------- Экземпляры календаря ----------
   view: month или year, cursor: первый день первого показанного месяца,
   from/to: выбранный отрезок в днях YYYY-MM-DD. */
function makeCal(id, theme) {
  return {
    id,
    theme,
    view: '',
    cursor: null,
    from: '',
    to: '',
    entries: [],
    drag: null,
  };
}

const hero = makeCal('hero', 'dark');
const picker = makeCal('picker', 'light');
const CALS = { hero, picker };

// Стартовый вид: ближайший месяц со сроками, если он в пределах двух месяцев; иначе годовая страница первого срока
function autoPlace(cal) {
  const today = startOfToday();
  const first = cal.entries[0];
  if (!first) {
    cal.view = cal.view || 'month';
    cal.cursor = monthStart(today);
    return;
  }
  const monthsAhead = monthsBetween(today, first.day);
  const rollingEnd = addDays(today, 34 - ((today.getDay() + 6) % 7));
  if (first.day <= rollingEnd) {
    cal.view = 'month';
    cal.cursor = monthStart(today);
  } else if (monthsAhead <= 1) {
    cal.view = 'month';
    cal.cursor = monthStart(first.day);
  } else {
    cal.view = 'year';
    cal.cursor = yearPageStart(first.day, today);
  }
}

function yearEntries(cal) {
  const end = addMonths(cal.cursor, MONTHS_PER_YEAR);
  return cal.entries.filter((entry) => entry.day >= cal.cursor && entry.day < end);
}

// Из года в месяц: выбранный месяц, первый со сроком или начало показанного периода.
function monthForYear(cal) {
  const picked = parseDay(cal.from);
  const end = addMonths(cal.cursor, MONTHS_PER_YEAR);
  if (picked && picked >= cal.cursor && picked < end) return monthStart(picked);
  const [first] = yearEntries(cal);
  if (first) return monthStart(first.day);
  return cal.cursor;
}

/* ---------- Разметка ---------- */
function marksHTML(entries) {
  if (!entries.length) return '';
  const shown = entries.slice(0, MAX_MARKS).map((e) => `<i class="is-${e.kind}"></i>`).join('');
  return `<span class="dc__marks" aria-hidden="true">${shown}</span>`;
}

function selClasses(cal, from, to) {
  if (!cal.from || to < cal.from || from > cal.to) return '';
  const classes = ['is-sel'];
  if (from <= cal.from && cal.from <= to) classes.push('is-start');
  if (from <= cal.to && cal.to <= to) classes.push('is-end');
  return ' ' + classes.join(' ');
}

// Текущий месяц показываем с этой недели на 5 недель вперёд: в конце месяца иначе половина сетки серая
// и бесполезная, а ближайшие сроки в следующем месяце не видны. Остальные месяцы обычной сеткой
function monthWindow(cal) {
  const today = startOfToday();
  const first = cal.cursor;
  if (monthKey(first) === monthKey(today)) {
    const from = addDays(today, -((today.getDay() + 6) % 7));
    return { from, weeks: 5, rolling: true, to: addDays(from, 34) };
  }
  const from = addDays(first, -((first.getDay() + 6) % 7));
  const weeks = Math.ceil((((first.getDay() + 6) % 7) + monthEnd(first).getDate()) / 7);
  return { from, weeks, rolling: false, to: monthEnd(first) };
}

function monthLabel(cal) {
  const win = monthWindow(cal);
  const first = cal.cursor;
  if (!win.rolling || monthKey(win.to) === monthKey(first)) return `${MONTHS[first.getMonth()]} ${first.getFullYear()}`;
  // Коротко, чтобы влезло рядом со стрелками и переключателем: «Ноя - дек 2026»
  const startName = MONTHS_SHORT[first.getMonth()].replace(/^./, (c) => c.toUpperCase());
  const sameYear = win.to.getFullYear() === first.getFullYear();
  const start = sameYear ? startName : `${startName} ${first.getFullYear()}`;
  return `${start} - ${MONTHS_SHORT[win.to.getMonth()]} ${win.to.getFullYear()}`;
}

function yearLabel(first) {
  const last = addMonths(first, MONTHS_PER_YEAR - 1);
  if (first.getFullYear() === last.getFullYear()) return String(first.getFullYear());
  const startName = MONTHS_SHORT[first.getMonth()].replace(/^./, (letter) => letter.toUpperCase());
  const startYear = pad(first.getFullYear() % 100);
  const endYear = pad(last.getFullYear() % 100);
  return `${startName} ${startYear} - ${MONTHS_SHORT[last.getMonth()]} ${endYear}`;
}

function monthGridHTML(cal) {
  const today = startOfToday();
  const todayKey = dayKey(today);
  const first = cal.cursor;
  const win = monthWindow(cal);
  const gridFrom = win.from;
  const weeks = win.weeks;
  const byDay = new Map();
  for (const e of cal.entries) {
    const key = dayKey(e.day);
    byDay.set(key, [...(byDay.get(key) || []), e]);
  }
  const head = WEEKDAYS.map((d) => `<span class="dc__h" role="columnheader">${d}</span>`).join('');
  const cells = Array.from({ length: weeks * 7 }, (_, i) => {
    const day = addDays(gridFrom, i);
    const key = dayKey(day);
    const items = byDay.get(key) || [];
    // В скользящем окне дни следующего месяца обычные, а не приглушённые: это часть ближайших недель
    const isOut = !win.rolling && day.getMonth() !== first.getMonth();
    const isPast = key < todayKey;
    let cls = 'dc__d';
    if (isOut) cls += ' is-out';
    if (isPast) cls += ' is-past';
    if (key === todayKey) cls += ' is-today';
    if (items.length) cls += ' has-items';
    cls += selClasses(cal, key, key);
    const label = `${day.getDate()} ${MONTHS_GEN[day.getMonth()]}${key === todayKey ? ', сегодня' : ''}${items.length ? `: ${kindsSummary(items)}` : ''}`;
    return `<button type="button" class="${cls}" role="gridcell" data-dc-from="${key}" data-dc-to="${key}" aria-label="${esc(label)}" ${isPast ? 'disabled' : ''}>
        <span class="dc__n">${day.getDate()}</span>${marksHTML(items)}
      </button>`;
  }).join('');
  return `<div class="dc__grid is-month" role="grid" aria-label="${esc(monthLabel(cal))}">${head}${cells}</div>`;
}

function yearGridHTML(cal) {
  const today = startOfToday();
  const byMonth = new Map();
  for (const entry of yearEntries(cal)) {
    const key = monthKey(entry.day);
    byMonth.set(key, [...(byMonth.get(key) || []), entry]);
  }
  const maxCount = Math.max(1, ...[...byMonth.values()].map((x) => x.length));
  const cells = Array.from({ length: MONTHS_PER_YEAR }, (_, index) => {
    const first = addMonths(cal.cursor, index);
    const month = first.getMonth();
    const last = monthEnd(first);
    const from = dayKey(first);
    const to = dayKey(last);
    const items = byMonth.get(monthKey(first)) || [];
    const isPast = last < today;
    let cls = 'dc__m';
    if (isPast) cls += ' is-past';
    if (monthKey(first) === monthKey(today)) cls += ' is-today';
    if (items.length) cls += ' has-items';
    cls += selClasses(cal, from, to);
    // Полоска по видам: длина от самого загруженного месяца, чтобы забитый январь было видно сразу
    const bar = items.length
      ? `<span class="dc__bar" aria-hidden="true"><span style="width:${Math.max(16, Math.round(items.length / maxCount * 100))}%">${['risk', 'mixed', 'chance', 'neutral']
        .map((kind) => [kind, items.filter((e) => e.kind === kind).length])
        .filter(([, count]) => count)
        .map(([kind, count]) => `<i class="is-${kind}" style="flex:${count}"></i>`)
        .join('')}</span></span>`
      : '';
    const label = `${MONTHS[month]} ${first.getFullYear()}${items.length ? `: ${kindsSummary(items)}` : ', сроков нет'}`;
    return `<button type="button" class="${cls}" role="gridcell" data-dc-from="${from}" data-dc-to="${to}" aria-label="${esc(label)}" ${isPast ? 'disabled' : ''}>
        <span class="dc__mn">${MONTHS_GRID[month]}</span>
        <span class="dc__mc">${items.length || ''}</span>
        ${bar}
      </button>`;
  }).join('');
  const lastMonth = addMonths(cal.cursor, MONTHS_PER_YEAR - 1);
  const label = rangeLabel(dayKey(cal.cursor), dayKey(monthEnd(lastMonth)));
  return `<div class="dc__grid is-year" role="grid" aria-label="${esc(label)}">${cells}</div>`;
}

function periodTotal(cal) {
  if (cal.view === 'year') {
    const n = yearEntries(cal).length;
    return n ? `${countLabel(n)} за 12 месяцев` : 'За 12 месяцев сроков нет';
  }
  const win = monthWindow(cal);
  if (win.rolling) {
    const n = cal.entries.filter((e) => e.day <= win.to).length;
    return n ? `${countLabel(n)} за 5 недель` : 'За 5 недель сроков нет';
  }
  const key = monthKey(cal.cursor);
  const n = cal.entries.filter((e) => monthKey(e.day) === key).length;
  return n ? `${countLabel(n)} в ${MONTHS_LOC[cal.cursor.getMonth()]}` : `В ${MONTHS_LOC[cal.cursor.getMonth()]} сроков нет`;
}

function calHTMLFor(cal) {
  const isYear = cal.view === 'year';
  const label = isYear ? yearLabel(cal.cursor) : monthLabel(cal);
  const today = startOfToday();
  const atStart = cal.cursor <= monthStart(today);
  const seg = ['month', 'year'].map((v) => `<button type="button" role="tab" data-dc-view="${v}" aria-selected="${cal.view === v}">${v === 'month' ? 'Месяц' : 'Год'}</button>`).join('');
  return `<div class="dc dc--${cal.theme}" data-dc="${cal.id}" data-view="${cal.view}">
      <div class="dc__head">
        <div class="dc__nav">
          <button type="button" data-dc-step="-1" aria-label="${isYear ? 'Предыдущие 12 месяцев' : 'Предыдущий месяц'}" ${atStart ? 'disabled' : ''}><svg class="ic" aria-hidden="true"><use href="#i-arrow-l"/></svg></button>
          <b class="dc__label" aria-live="polite">${label}</b>
          <button type="button" data-dc-step="1" aria-label="${isYear ? 'Следующие 12 месяцев' : 'Следующий месяц'}"><svg class="ic" aria-hidden="true"><use href="#i-arrow"/></svg></button>
        </div>
        <div class="dc__seg" role="tablist" aria-label="Масштаб">${seg}</div>
      </div>
      ${isYear ? yearGridHTML(cal) : monthGridHTML(cal)}
      <p class="dc__sum">${periodTotal(cal)}</p>
    </div>`;
}

/* ---------- Сводка: тёмная плитка ---------- */
let heroEl = null;

function calHTML(list) {
  hero.entries = toEntries(list);
  if (!hero.cursor) autoPlace(hero);
  // Если в ленте стоит фильтр по сроку, сводка показывает тот же отрезок
  if (!hero.from && S.dueFrom) {
    hero.from = S.dueFrom;
    hero.to = S.dueTo;
  }
  return `<section class="hb-cal" aria-labelledby="hbCalTitle">
      <h3 class="hb-cal__t" id="hbCalTitle">Сроки по событиям</h3>
      <div data-dc-slot="hero">${calHTMLFor(hero)}</div>
    </section>`;
}

function rerender(cal, animate) {
  const slot = cal === hero ? heroEl && $('[data-dc-slot="hero"]', heroEl) : $('[data-dc-slot="picker"]');
  if (!slot) return;
  const active = document.activeElement;
  const focusSel = active && slot.contains(active)
    ? ['data-dc-view', 'data-dc-step', 'data-dc-from'].map((a) => active.hasAttribute(a) ? `[${a}="${CSS.escape(active.getAttribute(a))}"]` : '').find(Boolean)
    : '';
  slot.innerHTML = calHTMLFor(cal);
  const again = focusSel && slot.querySelector(focusSel);
  if (again && !again.disabled) again.focus({ preventScroll: true });
  if (!animate || reduce) return;
  const grid = slot.querySelector('.dc__grid');
  const shift = animate === 'next' ? 10 : animate === 'prev' ? -10 : 0;
  grid.animate([{ opacity: 0, transform: `translateX(${shift}px) scale(${shift ? 1 : .985})` }, { opacity: 1, transform: 'none' }], { duration: 260, easing: 'cubic-bezier(.16, 1, .3, 1)' });
}

// Подсветка отрезка во время протягивания: без перерисовки, только классы на клетках
function paintSelection(cal, root) {
  for (const cell of root.querySelectorAll('[data-dc-from]')) {
    const from = cell.dataset.dcFrom;
    const to = cell.dataset.dcTo;
    const on = cal.from && !(to < cal.from || from > cal.to);
    cell.classList.toggle('is-sel', Boolean(on));
    cell.classList.toggle('is-start', Boolean(on) && from <= cal.from && cal.from <= to);
    cell.classList.toggle('is-end', Boolean(on) && from <= cal.to && cal.to <= to);
  }
}

/* ---------- Плашка с событиями выбранного отрезка ---------- */
let pop = null;

function closePop() {
  if (!pop) return;
  const el = pop;
  pop = null;
  if (reduce) {
    el.remove();
    return;
  }
  el.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-4px) scale(.98)' }], { duration: 140, easing: 'ease-in', fill: 'forwards' })
    .finished.then(() => el.remove(), () => el.remove());
}

function clearHeroSelection() {
  hero.from = S.dueFrom || '';
  hero.to = S.dueTo || '';
  const root = heroEl && $('[data-dc="hero"]', heroEl);
  if (root) paintSelection(hero, root);
}

function popHTML() {
  const inSel = hero.entries.filter((e) => inRange(e, hero.from, hero.to));
  const shown = inSel.slice(0, POP_LIMIT);
  const rest = inSel.length - shown.length;
  const title = rangeLabel(hero.from, hero.to);
  const singleMonth = hero.view === 'year' && hero.from.slice(0, 7) === hero.to.slice(0, 7);
  const rows = shown.map((e) => `<li><button type="button" data-goto="${esc(e.it.id)}">
      <span class="dc-pop__k is-${e.kind}">${KIND[e.kind]}</span>
      <span class="dc-pop__tt">${esc(e.it.headline || e.it.title)}</span>
      ${hero.from !== hero.to ? `<span class="dc-pop__d">${e.day.getDate()} ${MONTHS_SHORT[e.day.getMonth()]}</span>` : ''}
    </button></li>`).join('');
  const actions = inSel.length
    ? `<button type="button" class="btn btn--dark dc-pop__go" data-dc-apply>Показать в ленте<span>${inSel.length}</span></button>
       <button type="button" class="btn btn--secondary" data-dc-digest>Сделать сводку</button>`
    : '';
  const openMonth = singleMonth ? `<button type="button" class="btn btn--ghost" data-dc-open="${hero.from}">Открыть месяц</button>` : '';
  return `<div class="dc-pop" role="dialog" aria-label="Сроки: ${esc(title)}">
      <header class="dc-pop__head">
        <div>
          <b>${esc(title)}</b>
          <span>${inSel.length ? `${countLabel(inSel.length)}: ${kindsSummary(inSel)}` : 'В эти дни сроков нет. Протяните по датам, чтобы выбрать отрезок'}</span>
        </div>
        <button type="button" class="dc-pop__x" data-dc-close aria-label="Закрыть"><svg class="ic" aria-hidden="true"><use href="#i-close"/></svg></button>
      </header>
      ${rows ? `<ul class="dc-pop__list">${rows}</ul>` : ''}
      ${rest > 0 ? `<p class="dc-pop__rest">и ещё ${rest}</p>` : ''}
      ${actions || openMonth ? `<footer class="dc-pop__foot">${actions}${openMonth}</footer>` : ''}
    </div>`;
}

// Плашка висит на странице под выбранными клетками; если снизу мало места, встаёт над ними
function placePop() {
  if (!pop || !heroEl) return;
  const cells = [...heroEl.querySelectorAll('[data-dc="hero"] .is-sel')];
  if (!cells.length) {
    closePop();
    return;
  }
  const rects = cells.map((c) => c.getBoundingClientRect());
  const box = {
    left: Math.min(...rects.map((r) => r.left)),
    right: Math.max(...rects.map((r) => r.right)),
    top: Math.min(...rects.map((r) => r.top)),
    bottom: Math.max(...rects.map((r) => r.bottom)),
  };
  const width = pop.offsetWidth;
  const height = pop.offsetHeight;
  const gap = 8;
  const margin = 12;
  const center = (box.left + box.right) / 2;
  const left = Math.min(Math.max(margin, center - width / 2), innerWidth - width - margin);
  const fitsBelow = box.bottom + gap + height <= innerHeight - margin;
  const fitsAbove = box.top - gap - height >= margin + 64;
  const below = fitsBelow || !fitsAbove;
  const top = below ? box.bottom + gap : box.top - gap - height;
  pop.style.left = `${left + scrollX}px`;
  pop.style.top = `${top + scrollY}px`;
  pop.style.transformOrigin = `${center - left}px ${below ? 0 : height}px`;
  pop.dataset.side = below ? 'below' : 'above';
}

function openPop() {
  const fresh = document.createElement('div');
  fresh.innerHTML = popHTML();
  const el = fresh.firstElementChild;
  const wasOpen = Boolean(pop);
  if (pop) pop.remove();
  pop = el;
  document.body.appendChild(el);
  placePop();
  if (reduce) return;
  if (wasOpen) {
    el.animate([{ opacity: .6 }, { opacity: 1 }], { duration: 140, easing: 'ease-out' });
    return;
  }
  el.animate([{ opacity: 0, transform: 'translateY(-6px) scale(.97)' }, { opacity: 1, transform: 'none' }], { duration: 220, easing: 'cubic-bezier(.16, 1, .3, 1)' });
}

function applyRange(from, to) {
  S.dueFrom = from;
  S.dueTo = to;
  hero.from = from;
  hero.to = to;
  syncDateFilter();
  swapFeed(() => {
    if (from && !visible().length) S.tab = 'all';
  });
  S.heroSig = '';
}

/* ---------- Фильтр по сроку рядом с поиском ---------- */
let drop = null;

/* Включение фильтра меняет ширину сразу трёх кнопок: «Срок» растёт до подписи периода, появляется крестик,
   «Проверить свою новость» сжимается до иконки. Без анимации всё прыгает за один кадр, поэтому
   запоминаем старые ширины и плавно доводим до новых. Поиск растягивается сам и едет следом. */
const TOOL_MORPH_MS = 260;
const TOOL_EASE = 'cubic-bezier(.2, .8, .2, 1)';

function morphToolWidths(apply) {
  const targets = [$('#fDateBtn'), $('#fDateX'), $('.f-tools [data-submit]')].filter(Boolean);
  const before = targets.map((el) => (el.hidden ? 0 : el.getBoundingClientRect().width));
  apply();
  if (reduce) return;

  targets.forEach((el, index) => {
    const disappearing = el.hidden && before[index] > 0;
    if (disappearing) el.hidden = false;
    const after = disappearing ? 0 : el.getBoundingClientRect().width;
    if (Math.abs(after - before[index]) < 1) {
      if (disappearing) el.hidden = true;
      return;
    }
    el.style.overflow = 'hidden';
    el.style.whiteSpace = 'nowrap';
    const animation = el.animate(
      [{ width: `${before[index]}px`, minWidth: '0px' }, { width: `${after}px`, minWidth: '0px' }],
      { duration: TOOL_MORPH_MS, easing: TOOL_EASE },
    );
    const cleanup = () => {
      el.style.overflow = '';
      el.style.whiteSpace = '';
      // крестик прячем только если за время анимации фильтр не включили снова
      if (disappearing && !S.dueFrom) el.hidden = true;
    };
    animation.finished.then(cleanup, cleanup);
  });
}

function syncDateFilter() {
  const wrap = $('#fDate');
  if (!wrap) return;
  const on = Boolean(S.dueFrom);
  const label = on ? rangeLabel(S.dueFrom, S.dueTo) : 'Срок';
  const changed = wrap.classList.contains('is-on') !== on || $('#fDateT').textContent !== label;
  const apply = () => {
    wrap.classList.toggle('is-on', on);
    $('#fDateT').textContent = label;
    $('#fDateBtn').setAttribute('aria-label', on ? `Фильтр по сроку: ${label}. Изменить` : 'Фильтр по сроку');
    $('#fDateX').hidden = !on;
  };
  if (changed) morphToolWidths(apply);
  else apply();
}

function presetsHTML() {
  const today = startOfToday();
  const presets = [
    ['7 дней', dayKey(today), dayKey(addDays(today, 6))],
    ['30 дней', dayKey(today), dayKey(addDays(today, 29))],
    ['До конца года', dayKey(today), dayKey(new Date(today.getFullYear(), 11, 31))],
  ];
  return presets.map(([label, from, to]) => {
    const n = picker.entries.filter((e) => inRange(e, from, to)).length;
    const on = S.dueFrom === from && S.dueTo === to;
    return `<button type="button" class="dc-chip" data-dc-preset data-from="${from}" data-to="${to}" aria-pressed="${on}">${label}<span>${n}</span></button>`;
  }).join('');
}

function closeDrop() {
  if (!drop) return;
  const el = drop;
  drop = null;
  $('#fDateBtn').setAttribute('aria-expanded', 'false');
  if (reduce) {
    el.remove();
    return;
  }
  el.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-4px) scale(.98)' }], { duration: 140, easing: 'ease-in', fill: 'forwards' })
    .finished.then(() => el.remove(), () => el.remove());
}

function placeDrop() {
  if (!drop) return;
  const r = $('#fDate').getBoundingClientRect();
  const width = drop.offsetWidth;
  const margin = 12;
  const left = Math.min(Math.max(margin, r.right - width), innerWidth - width - margin);
  drop.style.left = `${left + scrollX}px`;
  drop.style.top = `${r.bottom + 8 + scrollY}px`;
  drop.style.transformOrigin = `${r.right - left - 24}px 0`;
}

function openDrop() {
  closePop();
  // Отметки в фильтре по тем событиям, что видны во вкладке, без учёта самого фильтра по сроку
  const base = S.items.filter((it) => !S.gone.has(it.id) && inTab(it, S.tab));
  picker.entries = toEntries(base);
  picker.from = S.dueFrom;
  picker.to = S.dueTo;
  picker.cursor = null;
  if (S.dueFrom) {
    picker.view = 'month';
    picker.cursor = monthStart(parseDay(S.dueFrom));
  } else {
    autoPlace(picker);
  }
  const el = document.createElement('div');
  el.className = 'dc-drop';
  el.setAttribute('role', 'dialog');
  el.setAttribute('aria-label', 'Фильтр по сроку');
  el.innerHTML = `<div class="dc-drop__presets">${presetsHTML()}</div>
    <div data-dc-slot="picker">${calHTMLFor(picker)}</div>
    <p class="dc-drop__hint">Нажмите на день или протяните по датам${S.dueFrom ? '<button type="button" data-dc-reset>Сбросить</button>' : ''}</p>`;
  document.body.appendChild(el);
  drop = el;
  $('#fDateBtn').setAttribute('aria-expanded', 'true');
  placeDrop();
  if (!reduce) el.animate([{ opacity: 0, transform: 'translateY(-6px) scale(.97)' }, { opacity: 1, transform: 'none' }], { duration: 220, easing: 'cubic-bezier(.16, 1, .3, 1)' });
  const focusTarget = el.querySelector('.is-start, .has-items:not(:disabled), [data-dc-preset]');
  if (focusTarget) focusTarget.focus({ preventScroll: true });
}

/* ---------- Выбор: клик, протягивание, Shift+клик ---------- */
function calOf(el) {
  const root = el && el.closest('[data-dc]');
  return root ? { cal: CALS[root.dataset.dc], root } : null;
}

function setRange(cal, a, b) {
  const lo = a.from < b.from ? a.from : b.from;
  const hi = a.to > b.to ? a.to : b.to;
  cal.from = lo;
  cal.to = hi;
}

function finishSelection(cal) {
  if (cal === hero) {
    openPop();
    return;
  }
  applyRange(cal.from, cal.to);
  setTimeout(closeDrop, reduce ? 0 : 160);
}

function cellUnder(x, y, root) {
  const el = document.elementFromPoint(x, y);
  const cell = el && el.closest('[data-dc-from]');
  return cell && root.contains(cell) && !cell.disabled ? cell : null;
}

function onPointerDown(e) {
  const cell = e.target.closest('[data-dc-from]');
  if (!cell || cell.disabled || e.button !== 0) return;
  const found = calOf(cell);
  if (!found) return;
  const { cal, root } = found;
  e.preventDefault();
  const hit = { from: cell.dataset.dcFrom, to: cell.dataset.dcTo };
  // Повторный клик по единственному выбранному дню снимает выбор
  const sameSingle = cal.from === hit.from && cal.to === hit.to && !e.shiftKey;
  if (e.shiftKey && cal.from) {
    setRange(cal, { from: cal.from, to: cal.to }, hit);
  } else {
    cal.from = hit.from;
    cal.to = hit.to;
  }
  cal.drag = { anchor: e.shiftKey && cal.from ? { from: cal.from, to: cal.from } : hit, moved: false, sameSingle };
  paintSelection(cal, root);
  root.classList.add('is-dragging');
  cell.focus({ preventScroll: true });

  const move = (ev) => {
    const over = cellUnder(ev.clientX, ev.clientY, root);
    if (!over || !cal.drag) return;
    const target = { from: over.dataset.dcFrom, to: over.dataset.dcTo };
    if (target.from !== hit.from) cal.drag.moved = true;
    setRange(cal, cal.drag.anchor, target);
    paintSelection(cal, root);
  };
  const up = () => {
    document.removeEventListener('pointermove', move);
    document.removeEventListener('pointerup', up);
    document.removeEventListener('pointercancel', up);
    root.classList.remove('is-dragging');
    const drag = cal.drag;
    cal.drag = null;
    if (cal === hero && drag && drag.sameSingle && !drag.moved && pop) {
      clearHeroSelection();
      closePop();
      return;
    }
    finishSelection(cal);
  };
  document.addEventListener('pointermove', move);
  document.addEventListener('pointerup', up);
  document.addEventListener('pointercancel', up);
}

function onClick(e) {
  const t = e.target.closest('[data-dc-view], [data-dc-step], [data-dc-from], [data-dc-apply], [data-dc-digest], [data-dc-close], [data-dc-open], [data-dc-preset], [data-dc-reset], #fDateBtn, #fDateX, #fDateEmptyX, [data-goto]');
  if (!t) return;

  if (t.id === 'fDateBtn') {
    if (drop) closeDrop();
    else openDrop();
    return;
  }
  if (t.id === 'fDateX' || t.id === 'fDateEmptyX') {
    closeDrop();
    applyRange('', '');
    clearHeroSelection();
    return;
  }
  if (t.matches('[data-goto]')) {
    if (t.closest('.dc-pop')) closePop();
    return;
  }
  if (t.matches('[data-dc-apply]')) {
    const from = hero.from;
    const to = hero.to;
    closePop();
    applyRange(from, to);
    const bar = $('.f-tools');
    if (bar) bar.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
    return;
  }
  if (t.matches('[data-dc-digest]')) {
    const selection = { from: hero.from, to: hero.to };
    closePop();
    document.dispatchEvent(new CustomEvent('alfi:calendar-digest', { detail: selection }));
    return;
  }
  if (t.matches('[data-dc-close]')) {
    closePop();
    clearHeroSelection();
    return;
  }
  if (t.matches('[data-dc-open]')) {
    closePop();
    hero.view = 'month';
    hero.cursor = monthStart(parseDay(t.dataset.dcOpen));
    rerender(hero, 'view');
    return;
  }
  if (t.matches('[data-dc-preset]')) {
    picker.from = t.dataset.from;
    picker.to = t.dataset.to;
    finishSelection(picker);
    return;
  }
  if (t.matches('[data-dc-reset]')) {
    closeDrop();
    applyRange('', '');
    clearHeroSelection();
    return;
  }

  const found = calOf(t);
  if (!found) return;
  const { cal } = found;
  if (t.dataset.dcView) {
    if (cal.view === t.dataset.dcView) return;
    if (cal === hero) closePop();
    cal.view = t.dataset.dcView;
    cal.cursor = cal.view === 'year' ? yearPageStart(cal.cursor) : monthForYear(cal);
    rerender(cal, 'view');
    return;
  }
  if (t.dataset.dcStep) {
    const step = +t.dataset.dcStep;
    if (cal === hero) closePop();
    const pageSize = cal.view === 'year' ? MONTHS_PER_YEAR : 1;
    cal.cursor = addMonths(cal.cursor, step * pageSize);
    rerender(cal, step > 0 ? 'next' : 'prev');
    return;
  }
  // Клик с клавиатуры (Enter или пробел): мышь и палец уже обработаны в pointerdown
  if (t.dataset.dcFrom && e.detail === 0) {
    if (e.shiftKey && cal.from) setRange(cal, { from: cal.from, to: cal.to }, { from: t.dataset.dcFrom, to: t.dataset.dcTo });
    else {
      cal.from = t.dataset.dcFrom;
      cal.to = t.dataset.dcTo;
    }
    paintSelection(cal, found.root);
    finishSelection(cal);
  }
}

function onOutside(e) {
  if (pop && !pop.contains(e.target) && !e.target.closest('[data-dc="hero"]')) {
    closePop();
    clearHeroSelection();
  }
  if (drop && !drop.contains(e.target) && !e.target.closest('#fDate')) closeDrop();
}

function onKey(e) {
  if (e.key !== 'Escape') return;
  if (pop) {
    closePop();
    clearHeroSelection();
    const cell = heroEl && heroEl.querySelector('[data-dc="hero"] [data-dc-from]:not(:disabled)');
    if (cell) cell.focus({ preventScroll: true });
  }
  if (drop) {
    closeDrop();
    $('#fDateBtn').focus();
  }
}

let resizeTimer = 0;

function bindCalendar(root) {
  heroEl = root;
  document.addEventListener('pointerdown', onPointerDown);
  document.addEventListener('pointerdown', onOutside, true);
  document.addEventListener('click', onClick);
  document.addEventListener('keydown', onKey);
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      placePop();
      placeDrop();
    }, 80);
  });
}

// Сводка перерисовалась: плашка цепляется к новым клеткам, а если отрезка больше нет, закрывается
function afterHeroRender() {
  if (pop) placePop();
}

// Гид по интерфейсу показывает выбор дат на настоящем календаре, а потом прибирает за собой
function closeCalendarPopups() {
  closePop();
  closeDrop();
  clearHeroSelection();
}

function resetCalendar() {
  closePop();
  closeDrop();
  for (const cal of [hero, picker]) {
    cal.view = '';
    cal.cursor = null;
    cal.from = '';
    cal.to = '';
  }
}

export { calHTML, bindCalendar, afterHeroRender, resetCalendar, syncDateFilter, rangeLabel, closeCalendarPopups };
