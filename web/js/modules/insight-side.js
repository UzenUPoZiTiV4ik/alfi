import { $, $$, esc, cut, reduce, toast, modal } from './ui.js';
import { S, byId } from './state.js';
import { API } from './api.js';
import { ALFI, mount } from './people.js';
import { openChat, hostChat, releaseChat, setEditor, attachNews, attachDigest, attachQuote } from './chat.js';

/* ---------- Окно разбора: чат сбоку, правка текста, выделение, «Поделиться» ----------
   «Задать вопрос»: окно расширяется, разбор уезжает влево, справа чат с Альфи.
   «Редактировать»: документ становится редактируемым, справа тот же Альфи правит текст по просьбе.
   Выделили текст: над ним кнопка «Спросить Альфи», фрагмент прикрепляется к сообщению.
   «Поделиться»: PDF через печать браузера или демо-отправка руководителю и сотруднику.
   То же окно показывает сводку за день или неделю (docKind = 'digest'): чат, правка и PDF работают так же. */
const ins = $('#aIns');
const insBody = $('#aInsBody');
const insFoot = $('#aInsFoot');
const side = $('#aInsSide');
const selAsk = $('#rSelAsk');
const shareMenu = $('#rShareMenu');
const sendDialog = $('#aSend');

// id новости для разбора или id сводки, смотря что открыто
let newsId = null;
let docKind = 'news';
let docVersion = '';
let mode = '';
let editSnapshot = '';
let sideTimer = 0;

const SIDE_MS = 420;
const agentOfNews = () => ALFI;
const currentDoc = () => insBody.querySelector('.b-doc');
// Правка идёт, пока на окне класс is-editing: так повторное закрытие панели не сохраняет текст второй раз
const isEditing = () => ins.classList.contains('is-editing');
const isDigest = () => docKind === 'digest';
// Контекст чата: у разбора это id новости, у сводки 'dg:' + id, чтобы переписки не смешивались
const docCtx = () => (isDigest() ? 'dg:' + newsId : newsId);

const DOC_T = {
  news: { name: 'Разбор', fallback: 'Разбор события', print: 'Разбор для компании', ask: 'Спросить Альфи про этот разбор', redo: 'Обновить разбор' },
  digest: { name: 'Сводка', fallback: 'Сводка новостей', print: 'Сводка для компании', ask: 'Спросить Альфи про эту сводку', redo: 'Собрать сводку заново' }
};
const docT = () => DOC_T[docKind];

/* --- Сохранённые правки: на устройстве, для компании, роли и версии документа --- */
const editKey = (id) => `alfi:edit:${S.me ? S.me.uid + ':' + S.me.role : ''}:${isDigest() ? 'dg:' : ''}${id}`;

function readEdit(id) {
  try {
    return JSON.parse(localStorage.getItem(editKey(id)) || 'null');
  } catch (_) {
    return null;
  }
}

function writeEdit(id, html) {
  try {
    localStorage.setItem(editKey(id), JSON.stringify({ version: docVersion, html, at: new Date().toISOString() }));
  } catch (_) {
    toast('Не хватило места на устройстве, правки не сохранились');
  }
}

function dropEdit(id) {
  try {
    localStorage.removeItem(editKey(id));
  } catch (_) { /* хранилище может быть отключено */ }
}

// Документ правят руками, поэтому перед сохранением выкидываем всё, кроме разметки текста
const UNSAFE = 'script, style, iframe, object, embed, img, video, audio, form, input, textarea, link, meta';
function cleanDocHTML(doc) {
  const clone = doc.cloneNode(true);
  clone.removeAttribute('contenteditable');
  for (const el of clone.querySelectorAll(UNSAFE)) el.remove();
  for (const el of [clone, ...clone.querySelectorAll('*')]) {
    for (const name of el.getAttributeNames()) {
      const value = el.getAttribute(name) || '';
      const isHandler = name.startsWith('on');
      const isScriptUrl = /^(href|src|xlink:href)$/.test(name) && /^\s*javascript:/i.test(value);
      if (isHandler || isScriptUrl || name === 'contenteditable' || name === 'style') el.removeAttribute(name);
    }
  }
  return clone.innerHTML;
}

