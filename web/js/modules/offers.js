import { $, esc, modal, icon } from './ui.js';
import { S } from './state.js';

/* ---------- Сервисы Альфа-Бизнеса из разбора и чата ----------
   Сервер подбирает сервис к шагу разбора или ответу чата (offers.py) и присылает черновик заявки.
   API Альфа-Бизнеса пока нет: шторка показывает, что уйдёт в банк, но ничего не отправляет.
   Данные черновика лежат прямо в кнопке, поэтому кнопки работают и в сохранённых правках разбора. */

const markup = `<dialog class="x-modal x-offer" id="aOffer" aria-labelledby="aOfferTitle" tabindex="-1" autofocus>
    <form class="x-modal__in" id="aOfferForm" autocomplete="off">
      <header class="x-modal__head">
        <span class="o-ic" id="aOfferIc" aria-hidden="true"></span>
        <div>
          <p class="o-kicker"><span class="o-kicker__s" id="aOfferSection"></span><span class="o-demo">Демо</span></p>
          <h2 class="x-modal__title" id="aOfferTitle"></h2>
          <p class="x-modal__sub" id="aOfferAbout"></p>
        </div>
        <button class="icon-btn" type="button" data-close aria-label="Закрыть"><svg class="ic"><use href="#i-close"/></svg></button>
      </header>
      <p class="o-reason" id="aOfferReason" hidden></p>
      <div class="o-fields" id="aOfferFields"></div>
      <ol class="o-steps" aria-label="Что будет дальше">
        <li><b>Черновик заявки</b><span>Альфи заполнил его из разбора и профиля компании</span></li>
        <li><b>Подпись в Альфа-Бизнесе</b><span>Заявку отправляет только человек с правом подписи</span></li>
        <li><b>Менеджер банка</b><span>Свяжется и согласует условия</span></li>
      </ol>
      <p class="o-note" id="aOfferNote" role="status" aria-live="polite"></p>
      <footer class="x-modal__foot">
        <button class="btn btn--ghost" type="button" data-offer-copy>Скопировать текст</button>
        <button class="btn btn--primary" type="submit" id="aOfferSend">Отправить в Альфа-Бизнес</button>
      </footer>
    </form>
  </dialog>`;

let dialog = null;
let current = null;

const NOTE_IDLE = 'Интеграция с API Альфа-Бизнеса ещё не подключена: заявка никуда не уйдёт, это предпросмотр.';
const NOTE_SENT = 'Демо-режим: заявка не отправлена. Когда подключим API, она уйдёт на подпись в Альфа-Бизнес. Текст можно скопировать и передать менеджеру.';

// Тост страницы лежит под модальным окном, поэтому статус пишем прямо в шторку
function setNote(text, active) {
  const note = $('#aOfferNote');
  note.textContent = text;
  note.classList.toggle('is-on', active);
}

function ensureDialog() {
  if (dialog) return dialog;
  document.body.insertAdjacentHTML('beforeend', markup);
  dialog = $('#aOffer');
  $('#aOfferForm').addEventListener('submit', (event) => {
    event.preventDefault();
    setNote(NOTE_SENT, true);
    $('#aOfferSend').disabled = true;
    $('#aOfferNote').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  });
  dialog.querySelector('[data-offer-copy]').addEventListener('click', copyDraft);
  return dialog;
}

function encodeOffer(offer) {
  return encodeURIComponent(JSON.stringify(offer));
}

function decodeOffer(raw) {
  try {
    return JSON.parse(decodeURIComponent(raw || ''));
  } catch {
    return null;
  }
}

const USER_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-user"/></svg>';

// Иконка сервиса из того же набора, что у карточек ленты
function serviceIcon(offer) {
  return offer.icon === 'manager' ? USER_ICON : icon({ icon: offer.icon || 'other' });
}

