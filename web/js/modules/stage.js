import { $ } from './ui.js';
import { scene, stageEl } from './scene.js';
import { ALFI } from './people.js';
import { openChat } from './chat.js';

/* ---------- Сцена с Альфи ----------
   На сцене всегда красный Альфи. Клик по коту или кнопке «Спросить Альфи» открывает общий чат. */
const chatBtn = $('#aStageChat');

const localXY = (e) => { const r = stageEl.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
stageEl.addEventListener('click', (e) => {
  if (!scene || e.target.closest('button, a, input')) return;
  if (scene.hit(...localXY(e))) { scene.poke(); openChat(ALFI, null); }
});
stageEl.addEventListener('pointermove', (e) => {
  if (!scene) return;
  const on = !e.target.closest('button, a, input') && scene.hit(...localXY(e));
  stageEl.style.cursor = on ? 'pointer' : '';
  if (scene.hover) scene.hover(on);
});
stageEl.addEventListener('pointerleave', () => { if (scene && scene.hover) scene.hover(false); });
chatBtn.addEventListener('click', () => { if (scene) scene.poke(); openChat(ALFI, null); });

export {};
