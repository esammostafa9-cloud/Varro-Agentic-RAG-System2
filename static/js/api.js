/* Varro RAG: API client. All network access goes through this module. */

export class ApiError extends Error {
  constructor(message, status, code = '') {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

/** The session ended (or never began): the app listens for this and shows the sign-in screen. */
function signedOut(data, status) {
  if (status === 401 && data && data.code === 'auth_required') {
    window.dispatchEvent(new CustomEvent('sentinel:signed-out'));
  } else if (status === 403 && data && data.code === 'password_change_required') {
    window.dispatchEvent(new CustomEvent('sentinel:password-change'));
  }
}

function errorMessage(data, status) {
  if (data && typeof data.detail === 'string') return data.detail;
  if (data && Array.isArray(data.detail) && data.detail.length) {
    return data.detail.map((d) => d.msg || 'Invalid input').join('; ');
  }
  if (status === 429) return 'Too many requests. Wait a moment and try again.';
  if (status === 413) return 'That file is too large.';
  if (status === 0) return 'Could not reach the server. Is it running?';
  return `Request failed (${status})`;
}

async function readJson(res) {
  const type = res.headers.get('content-type') || '';
  if (!type.includes('application/json')) return null;
  try {
    return await res.json();
  } catch {
    return null;
  }
}

async function request(path, { method = 'GET', body, signal } = {}) {
  const opts = { method, headers: {}, signal };
  if (body instanceof FormData) {
    opts.body = body; // a file: the browser sets the multipart type itself
  } else if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (err) {
    if (err.name === 'AbortError') throw err;
    throw new ApiError(errorMessage(null, 0), 0);
  }
  if (res.status === 204) return null;
  const data = await readJson(res);
  if (!res.ok) {
    signedOut(data, res.status);
    throw new ApiError(errorMessage(data, res.status), res.status, data && data.code ? data.code : '');
  }
  return data;
}

const enc = encodeURIComponent;

const query = (params) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ''));
  return q.toString() ? `?${q}` : '';
};

