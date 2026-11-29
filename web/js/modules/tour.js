import { $, $$, esc, fmt, plural, reduce, modal } from './ui.js';
import { ALFI, mount } from './people.js';
import { S } from './state.js';
import { chat, closeChat } from './chat.js';
import { closeCalendarPopups } from './deadlines.js';

/* ---------- «Как работает» ----------
   1. Окно знакомства: кто такой Альфи, главные фишки и скорость.
   2. Гид по интерфейсу: страница затемняется, нужный блок подсвечивается, рядом карточка
      с объяснением, а курсор Альфи сам показывает, как этим пользоваться: протягивает даты
      в календаре, переключает вкладки, печатает в поиске. После шага всё возвращается как было. */

const howDialog = $('#aHow');
const howBody = $('#aHowBody');
const seenKey = () => `alfi:how:${S.me ? S.me.uid + ':' + S.me.role : ''}`;

// Замеры быстрого разбора из README (44 события, финальный промпт v3)
const SPEED = {
  firstWordsSec: 3.6,
  fullInsightSec: 5.7,
  benchCases: 44,
};
const DEFAULT_INGEST_MIN = 60;

/* ======================================================================
   Окно знакомства
   ====================================================================== */

// Фишки списком текста: глагол и что именно, цифры внутри предложений, без иконок и плашек
function introFacts() {
  const stats = (S.feed && S.feed.stats) || {};
  const days = stats.days || 0;
  const scanned = stats.scanned || 0;
  const picked = stats.picked || 0;
  const sources = stats.sources || 0;
  const ingestMin = (S.feed && S.feed.ingest_interval_min) || DEFAULT_INGEST_MIN;
  const sourcesText = sources ? `${sources} ${plural(sources, 'источника', 'источников', 'источников')}` : 'десятков источников';
  const pickedText = scanned
    ? `Из ${fmt(scanned)} новостей за ${days} ${plural(days, 'день', 'дня', 'дней')} в ленте осталось ${picked}. Чужие отрасли, регионы и биржевые сводки не проходят.`
    : 'Чужие отрасли, регионы и биржевые сводки не проходят в ленту.';
  return [
    { title: 'Читает новости сам', text: `Раз в ${ingestMin} минут забирает свежее из ${sourcesText}: ЦБ, деловые и отраслевые СМИ. Перепечатки склеивает в одно событие.` },
    { title: 'Знает вашу компанию', text: 'Профиль собран из данных банка: отрасль, ВЭД, кредиты, поставщики и покупатели, группа компаний.' },
    { title: 'Отсекает чужое', text: pickedText },
    { title: 'Отделяет банк от ИИ', text: 'Мнение Альфа-Банка берёт только из его аналитики, со страницей документа. Свои выводы помечает как выводы ИИ.' },
  ];
}

function introHTML() {
  const company = S.me && S.me.company ? S.me.company.title : '';
  const companyText = company ? `для «${esc(company)}»` : 'для вашей компании';
  const facts = introFacts().map((fact, index) => `<li style="--i:${index}">
      <h3>${esc(fact.title)}</h3>
      <p>${esc(fact.text)}</p>
    </li>`).join('');
  return `
    <button class="icon-btn hw__x" type="button" data-close aria-label="Закрыть"><svg class="ic"><use href="#i-close"/></svg></button>
    <header class="hw__head">
      <span class="hw__ava" data-hw-ava aria-hidden="true"></span>
      <div class="hw__hd">
        <h2 class="hw__title" id="aHowTitle">Альфи читает новости за&nbsp;финдиректора</h2>
        <p class="hw__lead">И объясняет, что каждое событие значит ${companyText}: сколько может стоить, до какого дня и что сделать.</p>
      </div>
    </header>
    <section class="hw__speed" aria-label="Скорость разбора">
      <p class="hw__big"><b data-clock="${SPEED.firstWordsSec}">${formatSeconds(SPEED.firstWordsSec)}</b>&nbsp;с</p>
      <p class="hw__speed-t">До первых строк разбора. Целиком он готов за ${formatSeconds(SPEED.fullInsightSec)}&nbsp;с, уже после автоматической проверки цифр и ссылок. <span>Среднее по замерам на ${SPEED.benchCases} событиях.</span></p>
    </section>
    <ul class="hw__feats">${facts}</ul>
    <footer class="hw__foot">
      <button class="btn btn--ghost" type="button" data-close>Позже</button>
      <button class="btn btn--primary" type="button" data-tour-start>Показать интерфейс<svg class="ic" aria-hidden="true"><use href="#i-arrow-right"/></svg></button>
    </footer>`;
}

