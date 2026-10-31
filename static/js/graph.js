/* Varro RAG: the workspace graph on the documents page.
 *
 * Documents and notes, your conversations, the tasks and the people they are with, linked by
 * what they cite, came from or are assigned to, and documents linked to related documents. The
 * layout is computed once and stays still; dragging a node pulls the nodes linked to it along
 * (springs), and the graph settles again when it is let go, then stops. With reduced motion
 * only the dragged node moves. The view zooms and pans. Labels are set with textContent only.
 */
import { api } from './api.js';

const $ = (id) => document.getElementById(id);
const NS = 'http://www.w3.org/2000/svg';
const WIDTH = 900;
const HEIGHT = 560;

/** A small deterministic random source, so the same graph always lays out the same way. */
function seeded(seed) {
  let s = seed >>> 0 || 1;
  return () => {
    s ^= s << 13;
    s ^= s >>> 17;
    s ^= s << 5;
    return ((s >>> 0) % 100000) / 100000;
  };
}

function hash(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}

/**
 * Positions for the nodes: a force layout run to rest, without animation.
 * Linked nodes pull together, all nodes push apart, and everything is kept on the canvas.
 */
export function layout(nodes, edges, { width = WIDTH, height = HEIGHT, iterations = 300 } = {}) {
  const pos = new Map();
  for (const n of nodes) {
    const r = seeded(hash(n.id));
    pos.set(n.id, { x: width * (0.2 + 0.6 * r()), y: height * (0.2 + 0.6 * r()), vx: 0, vy: 0 });
  }
  const links = edges.filter((e) => pos.has(e.source) && pos.has(e.target));
  const ids = [...pos.keys()];
  const k = Math.sqrt((width * height) / Math.max(1, ids.length)) * 0.55;
  for (let step = 0; step < iterations; step++) {
    const heat = 1 - step / iterations;
    for (let i = 0; i < ids.length; i++) {
      const a = pos.get(ids[i]);
      for (let j = i + 1; j < ids.length; j++) {
        const b = pos.get(ids[j]);
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        const d2 = dx * dx + dy * dy || 0.01;
        const force = (k * k) / d2;
        const d = Math.sqrt(d2);
        dx /= d;
        dy /= d;
        a.vx -= dx * force * 0.05;
        a.vy -= dy * force * 0.05;
        b.vx += dx * force * 0.05;
        b.vy += dy * force * 0.05;
      }
    }
    for (const e of links) {
      const a = pos.get(e.source);
      const b = pos.get(e.target);
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 0.01;
      const pull = (d - k * (e.kind === 'related' ? 0.9 : 0.5)) * 0.04;
      a.vx += (dx / d) * pull;
      a.vy += (dy / d) * pull;
      b.vx -= (dx / d) * pull;
      b.vy -= (dy / d) * pull;
    }
    for (const p of pos.values()) {
      p.vx += (width / 2 - p.x) * 0.002;
      p.vy += (height / 2 - p.y) * 0.002;
      const limit = 12 * heat + 0.5;
      p.x += Math.max(-limit, Math.min(limit, p.vx));
      p.y += Math.max(-limit, Math.min(limit, p.vy));
      p.vx *= 0.6;
      p.vy *= 0.6;
      p.x = Math.max(24, Math.min(width - 24, p.x));
      p.y = Math.max(24, Math.min(height - 24, p.y));
    }
  }
  return fit(new Map([...pos].map(([id, p]) => [id, { x: p.x, y: p.y }])), width, height);
}

/**
 * Spread a settled layout over the canvas. Many "related content" links pull a workspace into
 * a tight ball that fills a third of the space with its labels on top of each other, so the
 * layout is scaled up (never down, at most MAX_SPREAD times) and centred, leaving room at the
 * sides for labels. Labels are wide, so the canvas's spare width is used too: one direction may
 * stretch up to MAX_STRETCH times more than the other.
 */
const MAX_SPREAD = 2.5;
const MAX_STRETCH = 1.6;
export function fit(pos, width, height) {
  if (pos.size < 2) return pos;
  const xs = [...pos.values()].map((p) => p.x);
  const ys = [...pos.values()].map((p) => p.y);
  const [minX, maxX, minY, maxY] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const marginX = Math.min(110, width * 0.15);
  const marginY = Math.min(40, height * 0.1);
  let sx = Math.max(1, Math.min(MAX_SPREAD, (width - 2 * marginX) / Math.max(1, maxX - minX)));
  let sy = Math.max(1, Math.min(MAX_SPREAD, (height - 2 * marginY) / Math.max(1, maxY - minY)));
  [sx, sy] = [Math.min(sx, sy * MAX_STRETCH), Math.min(sy, sx * MAX_STRETCH)];
  if (sx === 1 && sy === 1) return pos;
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  const fitted = new Map([...pos].map(([id, p]) => [id, {
    x: width / 2 + (p.x - cx) * sx,
    y: height / 2 + (p.y - cy) * sy,
  }]));
  fitted.scale = { x: sx, y: sy }; // relax() works in the unstretched layout's units
  return fitted;
}