export const api = {
  me: () => request('/api/auth/me'),
  setup: (body) => request('/api/auth/setup', { method: 'POST', body }),
  login: (email, password) => request('/api/auth/login', { method: 'POST', body: { email, password } }),
  logout: () => request('/api/auth/logout', { method: 'POST' }),
  changePassword: (current, next) => request('/api/auth/password', {
    method: 'POST', body: { current_password: current, new_password: next },
  }),
  users: () => request('/api/admin/users'),
  createUser: (body) => request('/api/admin/users', { method: 'POST', body }),
  updateUser: (id, changes) => request(`/api/admin/users/${enc(id)}`, { method: 'PATCH', body: changes }),
  deleteUser: (id) => request(`/api/admin/users/${enc(id)}`, { method: 'DELETE' }),
  userExportUrl: (id) => `/api/admin/users/${enc(id)}/export`,
  people: (ws) => request(`/api/workspaces/${enc(ws)}/people`),
  addMember: (ws, user, role = 'member') => request(`/api/admin/workspaces/${enc(ws)}/members/${enc(user)}`, {
    method: 'PUT', body: { role },
  }),
  removeMember: (ws, user) => request(`/api/admin/workspaces/${enc(ws)}/members/${enc(user)}`, { method: 'DELETE' }),
  audit: ({ before, action } = {}) => request(`/api/admin/audit${query({ before, action })}`),

  health: () => request('/api/health'),
  settings: () => request('/api/settings'),
  usage: () => request('/api/usage'),
  patchSettings: (changes) => request('/api/settings', { method: 'PATCH', body: changes }),
  resetSettings: () => request('/api/settings/reset', { method: 'POST' }),
  models: () => request('/api/models'),
  setModel: (provider) => request('/api/models/active', { method: 'PUT', body: { provider } }),
  /** Tests the key, model or address with the provider before saving; the key never comes back. */
  saveProvider: (id, body) => request(`/api/providers/${enc(id)}`, { method: 'PUT', body }),
  forgetProviderKey: (id) => request(`/api/providers/${enc(id)}/key`, { method: 'DELETE' }),
  providerModels: (id) => request(`/api/providers/${enc(id)}/models`),
  /** The provider that answers you (null: the workspace default). */
  setMyModel: (provider) => request('/api/me/model', { method: 'PUT', body: { provider } }),

  workspaces: () => request('/api/workspaces'),
  createWorkspace: (name) => request('/api/workspaces', { method: 'POST', body: { name } }),
  renameWorkspace: (id, name) => request(`/api/workspaces/${enc(id)}`, { method: 'PATCH', body: { name } }),
  deleteWorkspace: (id) => request(`/api/workspaces/${enc(id)}`, { method: 'DELETE' }),

  documents: (ws) => request(`/api/workspaces/${enc(ws)}/documents`),
  documentUsage: (ws) => request(`/api/workspaces/${enc(ws)}/document-usage`),
  documentProgress: (ws) => request(`/api/workspaces/${enc(ws)}/documents/progress`),
  graph: (ws) => request(`/api/workspaces/${enc(ws)}/graph`),
  addUrl: (ws, url) => request(`/api/workspaces/${enc(ws)}/documents/url`, { method: 'POST', body: { url } }),
  deleteDocument: (id) => request(`/api/documents/${enc(id)}`, { method: 'DELETE' }),
  regenerateSummary: (id) => request(`/api/documents/${enc(id)}/summary`, { method: 'POST' }),
  retryDocument: (id) => request(`/api/documents/${enc(id)}/retry`, { method: 'POST' }),
  /** A new version of a document; once read, it replaces the old one. */
  addVersion: (id, file) => {
    const form = new FormData();
    form.append('file', file, file.name);
    return request(`/api/documents/${enc(id)}/version`, { method: 'POST', body: form });
  },
  sourceReviewed: (id) => request(`/api/tasks/${enc(id)}/source-reviewed`, { method: 'POST' }),
  chunk: (id, index) => request(`/api/documents/${enc(id)}/chunks/${enc(index)}`),
  downloadUrl: (id) => `/api/documents/${enc(id)}/file`,
  pageImageUrl: (id, page) => `/api/documents/${enc(id)}/pages/${enc(page)}/image`,

  conversations: (ws) => request(`/api/workspaces/${enc(ws)}/conversations`),
  createConversation: (ws) => request(`/api/workspaces/${enc(ws)}/conversations`, { method: 'POST', body: {} }),
  renameConversation: (id, title) => request(`/api/conversations/${enc(id)}`, { method: 'PATCH', body: { title } }),
  deleteConversation: (id) => request(`/api/conversations/${enc(id)}`, { method: 'DELETE' }),
  messages: (id) => request(`/api/conversations/${enc(id)}/messages`),
  exportUrl: (id) => `/api/conversations/${enc(id)}/export`,
  rateAnswer: (id, rating) => request(`/api/messages/${enc(id)}/feedback`, { method: 'PUT', body: { rating } }),
  applyProposal: (id) => request(`/api/proposals/${enc(id)}/apply`, { method: 'POST' }),
  dismissProposal: (id) => request(`/api/proposals/${enc(id)}/dismiss`, { method: 'POST' }),

  tasks: (ws) => request(`/api/workspaces/${enc(ws)}/tasks`),
  createTask: (ws, task) => request(`/api/workspaces/${enc(ws)}/tasks`, { method: 'POST', body: task }),
  updateTask: (id, changes) => request(`/api/tasks/${enc(id)}`, { method: 'PATCH', body: changes }),
  deleteTask: (id) => request(`/api/tasks/${enc(id)}`, { method: 'DELETE' }),
  /** `focus` drafts from the passages that match it; `start` continues a long document. */
  draftTasks: (docId, { focus = '', start = 0 } = {}, signal) => request(`/api/documents/${enc(docId)}/task-drafts`, {
    method: 'POST', body: { ...(focus ? { focus } : {}), ...(start ? { start } : {}) }, signal,
  }),
  reviewDrafts: (ws, approve, discard) => request(`/api/workspaces/${enc(ws)}/tasks/review`, {
    method: 'POST', body: { approve, discard },
  }),
  taskActivity: (id) => request(`/api/tasks/${enc(id)}/activity`),
  comment: (id, body) => request(`/api/tasks/${enc(id)}/comments`, { method: 'POST', body: { body } }),
  addSteps: (id, steps) => request(`/api/tasks/${enc(id)}/steps`, { method: 'POST', body: { steps } }),
  updateStep: (id, changes) => request(`/api/steps/${enc(id)}`, { method: 'PATCH', body: changes }),
  removeStep: (id) => request(`/api/steps/${enc(id)}`, { method: 'DELETE' }),

  myTasks: () => request('/api/me/tasks'),
  overview: (ws) => request(`/api/workspaces/${enc(ws)}/overview`),
  infoRequests: (ws) => request(`/api/workspaces/${enc(ws)}/info-requests`),
  askForInformation: (ws, question) => request(`/api/workspaces/${enc(ws)}/info-requests`, {
    method: 'POST', body: { question },
  }),
  resolveRequest: (id) => request(`/api/info-requests/${enc(id)}/resolve`, { method: 'POST' }),
  /** Have the agent do a task given to it (several model calls). */
  runTask: (id) => request(`/api/tasks/${enc(id)}/run`, { method: 'POST' }),
  brief: () => request('/api/me/brief'),
  writeBrief: () => request('/api/me/brief', { method: 'POST' }),
  notifications: () => request('/api/notifications'),
  /** Mark these notifications read; no ids marks them all. */
  readNotifications: (ids) => request('/api/notifications/read', { method: 'POST', body: ids ? { ids } : {} }),
};