function editedNote() {
  return '<p class="b-edited" data-edited><svg class="ic" aria-hidden="true"><use href="#i-pen"/></svg><span>Текст изменён вами</span><button type="button" data-edit-reset>Вернуть исходный</button></p>';
}

// Вызывается после каждой отрисовки готового разбора или сводки: подставляем сохранённые правки этой версии
function afterDoc(id, version, kind = 'news') {
  const changedNews = id !== newsId || kind !== docKind;
  newsId = id;
  docKind = kind;
  docVersion = version || '';
  if (changedNews) closeSide(true);
  const doc = currentDoc();
  if (!doc) return;
  const saved = readEdit(id);
  if (!saved || saved.version !== docVersion) return;
  doc.innerHTML = saved.html;
  if (kind === 'news') {
    for (const hidden of doc.querySelectorAll('#b-checks, .b-clar-row')) hidden.remove();
  }
  if (!insBody.querySelector('[data-edited]')) doc.insertAdjacentHTML('afterbegin', editedNote());
}

/* --- Боковая панель: чат с Альфи всегда справа --- */
function paintSide() {
  ins.classList.toggle('is-side', !!mode);
  ins.classList.toggle('is-edit', mode === 'edit');
  const askButton = insFoot.querySelector('[data-ins-chat]');
  if (askButton) askButton.setAttribute('aria-pressed', String(mode === 'chat'));
}

function openSide(next, { attach = true } = {}) {
  if (!newsId || !S.me) return;
  clearTimeout(sideTimer);
  hideSelAsk();
  hideShare();
  const switching = mode && mode !== next;
  mode = next;
  setEditor(next === 'edit' ? { id: docCtx(), run: runEdit } : null);
  if (!side.contains($('#aChatPanel'))) hostChat(side);
  const agent = agentOfNews();
  openChat(agent, docCtx());
  if (next === 'chat' && attach) {
    if (isDigest()) attachDigest(newsId, headline());
    else attachNews(newsId, 'Разбор');
  }
  if (switching && !reduce) side.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: 'ease-out' });
  paintSide();
  paintFoot();
}

function closeSide(instant = false) {
  if (!mode) return;
  if (isEditing()) finishEdit(true);
  mode = '';
  paintSide();
  paintFoot();
  hideSelAsk();
  clearTimeout(sideTimer);
  // Панель чата возвращается в своё окно, когда боковая колонка уже сложилась
  if (instant || reduce) releaseChat();
  else sideTimer = setTimeout(() => { if (!mode) releaseChat(); }, SIDE_MS);
}

/* --- Редактирование --- */
function startEdit() {
  const doc = currentDoc();
  if (!doc) return;
  insBody.querySelector('[data-edited]')?.remove();
  editSnapshot = doc.innerHTML;
  doc.contentEditable = 'true';
  doc.spellcheck = true;
  ins.classList.add('is-editing');
  openSide('edit');
  const title = doc.querySelector('.b-title');
  if (title) {
    title.scrollIntoView({ block: 'nearest' });
    doc.focus({ preventScroll: true });
  }
}

function finishEdit(save) {
  const doc = currentDoc();
  ins.classList.remove('is-editing');
  if (!doc) return;
  doc.removeAttribute('contenteditable');
  if (!save) {
    doc.innerHTML = editSnapshot;
  } else if (doc.innerHTML !== editSnapshot) {
    writeEdit(newsId, cleanDocHTML(doc));
    toast('Правки сохранены на этом устройстве');
  }
  const hasEdit = readEdit(newsId)?.version === docVersion;
  if (hasEdit && !insBody.querySelector('[data-edited]')) doc.insertAdjacentHTML('afterbegin', editedNote());
  editSnapshot = '';
}

function stopEdit(save) {
  finishEdit(save);
  closeSide();
}

