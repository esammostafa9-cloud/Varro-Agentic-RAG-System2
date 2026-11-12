/* Varro RAG: the tasks board, drafting tasks from a document, and reviewing the drafts.
 *
 * Drafts come from the model and stay drafts until the person adds them here. Task text is
 * written by people or by the model, so it is only ever set with textContent or .value.
 */
import { api } from './api.js';

const $ = (id) => document.getElementById(id);

const DRAFT_PASSAGES = 12; // keep in step with MAX_DRAFT_PASSAGES in app/services/tasks.py
const RELOAD_AFTER_CANCEL_MS = 30000; // the server may still finish a draft the browser stopped waiting for

const COLUMNS = [
  { status: 'todo', label: 'To do' },
  { status: 'doing', label: 'In progress' },
  { status: 'blocked', label: 'Waiting' },
  // Work the agent finished for a person to check; shown only while something is there.
  { status: 'review', label: 'Needs review', optional: true },
  { status: 'done', label: 'Done' },
];
const OPEN = new Set(['todo', 'doing', 'blocked', 'review']);
const STATUS_LABEL = Object.fromEntries(COLUMNS.map((c) => [c.status, c.label]));

const ICON_PERSON = 'M20 21a8 8 0 0 0-16 0M12 13a5 5 0 1 0 0-10 5 5 0 0 0 0 10z';
const ICON_CALENDAR = 'M8 2v4M16 2v4M3 9h18M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z';
const ICON_SOURCE = 'M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5';

const FIELD_NAME = { title: 'the title', details: 'the details', due_date: 'the due date' };
export const AGENT_NAME = 'Varro agent'; // the assignee that gives a task to the agent (see app/services/tasks.py)

/** Whether this person can have the agent do this task now. */
export function runnable(task) {
  return Boolean(task.agent_assigned) && task.can === 'all' && !['draft', 'done'].includes(task.status);
}

/** One line of a task's history, as people say it (a comment is shown with its text). */
export function eventText(e) {
  const who = e.user_name || 'Someone';
  const d = e.detail || {};
  switch (e.kind) {
    case 'created': return `${who} created it${d.origin === 'agent' ? ' with the agent' : d.origin === 'document' ? ' from a document' : ''}`;
    case 'approved': return `${who} approved it`;
    case 'assigned': return d.assignee ? `${who} assigned it to ${d.assignee}` : `${who} unassigned it`;
    case 'status': return `${who} moved it to ${STATUS_LABEL[d.status] || d.status}`;
    case 'edited': return `${who} changed ${(d.fields || []).map((f) => FIELD_NAME[f] || f).join(', ')}`;
    case 'steps': return `${who} added ${d.count === 1 ? 'a step' : `${d.count} steps`}`;
    case 'comment': return `${who} commented`;
    case 'source': return 'A new version of its document changed the passage it came from';
    default: return `${who} changed it`;
  }
}

/** Today as YYYY-MM-DD in local time, to compare with due dates. */
function todayIso() {
  const t = new Date();
  return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;
}

/** "Mar 1", with the year only when it isn't this one. */
export function formatDate(iso, thisYear = new Date().getFullYear()) {
  const [y, m, d] = iso.split('-').map(Number);
  const opts = { day: 'numeric', month: 'short' };
  if (y !== thisYear) opts.year = 'numeric';
  return new Date(y, m - 1, d).toLocaleDateString(undefined, opts);
}

export function sourceLabel(source) {
  return source.page ? `${source.filename} · p. ${source.page}` : source.filename;
}

/** 'overdue', 'today' or 'later' for an open task's due date; finished tasks are never late. */
export function dueStatus(dueDate, status, today) {
  if (status === 'done' || dueDate > today) return 'later';
  return dueDate === today ? 'today' : 'overdue';
}

/** Tasks with a due date first (soonest first), then the rest, oldest first. */
export function byDue(a, b) {
  if (a.due_date !== b.due_date) {
    if (!a.due_date) return 1;
    if (!b.due_date) return -1;
    return a.due_date < b.due_date ? -1 : 1;
  }
  if (a.created_at === b.created_at) return 0;
  return a.created_at < b.created_at ? -1 : 1;
}

/** Whether a draft is ticked: as the reviewer left it, else ticked unless it was flagged. */
export function keeps(draft, edits) {
  const edit = edits.get(draft.id);
  return edit && edit.keep !== undefined ? edit.keep : !draft.flagged;
}

/**
 * The review request for these drafts: ticked ones are approved with the reviewer's edits,
 * unticked ones discarded. Returns { error, missing } instead when a kept draft has no title.
 */
export function reviewPayload(drafts, edits) {
  const approve = [];
  const discard = [];
  for (const draft of drafts) {
    if (!keeps(draft, edits)) {
      discard.push(draft.id);
      continue;
    }
    const edit = edits.get(draft.id) || {};
    const title = (edit.title ?? draft.title).trim();
    if (!title) return { error: 'Every task you add needs a title.', missing: draft.id };
    const assignee = (edit.assignee ?? draft.assignee).trim();
    approve.push({
      id: draft.id,
      title,
      details: edit.details ?? draft.details,
      assignee,
      // The person the draft was linked to, unless the reviewer typed someone else.
      ...(draft.assignee_id && assignee === draft.assignee ? { assignee_id: draft.assignee_id } : {}),
      due_date: (edit.due ?? draft.due_date ?? '') || null,
    });
  }
  return { approve, discard };
}

