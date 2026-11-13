/* Varro RAG: application controller. */
import { createAdmin } from './admin.js';
import { api, ApiError, streamMessage, uploadFile } from './api.js';
import { createBackground } from './background.js';
import { createGraph } from './graph.js';
import { createInbox } from './inbox.js';
import { createLibrary, isReading, isReady, kindName, readingText } from './library.js';
import { renderMarkdown } from './markdown.js';
import { createSettings, STYLES } from './settings.js';
import { createTasks } from './tasks.js';
import { createViewer } from './viewer.js';

const $ = (id) => document.getElementById(id);

const ACCEPTED = ['.pdf', '.docx', '.txt', '.md', '.markdown'];
const KIND_NAME = { pdf: 'PDF', docx: 'Word', txt: 'Text', md: 'Markdown', url: 'Web page' };
const SUMMARY_POLL_MS = 2500;
const SUMMARY_POLL_LIMIT = 60;
const READING_POLL_MS = 1500;
const SIDEBAR_SHOWN = 100; // documents listed in the sidebar and the composer's menu
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const state = {
  maxUploadMb: 20,
  models: undefined, // null once the server fails to answer
  workspaces: [],
  workspaceId: null,
  documents: [],
  excluded: new Set(),
  expanded: new Set(),
  conversations: [],
  conversationId: null,
  convQuery: '',
  stream: null,
  uploads: [],
  uploading: false,
  pollTimer: null,
  pollCount: 0,
  readingSince: null, // when the current stretch of documents being read began (polling slows down)
  taskCounts: { open: 0, drafts: 0 },
  focusTask: null, // the task agent-mode questions are about ("Ask the agent about this task")
  refreshTimer: null, // a document-list refresh waiting to run (refreshSoon)
  lastFullRefresh: 0, // when the whole document list was last fetched while polling
  me: null, // who is signed in (in one-person mode: the local owner, an admin)
  teamMode: false,
};

// Per-message sources, keyed by the message element.
const messageSources = new WeakMap();

/* ---------- Small helpers ---------- */

// Keys carry the app's earlier name (Sentinel), so people's saved preferences survive the rename.
const store = {
  get(key) {
    try { return localStorage.getItem(`sentinel.${key}`); } catch { return null; }
  },
  set(key, value) {
    try {
      if (value === null || value === undefined) localStorage.removeItem(`sentinel.${key}`);
      else localStorage.setItem(`sentinel.${key}`, value);
    } catch { /* storage unavailable: preferences just won't persist */ }
  },
};

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof value !== 'string') node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

function svgIcon(path, size = 14) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', size);
  svg.setAttribute('height', size);
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.6');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS(ns, 'path');
  p.setAttribute('d', path);
  svg.appendChild(p);
  return svg;
}
const ICON_TRASH = 'M3 6h18M8 6V4h8v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6';
const ICON_CHEVRON = 'm6 9 6 6 6-6';
const ICON_CHECK = 'M5 12.5l4.5 4.5L19 7.5';
const ICON_TASKS = 'M10 6h10M10 12h10M10 18h10M3.5 6l1.5 1.5L7.5 5M3.5 12l1.5 1.5 2.5-2.5M3.5 18l1.5 1.5 2.5-2.5';
const ICON_CHAT = 'M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z';
const ICON_COPY = 'M9 9h10v10H9zM5 15V5h10';
const ICON_EYE = 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z';
const ICON_RETRY = 'M3 12a9 9 0 1 0 3-6.7M3 4v5h5';
const ICON_UP = 'M7 10v11M15 5.9 14 10h5.8a2 2 0 0 1 1.9 2.6l-2.3 8a2 2 0 0 1-1.9 1.4H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.8a2 2 0 0 0 1.8-1.1L12 2a3.1 3.1 0 0 1 3 3.9z';
const ICON_DOWN = 'M17 14V3M9 18.1 10 14H4.2a2 2 0 0 1-1.9-2.6l2.3-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.8a2 2 0 0 0-1.8 1.1L12 22a3.1 3.1 0 0 1-3-3.9z';

const KIND_TAG = { pdf: 'PDF', docx: 'DOC', txt: 'TXT', md: 'MD', url: 'WEB' };

/** A document's type as a small monospace label ("PDF"). With `page`, where there is room, also a
 * drawn page with the type on a coloured band: styles.css shows the page in the light theme and
 * the label in the dark one. */
function fileIcon(kind, { page = false } = {}) {
  const tag = KIND_TAG[kind] || 'DOC';
  const parts = [el('span', { class: 'file-tag', text: tag })];
  if (page) parts.push(el('span', { class: 'file-page' }, el('i'), el('i'), el('i'), el('i'), el('b', { text: tag })));
  return el('span', {
    class: `file-icon kind-${kind}${page ? ' with-page' : ''}`, title: KIND_NAME[kind] || 'Document', 'aria-hidden': 'true',
  }, ...parts);
}

/** The Varro mark (static/favicon.svg): a V over a highlighter stroke, on a dark tile. */
const LOGO_PARTS = [
  ['rect', { width: '64', height: '64', rx: '14.5', fill: '#1b1d22' }],
  ['path', { d: 'M8.5 30.5c9-1.2 31-2.1 47.4-.6l-.7 11.4c-16.9-1.1-37.9-.5-46.5.8Z', fill: '#c99a12' }],
  ['path', { d: 'M12 16h11.5L32 34.6 40.5 16H52L37.4 48H26.6Z', fill: '#f3f2ec' }],
];

function logoMark(size = 14) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 64 64');
  svg.setAttribute('width', size);
  svg.setAttribute('height', size);
  svg.setAttribute('aria-hidden', 'true');
  for (const [tag, attrs] of LOGO_PARTS) {
    const part = document.createElementNS(ns, tag);
    for (const [name, value] of Object.entries(attrs)) part.setAttribute(name, value);
    svg.append(part);
  }
  return svg;
}

function toast(message, kind = '') {
  const node = el('div', { class: `toast ${kind}`.trim(), role: kind === 'error' ? 'alert' : 'status', text: message });
  $('toasts').appendChild(node);
  requestAnimationFrame(() => node.classList.add('show'));
  setTimeout(() => {
    node.classList.remove('show');
    setTimeout(() => node.remove(), 300);
  }, kind === 'error' ? 6000 : 3200);
}

/** Tell screen readers about a finished step (answers, uploads) without reading every change. */
function announce(message) {
  const region = $('sr-status');
  region.textContent = '';
  requestAnimationFrame(() => { region.textContent = message; });
}

function plural(n, word) {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

const count = new Intl.NumberFormat('en');

/** What an answer cost: its model calls and tokens (sent and written), from the server's count. */
function usageNote(usage) {
  if (!usage || !usage.calls) return null;
  const total = usage.input_tokens + usage.output_tokens;
  return el('span', {
    class: 'msg-usage',
    title: `${count.format(usage.input_tokens)} tokens sent, ${count.format(usage.output_tokens)} written`,
    text: `${count.format(total)} tokens · ${plural(usage.calls, 'model call')}`,
  });
}

function timeAgo(iso) {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return '';
  const secs = Math.round((then - Date.now()) / 1000);
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });
  const steps = [[60, 'second'], [60, 'minute'], [24, 'hour'], [7, 'day'], [4.35, 'week'], [12, 'month']];
  let value = secs;
  for (const [size, unit] of steps) {
    if (Math.abs(value) < size) return unit === 'second' ? 'just now' : rtf.format(Math.round(value), unit);
    value /= size;
  }
  return rtf.format(Math.round(value), 'year');
}

/* ---------- Dialogs ---------- */

$('dialog-cancel').addEventListener('click', () => $('dialog').close('cancel'));
$('dialog').addEventListener('close', () => { $('dialog-body').textContent = ''; });

function openDialog({ title, body = '', input = null, okLabel = 'OK', danger = false }) {
  const dialog = $('dialog');
  const field = $('dialog-input');
  $('dialog-title').textContent = title;
  $('dialog-body').textContent = body;
  $('dialog-ok').textContent = okLabel;
  $('dialog-ok').classList.toggle('danger', danger);
  field.hidden = input === null;
  field.required = input !== null;
  field.value = input ?? '';
  dialog.returnValue = '';
  return new Promise((resolve) => {
    dialog.addEventListener('close', () => {
      if (dialog.returnValue !== 'ok') return resolve(null);
      resolve(input === null ? true : field.value.trim() || null);
    }, { once: true });
    dialog.showModal();
    if (input !== null) {
      field.focus();
      field.select();
    } else {
      $('dialog-cancel').focus();
    }
  });
}

const confirmDialog = (opts) => openDialog(opts).then(Boolean);
const promptDialog = (opts) => openDialog({ ...opts, input: opts.value ?? '' });

/* ---------- Menus ---------- */

const menus = [];

