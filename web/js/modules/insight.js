import { $, esc, $$, safeUrl, KIND, plural, reduce, cut, toast, modal } from './ui.js';
import { byId, S } from './state.js';
import { ALFI, mount } from './people.js';
import { SIGN, renderFeed } from './feed.js';
import { tidy } from './profile.js';
import { KIND_T } from './chat.js';
import { API } from './api.js';
import { deskSVG } from './insight-desk.js';
import { patchReport } from './insight-patch.js';
import { afterDoc, paintFoot, onInsightClose, beforeRepaint, resetSide } from './insight-side.js';
import { offerButton } from './offers.js';

/* ---------- Разбор события ----------
   Пока агент работает: рабочий лист меняется по событиям разбора.
   Готовый разбор - короткий бриф: сколько стоит и до какого срока, что сделать, что думает банк,
   потом подробно сама новость. Источники, проверки и уточнения свёрнуты, без сносок в тексте. */
const ins = $('#aIns'), insBody = $('#aInsBody'), insFoot = $('#aInsFoot'), rPop = $('#rPop');
let insId = null, spy = null, popBtn = null;
const LONG_WAIT_MS = 15000;
let waitNoticeTimer;
const STAGES = [
  'Изучаем профиль компании и саму новость',
  'Подбираем аналитику Альфа-Банка',
  'Смотрим поставщиков и покупателей',
  'Считаем влияние и сроки',
  'Сверяем цифры с источниками',
  'Разбор готов'
];
// Событие подтверждает завершение операции: после сбора контекста уже составляется план.
const stageOf = (type) => ({ context: 1, plan: 2, tool: 2, check: 3, llm: 4, verify: 4, draft: 4, critic: 4, repair: 4, final: 5 })[type];
const INLINE_REF_RX = /[ \t]*\[(?:\s*(?:news|bank|feat|data|web|user):[^\]\s,;]+(?:\s*[,;]\s*)?)+\]/g;
const cleanRefs = (s) => {
  const raw = String(s ?? '');
  if (!raw.includes('[')) return raw;
  return raw
    .replace(INLINE_REF_RX, ' ')
    .replace(/[ \t]*\(\s*\)/g, '')
    .replace(/([(\[«])[ \t]+/g, '$1')
    .replace(/[ \t]+([.,;:!?)\]])/g, '$1')
    .replace(/[ \t]{2,}/g, ' ')
    .trim();
};
const txt = (x) => cleanRefs(typeof x === 'string' ? x : x && (x.text || x.title || x.name || x.question || x.gap) || '');
const arr = (x) => (Array.isArray(x) ? x : x ? [x] : []);
const brief = (v) => (v == null ? '' : typeof v === 'string' ? cleanRefs(v) : Array.isArray(v) ? v.map(brief).filter(Boolean).join(', ') : typeof v === 'object' ? Object.entries(v).map(([k, x]) => `${k}: ${brief(x)}`).join('; ') : String(v));
const CRIT_T = {
  grounding: 'опора на источники', personalization: 'персонализация', depth: 'глубина',
  attribution: 'атрибуция', source_fidelity: 'точность смысла источников', no_overclaim: 'без переноса роста рынка'
};

/* --- Пока агент работает --- */
function runSkeleton(id) {
  const it = byId(id), mate = ALFI;
  insBody.innerHTML = `<div class="b-run" data-run="${esc(id)}" data-cur="0">
    <div class="b-run__head">
      <span class="b-run__ava" data-rava></span>
      <div class="b-run__hd"><p class="b-run__t">Готовим разбор для компании</p>${it ? `<p class="b-run__n">${esc(it.headline || it.title)}</p>` : ''}</div>
    </div>
    <div class="ink-work">
      <ol class="b-run__bar" aria-hidden="true">${STAGES.map((_, i) => `<li data-st="${i}"><i></i></li>`).join('')}</ol>
      <p class="b-run__s" data-rstage role="status"></p>
      <div class="ink-space">${deskSVG}</div>
    </div>
    <div class="b-run__msg" data-rmsg role="alert" hidden></div>
  </div>`;
  mount(insBody.querySelector('[data-rava]'), mate.kind, 96);
  clearTimeout(waitNoticeTimer);
  const remaining = S.runs[id].t0 + LONG_WAIT_MS - Date.now();
  if (remaining > 0) waitNoticeTimer = setTimeout(() => runUpdate(id), remaining);
}

function runUpdate(id) {
  const R = S.runs[id], box = insBody.querySelector(`.b-run[data-run="${CSS.escape(id)}"]`);
  if (!R || !box) return;
  // этап только растёт: поздние проверки данных не откатывают полосу назад
  for (const ev of R.steps.slice(+(box.dataset.n || 0))) if (stageOf(ev.type) != null) box.dataset.cur = Math.max(+(box.dataset.cur || 0), stageOf(ev.type));
  box.dataset.n = R.steps.length;
  const last = STAGES.length - 1, cur = R.result ? last : +(box.dataset.cur || 0), stop = !!(R.error || R.held);
  $$('[data-st]', box).forEach((li, i) => {
    li.classList.toggle('is-done', i < cur || !!R.result);
    li.classList.toggle('is-on', i === cur && !R.result && !stop);
    li.classList.toggle('is-err', i === cur && !!R.error);
  });
  box.dataset.cur = cur;
  const waitHint = Date.now() - R.t0 >= LONG_WAIT_MS
    ? 'Это дольше обычного, разбор продолжается'
    : 'Обычно до 10 секунд';
  const caption = R.result ? STAGES[last] : `${STAGES[cur]}. ${waitHint}`;
  const status = box.querySelector('[data-rstage]');
  if (!stop && status.textContent !== caption) status.textContent = caption;
  box.classList.toggle('is-stopped', stop);
  const msg = box.querySelector('[data-rmsg]');
  const head = box.querySelector('.b-run__t'); if (head) head.textContent = R.error ? 'Разбор не готов' : R.held ? 'Новый разбор завтра' : 'Готовим разбор для компании';
  if (R.error) { msg.hidden = false; msg.innerHTML = `<p class="b-text" title="${esc(R.error)}">Не удалось подготовить разбор: сервис анализа не ответил. Лента и готовые разборы работают, повторите через минуту.</p><button class="btn btn--secondary" type="button" data-ins-redo><svg class="ic ic--sm" aria-hidden="true"><use href="#i-refresh"/></svg>Повторить</button>`; }
  else if (R.held) { msg.hidden = false; msg.innerHTML = '<p class="b-text">На сегодня лимит новых разборов исчерпан. Лента и готовые разборы доступны, новый разбор можно будет подготовить завтра.</p>'; }
}