function formatSeconds(value) {
  return value.toFixed(1).replace('.', ',');
}

// Секундомер идёт в настоящем времени: 3,6 с на экране длятся ровно 3,6 с, так скорость ощущается, а не читается
function runClock(root) {
  const el = $('[data-clock]', root);
  if (!el || reduce) return;
  const targetSec = +el.dataset.clock;
  const startDelayMs = 450;
  let startedAt = 0;
  el.textContent = formatSeconds(0);
  root.classList.add('is-ticking');
  const tick = (now) => {
    if (!howDialog.open) return;
    if (!startedAt) startedAt = now;
    const elapsedSec = Math.min(targetSec, (now - startedAt) / 1000);
    el.textContent = formatSeconds(elapsedSec);
    if (elapsedSec < targetSec) {
      requestAnimationFrame(tick);
      return;
    }
    root.classList.remove('is-ticking');
    root.classList.add('is-done');
  };
  setTimeout(() => requestAnimationFrame(tick), startDelayMs);
}

function openHow() {
  if (!S.feed || !S.me) return;
  if (chat.open) closeChat(true);
  if (T.open) closeTour();
  howBody.innerHTML = introHTML();
  mount($('[data-hw-ava]', howBody), ALFI.kind, 160);
  howBody.classList.remove('is-done', 'is-ticking');
  if (!howDialog.open) modal(howDialog);
  runClock(howBody);
}

howDialog.addEventListener('close', () => {
  try {
    if (S.me) localStorage.setItem(seenKey(), '1');
  } catch (_) { /* приватный режим: просто покажем ещё раз */ }
});

howDialog.addEventListener('click', (e) => {
  if (!e.target.closest('[data-tour-start]')) return;
  howDialog.close();
  startTour();
});

// После входа в новую компанию окно открывается само, потом только по кнопке
function maybeHow() {
  try {
    if (!localStorage.getItem(seenKey())) openHow();
  } catch (_) { /* без localStorage не навязываемся */ }
}

/* ======================================================================
   Гид по интерфейсу
   ====================================================================== */

const T = {
  open: false,
  index: 0,
  steps: [],
  runId: 0,
  raf: 0,
  root: null,
  spot: null,
  card: null,
  cursor: null,
  spotBox: null,
  cardPos: null,
  cursorPos: { x: 0, y: 0 },
  leave: null,
  startTab: 'all',
  returnFocus: null,
};

const CANCELLED = Symbol('tour-cancelled');
const SPOT_PAD = 8;
const CARD_GAP = 16;
const EDGE = 12;
const NARROW = 700;

const isNarrow = () => innerWidth < NARROW;

function topbarBottom() {
  const bar = $('.topbar');
  return bar ? bar.getBoundingClientRect().bottom : 64;
}

function visibleEl(sel) {
  const el = typeof sel === 'string' ? $(sel) : sel;
  if (!el) return null;
  const rect = el.getBoundingClientRect();
  return rect.width > 4 && rect.height > 4 ? el : null;
}

/* ---------- Действия курсора внутри шага ----------
   Каждое действие проверяет, что шаг всё ещё активен: если человек нажал «Дальше»,
   старая анимация тихо обрывается и не трогает интерфейс. */