// Действие справа от шага разбора: кнопка и под ней коротко, что это за сервис
function offerButton(offer) {
  if (!offer || !offer.button) return '';
  const hint = offer.hint || offer.service || '';
  return `<div class="b-offer" contenteditable="false">
      <button type="button" class="b-offer__btn" data-offer="${esc(encodeOffer(offer))}" aria-label="${esc(offer.button)}: ${esc(hint)}">
        <span class="b-offer__ic">${serviceIcon(offer)}</span>
        <span class="b-offer__t">${esc(offer.button)}</span>
      </button>
      ${hint ? `<span class="b-offer__h">${esc(hint)}</span>` : ''}
    </div>`;
}

// Кнопки под ответом чата: те же, что в разборе, с подписью внутри
function offerChips(offers) {
  const list = (Array.isArray(offers) ? offers : []).filter((offer) => offer && offer.button);
  if (!list.length) return '';
  const chips = list.map((offer) => `<button type="button" class="c-offer__btn" data-offer="${esc(encodeOffer(offer))}">
      <span class="b-offer__ic">${serviceIcon(offer)}</span>
      <span class="c-offer__tx"><b>${esc(offer.button)}</b><small>${esc(offer.hint || offer.service || '')}</small></span>
    </button>`).join('');
  return `<div class="c-offer">${chips}</div>`;
}

function fieldHTML(field, index) {
  const id = `aOfferF${index}`;
  const value = esc(field.value || '');
  const hint = esc(field.hint || '');
  const readonly = field.locked ? ' readonly' : '';
  const input = field.multiline
    ? `<textarea class="a-input x-ta" id="${id}" rows="3" maxlength="1000" placeholder="${hint}">${value}</textarea>`
    : `<input class="a-input" id="${id}" value="${value}" placeholder="${hint}"${readonly}>`;
  return `<div class="o-field${field.locked ? ' is-locked' : ''}"><label class="a-field" for="${id}">${esc(field.label)}</label>${input}</div>`;
}

function openOffer(offer) {
  if (!offer) return;
  ensureDialog();
  current = offer;
  $('#aOfferIc').innerHTML = serviceIcon(offer);
  $('#aOfferSection').textContent = offer.section || 'Альфа-Бизнес';
  $('#aOfferTitle').textContent = offer.service || 'Заявка';
  $('#aOfferAbout').textContent = offer.about || '';
  const reason = $('#aOfferReason');
  reason.hidden = !offer.reason;
  reason.innerHTML = offer.reason ? `<span>Основание</span>${esc(offer.reason)}` : '';
  $('#aOfferFields').innerHTML = (offer.fields || []).map(fieldHTML).join('');
  setNote(NOTE_IDLE, false);
  $('#aOfferSend').disabled = false;
  dialog.querySelector('[data-offer-copy]').textContent = 'Скопировать текст';
  modal(dialog);
}

// Текст черновика с тем, что человек поправил в полях
function draftText() {
  const lines = [`Заявка: ${current.service}`];
  const company = S.me && S.me.company ? S.me.company.title : '';
  (current.fields || []).forEach((field, index) => {
    const input = document.getElementById(`aOfferF${index}`);
    const value = input ? input.value.trim() : '';
    if (value) lines.push(`${field.label}: ${value}`);
  });
  if (company && !lines.some((line) => line.includes(company))) lines.splice(1, 0, `Компания: ${company}`);
  if (current.reason) lines.push(`Основание: ${current.reason}`);
  return lines.join('\n');
}

async function copyDraft(event) {
  if (!current) return;
  const button = event.currentTarget;
  try {
    await navigator.clipboard.writeText(draftText());
    button.textContent = 'Скопировано';
  } catch {
    button.textContent = 'Не получилось скопировать';
  }
  setTimeout(() => { button.textContent = 'Скопировать текст'; }, 1800);
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-offer]');
  if (!button) return;
  event.preventDefault();
  event.stopPropagation();
  openOffer(decodeOffer(button.dataset.offer));
});

export { offerButton, offerChips, openOffer };