/* --- Готовый разбор ---
   Порядок чтения: ответ → что делать → где заденет → позиция банка → подробности по запросу.
   Источники не стоят сносками после каждой фразы: они в одном списке, у банка - свои материалы. */
const BASIS = { bank: ['is-bank', 'Альфа-Банк'], 'bank+ai': ['is-mix', 'Альфа-Банк и Альфи'], ai: ['is-ai', 'Вывод Альфи'] };
const basis = (b) => { const x = BASIS[b] || BASIS.ai; return `<span class="i-basis ${x[0]}">${x[1]}</span>`; };
let SRC = {};
const URG = { now: 'Сейчас', week: 'На этой неделе', month: 'В течение месяца', quarter: 'В этом квартале' };
const IMPACT_CLASS = { negative: 'is-neg', positive: 'is-pos', mixed: 'is-mix' };
const DAY_MS = 864e5;

// «15 декабря» (с годом, если не текущий) и сколько дней осталось
function dayLabel(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
  if (!match) return null;
  const [, year, month, day] = match;
  const target = new Date(+year, +month - 1, +day);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const daysLeft = Math.round((target - today) / DAY_MS);
  const sameYear = +year === today.getFullYear();
  let left = '';
  if (daysLeft === 0) left = 'сегодня';
  else if (daysLeft === 1) left = 'завтра';
  else if (daysLeft > 1) left = `через ${daysLeft} ${plural(daysLeft, 'день', 'дня', 'дней')}`;
  else left = 'срок прошёл';
  return { text: `${+day} ${MONTHS_G[+month - 1]}${sameYear ? '' : ` ${year}`}`, left, soon: daysLeft >= 0 && daysLeft <= 7 };
}

// Оценка и срок из разбора, а для старых разборов без этих полей берём их из карточки ленты
// Служебные метки атрибуции попадали в basis у ранних разборов вместо пояснения расчёта
const BASIS_TAGS = new Set(['ai', 'bank', 'bank+ai']);

function impactOf(r, it) {
  if (r.impact && r.impact.estimate) {
    const basis = BASIS_TAGS.has(r.impact.basis) ? '' : r.impact.basis;
    return { ...r.impact, basis };
  }
  if (it && it.impact) return { estimate: it.impact, basis: '', direction: ({ risk: 'negative', chance: 'positive' })[it.kind] || 'mixed' };
  return null;
}

