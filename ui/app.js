'use strict';
/* Gimpy UI. Talks to Python through window.pywebview.api (see Bridge in
   gimpy.py); Python pushes events back by calling app.receive([...]).

   Feedback rules (Apple HIG): no toasts or messages that vanish on their own. Status goes
   to the status bar and stays until the next action; anything worth keeping also goes
   to the Activity list. Controls are dimmed, never hidden, while they can't be used. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const api = () => window.pywebview.api;

const VIDEO = new Set(['mov', 'mp4', 'm4v', 'avi', '3gp']);
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

const state = {
  files: new Map(),     // id -> {id, name, size, folder, imported, el}
  folders: new Map(),   // device folder -> {folder, label, ids, done, section, row}
  selected: new Set(),
  filter: 'all',        // all | new | imported
  source: '*',          // '*' or one device folder (sidebar)
  scanning: false,
  importing: false,
  autoSelect: true,     // until the user changes the selection, keep "not imported" selected
  anchor: null,         // last clicked tile, for Shift ranges
  settings: {},
  imp: null,            // import progress
  lastStatus: null,     // {text, level}: a result that stays until the next action
  device: null,
  failed: null,         // scan failure text
};

/* ------------------------------------------------------------------ helpers */
function fmtBytes(n) {
  if (!n) return '0 KB';
  const u = ['bytes', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1000 && i < u.length - 1) { n /= 1000; i++; }
  return `${n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)} ${u[i]}`;
}
function fmtTime(s) {
  if (!isFinite(s) || s < 0) return '';
  s = Math.round(s);
  if (s >= 3600) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s` : `${s}s`;
}
function monthLabel(label) {
  const m = /^(\d{4})-(\d{2})$/.exec(label);
  return m ? `${MONTHS[+m[2] - 1]} ${m[1]}` : label;
}
function ext(name) { const i = name.lastIndexOf('.'); return i < 0 ? '' : name.slice(i + 1).toLowerCase(); }
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }
function num(n) { return n.toLocaleString(); }
function plural(n, word) { return `${num(n)} ${word}${n === 1 ? '' : 's'}`; }
const icon = name => `<svg><use href="#${name}"/></svg>`;

let frameQueued = false;
function refreshSoon() {
  if (frameQueued) return;
  frameQueued = true;
  requestAnimationFrame(() => { frameQueued = false; refresh(); });
}

/* ------------------------------------------------------------------ status + activity */
function setStatus(text, level = 'info') {
  state.lastStatus = text ? { text, level } : null;
  refreshSoon();
}
function log(text, level = 'info') {
  const li = document.createElement('li');
  li.className = level;
  const t = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  li.innerHTML = `<time>${t}</time><span>${esc(text)}</span>`;
  const list = $('#log');
  const stick = list.scrollTop + list.clientHeight >= list.scrollHeight - 4;
  list.append(li);
  if (stick) list.scrollTop = list.scrollHeight;
  if (level === 'error' && $('#activity').hidden) $('#errBadge').hidden = false;
}

/* ------------------------------------------------------------------ building the grid */
function ensureFolder(folder, label) {
  let f = state.folders.get(folder);
  if (f) return f;
  f = { folder, label, ids: [], done: false, days: new Map() };

  f.section = document.createElement('section');
  f.section.className = 'section';
  f.section.dataset.folder = folder;
  f.section.innerHTML = `<header class="sec-head"><h2 class="sec-title" style="margin:0">${esc(monthLabel(label))}</h2>
      <div class="sec-meta"></div><button class="sec-select">Select All</button></header><div class="days"></div>`;
  $('#grid').append(f.section);

  f.row = document.createElement('button');
  f.row.className = 'source-row';
  f.row.dataset.folder = folder;
  f.row.innerHTML = `${icon('calendar').replace('<svg>', '<svg class="row-icon">')}
      <span class="row-label">${esc(monthLabel(label))}</span><span class="row-trailing"></span>`;
  $('#folders').append(f.row);

  state.folders.set(folder, f);
  return f;
}

function makeTile(file) {
  const el = document.createElement('div');
  const e = ext(file.name);
  el.className = 'tile';
  el.dataset.id = file.id;
  el.title = `${file.name}\n${fmtBytes(file.size)}`;
  el.innerHTML = `<img alt="" draggable="false">
    <button class="check" tabindex="-1" aria-label="Select ${esc(file.name)}">${icon('checkmark')}</button>
    <div class="tags"><span class="tag imported">${icon('checkmark')}Imported</span>
    ${VIDEO.has(e) ? `<span class="tag kind">${e.toUpperCase()}</span>` : ''}</div>`;
  thumbObserver.observe(el);
  return el;
}

/* Day groups inside a month: one per calendar day ('YYYY-MM-DD'; '' = date unknown),
   oldest first, each with a checkbox that selects or clears every shown item of that day. */
function dayLabel(day, monthKey) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!m) return 'Date Unknown';
  const date = new Date(+m[1], +m[2] - 1, +m[3]);
  const opts = { weekday: 'long', day: 'numeric', month: 'long' };
  if (`${m[1]}-${m[2]}` !== monthKey) opts.year = 'numeric';   // a day outside the folder's month
  return date.toLocaleDateString(undefined, opts);
}

function ensureDay(f, day) {
  let d = f.days.get(day);
  if (d) return d;
  d = { day, ids: [] };
  d.el = document.createElement('div');
  d.el.className = 'day';
  d.el.dataset.day = day;
  d.el.innerHTML = `<div class="day-head"><label class="day-label"><input type="checkbox" class="day-check">
      <span class="day-title">${esc(dayLabel(day, f.label))}</span></label><span class="day-meta"></span></div>
      <div class="tiles"></div>`;
  d.check = $('.day-check', d.el);
  d.check.setAttribute('aria-label', `Select ${dayLabel(day, f.label)}`);
  d.tiles = $('.tiles', d.el);
  d.meta = $('.day-meta', d.el);
  // keep days oldest first (the iPhone lists newest first); unknown dates go last
  const key = day || '9999';
  let after = null;
  for (const o of f.days.values()) {
    const k = o.day || '9999';
    if (k > key && (!after || k < (after.day || '9999'))) after = o;
  }
  $('.days', f.section).insertBefore(d.el, after ? after.el : null);
  f.days.set(day, d);
  return d;
}

function addFiles(folder, files) {
  const f = state.folders.get(folder);
  if (!f) return;
  for (const x of files) {
    const file = { ...x, folder, day: x.day || '', t: x.t || 0 };
    file.el = makeTile(file);
    state.files.set(file.id, file);
    f.ids.push(file.id);
    const d = ensureDay(f, file.day);
    // oldest first within the day: insert before the first later item
    let i = d.ids.length;
    while (i > 0 && state.files.get(d.ids[i - 1]).t > file.t) i--;
    const next = i < d.ids.length ? state.files.get(d.ids[i]).el : null;
    d.ids.splice(i, 0, file.id);
    d.tiles.insertBefore(file.el, next);
    applyFileClasses(file);
  }
  refreshSoon();
}

function matchesFilter(file) {
  return state.filter === 'all' || (state.filter === 'new' ? !file.imported : !!file.imported);
}
function applyFileClasses(file) {
  const el = file.el;
  el.classList.toggle('imported', !!file.imported);
  el.classList.toggle('selected', state.selected.has(file.id));
  el.classList.toggle('hidden', !matchesFilter(file));
}

/* ------------------------------------------------------------------ thumbnails (lazy) */
const pendingThumbs = new Set();
let thumbTimer = null;
const thumbObserver = new IntersectionObserver(entries => {
  for (const en of entries) {
    if (!en.isIntersecting) continue;
    thumbObserver.unobserve(en.target);
    pendingThumbs.add(+en.target.dataset.id);
  }
  if (pendingThumbs.size && !thumbTimer) {
    thumbTimer = setTimeout(() => {
      thumbTimer = null;
      const ids = [...pendingThumbs];
      pendingThumbs.clear();
      api().request_thumbs(ids);
    }, 60);
  }
}, { root: $('#scroll'), rootMargin: '900px 0px' });

function setThumb(id, data) {
  const file = state.files.get(id);
  if (!file) return;
  const img = $('img', file.el);
  img.onload = () => file.el.classList.add('loaded');
  img.src = data;
}

/* ------------------------------------------------------------------ counts + labels */
function refresh() {
  const locked = state.scanning || state.importing;
  document.body.classList.toggle('locked', locked);

  let all = 0, fresh = 0;
  let viewN = 0, viewNew = 0, viewShown = 0;
  for (const f of state.folders.values()) {
    let n = 0, nNew = 0, visible = 0, visibleSel = 0;
    for (const id of f.ids) {
      const file = state.files.get(id);
      n++;
      if (!file.imported) nNew++;
      if (matchesFilter(file)) { visible++; if (state.selected.has(id)) visibleSel++; }
    }
    all += n; fresh += nNew;
    const inSource = state.source === '*' || state.source === f.folder;
    if (inSource) { viewN += n; viewNew += nNew; viewShown += visible; }

    f.section.classList.toggle('hidden', !inSource || visible === 0);
    if (inSource) refreshDays(f, locked);
    $('.sec-meta', f.section).textContent = f.done
      ? `${plural(n, 'item')} · ${nNew ? `${num(nNew)} not imported` : 'all imported'}`
      : `${plural(n, 'item')} so far`;
    const sel = $('.sec-select', f.section);
    sel.textContent = visible && visibleSel === visible ? 'Deselect All' : 'Select All';
    sel.disabled = locked;

    // trailing: not-imported count, a checkmark when everything is imported, a spinner while reading
    const tr = $('.row-trailing', f.row);
    const key = !f.done ? 'reading' : nNew ? `n${nNew}` : 'done';
    if (tr.dataset.key !== key) {
      tr.dataset.key = key;
      if (!f.done) { tr.innerHTML = '<span class="spinner" aria-label="Reading"></span>'; tr.title = 'Reading…'; }
      else if (nNew) { tr.textContent = num(nNew); tr.title = `${num(nNew)} not imported`; }
      else { tr.innerHTML = `${icon('checkmark')}`; tr.title = 'All imported'; }
    }
  }
  $('#allCount').textContent = state.files.size && !state.scanning ? (fresh ? num(fresh) : '') : '';
  $('#allCount').title = fresh ? `${num(fresh)} not imported` : '';

  // toolbar title
  const srcFolder = state.source === '*' ? null : state.folders.get(state.source);
  $('#viewTitle').textContent = srcFolder ? monthLabel(srcFolder.label) : 'All Items';
  $('#viewSubtitle').textContent = !viewN ? '' :
    `${plural(viewN, 'item')} · ${viewNew ? `${num(viewNew)} not imported` : 'all imported'}`;

  $$('#filters button').forEach(b => { b.disabled = false; });
  $('#selectMenuBtn').disabled = locked || !state.files.size;
  $('#rescanBtn').disabled = locked;
  $('#zoom').disabled = false;

  updateEmpty(all, viewShown);
  updateDevice();
  updateImportControls();
  updateStatus();
}

function refreshDays(f, locked) {
  for (const d of f.days.values()) {
    let n = 0, nNew = 0, visible = 0, sel = 0;
    for (const id of d.ids) {
      const file = state.files.get(id);
      n++;
      if (!file.imported) nNew++;
      if (matchesFilter(file)) { visible++; if (state.selected.has(id)) sel++; }
    }
    d.el.classList.toggle('hidden', visible === 0);
    d.meta.textContent = `${plural(n, 'item')}${nNew === 0 ? ' · all imported' : nNew < n ? ` · ${num(nNew)} not imported` : ''}`;
    d.check.checked = visible > 0 && sel === visible;
    d.check.indeterminate = sel > 0 && sel < visible;
    d.check.disabled = locked;
  }
}

function updateDevice() {
  const bar = $('#scanBar');
  if (state.scanning) {
    $('#deviceName').textContent = state.device || 'Looking for iPhone…';
    $('#deviceStatus').textContent = state.device
      ? `Reading folder ${state.folderIdx || 1} of ${state.folderTotal || '…'}`
      : 'Connect and unlock your iPhone';
    $('#scanProgress').hidden = false;
    bar.value = state.folderTotal ? Math.max(2, ((state.folderIdx - 1) / state.folderTotal) * 100) : 2;
    return;
  }
  $('#scanProgress').hidden = true;
  if (state.failed || !state.device) {
    $('#deviceName').textContent = 'No iPhone';
    $('#deviceStatus').textContent = 'Connect and unlock your iPhone';
  } else {
    $('#deviceName').textContent = state.device;
    $('#deviceStatus').textContent = `${plural(state.files.size, 'item')}${state.stopped ? ' · scan stopped' : ''}`;
  }
}

function updateEmpty(all, shown) {
  const empty = $('#empty');
  if (shown) { empty.hidden = true; return; }
  empty.hidden = false;
  let title, body, action = false, iconName = 'iphone';
  if (state.scanning && !all) {
    title = 'Reading Your iPhone…'; body = 'Photos appear here as they are found.';
  } else if (!all) {
    title = 'Connect Your iPhone';
    body = state.failed || 'Plug it in with a cable, unlock it, and tap Trust. Then scan again.';
    action = true;
  } else if (state.scanning) {
    title = 'Reading Your iPhone…'; body = 'Photos appear here as they are found.'; iconName = 'photo.on.rectangle';
  } else if (state.filter === 'new') {
    title = 'Everything Is Imported'; body = 'There is nothing on the iPhone that isn’t already in the destination folder.'; iconName = 'checkmark.circle';
  } else if (state.filter === 'imported') {
    title = 'Nothing Imported Yet'; body = 'Items you import show an Imported label.'; iconName = 'photo.on.rectangle';
  } else {
    title = 'No Items'; body = 'This month has no photos or videos.'; iconName = 'photo.on.rectangle';
  }
  $('#emptyTitle').textContent = title;
  $('#emptyBody').textContent = body;
  $('#emptyAction').hidden = !action;
  $('.empty-icon use').setAttribute('href', `#${iconName}`);
}