function makeRun() {
  const id = ++T.runId;
  const alive = () => T.open && T.runId === id;
  const check = () => {
    if (!alive()) throw CANCELLED;
  };

  const wait = async (ms) => {
    await new Promise((resolve) => setTimeout(resolve, reduce ? Math.min(ms, 150) : ms));
    check();
  };

  // Плавное движение курсора; onFrame получает текущую точку (нужно для протягивания по датам)
  const moveTo = (x, y, ms = 650, onFrame = null) => new Promise((resolve, reject) => {
    const from = { ...T.cursorPos };
    if (reduce || ms <= 0) {
      setCursor(x, y);
      if (onFrame) onFrame({ x, y });
      resolve();
      return;
    }
    let startedAt = 0;
    const frame = (now) => {
      if (!alive()) {
        reject(CANCELLED);
        return;
      }
      if (!startedAt) startedAt = now;
      const progress = Math.min(1, (now - startedAt) / ms);
      const eased = progress < .5 ? 4 * progress ** 3 : 1 - Math.pow(-2 * progress + 2, 3) / 2;
      const point = { x: from.x + (x - from.x) * eased, y: from.y + (y - from.y) * eased };
      setCursor(point.x, point.y);
      if (onFrame) onFrame(point);
      if (progress < 1) requestAnimationFrame(frame);
      else resolve();
    };
    requestAnimationFrame(frame);
  });

  const centerOf = (el) => {
    const rect = el.getBoundingClientRect();
    return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
  };

  const point = async (sel, ms) => {
    const el = visibleEl(sel);
    if (!el) return null;
    const target = centerOf(el);
    // Под карточку гида курсор не лезет: на телефоне она закрывает низ экрана
    if (isUnderCard(target)) return null;
    await moveTo(target.x, target.y, ms);
    check();
    return el;
  };

  // Нажатие для вида: кольцо и «вдавленный» курсор, сама кнопка не срабатывает
  const tap = async (sel) => {
    const el = await point(sel);
    if (!el) return null;
    pressCursor(true);
    ripple();
    await wait(160);
    pressCursor(false);
    await wait(260);
    return el;
  };

  // Настоящее нажатие: курсор жмёт, и интерфейс реально реагирует
  const click = async (sel) => {
    const el = await tap(sel);
    if (el) el.click();
    return el;
  };

  // Зажать на первой клетке и протянуть до последней: календарь получает настоящие pointer-события
  const drag = async (cells) => {
    if (cells.length < 2) return;
    const start = centerOf(cells[0]);
    await moveTo(start.x, start.y);
    check();
    T.root.classList.add('is-demo');
    try {
      pressCursor(true);
      ripple();
      firePointer(cells[0], 'pointerdown', start);
      await wait(350);
      const end = centerOf(cells[cells.length - 1]);
      const perCellMs = 190;
      await moveTo(end.x, end.y, perCellMs * cells.length, (p) => firePointer(document, 'pointermove', p));
      await wait(250);
      firePointer(document, 'pointerup', end);
      pressCursor(false);
    } finally {
      T.root.classList.remove('is-demo');
    }
  };

  // Печать по буквам; событие input не шлём, чтобы лента не уходила в поиск по-настоящему
  const type = async (input, text) => {
    for (const letter of text) {
      input.value += letter;
      await wait(70 + Math.random() * 60);
    }
  };

  return { alive, wait, point, tap, click, drag, type, moveTo };
}

function isUnderCard(p) {
  if (!T.card) return false;
  const rect = T.card.getBoundingClientRect();
  return p.x >= rect.left && p.x <= rect.right && p.y >= rect.top && p.y <= rect.bottom;
}

function firePointer(target, type, p) {
  const isUp = type === 'pointerup';
  target.dispatchEvent(new PointerEvent(type, {
    bubbles: true,
    cancelable: true,
    composed: true,
    clientX: p.x,
    clientY: p.y,
    button: 0,
    buttons: isUp ? 0 : 1,
    pointerId: 1,
    pointerType: 'mouse',
    isPrimary: true,
  }));
}

/* ---------- Шаги гида ---------- */

// Отрезок дат для показа: от первого дня со сроком на несколько дней вперёд, по возможности до следующего срока
function pickCalendarCells() {
  const cells = $$('[data-dc="hero"] [data-dc-from]:not(:disabled)');
  if (cells.length < 2) return [];
  const firstWithItems = cells.findIndex((cell) => cell.classList.contains('has-items'));
  const startIndex = Math.max(0, Math.min(firstWithItems, cells.length - 2));
  const MIN_SPAN = 2;
  const MAX_SPAN = 6;
  let endIndex = Math.min(cells.length - 1, startIndex + 3);
  for (let i = startIndex + MIN_SPAN; i <= Math.min(cells.length - 1, startIndex + MAX_SPAN); i++) {
    if (cells[i].classList.contains('has-items')) {
      endIndex = i;
      break;
    }
  }
  return cells.slice(startIndex, endIndex + 1);
}

function restoreTab() {
  if (S.tab === T.startTab) return;
  const tab = $(`.a-tab[data-tab="${T.startTab}"]`);
  if (tab) tab.click();
}

