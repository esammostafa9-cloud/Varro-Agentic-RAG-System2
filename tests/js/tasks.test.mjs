// Run with: node --test tests/js/tasks.test.mjs
// The board's ordering and labels. Importing tasks.js touches no DOM until createTasks runs.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { AGENT_NAME, byDue, dueStatus, eventText, keeps, reviewPayload, runnable, sourceLabel } from '../../static/js/tasks.js';

const task = (title, due_date, created_at = '2026-01-01T00:00:00') => ({ title, due_date, created_at });

test('tasks with due dates come first, soonest first, then the rest by age', () => {
  const tasks = [
    task('no date, newer', null, '2026-03-02T00:00:00'),
    task('late', '2026-05-01'),
    task('no date, older', null, '2026-03-01T00:00:00'),
    task('soon', '2026-04-01'),
  ];
  assert.deepEqual(tasks.sort(byDue).map((t) => t.title), ['soon', 'late', 'no date, older', 'no date, newer']);
});

test('equal tasks keep their order', () => {
  assert.equal(byDue(task('a', '2026-04-01'), task('b', '2026-04-01')), 0);
});

test('due status', () => {
  const today = '2026-10-25';
  assert.equal(dueStatus('2026-10-24', 'todo', today), 'overdue');
  assert.equal(dueStatus('2026-10-25', 'doing', today), 'today');
  assert.equal(dueStatus('2026-10-26', 'todo', today), 'later');
  assert.equal(dueStatus('2026-10-01', 'done', today), 'later'); // finished work is never late
});

test('source labels name the page when there is one', () => {
  assert.equal(sourceLabel({ filename: 'plan.pdf', page: 2 }), 'plan.pdf · p. 2');
  assert.equal(sourceLabel({ filename: 'notes.md', page: null }), 'notes.md');
});

const draft = (id, extra = {}) => ({
  id, title: `Task ${id}`, details: 'Details', assignee: 'Ops', due_date: '2026-05-01', flagged: false, ...extra,
});

test('drafts start ticked unless they were flagged, and the reviewer decides after that', () => {
  const edits = new Map([['b', { keep: true }]]);
  assert.equal(keeps(draft('a'), edits), true);
  assert.equal(keeps(draft('b', { flagged: true }), edits), true); // ticked again on purpose
  assert.equal(keeps(draft('c', { flagged: true }), edits), false);
});

test('the review sends ticked drafts with their edits and discards the rest', () => {
  const edits = new Map([
    ['a', { title: '  Sign the Georgetown lease  ', assignee: ' Farid ', due: '' }],
    ['b', { keep: false }],
  ]);
  const payload = reviewPayload([draft('a'), draft('b'), draft('c', { flagged: true })], edits);
  assert.deepEqual(payload, {
    approve: [{ id: 'a', title: 'Sign the Georgetown lease', details: 'Details', assignee: 'Farid', due_date: null }],
    discard: ['b', 'c'],
  });
});

test('a kept draft without a title stops the review', () => {
  const payload = reviewPayload([draft('a'), draft('b')], new Map([['b', { title: '   ' }]]));
  assert.deepEqual(payload, { error: 'Every task you add needs a title.', missing: 'b' });
});

test('untouched drafts are sent as the model wrote them', () => {
  const { approve } = reviewPayload([draft('a', { due_date: null, details: '' })], new Map());
  assert.deepEqual(approve, [{ id: 'a', title: 'Task a', details: '', assignee: 'Ops', due_date: null }]);
});

test('a draft linked to a person keeps them, unless the reviewer types someone else', () => {
  const linked = { id: 'a', title: 'Order helmets', details: '', assignee: 'Max Member', assignee_id: 'u1', due_date: null };
  assert.equal(reviewPayload([linked], new Map()).approve[0].assignee_id, 'u1');
  const retyped = reviewPayload([linked], new Map([['a', { assignee: 'Someone Else' }]])).approve[0];
  assert.equal(retyped.assignee, 'Someone Else');
  assert.equal('assignee_id' in retyped, false);
});

test('a task history reads as plain sentences', () => {
  const e = (kind, detail = {}) => ({ kind, detail, user_name: 'Max Member' });
  assert.equal(eventText(e('created', { origin: 'agent' })), 'Max Member created it with the agent');
  assert.equal(eventText(e('assigned', { assignee: 'Ada Admin' })), 'Max Member assigned it to Ada Admin');
  assert.equal(eventText(e('assigned', { assignee: '' })), 'Max Member unassigned it');
  assert.equal(eventText(e('status', { status: 'blocked', from: 'todo' })), 'Max Member moved it to Waiting');
  assert.equal(eventText(e('edited', { fields: ['title', 'due_date'] })), 'Max Member changed the title, the due date');
  assert.equal(eventText(e('steps', { count: 1 })), 'Max Member added a step');
  assert.equal(eventText({ kind: 'approved', detail: {}, user_name: null }), 'Someone approved it');
});

test('only an open task given to the agent, kept by you, can be run', () => {
  const t = (extra) => ({ agent_assigned: true, can: 'all', status: 'todo', ...extra });
  assert.equal(runnable(t()), true);
  assert.equal(runnable(t({ agent_assigned: false })), false);
  assert.equal(runnable(t({ can: 'progress' })), false);
  assert.equal(runnable(t({ status: 'done' })), false);
  assert.equal(runnable(t({ status: 'draft' })), false);
  assert.equal(AGENT_NAME, 'Sentinel agent');
});