export function createTasks({
  el, svgIcon, toast, announce, confirmDialog, plural, timeAgo,
  getWorkspaceId, getDocuments, getRole, getMe, openSource, askAbout, onChange, onShow,
}) {
  const state = {
    workspaceId: null,
    tasks: [],
    loaded: false, // this workspace's tasks have arrived at least once
    loadError: false, // they never did: show an error, not an empty board
    loadSeq: 0, // only the newest load may apply its result
    draftKey: '', // ids of the drafts on screen: the review panel is rebuilt only when they change
    edits: new Map(), // draft id -> { title, details, assignee, due, keep }: the reviewer's changes
    lastDraft: null, // { docId, filename, start, total, result } of the latest drafting run
    drafting: null, // AbortController of a drafting request in flight
    editing: null, // the task open in the task dialog, or null for a new one
    saving: false, // the task dialog is saving
    reviewing: false, // a review request is in flight
    pending: new Set(), // tasks with a status change in flight
  };

  const countWhere = (test) => state.tasks.filter(test).length;
  const counts = () => ({
    open: countWhere((t) => OPEN.has(t.status)),
    drafts: countWhere((t) => t.status === 'draft'),
  });

  function replaceTask(task) {
    if (task.workspace_id !== state.workspaceId) return; // answered after a workspace switch
    const i = state.tasks.findIndex((t) => t.id === task.id);
    if (i === -1) state.tasks.push(task);
    else state.tasks[i] = task;
  }

  /** Fetch this workspace's tasks. Resolves to true when they were applied. */
  async function load() {
    const ws = getWorkspaceId();
    if (!ws) return false;
    if (ws !== state.workspaceId) {
      // Another workspace: forget the last one's tasks before they could show here.
      Object.assign(state, {
        workspaceId: ws, tasks: [], loaded: false, loadError: false, draftKey: '', lastDraft: null,
      });
      render();
      loadPeople(ws);
    }
    const seq = ++state.loadSeq;
    try {
      const { tasks } = await api.tasks(ws);
      if (seq !== state.loadSeq || ws !== getWorkspaceId()) return false; // a newer load or workspace
      Object.assign(state, { tasks, loaded: true, loadError: false });
    } catch (err) {
      if (seq !== state.loadSeq) return false;
      state.loadError = !state.loaded;
      toast(err.message, 'error');
      render();
      return false;
    }
    const ids = new Set(state.tasks.map((t) => t.id));
    for (const id of state.edits.keys()) if (!ids.has(id)) state.edits.delete(id);
    render();
    return true;
  }

  /** Drafts this person may review: theirs, or any for a manager. Others wait for a manager. */
  const reviewable = () => state.tasks.filter((t) => t.status === 'draft' && t.can === 'all');

  function render() {
    const drafts = state.tasks.filter((t) => t.status === 'draft');
    const board = state.tasks.filter((t) => t.status !== 'draft');
    $('tasks-error').hidden = !state.loadError;
    $('tasks-empty').hidden = !state.loaded || state.tasks.length > 0 || Boolean(state.lastDraft);
    renderProgress();
    renderDrafts(drafts);
    renderBoard(board);
    onChange(counts());
  }

  /** Names to suggest for the assignee: everyone for a manager, only yourself for a member. */
  async function loadPeople(ws) {
    let names = [];
    try {
      const { members } = await api.people(ws);
      const role = getRole();
      const me = getMe();
      const assignable = members.filter((m) => m.workspace_role !== 'viewer');
      names = role === 'admin' || role === 'manager'
        ? assignable.map((m) => m.name)
        : assignable.filter((m) => me && m.id === me.id).map((m) => m.name);
    } catch { /* suggestions only: typing a name still works */ }
    if (ws !== getWorkspaceId()) return;
    if (getRole() !== 'viewer') names.push(AGENT_NAME);
    $('task-people').replaceChildren(...names.map((name) => el('option', { value: name })));
  }

  /* ---------- Board ---------- */

  function sourceButton(source, onOpen) {
    return el('button', {
      type: 'button',
      class: 'task-source',
      dataset: { role: 'source' },
      title: `Open the passage in ${source.filename}`,
      onclick: onOpen,
    }, svgIcon(ICON_SOURCE, 13), el('span', { text: sourceLabel(source) }));
  }

  function dueBadge(task, today) {
    const when = dueStatus(task.due_date, task.status, today);
    const date = formatDate(task.due_date);
    const text = { overdue: `Overdue · ${date}`, today: 'Due today', later: `Due ${date}` }[when];
    return el('span', { class: `task-due ${when}` }, svgIcon(ICON_CALENDAR, 13), el('span', { text }));
  }

  function card(task, today) {
    const meta = [];
    if (task.assignee) {
      meta.push(el('span', { class: 'task-assignee' },
        svgIcon(ICON_PERSON, 13), el('span', { class: 'sr-only', text: 'Assignee: ' }), el('span', { text: task.assignee })));
    }
    if (task.due_date) meta.push(dueBadge(task, today));
    if (task.source_changed) {
      meta.push(el('span', { class: 'task-changed', text: 'Source changed', title: 'Its document has a new version: review the task' }));
    }
    if (task.source) meta.push(sourceButton(task.source, (e) => openSource(task.source, e.currentTarget)));
    // Someone who may only read the task sees its status; anyone else may move it.
    const status = task.can === 'read'
      ? el('span', { class: 'task-status-text', text: STATUS_LABEL[task.status] || task.status })
      : el('select', {
        class: 'input task-status',
        dataset: { role: 'status' },
        'aria-label': `Status of ${task.title}`,
        onchange: (e) => setStatus(task, e.target.value),
      }, COLUMNS.map((c) => el('option', { value: c.status, text: c.label, selected: c.status === task.status })));
    const item = el('li', { class: `task-card status-${task.status}`, dataset: { taskId: task.id } });
    item.append(
      el('button', {
        type: 'button', class: 'task-title', dataset: { role: 'edit' }, text: task.title,
        onclick: () => openTaskDialog(task),
      }),
      ...(task.details ? [el('p', { class: 'task-details', text: task.details })] : []),
      ...(meta.length ? [el('div', { class: 'task-meta' }, meta)] : []),
      el('div', { class: 'task-foot' }, status, runnable(task) ? el('button', {
        type: 'button', class: 'btn btn-quiet task-run', dataset: { role: 'run' }, text: 'Run',
        title: 'Have the agent do this task now',
        onclick: (e) => runTask(task, e.currentTarget),
      }) : null),
    );
    return item;
  }

  function renderBoard(tasks) {
    const box = $('task-board');
    box.hidden = tasks.length === 0;
    const today = todayIso();
    const shown = COLUMNS.filter((c) => !c.optional || tasks.some((t) => t.status === c.status));
    box.style.setProperty('--cols', String(shown.length));
    box.replaceChildren(...shown.map(({ status, label }) => {
      const items = tasks.filter((t) => t.status === status).sort(byDue);
      const headingId = `tasks-col-${status}`;
      return el('section', { class: `board-col col-${status}`, 'aria-labelledby': headingId },
        el('header', { class: 'col-head' },
          el('h2', { id: headingId, text: label }),
          el('span', { class: 'count', text: String(items.length) })),
        items.length
          ? el('ul', { class: 'task-list' }, items.map((t) => card(t, today)))
          : el('p', { class: 'col-empty', text: 'Nothing here' }));
    }));
  }

  function cardControl(id, role) {
    return $('task-board').querySelector(`.task-card[data-task-id="${CSS.escape(id)}"] [data-role="${role}"]`);
  }

  function focusCard(id, role) {
    cardControl(id, role)?.focus();
  }

  /** Somewhere sensible for keyboard focus after the control that had it went away. */
  function focusBoard() {
    const target = $('drafts').hidden ? $('task-board').querySelector('.task-title') : $('drafts-title');
    (target || $('new-task-btn')).focus();
  }

  async function setStatus(task, status) {
    // A closed select commits on every arrow key; changes to one task go one at a time.
    if (state.pending.has(task.id)) return;
    state.pending.add(task.id);
    try {
      replaceTask(await api.updateTask(task.id, { status }));
      announce(`Moved “${task.title}” to ${STATUS_LABEL[status]}`);
    } catch (err) {
      toast(err.message, 'error');
      if (err.status === 404) await load();
    } finally {
      state.pending.delete(task.id);
    }
    render(); // also puts the select back if the change failed
    focusCard(task.id, 'status');
  }

  /* ---------- The latest drafting run ---------- */

  function renderProgress() {
    const box = $('draft-progress');
    const last = state.lastDraft;
    box.hidden = !last;
    if (!last) {
      box.replaceChildren();
      box.removeAttribute('aria-labelledby');
      return;
    }
    box.setAttribute('aria-labelledby', 'draft-progress-title'); // the heading made below
    const r = last.result;
    const found = r.tasks.length;
    let read = `${plural(r.passages, 'passage')} read`;
    if (r.partial || last.start) read = `passages ${last.start + 1} to ${last.start + r.passages} of ${last.total} read`;
    if (r.last_page) read += `, up to page ${r.last_page}`;
    const notes = [];
    if (!found && r.waiting) notes.push(`${plural(r.waiting, 'earlier draft')} from this document still ${r.waiting === 1 ? 'waits' : 'wait'} for review.`);
    if (r.skipped) notes.push(`${plural(r.skipped, 'task')} left out because ${r.skipped === 1 ? 'it repeats' : 'they repeat'} a draft or a task on the board.`);
    if (r.capped) notes.push(`The model found more than ${found} tasks here. Draft with a focus to get the rest.`);
    if (r.truncated) notes.push('The model ran out of room, so tasks near the end may be missing. Draft with a focus to read less at once.');
    if (r.instructions_found) {
      notes.push('This part of the document contains text addressed to AI assistants. Varro doesn’t follow it; any draft that comes from it is flagged and left unticked.');
    }
    if (r.next_start != null) notes.push('The rest of the document hasn’t been read yet.');
    const actions = [];
    if (r.next_start != null) {
      actions.push(el('button', { type: 'button', class: 'btn', text: 'Draft the next part', onclick: (e) => continueDraft(e.currentTarget) }));
    }
    actions.push(el('button', {
      type: 'button',
      class: 'btn btn-quiet',
      text: 'Dismiss',
      onclick: () => {
        state.lastDraft = null;
        render();
        focusBoard();
      },
    }));
    box.replaceChildren(
      el('h2', {
        id: 'draft-progress-title',
        tabindex: '-1',
        text: `${found ? `Drafted ${plural(found, 'task')}` : 'No new tasks'} from ${last.filename}`,
      }),
      el('p', { class: 'progress-read', text: read.charAt(0).toUpperCase() + read.slice(1) }),
      ...notes.map((text) => el('p', { class: 'progress-note', text })),
      el('div', { class: 'progress-actions' }, actions),
    );
  }

  /* ---------- Reviewing drafts ---------- */

  let review = null; // { fieldset, add, discard } while drafts are on screen

  function edit(id, change) {
    state.edits.set(id, { ...(state.edits.get(id) || {}), ...change });
  }

  function draftRow(task, n) {
    const saved = state.edits.get(task.id) || {};
    const kept = keeps(task, state.edits);
    const item = el('li', {
      class: `draft-item${kept ? '' : ' skipped'}${task.flagged ? ' flagged' : ''}`,
      role: 'group',
      'aria-label': `Draft ${n}: ${task.title}`,
      dataset: { taskId: task.id },
    });
    const keep = el('input', {
      type: 'checkbox',
      class: 'doc-check',
      checked: kept,
      'aria-label': `Add draft ${n}`,
      onchange: () => {
        edit(task.id, { keep: keep.checked });
        item.classList.toggle('skipped', !keep.checked);
        syncReviewControls();
      },
    });
    const input = (props, key, value) => {
      const field = el(props.tag || 'input', { ...props, tag: undefined, oninput: () => edit(task.id, { [key]: field.value }) });
      field.value = value;
      return field;
    };
    const title = input({ class: 'input draft-title', maxlength: '200', required: true, 'aria-label': `Title of draft ${n}` }, 'title', saved.title ?? task.title);
    const assignee = input({ class: 'input', maxlength: '80', placeholder: 'Assignee', 'aria-label': `Assignee of draft ${n}` }, 'assignee', saved.assignee ?? task.assignee);
    const due = input({ class: 'input draft-due', type: 'date', 'aria-label': `Due date of draft ${n}` }, 'due', saved.due ?? (task.due_date || ''));
    const details = input({
      tag: 'textarea', class: 'input textarea', maxlength: '2000', rows: '2', placeholder: 'Details', 'aria-label': `Details of draft ${n}`,
    }, 'details', saved.details ?? task.details);
    item.append(keep, el('div', { class: 'draft-fields' },
      title,
      el('div', { class: 'draft-meta' },
        assignee,
        due,
        task.source ? sourceButton(task.source, (e) => openSource(task.source, e.currentTarget)) : null),
      details,
      task.excerpt ? el('p', { class: 'draft-excerpt' }, el('span', { class: 'draft-excerpt-label', text: 'From the document: ' }), el('q', { text: task.excerpt })) : null,
      task.flagged ? el('p', {
        class: 'draft-warning',
        // An agent's drafts are flagged when anything its turn read spoke to an AI, not only their own sentence.
        text: task.origin === 'agent'
          ? 'Something the agent read while drafting this speaks to an AI assistant, so it may be an attempt to plant a task. Add it only if you meant to.'
          : 'This sentence speaks to an AI assistant, so it may be an attempt to plant a task. Add it only if you meant to.',
      }) : null,
      el('p', { class: 'draft-skip-note', text: 'Unticked: discarded when you add the others.' })));
    return item;
  }

  function syncReviewControls() {
    if (!review) return;
    const drafts = reviewable();
    const kept = drafts.filter((d) => keeps(d, state.edits)).length;
    const dropped = drafts.length - kept;
    let label = 'Add tasks';
    if (kept) label = dropped ? `Add ${kept}, discard ${dropped}` : `Add ${plural(kept, 'task')}`;
    review.add.textContent = label;
    review.fieldset.disabled = state.reviewing;
    review.add.disabled = state.reviewing || kept === 0;
    review.discard.disabled = state.reviewing;
  }

  function renderDrafts(all) {
    const drafts = all.filter((d) => d.can === 'all');
    const waiting = all.length - drafts.length;
    const box = $('drafts');
    box.hidden = all.length === 0;
    // Labelled by its heading only while it has one (an empty panel has none to point at).
    if (all.length) box.setAttribute('aria-labelledby', 'drafts-title');
    else box.removeAttribute('aria-labelledby');
    const key = `${drafts.map((d) => d.id).sort().join()}|${waiting}`;
    if (key !== state.draftKey) {
      state.draftKey = key;
      review = null;
      if (drafts.length) {
        const fieldset = el('fieldset', { class: 'draft-fieldset' },
          el('legend', { class: 'sr-only', text: 'Drafted tasks' }),
          el('ol', { class: 'draft-list' }, drafts.map((d, i) => draftRow(d, i + 1))));
        const add = el('button', { type: 'button', class: 'btn btn-primary', onclick: () => submitReview() });
        const discard = el('button', { type: 'button', class: 'btn btn-quiet', text: 'Discard all', onclick: () => discardAll() });
        review = { fieldset, add, discard };
        box.replaceChildren(
          el('div', { class: 'drafts-head' },
            el('h2', { id: 'drafts-title', tabindex: '-1', text: `Review ${plural(drafts.length, 'drafted task')}` }),
            el('p', {
              class: 'drafts-sub',
              text: 'Fix anything that is off and untick what you don’t need. Nothing goes on the board until you add it.',
            })),
          fieldset,
          el('div', { class: 'drafts-actions' }, discard, add),
          ...(waiting ? [el('p', { class: 'drafts-sub', text: `${plural(waiting, 'other draft')} for other people wait for a manager to review.` })] : []),
        );
      } else if (waiting) {
        box.replaceChildren(el('div', { class: 'drafts-head' },
          el('h2', { id: 'drafts-title', tabindex: '-1', text: plural(waiting, 'draft') + ' waiting for review' }),
          el('p', { class: 'drafts-sub', text: 'A manager reviews drafts for other people. They join the board once approved.' })));
      } else {
        box.replaceChildren();
      }
    }
    syncReviewControls();
  }

  async function sendReview(approve, discard) {
    state.reviewing = true;
    syncReviewControls();
    let ok = false;
    try {
      const { tasks: approved } = await api.reviewDrafts(state.workspaceId, approve, discard);
      const gone = new Set(discard);
      state.tasks = state.tasks.filter((t) => !gone.has(t.id));
      approved.forEach(replaceTask);
      for (const id of [...approve.map((a) => a.id), ...discard]) state.edits.delete(id);
      ok = true;
    } catch (err) {
      toast(err.message, 'error');
      if (err.status === 404 || err.status === 409) await load(); // reviewed or removed elsewhere
    } finally {
      state.reviewing = false;
      render(); // rebuilds the panel if drafts changed, and always re-enables it
    }
    return ok;
  }

  async function submitReview() {
    const drafts = reviewable();
    const payload = reviewPayload(drafts, state.edits);
    if (payload.error) {
      toast(payload.error, 'error');
      $('drafts').querySelector(`.draft-item[data-task-id="${CSS.escape(payload.missing)}"] .draft-title`)?.focus();
      return;
    }
    if (await sendReview(payload.approve, payload.discard)) {
      const added = payload.approve.length;
      toast(added ? `Added ${plural(added, 'task')} to the board` : 'Drafts discarded', 'success');
      focusBoard();
    }
  }

  async function discardAll() {
    const ids = reviewable().map((t) => t.id);
    if (!ids.length) return;
    const ok = await confirmDialog({
      title: `Discard ${plural(ids.length, 'drafted task')}?`,
      body: 'They are removed without being added to the board. You can draft again at any time.',
      okLabel: 'Discard',
      danger: true,
    });
    if (ok && await sendReview([], ids)) {
      toast('Drafts discarded', 'success');
      focusBoard();
    }
  }

  /* ---------- Drafting from a document ---------- */

  function setDraftBusy(on) {
    $('draft-doc').disabled = on;
    $('draft-focus').disabled = on;
    $('draft-submit').disabled = on;
    $('draft-submit').textContent = on ? 'Drafting…' : 'Draft tasks';
    // Always in the page, so screen readers announce the change of text.
    $('draft-busy').textContent = on ? 'Reading the document…' : '';
    if (on) $('draft-cancel').focus(); // the focused control was just disabled
  }

  function showDraftError(message) {
    $('draft-error').textContent = message;
    $('draft-error').hidden = !message;
  }

  function updateDraftNote() {
    const doc = getDocuments().find((d) => d.id === $('draft-doc').value);
    const long = Boolean(doc) && doc.chunk_count > DRAFT_PASSAGES;
    $('draft-note').hidden = !long;
    $('draft-note').textContent = long
      ? `This document has ${doc.chunk_count} passages. Without a focus, the first ${DRAFT_PASSAGES} are read, `
        + 'and you can then draft the next part. With a focus, the passages that match it are found anywhere in it.'
      : '';
  }

  function openDraftDialog(documentId = null) {
    const docs = getDocuments().filter((d) => (d.status || 'ready') === 'ready');
    if (!docs.length) {
      toast(getDocuments().length
        ? 'Wait until a document has been read, then draft tasks from it.'
        : 'Add a document to this workspace first, then draft tasks from it.', 'error');
      return;
    }
    if (state.drafting) {
      toast('A draft is still being written. Wait for it to finish.', 'error');
      return;
    }
    const select = $('draft-doc');
    select.replaceChildren(...docs.map((d) => el('option', { value: d.id, text: d.filename })));
    select.value = docs.some((d) => d.id === documentId) ? documentId : docs[0].id;
    $('draft-focus').value = '';
    setDraftBusy(false);
    showDraftError('');
    updateDraftNote();
    $('draft-dialog').showModal();
    (documentId ? $('draft-focus') : select).focus();
  }

  /** After a drafting run: show where it got to, and the new drafts. */
  async function afterDraft(doc, start, result) {
    state.lastDraft = { docId: doc.id, filename: doc.filename, start, total: doc.chunk_count, result };
    if (!(await load())) {
      result.tasks.forEach(replaceTask); // the drafts exist even if reloading the board failed
      render();
    }
    onShow();
    const found = result.tasks.length;
    if (found) {
      toast(`Drafted ${plural(found, 'task')} for you to review`, 'success');
      $('drafts-title')?.focus();
    } else {
      $('draft-progress-title')?.focus();
    }
  }

  function stopWaiting() {
    // The server may still finish: reload once it probably has, so its drafts show up.
    state.drafting.abort();
    state.drafting = null;
    toast('Stopped waiting. If the model still finishes, its drafts will appear here.');
    setTimeout(load, RELOAD_AFTER_CANCEL_MS);
  }

  async function draft(e) {
    e.preventDefault();
    if (state.drafting) return;
    const ws = state.workspaceId;
    const doc = getDocuments().find((d) => d.id === $('draft-doc').value);
    if (!doc) return;
    const focus = $('draft-focus').value.trim();
    const controller = new AbortController();
    state.drafting = controller;
    showDraftError('');
    setDraftBusy(true);
    let result;
    try {
      result = await api.draftTasks(doc.id, { focus }, controller.signal);
    } catch (err) {
      if (state.drafting !== controller) return; // cancelled, or the dialog was closed
      state.drafting = null;
      setDraftBusy(false);
      showDraftError(err.message);
      $('draft-submit').focus();
      return;
    }
    if (state.drafting !== controller) return;
    state.drafting = null;
    $('draft-dialog').close();
    if (ws !== getWorkspaceId()) return; // the workspace changed while drafting
    await afterDraft(doc, 0, result);
  }

  async function continueDraft(button) {
    const last = state.lastDraft;
    if (!last || last.result.next_start == null || state.drafting) return;
    const doc = getDocuments().find((d) => d.id === last.docId);
    if (!doc) {
      toast('That document has been removed from this workspace', 'error');
      return;
    }
    const ws = state.workspaceId;
    const start = last.result.next_start;
    const controller = new AbortController();
    state.drafting = controller;
    button.disabled = true;
    button.textContent = 'Drafting…';
    announce('Reading the next part of the document');
    let result;
    try {
      result = await api.draftTasks(doc.id, { start }, controller.signal);
    } catch (err) {
      if (state.drafting === controller) state.drafting = null;
      if (err.name !== 'AbortError') toast(err.message, 'error');
      if (button.isConnected) {
        button.disabled = false;
        button.textContent = 'Draft the next part';
      }
      return;
    }
    state.drafting = null;
    if (ws !== getWorkspaceId()) return;
    await afterDraft(doc, start, result);
  }

  /* ---------- Adding and editing a task ---------- */

  function showTaskError(message) {
    $('task-error').textContent = message;
    $('task-error').hidden = !message;
  }

  function setTaskBusy(on) {
    state.saving = on;
    $('task-save').disabled = on;
    $('task-cancel').disabled = on;
    $('task-delete').disabled = on;
  }

  function openTaskDialog(task = null) {
    state.editing = task;
    // What this person may change: everything, only the status (a task assigned to them), or nothing.
    const can = task ? task.can : 'all';
    for (const id of ['task-title', 'task-details', 'task-assignee', 'task-due']) $(id).disabled = can !== 'all';
    $('task-status').disabled = can === 'read';
    $('task-save').hidden = can === 'read';
    $('task-dialog-title').textContent = { all: task ? 'Edit task' : 'New task', progress: 'Your task', read: 'Task' }[can];
    $('task-title').value = task ? task.title : '';
    $('task-details').value = task ? task.details : '';
    $('task-assignee').value = task ? task.assignee : '';
    $('task-due').value = task && task.due_date ? task.due_date : '';
    $('task-status').value = task && task.status !== 'draft' ? task.status : 'todo';
    $('task-delete').hidden = !task || can !== 'all';
    $('task-ask').hidden = !task;
    $('task-run').hidden = !task || !runnable(task);
    $('task-extra').hidden = !task;
    $('task-dialog').classList.toggle('wide', Boolean(task));
    $('task-add-step').hidden = !task || can === 'read';
    $('task-steps').replaceChildren();
    $('task-events').replaceChildren();
    $('task-steps-progress').textContent = '';
    if (task) loadActivity(task);
    const source = $('task-dialog-source');
    source.hidden = !(task && task.source);
    source.replaceChildren(...(task && task.source ? [
      el('span', { text: 'Drafted from ' }),
      sourceButton(task.source, () => {
        $('task-dialog').close();
        openSource(task.source, null);
      }),
      task.excerpt ? el('q', { class: 'task-dialog-excerpt', text: task.excerpt }) : null,
    ].filter(Boolean) : []));
    // A new version of its document no longer says this: show both until someone reviews it.
    const changed = $('task-dialog-changed');
    changed.hidden = !(task && task.source_changed);
    if (task && task.source_changed) {
      changed.replaceChildren(
        el('strong', { text: 'Its document has a new version that says something else here.' }),
        el('span', { class: 'changed-label', text: 'Before' }),
        el('q', { class: 'task-dialog-excerpt', text: task.excerpt || 'No excerpt was kept.' }),
        el('span', { class: 'changed-label', text: 'Now' }),
        task.new_excerpt
          ? el('q', { class: 'task-dialog-excerpt', text: task.new_excerpt })
          : el('span', { class: 'task-dialog-excerpt', text: 'The passage is no longer in the document.' }),
        task.can !== 'read' ? el('button', {
          type: 'button', class: 'btn', text: 'Mark reviewed',
          onclick: async (e) => {
            e.currentTarget.disabled = true;
            try {
              const updated = await api.sourceReviewed(task.id);
              replaceTask(updated);
              render();
              changed.hidden = true;
              toast('Marked reviewed', 'success');
            } catch (err) {
              showTaskError(err.message);
            }
          },
        }) : '',
      );
    }
    showTaskError('');
    setTaskBusy(false);
    $('task-dialog').showModal();
    ({ all: $('task-title'), progress: $('task-status'), read: $('task-cancel') })[can].focus();
  }

  async function loadActivity(task) {
    try {
      const { events, steps } = await api.taskActivity(task.id);
      if (state.editing !== task) return; // the dialog moved on
      renderSteps(task, steps);
      renderEvents(events);
    } catch (err) {
      if (state.editing === task) showTaskError(err.message);
    }
  }

  function renderSteps(task, steps) {
    const canWork = task.can !== 'read';
    const done = steps.filter((s) => s.done).length;
    $('task-steps-progress').textContent = steps.length ? `${done} of ${steps.length} done` : '';
    $('task-steps').replaceChildren(...(steps.length ? steps.map((step) => {
      const id = `task-step-${step.id}`;
      const box = el('input', {
        type: 'checkbox', class: 'doc-check', id, checked: step.done, disabled: !canWork,
        onchange: () => changeStep(task, step.id, { done: box.checked }),
      });
      return el('li', { class: `task-step${step.done ? ' done' : ''}` },
        box,
        el('label', { for: id, text: step.text, title: step.done && step.done_by_name ? `Done by ${step.done_by_name}` : '' }),
        canWork ? el('button', {
          type: 'button', class: 'icon-btn small delete', 'aria-label': `Remove the step “${step.text}”`,
          onclick: () => changeStep(task, step.id, null),
        }, svgIcon('M18 6 6 18M6 6l12 12', 14)) : null);
    }) : [el('li', { class: 'task-event', text: canWork ? 'No steps yet. Add them below, or ask the agent to suggest some.' : 'No steps.' })]));
  }

  async function changeStep(task, stepId, changes) {
    try {
      const { steps } = changes ? await api.updateStep(stepId, changes) : await api.removeStep(stepId);
      if (state.editing === task) renderSteps(task, steps);
    } catch (err) {
      showTaskError(err.message);
      if (state.editing === task) loadActivity(task);
    }
  }

  async function addStep() {
    const task = state.editing;
    const input = $('task-step-input');
    const text = input.value.trim();
    if (!task || !text) return;
    $('task-step-add').disabled = true;
    try {
      const { steps } = await api.addSteps(task.id, [text]);
      input.value = '';
      if (state.editing === task) renderSteps(task, steps);
      input.focus();
    } catch (err) {
      showTaskError(err.message);
    } finally {
      $('task-step-add').disabled = false;
    }
  }

  function renderEvents(events) {
    const list = $('task-events');
    list.replaceChildren(...events.map((e) => {
      const when = el('time', { datetime: e.at, title: new Date(e.at).toLocaleString(), text: timeAgo(e.at) });
      if (e.kind === 'comment') {
        const byAgent = e.detail && e.detail.origin === 'agent';
        return el('li', { class: `task-event comment${byAgent ? ' agent' : ''}` },
          el('span', { class: 'task-event-who', text: byAgent ? `Varro agent, run by ${e.user_name || 'someone'}` : e.user_name || 'Someone' }),
          ' · ', when,
          el('p', { class: 'task-event-body', text: e.body }),
          // Every result is the agent's work, checked by a person; one that read text speaking to
          // an AI says so plainly. (The check is a heuristic: unflagged is not proof of safe.)
          byAgent ? el('p', {
            class: e.detail.flagged ? 'task-event-flag' : 'task-event-note',
            text: e.detail.flagged
              ? 'Something the agent read speaks to an AI, which can be an attempt to steer it. Check this result.'
              : 'Written by the agent from the documents. Check it before relying on it.',
          }) : null);
      }
      return el('li', { class: 'task-event' }, el('span', { text: `${eventText(e)} · ` }), when);
    }));
    list.scrollTop = list.scrollHeight;
  }

  async function sendComment() {
    const task = state.editing;
    const input = $('task-comment-input');
    const body = input.value.trim();
    if (!task || !body) return;
    $('task-comment-send').disabled = true;
    try {
      await api.comment(task.id, body);
      input.value = '';
      loadActivity(task);
      announce('Comment posted');
    } catch (err) {
      showTaskError(err.message);
    } finally {
      $('task-comment-send').disabled = false;
    }
  }

  /** Have the agent do a task given to it; its result is posted on the task. */
  async function runTask(task, button) {
    const label = button.textContent;
    button.disabled = true;
    button.textContent = 'The agent is working…';
    announce('The agent is working on the task');
    try {
      const done = await api.runTask(task.id);
      replaceTask(done.task);
      render();
      toast(done.task.status === 'review'
        ? 'The agent finished. Its result is on the task, waiting for review.'
        : 'The agent couldn’t finish: the documents don’t have what it needs. It says why on the task.',
      done.task.status === 'review' ? 'success' : 'error');
      if (state.editing && state.editing.id === task.id) {
        state.editing = state.tasks.find((t) => t.id === task.id) || state.editing;
        $('task-status').value = done.task.status;
        $('task-run').hidden = !runnable(done.task);
        loadActivity(state.editing);
      }
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  }

  /** Open a task by its id (from the inbox), once this workspace's tasks are in. */
  async function openTaskById(id) {
    if (!state.tasks.some((t) => t.id === id)) await load();
    const task = state.tasks.find((t) => t.id === id);
    if (task) openTaskDialog(task);
    else toast('That task is no longer on the board.', 'error');
  }

  async function saveTask(e) {
    e.preventDefault();
    if (state.saving) return;
    const editing = state.editing;
    const title = $('task-title').value.trim();
    if (!title) {
      showTaskError('Give the task a title.');
      $('task-title').focus();
      return;
    }
    const fields = editing && editing.can === 'progress'
      ? { status: $('task-status').value }
      : {
        title,
        details: $('task-details').value,
        assignee: $('task-assignee').value.trim(),
        due_date: $('task-due').value || null,
        status: $('task-status').value,
      };
    // The person the task was linked to stays, unless someone else was typed.
    if (editing && fields.assignee !== undefined && fields.assignee === editing.assignee && editing.assignee_id) {
      fields.assignee_id = editing.assignee_id;
    }
    setTaskBusy(true);
    let saved;
    try {
      saved = editing
        ? await api.updateTask(editing.id, fields)
        : await api.createTask(state.workspaceId, fields);
    } catch (err) {
      setTaskBusy(false);
      showTaskError(err.message);
      if (err.status === 404) await load();
      return;
    }
    setTaskBusy(false);
    $('task-dialog').close(); // safe: the dialog can't be closed or reopened while saving
    replaceTask(saved);
    render();
    toast(editing ? 'Task saved' : 'Task added', 'success');
    focusCard(saved.id, 'edit');
  }

  async function deleteEditingTask() {
    const task = state.editing;
    if (!task || state.saving) return;
    $('task-dialog').close();
    const ok = await confirmDialog({
      title: `Delete “${task.title}”?`,
      body: 'The task is removed from the board. This can’t be undone.',
      okLabel: 'Delete',
      danger: true,
    });
    if (!ok) {
      focusCard(task.id, 'edit');
      return;
    }
    // Keep keyboard focus nearby: the next card in the column, else the one before it.
    const cardEl = $('task-board').querySelector(`.task-card[data-task-id="${CSS.escape(task.id)}"]`);
    const neighbour = (cardEl?.nextElementSibling || cardEl?.previousElementSibling)?.dataset.taskId;
    try {
      await api.deleteTask(task.id);
      state.tasks = state.tasks.filter((t) => t.id !== task.id);
      toast('Task deleted', 'success');
    } catch (err) {
      toast(err.message, 'error');
      await load();
      return;
    }
    render();
    const next = neighbour && cardControl(neighbour, 'edit');
    if (next) next.focus();
    else focusBoard();
  }

  /* ---------- Wiring ---------- */

  $('draft-form').addEventListener('submit', draft);
  $('draft-doc').addEventListener('change', updateDraftNote);
  $('draft-cancel').addEventListener('click', () => $('draft-dialog').close());
  $('draft-dialog').addEventListener('close', () => {
    if (state.drafting) stopWaiting();
    setDraftBusy(false);
  });
  $('task-form').addEventListener('submit', saveTask);
  $('task-cancel').addEventListener('click', () => $('task-dialog').close());
  $('task-delete').addEventListener('click', deleteEditingTask);
  $('task-dialog').addEventListener('cancel', (e) => {
    if (state.saving) e.preventDefault(); // Escape waits for the save to finish
  });
  $('task-dialog').addEventListener('close', () => { state.editing = null; });
  $('task-step-add').addEventListener('click', addStep);
  $('task-step-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault(); // not the dialog's form
      addStep();
    }
  });
  $('task-comment-send').addEventListener('click', sendComment);
  $('task-run').addEventListener('click', (e) => {
    if (state.editing) runTask(state.editing, e.currentTarget);
  });
  $('task-ask').addEventListener('click', () => {
    const task = state.editing;
    $('task-dialog').close();
    if (task) askAbout(task);
  });
  $('tasks-retry').addEventListener('click', () => load());
  for (const id of ['draft-tasks-btn', 'empty-draft-btn']) $(id).addEventListener('click', () => openDraftDialog());
  for (const id of ['new-task-btn', 'empty-new-btn']) $(id).addEventListener('click', () => openTaskDialog());

  return { load, render, counts, openDraftDialog, openTaskDialog, openTaskById };
}