const STEPS = [
  {
    sel: '#aHero .a-brief__head',
    title: 'Сводка дня',
    text: 'Сразу видно, сколько рисков и возможностей касаются вашей компании и сколько из них появилось за сутки.',
    play: async (run) => {
      await run.point('#aHero .a-hero__lead b');
      await run.wait(500);
      await run.point('#aHero .a-hero__lead b:last-of-type', 500);
    },
  },
  {
    sel: '.hb-cal',
    title: 'Календарь сроков',
    text: 'Точки на днях - сроки по событиям: до какого дня нужно что-то сделать. Зажмите день и протяните по датам, Альфи покажет всё, что попадает в этот период.',
    play: async (run) => {
      const cells = pickCalendarCells();
      await run.drag(cells);
      await run.wait(700);
      await run.point('.dc-pop [data-dc-apply]', 600);
    },
    leave: closeCalendarPopups,
  },
  {
    sel: '.hb-areas',
    title: 'Где это бьёт по бизнесу',
    text: 'Сферы бизнеса, которые задели новости: красным во вред, зелёным на пользу. Нажмите на сферу, и в ленте останутся только её события.',
    play: async (run) => {
      const areas = $$('.hb-areas [data-area]').slice(0, 3);
      for (const area of areas) {
        await run.point(area, 450);
        await run.wait(350);
      }
      await run.tap(areas[0]);
    },
  },
  {
    sel: '.a-tabs',
    title: 'Риски и возможности',
    text: 'Лента делится на вкладки. Риски - что может навредить, возможности - на чём можно заработать или сэкономить.',
    play: async (run) => {
      for (const kind of ['risk', 'chance']) {
        await run.click(`.a-tab[data-tab="${kind}"]`);
        await run.wait(900);
      }
      await run.click(`.a-tab[data-tab="${T.startTab}"]`);
    },
    leave: restoreTab,
  },
  {
    sel: '.f-search',
    title: 'Поиск по событиям',
    text: 'Ищет по новостям вашей компании: по слову, теме или контрагенту. Быстро открывается клавишей «/».',
    play: async (run) => {
      const input = $('#aFeedQ');
      if (!input) return;
      T.searchBefore = input.value;
      await run.tap(input);
      await run.type(input, 'ключевая ставка');
    },
    leave: () => {
      const input = $('#aFeedQ');
      if (input && T.searchBefore != null) input.value = T.searchBefore;
      T.searchBefore = null;
    },
  },
  {
    sel: '#fDate',
    // Под кнопкой откроется календарь, поэтому заранее оставляем под ней место
    roomBelow: 440,
    title: 'Фильтр по сроку',
    text: 'Тот же календарь, только сразу фильтрует ленту. Есть быстрые варианты: 7 дней, 30 дней и до конца года.',
    play: async (run) => {
      await run.click('#fDateBtn');
      await run.wait(500);
      const presets = $$('.dc-drop [data-dc-preset]');
      for (const preset of presets) {
        await run.point(preset, 420);
        await run.wait(300);
      }
    },
    leave: closeCalendarPopups,
  },
  {
    sel: '.f-tools [data-submit]',
    title: 'Проверить свою новость',
    text: 'Нашли новость сами? Вставьте её сюда, и Альфи оценит, касается ли она компании. Её увидите только вы.',
    play: async (run) => {
      await run.tap('.f-tools [data-submit]');
    },
  },
  {
    sel: '#aCards .a-card',
    title: 'Карточка события',
    text: 'Главное без чтения статьи: сколько это может стоить компании, дедлайн, что сделать сейчас и мнение Альфа-Банка. Внизу - полный разбор и вопрос Альфи.',
    play: async (run) => {
      const card = $('#aCards .a-card');
      if (!card) return;
      const parts = ['.f-badge', '.f-key', '.f-key--due', '.f-panel__c', '.f-panel__bank'];
      for (const part of parts) {
        const el = visibleEl(card.querySelector(part));
        if (!el) continue;
        await run.point(el, 450);
        await run.wait(350);
      }
      await run.tap(card.querySelector('.f-go'));
      await run.tap(card.querySelector('.f-ask'));
    },
  },
  {
    sel: '#aStage',
    title: 'Спросить Альфи',
    text: 'Чат с Альфи: отвечает по данным компании и аналитике банка. Можно уточнить факт о компании, и он учтёт его в разборах.',
    play: async (run) => {
      await run.point('#aStage .a-pet__frame', 500);
      await run.wait(300);
      await run.tap('#aStageChat');
    },
  },
  {
    sel: '.a-box--chats',
    title: 'Прошлые чаты',
    text: 'Переписка хранится отдельно по каждой новости и сводке: вернитесь к ней в любой момент.',
    play: async (run) => {
      const first = visibleEl('#aChats li');
      await run.point(first || '#aChatsTitle');
    },
  },
  {
    sel: '#aDig',
    title: 'Сводки за день и неделю',
    text: 'Альфи соберёт главное за период: темы, что сделать и за чем следить. Можно собрать сейчас или поставить по расписанию.',
    play: async (run) => {
      await run.tap('[data-dig-make="day"]');
      await run.tap('[data-dig-make="week"]');
      await run.tap('#aDigGear');
    },
  },
  {
    sel: '.topbar .account',
    title: 'Роль и компания',
    text: 'Здесь меняется роль и компания: лента пересобирается под них. Отсюда же можно снова открыть этот гид.',
    play: async (run) => {
      await run.tap('.topbar .account');
    },
  },
];