/**
 * Upload one file with progress. Uses XMLHttpRequest because fetch has no upload progress.
 * onProgress(fraction) fires while sending; onSent() fires once the server starts indexing.
 */
export function uploadFile(ws, file, { onProgress, onSent } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `/api/workspaces/${enc(ws)}/documents`);
    xhr.responseType = 'json';
    xhr.upload.addEventListener('progress', (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
    });
    xhr.upload.addEventListener('load', () => onSent && onSent());
    xhr.addEventListener('load', () => {
      const data = xhr.response;
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
        return;
      }
      signedOut(data, xhr.status);
      reject(new ApiError(errorMessage(data, xhr.status), xhr.status));
    });
    xhr.addEventListener('error', () => reject(new ApiError(errorMessage(null, 0), 0)));
    const form = new FormData();
    form.append('file', file);
    xhr.send(form);
  });
}

function parseEvent(block) {
  let event = 'message';
  let data = '';
  for (const line of block.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) data += line.slice(5).trim();
  }
  if (!data) return null;
  try {
    return { event, data: JSON.parse(data) };
  } catch {
    return null;
  }
}

/**
 * Ask a question and receive Server-Sent Events via onEvent: sources, token, done or error.
 * With `assistant`, the assistant answers: it can also send step and proposals events.
 */
export async function streamMessage(conversationId, body, { signal, onEvent, assistant = false }) {
  let res;
  try {
    res = await fetch(`/api/conversations/${enc(conversationId)}/${assistant ? 'agent' : 'messages'}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (err.name === 'AbortError') throw err;
    throw new ApiError(errorMessage(null, 0), 0);
  }
  if (!res.ok) {
    const data = await readJson(res);
    signedOut(data, res.status);
    throw new ApiError(errorMessage(data, res.status), res.status);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      let chunk;
      try {
        chunk = await reader.read();
      } catch (err) {
        if (err.name === 'AbortError') throw err;
        // Browsers word this differently ("network error", "Load failed"); say it plainly.
        throw new ApiError('The connection dropped before the answer finished.', 0);
      }
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf('\n\n')) !== -1) {
        const evt = parseEvent(buffer.slice(0, cut));
        buffer = buffer.slice(cut + 2);
        if (evt) onEvent(evt);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      const evt = parseEvent(buffer);
      if (evt) onEvent(evt);
    }
  } finally {
    // If anything above threw, stop the download so the server stops generating too.
    reader.cancel().catch(() => {});
  }
}