function selectionStats() {
  let bytes = 0, already = 0;
  for (const id of state.selected) {
    const f = state.files.get(id);
    if (!f) continue;
    if (f.imported) already++; else bytes += f.size;
  }
  return { count: state.selected.size, bytes, already };
}

function toCopyCount() {
  const s = selectionStats();
  return state.settings.skip_existing ? s.count - s.already : s.count;
}

function updateImportControls() {
  $('#importBtn').hidden = state.importing;
  $('#stopBtn').hidden = !state.importing;
  $('#importBar').hidden = !state.importing;
  const n = toCopyCount();
  $('#importBtn').disabled = state.scanning || n <= 0;
  $('#importLabel').textContent = n > 0 && !state.scanning ? `Import ${num(n)}` : 'Import';
  $$('.check-row input').forEach(i => { i.disabled = state.importing; });
  $('#browseBtn').disabled = state.importing;
}

function updateStatus() {
  const el = $('#statusText');
  let text, level = 'info';
  if (state.importing) {
    text = importStatus();
  } else if (state.scanning) {
    text = state.device ? `Reading iPhone… ${plural(state.files.size, 'item')} found. You can select and import when reading is finished.` : 'Looking for iPhone…';
  } else if (state.lastStatus) {
    ({ text, level } = state.lastStatus);
  } else if (state.selected.size) {
    const s = selectionStats();
    text = `${plural(s.count, 'item')} selected · ${fmtBytes(s.bytes)}`;
    if (s.already) text += state.settings.skip_existing
      ? ` · ${num(s.already)} already imported will be skipped`
      : ` · ${num(s.already)} already imported will be copied again`;
  } else if (state.files.size) {
    text = 'Click an item to open it. Click its circle to select it, or Shift-click to select a range.';
  } else {
    text = '';
  }
  el.textContent = text;
  el.title = text;
  el.classList.toggle('error', level === 'error');
}