/**
 * One step of the live layout: linked nodes pull together, near ones push apart, and every node
 * but the pinned ones moves a little. Returns how much moved, to know when it has settled.
 * Distances are measured in the layout's units before fit() stretched it, so a drag doesn't pull
 * the spread-out graph back into a ball.
 */
export function relax(pos, edges, pinned, { width = WIDTH, height = HEIGHT, scale = pos.scale } = {}) {
  const sx = scale?.x || 1;
  const sy = scale?.y || 1;
  const ids = [...pos.keys()];
  const k = Math.sqrt((width * height) / Math.max(1, ids.length)) * 0.55;
  const force = new Map(ids.map((id) => [id, { x: 0, y: 0 }]));
  for (let i = 0; i < ids.length; i++) {
    const a = pos.get(ids[i]);
    for (let j = i + 1; j < ids.length; j++) {
      const b = pos.get(ids[j]);
      const dx = (b.x - a.x) / sx;
      const dy = (b.y - a.y) / sy;
      const d2 = dx * dx + dy * dy || 0.01;
      if (d2 > k * k * 9) continue; // far apart: no push worth computing
      const d = Math.sqrt(d2);
      const push = ((k * k) / d2) * 0.04;
      force.get(ids[i]).x -= (dx / d) * push;
      force.get(ids[i]).y -= (dy / d) * push;
      force.get(ids[j]).x += (dx / d) * push;
      force.get(ids[j]).y += (dy / d) * push;
    }
  }
  for (const e of edges) {
    const a = pos.get(e.source);
    const b = pos.get(e.target);
    if (!a || !b) continue;
    const dx = (b.x - a.x) / sx;
    const dy = (b.y - a.y) / sy;
    const d = Math.sqrt(dx * dx + dy * dy) || 0.01;
    const pull = (d - k * (e.kind === 'related' ? 0.9 : 0.5)) * 0.08;
    force.get(e.source).x += (dx / d) * pull;
    force.get(e.source).y += (dy / d) * pull;
    force.get(e.target).x -= (dx / d) * pull;
    force.get(e.target).y -= (dy / d) * pull;
  }
  let moved = 0;
  for (const [id, f] of force) {
    if (pinned.has(id)) continue;
    const p = pos.get(id);
    const mx = Math.max(-8, Math.min(8, f.x));
    const my = Math.max(-8, Math.min(8, f.y));
    p.x = Math.max(24, Math.min(width - 24, p.x + mx * sx));
    p.y = Math.max(24, Math.min(height - 24, p.y + my * sy));
    moved += Math.abs(mx) + Math.abs(my);
  }
  return moved;
}

/** Nodes and edges the filters leave in; edges whose ends were filtered out go too. */
export function visible(graph, { conversations = true, tasks = true, related = true, people = true } = {}) {
  const nodes = graph.nodes.filter((n) => n.kind === 'document' || n.kind === 'note'
    || (n.kind === 'conversation' && conversations) || (n.kind === 'task' && tasks)
    || (n.kind === 'person' && people));
  const ids = new Set(nodes.map((n) => n.id));
  const edges = graph.edges.filter((e) => ids.has(e.source) && ids.has(e.target)
    && (e.kind !== 'related' || related));
  return { nodes, edges };
}

export function degrees(edges) {
  const deg = new Map();
  for (const e of edges) {
    deg.set(e.source, (deg.get(e.source) || 0) + 1);
    deg.set(e.target, (deg.get(e.target) || 0) + 1);
  }
  return deg;
}