// Вставка и перетаскивание только простым текстом: чужая разметка в документ не попадает
insBody.addEventListener('paste', (event) => {
  if (!isEditing()) return;
  event.preventDefault();
  const text = event.clipboardData?.getData('text/plain') || '';
  document.execCommand('insertText', false, text);
});
insBody.addEventListener('drop', (event) => {
  if (isEditing()) event.preventDefault();
});

const SECTION_T = {
  cover: 'Заголовок',
  keys: 'Влияние на компанию и дедлайн',
  actions: 'Что сделать',
  bank: 'Позиция Альфа-Банка',
  what: 'Что случилось',
  themes: 'Главные темы',
  items: 'События за период',
  watch: 'Что отслеживать'
};

function sectionsOf(doc) {
  return $$('[data-key]', doc)
    .filter((el) => el.dataset.key !== 'details')
    .map((el) => ({
      key: el.dataset.key,
      title: SECTION_T[el.dataset.key] || el.querySelector('h4')?.textContent.trim() || el.dataset.key,
      text: el.innerText.replace(/\n{3,}/g, '\n\n').trim().slice(0, 3900)
    }));
}

function flash(el) {
  el.classList.add('is-agent-edit');
  setTimeout(() => el.classList.remove('is-agent-edit'), 2600);
  const bodyBox = insBody.getBoundingClientRect();
  const box = el.getBoundingClientRect();
  if (box.top < bodyBox.top || box.bottom > bodyBox.bottom) el.scrollIntoView({ block: 'center', behavior: reduce ? 'auto' : 'smooth' });
}

function appendTo(section, text) {
  const acts = section.querySelector('.b-acts');
  if (acts) {
    const item = document.createElement('li');
    item.innerHTML = '<p class="b-acts__when">Дополнение</p><div><p class="b-acts__t"></p></div>';
    item.querySelector('.b-acts__t').textContent = text;
    acts.append(item);
    return item;
  }
  const list = [...section.querySelectorAll('ul.b-list')].pop();
  const isShort = text.length < 260;
  if (list && isShort) {
    const item = document.createElement('li');
    item.textContent = text;
    list.append(item);
    return item;
  }
  const paragraph = document.createElement('p');
  paragraph.className = 'b-text';
  paragraph.textContent = text;
  (section.querySelector('.b-bank') || section).append(paragraph);
  return paragraph;
}

// Сначала ищем фрагмент внутри одного текстового узла (разметка вокруг сохраняется), иначе в самом мелком блоке
function replaceIn(section, find, text) {
  const walker = document.createTreeWalker(section, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const at = node.data.indexOf(find);
    if (at < 0) continue;
    node.replaceData(at, find.length, text);
    const owner = node.parentElement;
    if (!owner.textContent.trim()) {
      owner.closest('li, p')?.remove();
      return section;
    }
    return owner;
  }
  const blocks = $$('h3, h4, p, li', section).filter((el) => el.textContent.includes(find));
  const smallest = blocks.sort((first, second) => first.textContent.length - second.textContent.length)[0];
  if (!smallest) return null;
  smallest.textContent = smallest.textContent.replace(find, text).trim();
  if (!smallest.textContent) {
    smallest.remove();
    return section;
  }
  return smallest;
}

function applyOps(doc, ops) {
  let applied = 0;
  for (const op of ops) {
    const section = doc.querySelector(`[data-key="${CSS.escape(op.section)}"]`);
    if (!section) continue;
    let changed = null;
    if (op.action === 'append' && op.text) changed = appendTo(section, op.text);
    else if (op.find) changed = replaceIn(section, op.find, op.action === 'delete' ? '' : op.text);
    if (!changed) continue;
    applied++;
    flash(changed);
  }
  return applied;
}

async function runEdit(question, quote) {
  const doc = currentDoc();
  if (!doc) throw new Error('документ не найден');
  const body = { instruction: question, quote, sections: sectionsOf(doc) };
  const base = isDigest() ? '/api/digests/' : '/api/insight/';
  const result = await API.post(`${base}${encodeURIComponent(newsId)}/edit`, body, { timeout: 75000 });
  const applied = isEditing() ? applyOps(doc, result.ops || []) : 0;
  return { reply: result.reply, applied };
}

