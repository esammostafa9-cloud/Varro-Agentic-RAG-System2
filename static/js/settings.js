/* Varro RAG: the settings page.
 *
 * Models: set up a provider by pasting its key (tested with the provider before it is saved,
 * stored encrypted on the server and never sent back), choose the model, and switch providers.
 * Answers: length and faded sources, saved in this browser (answers are always in English). Search: how answers are
 * found, for everyone on this server, saved as each control changes. Text from servers and
 * providers is only ever set with textContent or .value.
 */
import { api } from './api.js';

const $ = (id) => document.getElementById(id);

export const STYLES = ['concise', 'balanced', 'detailed'];

const MODE_NAME = {
  hybrid: 'Hybrid: meaning and keywords, merged',
  dense: 'Meaning only (embeddings)',
  keyword: 'Keywords only (BM25)',
};

/** The search settings shown as controls: [field, label, note, kind, options]. */
export const SEARCH_FIELDS = [
  ['retrieval_mode', 'Search', 'How passages are found for a question', 'select', Object.entries(MODE_NAME)],
  ['retrieval_k', 'Passages per answer', 'More passages cover more, but cost more tokens', 'number', { min: 1, max: 12 }],
  ['rerank', 'Reranking', 'A second model re-orders the passages before answering', 'switch'],
  ['query_planning', 'Split multi-part questions', 'Each part gets its own search (one short extra call)', 'switch'],
  ['research', 'Search again when a part is missing', 'One more search when an answer falls short', 'switch'],
  ['history_turns', 'Earlier turns remembered', 'How many past questions a follow-up can refer to', 'number', { min: 0, max: 20 }],
  ['llm_temperature', 'Creativity', '0 keeps answers literal; higher varies the wording', 'range', { min: 0, max: 1, step: 0.1 }],
  ['auto_summaries', 'Summarize new documents', 'A summary and three questions per document (one call each)', 'switch'],
  ['people_choose_models', 'People choose their own model', 'Off: everyone is answered by the default model above', 'switch'],
];

/** An integer within [min, max], or null when the text is not one. */
export function parseBoundedInt(text, min, max) {
  if (!/^\s*\d+\s*$/.test(String(text))) return null;
  const n = Number(text);
  return Number.isInteger(n) && n >= min && n <= max ? n : null;
}

/** The read-only server settings as [label, value] rows, grouped by section. */
export function describeServer(s) {
  const onOff = (on) => (on ? 'On' : 'Off');
  return {
    ingestion: [
      ['Embedding model', s.ingestion.embedding_model],
      ['Passage size', `${s.ingestion.chunk_size} characters, ${s.ingestion.chunk_overlap} overlapping`],
      ['Largest upload', `${s.ingestion.max_upload_mb} MB`],
      ['OCR for scanned pages', s.ingestion.ocr_available ? `On, up to ${s.ingestion.max_ocr_pages} pages a document` : 'Off (not installed)'],
    ],
    about: [
      ['Version', s.version],
      ['Environment', s.environment === 'production' ? 'Production' : 'Development'],
      ['Password protection', onOff(s.password_protected)],
    ],
  };
}

/** What the provider's status line says: its problem, or where its key came from. */
export function providerStatus(p) {
  if (!p.available) return p.reason;
  if (p.key_source === 'saved') return `Ready. Key saved here, ending ${p.key_hint}`;
  if (p.key_source === 'environment') return `Ready. Key from the server's .env, ending ${p.key_hint}`;
  return 'Ready';
}

