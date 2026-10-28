/* Sentinel RAG: the tasks board, drafting tasks from a document, and reviewing the drafts.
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
  { status: 'done', label: 'Done' },
];
const STATUS_LABEL = Object.fromEntries(COLUMNS.map((c) => [c.status, c.label]));

const ICON_PERSON = 'M20 21a8 8 0 0 0-16 0M12 13a5 5 0 1 0 0-10 5 5 0 0 0 0 10z';
const ICON_CALENDAR = 'M8 2v4M16 2v4M3 9h18M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z';
const ICON_SOURCE = 'M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5';

/** Today as YYYY-MM-DD in local time, to compare with due dates. */
function todayIso() {
  const t = new Date();
  return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;
}

function formatDate(iso) {
  const [y, m, d] = iso.split('-').map(Number);
  const opts = { day: 'numeric', month: 'short' };
  if (y !== new Date().getFullYear()) opts.year = 'numeric';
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
    approve.push({
      id: draft.id,
      title,
      details: edit.details ?? draft.details,
      assignee: (edit.assignee ?? draft.assignee).trim(),
      due_date: (edit.due ?? draft.due_date ?? '') || null,
    });
  }
  return { approve, discard };
}

export function createTasks({
  el, svgIcon, toast, announce, confirmDialog, plural,
  getWorkspaceId, getDocuments, openSource, onChange, onShow,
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
    open: countWhere((t) => t.status === 'todo' || t.status === 'doing'),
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
    if (task.source) meta.push(sourceButton(task.source, (e) => openSource(task.source, e.currentTarget)));
    const status = el('select', {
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
      el('div', { class: 'task-foot' }, status),
    );
    return item;
  }

  function renderBoard(tasks) {
    const box = $('task-board');
    box.hidden = tasks.length === 0;
    const today = todayIso();
    box.replaceChildren(...COLUMNS.map(({ status, label }) => {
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
      return;
    }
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
      notes.push('This part of the document contains text addressed to AI assistants. Sentinel doesn’t follow it; any draft that comes from it is flagged and left unticked.');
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
        text: 'This sentence speaks to an AI assistant, so it may be an attempt to plant a task. Add it only if you meant to.',
      }) : null,
      el('p', { class: 'draft-skip-note', text: 'Unticked: discarded when you add the others.' })));
    return item;
  }

  function syncReviewControls() {
    if (!review) return;
    const drafts = state.tasks.filter((t) => t.status === 'draft');
    const kept = drafts.filter((d) => keeps(d, state.edits)).length;
    const dropped = drafts.length - kept;
    let label = 'Add tasks';
    if (kept) label = dropped ? `Add ${kept}, discard ${dropped}` : `Add ${plural(kept, 'task')}`;
    review.add.textContent = label;
    review.fieldset.disabled = state.reviewing;
    review.add.disabled = state.reviewing || kept === 0;
    review.discard.disabled = state.reviewing;
  }

  function renderDrafts(drafts) {
    const box = $('drafts');
    box.hidden = drafts.length === 0;
    const key = drafts.map((d) => d.id).sort().join();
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
        );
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
    const drafts = state.tasks.filter((t) => t.status === 'draft');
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
    const ids = state.tasks.filter((t) => t.status === 'draft').map((t) => t.id);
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
    $('task-dialog-title').textContent = task ? 'Edit task' : 'New task';
    $('task-title').value = task ? task.title : '';
    $('task-details').value = task ? task.details : '';
    $('task-assignee').value = task ? task.assignee : '';
    $('task-due').value = task && task.due_date ? task.due_date : '';
    $('task-status').value = task && task.status !== 'draft' ? task.status : 'todo';
    $('task-delete').hidden = !task;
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
    showTaskError('');
    setTaskBusy(false);
    $('task-dialog').showModal();
    $('task-title').focus();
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
    const fields = {
      title,
      details: $('task-details').value,
      assignee: $('task-assignee').value.trim(),
      due_date: $('task-due').value || null,
      status: $('task-status').value,
    };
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
  $('tasks-retry').addEventListener('click', () => load());
  for (const id of ['draft-tasks-btn', 'empty-draft-btn']) $(id).addEventListener('click', () => openDraftDialog());
  for (const id of ['new-task-btn', 'empty-new-btn']) $(id).addEventListener('click', () => openTaskDialog());

  return { load, render, counts, openDraftDialog, openTaskDialog };
}