/* --- Кнопка «Спросить Альфи» над выделением --- */
let selecting = false;
let selTimer = 0;

function selectionInDoc() {
  const selection = getSelection();
  if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
  const range = selection.getRangeAt(0);
  if (!insBody.contains(range.commonAncestorContainer)) return null;
  const text = selection.toString().replace(/\s+/g, ' ').trim();
  if (text.length < 3) return null;
  return { text, rect: range.getBoundingClientRect() };
}

function hideSelAsk() {
  selAsk.hidden = true;
}

function placeSelAsk() {
  const found = selectionInDoc();
  if (!found || !currentDoc()) {
    hideSelAsk();
    return;
  }
  const dialogBox = ins.getBoundingClientRect();
  const wasHidden = selAsk.hidden;
  selAsk.hidden = false;
  mount($('#rSelAskAva'), agentOfNews().kind, 64);
  const width = selAsk.offsetWidth;
  const height = selAsk.offsetHeight;
  const centerX = found.rect.left + found.rect.width / 2 - dialogBox.left;
  const left = Math.max(12, Math.min(centerX - width / 2, dialogBox.width - width - 12));
  const above = found.rect.top - dialogBox.top - height - 10;
  const top = above > 64 ? above : found.rect.bottom - dialogBox.top + 10;
  selAsk.style.left = Math.round(left) + 'px';
  selAsk.style.top = Math.round(top) + 'px';
  if (wasHidden && !reduce) selAsk.animate([{ opacity: 0, transform: 'translateY(6px) scale(.96)' }, { opacity: 1, transform: 'none' }], { duration: 180, easing: 'cubic-bezier(.2,.9,.3,1.2)' });
}

insBody.addEventListener('pointerdown', () => {
  selecting = true;
  hideSelAsk();
});
addEventListener('pointerup', () => {
  if (!selecting) return;
  selecting = false;
  clearTimeout(selTimer);
  selTimer = setTimeout(placeSelAsk, 10);
});
document.addEventListener('selectionchange', () => {
  if (selecting || !ins.open) return;
  clearTimeout(selTimer);
  selTimer = setTimeout(placeSelAsk, 220);
});
insBody.addEventListener('scroll', hideSelAsk, { passive: true });
// Кнопка не забирает фокус и не сбрасывает выделение
selAsk.addEventListener('pointerdown', (event) => event.preventDefault());
selAsk.addEventListener('click', () => {
  const found = selectionInDoc();
  hideSelAsk();
  if (!found) return;
  if (!mode) openSide('chat', { attach: false });
  attachQuote(found.text);
  getSelection()?.removeAllRanges();
});

/* --- Поделиться: PDF и отправка --- */
function hideShare() {
  shareMenu.hidden = true;
  insFoot.querySelector('[data-ins-share]')?.setAttribute('aria-expanded', 'false');
}

function toggleShare(button) {
  if (!shareMenu.hidden) {
    hideShare();
    return;
  }
  shareMenu.hidden = false;
  button.setAttribute('aria-expanded', 'true');
  const dialogBox = ins.getBoundingClientRect();
  const buttonBox = button.getBoundingClientRect();
  const left = Math.min(buttonBox.left - dialogBox.left, dialogBox.width - shareMenu.offsetWidth - 12);
  shareMenu.style.left = Math.round(Math.max(12, left)) + 'px';
  shareMenu.style.top = Math.round(buttonBox.top - dialogBox.top - shareMenu.offsetHeight - 8) + 'px';
  if (!reduce) shareMenu.animate([{ opacity: 0, transform: 'translateY(6px)' }, { opacity: 1, transform: 'none' }], { duration: 160, easing: 'cubic-bezier(.2,.9,.3,1)' });
  shareMenu.querySelector('button')?.focus({ preventScroll: true });
}

