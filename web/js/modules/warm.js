/* ---------- Прогрев ленты ----------
   Главная заранее кладёт в sessionStorage профиль, справочник ролей и первую страницу ленты.
   /alfi берёт их сразу, без ожидания сети, и тихо обновляет ленту в фоне.
   Каждая свежая загрузка первой страницы перезаписывает прогрев, поэтому он не пропадает после «Назад».
   Живёт 30 минут: старше уже не показываем даже на мгновение. */
const WARM_KEY = 'alfi:warm:v2';
const WARM_TTL_MS = 30 * 60 * 1000;
const FEED_STEP = 24;
const FIRST_PAGE = '/api/feed?' + new URLSearchParams({ q: '', offset: 0, limit: FEED_STEP });

function saveWarm(data) {
  try {
    sessionStorage.setItem(WARM_KEY, JSON.stringify({ ...data, at: Date.now() }));
  } catch (_) { /* хранилище переполнено или отключено: просто без прогрева */ }
}

function readWarm() {
  try {
    const warm = JSON.parse(sessionStorage.getItem(WARM_KEY) || 'null');
    const isFresh = warm && Date.now() - warm.at < WARM_TTL_MS;
    return isFresh ? warm : null;
  } catch (_) {
    return null;
  }
}

function dropWarm() {
  try {
    sessionStorage.removeItem(WARM_KEY);
  } catch (_) { /* нечего чистить */ }
}

export { saveWarm, readWarm, dropWarm, FIRST_PAGE };