function short(text, max) {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

export function createGraph({ el, toast, plural, getWorkspaceId, openNode }) {
  let data = null;
  let loadSeq = 0;
  let view = { x: 0, y: 0, scale: 1 };
  let positions = new Map();
  let filters = { conversations: true, tasks: true, related: true, people: true };
  let settling = 0; // the animation frame of the live layout, or 0
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function svg(tag, attrs = {}) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
  }

  function applyView(root) {
    root.querySelector('.graph-world').setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.scale})`);
  }

  function describe(node, deg) {
    const kind = { document: 'Document', note: 'Note', conversation: 'Conversation', task: 'Task', person: 'Person' }[node.kind];
    return `${kind}: ${node.label}, ${plural(deg.get(node.id) || 0, 'link')}`;
  }

  function draw() {
    const canvas = $('lib-graph-canvas');
    const info = $('lib-graph-info');
    if (!data) return;
    const { nodes, edges } = visible(data, filters);
    $('lib-graph-empty').hidden = edges.length > 0 || nodes.length === 0;
    const capped = $('lib-graph-capped');
    capped.hidden = !(data.documents_total > data.documents_shown);
    capped.textContent = capped.hidden ? ''
      : `Showing the ${data.documents_shown} newest of ${data.documents_total} documents, so the graph stays readable. The table lists them all.`;
    if (!nodes.length) {
      canvas.replaceChildren();
      info.textContent = 'No documents yet.';
      return;
    }
    const deg = degrees(edges);
    const root = svg('svg', { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, class: 'graph-svg', role: 'group', 'aria-label': 'Workspace graph' });
    const world = svg('g', { class: 'graph-world' });
    const lines = svg('g', { class: 'graph-edges' });
    const dots = svg('g', { class: 'graph-nodes' });
    world.append(lines, dots);
    root.appendChild(world);

    const edgeEls = edges.map((e) => {
      const a = positions.get(e.source);
      const b = positions.get(e.target);
      const line = svg('line', {
        x1: a.x, y1: a.y, x2: b.x, y2: b.y,
        class: `graph-edge ${e.kind}`,
        'stroke-width': e.kind === 'cited' ? Math.min(3, 0.8 + e.weight * 0.4) : 1,
      });
      line.dataset.source = e.source;
      line.dataset.target = e.target;
      lines.appendChild(line);
      return line;
    });

    const neighbours = new Map(nodes.map((n) => [n.id, new Set([n.id])]));
    for (const e of edges) {
      neighbours.get(e.source).add(e.target);
      neighbours.get(e.target).add(e.source);
    }

    const focus = (id) => {
      const near = id ? neighbours.get(id) : null;
      root.classList.toggle('focusing', Boolean(id));
      for (const g of dots.children) g.classList.toggle('near', Boolean(near && near.has(g.dataset.id)));
      for (const line of edgeEls) {
        line.classList.toggle('near', Boolean(id && (line.dataset.source === id || line.dataset.target === id)));
      }
      const node = id ? nodes.find((n) => n.id === id) : null;
      info.textContent = node ? describe(node, deg) : `${plural(nodes.length, 'item')}, ${plural(edges.length, 'link')}. Hover or focus a node to see its links.`;
    };

    const nodeEls = new Map();
    /** Put every node and line where `positions` says. */
    const place = () => {
      for (const [id, g] of nodeEls) {
        const p = positions.get(id);
        g.setAttribute('transform', `translate(${p.x} ${p.y})`);
      }
      for (const line of edgeEls) {
        const a = positions.get(line.dataset.source);
        const b = positions.get(line.dataset.target);
        line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
        line.setAttribute('x2', b.x); line.setAttribute('y2', b.y);
      }
    };
    /** Let the graph follow a drag, then settle; it stops once nothing moves. */
    const settle = (pinned, untilStill) => {
      cancelAnimationFrame(settling);
      let frames = 0;
      const tick = () => {
        const moved = relax(positions, edges, pinned());
        place();
        frames += 1;
        settling = (untilStill() && (moved < 0.5 || frames > 240)) ? 0 : requestAnimationFrame(tick);
      };
      settling = requestAnimationFrame(tick);
    };

    for (const n of nodes) {
      const p = positions.get(n.id);
      const d = deg.get(n.id) || 0;
      let r = 4.5;
      if (n.kind === 'document' || n.kind === 'note') r = 6 + Math.min(d, 10) * 1.3;
      if (n.kind === 'person') r = 7;
      const g = svg('g', {
        class: `graph-node ${n.kind}${d ? '' : ' alone'}`,
        transform: `translate(${p.x} ${p.y})`,
        tabindex: '0',
        role: 'button',
        'aria-label': describe(n, deg),
      });
      g.dataset.id = n.id;
      nodeEls.set(n.id, g);
      // A wider, invisible ring to grab: the dots themselves are small.
      const grab = svg('circle', { r: r + 10, class: 'graph-grab' });
      const circle = svg('circle', { r, class: 'graph-dot' });
      const label = svg('text', { y: r + 13, 'text-anchor': 'middle' });
      label.textContent = short(n.label, n.kind === 'document' || n.kind === 'note' ? 30 : 40);
      g.append(grab, circle, label);
      g.addEventListener('pointerenter', () => focus(n.id));
      g.addEventListener('pointerleave', () => focus(null));
      g.addEventListener('focus', () => focus(n.id));
      g.addEventListener('blur', () => focus(null));
      g.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          openNode(n);
        }
      });
      // Drag to move; a click without moving opens it.
      g.addEventListener('pointerdown', (e) => {
        e.stopPropagation();
        g.setPointerCapture(e.pointerId);
        const start = { x: e.clientX, y: e.clientY };
        const from = { ...positions.get(n.id) };
        let moved = false;
        const scale = (root.getBoundingClientRect().width / WIDTH) * view.scale;
        let dragging = true;
        const move = (ev) => {
          const dx = (ev.clientX - start.x) / scale;
          const dy = (ev.clientY - start.y) / scale;
          if (Math.abs(dx) + Math.abs(dy) > 3 && !moved) {
            moved = true;
            if (!reducedMotion) settle(() => (dragging ? new Set([n.id]) : new Set()), () => !dragging);
          }
          const p = positions.get(n.id);
          p.x = from.x + dx;
          p.y = from.y + dy;
          if (reducedMotion) place();
        };
        const up = () => {
          dragging = false;
          g.removeEventListener('pointermove', move);
          g.removeEventListener('pointerup', up);
          g.removeEventListener('pointercancel', up);
          if (!moved) openNode(n);
        };
        g.addEventListener('pointercancel', up);
        g.addEventListener('pointermove', move);
        g.addEventListener('pointerup', up);
      });
      dots.appendChild(g);
    }

    // Pan by dragging the background, zoom with the wheel (towards the pointer).
    root.addEventListener('pointerdown', (e) => {
      root.setPointerCapture(e.pointerId);
      const start = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
      const ratio = WIDTH / root.getBoundingClientRect().width;
      const move = (ev) => {
        view.x = start.vx + (ev.clientX - start.x) * ratio;
        view.y = start.vy + (ev.clientY - start.y) * ratio;
        applyView(root);
      };
      const up = () => {
        root.removeEventListener('pointermove', move);
        root.removeEventListener('pointerup', up);
      };
      root.addEventListener('pointermove', move);
      root.addEventListener('pointerup', up);
    });
    root.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = root.getBoundingClientRect();
      const px = ((e.clientX - rect.left) / rect.width) * WIDTH;
      const py = ((e.clientY - rect.top) / rect.height) * HEIGHT;
      const next = Math.max(0.4, Math.min(3, view.scale * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
      view.x = px - ((px - view.x) / view.scale) * next;
      view.y = py - ((py - view.y) / view.scale) * next;
      view.scale = next;
      applyView(root);
    }, { passive: false });

    cancelAnimationFrame(settling);
    canvas.replaceChildren(root);
    applyView(root);
    focus(null);
  }

  async function load() {
    const ws = getWorkspaceId();
    const seq = ++loadSeq;
    if (!ws) return; // the workspace is still loading; switching to it loads the graph
    $('lib-graph-info').textContent = 'Loading…';
    try {
      const fetched = await api.graph(ws);
      if (seq !== loadSeq || ws !== getWorkspaceId()) return;
      data = fetched;
    } catch (err) {
      if (seq !== loadSeq) return;
      $('lib-graph-info').textContent = 'The graph could not be loaded.';
      toast(err.message, 'error');
      return;
    }
    positions = layout(data.nodes, data.edges);
    view = { x: 0, y: 0, scale: 1 };
    draw();
  }

  function bind() {
    for (const [key, id] of [['conversations', 'lib-graph-conversations'], ['tasks', 'lib-graph-tasks'],
      ['related', 'lib-graph-related'], ['people', 'lib-graph-people']]) {
      $(id).addEventListener('change', (e) => {
        filters = { ...filters, [key]: e.target.checked };
        draw();
      });
    }
    $('lib-graph-reset').addEventListener('click', () => {
      if (!data) return;
      positions = layout(data.nodes, data.edges);
      view = { x: 0, y: 0, scale: 1 };
      draw();
    });
  }

  bind();

  return {
    load,
    reset() {
      cancelAnimationFrame(settling);
      data = null;
      loadSeq += 1;
      $('lib-graph-canvas').replaceChildren();
      $('lib-graph-info').textContent = '';
    },
  };
}