const headline = () => cut(currentDoc()?.querySelector('.b-title')?.textContent.trim() || docT().fallback, 90);
const fileName = () => `${docT().name} - ${headline().replace(/[\\/:*?"<>|«»]+/g, '').trim()}.pdf`;

const PRINT_CSS = `
  @page { size: A4; margin: 16mm 14mm; }
  html, body { background: #fff !important; }
  body { padding: 0; font-family: var(--font, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif); -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .p-head { display: flex; justify-content: space-between; gap: 16px; margin-bottom: 18px; padding-bottom: 10px; border-bottom: 2px solid #EF3124; font-size: 12px; color: #6b6f76; }
  .p-head b { color: #0b0b0c; font-size: 13px; }
  .b-doc { max-width: none !important; margin: 0 !important; }
  .b-part { break-inside: avoid; }
  details > summary { list-style: none; }
  details > summary::-webkit-details-marker { display: none; }
  a { color: inherit; }
  .p-foot { margin-top: 24px; padding-top: 10px; border-top: 1px solid #e4e4e6; font-size: 11px; color: #8b8f96; }
`;

function printDoc() {
  const doc = currentDoc();
  if (!doc) return;
  const clone = doc.cloneNode(true);
  clone.removeAttribute('contenteditable');
  for (const el of clone.querySelectorAll('.b-trust, .b-rate, .b-clar-row, #b-checks, .b-checking, .b-clamp, .b-offer, [data-edited], .g-news__a')) el.remove();
  for (const box of clone.querySelectorAll('details')) box.open = true;
  for (const clamp of clone.querySelectorAll('[data-clamp]')) clamp.removeAttribute('data-clamp');
  const styles = $$('link[rel="stylesheet"]').map((link) => `<link rel="stylesheet" href="${esc(link.href)}">`).join('');
  // Иконки страницы лежат в общих <symbol>: копируем их, иначе в PDF пропадут значки
  const symbols = $$('svg').filter((svg) => svg.querySelector('symbol')).map((svg) => svg.outerHTML).join('');
  const company = S.me ? `${S.me.company.title} · ${S.me.role_label}` : '';
  const today = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' }).format(new Date());
  const frame = document.createElement('iframe');
  frame.setAttribute('aria-hidden', 'true');
  frame.style.cssText = 'position:fixed;right:0;bottom:0;width:0;height:0;border:0;visibility:hidden';
  frame.srcdoc = `<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>${esc(fileName().replace(/\.pdf$/, ''))}</title>${styles}<style>${PRINT_CSS}</style></head>
    <body><div style="display:none">${symbols}</div>
    <header class="p-head"><span><b>Альфа-Бизнес · ${esc(docT().print)}</b><br>${esc(company)}</span><span>${esc(today)}</span></header>
    ${clone.outerHTML}
    <footer class="p-foot">Выводы AI Альфи не являются официальной позицией Альфа-Банка</footer></body></html>`;
  frame.addEventListener('load', () => {
    setTimeout(() => {
      frame.contentWindow.focus();
      frame.contentWindow.print();
      setTimeout(() => frame.remove(), 1000);
    }, 350);
  }, { once: true });
  document.body.append(frame);
}

// Демо-получатели: в продуктиве список придёт из сотрудников компании в Альфа-Бизнесе
const PEOPLE_LIST = {
  boss: [
    { id: 'p1', name: 'Андрей Волков', role: 'Генеральный директор' },
    { id: 'p2', name: 'Ирина Соколова', role: 'Собственник' },
    { id: 'p3', name: 'Максим Орлов', role: 'Финансовый директор' }
  ],
  team: [
    { id: 'p4', name: 'Елена Кузнецова', role: 'Главный бухгалтер' },
    { id: 'p5', name: 'Дмитрий Лебедев', role: 'Казначей' },
    { id: 'p6', name: 'Ольга Морозова', role: 'Юрист' },
    { id: 'p7', name: 'Павел Никитин', role: 'Руководитель закупок' }
  ]
};
let sendGroup = 'boss';
let sendTo = '';

