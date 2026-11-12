// Run with: node --test tests/js/markdown.test.mjs
// A tiny DOM stand-in is enough because markdown.js only creates and appends nodes.
import { test } from 'node:test';
import assert from 'node:assert/strict';

class Node {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.className = '';
    this._text = '';
  }
  appendChild(child) {
    if (child.tagName === '#fragment') this.children.push(...child.children);
    else this.children.push(child);
    return child;
  }
  replaceChildren(...nodes) {
    this.children = [];
    nodes.forEach((n) => this.appendChild(n));
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  get lastElementChild() { return [...this.children].reverse().find((c) => c.tagName !== '#text') || null; }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() {
    return this.tagName === '#text' ? this._text : this._text + this.children.map((c) => c.textContent).join('');
  }
}

globalThis.document = {
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => { const n = new Node('#text'); n._text = text; return n; },
  createDocumentFragment: () => new Node('#fragment'),
};

const { renderMarkdown } = await import('../../static/js/markdown.js');

function render(text, maxCite = 3) {
  const root = new Node('div');
  renderMarkdown(root, text, { maxCite });
  return root;
}

function find(node, pred, out = []) {
  if (pred(node)) out.push(node);
  node.children.forEach((c) => find(c, pred, out));
  return out;
}

test('bold text containing a citation does not loop forever', () => {
  const root = render('A **bold claim [2]** and more text [1].');
  const strong = find(root, (n) => n.tagName === 'strong');
  assert.equal(strong.length, 1);
  const cites = find(root, (n) => n.className === 'cite').map((n) => n.dataset.n);
  assert.deepEqual(cites, ['2', '1']);
});

test('citations become buttons only when the passage exists', () => {
  const root = render('Fact [1]. Other [2, 3]. Bad [9].', 3);
  const buttons = find(root, (n) => n.tagName === 'button');
  assert.deepEqual(buttons.map((b) => b.dataset.n), ['1', '2', '3']);
  const missing = find(root, (n) => n.className === 'cite missing');
  assert.equal(missing.length, 1);
  assert.equal(missing[0].textContent, '9');
});

test('html in model output stays as text', () => {
  const root = render('<img src=x onerror=alert(1)> **<script>bad()</script>**');
  assert.equal(find(root, (n) => n.tagName === 'img' || n.tagName === 'script').length, 0);
  assert.match(root.textContent, /<img src=x onerror=alert\(1\)>/);
});

test('lists, headings and code blocks', () => {
  const root = render('# Title\n\n- one [1]\n- two\n\n2. second\n3. third\n\n```\ncode **not bold**\n```\nDone.');
  assert.equal(find(root, (n) => n.tagName === 'h4').length, 1);
  assert.equal(find(root, (n) => n.tagName === 'ul')[0].children.length, 2);
  const ol = find(root, (n) => n.tagName === 'ol')[0];
  assert.equal(ol.children.length, 2);
  assert.equal(ol.start, 2);
  const code = find(root, (n) => n.tagName === 'code')[0];
  assert.equal(code.textContent, 'code **not bold**');
  assert.equal(find(root, (n) => n.tagName === 'strong').length, 0);
});

test('inline code and italic', () => {
  const root = render('Use `pip install` and *really* check.');
  assert.equal(find(root, (n) => n.tagName === 'code')[0].textContent, 'pip install');
  assert.equal(find(root, (n) => n.tagName === 'em')[0].textContent, 'really');
});

test('long streaming text renders quickly', () => {
  const text = Array.from({ length: 400 }, (_, i) => `Line ${i} with **bold ${i} [1]** and \`code\` [2].`).join('\n');
  const start = Date.now();
  render(text);
  assert.ok(Date.now() - start < 1000);
});

test('full-width and annotated citations become buttons too', () => {
  const root = render('Fleet【1】 and ［2］ then [3†L1-L4] and 【1, 3】.', 3);
  const cites = find(root, (n) => n.className === 'cite').map((n) => n.dataset.n);
  assert.deepEqual(cites, ['1', '2', '3', '1', '3']);
  assert.ok(!root.textContent.includes('【'));
});

test('citation ranges and semicolons expand like on the server', () => {
  const root = render('Speeds [1-3] and rules [2; 3].', 3);
  const cites = find(root, (n) => n.className === 'cite').map((n) => n.dataset.n);
  assert.deepEqual(cites, ['1', '2', '3', '2', '3']);
});

test('years and other bracketed numbers keep their brackets', () => {
  const root = render('See Smith [2019] and [2023] UKSC 5, and arr[0].', 3);
  assert.equal(find(root, (n) => n.className.startsWith('cite')).length, 0);
  assert.match(root.textContent, /Smith \[2019\] and \[2023\] UKSC 5, and arr\[0\]\./);
});

test('a heading that ends in # keeps it', () => {
  const root = render('## Learning C#\n\n## Closed heading ##');
  const headings = find(root, (n) => n.tagName === 'h4').map((h) => h.textContent);
  assert.deepEqual(headings, ['Learning C#', 'Closed heading']);
});

test('a table becomes a table, with citations and line breaks inside cells', () => {
  const root = render([
    'Compared:',
    '',
    '| Item | Plan | Minutes |',
    '|---|:---:|---:|',
    '| Go-live | 2026-12-01 [1] | 2027-01-15 [2] |',
    '| Budget | RM 4.2 m<br>approved | RM 4.6 m |',
    '',
    'After the table.',
  ].join('\n'));
  const table = find(root, (n) => n.tagName === 'table')[0];
  assert.ok(table);
  assert.deepEqual(find(table, (n) => n.tagName === 'th').map((n) => n.textContent), ['Item', 'Plan', 'Minutes']);
  const rows = find(table, (n) => n.tagName === 'tr');
  assert.equal(rows.length, 3);
  assert.deepEqual(rows[1].children.map((c) => c.className), ['', 'align-center', 'align-right']);
  assert.deepEqual(find(table, (n) => n.tagName === 'button').map((b) => b.dataset.n), ['1', '2']);
  assert.equal(find(table, (n) => n.tagName === 'br').length, 1);
  assert.equal(find(root, (n) => n.tagName === 'p').map((p) => p.textContent).at(-1), 'After the table.');
});

test('table rows are padded or cut to the header, and escaped pipes stay text', () => {
  const root = render(String.raw`A | B
--- | ---
| only one |
x \| y | z | extra`);
  const rows = find(root, (n) => n.tagName === 'tr');
  assert.deepEqual(rows.map((r) => r.children.length), [2, 2, 2]);
  assert.equal(rows[2].children[0].textContent, 'x | y');
});

test('a pipe without a separator row is just text, and html in a cell stays text', () => {
  assert.equal(find(render('a | b\nc | d'), (n) => n.tagName === 'table').length, 0);
  const root = render('| A |\n|---|\n| <img src=x onerror=alert(1)> |');
  assert.equal(find(root, (n) => n.tagName === 'img').length, 0);
  assert.equal(find(root, (n) => n.tagName === 'td')[0].textContent, '<img src=x onerror=alert(1)>');
});

test('a line of dashes is a rule, not a list item', () => {
  const root = render('Above\n\n---\n\nBelow\n***');
  assert.equal(find(root, (n) => n.tagName === 'hr').length, 2);
  assert.equal(find(root, (n) => n.tagName === 'li').length, 0);
});