function importStatus() {
  const p = state.imp;
  if (!p) return '';
  if (p.phase) return p.phase;
  if (!p.files) return 'Preparing import…';
  const pct = p.bytes ? Math.min(100, (p.done / p.bytes) * 100) : (p.idx / p.files) * 100;
  $('#importBar').value = pct;
  const parts = [`Importing ${num(Math.max(1, p.idx))} of ${num(p.files)}`, `${fmtBytes(p.done)} of ${fmtBytes(p.bytes)}`];
  const elapsed = (performance.now() - p.started) / 1000;
  const speed = elapsed > 1.5 ? p.done / elapsed : 0;
  if (speed) parts.push(`${fmtBytes(speed)}/s`, `${fmtTime((p.bytes - p.done) / speed)} left`);
  if (p.failed) parts.push(`${num(p.failed)} failed`);
  return parts.join(' · ');
}

/* ------------------------------------------------------------------ selection */
function setSelected(ids, value) {
  for (const id of ids) {
    if (value) state.selected.add(id); else state.selected.delete(id);
    const f = state.files.get(id);
    if (f) f.el.classList.toggle('selected', value);
  }
  state.autoSelect = false;
  state.lastStatus = null;
  refreshSoon();
}
function clearSelection() { setSelected([...state.selected], false); }
function shownIds() {
  return $$('#grid .section:not(.hidden) .tile:not(.hidden)').map(el => +el.dataset.id);
}
function selectNotImported({ keepStatus = false } = {}) {
  const status = state.lastStatus;
  clearSelection();
  setSelected([...state.files.values()].filter(f => !f.imported).map(f => f.id), true);
  if (keepStatus) state.lastStatus = status;
}
function locked() { return state.scanning || state.importing; }

