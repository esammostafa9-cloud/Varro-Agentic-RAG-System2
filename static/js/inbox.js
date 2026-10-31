/* Varro RAG: the inbox. Tasks assigned to you in every workspace you can open, and what you
 * were told about tasks that concern you (assigned, moved, commented on).
 *
 * Titles, names and workspace names are other people's text: set with textContent only.
 */
import { api } from './api.js';
import { formatDate } from './tasks.js';

const $ = (id) => document.getElementById(id);

const STATUS = { todo: 'To do', doing: 'In progress', blocked: 'Waiting', review: 'Needs review', done: 'Done' };

/** What a notification says, in plain words. */
export function describeNotification(n) {
  const who = n.actor_name || 'Someone';
  const what = n.task_title ? `“${n.task_title}”` : 'a task that was removed';
  if (n.kind === 'assigned') return `${who} gave you ${what}`;
  if (n.kind === 'status') return `${who} moved ${what} to ${STATUS[n.task_status] || 'a new status'}`;
  if (n.kind === 'source') return `The document behind ${what} has a new version: check it`;
  return `${who} commented on ${what}`;
}

/** Due-date wording for one of your tasks, and whether it is late. */
export function dueText(task, today) {
  if (!task.due_date) return { text: '', late: false };
  const date = formatDate(task.due_date, Number(today.slice(0, 4))); // as the board writes it
  if (task.status === 'done') return { text: `Due ${date}`, late: false };
  if (task.due_date < today) return { text: `Overdue · ${date}`, late: true };
  if (task.due_date === today) return { text: 'Due today', late: false };
  return { text: `Due ${date}`, late: false };
}

export function createInbox({ el, toast, timeAgo, openTask, onUnread, getWorkspace }) {
  const state = { loading: false };

  function item(classes, onOpen, title, meta, side, sideClass = '') {
    return el('li', { class: `inbox-item ${classes}`.trim() },
      el('button', { type: 'button', class: 'inbox-open', onclick: onOpen },
        el('span', { class: 'inbox-main' },
          el('span', { class: 'inbox-title', text: title }),
          el('span', { class: 'inbox-meta', text: meta })),
        el('span', { class: `inbox-side ${sideClass}`.trim(), text: side })));
  }

  function renderMine(tasks) {
    const today = new Date().toLocaleDateString('en-CA'); // YYYY-MM-DD in local time
    const list = $('inbox-mine');
    if (!tasks.length) {
      list.replaceChildren(el('li', { class: 'inbox-empty', text: 'Nothing is assigned to you.' }));
      return;
    }
    list.replaceChildren(...tasks.map((t) => {
      const due = dueText(t, today);
      const from = t.approved_by_name || t.created_by_name;
      const meta = [t.workspace_name, STATUS[t.status] || t.status, from ? `from ${from}` : ''].filter(Boolean).join(' · ');
      return item(t.status === 'done' ? 'done' : '', () => openTask(t.workspace_id, t.id), t.title, meta, due.text,
        due.late ? 'overdue' : '');
    }));
  }

  function renderUpdates(notifications) {
    const list = $('inbox-updates');
    if (!notifications.length) {
      list.replaceChildren(el('li', { class: 'inbox-empty', text: 'No updates yet.' }));
      return;
    }
    list.replaceChildren(...notifications.map((n) => item(
      n.read_at ? '' : 'unread',
      async () => {
        if (!n.read_at) await markRead([n.id]);
        if (n.task_id) openTask(n.workspace_id, n.task_id);
      },
      describeNotification(n),
      n.workspace_name,
      timeAgo(n.created_at),
    )));
  }

  /** For managers: each person's load in the open workspace, what needs attention, and the
   * questions people sent because the documents didn't answer them. */
  async function loadTeam() {
    const ws = getWorkspace();
    const manages = ws && (ws.role === 'admin' || ws.role === 'manager');
    $('inbox-team').hidden = !manages;
    if (!manages) return;
    let view;
    let requests;
    try {
      [view, { requests }] = await Promise.all([api.overview(ws.id), api.infoRequests(ws.id)]);
    } catch (err) {
      toast(err.message, 'error');
      return;
    }
    $('inbox-team-workspace').textContent = ws.name;
    const total = view.open + view.done;
    $('inbox-team-totals').textContent = total
      ? `${view.done} of ${total} tasks done, ${view.open} open`
      : 'No tasks on the board yet.';
    $('inbox-team-rows').replaceChildren(...view.people.map((p) => el('tr', {},
      el('td', { text: p.person }),
      el('td', { class: 'num', text: String(p.open) }),
      el('td', { class: `num${p.overdue ? ' late' : ''}`, text: String(p.overdue) }),
      el('td', { class: 'num', text: String(p.waiting) }),
      el('td', { class: 'num', text: String(p.review) }),
      el('td', { class: 'num col-wide', text: String(p.done_this_week) }))));
    const today = new Date().toLocaleDateString('en-CA');
    $('inbox-attention').replaceChildren(...(view.attention.length ? view.attention.map((t) => {
      const due = dueText(t, today);
      return item('', () => openTask(ws.id, t.id), t.title,
        [STATUS[t.status] || t.status, t.assignee || 'Nobody'].join(' · '), due.text, due.late ? 'overdue' : '');
    }) : [el('li', { class: 'inbox-empty', text: 'Nothing is stuck or late.' })]));
    $('inbox-requests').replaceChildren(...(requests.length ? requests.map((r) => el('li', { class: 'inbox-item' },
      el('div', { class: 'inbox-request' },
        el('span', { class: 'inbox-main' },
          el('span', { class: 'inbox-title', text: r.question }),
          el('span', { class: 'inbox-meta', text: `${r.asked_by || 'Someone'} · ${timeAgo(r.created_at)}` })),
        el('button', {
          type: 'button', class: 'btn btn-quiet', text: 'Mark handled',
          onclick: async (e) => {
            e.currentTarget.disabled = true;
            try {
              await api.resolveRequest(r.id);
              loadTeam();
            } catch (err) {
              toast(err.message, 'error');
            }
          },
        })))) : [el('li', { class: 'inbox-empty', text: 'Nobody has said anything is missing.' })]));
  }

  async function markRead(ids) {
    try {
      const result = await api.readNotifications(ids);
      onUnread(result.unread);
      renderUpdates(result.notifications);
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  async function load() {
    if (state.loading) return;
    state.loading = true;
    try {
      const [mine, notes, brief] = await Promise.all([api.myTasks(), api.notifications(), api.brief()]);
      renderBrief(brief);
      renderMine(mine.tasks);
      loadTeam();
      renderUpdates(notes.notifications);
      onUnread(notes.unread);
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      state.loading = false;
    }
  }

  /** Only the unread count, for the badge in the sidebar. */
  async function refreshCount() {
    try {
      onUnread((await api.notifications()).unread);
    } catch { /* the badge waits for the next try */ }
  }

  function renderBrief(brief) {
    const text = $('inbox-brief-text');
    if (brief && brief.text) {
      text.textContent = brief.text;
      text.classList.add('written');
      $('inbox-brief-write').hidden = true;
    }
  }

  async function writeBrief() {
    const button = $('inbox-brief-write');
    button.disabled = true;
    button.textContent = 'Writing…';
    try {
      renderBrief(await api.writeBrief());
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      button.disabled = false;
      button.textContent = 'Write my brief';
    }
  }

  $('inbox-read-all').addEventListener('click', () => markRead(undefined));
  $('inbox-brief-write').addEventListener('click', writeBrief);

  return { load, refreshCount };
}
