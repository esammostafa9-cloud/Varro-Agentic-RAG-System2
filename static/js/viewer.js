/* Sentinel RAG: source viewer. Shows the cited page with the passage highlighted. */
import { api } from './api.js';

const $ = (id) => document.getElementById(id);

function safeExternalUrl(url) {
  try {
    const u = new URL(url);
    return u.protocol === 'http:' || u.protocol === 'https:' ? u.href : null;
  } catch {
    return null;
  }
}

export function createViewer({ onClose, onError }) {
  const el = {
    root: $('viewer'),
    kicker: $('viewer-kicker'),
    name: $('viewer-name'),
    toolbar: $('viewer-toolbar'),
    prev: $('viewer-prev'),
    next: $('viewer-next'),
    page: $('viewer-page'),
    open: $('viewer-open'),
    body: $('viewer-body'),
    frame: $('page-frame'),
    img: $('page-img'),
    highlights: $('page-highlights'),
    loading: $('page-loading'),
    passage: $('passage-text'),
  };

  // Separate tokens so a stale page load or passage fetch can't overwrite a newer one.
  const view = { doc: null, chunk: null, page: null, pageToken: 0, openToken: 0 };

  function drawHighlights() {
    el.highlights.replaceChildren();
    if (!view.chunk || view.page !== view.chunk.page) return;
    for (const r of view.chunk.highlights) {
      const box = document.createElement('div');
      box.className = 'hl';
      box.style.left = `${r.x * 100}%`;
      box.style.top = `${r.y * 100}%`;
      box.style.width = `${r.w * 100}%`;
      box.style.height = `${r.h * 100}%`;
      el.highlights.appendChild(box);
    }
  }

  function scrollToHighlight() {
    const first = view.chunk && view.page === view.chunk.page ? view.chunk.highlights[0] : null;
    // Measure from the scroll container itself; offsetTop depends on which ancestor is positioned.
    const frameTop = el.frame.getBoundingClientRect().top - el.body.getBoundingClientRect().top + el.body.scrollTop;
    const top = first ? frameTop + first.y * el.img.clientHeight - 60 : frameTop - 16;
    el.body.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
  }

  function showPage(page) {
    const doc = view.doc;
    view.page = page;
    el.page.textContent = `Page ${page} of ${doc.page_count}`;
    el.prev.disabled = page <= 1;
    el.next.disabled = page >= doc.page_count;
    el.highlights.replaceChildren();
    el.loading.hidden = false;
    el.loading.textContent = 'Rendering page…';
    const token = ++view.pageToken;
    el.img.onload = () => {
      if (token !== view.pageToken) return;
      el.loading.hidden = true;
      drawHighlights();
      scrollToHighlight();
    };
    el.img.onerror = () => {
      if (token !== view.pageToken) return;
      el.loading.textContent = 'Could not render this page.';
    };
    el.img.alt = `Page ${page} of ${doc.filename}`;
    el.img.src = api.pageImageUrl(doc.id, page);
  }

  /** `kicker` and `passageLabel` name what is shown, for openers other than a citation. */
  async function open(source, doc, { preview = false, kicker = null, passageLabel = null } = {}) {
    view.pageToken++; // a page still loading for the previous document must not land here
    view.doc = doc;
    view.chunk = null;
    const token = ++view.openToken;
    el.root.hidden = false;
    el.kicker.textContent = kicker || (preview ? 'Document' : `Source ${source.n}`);
    $('passage-label').textContent = passageLabel || (preview ? 'First passage' : 'Cited passage');
    el.name.textContent = doc.filename;
    el.name.title = doc.filename;
    el.passage.textContent = source.snippet;

    const isPdf = doc.kind === 'pdf' && doc.page_count;
    el.frame.hidden = !isPdf;
    el.prev.hidden = el.next.hidden = el.page.hidden = !isPdf;
    if (doc.kind === 'url') {
      const href = safeExternalUrl(doc.source_url);
      el.open.hidden = !href;
      if (href) el.open.href = href;
      el.open.removeAttribute('download');
      el.open.target = '_blank';
      el.open.textContent = 'Open web page';
    } else {
      el.open.hidden = false;
      el.open.href = api.downloadUrl(doc.id);
      el.open.setAttribute('download', '');
      el.open.removeAttribute('target');
      el.open.textContent = 'Download original';
    }

    if (isPdf) showPage(source.page || 1);

    try {
      const chunk = await api.chunk(doc.id, source.chunk_index);
      if (token !== view.openToken) return;
      view.chunk = chunk;
      el.passage.textContent = chunk.text;
      if (isPdf && chunk.page && view.page === chunk.page && el.loading.hidden) {
        drawHighlights();
        scrollToHighlight();
      }
      if (!isPdf) el.body.scrollTo({ top: 0 });
    } catch (err) {
      if (token === view.openToken) onError(err.message);
    }
  }

  function close() {
    view.pageToken++;
    view.openToken++;
    el.root.hidden = true;
    el.img.removeAttribute('src');
    el.highlights.replaceChildren();
    view.doc = view.chunk = null;
    onClose();
  }

  el.prev.addEventListener('click', () => view.doc && view.page > 1 && showPage(view.page - 1));
  el.next.addEventListener('click', () => view.doc && view.page < view.doc.page_count && showPage(view.page + 1));
  $('viewer-close').addEventListener('click', close);

  return {
    open,
    close,
    isOpen: () => !el.root.hidden,
    currentDocumentId: () => (view.doc ? view.doc.id : null),
  };
}