/* ---------- Разметка гида ---------- */

const CURSOR_SVG = `<svg viewBox="0 0 28 32" aria-hidden="true">
    <path d="M3 2.5 24.5 16l-9.6 1.9 5.6 10.4-3.9 2.1-5.6-10.4L4.2 26.5Z" fill="#fff" stroke="#0B0B0C" stroke-width="2" stroke-linejoin="round"/>
  </svg>`;

function buildTour() {
  const root = document.createElement('div');
  root.className = 'tr';
  root.innerHTML = `
    <div class="tr__block" data-tour-block></div>
    <div class="tr__spot" aria-hidden="true"></div>
    <div class="tr__card" role="dialog" aria-modal="true" aria-labelledby="trTitle" tabindex="-1"></div>
    <div class="tr__cursor" aria-hidden="true">${CURSOR_SVG}<span class="tr__tag"><span class="tr__tag-ava" data-tr-ava></span>Альфи</span></div>`;
  document.body.appendChild(root);
  T.root = root;
  T.spot = $('.tr__spot', root);
  T.card = $('.tr__card', root);
  T.cursor = $('.tr__cursor', root);
  mount($('[data-tr-ava]', root), ALFI.kind, 48);
  root.addEventListener('click', onTourClick);
}

function cardHTML() {
  const step = T.steps[T.index];
  const total = T.steps.length;
  const isLast = T.index === total - 1;
  const segments = T.steps.map((s, k) => `<button type="button" data-tour-go="${k}" aria-label="${esc(s.title)}" aria-current="${k === T.index ? 'step' : 'false'}" class="${k < T.index ? 'is-done' : ''}"></button>`).join('');
  return `
    <div class="tr__prog" role="group" aria-label="Шаги гида">${segments}</div>
    <header class="tr__head">
      <span class="tr__ava" data-tr-card-ava aria-hidden="true"></span>
      <p class="tr__n">Шаг ${T.index + 1} из ${total}</p>
      <button class="icon-btn tr__x" type="button" data-tour-close aria-label="Закрыть гид"><svg class="ic"><use href="#i-close"/></svg></button>
    </header>
    <h2 class="tr__title" id="trTitle">${esc(step.title)}</h2>
    <p class="tr__text" aria-live="polite">${esc(step.text)}</p>
    <footer class="tr__foot">
      <button class="btn btn--ghost" type="button" data-tour-replay title="Показать ещё раз">Повторить</button>
      <button class="btn btn--ghost" type="button" data-tour-prev ${T.index === 0 ? 'disabled' : ''}>Назад</button>
      <button class="btn btn--primary" type="button" data-tour-next>${isLast ? 'Готово' : 'Дальше'}</button>
    </footer>`;
}

/* ---------- Курсор ---------- */

function setCursor(x, y) {
  T.cursorPos = { x, y };
  if (!T.cursor) return;
  T.cursor.style.transform = `translate(${x}px, ${y}px)`;
  // У правого края подпись «Альфи» переезжает налево от стрелки, чтобы не обрезаться
  const TAG_ROOM = 120;
  T.cursor.classList.toggle('is-flip', x > innerWidth - TAG_ROOM);
}

function pressCursor(down) {
  if (T.cursor) T.cursor.classList.toggle('is-down', down);
}

