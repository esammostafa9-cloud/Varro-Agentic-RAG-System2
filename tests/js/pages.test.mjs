// Run with: node --test tests/js/pages.test.mjs
// The documents and settings pages' pure helpers. Importing either module touches no DOM.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { describeEntry, generatePassword } from '../../static/js/admin.js';
import { degrees, fit, layout, relax, visible } from '../../static/js/graph.js';
import { describeNotification, dueText } from '../../static/js/inbox.js';
import { formatDate } from '../../static/js/tasks.js';
import {
  filterDocuments, formatBytes, isReading, isReady, librarySummary, readingText, safeHttpUrl, sortDocuments,
} from '../../static/js/library.js';
import {
  describeServer, parseBoundedInt, providerStatus, SEARCH_FIELDS, STYLES,
} from '../../static/js/settings.js';

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const doc = (id, filename, extra = {}) => ({
  id, filename, chunk_count: 1, page_count: null, created_at: '2026-01-01T00:00:00', source_url: null, ...extra,
});

test('sizes read like a file browser', () => {
  assert.equal(formatBytes(0), '0 B');
  assert.equal(formatBytes(1023), '1023 B');
  assert.equal(formatBytes(1536), '1.5 KB');
  assert.equal(formatBytes(20 * 1024 * 1024), '20 MB');
  assert.equal(formatBytes(-1), '');
  assert.equal(formatBytes(Number.NaN), '');
});

test('the filter matches every word of the name or address, ignoring case', () => {
  const docs = [
    doc('a', 'Annual Report 2025.pdf'),
    doc('b', 'rider_safety.pdf'),
    doc('c', 'Kestrel blog', { source_url: 'https://kestrel.example/blog/safety' }),
  ];
  assert.deepEqual(filterDocuments(docs, '').map((d) => d.id), ['a', 'b', 'c']);
  assert.deepEqual(filterDocuments(docs, '  REPORT  2025 ').map((d) => d.id), ['a']);
  assert.deepEqual(filterDocuments(docs, 'safety').map((d) => d.id), ['b', 'c']);
  assert.deepEqual(filterDocuments(docs, 'safety blog').map((d) => d.id), ['c']);
  assert.deepEqual(filterDocuments(docs, 'nothing'), []);
});

test('sorting by name is natural and ignores case', () => {
  const docs = [doc('1', 'report 10.pdf'), doc('2', 'Report 2.pdf'), doc('3', 'appendix.pdf')];
  const names = (key, dir) => sortDocuments(docs, { key, dir }).map((d) => d.filename);
  assert.deepEqual(names('name', 'asc'), ['appendix.pdf', 'Report 2.pdf', 'report 10.pdf']);
  assert.deepEqual(names('name', 'desc'), ['report 10.pdf', 'Report 2.pdf', 'appendix.pdf']);
});

test('sorting by usage reads the counts, and ties fall back to the name', () => {
  const docs = [doc('a', 'b.pdf'), doc('b', 'a.pdf'), doc('c', 'c.pdf')];
  const usage = new Map([
    ['a', { answers: 3, open_tasks: 0, drafts: 0 }],
    ['b', { answers: 3, open_tasks: 1, drafts: 2 }],
  ]);
  const ids = (key) => sortDocuments(docs, { key, dir: 'desc' }, usage).map((d) => d.id);
  assert.deepEqual(ids('cited'), ['b', 'a', 'c']); // a.pdf before b.pdf on the tie; c has no usage yet
  assert.deepEqual(ids('tasks'), ['b', 'a', 'c']);
});

test('sorting by date and passages, and never in place', () => {
  const docs = [
    doc('old', 'x.pdf', { created_at: '2026-01-01T00:00:00', chunk_count: 9 }),
    doc('new', 'y.pdf', { created_at: '2026-03-01T00:00:00', chunk_count: 2 }),
  ];
  assert.deepEqual(sortDocuments(docs, { key: 'added', dir: 'desc' }).map((d) => d.id), ['new', 'old']);
  assert.deepEqual(sortDocuments(docs, { key: 'passages', dir: 'asc' }).map((d) => d.id), ['new', 'old']);
  assert.deepEqual(docs.map((d) => d.id), ['old', 'new']);
});

test('the overview line counts pages and passages and says what is searched', () => {
  const docs = [doc('a', 'a.pdf', { page_count: 5, chunk_count: 5 }), doc('b', 'b.txt', { chunk_count: 2 })];
  assert.equal(librarySummary(docs, 2, plural), '2 documents · 5 pages · 7 passages · all searched');
  assert.equal(librarySummary(docs, 1, plural), '2 documents · 5 pages · 7 passages · 1 searched');
  assert.equal(librarySummary([doc('c', 'c.txt')], 1, plural), '1 document · 1 passage · all searched');
  assert.equal(librarySummary([], 0, plural), '');
});

