/* === Sentinel RAG — Frontend === */
(function () {
  'use strict';

  const API = {
    health: '/api/health',
    upload: '/api/upload',
    documents: '/api/documents',
    chat: '/api/chat',
    reset: '/api/chat/reset',
  };

  const state = {
    sessionId: null,
    documentCount: 0,
    busy: false,
  };

  function $(sel) { return document.querySelector(sel); }
  function $$(sel) { return Array.from(document.querySelectorAll(sel)); }

  function genSessionId() {
    const arr = new Uint8Array(16);
    crypto.getRandomValues(arr);
    return Array.from(arr, b => b.toString(16).padStart(2, '0')).join('');
  }

  function escapeHtml(str) {
    const div = document.createElement('div');
    div.textContent = String(str ?? '');
    return div.innerHTML;
  }

  function toast(msg, kind) {
    const t = document.createElement('div');
    t.className = `toast ${kind || ''}`.trim();
    t.textContent = msg;
    document.body.appendChild(t);
    requestAnimationFrame(() => t.classList.add('show'));
    setTimeout(() => {
      t.classList.remove('show');
      setTimeout(() => t.remove(), 300);
    }, 3500);
  }

  async function api(path, options) {
    const opts = options || {};
    opts.headers = Object.assign(
      { 'Content-Type': 'application/json' },
      opts.headers || {}
    );
    const res = await fetch(path, opts);
    if (!res.ok) {
      let detail = `Request failed (${res.status})`;
      try {
        const data = await res.json();
        detail = data.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  async function checkHealth() {
    const dot = $('#status-dot');
    const txt = $('#status-text');
    try {
      const data = await api(API.health);
      dot.classList.remove('error');
      dot.classList.add('live');
      txt.textContent = `Online · ${data.environment}`;
    } catch (e) {
      dot.classList.remove('live');
      dot.classList.add('error');
      txt.textContent = 'Offline';
    }
  }

  async function refreshDocuments() {
    try {
      const { documents } = await api(API.documents);
      const list = $('#doc-list');
      list.innerHTML = '';
      state.documentCount = documents.length;
      $('#doc-count').textContent =
        documents.length === 1 ? '1 document' : `${documents.length} documents`;

      if (documents.length === 0) {
        list.innerHTML = `
          <div style="text-align:center; padding:30px 16px; color:var(--ink-mute); font-size:13px; font-style:italic;">
            No documents yet.<br>Upload a PDF to begin.
          </div>`;
        return;
      }

      for (const doc of documents) {
        const div = document.createElement('div');
        div.className = 'doc-item';
        div.innerHTML = `
          <div class="doc-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
              <polyline points="14 2 14 8 20 8"/>
            </svg>
          </div>
          <div class="doc-info">
            <div class="doc-name">${escapeHtml(doc.filename)}</div>
            <div class="doc-stats">${doc.chunks} chunks</div>
          </div>
          <button class="doc-delete" type="button" data-id="${escapeHtml(doc.document_id)}" title="Remove">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="3 6 5 6 21 6"/>
              <path d="M19 6l-2 14a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2L5 6"/>
              <path d="M10 11v6"/><path d="M14 11v6"/>
            </svg>
          </button>
        `;
        div.querySelector('.doc-delete').addEventListener('click', async (e) => {
          const id = e.currentTarget.getAttribute('data-id');
          if (!confirm(`Remove "${doc.filename}" from the knowledge base?`)) return;
          try {
            await api(`${API.documents}/${id}`, { method: 'DELETE' });
            toast('Document removed', 'success');
            refreshDocuments();
          } catch (err) {
            toast(err.message, 'error');
          }
        });
        list.appendChild(div);
      }
    } catch (e) {
      console.error('Failed to load documents', e);
    }
  }

  async function uploadFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      toast('Only PDF files are accepted', 'error');
      return;
    }
    if (file.size > 20 * 1024 * 1024) {
      toast('File exceeds 20MB limit', 'error');
      return;
    }

    const progress = $('#upload-progress');
    const fill = $('#bar-fill');
    const nameEl = $('#upload-name');
    const stageEl = $('#upload-stage');

    nameEl.textContent = file.name;
    stageEl.textContent = 'uploading…';
    progress.classList.remove('hidden');
    fill.style.width = '15%';

    try {
      const formData = new FormData();
      formData.append('file', file);

      fill.style.width = '40%';
      stageEl.textContent = 'embedding…';

      const res = await fetch(API.upload, { method: 'POST', body: formData });
      fill.style.width = '90%';

      if (!res.ok) {
        let detail = `Upload failed (${res.status})`;
        try { detail = (await res.json()).detail || detail; } catch (_) {}
        throw new Error(detail);
      }

      const data = await res.json();
      fill.style.width = '100%';
      stageEl.textContent = 'indexed';
      toast(`Indexed ${data.chunks} chunks from ${data.filename}`, 'success');

      setTimeout(() => {
        progress.classList.add('hidden');
        fill.style.width = '0%';
      }, 1200);

      refreshDocuments();
    } catch (e) {
      progress.classList.add('hidden');
      fill.style.width = '0%';
      toast(e.message, 'error');
    }
  }

  function setupDropzone() {
    const dz = $('#dropzone');
    const input = $('#file-input');

    input.addEventListener('change', (e) => {
      const file = e.target.files[0];
      if (file) uploadFile(file);
      input.value = '';
    });

    ['dragenter', 'dragover'].forEach(ev => {
      dz.addEventListener(ev, (e) => {
        e.preventDefault();
        dz.classList.add('drag');
      });
    });
    ['dragleave', 'drop'].forEach(ev => {
      dz.addEventListener(ev, (e) => {
        e.preventDefault();
        dz.classList.remove('drag');
      });
    });
    dz.addEventListener('drop', (e) => {
      const file = e.dataTransfer.files[0];
      if (file) uploadFile(file);
    });
  }

  function clearWelcome() {
    const w = $('#welcome');
    if (w) w.remove();
  }

  function appendUserMsg(text) {
    clearWelcome();
    const tpl = $('#msg-user-tpl').content.cloneNode(true);
    tpl.querySelector('.msg-body').textContent = text;
    $('#chat-scroll').appendChild(tpl);
    scrollChat();
  }

  function appendThinking() {
    clearWelcome();
    const tpl = $('#msg-thinking-tpl').content.cloneNode(true);
    const node = tpl.querySelector('.msg');
    $('#chat-scroll').appendChild(tpl);
    scrollChat();
    return node;
  }

  function appendAssistantMsg(text, sources) {
    const tpl = $('#msg-assistant-tpl').content.cloneNode(true);
    tpl.querySelector('.msg-body').textContent = text;
    if (sources && sources.length > 0) {
      const det = tpl.querySelector('.sources');
      det.classList.remove('hidden');
      det.querySelector('.sources-count').textContent = sources.length;
      const list = det.querySelector('.sources-list');
      sources.forEach((s, i) => {
        const item = document.createElement('div');
        item.className = 'source-item';
        const pageBit = s.page ? `· page ${s.page}` : '';
        item.innerHTML = `
          <div class="source-meta">
            <span>[${i + 1}] ${escapeHtml(s.document)}</span>
            <span>${pageBit}</span>
          </div>
          <div class="source-snippet">${escapeHtml(s.snippet)}</div>
        `;
        list.appendChild(item);
      });
    }
    $('#chat-scroll').appendChild(tpl);
    scrollChat();
  }

  function scrollChat() {
    const s = $('#chat-scroll');
    s.scrollTop = s.scrollHeight;
  }

  async function sendQuery(query) {
    if (!query.trim()) return;
    if (state.busy) return;

    if (state.documentCount === 0) {
      toast('Upload a PDF first', 'error');
      return;
    }

    state.busy = true;
    $('#send-btn').disabled = true;
    appendUserMsg(query);
    const thinkingNode = appendThinking();

    try {
      const data = await api(API.chat, {
        method: 'POST',
        body: JSON.stringify({
          query: query,
          session_id: state.sessionId,
        }),
      });
      thinkingNode.remove();
      state.sessionId = data.session_id;
      appendAssistantMsg(data.answer, data.sources || []);
    } catch (e) {
      thinkingNode.remove();
      toast(e.message, 'error');
      appendAssistantMsg(`I couldn't process that request: ${e.message}`, []);
    } finally {
      state.busy = false;
      updateSendButton();
    }
  }

  function updateSendButton() {
    const input = $('#query-input');
    $('#send-btn').disabled = state.busy || !input.value.trim();
  }

  function setupComposer() {
    const form = $('#composer');
    const input = $('#query-input');

    function autosize() {
      input.style.height = 'auto';
      input.style.height = Math.min(input.scrollHeight, 180) + 'px';
    }

    input.addEventListener('input', () => {
      autosize();
      updateSendButton();
    });

    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const q = input.value.trim();
      if (!q) return;
      input.value = '';
      autosize();
      updateSendButton();
      sendQuery(q);
    });

    $$('.example-chip').forEach(chip => {
      chip.addEventListener('click', () => {
        input.value = chip.textContent;
        autosize();
        updateSendButton();
        input.focus();
      });
    });
  }

  function setupReset() {
    $('#reset-btn').addEventListener('click', async () => {
      if (!state.sessionId) {
        $('#chat-scroll').innerHTML = '';
        location.reload();
        return;
      }
      try {
        await api(API.reset, {
          method: 'POST',
          body: JSON.stringify({ query: 'reset', session_id: state.sessionId }),
        });
        state.sessionId = genSessionId();
        $('#chat-scroll').innerHTML = '';
        toast('Conversation reset', 'success');
      } catch (e) {
        toast(e.message, 'error');
      }
    });
  }

  function init() {
    state.sessionId = genSessionId();
    setupDropzone();
    setupComposer();
    setupReset();
    checkHealth();
    refreshDocuments();
    setInterval(checkHealth, 30000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