const initials = (name) => name.split(' ').map((part) => part[0]).join('').slice(0, 2);

function paintSend() {
  const myRole = S.me?.role_label;
  const people = PEOPLE_LIST[sendGroup].filter((person) => person.role !== myRole);
  if (!people.some((person) => person.id === sendTo)) sendTo = people[0]?.id || '';
  for (const tab of $$('[data-send-group]', sendDialog)) tab.setAttribute('aria-checked', String(tab.dataset.sendGroup === sendGroup));
  $('#aSendPeople').innerHTML = people.map((person) => `<li><button type="button" role="radio" data-send-to="${esc(person.id)}" aria-checked="${person.id === sendTo}">
      <span class="s-people__ava" aria-hidden="true">${esc(initials(person.name))}</span>
      <span class="s-people__txt"><b>${esc(person.name)}</b><small>${esc(person.role)}</small></span>
      <svg class="ic s-people__ok" aria-hidden="true"><use href="#i-check"/></svg>
    </button></li>`).join('');
  const edited = readEdit(newsId)?.version === docVersion;
  $('#aSendFile').innerHTML = `<span class="c-chip"><span class="c-chip__ic"><svg class="ic" aria-hidden="true"><use href="#i-doc-check"/></svg></span><span class="c-chip__b"><span class="c-chip__k">PDF${edited ? ' · с вашими правками' : ''}</span><span class="c-chip__t">${esc(fileName())}</span></span></span>`;
}

function openSend(group) {
  hideShare();
  sendGroup = group;
  sendTo = '';
  $('#aSendTitle').textContent = group === 'boss' ? 'Отправить руководителю' : 'Отправить сотруднику';
  $('#aSendNote').value = '';
  paintSend();
  modal(sendDialog);
}

sendDialog.addEventListener('click', (event) => {
  const groupButton = event.target.closest('[data-send-group]');
  if (groupButton) {
    sendGroup = groupButton.dataset.sendGroup;
    $('#aSendTitle').textContent = sendGroup === 'boss' ? 'Отправить руководителю' : 'Отправить сотруднику';
    paintSend();
    return;
  }
  const personButton = event.target.closest('[data-send-to]');
  if (personButton) {
    sendTo = personButton.dataset.sendTo;
    paintSend();
    sendDialog.querySelector(`[data-send-to="${CSS.escape(sendTo)}"]`)?.focus();
  }
});

$('#aSendForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const person = [...PEOPLE_LIST.boss, ...PEOPLE_LIST.team].find((candidate) => candidate.id === sendTo);
  if (!person) {
    toast('Выберите, кому отправить');
    return;
  }
  sendDialog.close();
  toast(`${docT().name} отправлен${isDigest() ? 'а' : ''}: ${person.name}, ${person.role.toLowerCase()}. PDF во вложении`);
});

/* --- Подвал окна --- */
// «Поделиться» есть и при чтении, и при правке: PDF уходит уже с правками
const shareButton = () => '<button class="btn btn--ghost r-tool" type="button" data-ins-share aria-haspopup="menu" aria-expanded="false" aria-controls="rShareMenu"><svg class="ic ic--sm" aria-hidden="true"><use href="#i-share"/></svg><span class="r-foot__t">Поделиться</span></button>';

