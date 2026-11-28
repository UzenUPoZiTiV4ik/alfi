import { S } from './state.js';
import { $ } from './ui.js';

function readFilters() {
  const params = new URLSearchParams(location.search);
  const tab = params.get('tab');
  S.tab = ['all', 'risk', 'chance', 'read'].includes(tab) ? tab : 'all';
  S.q = (params.get('q') || '').trim().slice(0, 200);
  S.area = params.get('area') || '';
  S.areaLabel = S.area;
  S.cat = params.get('helper') || 'alfi';
  // Срок в адресе как due=2026-11-30..2026-12-04
  const due = /^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$/.exec(params.get('due') || '');
  S.dueFrom = due && due[1] <= due[2] ? due[1] : '';
  S.dueTo = due && due[1] <= due[2] ? due[2] : '';
  $('#aFeedQ').value = S.q;
}

function writeFilters() {
  const url = new URL(location.href);
  const filters = { tab: S.tab !== 'all' && S.tab, q: S.q, area: S.area, helper: S.cat !== 'alfi' && S.cat, due: S.dueFrom && `${S.dueFrom}..${S.dueTo}` };
  for (const [key, value] of Object.entries(filters)) {
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
  }
  if (url.href !== location.href) history.replaceState(history.state, '', url);
}

export { writeFilters, readFilters };
