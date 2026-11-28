import { $, M } from './ui.js';

/* ---------- Сцена с котом ---------- */
const stageEl = $('#aStage');
const place = (r) => {
  // В доке кнопка чата скрыта, поэтому место под ней отдаём коту.
  const inChat = Boolean(stageEl.closest('#aChatDock'));
  const dockInset = r.height * 0.11;
  const top = inChat ? dockInset : 30;
  const bottom = inChat ? dockInset : 78;
  const size = Math.max(150, Math.min(r.height - top - bottom, r.width * 0.78, 280));
  const x = r.width / 2 - size * 0.03;
  const y = top + (r.height - top - bottom + size) / 2;
  stageEl.style.setProperty('--pet-x', `${x}px`);
  stageEl.style.setProperty('--pet-y', `${y}px`);
  stageEl.style.setProperty('--pet-size', `${size}px`);
  return { x, y, size };
};
const scene = M && M.stage ? M.stage(stageEl, { kind: 'alfi', anchor: place, bare: true }) : (stageEl.classList.add('is-nogl'), null);

export { scene, stageEl };