test('documents being read say so, and only ready ones count as ready', () => {
  assert.ok(isReady(doc('a', 'a.pdf')));  // older servers send no status: ready
  assert.ok(isReady(doc('a', 'a.pdf', { status: 'ready' })));
  const queued = doc('q', 'q.pdf', { status: 'queued', progress: '' });
  const reading = doc('r', 'r.pdf', { status: 'processing', progress: 'Indexing 12 passages' });
  const failed = doc('f', 'f.pdf', { status: 'failed', error: 'No readable text was found in this file' });
  assert.ok(isReading(queued) && isReading(reading) && !isReading(failed) && !isReady(failed));
  assert.equal(readingText(queued), 'Waiting to be read');
  assert.equal(readingText(reading), 'Indexing 12 passages');
  assert.equal(readingText(failed), 'Could not be read');
  assert.equal(readingText(doc('a', 'a.pdf')), '');
  assert.equal(
    librarySummary([doc('a', 'a.pdf', { chunk_count: 3 }), { ...reading, chunk_count: 0 }], 2, plural),
    '2 documents · 3 passages · all searched · 1 being read',
  );
});

test('only http and https addresses become links', () => {
  assert.equal(safeHttpUrl('https://example.com/a?b=1'), 'https://example.com/a?b=1');
  assert.equal(safeHttpUrl('http://example.com'), 'http://example.com/');
  assert.equal(safeHttpUrl('javascript:alert(1)'), null);
  assert.equal(safeHttpUrl('data:text/html,hi'), null);
  assert.equal(safeHttpUrl('not a url'), null);
  assert.equal(safeHttpUrl(null), null);
});

test('the server settings are described in plain words', () => {
  const groups = describeServer({
    version: '2.0.0',
    environment: 'production',
    password_protected: true,
    ingestion: {
      embedding_model: 'BAAI/bge-small-en-v1.5', chunk_size: 1000, chunk_overlap: 150, max_upload_mb: 20,
      ocr_available: false, max_ocr_pages: 50,
    },
  });
  const map = (rows) => Object.fromEntries(rows);
  assert.equal(map(groups.ingestion)['OCR for scanned pages'], 'Off (not installed)');
  assert.equal(map(groups.ingestion)['Passage size'], '1000 characters, 150 overlapping');
  assert.deepEqual(groups.about, [['Version', '2.0.0'], ['Environment', 'Production'], ['Password protection', 'On']]);
});

test('whole numbers only, within their limits', () => {
  assert.equal(parseBoundedInt('6', 1, 12), 6);
  assert.equal(parseBoundedInt(' 12 ', 1, 12), 12);
  assert.equal(parseBoundedInt('0', 1, 12), null);
  assert.equal(parseBoundedInt('13', 1, 12), null);
  assert.equal(parseBoundedInt('4.5', 1, 12), null);
  assert.equal(parseBoundedInt('-1', 0, 20), null);
  assert.equal(parseBoundedInt('1e1', 1, 12), null);
  assert.equal(parseBoundedInt('', 0, 20), null);
});

test('a provider says what is wrong, or where its key came from, never the key', () => {
  assert.equal(providerStatus({ available: false, reason: 'No API key yet.' }), 'No API key yet.');
  assert.match(providerStatus({ available: true, key_source: 'saved', key_hint: '…cdef' }), /saved here, ending …cdef/);
  assert.match(providerStatus({ available: true, key_source: 'environment', key_hint: '…0000' }), /\.env/);
  assert.equal(providerStatus({ available: true, key_source: null }), 'Ready');
});

test('the answer options match what the server accepts', () => {
  assert.deepEqual(STYLES, ['concise', 'balanced', 'detailed']);
  // Every search control names a setting the server can change, once.
  const fields = SEARCH_FIELDS.map(([f]) => f);
  assert.equal(new Set(fields).size, fields.length);
  assert.deepEqual([...fields].sort(), [
    'auto_summaries', 'history_turns', 'llm_temperature', 'people_choose_models', 'query_planning', 'rerank', 'research', 'retrieval_k', 'retrieval_mode',
  ]);
});

test('generated passwords are long, varied and avoid look-alike characters', () => {
  const seen = new Set();
  for (let i = 0; i < 200; i++) {
    const pw = generatePassword();
    assert.equal(pw.length, 16);
    assert.match(pw, /^[a-zA-Z2-9]+$/);
    assert.doesNotMatch(pw, /[01lIoO]/);
    seen.add(pw);
  }
  assert.equal(seen.size, 200);
  // Values past the last full alphabet cycle are skipped, not folded (no modulo bias).
  let calls = 0;
  const fake = (n) => { calls += 1; return new Uint32Array(n).fill(calls === 1 ? 2 ** 32 - 1 : 0); };
  assert.equal(generatePassword(4, fake), 'aaaa');
  assert.equal(calls, 2);
});

