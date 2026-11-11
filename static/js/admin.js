/* Varro RAG: the People and access page, for admins in team mode.
 *
 * People (add, change role, reset a password, deactivate, export, delete), who can open each workspace, and
 * the activity log. Names, emails and log details are set with textContent only.
 */
import { api } from './api.js';

const $ = (id) => document.getElementById(id);

const ACTION_TEXT = {
  'auth.setup': 'Set up Varro',
  'auth.login': 'Signed in',
  'auth.login_failed': 'A sign-in failed',
  'auth.logout': 'Signed out',
  'auth.password_changed': 'Changed their password',
  'user.created': 'Added a person',
  'user.updated': 'Changed a person',
  'user.exported': "Downloaded a person's data",
  'user.deleted': 'Deleted a person',
  'account.exported': 'Downloaded their own data',
  'workspace.created': 'Created a workspace',
  'workspace.renamed': 'Renamed a workspace',
  'workspace.deleted': 'Deleted a workspace',
  'workspace.member_added': 'Gave access to a workspace, or changed a role',
  'workspace.member_removed': 'Removed access to a workspace',
  'document.added': 'Added a document',
  'document.removed': 'Removed a document',
  'document.retried': 'Read a document again',
  'task.assigned': 'Assigned a task',
  'task.updated': 'Changed a task',
  'task.deleted': 'Deleted a task',
  'task.reviewed': 'Reviewed drafted tasks',
  'agent.applied': 'Applied what the agent proposed',
  'agent.dismissed': 'Dismissed what the agent proposed',
  'settings.changed': 'Changed search settings',
  'settings.reset': 'Reset search settings',
  'provider.saved': 'Saved a model provider',
  'provider.key_removed': 'Removed a saved API key',
  'provider.activated': 'Switched the answering model',
};

const WORKSPACE_ROLES = [
  ['viewer', 'Viewer: reads and asks'],
  ['member', 'Member: keeps their own tasks'],
  ['manager', 'Manager: assigns and approves'],
];
const ROLE_TEXT = { viewer: 'a viewer', member: 'a member', manager: 'a manager' };

/** A password to hand to someone once: 16 characters from an unambiguous alphabet. */
export function generatePassword(length = 16, random = (n) => crypto.getRandomValues(new Uint32Array(n))) {
  const alphabet = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  const limit = Math.floor(2 ** 32 / alphabet.length) * alphabet.length; // no modulo bias
  let out = '';
  while (out.length < length) {
    for (const n of random(length)) {
      if (n < limit && out.length < length) out += alphabet[n % alphabet.length];
    }
  }
  return out;
}

function downloadIcon() {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  for (const [k, v] of Object.entries({
    viewBox: '0 0 24 24', width: '16', height: '16', fill: 'none', stroke: 'currentColor',
    'stroke-width': '1.7', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true',
  })) svg.setAttribute(k, v);
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', 'M12 4v11M7 10l5 5 5-5M5 20h14');
  svg.append(path);
  return svg;
}

/** What an activity entry says, in plain words. */
export function describeEntry(entry) {
  const what = ACTION_TEXT[entry.action] || entry.action;
  const d = entry.detail || {};
  const bits = [];
  for (const key of ['name', 'user', 'filename', 'provider', 'role']) {
    if (typeof d[key] === 'string' && d[key]) bits.push(d[key]);
  }
  if (Array.isArray(d.fields) && d.fields.length) bits.push(d.fields.join(', '));
  return bits.length ? `${what}: ${bits.join(' · ')}` : what;
}

