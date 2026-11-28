import { $, $$, esc, cut, modal, toast } from './ui.js';
import { S } from './state.js';
import { API } from './api.js';

const markup = `<dialog class="x-modal x-login" id="aLogin" aria-labelledby="aLoginTitle" tabindex="-1" autofocus>
    <form class="x-modal__in" id="aLoginForm" autocomplete="off">
      <header class="x-modal__head">
        <div>
          <p class="x-sheet__kicker">Демо</p>
          <h2 class="x-modal__title" id="aLoginTitle">Кем войти</h2>
          <p class="x-modal__sub">Выберите компанию и роль, чтобы увидеть, как меняется лента. В интернет-банке они определяются при входе.</p>
        </div>
        <button class="icon-btn" type="button" data-close aria-label="Закрыть"><svg class="ic"><use href="#i-close"/></svg></button>
      </header>
      <div class="x-seg" role="tablist" aria-label="Источник компании">
        <button type="button" role="tab" class="x-seg__b" data-src="case" aria-controls="aLoginCase" aria-selected="true">Компания из списка</button>
        <button type="button" role="tab" class="x-seg__b" data-src="own" aria-controls="aLoginOwn" tabindex="-1" aria-selected="false">Описать свой бизнес</button>
      </div>
      <div class="x-pane" id="aLoginCase" role="tabpanel" data-pane="case">
        <label class="visually-hidden" for="aLoginQ">Поиск компании</label>
        <input class="a-input" id="aLoginQ" placeholder="Отрасль, регион или код ОКВЭД">
        <div class="x-comps" id="aLoginList" role="radiogroup" aria-label="Компании"></div>
      </div>
      <div class="x-pane" id="aLoginOwn" role="tabpanel" data-pane="own" hidden>
        <label class="a-field" for="aLoginText">Опишите компанию</label>
        <textarea class="a-input x-ta" id="aLoginText" maxlength="1200" rows="4" placeholder="Чем занимается, выручка, регион, кредиты и другие продукты банка, страны ВЭД"></textarea>
        <p class="x-hint">Шаблоны</p>
        <div class="x-tpls" id="aLoginTpls"></div>
        <p class="x-hint">Из описания соберётся карточка компании. Платежей и группы в ней не будет, Альфи пометит это как неполные данные.</p>
      </div>
      <div id="aTokenPane" hidden>
        <label class="a-field" for="aToken">Токен доступа</label>
        <input id="aToken" class="a-input" type="password" autocomplete="off" spellcheck="false">
      </div>
      <span class="a-field" id="aRoleLabel">Роль</span>
      <div class="x-roles" id="aLoginRoles" role="radiogroup" aria-label="Роль"></div>
      <p class="a-err" id="aLoginErr" aria-live="polite"></p>
      <footer class="x-modal__foot">
        <button class="btn btn--primary" type="submit" id="aLoginGo">Войти</button>
      </footer>
    </form>
  </dialog>`;

