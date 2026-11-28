import { M, $ } from './ui.js';

/* ---------- Альфи ----------
   Агентов-помощников больше нет: на сцене, в чате и у кнопок всегда один красный Альфи. */
const ALFI = {
  id: 'alfi',
  kind: 'alfi',
  name: 'Альфи',
  watch: 'Все темы и аналитика банка',
  fur: '#EF3124',
  all: true,
  why: 'Читает все источники, сверяет с аналитикой Альфа-Банка и пишет разборы'
};
// Старые вызовы по id помощника тоже получают Альфи
const agentOf = () => ALFI;
const furOf = (kind) => (M && M.KINDS && M.KINDS[kind] ? M.KINDS[kind].fur : '#EF3124');

// Аватарки кэшируем: рендер в WebGL и кодирование PNG дорогие
const avatarCache = new Map();
const avatarSrc = (kind, size) => {
  const key = kind + '@' + size;
  if (!avatarCache.has(key)) avatarCache.set(key, M && M.img ? M.img(kind, size) : '');
  return avatarCache.get(key);
};
const mount = (el, kind = 'alfi', size = 128) => {
  if (!el) return el;
  el.classList.add('a-ava');
  const src = avatarSrc(kind, size);
  if (src) {
    const img = document.createElement('img');
    img.src = src;
    img.alt = '';
    img.width = size;
    img.height = size;
    el.replaceChildren(img);
  } else { el.classList.add('a-ava--dot'); el.style.setProperty('--c', furOf(kind)); }
  return el;
};

mount($('#aFabBuddy'), 'alfi', 160);

export { ALFI, mount, agentOf };
