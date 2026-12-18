'use strict';

// Shopping list ticks are remembered on this device, per menu.
const storageKey = () =>
  'ticked:' + new URLSearchParams(location.search).getAll('r').sort().join('\n');

function readTicks() {
  try {
    return JSON.parse(localStorage.getItem(storageKey())) || [];
  } catch {
    return []; // storage blocked or corrupted
  }
}

function restoreTicks() {
  const ticked = new Set(readTicks());
  for (const box of document.querySelectorAll('[data-item]')) {
    box.checked = ticked.has(box.dataset.item);
  }
}

function saveTicks() {
  const ticked = [...document.querySelectorAll('[data-item]:checked')].map((box) => box.dataset.item);
  try {
    if (ticked.length) localStorage.setItem(storageKey(), JSON.stringify(ticked));
    else localStorage.removeItem(storageKey());
  } catch {
    // Ticks still work for this visit
  }
}

document.addEventListener('change', (event) => {
  if (event.target.matches('[data-item]')) saveTicks();
});

// Update the list in place when dinners change. Without this, the form still works.
const form = document.getElementById('plan-form');
let pending;

async function updateList() {
  pending?.abort();
  const request = (pending = new AbortController());
  const query = new URLSearchParams(new FormData(form)).toString();
  const url = form.action + (query ? '?' + query : '');
  document.getElementById('list').classList.add('loading');
  try {
    const response = await fetch(url, { signal: request.signal });
    if (!response.ok) throw new Error(response.status);
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    document.getElementById('list').replaceWith(page.getElementById('list'));
    history.replaceState(null, '', url);
    restoreTicks();
  } catch (error) {
    if (error.name !== 'AbortError') location.assign(url);
  }
}

form?.addEventListener('change', updateList);

const filter = document.getElementById('filter');
if (filter) {
  const rows = [...document.querySelectorAll('.prices tbody tr')].map((row) => [row, row.textContent.toLowerCase()]);
  const apply = () => {
    const words = filter.value.toLowerCase().split(/\s+/);
    for (const [row, text] of rows) row.hidden = !words.every((word) => text.includes(word));
  };
  filter.addEventListener('input', apply);
  apply();
}

// The browser may restore old checkbox states when going back
addEventListener('pageshow', restoreTicks);
restoreTicks();