export function createLoginPicker({ loginDemo, exchangeToken, afterLogin = () => {} }) {
  document.body.insertAdjacentHTML('beforeend', markup);
  const login = $('#aLogin');
  const L = { src: 'case', uid: '', role: 'cfo', tpl: null, qT: 0 };
  const compCard = (c) => `<label class="x-comp">
      <input class="visually-hidden" type="radio" name="lc" value="${esc(c.uid)}"${c.uid === L.uid ? ' checked' : ''}>
      <span class="x-comp__t">${esc(String(c.title).replace(/-На-/g, '-на-'))}</span>
      <span class="x-comp__m">${esc(c.sector_label)} · ${esc(c.revenue_label)}${c.region ? ` · ${esc(c.region)}` : ''}</span>
      <span class="x-comp__tags">${c.fts ? '<span>ВЭД</span>' : ''}${c.credit ? '<span>Кредиты</span>' : ''}</span>
    </label>`;
  // Список компаний прокручивается: снизу затухание, пока не долистали до конца
  const compsEl = $('#aLoginList');
  const compsFade = () => compsEl.classList.toggle('is-more', compsEl.scrollHeight - compsEl.scrollTop - compsEl.clientHeight > 4);
  compsEl.addEventListener('scroll', compsFade, { passive: true });
  function paintRoles() {
    const roles = (S.meta && S.meta.roles) || {};
    $('#aLoginRoles').innerHTML = Object.entries(roles).map(([k, v]) => `<label class="x-role" title="${esc(v.focus)}"><input class="visually-hidden" type="radio" name="lr" value="${esc(k)}"${k === L.role ? ' checked' : ''}><b>${esc(v.label)}</b><span>${esc(v.focus)}</span></label>`).join('');
  }
  function setSrc(src) {
    L.src = src;
    const demo = S.meta?.demo === true;
    $('.x-seg', login).hidden = !demo;
    $('#aLoginRoles').hidden = !demo;
    $('#aRoleLabel').hidden = !demo;
    $('#aTokenPane').hidden = demo;
    $('.x-sheet__kicker', login).textContent = demo ? 'Демо' : 'Альфа-Бизнес';
    $('.x-modal__sub', login).textContent = demo ? 'Выберите компанию и роль, чтобы увидеть, как меняется лента.' : 'Введите токен, выданный для вашей компании и роли.';
    $$('.x-seg__b', login).forEach((b) => { b.setAttribute('aria-selected', String(b.dataset.src === src)); b.tabIndex = b.dataset.src === src ? 0 : -1; });
    $$('.x-pane', login).forEach((p) => { p.hidden = !demo || p.dataset.pane !== src; });
    $('#aLoginGo').textContent = src === 'own' ? 'Создать и войти' : 'Войти';
  }
  async function openLogin(src) {
    L.uid = S.me ? S.me.uid : (API.session && API.session.uid) || '';
    L.role = S.me ? S.me.role : (API.session && API.session.role) || 'cfo';
    $('#aLoginErr').textContent = '';
    if (!login.open) modal(login);
    setSrc(src || 'case');
    if (S.meta?.demo !== true) return;
    const gen = S.sessionGen;
    paintRoles();
    if (!S.tpls) {
      $('#aLoginList').innerHTML = '<p class="tr-lead"><span class="f-spin" aria-hidden="true"></span>Загружаем компании…</p>';
      try { S.tpls = await API.get('/api/demo/templates'); } catch (e) { if (gen !== S.sessionGen) return; $('#aLoginList').innerHTML = `<p class="c-err">${esc(e.message)}</p>`; return; }
    }
    const choices = [...S.tpls.companies];
    if (S.me && !choices.some(company => company.uid === S.me.uid)) {
      choices.unshift({ ...S.me.company, uid: S.me.uid });
    }
    $('#aLoginQ').value = '';
    $('#aLoginList').innerHTML = choices.map(compCard).join('');
    compsFade();
    $('#aLoginTpls').innerHTML = (S.tpls.texts || []).map((t, i) => `<button type="button" class="x-tpl" data-tpl="${i}">${esc(cut(t, 70))}</button>`).join('');
  }
  $('#aLoginQ').addEventListener('input', (e) => {
    clearTimeout(L.qT);
    L.search?.abort();
    if (!S.meta?.demo) return;
    const gen = S.sessionGen;
    const search = L.search = new AbortController();
    const q = e.target.value.trim();
    L.qT = setTimeout(async () => {
      if (!q) { $('#aLoginList').innerHTML = (S.tpls ? S.tpls.companies : []).map(compCard).join(''); return; }
      try {
        const r = await API.get('/api/demo/companies?q=' + encodeURIComponent(q), { signal: search.signal });
        if (gen !== S.sessionGen || search.signal.aborted) return;
        $('#aLoginList').innerHTML = r.items.length ? r.items.map(compCard).join('') : '<p class="i-small">Ничего не нашлось. Попробуйте отрасль, регион или код ОКВЭД, например 46.21</p>';
        compsFade();
      } catch (err) { if (gen !== S.sessionGen || search.signal.aborted) return; $('#aLoginList').innerHTML = `<p class="c-err">${esc(err.message)}</p>`; }
    }, 250);
  });
  login.addEventListener('change', (e) => {
    if (e.target.name === 'lc') L.uid = e.target.value;
    if (e.target.name === 'lr') L.role = e.target.value;
  });
  login.addEventListener('click', (e) => {
    const s = e.target.closest('.x-seg__b'); if (s) { setSrc(s.dataset.src); return; }
    const t = e.target.closest('[data-tpl]'); if (t) { $('#aLoginText').value = S.tpls.texts[+t.dataset.tpl]; $('#aLoginText').focus(); }
  });
  $('#aLoginForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const err = $('#aLoginErr'), go = $('#aLoginGo');
    err.textContent = '';
    go.disabled = true;
    try {
      if (S.meta?.demo !== true) {
        const token = $('#aToken').value.trim();
        if (!token) throw new Error('Введите токен');
        $('#aToken').value = '';
        await exchangeToken(token);
        return;
      }
      let uid = L.uid;
      if (L.src === 'own') {
        const text = $('#aLoginText').value.trim();
        if (text.length < 15) throw new Error('Опишите бизнес хотя бы одним предложением: отрасль, выручка, регион');
        go.textContent = 'Создаём карточку компании…';
        const c = await API.post('/api/demo/company', { description: text });
        uid = c.uid;
        toast(`Карточка компании создана: ${c.sector_label}, ${c.revenue_label}`);
      }
      if (!uid) throw new Error('Выберите компанию');
      await loginDemo(uid, L.role);
      if (S.me) afterLogin();
    } catch (x) { err.textContent = x.message; }
    finally { go.disabled = false; setSrc(L.src); }
  });

  function resetPicker() {
    L.search?.abort();
    clearTimeout(L.qT);
    Object.assign(L, { uid: '', role: 'cfo', src: 'case' });
  }

  return { login, openLogin, resetPicker };
}