function paintFoot() {
  if (insFoot.hidden && !isEditing()) return;
  if (isEditing()) {
    insFoot.innerHTML = `<p class="r-foot__hint"><svg class="ic" aria-hidden="true"><use href="#i-pen"/></svg><span>Правьте текст в документе или попросите Альфи справа</span></p>
      ${shareButton()}
      <button class="btn btn--ghost" type="button" data-edit-cancel>Отменить</button>
      <button class="btn btn--dark" type="button" data-edit-done>Готово</button>`;
    return;
  }
  const agent = agentOfNews();
  // У сводки свои «Обновить» (собрать заново) и «Удалить», их обрабатывает digest.js
  const redoAttr = isDigest() ? 'data-dig-redo' : 'data-ins-redo';
  const deleteButton = isDigest()
    ? '<button class="btn btn--ghost r-tool r-tool--icon" type="button" data-dig-del aria-label="Удалить сводку" title="Удалить сводку"><svg class="ic ic--sm" aria-hidden="true"><use href="#i-trash"/></svg></button>'
    : '';
  insFoot.innerHTML = `<button class="btn btn--dark r-ask" type="button" data-ins-chat aria-pressed="${mode === 'chat'}" title="${esc(docT().ask)}"><span class="r-ask__ava" data-ask-ava aria-hidden="true"></span><span>Задать вопрос</span></button>
    <button class="btn btn--ghost r-tool" type="button" data-ins-edit><svg class="ic ic--sm" aria-hidden="true"><use href="#i-pen"/></svg><span class="r-foot__t">Редактировать</span></button>
    ${shareButton()}
    <span class="r-foot__sp"></span>
    <button class="btn btn--ghost r-tool" type="button" ${redoAttr} aria-label="${esc(docT().redo)}" title="${esc(docT().redo)}"><svg class="ic ic--sm" aria-hidden="true"><use href="#i-refresh"/></svg><span class="r-foot__t">Обновить</span></button>
    ${deleteButton}`;
  mount(insFoot.querySelector('[data-ask-ava]'), agent.kind, 64);
}

ins.addEventListener('click', (event) => {
  const target = event.target;
  if (!target.closest('#rShareMenu, [data-ins-share]')) hideShare();
  if (target.closest('[data-ins-chat]')) {
    if (mode === 'chat') closeSide();
    else openSide('chat');
    return;
  }
  if (target.closest('[data-ins-edit]')) { startEdit(); return; }
  if (target.closest('[data-edit-done]')) { stopEdit(true); return; }
  if (target.closest('[data-edit-cancel]')) { stopEdit(false); return; }
  if (target.closest('[data-edit-reset]')) {
    dropEdit(newsId);
    const repaintEvent = isDigest() ? 'alfi:digest-repaint' : 'alfi:insight-repaint';
    document.dispatchEvent(new CustomEvent(repaintEvent, { detail: { id: newsId } }));
    toast(isDigest() ? 'Вернули исходный текст сводки' : 'Вернули исходный текст разбора');
    return;
  }
  const shareButton = target.closest('[data-ins-share]');
  if (shareButton) { toggleShare(shareButton); return; }
  const shareItem = target.closest('[data-share]');
  if (shareItem) {
    hideShare();
    if (shareItem.dataset.share === 'pdf') printDoc();
    else openSend(shareItem.dataset.share);
  }
});
ins.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && !shareMenu.hidden) {
    event.preventDefault();
    hideShare();
    insFoot.querySelector('[data-ins-share]')?.focus();
  }
});
document.addEventListener('alfi:chat-hide', () => {
  if (isEditing()) stopEdit(true);
  else closeSide();
});

// Окно закрыли посреди правки: не теряем текст, сохраняем как есть
function onInsightClose() {
  if (isEditing()) finishEdit(true);
  mode = '';
  paintSide();
  hideSelAsk();
  hideShare();
  clearTimeout(sideTimer);
  releaseChat();
}

// Перед новой отрисовкой (другая новость, сводка или обновление) боковая панель сворачивается
function beforeRepaint(id, kind = 'news') {
  if (id !== newsId || kind !== docKind || isEditing()) closeSide(true);
  hideSelAsk();
}

// «Спросить» у события внутри сводки: чат справа, событие прикреплено фрагментом
function askInSide(text) {
  if (mode !== 'chat') openSide('chat', { attach: false });
  attachQuote(text);
}

function resetSide() {
  onInsightClose();
  newsId = null;
  docKind = 'news';
  docVersion = '';
}

export { afterDoc, paintFoot, onInsightClose, beforeRepaint, resetSide, dropEdit, hideSelAsk, askInSide, closeSide };