/* ------------------------------------------------------------------ opening items */
async function openPhoto(id) {
  const f = state.files.get(id);
  if (!f) return;
  const res = await api().open_photo(id);
  if (!res.ok) {
    setStatus(res.reason === 'busy'
      ? `${f.name} is still on the iPhone. It can be opened when the import finishes.`
      : `Couldn’t open ${f.name}.`, 'error');
    return;
  }
  if (res.where === 'phone') {
    f.el.classList.add('opening');
    setStatus(`Opening ${f.name} from the iPhone…`);
    setTimeout(() => f.el.classList.remove('opening'), 20000);
  }
}

/* ------------------------------------------------------------------ menus */
function openMenu(show) {
  const menu = $('#selectMenu');
  menu.hidden = !show;
  $('#selectMenuBtn').setAttribute('aria-expanded', String(show));
  if (show) $('button', menu).focus();
}
function runSelect(kind) {
  openMenu(false);
  if (locked()) return;
  if (kind === 'new') selectNotImported();
  else if (kind === 'shown') setSelected(shownIds(), true);
  else clearSelection();
}

function setActivity(show) {
  $('#activity').hidden = !show;
  $('#activityBtn').setAttribute('aria-pressed', String(show));
  if (show) {
    $('#errBadge').hidden = true;
    const list = $('#log');
    list.scrollTop = list.scrollHeight;
  }
}

