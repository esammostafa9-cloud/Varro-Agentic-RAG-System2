/* Sentinel RAG: a small, safe Markdown renderer.
 *
 * Model output is untrusted, so this never uses innerHTML. It builds DOM nodes for the
 * subset answers actually use (paragraphs, lists, headings, code, bold, italic) and turns
 * [n] citation markers into buttons.
 */

// Each renderInline call makes its own RegExp from this pattern. The function recurses (bold,
// italic), and a shared global regex would have its lastIndex reset by the inner call, which
// makes the outer loop re-match the same text forever.
// Citations: [1], [2, 3], [1-3] and [2; 4], plus forms some models emit: full-width 【1】 or ［1］
// and annotated [1†L1-L4]. Passage numbers are 1 to 999, so [0] and years such as [2019] stay
// text. Mirrors app/rag/prompts.py; the server stores the plain form, this covers streaming.
const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\s\n][^*\n]*\*)|([[［【]\s*[1-9][0-9]{0,2}(?:\s*[-–,，;]\s*[1-9][0-9]{0,2})*\s*(?:†[^\]］】]*)?[\]］】])/;
const MAX_RANGE = 20; // [1-999] is not a real range; keep its endpoints only

function citationNumbers(token) {
  const numbers = [];
  for (const part of token.slice(1, -1).split('†')[0].split(/[,，;]/)) {
    const bounds = part.split(/[-–]/).map((b) => parseInt(b.trim(), 10));
    const [lo, hi] = [bounds[0], bounds[bounds.length - 1]];
    if (bounds.length === 2 && lo < hi && hi <= lo + MAX_RANGE) {
      for (let n = lo; n <= hi; n++) numbers.push(n);
    } else {
      numbers.push(...bounds);
    }
  }
  return [...new Set(numbers)];
}

function citeNode(n, maxCite) {
  if (n >= 1 && n <= maxCite) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'cite';
    btn.dataset.n = String(n);
    btn.textContent = String(n);
    btn.setAttribute('aria-label', `Show source ${n}`);
    return btn;
  }
  const span = document.createElement('span');
  span.className = 'cite missing';
  span.textContent = String(n);
  span.title = 'This citation does not match a retrieved passage';
  return span;
}

function renderInline(parent, text, maxCite) {
  const re = new RegExp(INLINE.source, 'g');
  let last = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
    const [token] = m;
    if (m[1]) {
      const code = document.createElement('code');
      code.textContent = token.slice(1, -1);
      parent.appendChild(code);
    } else if (m[2]) {
      const strong = document.createElement('strong');
      renderInline(strong, token.slice(2, -2), maxCite);
      parent.appendChild(strong);
    } else if (m[3]) {
      const em = document.createElement('em');
      em.className = 'plain-em';
      renderInline(em, token.slice(1, -1), maxCite);
      parent.appendChild(em);
    } else if (m[4]) {
      citationNumbers(token).forEach((n) => parent.appendChild(citeNode(n, maxCite)));
    }
    last = m.index + token.length;
  }
  if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
}

/** Replace the contents of `container` with rendered Markdown. */
export function renderMarkdown(container, source, { maxCite = 0 } = {}) {
  const frag = document.createDocumentFragment();
  const lines = String(source || '').replace(/\r\n?/g, '\n').split('\n');
  let para = [];
  let list = null;

  const flushPara = () => {
    if (!para.length) return;
    const p = document.createElement('p');
    renderInline(p, para.join(' '), maxCite);
    frag.appendChild(p);
    para = [];
  };
  const flushList = () => {
    if (list) frag.appendChild(list.el);
    list = null;
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (/^\s*```/.test(line)) {
      flushPara();
      flushList();
      const code = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
      const pre = document.createElement('pre');
      const el = document.createElement('code');
      el.textContent = code.join('\n');
      pre.appendChild(el);
      frag.appendChild(pre);
      continue;
    }

    const heading = /^\s{0,3}#{1,6}\s+(.*)$/.exec(line);
    if (heading) {
      flushPara();
      flushList();
      const h = document.createElement('h4');
      // Only a closing run after a space ("## Title ##"), so "C#" keeps its "#".
      renderInline(h, heading[1].replace(/\s+#+\s*$/, ''), maxCite);
      frag.appendChild(h);
      continue;
    }

    const bullet = /^\s*[-*•]\s+(.*)$/.exec(line);
    const ordered = /^\s*(\d+)[.)]\s+(.*)$/.exec(line);
    if (bullet || ordered) {
      flushPara();
      const tag = bullet ? 'ul' : 'ol';
      if (!list || list.tag !== tag) {
        flushList();
        list = { tag, el: document.createElement(tag) };
        if (ordered && ordered[1] !== '1') list.el.start = parseInt(ordered[1], 10);
      }
      const li = document.createElement('li');
      renderInline(li, bullet ? bullet[1] : ordered[2], maxCite);
      list.el.appendChild(li);
      continue;
    }

    if (!line.trim()) {
      flushPara();
      flushList();
      continue;
    }

    if (list && /^\s{2,}\S/.test(line)) {
      // Continuation of the previous list item.
      const li = list.el.lastElementChild;
      li.appendChild(document.createTextNode(' '));
      renderInline(li, line.trim(), maxCite);
      continue;
    }

    flushList();
    para.push(line.trim());
  }
  flushPara();
  flushList();
  container.replaceChildren(frag);
}