function ripple() {
  if (!T.root) return;
  const ring = document.createElement('span');
  ring.className = 'tr__ripple';
  ring.style.left = `${T.cursorPos.x}px`;
  ring.style.top = `${T.cursorPos.y}px`;
  T.root.appendChild(ring);
  const remove = () => ring.remove();
  if (reduce) {
    setTimeout(remove, 200);
    return;
  }
  ring.animate(
    [{ transform: 'translate(-50%, -50%) scale(.2)', opacity: .9 }, { transform: 'translate(-50%, -50%) scale(1)', opacity: 0 }],
    { duration: 520, easing: 'cubic-bezier(.2, .8, .2, 1)' },
  ).finished.then(remove, remove);
}

/* ---------- Подсветка и карточка: каждый кадр догоняют свой блок ----------
   Блок ищем заново по селектору: сводка и лента перерисовываются, старый элемент может исчезнуть. */

function rectsOverlap(a, b) {
  return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
}

function popupRects() {
  return $$('.dc-pop, .dc-drop').map((el) => el.getBoundingClientRect());
}

function cardPlacement(target, width, height) {
  const top = topbarBottom() + EDGE;
  if (isNarrow()) return { x: EDGE, y: innerHeight - height - EDGE };
  const clampX = (x) => Math.min(Math.max(EDGE, x), innerWidth - width - EDGE);
  const clampY = (y) => Math.min(Math.max(top, y), innerHeight - height - EDGE);
  const candidates = [
    { x: target.right + CARD_GAP, y: clampY(target.top) },
    { x: target.left - CARD_GAP - width, y: clampY(target.top) },
    { x: clampX(target.left), y: target.bottom + CARD_GAP },
    { x: clampX(target.left), y: target.top - CARD_GAP - height },
  ];
  const avoid = [target, ...popupRects()];
  const fits = (pos) => {
    const box = { left: pos.x, top: pos.y, right: pos.x + width, bottom: pos.y + height };
    const inside = box.left >= EDGE && box.right <= innerWidth - EDGE && box.top >= top && box.bottom <= innerHeight - EDGE;
    return inside && !avoid.some((rect) => rectsOverlap(box, rect));
  };
  const best = candidates.find(fits);
  if (best) return best;
  // Места рядом нет: прижимаем в правый нижний угол, там карточка мешает меньше всего
  return { x: innerWidth - width - EDGE, y: innerHeight - height - EDGE };
}

function lerp(from, to, k) {
  return from + (to - from) * k;
}

function frame() {
  if (!T.open) return;
  const step = T.steps[T.index];
  const el = step && visibleEl(step.sel);
  if (el) {
    const r = el.getBoundingClientRect();
    const target = { left: r.left - SPOT_PAD, top: r.top - SPOT_PAD, right: r.right + SPOT_PAD, bottom: r.bottom + SPOT_PAD };
    const follow = reduce ? 1 : .22;
    const prev = T.spotBox || target;
    T.spotBox = {
      left: lerp(prev.left, target.left, follow),
      top: lerp(prev.top, target.top, follow),
      right: lerp(prev.right, target.right, follow),
      bottom: lerp(prev.bottom, target.bottom, follow),
    };
    const box = T.spotBox;
    T.spot.style.transform = `translate(${box.left}px, ${box.top}px)`;
    T.spot.style.width = `${box.right - box.left}px`;
    T.spot.style.height = `${box.bottom - box.top}px`;

    const width = T.card.offsetWidth;
    const height = T.card.offsetHeight;
    const goal = cardPlacement(target, width, height);
    const prevCard = T.cardPos || goal;
    T.cardPos = { x: lerp(prevCard.x, goal.x, follow), y: lerp(prevCard.y, goal.y, follow) };
    T.card.style.transform = `translate(${T.cardPos.x}px, ${T.cardPos.y}px)`;
  }
  T.raf = requestAnimationFrame(frame);
}

// Если блок не целиком на экране, докручиваем страницу; на телефоне оставляем место под карточку снизу
async function bringIntoView(el, run, roomBelow = 0) {
  const r = el.getBoundingClientRect();
  const top = topbarBottom() + 16;
  const bottomReserve = isNarrow() ? T.card.offsetHeight + 28 : 16;
  const bottom = innerHeight - bottomReserve;
  const needBottom = r.bottom + roomBelow;
  if (r.top >= top && needBottom <= bottom) return;
  const room = bottom - top;
  const height = r.height + roomBelow;
  const delta = height > room ? r.top - top : r.top - top - (room - height) / 2;
  scrollBy({ top: delta, behavior: reduce ? 'auto' : 'smooth' });
  await run.wait(520);
}

