/* Varro RAG: the documents page. Every document in the workspace in one sortable table, with
 * its summary, the passages answers cite most, and its tasks.
 *
 * Filenames, summaries and passages come from documents and the model, so they are only ever
 * set with textContent.
 */
import { api } from './api.js';

const $ = (id) => document.getElementById(id);

const KIND_NAME = { pdf: 'PDF', docx: 'Word', txt: 'Text', md: 'Markdown', url: 'Web page' };
const ICON_EYE = 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z';
const ICON_TASKS = 'M10 6h10M10 12h10M10 18h10M3.5 6l1.5 1.5L7.5 5M3.5 12l1.5 1.5 2.5-2.5M3.5 18l1.5 1.5 2.5-2.5';
const ICON_TRASH = 'M3 6h18M8 6V4h8v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6';
const ICON_CHEVRON = 'm9 6 6 6-6 6';
const ICON_RETRY = 'M3 12a9 9 0 1 0 3-6.7M3 4v5h5';
const ICON_VERSION = 'M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M12 18v-6M9 15l3-3 3 3';

/** Sortable columns, and whether each starts largest (or newest) first when chosen. */
const DESC_FIRST = { name: false, passages: true, cited: true, tasks: true, added: true };

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

/** Documents whose name (or web address) contains every word of the query, ignoring case. */
export function filterDocuments(docs, query) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return docs.slice();
  return docs.filter((d) => {
    const haystack = `${d.filename} ${d.source_url || ''}`.toLowerCase();
    return words.every((w) => haystack.includes(w));
  });
}

function sortValue(doc, key, usage) {
  const u = usage.get(doc.id);
  if (key === 'passages') return doc.chunk_count;
  if (key === 'cited') return u ? u.answers : 0;
  if (key === 'tasks') return u ? u.open_tasks + u.drafts : 0;
  if (key === 'added') return doc.created_at;
  return doc.filename;
}

/** A sorted copy. Ties fall back to the name, so the order never jumps between renders. */
export function sortDocuments(docs, { key, dir }, usage = new Map()) {
  const sign = dir === 'desc' ? -1 : 1;
  const byName = (a, b) => a.filename.localeCompare(b.filename, undefined, { sensitivity: 'base', numeric: true });
  return docs.slice().sort((a, b) => {
    if (key === 'name') return sign * byName(a, b) || (a.id < b.id ? -1 : 1);
    const va = sortValue(a, key, usage);
    const vb = sortValue(b, key, usage);
    if (va !== vb) return sign * (va < vb ? -1 : 1);
    return byName(a, b) || (a.id < b.id ? -1 : 1);
  });
}

/** What kind of document this is, as people say it; a note the agent wrote says so. */
export function kindName(doc) {
  return doc.origin === 'note' ? 'Note' : KIND_NAME[doc.kind] || 'Document';
}

const PAGE = 100; // table rows drawn at a time: thousands of rows at once would be slow

/** A document is read in the background: queued, processing, then ready or failed. */
export function isReady(doc) {
  return (doc.status || 'ready') === 'ready';
}

export function isReading(doc) {
  return doc.status === 'queued' || doc.status === 'processing';
}

/** What to show for a document that isn't ready yet ('' once it is). */
export function readingText(doc) {
  if (isReading(doc)) return doc.progress || 'Waiting to be read';
  if (doc.status === 'failed') return 'Could not be read';
  return '';
}

/** One line about the whole library: documents, pages, passages and how many are searched. */
export function librarySummary(docs, includedCount, plural) {
  if (!docs.length) return '';
  const pages = docs.reduce((n, d) => n + (d.page_count || 0), 0);
  const passages = docs.reduce((n, d) => n + d.chunk_count, 0);
  const parts = [plural(docs.length, 'document')];
  if (pages) parts.push(plural(pages, 'page'));
  parts.push(plural(passages, 'passage'));
  parts.push(includedCount === docs.length ? 'all searched' : `${includedCount} searched`);
  const reading = docs.filter(isReading).length;
  if (reading) parts.push(`${reading} being read`);
  return parts.join(' · ');
}

/** Only http(s) addresses become links: a stored address is never trusted to be one. */
export function safeHttpUrl(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  } catch {
    return null;
  }
}