function deadlineOf(r, it) {
  const own = r.deadline || {};
  const date = own.date || (it && (it.due_date || it.effective_date)) || '';
  const text = own.text || (it && (it.due_note || it.deadline_label)) || '';
  if (!date && !text) return null;
  return { day: dayLabel(date), text };
}
const STATUS = { reported: 'по сообщениям СМИ', unconfirmed: 'не подтверждено', unclear: 'не подтверждено', expected: 'ожидается' };
const KIND_IMPACT = { risk: 'negative', chance: 'positive', mixed: 'mixed' };
const SRC_GROUPS = [['news', 'Новости'], ['web', 'Интернет'], ['bank', 'Аналитика Альфа-Банка'], ['user', 'Уточнения пользователя'], ['data', 'Данные о компании'], ['other', 'Другие материалы']];
const srcGroup = (id) => { const k = id.split(':')[0]; return k === 'feat' || k === 'data' ? 'data' : SRC_GROUPS.some(([g]) => g === k) ? k : 'other'; };
const cap = (s) => String(s || '').replace(/^./, (c) => c.toUpperCase());
const MONTHS_G = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
const ruDate = (t) => String(t || '').replace(/\((\d{4})-(\d{2})-(\d{2})\)/, (_, y, m, d) => `(${+d} ${MONTHS_G[+m - 1]} ${y})`);
const obj = (x) => (x && typeof x === 'object' ? x : { text: txt(x) });
const URG_ORDER = ['now', 'week', 'month', 'quarter'];
const urgRank = (u) => { const i = URG_ORDER.indexOf(u); return i < 0 ? URG_ORDER.length : i; };
const madeAt = (iso) => { const d = new Date(iso); return isNaN(d) ? '' : new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Moscow' }).format(d); };
const RULE_T = {
  refs_exist: 'Все ссылки ведут на найденные материалы', items_sourced: 'У рисков, возможностей и шагов есть источник',
  bank_attribution: 'Позиция банка взята только из материалов банка', bank_used: 'Найденная аналитика банка учтена',
  features: 'Учтены данные о компании', channels: 'Разобрано несколько путей влияния',
  numbers: 'Цифры сверены с источниками', not_retelling: 'Выводы, а не пересказ новости', has_action: 'Есть конкретный шаг',
  opportunity_conditions: 'У возможностей указаны условия реализации', user_clarifications_used: 'Учтены уточнения пользователя'
};
// Что не прошло проверку - по-человечески, без счётчика правил
const RULE_FAIL = {
  refs_exist: 'часть ссылок не удалось открыть', items_sourced: 'не у всех пунктов указан источник',
  bank_attribution: 'не все пункты позиции банка взяты из его материалов', bank_used: 'не вся найденная аналитика банка учтена',
  features: 'данные о компании учтены не полностью', channels: 'разобран только один путь влияния',
  numbers: 'для части цифр не нашли источник', not_retelling: 'часть выводов близка к пересказу новости', has_action: 'конкретного шага нет',
  opportunity_conditions: 'не для всех возможностей указаны условия реализации', user_clarifications_used: 'не все уточнения пользователя учтены в тексте'
};

function docHTML(r, checking = false) {
  SRC = r.sources || {};
  const w = r.what_happened || {}, bv = r.bank_view || {}, it = byId(insId);
  const rules = arr(r.rules);
  const [facts, pts] = [w.facts, bv.points].map((x) => arr(x).map(obj));
  const acts = arr(r.actions).map(obj).sort((a, b) => urgRank(a.urgency) - urgRank(b.urgency));
  const made = madeAt((r.meta || {}).created);
  const clars = arr(r.clarifications).map(obj);
  const streaming = r.streaming === true;
  const impact = impactOf(r, streaming ? null : it);
  const deadline = deadlineOf(r, streaming ? null : it);
  const ids = Object.keys(SRC), bankN = ids.filter((id) => srcGroup(id) === 'bank').length;
  const citedIds = ids.filter((id) => SRC[id] && SRC[id].cited !== false);
  const extraIds = ids.filter((id) => SRC[id] && SRC[id].cited === false);
  const lead = txt(r.why_it_matters), src = it && safeUrl(it.url);
  const quiet = !impact && !acts.length, bankEmpty = !bv.summary && !pts.length, failed = rules.filter((x) => !x.ok);
  const isChecking = checking || r.preliminary || r.readiness === 'checking';
  const disclaimer = r.disclaimer || 'Выводы сформированы AI Альфи на основе новостей и данных компании и не являются официальной позицией Альфа-Банка.';
  const sign = (im) => (SIGN[im] ? `<i class="b-sign ${SIGN[im][0]}" aria-hidden="true">${SIGN[im][1]}</i>` : '');
  const meta = (parts) => { const p = parts.filter(Boolean); return p.length ? `<span class="b-meta">${p.join(' · ')}</span>` : ''; };
  const list = (xs, f) => `<ul class="b-list">${xs.map((x) => `<li>${f(x)}</li>`).join('')}</ul>`;
  const row = (id, title, n, body, open = false) => (body ? `<details class="b-row" id="${id}"${open ? ' open' : ''}><summary><span>${title}</span>${n ? `<span class="b-row__n">${n}</span>` : ''}</summary><div class="b-row__in">${body}</div></details>` : '');
  const sec = (key, title, body) => `<section class="b-sec b-part" data-key="${key}">${title ? `<h4 class="b-h">${title}</h4>` : ''}${body}</section>`;

  const checkBox = isChecking ? `<div class="b-checking" role="status">
      <span class="f-spin" aria-hidden="true"></span>
      <span>${esc(r.stage_label || 'Независимая проверка источников и цифр…')}</span>
    </div>` : '';

  const cover = `<header class="b-cover b-part" data-key="cover">
      <p class="b-kind">${quiet && !streaming ? '' : sign(KIND_IMPACT[r.kind])}${streaming ? KIND[r.kind] || '' : quiet ? 'К сведению' : KIND[r.kind] || 'К сведению'}${made ? `<span class="b-kind__at"><span>Собран </span>${esc(made)}</span>` : ''}</p>
      <h3 class="b-title">${esc(cleanRefs(r.headline || (it && (it.headline || it.title)) || 'Разбор события'))}</h3>
      ${checkBox}
      <p class="b-disc" role="note"><b>Вывод AI Альфи:</b> ${esc(disclaimer)}</p>
      ${!streaming && (ids.length || src) ? `<p class="b-trust">
        ${ids.length ? `<button type="button" class="b-trust__i" data-open="b-src">${ids.length} ${plural(ids.length, 'источник', 'источника', 'источников')}${extraIds.length ? ` (включая ${extraIds.length} доп.)` : ''}</button>` : ''}
        ${src ? `<a class="b-trust__i" href="${esc(src)}" target="_blank" rel="noopener noreferrer">${it.source ? `Новость в ${esc(it.source)}` : 'Открыть новость'}<svg class="ic" aria-hidden="true"><use href="#i-arrow-ur"/></svg></a>` : ''}
      </p>` : ''}
      ${r.demo ? '<p class="b-demo">Демо-разбор: сервис анализа сейчас недоступен, поэтому текст собран по шаблону из данных ленты, профиля компании и аналитики банка.</p>' : ''}
    </header>`;

  // Главное: сколько это может стоить и до какого срока
  const impactCell = impact ? `<div class="b-key ${IMPACT_CLASS[impact.direction] || ''}">
      <p class="b-key__k">Влияние на компанию <span class="b-tag-ai">оценка AI</span></p>
      <p class="b-key__v">${esc(cleanRefs(impact.estimate))}</p>
      ${impact.basis ? `<p class="b-key__n">${esc(cleanRefs(impact.basis))}</p>` : ''}
    </div>` : '';
  const deadlineCell = deadline ? `<div class="b-key b-key--due${deadline.day && deadline.day.soon ? ' is-soon' : ''}">
      <p class="b-key__k">Дедлайн</p>
      <p class="b-key__v">${deadline.day ? `до ${esc(deadline.day.text)}${deadline.day.left ? ` <small>· ${esc(deadline.day.left)}</small>` : ''}` : esc(cap(cleanRefs(deadline.text)))}</p>
      ${deadline.day && deadline.text ? `<p class="b-key__n">${esc(cap(cleanRefs(deadline.text)))}</p>` : ''}
    </div>` : '';
  const keys = impactCell || deadlineCell
    ? `<section class="b-sec b-part" data-key="keys"><div class="b-keys${impactCell && deadlineCell ? ' is-two' : ''}">${impactCell}${deadlineCell}</div></section>`
    : '';

  // Сама новость подробно: что случилось, ключевые факты, когда, и почему это про вас
  const timing = w.timing ? brief(w.timing).replace(/^[А-ЯЁ](?=[а-яё])/, (c) => c.toLowerCase()) : '';
  const story = w.summary || facts.length || lead ? sec('what', 'Что случилось', `
      ${w.summary ? `<p class="b-text">${esc(cleanRefs(w.summary))}</p>` : ''}
      ${facts.length ? list(facts, (f) => `${esc(cleanRefs(f.text || ''))}${STATUS[f.status] ? meta([STATUS[f.status]]) : ''}`) : ''}
      ${timing ? `<p class="b-note">Сроки: ${esc(timing)}</p>` : ''}
      ${lead ? `<div class="b-why"><p class="b-why__k">Почему это касается вас</p><p class="b-text">${esc(tidy(lead))}</p></div>` : ''}`) : '';

  const act = streaming && !acts.some(a => a.text || a.title) ? '' : sec('actions', 'Что сделать <span class="b-tag-ai">Вывод AI</span>', acts.length
    ? `<ol class="b-acts">${acts.map((x) => `<li${x.offer && !streaming ? ' class="has-offer"' : ''}><p class="b-acts__when${x.urgency === 'now' ? ' is-now' : ''}">${esc(URG[x.urgency] || x.urgency || '')}</p><div><p class="b-acts__t">${esc(cleanRefs(x.title || x.text || ''))}</p>${x.title && x.text ? `<p class="b-acts__x">${esc(cleanRefs(x.text))}</p>` : ''}${meta([x.owner && esc(x.owner), x.product && !x.offer && `продукт банка: ${esc(x.product)}`])}</div>${streaming ? '' : offerButton(x.offer)}</li>`).join('')}</ol>`
    : '<p class="b-text b-text--muted">Срочных действий не нужно, достаточно следить за ситуацией</p>');

  const bank = bankEmpty && (quiet || streaming) ? '' : sec('bank', '', `<div class="b-bank">
      <h4 class="b-h"><svg class="ic" aria-hidden="true"><use href="#i-bank"/></svg>Позиция Альфа-Банка</h4>
      ${bv.summary ? `<p class="b-text">${esc(cleanRefs(bv.summary))}</p>` : ''}
      ${pts.length ? list(pts, (x) => `${esc(cleanRefs(x.text))}${x.support != null && x.support < 0.3 ? meta(['пересказ, дословной цитаты в отчёте банка нет']) : ''}`) : ''}
      ${!bv.summary && !pts.length ? '<p class="b-text b-text--muted">В аналитике банка по этой теме прямых материалов нет</p>' : ''}
      ${bv.summary || pts.length ? `<p class="b-bank__f">Официальная аналитика банка, отдельно от выводов AI Альфи${bankN ? ` · <button type="button" data-open="b-src">${bankN} ${plural(bankN, 'материал', 'материала', 'материалов')}</button>` : ''}</p>` : ''}
    </div>`);

  const cleanDataText = (s) => String(s || '')
    .replace(/,\s*нет в базе/gi, '')
    .replace(/:\s*нет в базе(?:,\s*нет в базе)*/gi, ':')
    .replace(/\s{2,}/g, ' ')
    .trim();

  const parseDataCard = (id, x) => {
    if (x.meta && Array.isArray(x.meta.kpis)) return x.meta;
    const raw = String(x.text || '');
    if (!id.startsWith('data:') && raw.length < 130) return null;
    const kpis = [];
    const sectors = [];
    const top = [];
    const pick = (rx, label) => { const m = raw.match(rx); if (m && m[1]) kpis.push({ label, value: m[1].trim() }); };
    pick(/Всего\s+(\d[\d\s]*)\s+контрагент/i, 'Контрагентов');
    pick(/оборот\s+([^,.;]+)/i, 'Оборот');
    pick(/Крупнейший\s+(\d+%)/i, 'Крупнейший');
    pick(/HHI\s+([\d.,]+)/i, 'HHI');
    pick(/внутри группы\s+([^,.;]+)/i, 'Внутри группы');
    pick(/клиенты банка\s+(\d+%)/i, 'Клиенты банка');
    pick(/ключевым собственником\s+(\d+%)/i, 'Ключ. собств.');
    pick(/Группа\s+([A-Za-z0-9_-]+)/i, 'Группа');
    pick(/(\d+)\s+компан/i, 'Компаний');
    pick(/суммарная выручка группы\s+([^,.;]+)/i, 'Выручка группы');
    pick(/Связанных физлиц[^:]*:\s*(\d+)/i, 'Связанных физлиц');
    const sm = raw.match(/Отрасли:\s*([^.]+)\./i);
    if (sm) {
      sm[1].split(',').forEach((part) => {
        const m = part.trim().match(/^(.+?)\s+(\d+%)$/);
        if (m && !/^нет в базе$/i.test(m[1])) sectors.push({ label: m[1].trim(), share: m[2] });
      });
    }
    const tm = raw.match(/(?:Крупнейшие(?: участники)?|Другие компании[^:]*):\s*(.+)$/i);
    if (tm && tm[1].trim() !== 'нет') {
      tm[1].split(';').forEach((entry) => {
        const clean = entry.trim();
        if (!clean) return;
        const m = clean.match(/^([A-Za-z0-9_]+(?:\s*\(клиент\))?)[:\s]+(.+)$/);
        if (!m) return;
        const uid = m[1].trim();
        let rest = m[2].replace(/\bнет в базе\b,?\s*/gi, '').replace(/^,\s*/, '').trim();
        const sh = rest.match(/\((\d+%)\)/);
        const amt = rest.match(/(\d[\d\s,.]*\s*(?:млрд|млн|тыс)?\s*₽)/i);
        const isClient = /клиент банка/i.test(rest);
        const isOwner = /ключевой собственник/i.test(rest);
        let sec = rest
          .replace(/(\d[\d\s,.]*\s*(?:млрд|млн|тыс)?\s*₽)/gi, '')
          .replace(/\(\d+%\)/g, '')
          .replace(/клиент банка|есть ключевой собственник|ключевой собственник/gi, '')
          .replace(/[(),]+/g, ' ')
          .replace(/\s{2,}/g, ' ')
          .trim();
        top.push({ uid, sector: sec, okved: '', amount: amt ? amt[1].trim() : '', share: sh ? sh[1] : '', client: isClient, key_owner: isOwner });
      });
    }
    if (!kpis.length && !sectors.length && !top.length) return null;
    const note = /отдельные юрлица/i.test(raw) ? 'отдельные юрлица' : /не смешивать/i.test(raw) ? 'суммарно по группе' : '';
    return { kind: id.replace('data:', ''), note, kpis, sectors, top };
  };

  const renderDataGroup = (xs, label, suffix) => {
    const compact = [];
    const rich = [];
    xs.forEach((id) => {
      const x = SRC[id];
      const card = parseDataCard(id, x);
      if (card) rich.push({ id, x, card });
      else compact.push({ id, x });
    });
    const compactHtml = compact.length ? `<div class="b-facts-grid">${compact.map(({ id, x }) =>
      `<button type="button" class="b-fchip" data-pop="${esc(id)}"><span class="b-fchip__k">${esc(ruDate(x.title || id))}</span><b class="b-fchip__v">${esc(tidy(cleanDataText(x.text || '')))}</b></button>`
    ).join('')}</div>` : '';
    const richHtml = rich.map(({ id, x, card }) => {
      const topLabel = card.kind === 'group' ? 'Участники группы' : card.kind === 'links' ? 'Связанные компании' : 'Крупнейшие контрагенты';
      const kpisHtml = card.kpis && card.kpis.length ? `<div class="b-dkpis">${card.kpis.map((k) =>
        `<div class="b-dkpi"><span>${esc(k.label)}</span><b>${esc(k.value)}</b></div>`
      ).join('')}</div>` : '';
      const secsHtml = card.sectors && card.sectors.length ? `<div class="b-dtags"><span class="b-dtags__k">Отрасли:</span>${card.sectors.map((s) =>
        `<span class="b-dtag">${esc(s.label)} <b>${esc(s.share)}</b></span>`
      ).join('')}</div>` : '';
      const topHtml = card.top && card.top.length ? `<details class="b-dtop"><summary>${topLabel} <span>${card.top.length}</span></summary><ul class="b-dtop__list">${card.top.map((t) => {
        const sub = [t.sector, t.okved ? `ОКВЭД ${t.okved}` : '', t.client ? 'клиент банка' : '', t.key_owner ? 'ключ. собств.' : ''].filter(Boolean).join(' · ');
        return `<li><span class="b-dtop__id"><code>${esc(t.uid)}</code>${sub ? `<small>${esc(sub)}</small>` : ''}</span><span class="b-dtop__val"><b>${esc(t.amount || '')}</b>${t.share ? `<em>${esc(t.share)}</em>` : ''}</span></li>`;
      }).join('')}</ul></details>` : '';
      return `<div class="b-dcard"><div class="b-dcard__h"><button type="button" class="b-dcard__t" data-pop="${esc(id)}">${esc(ruDate(x.title || id))}</button>${card.note ? `<span class="b-dcard__note">${esc(card.note)}</span>` : ''}</div>${kpisHtml}${secsHtml}${topHtml}</div>`;
    }).join('');
    return `<div class="b-srcg"><p class="b-sub">${label}${suffix}<span>${xs.length}</span></p>${compactHtml}${richHtml}</div>`;
  };

  const renderSrcGroup = (subset, suffix = '') => SRC_GROUPS.map(([g, label]) => {
    const xs = subset.filter((id) => srcGroup(id) === g);
    if (!xs.length) return '';
    if (g === 'data') return renderDataGroup(xs, label, suffix);
    return `<div class="b-srcg"><p class="b-sub">${label}${suffix}<span>${xs.length}</span></p><ul class="b-srcs">${xs.map((id) => { const x = SRC[id]; return `<li><button type="button" data-pop="${esc(id)}"><span>${esc(ruDate(x.title || id))}</span>${g === 'bank' && x.verified === false ? '<small>без дословной цитаты</small>' : g === 'user' && x.text ? `<small>${esc(tidy(x.text))}</small>` : ''}</button></li>`; }).join('')}</ul></div>`;
  }).join('');

  const sources = renderSrcGroup(citedIds) + (extraIds.length ? `<div class="b-srcextra"><p class="b-sub-ext">Дополнительные проверенные источники</p>${renderSrcGroup(extraIds)}</div>` : '');
  const rows = [
    row('b-src', 'Источники', ids.length, sources),
    row('b-checks', 'Проверка разбора', '', !isChecking && rules.length && (failed.length
      ? `<p class="b-text">Отмечено при автопроверке:</p><ul class="b-checks">${failed.map((x) => `<li class="is-no"><i aria-hidden="true">!</i><span>${cap(esc(RULE_FAIL[x.id] || RULE_T[x.id] || x.name))}</span></li>`).join('')}</ul>`
      : '<p class="b-text">Ссылки, цифры, условия и позиция банка сверены с источниками.</p>'))
  ].join('');

  // Уточнение свёрнуто: нужно редко, а разбор должен читаться сразу
  const clarifyBox = isChecking ? '' : `<details class="b-row b-part b-clar-row"${clars.length ? ' open' : ''}><summary><span>Уточнить контекст компании</span>${clars.length ? `<span class="b-row__n">${clars.length}</span>` : ''}</summary><form class="b-clar" data-clar-form>
      ${clars.length ? `<ul class="b-clar__list">${clars.map((c) => `<li>${esc(c.text)}</li>`).join('')}</ul>` : ''}
      <div class="b-clar__row">
        <input type="text" class="a-input" name="clar" maxlength="600" placeholder="Например: у нас 80% долга по фиксированной ставке или нет отгрузок через Новороссийск">
        <button class="btn btn--secondary" type="submit">Учесть и обновить</button>
      </div>
    </form></details>`;

  const details = !streaming && (rows || clarifyBox) ? sec('details', '', `<div class="b-rows">${rows}${clarifyBox}</div>`) : '';
  return `<article class="b-doc${streaming ? ' is-streaming' : ''}">${cover}${keys}${act}${bank}${story}${details}</article>`;
}
function showDoc(id, animate, fromDraft = false, overrideDoc = null) {
  clearTimeout(waitNoticeTimer);
  const R = S.runs[id];
  const doc = overrideDoc || R.result;
  const checking = !!overrideDoc || doc.preliminary || doc.readiness === 'checking';
  const html = docHTML(doc, checking);
  const current = fromDraft && insBody.querySelector('.b-doc');
  let anchor;
  let anchorY;
  if (current) {
    if (insBody.scrollTop > 0) {
      const bounds = insBody.getBoundingClientRect();
      const focused = document.activeElement;
      const focusBounds = focused?.getBoundingClientRect();
      const focusInView = current.contains(focused) && focusBounds.bottom > bounds.top && focusBounds.top < bounds.bottom;
      const visible = focusInView ? focused : document.elementFromPoint(bounds.left + bounds.width / 2, bounds.top + 6);
      if (current.contains(visible) && visible !== current) {
        anchor = visible;
        anchorY = anchor.getBoundingClientRect().top;
      }
    }
    const template = document.createElement('template');
    template.innerHTML = html;
    const next = template.content.firstElementChild;
    const lead = current.querySelector('.b-lead');
    const nextLead = next.querySelector('.b-lead');
    if (lead && nextLead) {
      if (!lead.hasAttribute('data-clamp')) nextLead.removeAttribute('data-clamp');
      else if (lead.nextElementSibling?.matches('.b-clamp')) nextLead.after(lead.nextElementSibling.cloneNode(true));
    }
    patchReport(current, next, { highlight: !doc.streaming && !current.classList.contains('is-streaming') });
    if (!rPop.hidden) hidePop();
  } else {
    hidePop();
    insBody.innerHTML = html;
    insBody.scrollTop = 0;
  }
  insFoot.hidden = checking;
  if (!checking) {
    afterDoc(id, (doc.meta || {}).created || '');
    paintFoot();
  }
  requestAnimationFrame(() => $$('[data-clamp]', insBody).forEach((p) => {
    const button = p.nextElementSibling?.matches('.b-clamp') && p.nextElementSibling;
    if (p.scrollHeight <= p.clientHeight + 4) {
      if (button) button.remove();
    } else if (!button) {
      const expand = document.createElement('button');
      expand.type = 'button';
      expand.className = 'b-clamp';
      expand.textContent = 'Читать полностью';
      expand.onclick = () => {
        p.removeAttribute('data-clamp');
        expand.remove();
      };
      p.after(expand);
    }
  }));
  if (animate && !reduce) $$('.b-part', insBody).forEach((s, i) => s.animate([{ opacity: 0, transform: 'translateY(10px)' }, { opacity: 1, transform: 'none' }], { duration: 360, delay: 40 + i * 60, easing: 'cubic-bezier(.2,.9,.3,1)', fill: 'backwards' }));
  // заголовок разбора переезжает в шапку, когда уходит за верхний край
  const title = $('#aInsTitle');
  const headline = cut(cleanRefs(doc.headline) || title.textContent, 140);
  if (title.textContent !== headline) title.textContent = headline;
  if (current) {
    if (anchor?.isConnected) insBody.scrollTop += anchor.getBoundingClientRect().top - anchorY;
    return; // Заголовок тот же DOM-узел, наблюдатель и состояние шапки остаются на месте.
  }
  if (spy) spy.disconnect();
  ins.classList.remove('is-scrolled');
  const h = insBody.querySelector('.b-title');
  if (h) { spy = new IntersectionObserver(([e]) => ins.classList.toggle('is-scrolled', !e.isIntersecting), { root: insBody }); spy.observe(h); }
}
/* --- Карточка источника рядом с кнопкой --- */
function showPop(btn, id) {
  const s = SRC[id]; if (!s) return;
  const k = id.split(':')[0], url = safeUrl(s.url);
  rPop.innerHTML = `<p class="r-pop__k is-${esc(k)}">${esc(KIND_T[k] || k)}${k === 'bank' && s.verified != null ? (s.verified ? ' · цитата сверена с отчётом' : ' · без дословной цитаты') : ''}${s.stale ? ' · материал устарел' : ''}</p>
    <p class="r-pop__t">${esc(s.title || id)}</p>
    ${s.quote ? `<q>${esc(cut(s.quote, 320))}</q>` : s.text ? `<p class="r-pop__x">${esc(cut(String(s.text).replace(/,\s*нет в базе/gi, '').replace(/:\s*нет в базе(?:,\s*нет в базе)*/gi, ':'), 320))}</p>` : ''}
    ${url ? `<p class="r-pop__f"><a class="btn btn--secondary" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${k === 'bank' ? 'Открыть отчёт' : 'Открыть'}<svg class="ic ic--sm"><use href="#i-ext"/></svg></a></p>` : ''}`;
  rPop.hidden = false;
  const r = btn.getBoundingClientRect(), d = ins.getBoundingClientRect(), pw = Math.min(380, d.width - 24);
  rPop.style.width = pw + 'px';
  const left = Math.max(12, Math.min(r.left - d.left, d.width - pw - 12));
  const below = r.bottom - d.top + 8, ph = rPop.offsetHeight;
  rPop.style.left = left + 'px';
  rPop.style.top = (below + ph > d.height - 12 ? Math.max(12, r.top - d.top - ph - 8) : below) + 'px';
  if (!reduce) rPop.animate([{ opacity: 0, transform: 'translateY(4px) scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 160, easing: 'cubic-bezier(.2,.9,.3,1)' });
  rPop.dataset.for = id;
  popBtn = btn;
  rPop.focus({ preventScroll: true });
}
function hidePop() {
  if (rPop.hidden) return;
  const back = rPop.contains(document.activeElement) && popBtn;
  rPop.hidden = true; rPop.dataset.for = '';
  if (back && back.isConnected) back.focus({ preventScroll: true });
}

/* --- Запуск и показ --- */
function paintRun(id) {
  if (insId !== id || !ins.open) return;
  beforeRepaint(id);
  const R = S.runs[id]; if (!R) return;
  if (R.result) {
    if (insBody.dataset.view !== 'doc:' + id) {
      const wasRun = insBody.dataset.view === 'run:' + id;
      const wasDraft = ['draft:', 'stream:'].some(prefix => insBody.dataset.view === prefix + id);
      insBody.dataset.view = 'doc:' + id;
      showDoc(id, !wasDraft, wasDraft);
      if (wasRun || wasDraft) toast('Разбор готов');
    }
    return;
  }
  if (R.draft && !R.error && !R.held) {
    if (insBody.dataset.view !== 'draft:' + id) {
      const wasStreaming = insBody.dataset.view === 'stream:' + id;
      insBody.dataset.view = 'draft:' + id;
      showDoc(id, !wasStreaming, wasStreaming, R.draft);
    }
    return;
  }
  if (R.partial && !R.error && !R.held) {
    const continuing = insBody.dataset.view === 'stream:' + id;
    insBody.dataset.view = 'stream:' + id;
    showDoc(id, false, continuing, R.partial);
    return;
  }
  if (insBody.dataset.view !== 'run:' + id) { insBody.dataset.view = 'run:' + id; insFoot.hidden = true; runSkeleton(id); }
  runUpdate(id);
}
function bankRefsOf(doc, previousRefs) {
  const view = doc.bank_view;
  if (!view || view.coverage === 'none') return [];
  const summary = txt(view.summary).trim();
  const sources = doc.sources || {};
  const candidates = [];
  for (const point of [...arr(view.points), view]) {
    if (!Array.isArray(point?.sources)) continue;
    for (const id of point.sources) candidates.push({ id, note: summary || txt(point.text).trim() });
  }
  // Старые разборы могли привязать источники только к summary через общий флаг cited.
  if (!candidates.length && summary) {
    for (const [id, source] of Object.entries(sources)) {
      if (source?.cited === true) candidates.push({ id, note: summary });
    }
  }
  for (const { id, note } of candidates) {
    if (!note || typeof id !== 'string' || !id.startsWith('bank:')) continue;
    const source = sources[id];
    if (!source || source.stale || source.cited === false) continue;
    const previous = previousRefs?.find(ref => ref.id === id);
    return [{
      id,
      doc_id: source.doc_id || previous?.doc_id,
      doc_title: source.doc_title || previous?.doc_title || source.title,
      page: source.page,
      url: source.url,
      date: source.doc_date,
      quote: source.quote,
      verified: source.verified,
      text: source.text,
      note: previous?.note || note
    }];
  }
  return [];
}

function syncCard(id, doc) {
  const it = byId(id);
  if (!it || !doc) return;
  it.bank_refs = bankRefsOf(doc, it.bank_refs);
  it.has_insight = true;
  it.insight_readiness = doc.readiness || 'ready';
  if (doc.impact?.estimate) it.impact = doc.impact.estimate;
  if (['risk', 'chance', 'mixed'].includes(doc.kind)) it.kind = doc.kind;
  if (doc.deadline?.date) {
    it.due_date = doc.deadline.date;
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    it.due_days = Math.round((new Date(it.due_date + 'T00:00:00') - today) / DAY_MS);
    it.due_source = 'ai';
  }
  if (doc.deadline?.text) it.due_note = doc.deadline.text;
  renderFeed(true);
}

function startRun(id, force) {
  const R = S.runs[id] = { steps: [], draft: null, result: null, error: '', held: false, done: false, t0: Date.now() };
  const h = API.stream(`/api/insight/${encodeURIComponent(id)}/stream${force ? '?force=true' : ''}`, { onEvent: (type, ev) => {
    if (S.runs[id] !== R || type === 'start' || type === 'end') return;
    if (type === 'partial') {
      if (!R.draft && !R.result && ev.data?.result) {
        R.partial = ev.data.result;
        paintRun(id);
      }
      return;
    }
    if (['draft', 'final', 'failure', 'error'].includes(type)) R.partial = null;
    if (type === 'draft') { const d = ev.data || {}; if (d.result && !R.result) R.draft = d.result; }
    else if (type === 'final') { const d = ev.data || {}; if (d.result) { R.result = d.result; R.draft = null; syncCard(id, d.result); } else R.held = true; }
    else if (type === 'error' || type === 'failure') R.error = (ev.data && ev.data.message) || ev.title;
    R.steps.push(ev);
    paintRun(id);
  } });
  h.done.catch((e) => { R.error = R.error || e.message; }).finally(() => {
    R.done = true;
    if (S.runs[id] !== R) return;
    paintRun(id);
  });
}
// Разбор открыт из сводки: в шапке кнопка «← Сводка», переход обратно делает digest.js
let backTo = null;

const backButton = $('#aInsBack');

function paintBack() {
  backButton.hidden = !backTo?.id;
  if (!backTo?.id) return;
  backButton.dataset.digBack = backTo.id;
  backButton.querySelector('span').textContent = backTo.label || 'Сводка';
  backButton.setAttribute('aria-label', `Вернуться: ${backTo.label || 'сводка'}`);
}

function kickerHTML() {
  return `Разбор для компании${S.me ? `<span> · ${esc(S.me.role_label)}</span>` : ''}`;
}

async function openInsight(id, force, back) {
  const gen = S.sessionGen;
  const it = byId(id);
  if (id !== insId) backTo = back || null;
  insId = id; insBody.dataset.view = '';
  $('#aInsTitle').textContent = it ? cut(it.headline || it.title, 120) : 'Разбор для компании';
  $('#aInsKicker').innerHTML = kickerHTML();
  paintBack();
  insFoot.hidden = true; hidePop();
  ins.classList.remove('is-scrolled'); if (spy) spy.disconnect();
  if (!ins.open) modal(ins);
  const R = S.runs[id];
  if (!force && R && (!R.done || R.result)) { paintRun(id); return; }
  if (!force) {
    insBody.innerHTML = '<p class="tr-lead r-wait"><span class="f-spin" aria-hidden="true"></span>Открываем разбор…</p>';
    try {
      const c = await API.get(`/api/insight/${encodeURIComponent(id)}`);
      if (gen !== S.sessionGen || insId !== id || !ins.open) return;
      S.runs[id] = { steps: [], result: c, done: true };
      syncCard(id, c);
      paintRun(id); return;
    } catch (e) {
      if (gen !== S.sessionGen || insId !== id || !ins.open) return;
      if (e.status !== 404) { insBody.innerHTML = `<p class="c-err">${esc(e.message)}</p>`; return; }
    }
  }
  startRun(id, force);
  paintRun(id);
}
ins.addEventListener('close', () => {
  onInsightClose();
  clearTimeout(waitNoticeTimer);
  hidePop();
  if (spy) spy.disconnect();
});
ins.addEventListener('cancel', (e) => { if (!rPop.hidden) { e.preventDefault(); hidePop(); } });
insBody.addEventListener('scroll', hidePop, { passive: true });
ins.addEventListener('submit', async (e) => {
  const form = e.target.closest('[data-clar-form]');
  if (!form || !insId) return;
  e.preventDefault();
  const input = form.querySelector('input[name="clar"]'), btn = form.querySelector('button[type="submit"]');
  const text = (input && input.value || '').trim();
  if (text.length < 5) { toast('Напишите уточнение хотя бы из 5 символов'); return; }
  const gen = S.sessionGen, id = insId;
  if (btn) btn.disabled = true;
  try {
    await API.post(`/api/insight/${encodeURIComponent(id)}/clarify`, { text });
    if (gen !== S.sessionGen) return;
    toast('Уточнение сохранено, обновляем разбор');
    openInsight(id, true);
  } catch (err) {
    if (gen === S.sessionGen) toast(err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
});
ins.addEventListener('click', async (e) => {
  let t;
  if ((t = e.target.closest('[data-pop]'))) { if (rPop.dataset.for === t.dataset.pop) hidePop(); else showPop(t, t.dataset.pop); return; }
  if (!e.target.closest('#rPop')) hidePop();
  if ((t = e.target.closest('[data-open]'))) {
    const d = insBody.querySelector('#' + CSS.escape(t.dataset.open));
    if (d) { d.open = true; insBody.scrollTo({ top: d.getBoundingClientRect().top - insBody.getBoundingClientRect().top + insBody.scrollTop - 12, behavior: reduce ? 'auto' : 'smooth' }); const sm = d.querySelector('summary'); if (sm) sm.focus({ preventScroll: true }); }
    return;
  }
  if (e.target.closest('[data-ins-redo]')) { openInsight(insId, true); return; }
});
// «Вернуть исходный»: тот же разбор без сохранённых правок
document.addEventListener('alfi:insight-repaint', (e) => {
  const id = e.detail && e.detail.id;
  if (!ins.open || id !== insId || !S.runs[id]?.result) return;
  showDoc(id, false);
});
document.addEventListener('alfi:open-insight', (e) => {
  if (e.detail && e.detail.id) openInsight(e.detail.id, !!e.detail.force, e.detail.back);
});

// Окно забирает другой документ (сводка): идущие разборы больше не рисуют в нём
function yieldInsight() {
  insId = null;
  backTo = null;
  paintBack();
  insBody.dataset.view = '';
  clearTimeout(waitNoticeTimer);
  hidePop();
  spy?.disconnect();
  ins.classList.remove('is-scrolled');
}

function resetInsight() {
  resetSide();
  clearTimeout(waitNoticeTimer);
  insId = null;
  backTo = null;
  paintBack();
  spy?.disconnect();
  SRC = {};
  hidePop();
  rPop.replaceChildren();
  insBody.replaceChildren();
  insBody.dataset.view = '';
  insFoot.replaceChildren();
  insFoot.hidden = true;
  $('#aInsTitle').textContent = '';
  $('#aInsKicker').textContent = '';
}

export { openInsight, CRIT_T, resetInsight, basis, yieldInsight, dayLabel };