function setupMenu(button, menu) {
  const close = () => {
    menu.hidden = true;
    button.setAttribute('aria-expanded', 'false');
  };
  menus.push({ button, menu, close });
  button.addEventListener('click', (e) => {
    e.stopPropagation();
    const willOpen = menu.hidden;
    document.querySelectorAll('.menu').forEach((m) => { m.hidden = true; });
    document.querySelectorAll('[aria-haspopup="menu"]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
    if (willOpen) {
      menu.hidden = false;
      button.setAttribute('aria-expanded', 'true');
      const first = menu.querySelector('button:not(:disabled)');
      if (first) first.focus();
    }
  });
  menu.addEventListener('click', (e) => {
    if (e.target.closest('button')) close();
  });
  return close;
}

document.addEventListener('click', (e) => {
  if (!e.target.closest('.menu')) {
    document.querySelectorAll('.menu').forEach((m) => { m.hidden = true; });
    document.querySelectorAll('[aria-haspopup="menu"]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }
});

/* ---------- Health and models ---------- */

function renderModels() {
  const dot = $('status-dot');
  const label = $('model-label');
  const banner = $('llm-banner');
  const menu = $('model-menu');
  const m = state.models;
  if (!m) {
    dot.className = 'dot error';
    label.textContent = 'Server offline';
    banner.hidden = false;
    banner.textContent = 'Cannot reach the Varro server. Make sure it is running, then reload this page.';
    menu.replaceChildren();
    settings.renderModels();
    return;
  }
  // What answers this person: their own choice while it works, else the default an admin set.
  const answering = m.answering || m.active;
  const active = m.providers.find((p) => p.id === answering);
  dot.className = `dot ${active && active.available ? 'live' : 'warn'}`;
  label.textContent = active ? active.model.split('/').pop() : 'No model';
  $('model-btn').title = active ? `Answering you: ${active.label}, ${active.model}` : 'Choose a model';
  settings.renderModels();
  if (active && !active.available) {
    banner.hidden = false;
    banner.textContent = `Questions can't be answered yet: ${active.reason}`;
  } else {
    banner.hidden = true;
  }
  // The 30-second refresh must not rebuild the menu under someone using it.
  if (!menu.hidden) return;
  const defaultLabel = m.providers.find((p) => p.id === m.active)?.label || 'the default';
  menu.replaceChildren(
    el('button', {
      type: 'button',
      role: 'menuitemradio',
      class: 'model-option',
      'aria-checked': String(!m.mine),
      onclick: () => switchModel(null),
    },
    el('span', { class: 'opt-head' }, el('span', { text: 'Workspace default' })),
    el('span', { class: 'opt-sub', text: defaultLabel })),
    el('div', { class: 'menu-sep', role: 'separator' }),
    ...m.providers.map((p) => el('button', {
      type: 'button',
      role: 'menuitemradio',
      class: 'model-option',
      'aria-checked': String(p.id === m.mine),
      // An admin can keep everyone on the default (to keep answers on a local model, say).
      disabled: !p.available || m.choosable === false,
      title: m.choosable === false ? 'An admin has set one model for everyone' : undefined,
      onclick: () => switchModel(p),
    },
    el('span', { class: 'opt-head' }, el('span', { text: p.label })),
    el('span', { class: 'opt-sub', text: p.model }),
    p.available ? null : el('span', { class: 'opt-reason', text: p.reason }))),
  );
}

async function loadModels() {
  try {
    const [health, models] = await Promise.all([api.health(), api.models()]);
    state.maxUploadMb = health.max_upload_mb || state.maxUploadMb;
    $('max-mb').textContent = String(state.maxUploadMb);
    state.models = models;
  } catch {
    state.models = null;
  }
  renderModels();
}

/** Choose the model that answers you (null: the workspace default). Only yours: the
 * default for everyone is set in Settings by an admin. */
async function switchModel(provider) {
  const id = provider ? provider.id : null;
  if (id === (state.models.mine || null)) return;
  try {
    state.models = await api.setMyModel(id);
    renderModels();
    toast(provider ? `${provider.label} now answers you` : 'Back to the workspace default', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

/** The default model for everyone who hasn't chosen their own (admins, from Settings). */
async function setDefaultModel(provider) {
  if (provider.id === state.models.active) return;
  try {
    state.models = await api.setModel(provider.id);
    renderModels();
    toast(`${provider.label} is now the default`, 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ---------- Workspaces ---------- */

function renderWorkspaces() {
  const select = $('workspace-select');
  select.replaceChildren(...state.workspaces.map((w) => el('option', { value: w.id, text: w.name })));
  select.value = state.workspaceId || '';
  syncWorkspaceLabels();
}

function syncWorkspaceLabels() {
  const ws = state.workspaces.find((w) => w.id === state.workspaceId);
  const name = ws ? ws.name : 'Workspace';
  $('crumb-workspace').textContent = name;
  $('tasks-crumb-workspace').textContent = name;
  $('documents-crumb-workspace').textContent = name;
  settings.renderWorkspace();
  $('ws-avatar').textContent = name.trim().charAt(0).toUpperCase() || 'W';
  if (state.teamMode && state.me) $('user-role').textContent = roleLabel();
}

/** What the signed-in person is here: Admin everywhere, else their role in this workspace. */
function roleLabel() {
  if (state.me?.role === 'admin') return 'Admin';
  const ws = state.workspaces.find((w) => w.id === state.workspaceId);
  if (!ws?.role) return ''; // not loaded yet: workspaceRole() would say "admin" until it is
  return ws.role.charAt(0).toUpperCase() + ws.role.slice(1);
}

async function loadWorkspaces(preferId) {
  const { workspaces } = await api.workspaces();
  state.workspaces = workspaces;
  const wanted = preferId || store.get('workspace');
  const pick = workspaces.find((w) => w.id === wanted) || workspaces[0];
  renderWorkspaces();
  if (pick) await selectWorkspace(pick.id);
  // Opened straight onto People and access: it was shown before the workspaces had arrived.
  if (currentView() === 'admin') admin.open();
}

/** What the person may do in the current workspace (admin, manager, member or viewer). It
 * hides controls they can't use (styles.css: .needs-member, .needs-manager); the server checks
 * every change itself. One-person mode is an admin. */
function workspaceRole() {
  const ws = state.workspaces.find((w) => w.id === state.workspaceId);
  return (ws && ws.role) || 'admin';
}

function applyWorkspaceRole() {
  document.body.dataset.workspaceRole = workspaceRole();
}

async function selectWorkspace(id) {
  abortStream();
  viewer.close();
  state.workspaceId = id;
  store.set('workspace', id);
  $('workspace-select').value = id;
  syncWorkspaceLabels();
  applyWorkspaceRole();
  try {
    state.excluded = new Set(JSON.parse(store.get(`excluded.${id}`) || '[]'));
  } catch {
    state.excluded = new Set();
  }
  state.expanded.clear();
  setFocusTask(null); // a task belongs to its workspace
  library.reset();
  workspaceGraph.reset();
  stopPolling();
  await Promise.all([refreshDocuments(), refreshConversations(), tasks.load()]);
  if (id !== state.workspaceId) return; // the user switched again while this one loaded
  settings.renderWorkspace();
  if (currentView() === 'inbox') inbox.load(); // its team section is about this workspace
  if (currentView() === 'documents') {
    library.refresh();
    if (store.get('library.view') === 'graph') workspaceGraph.load();
  }
  const saved = store.get(`conversation.${id}`);
  if (saved && state.conversations.some((c) => c.id === saved)) await openConversation(saved);
  else showNewChat({ focus: false }); // keep focus on the workspace picker
}

async function workspaceAction(action) {
  const current = state.workspaces.find((w) => w.id === state.workspaceId);
  try {
    if (action === 'new-workspace') {
      const name = await promptDialog({ title: 'New workspace', body: 'Group related documents and conversations together.', okLabel: 'Create' });
      if (!name) return;
      const ws = await api.createWorkspace(name);
      await loadWorkspaces(ws.id);
      toast(`Created “${ws.name}”`, 'success');
    } else if (action === 'rename-workspace' && current) {
      const name = await promptDialog({ title: 'Rename workspace', value: current.name, okLabel: 'Rename' });
      if (!name || name === current.name) return;
      await api.renameWorkspace(current.id, name);
      await loadWorkspaces(current.id);
    } else if (action === 'delete-workspace' && current) {
      if (state.workspaces.length <= 1) {
        toast("You can't delete your only workspace", 'error');
        return;
      }
      const ok = await confirmDialog({
        title: `Delete “${current.name}”?`,
        body: `This permanently removes its ${plural(state.documents.length, 'document')} and ${plural(state.conversations.length, 'conversation')}.`,
        okLabel: 'Delete',
        danger: true,
      });
      if (!ok) return;
      await api.deleteWorkspace(current.id);
      store.set(`excluded.${current.id}`, null);
      store.set(`conversation.${current.id}`, null);
      await loadWorkspaces();
      toast('Workspace deleted', 'success');
    }
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ---------- Documents ---------- */

function saveExcluded() {
  store.set(`excluded.${state.workspaceId}`, JSON.stringify([...state.excluded]));
}

function includedIds() {
  return state.documents.filter((d) => !state.excluded.has(d.id)).map((d) => d.id);
}

/** Reload the library. A background poll only re-renders when something actually changed. */
async function refreshDocuments({ poll = false } = {}) {
  const ws = state.workspaceId;
  let changed = true;
  try {
    const { documents } = await api.documents(ws);
    if (ws !== state.workspaceId) return;
    changed = JSON.stringify(documents) !== JSON.stringify(state.documents);
    if (poll) announceFinished(state.documents, documents);
    state.documents = documents;
    const ids = new Set(documents.map((d) => d.id));
    state.excluded = new Set([...state.excluded].filter((id) => ids.has(id)));
    saveExcluded();
  } catch (err) {
    toast(err.message, 'error');
  }
  if (changed || !poll) {
    renderDocuments();
    renderScope();
    renderWelcome();
  }
  schedulePolling();
}

/** Say when a document that was being read is ready, or could not be read. */
function announceFinished(before, after) {
  const was = new Map(before.map((d) => [d.id, d]));
  for (const doc of after) {
    const old = was.get(doc.id);
    if (!old || !isReading(old) || isReading(doc)) continue;
    if (doc.status === 'failed') toast(`${doc.filename} could not be read. ${doc.error || ''}`.trim(), 'error');
    else announce(`${doc.filename} is ready to search`);
  }
}

/** Upload a new version of a document. Once it is read it takes the old one's place, and
 * tasks whose passage changed are flagged for review. */
function chooseVersion(doc) {
  const input = el('input', { type: 'file', accept: '.pdf,.docx,.txt,.md,.markdown', hidden: true });
  input.addEventListener('change', async () => {
    const file = input.files && input.files[0];
    input.remove();
    if (!file) return;
    if (file.size > state.maxUploadMb * 1024 * 1024) {
      toast(`${file.name} is over the ${state.maxUploadMb} MB limit`, 'error');
      return;
    }
    try {
      await api.addVersion(doc.id, file);
      toast(`Reading the new version of ${doc.filename}. Tasks whose passage changed will be flagged.`, 'success');
      await refreshDocuments();
    } catch (err) {
      toast(err.message, 'error');
    }
  });
  document.body.appendChild(input);
  input.click();
}

async function retryDocument(doc) {
  try {
    await api.retryDocument(doc.id);
  } catch (err) {
    toast(err.message, 'error');
  }
  await refreshDocuments();
}

/** While documents are read or summarised, ask only for their progress; fetch the whole list
 * (their pages, passages and summaries) when some have finished, at most every few seconds. */
async function pollProgress() {
  const ws = state.workspaceId;
  let active;
  try {
    active = (await api.documentProgress(ws)).documents;
  } catch {
    schedulePolling();
    return;
  }
  if (ws !== state.workspaceId) return;
  const now = new Map(active.map((d) => [d.id, d]));
  const finished = state.documents.some((d) => (isReading(d) || d.summary_status === 'pending') && !now.has(d.id));
  if (finished && Date.now() - state.lastFullRefresh > 3000) {
    state.lastFullRefresh = Date.now();
    await refreshDocuments({ poll: true });
    return;
  }
  // Nothing new to fetch in full: show the progress as it is now.
  let changed = false;
  state.documents = state.documents.map((d) => {
    const p = now.get(d.id);
    if (!p || (p.status === d.status && p.progress === d.progress)) return d;
    changed = true;
    return { ...d, status: p.status, progress: p.progress, error: p.error };
  });
  if (changed) renderDocuments();
  schedulePolling();
}

function stopPolling() {
  clearTimeout(state.pollTimer);
  state.pollTimer = null;
  state.readingSince = null;
  state.pollCount = 0;
}

function schedulePolling() {
  clearTimeout(state.pollTimer);
  state.pollTimer = null;
  // Reading ends ready or failed, so it is followed to the end, more slowly the longer it takes
  // (a long scan, or a server busy elsewhere); a summary waits on the model, so its polling gives
  // up after a while.
  if (state.documents.some(isReading)) {
    state.readingSince ??= Date.now();
    const waited = Date.now() - state.readingSince;
    const delay = waited < 2 * 60_000 ? READING_POLL_MS : waited < 10 * 60_000 ? 5000 : 15000;
    state.pollTimer = setTimeout(() => pollProgress(), delay);
    return;
  }
  state.readingSince = null;
  const pending = state.documents.some((d) => d.summary_status === 'pending');
  if (!pending || state.pollCount >= SUMMARY_POLL_LIMIT) {
    if (!pending) state.pollCount = 0;
    return;
  }
  state.pollCount += 1;
  state.pollTimer = setTimeout(() => pollProgress(), SUMMARY_POLL_MS);
}

function docMeta(doc) {
  const reading = readingText(doc);
  if (reading) {
    return el('div', { class: 'doc-meta' },
      el('span', { class: doc.status === 'failed' ? 'failed' : 'pending', text: reading }));
  }
  const parts = []; // the type is on the mark beside the name
  if (doc.page_count) parts.push(plural(doc.page_count, 'page'));
  parts.push(plural(doc.chunk_count, 'passage'));
  const meta = el('div', { class: 'doc-meta' }, ...parts.map((p) => el('span', { text: p })));
  if (doc.ocr_pages) {
    meta.appendChild(el('span', {
      text: 'OCR',
      title: `${plural(doc.ocr_pages, 'scanned page')} read with OCR. Highlights there are close, not exact.`,
    }));
  }
  if (doc.summary_status === 'pending') meta.appendChild(el('span', { class: 'pending', text: 'Summarizing…' }));
  return meta;
}

function renderDocuments() {
  const list = $('doc-list');
  // Rebuilding the list drops keyboard focus, so note which control had it and restore it below.
  const active = list.contains(document.activeElement) ? document.activeElement : null;
  const focusDoc = active?.closest('.doc-item')?.dataset.docId;
  const focusRole = active?.dataset.role;
  const count = state.documents.length;
  $('doc-count').textContent = plural(count, 'document');
  $('documents-count').hidden = !count;
  $('documents-count').textContent = String(count);
  $('documents-nav').setAttribute('aria-label', count ? `Documents, ${count}` : 'Documents');
  library.render();
  if (!count) {
    list.replaceChildren(el('li', { class: 'empty-note', text: 'No documents yet. Add a file or a link above.' }));
    return;
  }
  // Thousands of documents don't fit a sidebar: the newest SIDEBAR_SHOWN, the rest one click away.
  const shownDocs = count > SIDEBAR_SHOWN ? state.documents.slice(-SIDEBAR_SHOWN) : state.documents;
  const more = count > SIDEBAR_SHOWN ? [el('li', { class: 'empty-note' },
    el('span', { text: `Showing the ${SIDEBAR_SHOWN} newest of ${count}. ` }),
    el('button', { type: 'button', class: 'link-btn', text: 'See them all', onclick: () => openPage('documents') }))] : [];
  list.replaceChildren(...more, ...shownDocs.map((doc) => {
    const excluded = state.excluded.has(doc.id);
    const expanded = state.expanded.has(doc.id);
    const summaryId = `summary-${doc.id}`;
    const item = el('li', { class: `doc-item${excluded ? ' excluded' : ''}`, dataset: { docId: doc.id } });

    const check = el('input', {
      type: 'checkbox',
      class: 'doc-check',
      dataset: { role: 'include' },
      checked: !excluded,
      'aria-label': `Include ${doc.filename} when searching`,
      onchange: (e) => setIncluded(doc.id, e.target.checked),
    });
    const expandBtn = el('button', {
      type: 'button',
      class: 'icon-btn',
      dataset: { role: 'summary' },
      'aria-label': expanded ? 'Hide summary' : 'Show summary',
      'aria-expanded': String(expanded),
      // Only while the summary is shown: when hidden it isn't in the page to point at.
      'aria-controls': expanded ? summaryId : undefined,
      onclick: () => {
        if (state.expanded.has(doc.id)) state.expanded.delete(doc.id);
        else state.expanded.add(doc.id);
        renderDocuments();
      },
    }, svgIcon(expanded ? 'm18 15-6-6-6 6' : ICON_CHEVRON));
    const previewBtn = el('button', {
      type: 'button',
      class: 'icon-btn',
      dataset: { role: 'preview' },
      'aria-label': `Preview ${doc.filename}`,
      title: 'Preview',
      onclick: () => previewDocument(doc),
    }, svgIcon(ICON_EYE));
    const draftBtn = el('button', {
      type: 'button',
      class: 'icon-btn needs-member',
      dataset: { role: 'draft' },
      'aria-label': `Draft tasks from ${doc.filename}`,
      title: 'Draft tasks',
      onclick: () => tasks.openDraftDialog(doc.id),
    }, svgIcon(ICON_TASKS));
    const deleteBtn = el('button', {
      type: 'button',
      class: 'icon-btn delete needs-member',
      dataset: { role: 'delete' },
      'aria-label': `Remove ${doc.filename}`,
      onclick: () => removeDocument(doc),
    }, svgIcon(ICON_TRASH));
    const retryBtn = el('button', {
      type: 'button',
      class: 'icon-btn needs-member',
      dataset: { role: 'retry' },
      'aria-label': `Try reading ${doc.filename} again`,
      title: 'Try again',
      onclick: (e) => {
        e.currentTarget.disabled = true;
        retryDocument(doc);
      },
    }, svgIcon(ICON_RETRY));
    // Managers remove any document; anyone else only what they added (the server checks too).
    const remove = doc.can_remove === false ? [] : [deleteBtn];
    let actions = [previewBtn, draftBtn, expandBtn, ...remove];
    if (doc.status === 'failed') actions = [retryBtn, ...remove];
    else if (!isReady(doc)) actions = remove;

    item.appendChild(el('div', { class: 'doc-row' },
      check,
      fileIcon(doc.kind),
      el('div', { class: 'doc-info' },
        el('span', { class: 'doc-name', title: doc.filename, text: doc.filename }),
        docMeta(doc)),
      el('div', { class: 'doc-actions' }, ...actions)));
    if (doc.status === 'failed' && doc.error) {
      item.appendChild(el('p', { class: 'doc-error', text: doc.error }));
    }

    if (expanded && isReady(doc)) {
      const summary = el('div', { class: 'doc-summary', id: summaryId });
      if (doc.summary_status === 'ready') {
        summary.appendChild(el('p', { text: doc.summary }));
      } else if (doc.summary_status === 'pending') {
        summary.appendChild(el('p', { text: 'Writing a summary…' }));
      } else {
        summary.appendChild(el('p', { text: doc.summary_status === 'failed' ? 'The summary could not be generated.' : 'No summary yet.' }));
        summary.appendChild(el('button', {
          type: 'button', class: 'link-btn retry needs-member', text: 'Generate summary',
          onclick: async (e) => {
            e.target.disabled = true;
            e.target.textContent = 'Generating…';
            try {
              await api.regenerateSummary(doc.id);
            } catch (err) {
              toast(err.message, 'error');
            }
            refreshDocuments();
          },
        }));
      }
      item.appendChild(summary);
    }
    return item;
  }));
  if (focusDoc && focusRole) {
    list.querySelector(`.doc-item[data-doc-id="${CSS.escape(focusDoc)}"] [data-role="${focusRole}"]`)?.focus();
  }
}

function renderScope() {
  const total = state.documents.length;
  const included = includedIds().length;
  $('scope-row').hidden = total < 2;
  $('scope-text').textContent = included === total
    ? `Searching all ${total} documents`
    : `Searching ${included} of ${total} documents`;
  $('scope-all').hidden = included === total;

  const chip = $('scope-chip');
  let label = 'No documents yet';
  if (total === 1) label = included ? '1 document' : 'No document selected';
  else if (total > 1) label = included === total ? `All ${total} documents` : `${included} of ${total} documents`;
  $('scope-chip-label').textContent = label;
  chip.classList.toggle('partial', total > 0 && included < total);
  renderScopeMenu();
}

/** Include or leave out one document, keeping the library and the composer menu in step. */
function setIncluded(docId, included) {
  if (included) state.excluded.delete(docId);
  else state.excluded.add(docId);
  saveExcluded();
  const item = document.querySelector(`.doc-item[data-doc-id="${CSS.escape(docId)}"]`);
  if (item) {
    item.classList.toggle('excluded', !included);
    item.querySelector('.doc-check').checked = included;
  }
  renderScope();
  library.render();
}

function allChecked(included, total) {
  if (included === total) return 'true';
  return included ? 'mixed' : 'false';
}

/** The composer's document menu: tick documents in and out of the search without leaving the question. */
function renderScopeMenu() {
  const menu = $('scope-menu');
  const included = new Set(includedIds());
  const total = state.documents.length;
  const listed = total > SIDEBAR_SHOWN ? state.documents.slice(-SIDEBAR_SHOWN) : state.documents;
  const shown = [...menu.querySelectorAll('[data-doc-id]')].map((b) => b.dataset.docId).join();
  if (!menu.hidden && shown && shown === listed.map((d) => d.id).join()) {
    // Open on the same documents: update the ticks in place, so focus stays on the item just clicked.
    menu.querySelectorAll('[data-doc-id]').forEach((b) => {
      b.setAttribute('aria-checked', String(included.has(b.dataset.docId)));
    });
    menu.querySelector('[data-role="all"]')?.setAttribute('aria-checked', allChecked(included.size, total));
    return;
  }
  const box = () => el('span', { class: 'opt-box', 'aria-hidden': 'true' }, svgIcon(ICON_CHECK, 11));
  // Ticking keeps the menu open (stopPropagation), so several documents can be chosen in one go.
  const toggle = (fn) => (e) => { e.stopPropagation(); fn(); };
  const items = [];
  if (total > 1) {
    items.push(el('button', {
      type: 'button',
      role: 'menuitemcheckbox',
      class: 'scope-option',
      dataset: { role: 'all' },
      'aria-checked': allChecked(included.size, total),
      onclick: toggle(() => {
        // Read the ticks now: the menu stays open while they change, so `included` is stale.
        const all = includedIds().length === state.documents.length;
        state.excluded = all ? new Set(state.documents.map((d) => d.id)) : new Set();
        saveExcluded();
        renderDocuments();
        renderScope();
      }),
    }, box(), el('span', { class: 'opt-name', text: 'All documents' })), el('div', { class: 'menu-sep', role: 'separator' }));
  }
  if (total > SIDEBAR_SHOWN) {
    items.push(el('p', { class: 'scope-note', text: `The ${SIDEBAR_SHOWN} newest of ${total}. Choose among them all on the Documents page.` }));
  }
  for (const doc of listed) {
    items.push(el('button', {
      type: 'button',
      role: 'menuitemcheckbox',
      class: 'scope-option',
      title: doc.filename,
      dataset: { docId: doc.id },
      'aria-checked': String(included.has(doc.id)),
      onclick: toggle(() => setIncluded(doc.id, state.excluded.has(doc.id))),
    }, box(), el('span', { class: 'opt-name', text: doc.filename })));
  }
  if (total) items.push(el('div', { class: 'menu-sep', role: 'separator' }));
  items.push(el('button', {
    type: 'button',
    role: 'menuitem',
    class: 'scope-option manage',
    onclick: () => openPage('documents'),
  }, total ? 'Manage documents…' : 'Add documents…'));
  menu.replaceChildren(...items);
}

/* ---------- Collapsible sidebar sections ---------- */

function setSection(name, open) {
  const toggle = document.querySelector(`.section-toggle[data-section="${name}"]`);
  if (!toggle) return;
  toggle.setAttribute('aria-expanded', String(open));
  $(toggle.getAttribute('aria-controls')).hidden = !open;
  store.set(`section.${name}`, open ? null : 'closed');
}

function setupSections() {
  document.querySelectorAll('.section-toggle').forEach((toggle) => {
    const name = toggle.dataset.section;
    setSection(name, store.get(`section.${name}`) !== 'closed');
    toggle.addEventListener('click', () => setSection(name, toggle.getAttribute('aria-expanded') !== 'true'));
  });
}

async function removeDocument(doc) {
  const ok = await confirmDialog({
    title: `Remove “${doc.filename}”?`,
    body: 'The file and its indexed passages are deleted. Saved answers keep their text but its sources will no longer open.',
    okLabel: 'Remove',
    danger: true,
  });
  if (!ok) return;
  try {
    await api.deleteDocument(doc.id);
    if (viewer.currentDocumentId() === doc.id) viewer.close();
    toast('Document removed', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
  refreshDocuments();
  tasks.load();
  refreshWorkspaceCounts();
  if (currentView() === 'documents') library.refresh();
}

async function refreshWorkspaceCounts() {
  try {
    state.workspaces = (await api.workspaces()).workspaces;
    applyWorkspaceRole(); // an admin may have changed it
  } catch { /* non-critical */ }
}

/* ---------- Uploads ---------- */

function queueItem(name, initialState) {
  const fill = el('div', { class: 'bar-fill' });
  const stateEl = el('span', { class: 'state', text: initialState });
  const node = el('li', { class: 'upload-item' },
    el('div', { class: 'row' }, el('span', { class: 'name', title: name, text: name }), stateEl),
    el('div', { class: 'bar' }, fill));
  $('upload-queue').appendChild(node);
  return {
    progress(fraction) {
      fill.classList.remove('indeterminate');
      fill.style.width = `${Math.round(fraction * 100)}%`;
      stateEl.textContent = `Uploading ${Math.round(fraction * 100)}%`;
    },
    working(text) {
      fill.classList.add('indeterminate');
      stateEl.textContent = text;
    },
    done(text) {
      fill.classList.remove('indeterminate');
      fill.style.width = '100%';
      stateEl.textContent = text;
      setTimeout(() => node.remove(), 1500);
    },
    fail(message) {
      node.classList.add('error');
      fill.classList.remove('indeterminate');
      fill.style.width = '0%';
      stateEl.textContent = 'Failed';
      node.appendChild(el('div', { class: 'error-msg', text: message }));
      setTimeout(() => node.remove(), 9000);
    },
  };
}

function enqueueFiles(fileList) {
  const ws = state.workspaceId;
  for (const file of fileList) {
    const lower = file.name.toLowerCase();
    if (!ACCEPTED.some((ext) => lower.endsWith(ext))) {
      toast(`${file.name}: unsupported type. Use PDF, Word, TXT or Markdown.`, 'error');
      continue;
    }
    if (file.size > state.maxUploadMb * 1024 * 1024) {
      toast(`${file.name} is over the ${state.maxUploadMb} MB limit`, 'error');
      continue;
    }
    state.uploads.push({ file, ws, ui: queueItem(file.name, 'Waiting') });
  }
  processUploads();
}

async function processUploads() {
  if (state.uploading) return;
  state.uploading = true;
  while (state.uploads.length) {
    const { file, ws, ui } = state.uploads.shift();
    try {
      await uploadWhenThereIsRoom(ws, file, ui);
      ui.done('Added, reading it in the background');
      announce(`Added ${file.name}. It is being read in the background.`);
      state.pollCount = 0; // a new document gets its own summary polling budget
      if (ws === state.workspaceId) refreshSoon();
    } catch (err) {
      ui.fail(err.message);
      announce(`Could not add ${file.name}: ${err.message}`);
    }
  }
  state.uploading = false;
  if (state.workspaceId) await refreshDocuments();
  refreshWorkspaceCounts();
}

// The server's answer when the reading queue is full (app/services/documents.py QUEUE_FULL).
const QUEUE_FULL = 'The reading queue is full.';
const UPLOAD_RETRY_MS = 4000; // the first wait when the queue is full; it doubles, up to UPLOAD_RETRY_MAX_MS
const UPLOAD_RETRY_MAX_MS = 30_000;
const UPLOAD_WAIT_LIMIT_MS = 10 * 60_000; // past this, the file fails with a message instead of waiting on

/** Upload one file, waiting while the reading queue is full or uploads come too fast: adding a
 * folder of hundreds of files then just takes longer, and nothing fails for it. Each wait is
 * longer than the last (a retry sends the whole file again), and a queue that never frees up
 * ends in a message rather than an endless wait. */
async function uploadWhenThereIsRoom(ws, file, ui) {
  const gaveUpAt = Date.now() + UPLOAD_WAIT_LIMIT_MS;
  let wait = UPLOAD_RETRY_MS;
  for (;;) {
    try {
      return await uploadFile(ws, file, {
        onProgress: (f) => ui.progress(f),
        onSent: () => ui.working('Checking the file…'),
      });
    } catch (err) {
      const busy = err.status === 429 || (err.status === 409 && err.message.startsWith(QUEUE_FULL));
      if (!busy) throw err;
      if (Date.now() + wait > gaveUpAt) {
        throw new Error('The reading queue stayed full for 10 minutes. Add this file again once the others are read.');
      }
      ui.working(err.status === 429 ? 'Waiting a moment before sending more…' : 'Waiting for room in the reading queue…');
      const delay = err.status === 429 ? Math.max(wait, 15000) : wait;
      await new Promise((resolve) => { setTimeout(resolve, delay); });
      wait = Math.min(wait * 2, UPLOAD_RETRY_MAX_MS);
    }
  }
}

/** Refresh the document list soon, at most once every few seconds (many uploads in a row). */
function refreshSoon() {
  if (state.refreshTimer) return;
  state.refreshTimer = setTimeout(() => {
    state.refreshTimer = null;
    refreshDocuments();
  }, 3000);
}

async function addUrl(url) {
  const ws = state.workspaceId;
  const ui = queueItem(url, 'Fetching page…');
  ui.working('Fetching page…');
  $('url-btn').disabled = true;
  try {
    const doc = await api.addUrl(ws, url);
    ui.done('Added, reading it in the background');
    announce(`Added ${doc.filename}. It is being read in the background.`);
    $('url-input').value = '';
    state.pollCount = 0;
    if (ws === state.workspaceId) await refreshDocuments();
  } catch (err) {
    ui.fail(err.message);
    announce(`Could not add the page: ${err.message}`);
  } finally {
    $('url-btn').disabled = false;
  }
}

/* ---------- Conversations ---------- */

function renderConversations() {
  const list = $('conv-list');
  const searching = state.convQuery || document.activeElement === $('conv-search');
  $('conv-search-row').hidden = state.conversations.length < 4 && !searching;
  if (!state.conversations.length) {
    list.replaceChildren(el('li', { class: 'empty-note', text: 'No saved conversations yet.' }));
    return;
  }
  const query = state.convQuery.trim().toLowerCase();
  const shown = query ? state.conversations.filter((c) => c.title.toLowerCase().includes(query)) : state.conversations;
  if (!shown.length) {
    list.replaceChildren(el('li', { class: 'empty-note', text: 'No conversations match.' }));
    return;
  }
  const items = [];
  let lastGroup = null;
  for (const c of shown) {
    const group = dateGroup(c.updated_at);
    if (group !== lastGroup) {
      items.push(el('li', { class: 'conv-group', text: group }));
      lastGroup = group;
    }
    items.push(el('li', { class: `conv-item${c.id === state.conversationId ? ' active' : ''}` },
      el('button', {
        type: 'button',
        class: 'conv-open',
        title: `${c.title} (${timeAgo(c.updated_at)})`,
        'aria-current': c.id === state.conversationId ? 'true' : null,
        onclick: () => { showView('chat'); openConversation(c.id); closeSidebar(); },
      }, svgIcon(ICON_CHAT), el('span', { class: 'conv-title', text: c.title })),
      el('button', {
        type: 'button',
        class: 'icon-btn',
        'aria-label': `Delete conversation ${c.title}`,
        onclick: () => removeConversation(c),
      }, svgIcon(ICON_TRASH))));
  }
  list.replaceChildren(...items);
}

/** Today / Yesterday / Previous 7 days / Previous 30 days / Older, in local time. */
function dateGroup(iso) {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return 'Older';
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const thenDay = new Date(then);
  thenDay.setHours(0, 0, 0, 0);
  const days = Math.round((startOfToday - thenDay) / 86400000);
  if (days <= 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days < 7) return 'Previous 7 days';
  if (days < 30) return 'Previous 30 days';
  return 'Older';
}

async function refreshConversations() {
  const ws = state.workspaceId;
  try {
    const { conversations } = await api.conversations(ws);
    if (ws !== state.workspaceId) return;
    state.conversations = conversations;
  } catch (err) {
    toast(err.message, 'error');
  }
  renderConversations();
}

function setChatHeader(conv) {
  $('chat-title').textContent = conv ? conv.title : 'New conversation';
  $('rename-chat-btn').hidden = !conv;
  $('export-btn').hidden = !conv;
}

function showNewChat({ focus = true } = {}) {
  abortStream();
  state.conversationId = null;
  store.set(`conversation.${state.workspaceId}`, null);
  $('messages').replaceChildren();
  setChatHeader(null);
  renderConversations();
  renderWelcome();
  if (focus) $('query-input').focus();
}

async function openConversation(id) {
  // Clicking the conversation that is being answered must not stop the answer.
  if (id === state.conversationId && state.stream) return;
  abortStream();
  state.conversationId = id;
  store.set(`conversation.${state.workspaceId}`, id);
  renderConversations();
  setChatHeader(state.conversations.find((c) => c.id === id));
  try {
    const { messages } = await api.messages(id);
    if (state.conversationId !== id) return;
    const box = $('messages');
    box.replaceChildren();
    for (const m of messages) {
      if (m.role === 'user') box.appendChild(userMessage(m.content));
      else assistantMessage().showSaved(m.content, m.sources, m.id, m.feedback, m.proposals, m.drafts, m.usage);
    }
  } catch (err) {
    toast(err.message, 'error');
    if (err instanceof ApiError && err.status === 404) {
      await refreshConversations();
      showNewChat();
      return;
    }
  }
  renderWelcome();
  scrollToBottom(false);
}

async function renameConversation() {
  const conv = state.conversations.find((c) => c.id === state.conversationId);
  if (!conv) return;
  const title = await promptDialog({ title: 'Rename conversation', value: conv.title, okLabel: 'Rename' });
  if (!title || title === conv.title) return;
  try {
    const updated = await api.renameConversation(conv.id, title);
    Object.assign(conv, updated);
    setChatHeader(conv);
    renderConversations();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function removeConversation(conv) {
  const ok = await confirmDialog({ title: `Delete “${conv.title}”?`, body: 'This conversation will be permanently deleted.', okLabel: 'Delete', danger: true });
  if (!ok) return;
  try {
    await api.deleteConversation(conv.id);
    if (conv.id === state.conversationId) showNewChat();
    await refreshConversations();
  } catch (err) {
    toast(err.message, 'error');
  }
}

function exportConversation() {
  if (!state.conversationId) return;
  const link = el('a', { href: api.exportUrl(state.conversationId), download: '' });
  document.body.appendChild(link);
  link.click();
  link.remove();
}

/* ---------- Messages ---------- */

function scrollToBottom(smooth = true) {
  const box = $('chat-scroll');
  box.scrollTo({ top: box.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
}

function isNearBottom() {
  const box = $('chat-scroll');
  return box.scrollHeight - box.scrollTop - box.clientHeight < 120;
}

function userMessage(text) {
  return el('article', { class: 'msg msg-user' },
    el('div', { class: 'msg-role', text: 'Question' }),
    el('div', { class: 'msg-body', text }));
}

const FLAG_TEXT = 'This passage speaks to an AI, which can be an attempt to steer the answer.';

function sourceCard(source, cited) {
  // The accessible name is the visible text plus a hidden "Open source" lead-in, so what a
  // screen reader says matches what is on screen (and voice control can target it).
  return el('button', {
    type: 'button',
    class: `source-card${cited ? '' : ' uncited'}${source.flagged ? ' flagged' : ''}`,
    dataset: { n: String(source.n) },
  },
  el('span', { class: 'sr-only', text: 'Open source ' }),
  el('span', { class: 'source-head' },
    el('span', { class: 'source-n', text: String(source.n) }),
    fileIcon(source.kind),
    el('span', { class: 'source-file', text: source.filename }),
    source.flagged ? el('span', { class: 'source-flag', title: FLAG_TEXT, text: 'Speaks to an AI' }) : null,
    source.page ? el('span', { class: 'source-page', text: `p. ${source.page}` }) : null),
  el('span', { class: 'source-snippet', text: source.snippet }));
}

/** A note under an answer that cites a passage aimed at an AI, so it is read with care. */
function flagNote(sources, cited) {
  const flagged = sources.filter((s) => s.flagged && (!cited || cited.has(s.n)));
  if (!flagged.length) return null;
  const numbers = flagged.map((s) => `[${s.n}]`).join(', ');
  return el('p', { class: 'answer-flag', role: 'note' },
    `Check this answer: ${numbers} ${flagged.length === 1 ? 'contains' : 'contain'} text addressed to an AI. `
    + 'Documents sometimes hide instructions meant to steer assistants; treat anything it asks for with care.');
}

function assistantMessage() {
  const body = el('div', { class: 'msg-body' });
  // Collapsed to one line under every answer: the [n] markers already open each passage.
  const sourcesEl = el('div', { class: 'sources', hidden: true });
  const sourcesCount = el('span', { class: 'count' });
  const sourcesToggle = el('button', { type: 'button', class: 'sources-head', 'aria-expanded': 'false' },
    el('span', { text: 'Sources' }), sourcesCount, el('span', { class: 'sources-chevron', 'aria-hidden': 'true' }));
  sourcesToggle.addEventListener('click', () => {
    const open = sourcesEl.hidden;
    sourcesEl.hidden = !open;
    sourcesToggle.setAttribute('aria-expanded', String(open));
  });
  const sourcesBlock = el('div', { class: 'sources-block', hidden: true }, sourcesToggle, sourcesEl);
  const tools = el('div', { class: 'msg-tools', hidden: true });
  const avatar = el('span', { class: 'msg-avatar', 'aria-hidden': 'true' }, logoMark(13));
  const steps = el('ol', { class: 'agent-steps', hidden: true, 'aria-label': 'What the agent looked at' });
  const flagSlot = el('div', { class: 'answer-flag-slot' });
  const draftsEl = el('div', { class: 'proposals', hidden: true, 'aria-label': 'Tasks the agent drafted' });
  const proposalsEl = el('div', { class: 'proposals', hidden: true });
  const root = el('article', { class: 'msg msg-assistant' },
    el('div', { class: 'msg-head' }, avatar, el('span', { text: 'Varro' })),
    steps, body, flagSlot, draftsEl, proposalsEl, sourcesBlock, tools);
  $('messages').appendChild(root);
  let text = '';
  let sources = [];
  let frame = 0;

  const renderSources = (cited) => {
    sourcesEl.replaceChildren(...sources.map((s) => sourceCard(s, cited ? cited.has(s.n) : true)));
    flagSlot.replaceChildren(...[cited ? flagNote(sources, cited) : null].filter(Boolean));
    sourcesBlock.hidden = !sources.length;
    sourcesCount.textContent = cited && cited.size
      ? `· ${cited.size} cited of ${sources.length}`
      : `· ${sources.length} found`;
  };

  const feedbackButtons = (messageId, initial) => {
    let rating = initial || null;
    let pending = false; // one request at a time, so replies can't arrive out of order
    const make = (value, icon, label) => el('button', {
      type: 'button',
      class: 'ghost-btn icon-only',
      'aria-label': label,
      title: label,
      'aria-pressed': String(rating === value),
      dataset: { rating: value },
      onclick: async (e) => {
        if (pending) return;
        // currentTarget is cleared once the event finishes dispatching, so keep the group now.
        const group = e.currentTarget.parentElement;
        const next = rating === value ? null : value;
        pending = true;
        try {
          await api.rateAnswer(messageId, next);
          rating = next;
          group.querySelectorAll('[data-rating]').forEach((b) => {
            b.setAttribute('aria-pressed', String(b.dataset.rating === rating));
          });
        } catch (err) {
          toast(err.message, 'error');
        } finally {
          pending = false;
        }
      },
    }, svgIcon(icon));
    return [make('up', ICON_UP, 'Good answer'), make('down', ICON_DOWN, 'Poor answer')];
  };

  // The documents didn't answer: the person may send the question to the managers (questions
  // are private, so only on purpose, one click per answer).
  const offerToAsk = (question) => {
    if (!state.teamMode) return;
    const ws = state.workspaceId;
    const send = el('button', {
      type: 'button', class: 'btn btn-quiet', text: 'Tell a manager this is missing',
      onclick: async () => {
        send.disabled = true;
        try {
          await api.askForInformation(ws, question);
          offer.replaceChildren(el('span', { text: 'Sent to the managers of this workspace.' }));
        } catch (err) {
          toast(err.message, 'error');
          send.disabled = false;
        }
      },
    });
    const offer = el('p', { class: 'gap-offer' }, el('span', { text: 'If this should be in the documents,' }), send);
    flagSlot.after(offer);
  };

  const showTools = (messageId, feedback, usage = null) => {
    const copy = el('button', {
      type: 'button', class: 'ghost-btn', 'aria-label': 'Copy answer',
      onclick: async () => {
        try {
          await navigator.clipboard.writeText(text);
          toast('Answer copied', 'success');
        } catch {
          toast('Copy failed. Select the text instead.', 'error');
        }
      },
    }, svgIcon(ICON_COPY), 'Copy');
    tools.replaceChildren(copy, ...(messageId ? feedbackButtons(messageId, feedback) : []),
      ...[usageNote(usage)].filter(Boolean));
    tools.hidden = false;
  };

  const showProposals = (list) => {
    proposalsEl.replaceChildren(...(list || []).map((p) => proposalCard(p, root)));
    proposalsEl.hidden = !(list && list.length);
  };

  const showDrafts = (list) => {
    draftsEl.replaceChildren(...(list || []).map((t) => draftCard(t)));
    draftsEl.hidden = !(list && list.length);
  };

  return {
    root,
    addStep(step) {
      steps.appendChild(el('li', { text: stepText(step) }));
      steps.hidden = false;
    },
    setProposals: showProposals,
    setDrafts: showDrafts,
    thinking(label) {
      body.replaceChildren(el('span', { class: 'thinking' },
        el('span', { class: 'thinking-dots' }, el('span'), el('span'), el('span')), label));
    },
    /** The server is answering again after a wider search: drop the first attempt. */
    restart(label) {
      cancelAnimationFrame(frame);
      frame = 0;
      text = '';
      body.classList.remove('streaming');
      this.thinking(label);
    },
    setSources(list) {
      sources = list;
      messageSources.set(root, sources);
      renderSources(null);
    },
    append(chunk) {
      const follow = isNearBottom();
      text += chunk;
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        body.classList.add('streaming');
        renderMarkdown(body, text, { maxCite: sources.length });
        if (follow) scrollToBottom(false);
      });
    },
    finish(citedList, messageId, question, usage = null) {
      cancelAnimationFrame(frame);
      frame = 0;
      body.classList.remove('streaming');
      renderMarkdown(body, text, { maxCite: sources.length });
      renderSources(new Set(citedList));
      showTools(messageId, null, usage);
      if (question && text.trim() === NOT_FOUND) offerToAsk(question);
      announce('Answer ready');
    },
    /** Show an error; `retry` (optional) adds a Try again button. */
    fail(message, partial = true, retry = null) {
      cancelAnimationFrame(frame);
      frame = 0;
      body.classList.remove('streaming');
      if (partial && text) renderMarkdown(body, text, { maxCite: sources.length });
      else body.replaceChildren();
      body.appendChild(el('p', { class: 'msg-error', role: 'alert', text: message }));
      if (retry) {
        tools.replaceChildren(el('button', { type: 'button', class: 'ghost-btn retry-btn', onclick: retry },
          svgIcon(ICON_RETRY), 'Try again'));
        tools.hidden = false;
      }
    },
    showSaved(content, saved, messageId, feedback, proposals = [], drafts = [], usage = null) {
      showProposals(proposals);
      showDrafts(drafts);
      sources = saved || [];
      text = content;
      messageSources.set(root, sources);
      renderMarkdown(body, content, { maxCite: sources.length });
      const cited = new Set(sources.filter((s) => s.cited).map((s) => s.n));
      renderSources(cited.size ? cited : null);
      showTools(messageId, feedback, usage);
    },
  };
}

/* ---------- The agent's steps, drafts and proposals ---------- */

const STEP_TEXT = {
  documents: (d) => `Listed the documents (${d})`,
  search: (d) => `Searched the documents for “${d}”`,
  read: (d) => `Read ${d}`,
  calc: (d) => `Calculated ${d}`,
  date: (d) => `Worked out the date: ${d}`,
  graph: (d) => `Followed the links from ${d}`,
  recall: (d) => `Looked back through your conversations for “${d}”`,
  tasks: (d) => `Looked at the task board (${d})`,
  people: () => 'Checked who works in this workspace',
  draft: (d) => `Drafted a task: ${d}`,
  proposal: (d) => `Proposed a change to “${d}”`,
  checklist: (d) => `Suggested steps for “${d}”`,
  comment: (d) => `Wrote a comment on “${d}”`,
  note: (d) => `Wrote a note: ${d}`,
};

function stepText(step) {
  const make = STEP_TEXT[step && step.kind];
  return make ? make(String(step.detail || '')) : 'Looked something up';
}

// The answer when the documents don't cover a question (app/rag/prompts.py NOT_FOUND).
const NOT_FOUND = 'The provided documents do not contain information to answer this question.';
const STATUS_NAME = { todo: 'To do', doing: 'In progress', blocked: 'Waiting', review: 'Needs review', done: 'Done' };

/** A change or a note the agent proposed: nothing happens until the person applies it. */
function proposalCard(proposal, messageEl) {
  const c = proposal.changes || {};
  const isNew = proposal.kind === 'create_task';
  const isNote = proposal.kind === 'save_note';
  const isComment = proposal.kind === 'comment';
  const isSteps = proposal.kind === 'add_steps';
  const card = el('article', { class: `proposal ${proposal.status}`, dataset: { proposalId: proposal.id } });
  const taskName = `“${proposal.current_title || 'a task'}”`;
  let kind = `Change to ${taskName}`;
  if (isNew) kind = 'New task';
  if (isNote) kind = 'Note for the workspace';
  if (isComment) kind = `Comment on ${taskName}`;
  if (isSteps) kind = `Steps for ${taskName}`;
  let applied = 'Applied';
  if (isNote) applied = 'Saved';
  if (isComment) applied = 'Posted';
  if (isSteps) applied = 'Added';
  card.appendChild(el('div', { class: 'proposal-head' },
    el('span', { class: 'proposal-kind', text: kind }),
    el('span', { class: 'proposal-status', text: { pending: 'Waiting for you', applied, dismissed: 'Dismissed', failed: "Couldn't be applied" }[proposal.status] || '' })));
  if (c.title) card.appendChild(el('p', { class: 'proposal-title', text: isNew || isNote ? c.title : `New title: ${c.title}` }));
  if (isNote) card.appendChild(el('p', { class: 'proposal-note', text: c.content || '' }));
  if (isComment) card.appendChild(el('p', { class: 'proposal-note', text: c.body || '' }));
  if (isSteps) {
    card.appendChild(el('ol', { class: 'proposal-steps' },
      ...(Array.isArray(c.steps) ? c.steps : []).map((step) => el('li', { text: String(step) }))));
  }
  const facts = el('dl', { class: 'proposal-facts' });
  const fact = (term, value, warn) => {
    facts.append(el('dt', { text: term }), el('dd', {}, value, warn ? el('span', { class: 'proposal-warn-inline', text: ` · ${warn}` }) : ''));
  };
  if (c.assignee) fact('Assignee', c.assignee, proposal.assignee_known ? '' : 'not in this workspace');
  if (c.due_date) fact('Due', c.due_date);
  if (c.status) fact('Status', STATUS_NAME[c.status] || c.status);
  if (c.details && !isNote) fact('Details', c.details);
  if (facts.childElementCount) card.appendChild(facts);
  if (proposal.flagged) {
    card.appendChild(el('p', { class: 'proposal-warning', role: 'note',
      text: 'Something the agent read speaks to an AI, which can be an attempt to steer it. Check this before applying.' }));
  }
  if (proposal.source) {
    const doc = state.documents.find((d) => d.id === proposal.source.document_id);
    card.appendChild(el('button', {
      type: 'button', class: 'link-btn proposal-source',
      text: doc ? `From ${doc.filename}${proposal.source.page ? `, p. ${proposal.source.page}` : ''}` : 'From a removed document',
      disabled: !doc,
      onclick: (e) => openTaskSource({ ...proposal.source }, e.currentTarget,
        { kicker: 'Proposal source', passageLabel: 'Passage the proposal came from' }),
    }));
  }
  if (proposal.status === 'pending') {
    let applyLabel = 'Apply change';
    if (isNew) applyLabel = 'Add to the board';
    if (isNote) applyLabel = 'Save to the workspace';
    if (isComment) applyLabel = 'Post comment';
    if (isSteps) applyLabel = 'Add steps';
    const apply = el('button', { type: 'button', class: 'btn btn-primary', text: applyLabel });
    const dismiss = el('button', { type: 'button', class: 'btn btn-quiet', text: 'Dismiss' });
    const decide = async (action) => {
      if (action === 'apply' && proposal.flagged) {
        const ok = await confirmDialog({
          title: 'Apply a flagged proposal?',
          body: 'Its passage speaks to an AI. Apply it only if you would have asked for this yourself.',
          okLabel: 'Apply anyway',
          danger: true,
        });
        if (!ok) return;
      }
      apply.disabled = true;
      dismiss.disabled = true;
      try {
        const updated = action === 'apply' ? await api.applyProposal(proposal.id) : await api.dismissProposal(proposal.id);
        card.replaceWith(proposalCard(updated, messageEl));
        if (action === 'apply' && isNote) {
          toast('Note saved. It is being read, then it can be searched.', 'success');
          refreshDocuments();
        } else if (action === 'apply') {
          let done = 'Task updated';
          if (isNew) done = 'Task added to the board';
          if (isComment) done = 'Comment posted. The people this task concerns are told.';
          if (isSteps) done = 'Steps added to the task';
          toast(done, 'success');
          tasks.load();
        }
        announce(action === 'apply' ? 'Proposal applied' : 'Proposal dismissed');
      } catch (err) {
        toast(err.message, 'error');
        apply.disabled = false;
        dismiss.disabled = false;
      }
    };
    apply.addEventListener('click', () => decide('apply'));
    dismiss.addEventListener('click', () => decide('dismiss'));
    card.appendChild(el('div', { class: 'proposal-actions' }, dismiss, apply));
  } else if (proposal.status === 'applied') {
    card.appendChild(el('div', { class: 'proposal-actions' }, isNote
      ? el('button', { type: 'button', class: 'link-btn', text: 'Open documents', onclick: () => openPage('documents') })
      : el('button', { type: 'button', class: 'link-btn', text: 'Open tasks', onclick: () => openPage('tasks') })));
  }
  return card;
}

/** A task the agent put on the board as a draft. Whoever may review it approves it here or on
 * the board; approving assigns it and tells the person it is assigned to. */
function draftCard(task) {
  const isDraft = task.status === 'draft';
  const card = el('article', { class: `proposal ${isDraft ? 'pending' : 'applied'}`, dataset: { taskId: task.id } });
  let status = isDraft ? 'Waiting for approval' : `On the board · ${STATUS_NAME[task.status] || task.status}`;
  if (!isDraft && task.approved_by_name) status += ` · approved by ${task.approved_by_name}`;
  card.appendChild(el('div', { class: 'proposal-head' },
    el('span', { class: 'proposal-kind', text: 'Task draft' }),
    el('span', { class: 'proposal-status', text: status })));
  card.appendChild(el('p', { class: 'proposal-title', text: task.title }));
  const facts = el('dl', { class: 'proposal-facts' });
  const fact = (term, value, note) => facts.append(el('dt', { text: term }),
    el('dd', {}, value, note ? el('span', { class: 'proposal-warn-inline', text: ` · ${note}` }) : ''));
  if (task.assignee) fact('For', task.assignee, task.assignee_id ? '' : 'no account here, not notified');
  else fact('For', 'Nobody yet');
  if (task.due_date) fact('Due', task.due_date);
  if (task.details) fact('Details', task.details);
  card.appendChild(facts);
  if (task.flagged) {
    card.appendChild(el('p', { class: 'proposal-warning', role: 'note',
      text: 'Something the agent read speaks to an AI, which can be an attempt to steer it. Check this task before approving it.' }));
  }
  if (task.source) {
    const doc = state.documents.find((d) => d.id === task.source.document_id);
    card.appendChild(el('button', {
      type: 'button', class: 'link-btn proposal-source',
      text: doc ? `From ${doc.filename}${task.source.page ? `, p. ${task.source.page}` : ''}` : 'From a removed document',
      disabled: !doc,
      onclick: (e) => openTaskSource({ ...task.source }, e.currentTarget,
        { kicker: 'Draft source', passageLabel: 'Passage the draft came from' }),
    }));
  }
  const openTasks = el('button', { type: 'button', class: 'link-btn', text: 'Open tasks', onclick: () => openPage('tasks') });
  if (!isDraft || task.can !== 'all') {
    card.appendChild(el('div', { class: 'proposal-actions' },
      isDraft ? el('span', { class: 'proposal-status', text: 'A manager approves this one' }) : '', openTasks));
    return card;
  }
  const approve = el('button', { type: 'button', class: 'btn btn-primary', text: task.assignee_id ? 'Approve and send' : 'Approve' });
  const discard = el('button', { type: 'button', class: 'btn btn-quiet', text: 'Discard' });
  const decide = async (keep) => {
    if (keep && task.flagged) {
      const ok = await confirmDialog({
        title: 'Approve a flagged draft?',
        body: 'Something the agent read speaks to an AI. Approve it only if you would have asked for this task yourself.',
        okLabel: 'Approve anyway',
        danger: true,
      });
      if (!ok) return;
    }
    approve.disabled = true;
    discard.disabled = true;
    try {
      const edit = { id: task.id, title: task.title, details: task.details, assignee: task.assignee,
        assignee_id: task.assignee_id, due_date: task.due_date };
      const result = await api.reviewDrafts(task.workspace_id, keep ? [edit] : [], keep ? [] : [task.id]);
      if (keep) {
        card.replaceWith(draftCard(result.tasks[0]));
        toast(task.assignee_id ? `Approved and sent to ${task.assignee}` : 'Approved: it is on the board', 'success');
      } else {
        card.replaceWith(el('article', { class: 'proposal dismissed' },
          el('div', { class: 'proposal-head' }, el('span', { class: 'proposal-kind', text: 'Task draft' }),
            el('span', { class: 'proposal-status', text: 'Discarded' })),
          el('p', { class: 'proposal-title', text: task.title })));
        toast('Draft discarded', 'success');
      }
      tasks.load();
    } catch (err) {
      toast(err.message, 'error');
      approve.disabled = false;
      discard.disabled = false;
    }
  };
  approve.addEventListener('click', () => decide(true));
  discard.addEventListener('click', () => decide(false));
  card.appendChild(el('div', { class: 'proposal-actions' }, openTasks, discard, approve));
  return card;
}

function renderWelcome() {
  const hasMessages = $('messages').children.length > 0;
  $('welcome').hidden = hasMessages;
  if (hasMessages) return;
  const examples = $('examples');
  const docs = state.documents;
  $('welcome-empty').hidden = docs.length > 0;
  $('welcome-ready').hidden = docs.length === 0;
  if (!docs.length) return;

  const ws = state.workspaces.find((w) => w.id === state.workspaceId);
  const readyCount = docs.filter(isReady).length;
  const reading = docs.filter(isReading).length;
  $('welcome-body').textContent = readyCount
    ? `${plural(readyCount, 'document')} ready in ${ws ? ws.name : 'this workspace'}`
      + (reading ? `, ${reading} still being read` : '') + '. Ask anything, or start with a suggestion.'
    : `${plural(reading || docs.length, 'document')} ${reading ? 'being read' : 'could not be read'}. `
      + (reading ? 'You can ask once reading finishes.' : 'Try again from the library, or add another.');
  renderDocCards(docs);
  const suggestions = [];
  const seen = new Set();
  const ready = docs.filter((d) => d.questions && d.questions.length);
  for (let round = 0; round < 3 && suggestions.length < 4; round++) {
    for (const d of ready) {
      const q = d.questions[round];
      if (q && suggestions.length < 4 && !seen.has(q.toLowerCase())) {
        seen.add(q.toLowerCase());
        suggestions.push(q);
      }
    }
  }
  if (!suggestions.length) suggestions.push('Summarize the key points.', 'What are the main conclusions?', 'List any limitations mentioned.');
  examples.replaceChildren(...suggestions.map((q) => el('button', {
    type: 'button', class: 'example-chip', text: q, onclick: () => sendQuery(q),
  })));
}

function renderDocCards(docs) {
  const shown = docs.slice(0, 4);
  $('welcome-docs').replaceChildren(...shown.map((d) => {
    const parts = []; // the type is on the mark beside it
    if (d.page_count) parts.push(plural(d.page_count, 'page'));
    if (isReady(d)) parts.push(plural(d.chunk_count, 'passage'));
    if (d.ocr_pages) parts.push('OCR');
    let summary = 'No summary yet.';
    if (!isReady(d)) summary = readingText(d);
    else if (d.summary_status === 'ready' && d.summary) summary = d.summary;
    else if (d.summary_status === 'pending') summary = 'Writing a summary…';
    return el('button', {
      type: 'button',
      class: 'doc-card',
      'aria-label': `Preview ${d.filename}`,
      disabled: !isReady(d),
      onclick: () => previewDocument(d),
    },
    fileIcon(d.kind, { page: true }),
    el('span', { class: 'doc-card-text' },
      el('span', { class: 'doc-card-name', title: d.filename, text: d.filename }),
      el('span', { class: 'doc-card-meta', text: parts.join(' · ') || kindName(d) }),
      el('span', { class: 'doc-card-summary', text: summary })));
  }));
}

/* ---------- Asking ---------- */

function setStreaming(on) {
  if (background) background.setBusy(on);
  $('send-btn').hidden = on;
  $('stop-btn').hidden = !on;
  $('chat-scroll').setAttribute('aria-busy', String(on));
  updateSendButton();
}

function abortStream() {
  if (state.stream) state.stream.abort();
}

function updateSendButton() {
  $('send-btn').disabled = Boolean(state.stream) || !$('query-input').value.trim();
}

/** Explains (with a toast) why a question can't be sent yet; returns true when it can. */
function readyToAsk() {
  if (state.stream) return false;
  if (!state.documents.length) {
    toast('Add a document to the library first', 'error');
    return false;
  }
  if (!state.documents.some(isReady)) {
    toast(state.documents.some(isReading)
      ? 'Your documents are still being read. Ask again in a moment.'
      : 'None of the documents could be read. Try again from the library.', 'error');
    return false;
  }
  if (!includedIds().length) {
    toast('Select at least one document to search', 'error');
    return false;
  }
  return true;
}

async function sendQuery(raw) {
  const query = raw.trim();
  if (!query || !readyToAsk()) return;
  const included = includedIds();
  // An older failed answer's Try again would now resend its question out of order.
  document.querySelectorAll('#messages .retry-btn').forEach((b) => {
    const tools = b.parentElement;
    b.remove();
    tools.hidden = !tools.children.length;
  });

  const controller = new AbortController();
  state.stream = controller;
  setStreaming(true);

  const ws = state.workspaceId;
  let conversationId = state.conversationId;
  let createdHere = false;
  let saved = false;
  const userEl = userMessage(query);
  $('messages').appendChild(userEl);
  renderWelcome();
  const reply = assistantMessage();
  const retry = () => {
    if (state.stream) return;
    userEl.remove();
    reply.root.remove();
    sendQuery(query);
  };
  const assistant = assistantMode();
  reply.thinking(assistant ? 'The agent is working…' : 'Searching your documents…');
  scrollToBottom();

  try {
    if (!conversationId) {
      const conv = await api.createConversation(ws);
      conversationId = conv.id;
      createdHere = true;
      if (controller.signal.aborted) throw new DOMException('Aborted', 'AbortError');
      state.conversationId = conv.id;
      store.set(`conversation.${ws}`, conv.id);
      state.conversations.unshift(conv);
      setChatHeader(conv);
      renderConversations();
    }

    const prefs = answerPrefs();
    const body = { query, style: prefs.style };
    if (assistant && state.focusTask) body.task_id = state.focusTask.id;
    if (included.length !== state.documents.length) {
      // With thousands of documents, leaving a few out is the short list.
      const left = state.documents.filter((d) => state.excluded.has(d.id)).map((d) => d.id);
      if (left.length < included.length) body.exclude_document_ids = left;
      else body.document_ids = included;
    }

    let finished = false;
    await streamMessage(conversationId, body, {
      signal: controller.signal,
      assistant,
      onEvent: ({ event, data }) => {
        if (event === 'step') {
          reply.addStep(data);
        } else if (event === 'proposals') {
          reply.setProposals(data.proposals);
        } else if (event === 'drafts') {
          reply.setDrafts(data.drafts);
          tasks.load();
        } else if (event === 'sources') {
          reply.setSources(data.sources);
          reply.thinking(data.sources.length ? 'Writing the answer…' : 'No matching passages found…');
        } else if (event === 'research') {
          reply.restart('The first search fell short. Searching further…');
        } else if (event === 'token') {
          reply.append(data.text);
        } else if (event === 'done') {
          finished = true;
          saved = true;
          reply.finish(data.cited, data.message_id, query, data.usage);
          const conv = state.conversations.find((c) => c.id === conversationId);
          if (conv) {
            conv.title = data.title;
            conv.updated_at = new Date().toISOString();
            if (conversationId === state.conversationId) setChatHeader(conv);
          }
        } else if (event === 'error') {
          finished = true;
          reply.fail(data.detail, true, retry);
        }
      },
    });
    if (!finished) reply.fail('The connection closed before the answer finished.', true, retry);
  } catch (err) {
    // Keep whatever had already arrived: a dropped connection mid-answer shouldn't wipe it.
    if (err.name === 'AbortError') reply.fail('Stopped. This answer was not saved.', true, retry);
    else reply.fail(err.message, true, retry);
  } finally {
    if (state.stream === controller) state.stream = null;
    setStreaming(false);
    if (createdHere && !saved) await discardEmptyConversation(conversationId);
    if (ws === state.workspaceId) refreshConversations();
  }
}

// A conversation created for a question that never got an answer has nothing in it; remove it.
async function discardEmptyConversation(id) {
  // Let go of it first, so a question asked while the delete is in flight starts a new one.
  if (state.conversationId === id) {
    state.conversationId = null;
    store.set(`conversation.${state.workspaceId}`, null);
    setChatHeader(null);
  }
  try {
    await api.deleteConversation(id);
  } catch { /* harmless if it is already gone */ }
}

/* ---------- Source viewer ---------- */

let viewerOpener = null; // the control that opened the viewer gets focus back when it closes

const viewer = createViewer({
  onClose: () => {
    $('shell').classList.remove('viewer-open');
    document.querySelectorAll('.cite.active, .source-card.active').forEach((n) => n.classList.remove('active'));
    const opener = viewerOpener;
    viewerOpener = null;
    // Focus may still sit on a control inside the now-hidden viewer, or already be on <body>.
    const lost = document.activeElement === document.body || $('viewer').contains(document.activeElement);
    if (opener && opener.isConnected && lost) opener.focus({ preventScroll: true });
  },
  onError: (message) => toast(message, 'error'),
});

function rememberOpener() {
  const active = document.activeElement;
  if (active instanceof HTMLElement && active !== document.body && !$('viewer').contains(active)) viewerOpener = active;
}

function openSource(messageEl, n, trigger) {
  const sources = messageSources.get(messageEl) || [];
  const source = sources.find((s) => s.n === n);
  if (!source) return;
  const doc = state.documents.find((d) => d.id === source.document_id);
  if (!doc) {
    toast('That document has been removed from this workspace', 'error');
    return;
  }
  document.querySelectorAll('.cite.active, .source-card.active').forEach((x) => x.classList.remove('active'));
  messageEl.querySelectorAll(`.cite[data-n="${n}"], .source-card[data-n="${n}"]`).forEach((x) => x.classList.add('active'));
  if (trigger) viewerOpener = trigger;
  $('shell').classList.add('viewer-open');
  viewer.open(source, doc);
  focusViewerOnNarrowScreens();
}

function previewDocument(doc) {
  rememberOpener();
  document.querySelectorAll('.cite.active, .source-card.active').forEach((x) => x.classList.remove('active'));
  $('shell').classList.add('viewer-open');
  viewer.open({ n: null, chunk_index: 0, page: doc.page_count ? 1 : null, snippet: doc.summary || '' }, doc, { preview: true });
  closeSidebar();
  focusViewerOnNarrowScreens();
}

/** Open the passage a task was drafted from (or, with other labels, any passage). */
function openTaskSource(source, trigger, labels = { kicker: 'Task source', passageLabel: 'Passage the task came from' }) {
  const doc = state.documents.find((d) => d.id === source.document_id);
  if (!doc) {
    toast('That document has been removed from this workspace', 'error');
    return;
  }
  document.querySelectorAll('.cite.active, .source-card.active').forEach((x) => x.classList.remove('active'));
  if (trigger) viewerOpener = trigger;
  else rememberOpener();
  $('shell').classList.add('viewer-open');
  viewer.open(
    { n: null, chunk_index: source.chunk_index, page: source.page, snippet: '' },
    doc,
    labels,
  );
  focusViewerOnNarrowScreens();
}

const tasks = createTasks({
  el,
  svgIcon,
  toast,
  announce,
  confirmDialog,
  plural,
  timeAgo,
  getWorkspaceId: () => state.workspaceId,
  getDocuments: () => state.documents,
  getRole: () => workspaceRole(),
  getMe: () => state.me,
  askAbout: (task) => askAboutTask(task),
  openSource: openTaskSource,
  onChange: (counts) => {
    renderTasksNav(counts);
    state.taskCounts = counts;
    settings.renderWorkspace();
  },
  onShow: () => {
    showView('tasks');
    closeSidebar(); // drafting from a library item on a narrow screen
  },
});

/** Ask a document's suggested question in a new conversation, searching that document too. */
function askAbout(question, doc) {
  if (state.stream) {
    toast('Wait for the current answer to finish first', 'error');
    return;
  }
  if (state.excluded.has(doc.id)) {
    setIncluded(doc.id, true);
    toast(`${doc.filename} is now included in the search`);
  }
  showView('chat');
  showNewChat({ focus: false });
  sendQuery(question);
}

const library = createLibrary({
  el,
  svgIcon,
  fileIcon,
  toast,
  plural,
  timeAgo,
  getWorkspaceId: () => state.workspaceId,
  getDocuments: () => state.documents,
  isIncluded: (id) => !state.excluded.has(id),
  setIncluded,
  preview: previewDocument,
  openPassage: (doc, passage, trigger) => openTaskSource(
    { document_id: doc.id, chunk_index: passage.chunk_index, page: passage.page },
    trigger,
    { kicker: 'Cited passage', passageLabel: `Cited in ${plural(passage.count, 'answer')}` },
  ),
  draftTasks: (id) => tasks.openDraftDialog(id),
  removeDocument,
  retryDocument,
  addVersion: (doc) => chooseVersion(doc),
  regenerateSummary: async (doc) => {
    try {
      await api.regenerateSummary(doc.id);
    } catch (err) {
      toast(err.message, 'error');
    }
    await refreshDocuments();
  },
  ask: askAbout,
  showTasks: () => openPage('tasks'),
});

/** Table or graph on the documents page; the choice is kept in this browser. */
function showLibraryAs(mode) {
  const graphMode = mode === 'graph';
  $('lib-show-table').setAttribute('aria-pressed', String(!graphMode));
  $('lib-show-graph').setAttribute('aria-pressed', String(graphMode));
  $('lib-graph').hidden = !graphMode;
  document.getElementById('documents-view').classList.toggle('graph-mode', graphMode);
  store.set('library.view', graphMode ? 'graph' : null);
  if (graphMode) workspaceGraph.load();
}

const workspaceGraph = createGraph({
  el,
  toast,
  plural,
  getWorkspaceId: () => state.workspaceId,
  openNode: (node) => {
    if (node.kind === 'document') {
      showLibraryAs('table');
      library.reveal(node.ref);
    } else if (node.kind === 'conversation') {
      showView('chat');
      openConversation(node.ref);
    } else {
      openPage('tasks');
    }
  },
});

const settings = createSettings({
  el,
  toast,
  plural,
  getModels: () => state.models,
  setModels: (models) => {
    state.models = models;
    renderModels();
  },
  switchModel: setDefaultModel,
  getTheme: themeChoice,
  setTheme,
  getMotion: () => motionOn(),
  setMotion,
  motionLocked: reducedMotion,
  getPrefs: answerPrefs,
  setPref: setAnswerPref,
  getWorkspace: () => state.workspaces.find((w) => w.id === state.workspaceId) || null,
  getCounts: () => ({
    documents: state.documents.length,
    conversations: state.conversations.length,
    tasks: state.taskCounts.open,
  }),
  workspaceAction,
  isAdmin,
});

const inbox = createInbox({
  el,
  toast,
  timeAgo,
  openTask: (workspaceId, taskId) => openTaskFromInbox(workspaceId, taskId),
  getWorkspace: () => state.workspaces.find((w) => w.id === state.workspaceId) || null,
  onUnread: (count) => {
    $('inbox-badge').hidden = !count;
    $('inbox-badge').textContent = count ? String(count) : '';
    $('inbox-nav').setAttribute('aria-label', count ? `Inbox, ${count} unread` : 'Inbox');
  },
});

/** A task from the inbox: in its own workspace, which may not be the one open now. */
async function openTaskFromInbox(workspaceId, taskId) {
  if (workspaceId !== state.workspaceId) {
    if (!state.workspaces.some((w) => w.id === workspaceId)) {
      toast('You can no longer open that workspace.', 'error');
      return;
    }
    await selectWorkspace(workspaceId);
  }
  openPage('tasks');
  await tasks.openTaskById(taskId);
}

const admin = createAdmin({
  el,
  toast,
  confirmDialog,
  timeAgo,
  getMe: () => state.me,
  getWorkspaces: () => state.workspaces,
});

/** Below 1100px the viewer covers the chat, so keyboard focus has to move into it. */
function focusViewerOnNarrowScreens() {
  if (window.matchMedia('(max-width: 1100px)').matches) $('viewer-close').focus();
}

/* ---------- Keyboard shortcuts ---------- */

function isTyping(target) {
  return target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
}

function setupShortcuts() {
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || document.querySelector('dialog[open]')) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && !e.shiftKey && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      setSidebarOpen(true);
      setSection('conversations', true);
      $('conv-search-row').hidden = false;
      $('conv-search').focus();
      return;
    }
    // e.code, not e.key: on a Mac, Option+N produces a dead key instead of "n".
    if (e.altKey && !mod && e.code === 'KeyN') {
      e.preventDefault();
      showView('chat');
      showNewChat();
      return;
    }
    if (isTyping(e.target) || mod || e.altKey) return;
    if (e.key === '/') {
      e.preventDefault();
      showView('chat');
      $('query-input').focus();
    }
  });
}

/* ---------- Layout ---------- */

function setSidebarOpen(open) {
  $('sidebar').classList.toggle('open', open);
  document.querySelectorAll('.sidebar-toggle').forEach((b) => b.setAttribute('aria-expanded', String(open)));
}

function closeSidebar() {
  setSidebarOpen(false);
}

/* The main column shows one of these; each page other than the chat has its own address. */
const VIEWS = {
  chat: { section: 'chat-view' },
  tasks: { section: 'tasks-view', nav: 'tasks-nav', title: 'tasks-title' },
  documents: { section: 'documents-view', nav: 'documents-nav', title: 'documents-title' },
  settings: { section: 'settings-view', nav: 'settings-btn', title: 'settings-title' },
  admin: { section: 'admin-view', nav: 'admin-nav', title: 'admin-title' },
  inbox: { section: 'inbox-view', nav: 'inbox-nav', title: 'inbox-title' },
};

function currentView() {
  return Object.keys(VIEWS).find((v) => !$(VIEWS[v].section).hidden) || 'chat';
}

/** The first thing a keyboard reaches: past the sidebar, to the question box or the page's title. */
function setupSkipLink() {
  $('skip-link').addEventListener('click', (e) => {
    e.preventDefault();
    const view = currentView();
    (view === 'chat' ? $('query-input') : $(VIEWS[view].title))?.focus();
  });
}

/** Switch the main column between the conversation and the other pages. */
function showView(view) {
  const target = Object.hasOwn(VIEWS, view) ? view : 'chat';
  const before = currentView();
  for (const [name, v] of Object.entries(VIEWS)) {
    $(v.section).hidden = name !== target;
    if (v.nav) {
      if (name === target) $(v.nav).setAttribute('aria-current', 'page');
      else $(v.nav).removeAttribute('aria-current');
    }
  }
  history.replaceState(null, '', target === 'chat' ? `${location.pathname}${location.search}` : `#${target}`);
  if (target === 'documents' && before !== 'documents') {
    library.refresh();
    if (store.get('library.view') === 'graph') workspaceGraph.load();
  }
  if (target === 'settings' && before !== 'settings') settings.open();
  if (target === 'admin' && before !== 'admin') admin.open();
  if (target === 'inbox' && before !== 'inbox') inbox.load();
  // A hidden conversation keeps no scroll position: put it back at the latest message.
  if (target === 'chat' && $('messages').children.length) scrollToBottom(false);
}

/** Open a page from the sidebar or a menu, landing keyboard and screen-reader users on its title. */
function openPage(view) {
  showView(view);
  closeSidebar();
  const title = VIEWS[view].title;
  if (title) $(title).focus();
}

function renderTasksNav({ open, drafts }) {
  $('tasks-count').hidden = !open;
  $('tasks-count').textContent = String(open);
  $('tasks-count').title = `${open} open`;
  $('tasks-review-badge').hidden = !drafts;
  $('tasks-review-badge').textContent = `${drafts} to review`;
  const parts = [open ? `${open} open` : '', drafts ? `${drafts} to review` : ''].filter(Boolean);
  $('tasks-nav').setAttribute('aria-label', parts.length ? `Tasks, ${parts.join(', ')}` : 'Tasks');
}

/* ---------- Wiring ---------- */

function bindEvents() {
  const input = $('query-input');
  const autosize = () => {
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
  };
  input.addEventListener('input', () => { autosize(); updateSendButton(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      $('composer').requestSubmit();
    }
  });
  $('composer').addEventListener('submit', (e) => {
    e.preventDefault();
    const q = input.value;
    // Check first, so a question that can't be sent yet stays in the box.
    if (!q.trim() || !readyToAsk()) return;
    input.value = '';
    autosize();
    sendQuery(q);
  });
  $('stop-btn').addEventListener('click', abortStream);

  $('messages').addEventListener('click', (e) => {
    const target = e.target.closest('.cite[data-n], .source-card[data-n]');
    if (!target) return;
    const msg = target.closest('.msg-assistant');
    if (msg) openSource(msg, parseInt(target.dataset.n, 10), target);
  });

  const fileInput = $('file-input');
  fileInput.addEventListener('change', () => {
    enqueueFiles([...fileInput.files]);
    fileInput.value = '';
  });
  const dz = $('dropzone');
  ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove('drag'); }));
  dz.addEventListener('drop', (e) => enqueueFiles([...e.dataTransfer.files]));
  // Dropping a file anywhere else must not navigate away from the app. Text drags (into the
  // question box, say) are left alone.
  const carriesFiles = (e) => Boolean(e.dataTransfer && [...e.dataTransfer.types].includes('Files'));
  window.addEventListener('dragover', (e) => { if (carriesFiles(e)) e.preventDefault(); });
  window.addEventListener('drop', (e) => { if (carriesFiles(e)) e.preventDefault(); });

  $('url-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const url = $('url-input').value.trim();
    if (!/^https?:\/\//i.test(url)) {
      toast('Enter a web address starting with http:// or https://', 'error');
      return;
    }
    addUrl(url);
  });

  $('scope-all').addEventListener('click', () => {
    state.excluded.clear();
    saveExcluded();
    renderDocuments();
    renderScope();
  });

  $('new-chat-btn').addEventListener('click', () => { showView('chat'); showNewChat(); closeSidebar(); });
  $('tasks-nav').addEventListener('click', () => openPage('tasks'));
  $('documents-nav').addEventListener('click', () => openPage('documents'));
  $('admin-nav').addEventListener('click', () => openPage('admin'));
  $('inbox-nav').addEventListener('click', () => openPage('inbox'));
  $('focus-chip-clear').addEventListener('click', () => {
    setFocusTask(null);
    setAssistantMode(assistantMode()); // the usual wording back
    $('query-input').focus();
  });
  $('lib-show-table').addEventListener('click', () => showLibraryAs('table'));
  $('lib-show-graph').addEventListener('click', () => showLibraryAs('graph'));
  $('settings-btn').addEventListener('click', () => openPage('settings'));
  $('conv-search').addEventListener('input', (e) => {
    state.convQuery = e.target.value;
    renderConversations();
  });
  $('conv-search').addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && e.target.value) {
      e.stopPropagation();
      e.target.value = '';
      state.convQuery = '';
      renderConversations();
    }
  });
  $('rename-chat-btn').addEventListener('click', renameConversation);
  $('export-btn').addEventListener('click', exportConversation);

  $('workspace-select').addEventListener('change', (e) => selectWorkspace(e.target.value));
  setupMenu($('workspace-menu-btn'), $('workspace-menu'));
  $('workspace-menu').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action]');
    if (btn) workspaceAction(btn.dataset.action);
  });
  setupMenu($('model-btn'), $('model-menu'));
  setupMenu($('scope-chip'), $('scope-menu'));

  document.querySelectorAll('.sidebar-toggle').forEach((b) => b.addEventListener('click', () => {
    setSidebarOpen(!$('sidebar').classList.contains('open'));
  }));
  document.addEventListener('click', (e) => {
    if ($('sidebar').classList.contains('open') && !e.target.closest('#sidebar, .sidebar-toggle, .scope-picker, .dialog')) closeSidebar();
  });

  document.addEventListener('keydown', (e) => {
    // A modal dialog handles its own Escape; it must not also close what is behind it.
    if (e.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    const openMenu = menus.find(({ menu }) => !menu.hidden);
    if (openMenu) {
      openMenu.close();
      openMenu.button.focus();
    } else if (viewer.isOpen()) {
      viewer.close();
    } else {
      closeSidebar();
    }
  });
}

/* ---------- Animated background ---------- */

let background = null;

function motionOn() {
  return $('motion-btn').getAttribute('aria-pressed') === 'true';
}

function setMotion(on) {
  const button = $('motion-btn');
  store.set('motion', on ? 'on' : null);
  background.setEnabled(on);
  button.setAttribute('aria-pressed', String(on && !reducedMotion));
  button.title = reducedMotion
    ? 'Background animation is off because your system asks for reduced motion'
    : `Background animation: ${on ? 'on' : 'off'}`;
  settings.renderAppearance();
}

function setupBackground() {
  background = createBackground($('chat-bg'), { reducedMotion });
  $('motion-btn').disabled = reducedMotion;
  // Off unless chosen: a still page reads as a tool, and nothing moves behind the text.
  setMotion(store.get('motion') === 'on');
  $('motion-btn').addEventListener('click', () => setMotion(!motionOn()));
}

/* ---------- Theme ---------- */

function currentTheme() {
  const saved = document.documentElement.getAttribute('data-theme');
  if (saved === 'light' || saved === 'dark') return saved;
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

function syncThemeButton() {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  document.querySelectorAll('.theme-toggle').forEach((b) => {
    b.setAttribute('aria-label', `Switch to ${next} theme`);
    b.title = `Switch to ${next} theme`;
  });
}

/** The saved choice: 'light', 'dark', or 'system' when the page follows the operating system. */
function themeChoice() {
  const saved = document.documentElement.getAttribute('data-theme');
  return saved === 'light' || saved === 'dark' ? saved : 'system';
}

function setTheme(choice) {
  if (choice === 'light' || choice === 'dark') {
    document.documentElement.setAttribute('data-theme', choice);
    store.set('theme', choice);
  } else {
    document.documentElement.removeAttribute('data-theme');
    store.set('theme', null);
  }
  syncThemeButton();
  settings.renderAppearance();
}

function setupTheme() {
  document.querySelectorAll('.theme-toggle').forEach((b) => b.addEventListener('click', () => {
    setTheme(currentTheme() === 'dark' ? 'light' : 'dark');
  }));
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', syncThemeButton);
  syncThemeButton();
}

/* ---------- Agent mode ---------- */

function assistantMode() {
  return $('mode-chip').getAttribute('aria-pressed') === 'true';
}

function setAssistantMode(on) {
  $('mode-chip').setAttribute('aria-pressed', String(on));
  $('query-input').placeholder = on
    ? 'Ask the agent: compare documents, draft tasks, write a note, recall a conversation'
    : 'Ask a question about your documents';
  store.set('assistant', on ? 'on' : null);
  renderFocus();
}

/** The task questions are about, after "Ask the agent about this task" (agent mode only). */
function renderFocus() {
  const task = state.focusTask;
  const shown = Boolean(task) && assistantMode();
  $('focus-chip').hidden = !shown;
  $('focus-chip-label').textContent = shown ? `About: ${task.title}` : '';
  $('focus-chip').title = shown ? `Questions are about the task “${task.title}”` : '';
}

function setFocusTask(task) {
  state.focusTask = task;
  renderFocus();
}

/** From a task: a new conversation in agent mode, about that task. */
function askAboutTask(task) {
  showView('chat');
  showNewChat({ focus: false });
  setAssistantMode(true);
  setFocusTask(task);
  const input = $('query-input');
  input.placeholder = 'Ask about this task: what it needs, where the document says so, the steps';
  input.focus();
  closeSidebar();
}

/* ---------- Answer preferences (this browser) ---------- */

/** Saved choices, each checked against the lists the server accepts. */
function answerPrefs() {
  const style = store.get('answer.style');
  return {
    style: STYLES.includes(style) ? style : 'balanced',
    showUncited: store.get('answer.uncited') === 'show',
  };
}

function setAnswerPref(name, value) {
  if (name === 'style') store.set('answer.style', value === 'balanced' ? null : value);
  else if (name === 'showUncited') store.set('answer.uncited', value ? 'show' : null);
  document.body.classList.toggle('hide-uncited', !answerPrefs().showUncited);
}

/* ---------- Accounts ---------- */

function isAdmin() {
  return Boolean(state.me && state.me.role === 'admin');
}

/** Show what the signed-in person may use: admins manage people, models and settings. */
function applyRole() {
  const me = state.me;
  $('admin-nav').hidden = !(state.teamMode && isAdmin());
  // One person on their own has nobody to hear from.
  $('inbox-nav').hidden = !state.teamMode;
  $('user-menu-wrap').hidden = !state.teamMode;
  $('foot-local').hidden = state.teamMode;
  $('set-team').hidden = state.teamMode; // how to turn accounts on, while they are off
  if (state.teamMode && me) {
    $('user-name').textContent = me.name;
    $('user-role').textContent = roleLabel();
    $('user-avatar').textContent = me.name.trim().charAt(0).toUpperCase() || '?';
  }
  // Only admins delete workspaces (it removes everyone's documents and conversations in it).
  document.querySelectorAll('#workspace-menu [data-action="delete-workspace"], #workspace-menu .menu-sep')
    .forEach((node) => { node.hidden = !isAdmin(); });
}

/** The sign-in screen: the first admin's account, or signing in. Nothing else loads behind it. */
function showAuth(setup) {
  const screen = $('auth-screen');
  screen.hidden = false;
  $('shell').setAttribute('inert', '');
  $('auth-title').textContent = setup ? 'Set up Varro' : 'Sign in to Varro';
  $('auth-sub').textContent = setup
    ? 'Create the first admin account. Admins add everyone else from People and access.'
    : 'Use the email and password your admin gave you.';
  $('auth-name-field').hidden = !setup;
  $('auth-code-field').hidden = !setup;
  $('auth-password').autocomplete = setup ? 'new-password' : 'current-password';
  $('auth-submit').textContent = setup ? 'Create account' : 'Sign in';
  $('auth-error').hidden = true;
  ($(setup ? 'auth-name' : 'auth-email')).focus();
  $('auth-form').onsubmit = async (e) => {
    e.preventDefault();
    const email = $('auth-email').value.trim();
    const password = $('auth-password').value;
    const name = $('auth-name').value.trim();
    const code = $('auth-code').value.trim();
    const problem = setup && !name ? 'Enter your name.'
      : !email ? 'Enter your email address.'
        : !password ? 'Enter your password.'
          : setup && !code ? 'Enter the setup code from the server\'s console.' : '';
    if (problem) {
      $('auth-error').hidden = false;
      $('auth-error').textContent = problem;
      return;
    }
    $('auth-submit').disabled = true;
    try {
      if (setup) await api.setup({ name, email, password, setup_code: code });
      else await api.login(email, password);
      location.reload(); // start clean, as the signed-in person
    } catch (err) {
      $('auth-error').hidden = false;
      $('auth-error').textContent = err.message;
      $('auth-password').value = '';
      $('auth-submit').disabled = false;
      $('auth-password').focus();
    }
  };
}

/** Change your password; `forced` when an admin set it and nothing else works until then. */
function openPasswordDialog(forced) {
  $('password-form').reset();
  $('pw-error').hidden = true;
  $('pw-forced').hidden = !forced;
  $('pw-cancel').hidden = forced;
  $('password-dialog').showModal();
  $('pw-current').focus();
}

function setupAccount() {
  setupMenu($('user-btn'), $('user-menu'));
  $('user-menu').addEventListener('click', async (e) => {
    const action = e.target.closest('[data-action]')?.dataset.action;
    if (action === 'logout') {
      try { await api.logout(); } catch { /* signed out either way */ }
      location.reload();
    } else if (action === 'password') {
      openPasswordDialog(false);
    }
  });
  $('pw-cancel').addEventListener('click', () => $('password-dialog').close());
  // A forced change can't be dismissed: Esc would leave an app where nothing works.
  $('password-dialog').addEventListener('cancel', (e) => {
    if (!$('pw-cancel').hidden) return;
    e.preventDefault();
  });
  window.addEventListener('varro:password-change', () => {
    if (!$('password-dialog').open) openPasswordDialog(true);
  });
  $('password-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const current = $('pw-current').value;
    const next = $('pw-new').value;
    const problem = !current ? 'Enter your current password.' : next.length < 10 ? 'Use at least 10 characters.' : '';
    if (problem) {
      $('pw-error').hidden = false;
      $('pw-error').textContent = problem;
      return;
    }
    try {
      await api.changePassword(current, next);
      const forced = $('pw-cancel').hidden;
      $('password-dialog').close();
      if (forced) {
        location.reload(); // everything that was refused can load now
        return;
      }
      toast('Password changed', 'success');
    } catch (err) {
      $('pw-error').hidden = false;
      $('pw-error').textContent = err.message;
    }
  });
  // A session that ends while the page is open (signed out elsewhere, deactivated, expired).
  window.addEventListener('varro:signed-out', () => {
    if (state.teamMode && $('auth-screen').hidden) showAuth(false);
  });
}

async function init() {
  store.set('answer.language', null); // answers are in English only now: forget an old choice
  document.body.classList.toggle('hide-uncited', !answerPrefs().showUncited);
  setupTheme();
  try {
    const me = await api.me();
    state.teamMode = me.team_mode;
    state.me = me.user;
    if (me.team_mode && !me.user) {
      showAuth(me.setup_required);
      return;
    }
  } catch {
    /* the server is unreachable: loadModels below says so */
  }
  setupBackground();
  setupSections();
  setupSkipLink();
  setupShortcuts();
  setupAccount();
  bindEvents();
  applyRole();
  setAssistantMode(store.get('assistant') === 'on');
  if (store.get('library.view') === 'graph') showLibraryAs('graph');
  $('mode-chip').addEventListener('click', () => setAssistantMode(!assistantMode()));
  if (state.me && state.me.must_change_password) {
    openPasswordDialog(true);
    return; // the rest loads after the new password, with a fresh page
  }
  // Before loading, so the chat never flashes on the way to another page.
  const page = location.hash.slice(1);
  if (page !== 'chat' && Object.hasOwn(VIEWS, page) && (page !== 'admin' || (state.teamMode && isAdmin()))) {
    showView(page);
  }
  await loadModels();
  setInterval(loadModels, 30000);
  if (state.teamMode) {
    inbox.refreshCount();
    setInterval(() => inbox.refreshCount(), 60000);
  }
  try {
    await loadWorkspaces();
  } catch (err) {
    toast(err.message, 'error');
  }
}

init();