test('activity entries read as plain sentences', () => {
  assert.equal(describeEntry({ action: 'auth.login', detail: {} }), 'Signed in');
  assert.equal(
    describeEntry({ action: 'user.created', detail: { name: 'Max', role: 'member' } }),
    'Added a person: Max · member',
  );
  assert.equal(describeEntry({ action: 'settings.changed', detail: { fields: ['rerank', 'retrieval_k'] } }), 'Changed search settings: rerank, retrieval_k');
  assert.equal(describeEntry({ action: 'something.new', detail: null }), 'something.new');
  // Only strings are shown, whatever else a detail holds.
  assert.equal(describeEntry({ action: 'auth.login', detail: { name: { toString: () => 'x' } } }), 'Signed in');
});

const sampleGraph = {
  nodes: [
    { id: 'd:a', kind: 'document', label: 'a.pdf' },
    { id: 'd:b', kind: 'document', label: 'b.pdf' },
    { id: 'd:c', kind: 'document', label: 'c.pdf' },
    { id: 'c:1', kind: 'conversation', label: 'Lease question' },
    { id: 't:1', kind: 'task', label: 'Sign lease' },
  ],
  edges: [
    { source: 'c:1', target: 'd:a', kind: 'cited', weight: 2 },
    { source: 't:1', target: 'd:a', kind: 'task', weight: 1 },
    { source: 'd:a', target: 'd:b', kind: 'related', weight: 0.9 },
  ],
};

test('the graph lays out the same way every time, inside the canvas', () => {
  const first = layout(sampleGraph.nodes, sampleGraph.edges, { width: 400, height: 300 });
  const again = layout(sampleGraph.nodes, sampleGraph.edges, { width: 400, height: 300 });
  assert.deepEqual([...first], [...again]);
  for (const { x, y } of first.values()) {
    assert.ok(x >= 24 && x <= 376 && y >= 24 && y <= 276);
    assert.ok(Number.isFinite(x) && Number.isFinite(y));
  }
  // Linked nodes end up closer than an unlinked one.
  const dist = (p, q) => Math.hypot(p.x - q.x, p.y - q.y);
  assert.ok(dist(first.get('t:1'), first.get('d:a')) < dist(first.get('d:c'), first.get('d:a')));
});

test('a tightly linked workspace is spread over the canvas, inside its margins', () => {
  // Twelve documents all related to each other pull into a ball; it must still fill the space.
  const nodes = Array.from({ length: 12 }, (_, i) => ({ id: `d:${i}`, kind: 'document', label: `${i}.pdf` }));
  const edges = [];
  for (let i = 0; i < 12; i++) for (let j = i + 1; j < 12; j++) edges.push({ source: `d:${i}`, target: `d:${j}`, kind: 'related' });
  const pos = layout(nodes, edges, { width: 900, height: 560 });
  const xs = [...pos.values()].map((p) => p.x);
  const ys = [...pos.values()].map((p) => p.y);
  const wide = Math.max(...xs) - Math.min(...xs);
  const tall = Math.max(...ys) - Math.min(...ys);
  assert.ok(wide >= 900 * 0.6 || tall >= 560 * 0.6, `only ${wide} by ${tall}`);
  assert.ok(Math.min(...xs) >= 110 - 1e-9 && Math.max(...xs) <= 790 + 1e-9);
  assert.ok(Math.min(...ys) >= 40 - 1e-9 && Math.max(...ys) <= 520 + 1e-9);
});

test('dragging a node keeps the spread-out layout spread out', () => {
  const nodes = Array.from({ length: 12 }, (_, i) => ({ id: `d:${i}`, kind: 'document', label: `${i}.pdf` }));
  const edges = [];
  for (let i = 0; i < 12; i++) for (let j = i + 1; j < 12; j++) edges.push({ source: `d:${i}`, target: `d:${j}`, kind: 'related' });
  const pos = layout(nodes, edges, { width: 900, height: 560 });
  const extent = () => {
    const xs = [...pos.values()].map((p) => p.x);
    const ys = [...pos.values()].map((p) => p.y);
    return [Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)];
  };
  const [w0, h0] = extent();
  for (let i = 0; i < 240; i++) relax(pos, edges, new Set(['d:0']), { width: 900, height: 560 });
  const [w1, h1] = extent();
  assert.ok(w1 >= w0 * 0.8 && h1 >= h0 * 0.8, `shrank from ${w0}x${h0} to ${w1}x${h1}`);
});

