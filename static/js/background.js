/* Sentinel RAG: a quiet animated "retrieval field" behind the conversation.
 *
 * A grid of faint dots drifts in a slow wave. Every few seconds a search pulse ripples out
 * and four dots light up in the accent colour, echoing how each question retrieves four
 * passages. While an answer is being written, pulses rise from the question box more often.
 *
 * One canvas, capped at 30 fps; requestAnimationFrame pauses on its own in hidden tabs.
 * With reduced motion (system setting) or when switched off, it draws a still frame.
 */

export const SPACING = 28; // px between dots
export const TOP_K = 4; // dots lit per pulse, like the four retrieved passages
const FPS = 30;
const SPEED = 240; // px per second for the pulse ring
const RING_WIDTH = 16; // px, softness of the ring
const RING_LIFE = 2.2; // seconds before a ring has faded out
const PULSE_LIFE = 4.5; // seconds a pulse (ring + lit dots) stays alive

/** 0..1 brightness of a lit dot `age` seconds after the ring reaches it. */
export function envelope(age, fadeIn = 0.35, hold = 1.3, fadeOut = 0.9) {
  if (age <= 0) return 0;
  if (age < fadeIn) return age / fadeIn;
  if (age < fadeIn + hold) return 1;
  const out = age - fadeIn - hold;
  return out < fadeOut ? 1 - out / fadeOut : 0;
}

/** 0..1 slow travelling wave used to vary the faint dots. */
export function waveAlpha(x, y, t) {
  return 0.5 + 0.5 * Math.sin(x * 0.011 + t * 0.32) * Math.cos(y * 0.014 - t * 0.22);
}

/** 0..1 strength of a pulse ring at `dist` px from its origin, `age` seconds after it started. */
export function ringStrength(dist, age) {
  if (age < 0 || age > RING_LIFE) return 0;
  const d = dist - age * SPEED;
  return Math.exp(-(d * d) / (2 * RING_WIDTH * RING_WIDTH)) * (1 - age / RING_LIFE);
}

/** Choose up to `k` dots at a comfortable distance from the origin. `rng` returns 0..1. */
export function pickTargets(origin, dots, rng, k = TOP_K, minR = 60, maxR = 260) {
  const pool = dots.filter((d) => {
    const dist = Math.hypot(d.x - origin.x, d.y - origin.y);
    return dist >= minR && dist <= maxR;
  });
  const picked = [];
  while (picked.length < k && pool.length) {
    picked.push(pool.splice(Math.floor(rng() * pool.length), 1)[0]);
  }
  return picked;
}

function readColors() {
  const css = getComputedStyle(document.documentElement);
  return {
    dot: css.getPropertyValue('--text-faint').trim() || '#8a909c',
    accent: css.getPropertyValue('--accent').trim() || '#3451c7',
    // Grey dots lose contrast on dark backgrounds, so each theme sets its own strength.
    strength: parseFloat(css.getPropertyValue('--field-strength')) || 1,
  };
}

export function createBackground(canvas, { reducedMotion = false } = {}) {
  const ctx = canvas.getContext('2d');
  if (!ctx) return { setEnabled() {}, setBusy() {}, isAnimating: () => false };

  let width = 0;
  let height = 0;
  let dots = [];
  let colors = readColors();
  let enabled = true;
  let busy = false;
  let raf = 0;
  let lastFrame = 0;
  let nextPulse = 1.5;
  const started = performance.now();
  const pulses = [];

  const animating = () => enabled && !reducedMotion;
  const seconds = () => (performance.now() - started) / 1000;

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = Math.max(1, Math.round(rect.width));
    height = Math.max(1, Math.round(rect.height));
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    dots = [];
    const startX = (width % SPACING) / 2 + SPACING / 2;
    const startY = (height % SPACING) / 2 + SPACING / 2;
    for (let y = startY; y < height; y += SPACING) {
      for (let x = startX; x < width; x += SPACING) dots.push({ x, y });
    }
    if (!animating()) draw(0);
  }

  function spawnPulse(t) {
    const origin = busy
      ? { x: width / 2 + (Math.random() - 0.5) * width * 0.3, y: height - 30 }
      : { x: width * (0.15 + 0.7 * Math.random()), y: height * (0.15 + 0.55 * Math.random()) };
    const targets = pickTargets(origin, dots, Math.random).map((d) => ({
      x: d.x,
      y: d.y,
      delay: Math.hypot(d.x - origin.x, d.y - origin.y) / SPEED,
    }));
    pulses.push({ x: origin.x, y: origin.y, start: t, targets });
  }

  function draw(t) {
    ctx.clearRect(0, 0, width, height);
    for (let i = pulses.length - 1; i >= 0; i--) {
      if (t - pulses[i].start > PULSE_LIFE) pulses.splice(i, 1);
    }

    // Faint dots with a slow wave; remember the ones a ring is passing over.
    const ringed = [];
    ctx.fillStyle = colors.dot;
    for (const d of dots) {
      let ring = 0;
      for (const p of pulses) {
        const k = ringStrength(Math.hypot(d.x - p.x, d.y - p.y), t - p.start);
        if (k > ring) ring = k;
      }
      ctx.globalAlpha = Math.min(1, (0.14 + 0.18 * waveAlpha(d.x, d.y, t)) * colors.strength);
      ctx.fillRect(d.x - 1, d.y - 1, 2, 2);
      if (ring > 0.05) ringed.push(d.x, d.y, ring);
    }

    // The ring itself, in the accent colour.
    ctx.fillStyle = colors.accent;
    for (let i = 0; i < ringed.length; i += 3) {
      ctx.globalAlpha = 0.5 * ringed[i + 2];
      ctx.fillRect(ringed[i] - 1.25, ringed[i + 1] - 1.25, 2.5, 2.5);
    }

    // The four "retrieved" dots, with a soft halo.
    for (const p of pulses) {
      for (const target of p.targets) {
        const e = envelope(t - p.start - target.delay);
        if (!e) continue;
        ctx.globalAlpha = 0.14 * e;
        ctx.beginPath();
        ctx.arc(target.x, target.y, 6 + 4 * e, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = 0.9 * e;
        ctx.beginPath();
        ctx.arc(target.x, target.y, 1.8 + 1.4 * e, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
  }

  function frame(ms) {
    raf = requestAnimationFrame(frame);
    if (ms - lastFrame < 1000 / FPS) return;
    lastFrame = ms;
    const t = seconds();
    if (t >= nextPulse) {
      spawnPulse(t);
      nextPulse = t + (busy ? 1.4 : 5 + Math.random() * 3);
    }
    draw(t);
  }

  function sync() {
    cancelAnimationFrame(raf);
    raf = 0;
    if (animating()) {
      raf = requestAnimationFrame(frame);
    } else {
      pulses.length = 0;
      draw(0);
    }
  }

  function refreshColors() {
    colors = readColors();
    if (!animating()) draw(0);
  }

  new ResizeObserver(resize).observe(canvas);
  new MutationObserver(refreshColors).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', refreshColors);
  resize();
  sync();

  return {
    setEnabled(on) {
      enabled = Boolean(on);
      sync();
    },
    setBusy(on) {
      busy = Boolean(on);
      if (busy && animating()) nextPulse = seconds();
    },
    isAnimating: () => raf !== 0,
  };
}