export function createLibrary({
  el,
  svgIcon,
  fileIcon,
  toast,
  plural,
  timeAgo,
  getWorkspaceId,
  getDocuments,
  isIncluded,
  setIncluded,
  preview,
  openPassage,
  draftTasks,
  removeDocument,
  retryDocument,
  addVersion,
  regenerateSummary,
  ask,
  showTasks,
}) {
  const state = {
    limit: PAGE, // rows shown; "Show more" adds a page
    query: '',
    sort: { key: 'added', dir: 'desc' },
    expanded: new Set(),
    usage: new Map(),
    usageFailed: false,
    loadSeq: 0,
    drawn: '', // what the table last showed, to skip redraws that change nothing
  };

  /* ---------- Usage (citations and tasks) ---------- */

  async function loadUsage() {
    const ws = getWorkspaceId();
    const seq = ++state.loadSeq;
    if (!ws) return;
    try {
      const { documents } = await api.documentUsage(ws);
      if (seq !== state.loadSeq || ws !== getWorkspaceId()) return; // a newer load or another workspace
      state.usage = new Map(documents.map((u) => [u.document_id, u]));
      state.usageFailed = false;
    } catch {
      if (seq !== state.loadSeq) return;
      state.usageFailed = true;
    }
    render();
  }

  /* ---------- Rendering ---------- */

  function numberCell(value, title, extraClass = '') {
    return el('td', { class: `num ${extraClass}`.trim(), title }, value);
  }

  function citedCell(doc) {
    const u = state.usage.get(doc.id);
    if (!u) return numberCell(state.usageFailed ? '–' : '…', state.usageFailed ? 'Usage could not be loaded' : 'Loading');
    if (!u.answers) return el('td', { class: 'num faint' }, '0');
    return numberCell(String(u.answers), `Cited in ${plural(u.answers, 'answer')} (${plural(u.citations, 'passage')})`);
  }

  function tasksCell(doc) {
    const u = state.usage.get(doc.id);
    if (!u) return el('td', { class: 'num faint' }, '…');
    const cell = el('td', { class: 'num' });
    if (!u.open_tasks && !u.drafts) {
      cell.classList.add('faint');
      cell.textContent = '0';
      return cell;
    }
    cell.appendChild(el('span', { title: `${u.open_tasks} open` }, String(u.open_tasks)));
    if (u.drafts) cell.appendChild(el('span', { class: 'lib-review', text: `${u.drafts} to review` }));
    return cell;
  }

  function metaLine(doc) {
    const parts = []; // the type is on the mark beside the name
    if (doc.page_count) parts.push(plural(doc.page_count, 'page'));
    const size = formatBytes(doc.size_bytes);
    if (size) parts.push(size);
    if (doc.ocr_pages) parts.push('OCR');
    const meta = el('span', { class: 'lib-meta', text: parts.join(' · ') });
    const reading = readingText(doc);
    if (reading) {
      meta.appendChild(el('span', { class: doc.status === 'failed' ? 'failed' : 'pending', text: ` · ${reading}` }));
    } else if (doc.summary_status === 'pending') {
      meta.appendChild(el('span', { class: 'pending', text: ' · Summarizing…' }));
    }
    if (doc.status === 'failed' && doc.error) {
      meta.appendChild(el('span', { class: 'lib-error', text: doc.error }));
    }
    return meta;
  }

  /** Preview and draft for a document that is ready; Retry for one that failed. */
  function rowActions(doc) {
    const remove = el('button', {
      type: 'button', class: 'icon-btn small delete needs-member', dataset: { role: 'delete' },
      'aria-label': `Remove ${doc.filename}`, title: 'Remove',
      onclick: () => removeDocument(doc),
    }, svgIcon(ICON_TRASH));
    const removable = doc.can_remove !== false; // managers, or whoever added it
    if (doc.status === 'failed') {
      return [el('button', {
        type: 'button', class: 'icon-btn small needs-member', dataset: { role: 'retry' },
        'aria-label': `Try reading ${doc.filename} again`, title: 'Try again',
        onclick: (e) => {
          e.currentTarget.disabled = true;
          retryDocument(doc);
        },
      }, svgIcon(ICON_RETRY)), removable ? remove : null];
    }
    if (!isReady(doc)) return removable ? [remove] : [];
    // A file someone may replace gets a new version (a web page or a note is added again instead).
    const versioned = removable && doc.kind !== 'url' && doc.origin !== 'note';
    const version = versioned ? el('button', {
      type: 'button', class: 'icon-btn small needs-member', dataset: { role: 'version' },
      'aria-label': `Upload a new version of ${doc.filename}`, title: 'Upload a new version',
      onclick: () => addVersion(doc),
    }, svgIcon(ICON_VERSION)) : null;
    return [
      el('button', {
        type: 'button', class: 'icon-btn small', dataset: { role: 'preview' },
        'aria-label': `Preview ${doc.filename}`, title: 'Preview',
        onclick: (e) => preview(doc, e.currentTarget),
      }, svgIcon(ICON_EYE)),
      el('button', {
        type: 'button', class: 'icon-btn small needs-member', dataset: { role: 'draft' },
        'aria-label': `Draft tasks from ${doc.filename}`, title: 'Draft tasks',
        onclick: () => draftTasks(doc.id),
      }, svgIcon(ICON_TASKS)),
      version,
      removable ? remove : null,
    ];
  }

  function row(doc) {
    const included = isIncluded(doc.id);
    const expanded = state.expanded.has(doc.id);
    const detailId = `lib-detail-${doc.id}`;
    const tr = el('tr', { class: `lib-row${included ? '' : ' excluded'}${expanded ? ' open' : ''}`, dataset: { docId: doc.id } });
    const check = el('input', {
      type: 'checkbox',
      class: 'doc-check',
      dataset: { role: 'include' },
      checked: included,
      'aria-label': `Include ${doc.filename} when searching`,
      onchange: (e) => setIncluded(doc.id, e.target.checked),
    });
    const toggle = el('button', {
      type: 'button',
      class: 'lib-name-btn',
      dataset: { role: 'details' },
      'aria-expanded': String(expanded),
      'aria-controls': expanded ? detailId : undefined,
      onclick: () => {
        if (state.expanded.has(doc.id)) state.expanded.delete(doc.id);
        else state.expanded.add(doc.id);
        render();
      },
    },
    el('span', { class: 'lib-chevron', 'aria-hidden': 'true' }, svgIcon(ICON_CHEVRON, 12)),
    fileIcon(doc.kind),
    el('span', { class: 'lib-name-text' },
      el('span', { class: 'lib-name', title: doc.filename, text: doc.filename }),
      metaLine(doc)));

    tr.append(
      el('td', { class: 'lib-check' }, check),
      el('th', { scope: 'row', class: 'lib-name-cell' }, toggle),
      isReady(doc) ? numberCell(String(doc.chunk_count), undefined, 'col-wide') : numberCell('–', undefined, 'col-wide faint'),
      citedCell(doc),
      tasksCell(doc),
      el('td', { class: 'lib-added col-wide', title: new Date(doc.created_at).toLocaleString() }, timeAgo(doc.created_at)),
      el('td', { class: 'lib-actions' }, el('span', { class: 'lib-actions-inner' }, ...rowActions(doc))),
    );
    const rows = [tr];
    if (expanded) rows.push(detailRow(doc, detailId));
    return rows;
  }

  function detailRow(doc, id) {
    const u = state.usage.get(doc.id);
    const summary = el('div', { class: 'lib-block' }, el('h3', { class: 'lib-label', text: 'Summary' }));
    if (!isReady(doc)) {
      summary.appendChild(el('p', {
        class: 'lib-muted',
        text: doc.status === 'failed'
          ? 'This document could not be read, so it is not searched. Try again, or remove it.'
          : 'The summary comes once the document has been read.',
      }));
    } else if (doc.summary_status === 'ready' && doc.summary) {
      summary.appendChild(el('p', { class: 'lib-summary-text', text: doc.summary }));
    } else if (doc.summary_status === 'pending') {
      summary.appendChild(el('p', { class: 'lib-muted', text: 'Writing a summary…' }));
    } else {
      summary.appendChild(el('p', {
        class: 'lib-muted',
        text: doc.summary_status === 'failed' ? 'The summary could not be generated.' : 'No summary yet.',
      }));
      summary.appendChild(el('button', {
        type: 'button', class: 'link-btn needs-member', text: 'Generate summary', dataset: { role: 'summarize' },
        onclick: async (e) => {
          e.currentTarget.disabled = true;
          e.currentTarget.textContent = 'Generating…';
          await regenerateSummary(doc);
        },
      }));
    }
    if (doc.questions && doc.questions.length) {
      summary.appendChild(el('h3', { class: 'lib-label', text: 'Questions to ask' }));
      summary.appendChild(el('ul', { class: 'lib-questions' }, ...doc.questions.map((q, i) => el('li', {},
        el('button', {
          type: 'button', class: 'lib-question', text: q, dataset: { role: `question-${i}` }, onclick: () => ask(q, doc),
        })))));
    }

    const cited = el('div', { class: 'lib-block' }, el('h3', { class: 'lib-label', text: 'Most cited passages' }));
    if (!u) {
      cited.appendChild(el('p', { class: 'lib-muted', text: state.usageFailed ? 'Citations could not be loaded.' : 'Loading…' }));
    } else if (!u.top_passages.length) {
      cited.appendChild(el('p', { class: 'lib-muted', text: 'No answer has cited this document yet.' }));
    } else {
      cited.appendChild(el('ol', { class: 'lib-passages' }, ...u.top_passages.map((p) => el('li', {},
        el('button', {
          type: 'button',
          class: 'lib-passage',
          dataset: { role: `passage-${p.chunk_index}` },
          onclick: (e) => openPassage(doc, p, e.currentTarget),
        },
        el('span', { class: 'lib-passage-head' },
          el('span', { text: p.page ? `p. ${p.page}` : `Passage ${p.chunk_index + 1}` }),
          el('span', { class: 'lib-passage-count', text: `cited ${p.count}×` })),
        el('span', { class: 'lib-passage-text', text: p.snippet || 'Open the passage' }))))));
    }

    const facts = el('dl', { class: 'lib-facts' });
    const fact = (term, ...value) => facts.append(el('dt', { text: term }), el('dd', {}, ...value));
    fact('Added', new Date(doc.created_at).toLocaleString());
    if (u) {
      fact('Cited', u.answers ? `${plural(u.answers, 'answer')}, last ${timeAgo(u.last_cited_at)}` : 'Not yet');
      const taskText = [u.open_tasks ? `${u.open_tasks} open` : '', u.drafts ? `${u.drafts} to review` : ''].filter(Boolean).join(', ');
      fact('Tasks', taskText || 'None', taskText ? ' ' : '',
        taskText ? el('button', {
          type: 'button', class: 'link-btn', text: 'Open tasks', dataset: { role: 'open-tasks' }, onclick: showTasks,
        }) : '');
    }
    if (doc.ocr_pages) fact('OCR', `${plural(doc.ocr_pages, 'scanned page')}; highlights there are close, not exact`);
    const web = doc.kind === 'url' ? safeHttpUrl(doc.source_url) : null;
    const links = el('p', { class: 'lib-links' },
      web ? el('a', { class: 'link-btn', href: web, target: '_blank', rel: 'noopener noreferrer', text: 'Open the web page' }) : '',
      el('a', { class: 'link-btn', href: api.downloadUrl(doc.id), text: 'Download the original' }));
    const actions = el('div', { class: 'lib-detail-actions' },
      isReady(doc) ? el('button', {
        type: 'button', class: 'btn', text: 'Preview', dataset: { role: 'detail-preview' },
        onclick: (e) => preview(doc, e.currentTarget),
      }) : '',
      isReady(doc) ? el('button', {
        type: 'button', class: 'btn needs-member', text: 'Draft tasks', dataset: { role: 'detail-draft' },
        onclick: () => draftTasks(doc.id),
      }) : '',
      doc.status === 'failed' ? el('button', {
        type: 'button', class: 'btn needs-member', text: 'Try again', dataset: { role: 'detail-retry' },
        onclick: (e) => {
          e.currentTarget.disabled = true;
          retryDocument(doc);
        },
      }) : '',
      doc.can_remove === false ? '' : el('button', {
        type: 'button', class: 'btn danger-text needs-member', text: 'Remove', dataset: { role: 'detail-remove' },
        onclick: () => removeDocument(doc),
      }));
    const side = el('div', { class: 'lib-block' }, el('h3', { class: 'lib-label', text: 'Details' }), facts, links, actions);

    return el('tr', { class: 'lib-detail', dataset: { docId: doc.id } },
      el('td', { colspan: '7', id }, el('div', { class: 'lib-detail-grid' }, summary, cited, side)));
  }

  function renderHead() {
    for (const th of document.querySelectorAll('#lib-table thead th[data-sort]')) {
      const key = th.dataset.sort;
      const active = state.sort.key === key;
      th.setAttribute('aria-sort', active ? (state.sort.dir === 'asc' ? 'ascending' : 'descending') : 'none');
      th.querySelector('button').classList.toggle('active', active);
    }
    const select = $('lib-sort');
    const value = `${state.sort.key}-${state.sort.dir}`;
    // A header can pick an order the menu doesn't list (oldest name first, say): show it as such.
    select.value = [...select.options].some((o) => o.value === value) ? value : '';
  }

  function render() {
    const docs = getDocuments();
    const ids = new Set(docs.map((d) => d.id));
    for (const id of state.expanded) if (!ids.has(id)) state.expanded.delete(id);
    const key = JSON.stringify([
      docs, [...state.usage], [...state.expanded], state.query, state.sort, state.usageFailed,
      docs.map((d) => isIncluded(d.id)), state.limit,
    ]);
    if (key === state.drawn) return;
    state.drawn = key;
    const table = $('lib-table');
    const rows = $('lib-rows');
    // Rebuilding the rows drops keyboard focus: note which control had it and put it back.
    const active = rows.contains(document.activeElement) ? document.activeElement : null;
    const focusDoc = active?.closest('[data-doc-id]')?.dataset.docId;
    const focusRole = active?.dataset.role;

    $('lib-empty').hidden = docs.length > 0;
    $('lib-toolbar').hidden = docs.length === 0;
    const included = docs.filter((d) => isIncluded(d.id)).length;
    $('lib-summary').textContent = librarySummary(docs, included, plural);

    const shown = sortDocuments(filterDocuments(docs, state.query), state.sort, state.usage);
    table.hidden = shown.length === 0;
    $('lib-none').hidden = !(docs.length && !shown.length);
    if (docs.length && !shown.length) $('lib-none').textContent = `No documents match “${state.query.trim()}”.`;
    renderHead();
    // Thousands of rows at once would be slow to draw: a page at a time, searching covers the rest.
    rows.replaceChildren(...shown.slice(0, state.limit).flatMap(row));
    const hiddenRows = shown.length - Math.min(shown.length, state.limit);
    $('lib-more').hidden = hiddenRows === 0;
    if (hiddenRows) {
      $('lib-more-text').textContent = `Showing ${state.limit} of ${shown.length}.`;
      $('lib-more-btn').textContent = `Show ${Math.min(PAGE, hiddenRows)} more`;
    }
    if (focusDoc && focusRole) {
      rows.querySelector(`[data-doc-id="${CSS.escape(focusDoc)}"] [data-role="${focusRole}"]`)?.focus();
    }
  }

  /* ---------- Wiring ---------- */

  function bind() {
    const search = $('lib-search');
    search.addEventListener('input', () => {
      state.query = search.value;
      state.limit = PAGE;
      render();
    });
    $('lib-more-btn').addEventListener('click', () => {
      state.limit += PAGE;
      render();
    });
    search.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && search.value) {
        e.stopPropagation();
        search.value = '';
        state.query = '';
        render();
      }
    });
    $('lib-sort').addEventListener('change', (e) => {
      const [key, dir] = e.target.value.split('-');
      if (!Object.hasOwn(DESC_FIRST, key)) return;
      state.sort = { key, dir: dir === 'asc' ? 'asc' : 'desc' };
      render();
    });
    for (const th of document.querySelectorAll('#lib-table thead th[data-sort]')) {
      const key = th.dataset.sort;
      th.querySelector('button').addEventListener('click', () => {
        if (state.sort.key === key) state.sort.dir = state.sort.dir === 'asc' ? 'desc' : 'asc';
        else state.sort = { key, dir: DESC_FIRST[key] ? 'desc' : 'asc' };
        render();
      });
    }
  }

  bind();

  return {
    render,
    /** Reload citation and task counts, then redraw. Called when the page opens or data changes. */
    refresh: loadUsage,
    /** Open a document's details in the table and bring it into view (from the graph). */
    reveal(id) {
      state.expanded.add(id);
      render();
      const button = document.querySelector(`#lib-rows [data-doc-id="${CSS.escape(id)}"] [data-role="details"]`);
      button?.scrollIntoView({ block: 'center' });
      button?.focus({ preventScroll: true });
    },
    /** A new workspace starts with nothing expanded, no stale counts and no filter. */
    reset() {
      state.expanded.clear();
      state.usage = new Map();
      state.usageFailed = false;
      state.loadSeq += 1;
      state.drawn = '';
      state.query = '';
      state.limit = PAGE;
      $('lib-search').value = '';
    },
  };
}
