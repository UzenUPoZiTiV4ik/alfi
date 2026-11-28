// Сверяем два представления одного разбора. Раскрытие details принадлежит читателю.
function key(node) {
  if (node.nodeType !== Node.ELEMENT_NODE) return node.nodeName;
  return `${node.localName}:${node.dataset.key || node.id || node.dataset.pop || node.classList[0] || ''}`;
}

function updateText(node, next) {
  const old = node.data;
  let start = 0;
  let end = 0;
  while (start < Math.min(old.length, next.length) && old[start] === next[start]) start++;
  while (end < Math.min(old.length, next.length) - start && old[old.length - end - 1] === next[next.length - end - 1]) end++;
  node.replaceData(start, old.length - start - end, next.slice(start, next.length - end));
}

function patch(live, next, changed) {
  if (live.isEqualNode(next)) return;
  if (live.nodeType === Node.TEXT_NODE) {
    if (live.data.trim() || next.data.trim()) changed.add(live.parentElement);
    updateText(live, next.data);
    return;
  }

  for (const name of new Set([...live.getAttributeNames(), ...next.getAttributeNames()])) {
    if (name === 'open' && live.localName === 'details') continue;
    const value = next.getAttribute(name);
    if (value === null) live.removeAttribute(name);
    else if (live.getAttribute(name) !== value) live.setAttribute(name, value);
  }

  const available = new Set(live.childNodes);
  const desired = [...next.childNodes];
  function take(test) {
    for (const node of available) {
      if (!test(node)) continue;
      available.delete(node);
      return node;
    }
  }
  // Сначала оставляем точные совпадения: вставка пункта не должна переписать соседние.
  const matches = desired.map(child => take(node => node.isEqualNode(child)));
  desired.forEach((child, index) => {
    matches[index] ??= take(node => key(node) === key(child));
  });
  for (const node of available) node.remove();
  let cursor = live.firstChild;
  desired.forEach((child, index) => {
    const match = matches[index];
    if (match) {
      if (match !== cursor) {
        if (live.moveBefore) live.moveBefore(match, cursor);
        else live.insertBefore(match, cursor);
      }
      patch(match, child, changed);
      cursor = match.nextSibling;
    } else {
      live.insertBefore(child, cursor);
      if (child.nodeType === Node.ELEMENT_NODE) changed.add(child);
      else if (child.textContent.trim()) changed.add(live);
    }
  });
}

export function patchReport(live, next, { highlight = true } = {}) {
  const changed = new Set();
  patch(live, next, changed);
  if (!highlight || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  for (const element of changed) {
    element.animate([{ backgroundColor: 'rgba(210, 170, 77, .14)' }, { backgroundColor: getComputedStyle(element).backgroundColor }],
      { duration: 540, easing: 'ease-out' });
  }
}