export function createAdmin({ el, toast, confirmDialog, timeAgo, getMe, getWorkspaces }) {
  let people = [];
  let oldest = null; // the id to page back from in the activity log

  /* ---------- People ---------- */

  function roleSelect(person) {
    const me = getMe();
    const select = el('select', {
      class: 'input adm-role', 'aria-label': `Role for ${person.name}`,
      disabled: person.id === me.id, // nobody changes their own role
    },
    el('option', { value: 'member', text: 'Member', selected: person.role === 'member' }),
    el('option', { value: 'admin', text: 'Admin', selected: person.role === 'admin' }));
    select.addEventListener('change', () => update(person, { role: select.value }, `${person.name} is now ${select.value === 'admin' ? 'an admin' : 'a member'}`));
    return select;
  }

  async function update(person, changes, done) {
    try {
      await api.updateUser(person.id, changes);
      toast(done, 'success');
    } catch (err) {
      toast(err.message, 'error');
    }
    await loadPeople();
  }

  async function resetPassword(person) {
    const ok = await confirmDialog({
      title: `Reset ${person.name}'s password?`,
      body: 'A new password is generated and shown once. They are signed out everywhere and choose their own at their next sign-in.',
      okLabel: 'Reset password',
    });
    if (!ok) return;
    const password = generatePassword();
    try {
      await api.updateUser(person.id, { password });
    } catch (err) {
      toast(err.message, 'error');
      return;
    }
    // Shown only once it worked, so the admin never hands out a password that was refused.
    await confirmDialog({
      title: `New password for ${person.name}`,
      body: `${password}  Share it with them privately. It won't be shown again.`,
      okLabel: 'Done',
    });
    await loadPeople();
  }

  async function setActive(person, active) {
    if (!active) {
      const ok = await confirmDialog({
        title: `Deactivate ${person.name}?`,
        body: 'They are signed out at once and can no longer sign in. Their tasks and the activity log keep their name.',
        okLabel: 'Deactivate',
        danger: true,
      });
      if (!ok) return;
    }
    await update(person, { active }, active ? `${person.name} can sign in again` : `${person.name} was deactivated`);
  }

  async function deletePerson(person) {
    const ok = await confirmDialog({
      title: `Delete ${person.name} for good?`,
      body: 'Their account, conversations, questions to managers and notifications are erased. Tasks and comments stay for the workspace, under "Deleted person". This can\'t be undone: download their data first if they asked for it.',
      okLabel: 'Delete for good',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteUser(person.id);
      toast(`${person.name} was deleted`, 'success');
    } catch (err) {
      toast(err.message, 'error');
    }
    await loadPeople();
  }

  function personRow(person) {
    const me = getMe();
    const isMe = person.id === me.id;
    const actions = el('span', { class: 'adm-actions' });
    if (!isMe) {
      actions.append(
        el('button', { type: 'button', class: 'btn btn-quiet', text: 'Reset password', onclick: () => resetPassword(person) }),
        person.active
          ? el('button', { type: 'button', class: 'btn btn-quiet danger-text', text: 'Deactivate', onclick: () => setActive(person, false) })
          : el('button', { type: 'button', class: 'btn btn-quiet', text: 'Reactivate', onclick: () => setActive(person, true) }),
      );
    }
    actions.append(el('a', {
      class: 'icon-btn', href: api.userExportUrl(person.id), download: '',
      'aria-label': `Download ${person.name}'s data`, title: `Download ${person.name}'s data`,
    }, downloadIcon()));
    if (!isMe && !person.active) {
      actions.append(el('button', {
        type: 'button', class: 'btn btn-quiet danger-text', text: 'Delete',
        'aria-label': `Delete ${person.name} for good`, onclick: () => deletePerson(person),
      }));
    }
    return el('tr', { class: person.active ? '' : 'inactive' },
      el('td', {},
        el('span', { class: 'adm-name', text: isMe ? `${person.name} (you)` : person.name }),
        el('span', { class: 'adm-email', text: person.active ? person.email : `${person.email} · deactivated` })),
      el('td', {}, roleSelect(person)),
      el('td', { class: 'col-wide adm-when', title: person.last_login_at ? new Date(person.last_login_at).toLocaleString() : '' },
        person.last_login_at ? timeAgo(person.last_login_at) : 'Never'),
      el('td', {}, actions));
  }

  async function loadPeople() {
    try {
      people = (await api.users()).users;
    } catch (err) {
      toast(err.message, 'error');
      return;
    }
    $('adm-people-rows').replaceChildren(...people.filter((p) => p.email !== 'owner@localhost').map(personRow));
    await loadMembers();
  }

  /* ---------- Workspace access ---------- */

  async function loadMembers() {
    const select = $('adm-ws');
    const workspaces = getWorkspaces();
    const chosen = select.value;
    select.replaceChildren(...workspaces.map((w) => el('option', { value: w.id, text: w.name })));
    if (workspaces.some((w) => w.id === chosen)) select.value = chosen;
    const ws = select.value;
    const list = $('adm-members');
    if (!ws) {
      list.replaceChildren(el('li', { class: 'lib-muted', text: 'No workspaces yet.' }));
      return;
    }
    let inWorkspace;
    try {
      inWorkspace = new Map((await api.people(ws)).members.map((m) => [m.id, m]));
    } catch (err) {
      toast(err.message, 'error');
      return;
    }
    const active = people.filter((p) => p.active && p.email !== 'owner@localhost');
    list.replaceChildren(...active.map((person) => {
      const id = `adm-member-${person.id}`;
      const admin = person.role === 'admin';
      const current = inWorkspace.get(person.id);
      const box = el('input', {
        type: 'checkbox', class: 'doc-check', id,
        checked: admin || Boolean(current?.member),
        disabled: admin,
      });
      // What they may do here: read and ask, keep their own work, or run the workspace.
      const role = el('select', {
        class: 'input adm-role', 'aria-label': `${person.name}'s role in this workspace`,
        hidden: admin || !current?.member,
      }, ...WORKSPACE_ROLES.map(([value, text]) => el('option', {
        value, text, selected: value === (current?.workspace_role || 'member'),
      })));
      const save = async (change) => {
        box.disabled = true;
        role.disabled = true;
        try {
          if (box.checked) await api.addMember(ws, person.id, role.value);
          else await api.removeMember(ws, person.id);
          if (change === 'role') toast(`${person.name} is now ${ROLE_TEXT[role.value]} here`, 'success');
        } catch (err) {
          if (change === 'access') box.checked = !box.checked;
          toast(err.message, 'error');
          await loadMembers();
          return;
        }
        role.hidden = !box.checked;
        box.disabled = false;
        role.disabled = false;
      };
      box.addEventListener('change', () => save('access'));
      role.addEventListener('change', () => save('role'));
      return el('li', { class: 'adm-member' }, box,
        el('label', { for: id },
          el('span', { class: 'adm-name', text: person.name }),
          el('span', { class: 'adm-email', text: admin ? 'Admin: manages every workspace' : person.email })),
        role);
    }));
  }

  /* ---------- Activity ---------- */

  async function loadLog({ more = false } = {}) {
    const rows = $('adm-log-rows');
    let entries;
    try {
      entries = (await api.audit({ before: more ? oldest : undefined, action: $('adm-log-filter').value })).entries;
    } catch (err) {
      toast(err.message, 'error');
      return;
    }
    const built = entries.map((e) => el('tr', {},
      el('td', { class: 'adm-when', title: new Date(e.at).toLocaleString() }, timeAgo(e.at)),
      el('td', { text: e.user_name || (e.action === 'auth.login_failed' ? 'Someone' : 'A removed account') }),
      el('td', { text: describeEntry(e) })));
    if (more) rows.append(...built);
    else rows.replaceChildren(...built);
    if (!more && !entries.length) rows.replaceChildren(el('tr', {}, el('td', { colspan: '3', class: 'lib-muted', text: 'Nothing yet.' })));
    oldest = entries.length ? entries[entries.length - 1].id : oldest;
    $('adm-log-more').hidden = entries.length < 100;
  }

  /* ---------- Adding someone ---------- */

  async function addPerson(e) {
    e.preventDefault();
    const error = $('adm-add-error');
    const body = {
      name: $('adm-add-name').value.trim(),
      email: $('adm-add-email').value.trim(),
      role: $('adm-add-role').value,
      password: $('adm-add-password').value,
    };
    const problem = !body.name ? 'Enter their name.'
      : !body.email ? 'Enter their email address.'
        : body.password.length < 10 ? 'Use a first password of at least 10 characters, or generate one.' : '';
    error.hidden = !problem;
    error.textContent = problem;
    if (problem) return;
    try {
      await api.createUser(body);
      toast(`${body.name} can now sign in`, 'success');
      $('adm-add').reset();
      await loadPeople();
    } catch (err) {
      error.hidden = false;
      error.textContent = err.message;
    }
  }

  function bind() {
    $('adm-add').addEventListener('submit', addPerson);
    $('adm-add-generate').addEventListener('click', () => {
      $('adm-add-password').value = generatePassword();
      $('adm-add-password').select();
    });
    $('adm-ws').addEventListener('change', loadMembers);
    $('adm-log-filter').addEventListener('change', () => { oldest = null; loadLog(); });
    $('adm-log-more').addEventListener('click', () => loadLog({ more: true }));
  }

  bind();

  return {
    async open() {
      oldest = null;
      await Promise.all([loadPeople(), loadLog()]);
    },
  };
}