function setSource(folder) {
  state.source = folder;
  $$('#folders .source-row').forEach(r => r.classList.toggle('selected', r.dataset.folder === folder));
  $('#scroll').scrollTo({ top: 0 });
  refresh();
}

/* ------------------------------------------------------------------ events from Python */
const handlers = {
  backdrop(ev) { document.body.classList.toggle('no-material', !ev.value); },
  scan_start() {
    Object.assign(state, { scanning: true, autoSelect: true, device: null, failed: null, stopped: false, folderIdx: 0, folderTotal: 0, lastStatus: null });
    state.files.clear(); state.folders.clear(); state.selected.clear();
    $('#grid').innerHTML = '';
    $$('#folders .source-row:not([data-folder="*"])').forEach(r => r.remove());
    if (state.source !== '*') setSource('*');
    refreshSoon();
  },
  device(ev) {
    state.device = ev.name;
    state.folderTotal = ev.folders;
    log(`Found ${ev.name} with ${plural(ev.folders, 'folder')}.`);
    refreshSoon();
  },
  folder_start(ev) {
    ensureFolder(ev.folder, ev.label);
    state.folderIdx = ev.idx;
    refreshSoon();
  },
  files(ev) { addFiles(ev.folder, ev.files); },
  folder_end(ev) {
    const f = state.folders.get(ev.folder);
    if (f) f.done = true;
    refreshSoon();
  },
  scan_done(ev) {
    state.scanning = false;
    state.stopped = !!ev.stopped;
    for (const [k, f] of state.folders) {   // a stopped scan: drop half-read folders
      if (!f.done) {
        for (const id of f.ids) state.files.delete(id);
        f.section.remove(); f.row.remove(); state.folders.delete(k);
        if (state.source === k) state.source = '*';
      }
    }
    if (state.autoSelect) { selectNotImported({ keepStatus: true }); state.autoSelect = true; }
    const msg = ev.stopped ? 'Scan stopped.' : `Finished reading the iPhone: ${plural(state.files.size, 'item')}.`;
    log(msg);
    refreshSoon();
  },
  scan_fail(ev) {
    state.scanning = false;
    state.failed = ev.text;
    log(ev.text, 'error');
    refreshSoon();
  },
  thumb(ev) { setThumb(ev.id, ev.data); },
  index(ev) {
    const set = new Set(ev.imported);
    for (const f of state.files.values()) { f.imported = set.has(f.id); applyFileClasses(f); }
    if (state.autoSelect && !state.scanning && state.files.size) { selectNotImported({ keepStatus: true }); state.autoSelect = true; }
    refreshSoon();
  },
  imported(ev) {
    for (const id of ev.ids) {
      const f = state.files.get(id);
      if (!f) continue;
      f.imported = ev.value;
      state.selected.delete(id);
      applyFileClasses(f);
    }
    refreshSoon();
  },
  opened(ev) {
    const f = state.files.get(ev.id);
    if (f) f.el.classList.remove('opening');
    if (state.lastStatus && state.lastStatus.text.startsWith('Opening')) setStatus(null);
  },
  import_start(ev) {
    state.importing = true;
    state.lastStatus = null;
    state.imp = { files: 0, bytes: 0, done: 0, idx: 0, copied: 0, skipped: 0, failed: 0, started: performance.now(), phase: 'Preparing import…' };
    $('#importBar').value = 0;
    log(`Importing ${plural(ev.count, 'item')} to ${ev.dest}`);
    refreshSoon();
  },
  import_total(ev) { Object.assign(state.imp, { files: ev.files, bytes: ev.bytes, started: performance.now(), phase: '' }); refreshSoon(); },
  import_current(ev) { state.imp.phase = ''; state.imp.current = ev.name; refreshSoon(); },
  import_bytes(ev) { state.imp.done = ev.done; refreshSoon(); },
  import_progress(ev) { Object.assign(state.imp, { idx: ev.idx, copied: ev.copied, skipped: ev.skipped, failed: ev.failed }); refreshSoon(); },
  phase(ev) { if (state.imp) { state.imp.phase = ev.text; refreshSoon(); } },
  import_done() {
    const p = state.imp;
    state.importing = false;
    if (p) {
      const parts = [`${num(p.copied)} copied`];
      if (p.skipped) parts.push(`${num(p.skipped)} already imported`);
      if (p.failed) parts.push(`${num(p.failed)} failed (see Activity)`);
      setStatus(`Import finished: ${parts.join(', ')}.`, p.failed ? 'error' : 'info');
    }
    refreshSoon();
  },
  log(ev) { log(ev.text, ev.level); },
  toast(ev) {   // Python's one-off notices: shown in the status bar, kept in Activity
    setStatus(ev.text, ev.level);
    log(ev.text, ev.level);
    $$('.tile.opening').forEach(t => t.classList.remove('opening'));
  },
};