export function createSettings({
  el,
  toast,
  plural,
  getModels,
  setModels,
  switchModel,
  getTheme,
  setTheme,
  getMotion,
  setMotion,
  motionLocked,
  getPrefs,
  setPref,
  getWorkspace,
  getCounts,
  workspaceAction,
  isAdmin,
}) {
  let server = null;
  let serverFailed = false;
  let drawnModels = '';
  const open = new Set(); // providers whose setup form is showing
  const loaded = new Map(); // provider id -> its model list, once fetched

  /* ---------- Models ---------- */

  function busyForm(box) {
    // Never redraw under someone typing a key or address.
    return [...box.querySelectorAll('.set-provider-form')].some(
      (f) => f.contains(document.activeElement) || [...f.querySelectorAll('input')].some((i) => i.value !== i.defaultValue),
    );
  }

  function modelSelect(p, id) {
    const select = el('select', { class: 'input', id, 'aria-describedby': `${id}-note` });
    const names = loaded.get(p.id) || (p.model ? [p.model] : []);
    const canList = p.has_key || p.id === 'ollama';
    if (!names.length) select.appendChild(el('option', { value: '', text: canList ? 'Load the models first' : 'Save your key to list the models' }));
    for (const name of names) select.appendChild(el('option', { value: name, text: name, selected: name === p.model }));
    return select;
  }

  function providerForm(p) {
    const formId = `set-provider-${p.id}`;
    const error = el('p', { class: 'form-error', role: 'alert', hidden: true });
    const done = el('p', { class: 'set-saved', role: 'status' });
    const fields = [];
    let keyInput = null;
    let urlInput = null;
    if (p.id !== 'ollama') {
      keyInput = el('input', {
        class: 'input', id: `${formId}-key`, type: 'password', autocomplete: 'off', spellcheck: 'false',
        placeholder: p.has_key ? `Paste a new key to replace the one ending ${p.key_hint}` : 'Paste your API key',
        maxlength: '500',
      });
      fields.push(el('label', { class: 'field' }, el('span', { class: 'field-label', text: 'API key' }), keyInput));
    }
    if (p.base_url !== null) {
      urlInput = el('input', {
        class: 'input', id: `${formId}-url`, type: 'url', value: p.base_url, spellcheck: 'false', maxlength: '300',
      });
      urlInput.defaultValue = p.base_url;
      const note = p.id === 'openai' ? 'For example https://openrouter.ai/api/v1 or http://localhost:1234/v1' : 'Where Ollama runs';
      fields.push(el('label', { class: 'field' },
        el('span', { class: 'field-label', text: 'Address' }), urlInput, el('span', { class: 'field-note', text: note })));
    }
    const select = modelSelect(p, `${formId}-model`);
    // Listing uses the saved settings, so it needs a saved key first.
    const loadBtn = el('button', { type: 'button', class: 'btn', text: 'Load models', disabled: !(p.has_key || p.id === 'ollama') });
    fields.push(el('div', { class: 'field' },
      el('label', { class: 'field-label', for: select.id, text: 'Model' }),
      el('div', { class: 'set-inline' }, select, loadBtn),
      el('span', { class: 'field-note', id: `${select.id}-note`, text: 'Listing models costs no tokens.' })));

    const showError = (message) => {
      error.hidden = !message;
      error.textContent = message || '';
      done.textContent = '';
    };

    async function loadModels() {
      showError('');
      loadBtn.disabled = true;
      loadBtn.textContent = 'Loading…';
      try {
        const { models } = await api.providerModels(p.id);
        loaded.set(p.id, models);
        select.replaceChildren(...(models.length ? models : ['']).map((name) => el('option', {
          value: name, text: name || 'No models offered', selected: name === p.model,
        })));
        done.textContent = `${plural(models.length, 'model')} available`;
      } catch (err) {
        showError(err.message);
      } finally {
        loadBtn.disabled = false;
        loadBtn.textContent = 'Load models';
      }
    }
    loadBtn.addEventListener('click', loadModels);

    const save = el('button', { type: 'submit', class: 'btn btn-primary', text: 'Test and save' });
    const forget = p.key_source === 'saved'
      ? el('button', { type: 'button', class: 'btn btn-quiet danger-text', text: 'Remove saved key' })
      : null;
    const form = el('form', { class: 'set-provider-form', id: formId, autocomplete: 'off', novalidate: true },
      ...fields, error, el('div', { class: 'set-form-actions' }, done, forget, save));

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const body = {};
      const key = keyInput ? keyInput.value.trim() : '';
      if (key) body.api_key = key;
      if (urlInput && urlInput.value.trim() !== p.base_url) body.base_url = urlInput.value.trim();
      if (select.value && select.value !== p.model) body.model = select.value;
      if (!Object.keys(body).length) {
        showError(p.id === 'ollama' ? 'Change the address or the model first.' : 'Paste a key, or change the model or address.');
        return;
      }
      if (keyInput && !key && !p.has_key) {
        showError('Paste your API key first.');
        keyInput.focus();
        return;
      }
      save.disabled = true;
      save.textContent = 'Testing…';
      showError('');
      try {
        setModels(await api.saveProvider(p.id, body));
        if (keyInput) keyInput.value = ''; // the key is on the server now; it never comes back
        toast(`${p.label} saved`, 'success');
        renderModels({ force: true });
        $(`${formId}-model`)?.focus();
        if (body.api_key || body.base_url) await loadAfterSave(p.id);
      } catch (err) {
        showError(err.message);
        save.disabled = false;
        save.textContent = 'Test and save';
      }
    });
    forget?.addEventListener('click', async () => {
      try {
        setModels(await api.forgetProviderKey(p.id));
        loaded.delete(p.id);
        toast('Saved key removed');
        renderModels({ force: true });
      } catch (err) {
        showError(err.message);
      }
    });
    return form;
  }

  async function loadAfterSave(id) {
    // A new key or address can offer different models: list them for the menu.
    try {
      loaded.set(id, (await api.providerModels(id)).models);
      renderModels({ force: true });
    } catch { /* the save worked; the list can be loaded by hand */ }
  }

  function renderModels({ force = false } = {}) {
    const box = $('set-models');
    const m = getModels();
    const key = JSON.stringify(m);
    if (!force && (key === drawnModels || busyForm(box))) return;
    drawnModels = key;
    if (m === undefined) {
      box.replaceChildren(el('p', { class: 'set-note', text: 'Loading…' }));
      return;
    }
    if (!m) {
      box.replaceChildren(el('p', { class: 'set-note warn', text: 'The server can’t be reached, so the model can’t be changed.' }));
      return;
    }
    const focused = document.activeElement?.id;
    const cards = m.providers.map((p) => {
      const radioId = `set-model-${p.id}`;
      const formOpen = open.has(p.id);
      const radio = el('input', {
        type: 'radio', name: 'set-model', id: radioId, value: p.id, checked: p.id === m.active,
        disabled: !isAdmin() || (!p.available && p.id !== m.active),
        onchange: async () => {
          await switchModel(p);
          renderModels({ force: true });
          $(radioId)?.focus();
        },
      });
      const toggle = el('button', {
        type: 'button', class: 'btn', id: `set-provider-${p.id}-toggle`,
        'aria-expanded': String(formOpen), 'aria-controls': formOpen ? `set-provider-${p.id}` : undefined,
        text: formOpen ? 'Close' : (p.has_key || p.id === 'ollama' ? 'Change' : 'Set up'),
        onclick: () => {
          if (open.has(p.id)) open.delete(p.id);
          else open.add(p.id);
          renderModels({ force: true });
          const target = open.has(p.id) ? $(`set-provider-${p.id}`)?.querySelector('input, select') : $(`set-provider-${p.id}-toggle`);
          target?.focus();
          if (open.has(p.id) && !loaded.has(p.id) && p.available) $(`set-provider-${p.id}`)?.querySelector('.set-inline .btn')?.click();
        },
      });
      return el('div', { class: `set-provider${p.id === m.active ? ' active' : ''}${p.available ? '' : ' unavailable'}` },
        el('div', { class: 'set-provider-head' },
          radio,
          el('label', { class: 'set-choice-text', for: radioId },
            el('span', { class: 'set-choice-title', text: p.label }),
            el('span', { class: 'set-choice-sub', text: p.model || 'No model chosen' }),
            el('span', { class: `set-provider-status${p.available ? '' : ' warn'}`, text: providerStatus(p) })),
          isAdmin() ? toggle : null),
        formOpen ? providerForm(p) : null);
    });
    box.replaceChildren(
      el('div', { class: 'set-provider-list', role: 'radiogroup', 'aria-labelledby': 'set-model-title' }, ...cards),
      el('p', {
        class: 'set-note',
        text: isAdmin()
          ? 'This is the default for everyone. Each person can choose another set-up model for themselves from the model menu under the question box.'
          : 'An admin sets the default. You can choose another set-up model for yourself from the model menu under the question box.',
      }),
    );
    if (focused) $(focused)?.focus();
  }

  /* ---------- Usage (admins) ---------- */

  const tokens = new Intl.NumberFormat('en');
  const dayName = new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });

  function usageTable(caption, head, rows) {
    return el('table', { class: 'set-usage-table' },
      el('caption', { text: caption }),
      el('thead', {}, el('tr', {}, ...head.map((h, i) => el('th', { scope: 'col', class: i ? 'num' : '', text: h })))),
      el('tbody', {}, ...rows.map((cells) => el('tr', {}, ...cells.map((c, i) => el(i ? 'td' : 'th', {
        class: i ? 'num' : '', scope: i ? undefined : 'row', text: c,
      }))))));
  }

  const usageCells = (u) => [tokens.format(u.calls), tokens.format(u.input_tokens), tokens.format(u.output_tokens)];

  async function loadUsage() {
    const section = $('set-usage-section');
    section.hidden = !isAdmin();
    if (section.hidden) return;
    const box = $('set-usage');
    try {
      const u = await api.usage();
      const today = u.today.input_tokens + u.today.output_tokens;
      box.replaceChildren(
        el('p', { class: 'set-usage-today' },
          el('strong', { text: `${tokens.format(today)} tokens today` }),
          ` in ${plural(u.today.calls, 'model call')}`),
        usageTable('Last 7 days', ['Day', 'Calls', 'Tokens sent', 'Tokens written'],
          [...u.days].reverse().map((d) => [dayName.format(new Date(`${d.day}T00:00:00Z`)), ...usageCells(d)])),
        u.models.length ? usageTable('By model, last 7 days', ['Model', 'Calls', 'Tokens sent', 'Tokens written'],
          u.models.map((m) => [m.model, ...usageCells(m)])) : null,
      );
    } catch (err) {
      box.replaceChildren(el('p', { class: 'set-note warn', text: err.message }));
    }
  }

  /* ---------- Answers and appearance (this browser) ---------- */

  function renderPreferences() {
    const prefs = getPrefs();
    $('set-style').value = prefs.style;
    $('set-uncited').checked = prefs.showUncited;
  }

  function renderAppearance() {
    $('set-theme').value = getTheme();
    const motion = $('set-motion');
    motion.checked = getMotion();
    motion.disabled = motionLocked;
    $('set-motion-note').hidden = !motionLocked;
  }

  function renderWorkspace() {
    // Deleting a workspace removes everyone's documents and conversations in it: admins only.
    document.querySelector('#settings-view .set-danger').hidden = !isAdmin();
    const ws = getWorkspace();
    $('set-ws-name').textContent = ws ? ws.name : '';
    const { documents, conversations, tasks } = getCounts();
    $('set-ws-counts').textContent = [
      plural(documents, 'document'), plural(conversations, 'conversation'), plural(tasks, 'open task'),
    ].join(' · ');
  }

  /* ---------- Search settings (the server) ---------- */

  const status = (text) => { $('set-search-status').textContent = text; };

  async function saveField(field, value) {
    status('Saving…');
    try {
      server = await api.patchSettings({ [field]: value });
      status('Saved');
    } catch (err) {
      status('');
      toast(err.message, 'error');
    }
    syncSearch();
  }

  function searchControl([field, label, note, kind, options]) {
    const id = `set-${field}`;
    let control;
    if (kind === 'select') {
      control = el('select', { class: 'input set-select', id }, ...options.map(([value, text]) => el('option', { value, text })));
      control.addEventListener('change', () => saveField(field, control.value));
    } else if (kind === 'switch') {
      control = el('input', { type: 'checkbox', class: 'set-switch', id, role: 'switch' });
      control.addEventListener('change', () => saveField(field, control.checked));
    } else if (kind === 'number') {
      control = el('input', {
        type: 'number', class: 'input set-number', id, min: String(options.min), max: String(options.max), step: '1', inputmode: 'numeric',
      });
      control.addEventListener('change', () => {
        const n = parseBoundedInt(control.value, options.min, options.max);
        if (n === null) {
          toast(`${label}: enter a whole number from ${options.min} to ${options.max}`, 'error');
          syncSearch();
          return;
        }
        saveField(field, n);
      });
    } else {
      const out = el('output', { class: 'set-range-value', for: id });
      control = el('span', { class: 'set-range' },
        el('input', { type: 'range', id, min: String(options.min), max: String(options.max), step: String(options.step) }), out);
      const range = control.querySelector('input');
      range.addEventListener('input', () => { out.textContent = Number(range.value).toFixed(1); });
      range.addEventListener('change', () => saveField(field, Math.round(Number(range.value) * 10) / 10));
    }
    return el('div', { class: 'set-row' },
      el('label', { class: 'set-row-label', for: id }, label, el('span', { class: 'set-row-note', text: note })),
      control);
  }

  function syncSearch() {
    if (!server) return;
    for (const [field, , , kind] of SEARCH_FIELDS) {
      const control = $(`set-${field}`);
      if (!control) continue;
      const value = server.runtime[field];
      if (kind === 'switch') control.checked = value;
      else control.value = String(value);
      if (kind === 'range') control.parentElement.querySelector('output').textContent = Number(value).toFixed(1);
    }
    $('set-rerank').parentElement.querySelector('.set-row-note').textContent = `${server.rerank_model} re-orders the passages before answering`;
    const same = SEARCH_FIELDS.every(([field]) => server.runtime[field] === server.defaults[field]);
    $('set-search-reset').disabled = same;
    const admin = isAdmin();
    $('set-retrieval').querySelectorAll('input, select').forEach((c) => { c.disabled = !admin; });
    $('set-search-reset').hidden = !admin;
    if (!admin) status('Only an admin can change these.');
  }

  function buildSearch() {
    const box = $('set-retrieval');
    if (box.childElementCount) return;
    const reset = el('button', { type: 'button', class: 'btn', id: 'set-search-reset', text: 'Reset to defaults' });
    reset.addEventListener('click', async () => {
      try {
        server = await api.resetSettings();
        status('Back to the defaults');
      } catch (err) {
        toast(err.message, 'error');
      }
      syncSearch();
    });
    box.append(...SEARCH_FIELDS.map(searchControl), el('div', { class: 'set-row set-row-end' }, reset));
  }

  function fillList(id, rows) {
    $(id).replaceChildren(...rows.flatMap(([term, value]) => [el('dt', { text: term }), el('dd', { text: value })]));
  }

  function renderServer() {
    $('set-server-error').hidden = !serverFailed;
    for (const id of ['set-retrieval', 'set-ingestion', 'set-about']) $(id).hidden = !server;
    if (!server) return;
    buildSearch();
    syncSearch();
    const groups = describeServer(server);
    fillList('set-ingestion', groups.ingestion);
    fillList('set-about', groups.about);
  }

  async function loadServer() {
    try {
      server = await api.settings();
      serverFailed = false;
    } catch (err) {
      serverFailed = !server;
      if (server) toast(err.message, 'error');
    }
    renderServer();
  }

  function render() {
    renderModels();
    renderPreferences();
    renderAppearance();
    renderWorkspace();
    renderServer();
  }

  function bind() {
    $('set-theme').addEventListener('change', (e) => setTheme(e.target.value));
    $('set-motion').addEventListener('change', (e) => setMotion(e.target.checked));
    $('set-style').addEventListener('change', (e) => setPref('style', e.target.value));
    $('set-uncited').addEventListener('change', (e) => setPref('showUncited', e.target.checked));
    $('set-ws-rename').addEventListener('click', () => workspaceAction('rename-workspace'));
    $('set-ws-new').addEventListener('click', () => workspaceAction('new-workspace'));
    $('set-ws-delete').addEventListener('click', () => workspaceAction('delete-workspace'));
    $('set-server-retry').addEventListener('click', loadServer);
  }

  bind();

  return {
    render,
    renderModels,
    renderAppearance,
    renderWorkspace,
    /** Called when the page opens: draw what is known now, then fetch the server settings. */
    async open() {
      render();
      await Promise.all([loadServer(), loadUsage()]);
    },
  };
}
