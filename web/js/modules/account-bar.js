import { cut } from './ui.js';

export function showAccount(me) {
  const account = document.querySelector('.topbar .account');
  const companies = document.querySelector('.topbar .companies');
  const title = me?.company.title || '';
  const shortTitle = title.split(' · ')[0];
  const label = document.createElement('span');
  label.className = 'acc__t';
  label.textContent = me?.role_label || 'Выбрать компанию';
  const name = account.querySelector('.account__name');
  name.replaceChildren(label);
  if (me) {
    const subtitle = document.createElement('span');
    subtitle.className = 'acc__s';
    subtitle.textContent = cut(shortTitle, 28);
    name.append(subtitle);
  }
  companies.querySelector('.companies__user').textContent = cut(shortTitle, 22) || 'Не выбрана';
  companies.title = title || 'Выбрать компанию';
  account.setAttribute('aria-label', me ? `Роль: ${me.role_label}. Компания: ${title}. Открыть настройки` : 'Выбрать компанию и роль');
}

// Рассылаем только сигнал. Профиль и права каждая вкладка заново читает с сервера.
const channel = 'BroadcastChannel' in window ? new BroadcastChannel('alfi-session-change') : null;
export const sessionChanged = () => channel?.postMessage('changed');
export const onSessionChange = handler => channel?.addEventListener('message', handler);