window.app = {
  receive(batch) {
    for (const ev of batch) {
      const h = handlers[ev.type];
      if (h) { try { h(ev); } catch (e) { console.error(e); } }
    }
  },
};

/* ------------------------------------------------------------------ UI wiring */
function wire() {
  // grid: click opens, the circle / Ctrl / Shift selects
  $('#grid').addEventListener('click', e => {
    const secBtn = e.target.closest('.sec-select');
    if (secBtn) {
      if (locked()) return;
      const f = state.folders.get(secBtn.closest('.section').dataset.folder);
      const ids = f.ids.filter(id => matchesFilter(state.files.get(id)));
      setSelected(ids, !ids.every(id => state.selected.has(id)));
      return;
    }
    const tile = e.target.closest('.tile');
    if (!tile) return;
    const id = +tile.dataset.id;
    const wantsSelect = e.target.closest('.check') || e.ctrlKey || e.metaKey || e.shiftKey;
    if (!wantsSelect) { openPhoto(id); return; }
    if (locked()) return;
    if (e.shiftKey && state.anchor != null) {
      const order = shownIds();
      const a = order.indexOf(state.anchor), b = order.indexOf(id);
      if (a >= 0 && b >= 0) {
        const value = !state.selected.has(id) || state.selected.has(state.anchor);
        setSelected(order.slice(Math.min(a, b), Math.max(a, b) + 1), value);
        state.anchor = id;
        return;
      }
    }
    setSelected([id], !state.selected.has(id));
    state.anchor = id;
  });

  // day checkbox: select or clear every shown item of that day
  $('#grid').addEventListener('change', e => {
    if (!e.target.matches('.day-check')) return;
    const box = e.target;
    const f = state.folders.get(box.closest('.section').dataset.folder);
    const d = f && f.days.get(box.closest('.day').dataset.day);
    if (!d || locked()) { refreshSoon(); return; }
    setSelected(d.ids.filter(id => matchesFilter(state.files.get(id))), box.checked);
  });

  $('#folders').addEventListener('click', e => {
    const row = e.target.closest('.source-row');
    if (row) setSource(row.dataset.folder);
  });

  $('#filters').addEventListener('click', e => {
    const b = e.target.closest('button[data-filter]');
    if (!b) return;
    state.filter = b.dataset.filter;
    $$('#filters button').forEach(x => x.setAttribute('aria-selected', String(x === b)));
    for (const f of state.files.values()) f.el.classList.toggle('hidden', !matchesFilter(f));
    $('#scroll').scrollTo({ top: 0 });
    refresh();
  });

  $('#selectMenuBtn').addEventListener('click', e => { e.stopPropagation(); openMenu($('#selectMenu').hidden); });
  $('#selectMenu').addEventListener('click', e => {
    const b = e.target.closest('button[data-select]');
    if (b) runSelect(b.dataset.select);
  });
  $('#selectMenu').addEventListener('keydown', e => {
    const items = $$('#selectMenu button');
    const i = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  });
  document.addEventListener('click', e => {
    if (!$('#selectMenu').hidden && !e.target.closest('.menu-anchor')) openMenu(false);
  });

  document.addEventListener('keydown', e => {
    if (e.target.matches('input[type=range], input[type=text]')) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
      e.preventDefault();
      if (!locked()) setSelected(shownIds(), true);
    }
    if (e.key === 'Escape') {
      if (!$('#selectMenu').hidden) { openMenu(false); $('#selectMenuBtn').focus(); return; }
      if (!$('#activity').hidden) { setActivity(false); return; }
      if (!locked()) clearSelection();
    }
  });

  $('#zoom').addEventListener('input', e => document.documentElement.style.setProperty('--tile', `${e.target.value}px`));
  $('#zoom').addEventListener('change', e => api().set_option('tile', +e.target.value));

  const rescan = () => { state.lastStatus = null; api().scan(); };
  $('#rescanBtn').onclick = rescan;
  $('#emptyAction').onclick = rescan;
  $('#stopBtn').onclick = () => { api().stop(); if (state.imp) { state.imp.phase = 'Stopping after the current item…'; refreshSoon(); } };
  $('#importBtn').onclick = async () => {
    if (locked()) return;
    const ok = await api().start_import([...state.selected]);
    if (!ok) setStatus('The import couldn’t start. Try scanning again.', 'error');
  };

  $('#browseBtn').onclick = async () => {
    const dest = await api().browse();
    if (dest) { state.settings.dest = dest; showDest(); setStatus(`Importing to ${dest}`); }
  };
  $('#openDestBtn').onclick = () => api().open_dest();

  $$('.check-row input[data-opt]').forEach(cb => {
    cb.addEventListener('change', () => {
      state.settings[cb.dataset.opt] = cb.checked;
      api().set_option(cb.dataset.opt, cb.checked);
      refreshSoon();
    });
  });

  $('#activityBtn').onclick = () => setActivity($('#activity').hidden);
  $('#activityClose').onclick = () => setActivity(false);

  // follow the Windows light/dark setting; Python keeps the title bar in step
  const dark = matchMedia('(prefers-color-scheme: dark)');
  const syncTitleBar = () => { if (window.pywebview && window.pywebview.api) api().set_dark(dark.matches); };
  dark.addEventListener('change', syncTitleBar);
  wire.syncTitleBar = syncTitleBar;

  // keep the status bar's speed / time-left fresh between progress events
  setInterval(() => { if (state.importing) updateStatus(); }, 1000);
}

function showDest() {
  $('#destPath').textContent = state.settings.dest;
  $('#destPath').title = state.settings.dest;
}

/* ------------------------------------------------------------------ start */
async function init() {
  const info = await api().ready();
  state.settings = info.settings;
  document.body.classList.toggle('no-material', !info.backdrop);
  const tile = info.settings.tile || 120;
  document.documentElement.style.setProperty('--tile', `${tile}px`);
  $('#zoom').value = tile;
  $$('.check-row input[data-opt]').forEach(cb => { cb.checked = !!state.settings[cb.dataset.opt]; });
  if (!info.heic) { $('#heicRow').classList.add('disabled'); $('#heicRow').title = 'Needs pillow-heif'; }
  if (!info.win32) {
    state.failed = 'pywin32 is missing. Run: pip install -r requirements.txt';
    log(state.failed, 'error');
  }
  wire.syncTitleBar();
  showDest();
  refresh();
}

wire();
refresh();
if (window.pywebview && window.pywebview.api) init();
else window.addEventListener('pywebviewready', init, { once: true });
