import { $, esc, $$, hello, plural } from './ui.js';
import { ALFI, mount } from './people.js';
import { S, isRead, inTab } from './state.js';
import { calHTML, bindCalendar, afterHeroRender, resetCalendar } from './deadlines.js';

/* ---------- Сводка над лентой ----------
   Сколько рисков и возможностей, календарь сроков и сферы бизнеса, которые задеты.
   «Как работает» открывает знакомство с Альфи и гид по интерфейсу (tour.js) и не трогает сводку. */
const heroEl = $('#aHero');
bindCalendar(heroEl);
// Сферы бизнеса по всем непрочитанным событиям: сколько во вред, сколько на пользу
function areaStats(list) {
  const m = new Map();
  for (const it of list) for (const a of it.areas || []) {
    if (!a.id || !a.label) continue;
    const x = m.get(a.id) || { id: a.id, label: a.label, neg: 0, pos: 0, mix: 0, n: 0 };
    x[a.impact === 'positive' ? 'pos' : a.impact === 'mixed' ? 'mix' : 'neg']++; x.n++;
    m.set(a.id, x);
  }
  return [...m.values()].sort((a, b) => b.n - a.n || b.neg - a.neg).slice(0, 5);
}

function briefHTML() {
  const list = S.items.filter((it) => !S.gone.has(it.id) && !isRead(it));
  const risk = list.filter((it) => inTab(it, 'risk')).length, chance = list.filter((it) => inTab(it, 'chance')).length;
  const fresh = list.filter((it) => it.published && Date.now() - new Date(it.published) < 864e5).length;
  const areas = areaStats(list), max = Math.max(1, ...areas.map((a) => a.n));
  // В календарь не кладём то, что модель пометила как не касающееся компании: срока действия у него нет
  const calList = list.filter((it) => it.relevant !== false);
  return `
    <div class="a-hero__in a-hero__in--brief">
      <header class="a-brief__head">
        <h2 class="a-hero__title a-hero__title--s" id="aHeroTitle">${esc(hello())}</h2>
        <p class="a-hero__lead">${list.length ? `Касаются компании: <b class="is-risk">${risk} ${plural(risk, 'риск', 'риска', 'рисков')}</b> и <b class="is-chance">${chance} ${plural(chance, 'возможность', 'возможности', 'возможностей')}</b>${fresh ? `, из них ${fresh} за сутки` : ''}` : 'Всё прочитано. Новые события появятся здесь'}</p>
        <button class="a-brief__team" type="button" data-how aria-label="Как работает Альфи">
          <span class="a-brief__avas"><span class="a-brief__ava" data-hava="alfi"></span></span>
          <span>Как работает</span>
        </button>
      </header>
      ${list.length ? `<div class="hb">
        ${calHTML(calList)}
        ${areas.length ? `<div class="hb-areas">
          <p class="hb-areas__h">Где это бьёт по бизнесу<span><b class="is-neg">↓</b> во вред <b class="is-pos">↑</b> на пользу <b class="is-mix">±</b> двояко</span></p>
          <ul>${areas.map((a) => `<li><button type="button" data-area="${esc(a.id)}" data-area-label="${esc(a.label)}" aria-pressed="${S.area === a.id}">
            <span class="hb-a__l">${esc(a.label)}</span>
            <span class="hb-a__bar" aria-hidden="true"><i class="is-neg" style="width:${a.neg / max * 100}%"></i><i class="is-mix" style="width:${a.mix / max * 100}%"></i><i class="is-pos" style="width:${a.pos / max * 100}%"></i></span>
            <span class="hb-a__n">${a.neg ? `<b class="is-neg" title="во вред">↓${a.neg}</b>` : ''}${a.pos ? `<b class="is-pos" title="на пользу">↑${a.pos}</b>` : ''}${a.mix ? `<b class="is-mix" title="и плюс, и минус">±${a.mix}</b>` : ''}</span>
          </button></li>`).join('')}</ul>
        </div>` : ''}
      </div>` : ''}
    </div>`;
}
function renderHero() {
  if (!S.feed || !S.me) { heroEl.innerHTML = ''; return; }
  // При фоновом обновлении не мигаем: перерисовываем, только если что-то поменялось
  const sig = S.items.map((it) => it.id + it.kind + it.urgency + (it.relevant === false ? '0' : '1') + (isRead(it) ? 'r' : '') + (it.due_date || it.effective_date || '') + (it.areas || []).map((a) => a.id).join('')).join() + '|' + S.gone.size + '|' + S.area + '|' + S.dueFrom + S.dueTo;
  if (sig === S.heroSig) return;
  S.heroSig = sig;
  heroEl.dataset.mode = 'brief';
  heroEl.innerHTML = briefHTML();
  $$('[data-hava]', heroEl).forEach((el) => mount(el, ALFI.kind, 96));
  afterHeroRender();
}

function resetSummary() {
  resetCalendar();
  heroEl.replaceChildren();
  heroEl.dataset.mode = '';
}

export { renderHero, resetSummary };
