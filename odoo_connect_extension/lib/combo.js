// Searchable combo box for relational fields. Fetches from Odoo with name_search as the user types.
import {call} from './odoo.js';

const DEBOUNCE_MS = 250;
const LIMIT = 8;
let seq = 0;
const open = new Set();
let outsideRegistered = false;

// One document-level handler for all combos; closes lists whose combo does not contain the target.
function registerOutside(doc) {
  if (outsideRegistered) return;
  outsideRegistered = true;
  doc.addEventListener('mousedown', (e) => {
    for (const c of [...open]) {
      if (!c.el.isConnected) open.delete(c);
      else if (!c.el.contains(e.target)) c.close();
    }
  });
}

export function createCombo({conn, model, multiple = false, domain = [], placeholder = '', value = null, onChange = () => {}, allowClear = false, debounce = DEBOUNCE_MS}) {
  const doc = document;
  registerOutside(doc);
  const id = `combo-${++seq}`;
  let dom = domain;
  let selected = multiple ? (Array.isArray(value) ? value.filter((v) => v && v.id) : []) : (value && value.id ? value : null);
  let timer = null, reqNo = 0, items = [], active = -1, isOpen = false;

  const el = doc.createElement('div');
  el.className = 'combo' + (multiple ? ' multi' : '');
  const input = doc.createElement('input');
  input.type = 'text';
  input.autocomplete = 'off';
  input.placeholder = placeholder;
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-expanded', 'false');
  input.setAttribute('aria-controls', `${id}-list`);
  const list = doc.createElement('ul');
  list.className = 'combo-list';
  list.id = `${id}-list`;
  list.setAttribute('role', 'listbox');
  list.hidden = true;
  const clear = doc.createElement('button');
  clear.type = 'button';
  clear.className = 'combo-clear';
  clear.title = 'Clear';
  clear.setAttribute('aria-label', 'Clear');
  clear.textContent = '×';
  el.append(input, list);
  if (allowClear && !multiple) el.append(clear);

  const ids = () => (multiple ? selected.map((s) => s.id) : (selected ? [selected.id] : []));

  function paint() {
    el.querySelectorAll('.combo-chip').forEach((c) => c.remove());
    if (multiple) {
      selected.forEach((s) => {
        const chip = doc.createElement('span');
        chip.className = 'combo-chip';
        chip.append(doc.createTextNode(s.name));
        const x = doc.createElement('button');
        x.type = 'button';
        x.className = 'combo-x';
        x.setAttribute('aria-label', `Remove ${s.name}`);
        x.textContent = '×';
        x.onclick = () => { selected = selected.filter((r) => r.id !== s.id); paint(); onChange(getValue(), multiple ? [...selected] : selected); };
        chip.append(x);
        el.insertBefore(chip, input);
      });
      input.value = '';
    } else {
      input.value = selected ? selected.name : '';
      clear.hidden = !selected;
    }
  }

  function render(state) {
    list.textContent = '';
    const row = (cls, text) => { const li = doc.createElement('li'); li.className = cls; li.textContent = text; list.append(li); return li; };
    if (state === 'loading') row('combo-empty', 'Searching…');
    else if (state && state.error) row('combo-empty combo-error', state.error);
    else if (!items.length) row('combo-empty', 'No results');
    else items.forEach(([rid, name], i) => {
      const li = row('combo-item' + (i === active ? ' active' : ''), name);
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', i === active ? 'true' : 'false');
      li.dataset.id = rid;
      li.onmousedown = (e) => { e.preventDefault(); pick(i); };
    });
  }

  function show() {
    if (!isOpen) {
      isOpen = true;
      open.add(api);
      list.hidden = false;
      input.setAttribute('aria-expanded', 'true');
      const r = el.getBoundingClientRect();
      const below = (window.innerHeight || 0) - r.bottom;
      el.classList.toggle('up', below < 170 && r.top > below);
    }
  }

  function close() {
    clearTimeout(timer);
    reqNo++; // drop any in-flight response
    isOpen = false;
    open.delete(api);
    list.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    active = -1;
    if (!multiple) input.value = selected ? selected.name : '';
  }

  async function search(q) {
    const my = ++reqNo;
    show();
    render('loading');
    const d = [...dom];
    if (multiple && selected.length) d.push(['id', 'not in', ids()]);
    try {
      const res = await call(conn, model, 'name_search', [], {name: q, domain: d, limit: LIMIT});
      if (my !== reqNo) return; // stale
      items = Array.isArray(res) ? res.filter((r) => r && r[0]) : [];
      active = items.length ? 0 : -1;
      render();
    } catch (e) {
      if (my !== reqNo) return;
      items = [];
      render({error: e.message || String(e)});
    }
  }

  function pick(i) {
    const it = items[i];
    if (!it || !it[0]) return;
    const rec = {id: it[0], name: it[1]};
    if (multiple) { if (!selected.some((s) => s.id === rec.id)) selected.push(rec); }
    else selected = rec;
    paint();
    close();
    if (multiple) input.value = '';
    onChange(getValue(), multiple ? [...selected] : selected);
  }

  function getValue() {
    if (multiple) return selected.map((s) => s.id).filter(Boolean);
    return selected && selected.id ? selected.id : null;
  }

  input.addEventListener('focus', () => { if (!multiple) input.select(); search(''); });
  input.addEventListener('input', () => {
    clearTimeout(timer);
    const q = input.value.trim();
    timer = setTimeout(() => search(q), debounce);
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!isOpen) { search(input.value.trim()); return; }
      if (items.length) {
        active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        render();
      }
    } else if (e.key === 'Enter') {
      if (isOpen) { e.preventDefault(); if (active >= 0) pick(active); }
    } else if (e.key === 'Escape') {
      if (isOpen) { e.preventDefault(); e.stopPropagation(); close(); }
    } else if (e.key === 'Backspace' && multiple && !input.value && selected.length) {
      selected.pop();
      paint();
      onChange(getValue(), multiple ? [...selected] : selected);
    }
  });
  clear.onclick = () => { selected = null; paint(); close(); onChange(null, null); };

  const api = {
    el, close,
    getValue,
    setValue(v) {
      selected = multiple ? (Array.isArray(v) ? v.filter((x) => x && x.id) : []) : (v && v.id ? v : null);
      paint();
    },
    setDomain(d) { dom = d || []; },
  };
  paint();
  return api;
}