test('fitting never shrinks a layout, and leaves a lone node alone', () => {
  const wide = new Map([['a', { x: 30, y: 30 }], ['b', { x: 870, y: 530 }]]);
  assert.deepEqual(fit(wide, 900, 560), wide);
  const one = new Map([['a', { x: 10, y: 10 }]]);
  assert.deepEqual(fit(one, 900, 560), one);
  const close = fit(new Map([['a', { x: 440, y: 270 }], ['b', { x: 460, y: 290 }]]), 900, 560);
  assert.ok(Math.abs(close.get('b').x - close.get('a').x - 20 * 2.5) < 1e-9); // at most 2.5 times
  // A tall layout fills the height, and uses the spare width only up to 1.6 times as much.
  const tall = fit(new Map([['a', { x: 400, y: 80 }], ['b', { x: 500, y: 480 }]]), 900, 560);
  const sy = (tall.get('b').y - tall.get('a').y) / 400;
  const sx = (tall.get('b').x - tall.get('a').x) / 100;
  assert.ok(Math.abs(sy - 1.2) < 1e-9 && Math.abs(sx - 1.2 * 1.6) < 1e-9, `${sx} ${sy}`);
});

test('filters drop nodes and the links that end at them, never documents', () => {
  const noTasks = visible(sampleGraph, { tasks: false });
  assert.ok(!noTasks.nodes.some((n) => n.kind === 'task'));
  assert.ok(!noTasks.edges.some((e) => e.source === 't:1'));
  const noRelated = visible(sampleGraph, { related: false });
  assert.equal(noRelated.nodes.length, 5);
  assert.ok(!noRelated.edges.some((e) => e.kind === 'related'));
  const onlyDocs = visible(sampleGraph, { conversations: false, tasks: false });
  assert.deepEqual(onlyDocs.nodes.map((n) => n.id), ['d:a', 'd:b', 'd:c']);
});

test('degrees count each end of each link', () => {
  const deg = degrees(sampleGraph.edges);
  assert.equal(deg.get('d:a'), 3);
  assert.equal(deg.get('d:c'), undefined);
});

test('notifications say who did what to which task', () => {
  const base = { actor_name: 'Ada Admin', task_title: 'Order helmets', task_status: 'blocked' };
  assert.equal(describeNotification({ ...base, kind: 'assigned' }), 'Ada Admin gave you “Order helmets”');
  assert.equal(describeNotification({ ...base, kind: 'status' }), 'Ada Admin moved “Order helmets” to Waiting');
  assert.equal(describeNotification({ ...base, kind: 'comment' }), 'Ada Admin commented on “Order helmets”');
  assert.equal(describeNotification({ kind: 'comment', actor_name: null, task_title: null }), 'Someone commented on a task that was removed');
});

test('your tasks say when they are due, and which are late', () => {
  const today = '2026-03-10';
  // Written as the board writes them: "Mar 1", with the year only when it isn't this one.
  const march = formatDate('2026-03-01', 2026);
  assert.ok(!march.includes('2026'));
  assert.deepEqual(dueText({ due_date: '2026-03-01', status: 'todo' }, today), { text: `Overdue · ${march}`, late: true });
  assert.deepEqual(dueText({ due_date: '2026-03-01', status: 'done' }, today), { text: `Due ${march}`, late: false });
  assert.deepEqual(dueText({ due_date: today, status: 'doing' }, today), { text: 'Due today', late: false });
  assert.deepEqual(dueText({ due_date: null, status: 'todo' }, today), { text: '', late: false });
  assert.ok(dueText({ due_date: '2025-12-30', status: 'todo' }, today).text.includes('2025'));
});

test('dragging a node pulls the nodes linked to it along; the pinned one stays put', () => {
  const pos = new Map([['a', { x: 100, y: 100 }], ['b', { x: 700, y: 400 }], ['c', { x: 120, y: 450 }]]);
  const edges = [{ source: 'a', target: 'b', kind: 'cited' }];
  const before = Math.hypot(700 - 100, 400 - 100);
  let moved = 0;
  for (let i = 0; i < 60; i++) moved = relax(pos, edges, new Set(['a']));
  assert.deepEqual(pos.get('a'), { x: 100, y: 100 });
  assert.ok(Math.hypot(pos.get('b').x - 100, pos.get('b').y - 100) < before);
  assert.ok(moved >= 0);
});

test('the graph filters keep documents and notes, and drop people when asked', () => {
  const graph = {
    nodes: [{ id: 'd:1', kind: 'document' }, { id: 'd:2', kind: 'note' }, { id: 'p:x', kind: 'person' }, { id: 't:1', kind: 'task' }],
    edges: [{ source: 't:1', target: 'p:x', kind: 'assigned' }, { source: 'd:2', target: 'd:1', kind: 'source' }],
  };
  const all = visible(graph);
  assert.equal(all.nodes.length, 4);
  const noPeople = visible(graph, { people: false });
  assert.deepEqual(noPeople.nodes.map((n) => n.id), ['d:1', 'd:2', 't:1']);
  assert.deepEqual(noPeople.edges.map((e) => e.kind), ['source']);
});