/* ---------- Переходы ---------- */

function leaveStep() {
  const leave = T.leave;
  T.leave = null;
  pressCursor(false);
  if (leave) {
    try {
      leave();
    } catch (_) { /* уборка за шагом не должна ломать гид */ }
  }
}

async function showStep(index) {
  leaveStep();
  T.index = Math.max(0, Math.min(T.steps.length - 1, index));
  const step = T.steps[T.index];
  T.leave = step.leave || null;
  T.card.innerHTML = cardHTML();
  mount($('[data-tr-card-ava]', T.card), ALFI.kind, 64);
  if (!reduce) T.card.animate([{ opacity: .4 }, { opacity: 1 }], { duration: 220, easing: 'ease-out' });
  const next = $('[data-tour-next]', T.card);
  if (next) next.focus({ preventScroll: true });

  const run = makeRun();
  try {
    const el = visibleEl(step.sel);
    if (!el) return;
    await bringIntoView(el, run, step.roomBelow || 0);
    await run.wait(250);
    await step.play(run);
  } catch (err) {
    if (err !== CANCELLED) console.warn('tour step', err);
  }
}

function availableSteps() {
  return STEPS.filter((step) => visibleEl(step.sel));
}

function startTour() {
  if (!S.feed || !S.me) return;
  if (chat.open) closeChat(true);
  if (T.open) closeTour();
  T.steps = availableSteps();
  if (!T.steps.length) return;
  T.open = true;
  T.startTab = S.tab || 'all';
  T.returnFocus = document.activeElement;
  T.spotBox = null;
  T.cardPos = null;
  buildTour();
  document.documentElement.classList.add('is-touring');
  // Курсор выезжает снизу по центру экрана
  setCursor(innerWidth / 2, innerHeight - 80);
  // Проявляем слои по отдельности: прозрачность на корне собрала бы их в один слой под плашкой календаря
  if (!reduce) {
    for (const layer of [T.spot, T.card, T.cursor]) layer.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: 'ease-out' });
  }
  T.raf = requestAnimationFrame(frame);
  showStep(0);
}

function closeTour() {
  if (!T.open) return;
  leaveStep();
  restoreTab();
  T.open = false;
  T.runId++;
  cancelAnimationFrame(T.raf);
  document.documentElement.classList.remove('is-touring');
  const root = T.root;
  T.root = null;
  if (root) {
    const remove = () => root.remove();
    if (reduce) remove();
    else {
      const fades = [...root.children].map((layer) => layer.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 180, easing: 'ease-in', fill: 'forwards' }).finished);
      Promise.all(fades).then(remove, remove);
    }
  }
  const focusBack = T.returnFocus;
  T.returnFocus = null;
  if (focusBack && document.contains(focusBack)) focusBack.focus({ preventScroll: true });
}

function onTourClick(e) {
  if (e.target.closest('[data-tour-close]')) {
    closeTour();
    return;
  }
  if (e.target.closest('[data-tour-next]')) {
    if (T.index < T.steps.length - 1) showStep(T.index + 1);
    else closeTour();
    return;
  }
  if (e.target.closest('[data-tour-prev]')) {
    showStep(T.index - 1);
    return;
  }
  if (e.target.closest('[data-tour-replay]')) {
    showStep(T.index);
    return;
  }
  const dot = e.target.closest('[data-tour-go]');
  if (dot) showStep(+dot.dataset.tourGo);
}

document.addEventListener('keydown', (e) => {
  if (!T.open) return;
  if (e.key === 'Escape') {
    e.preventDefault();
    e.stopPropagation();
    closeTour();
    return;
  }
  if (e.key === 'ArrowRight') {
    e.preventDefault();
    if (T.index < T.steps.length - 1) showStep(T.index + 1);
  }
  if (e.key === 'ArrowLeft') {
    e.preventDefault();
    if (T.index > 0) showStep(T.index - 1);
  }
}, true);

addEventListener('resize', () => {
  if (T.open) T.cardPos = null;
});

function resetTour() {
  closeTour();
  if (howDialog.open) howDialog.close();
  howBody.replaceChildren();
}

export { openHow, maybeHow, startTour, resetTour };
