// Run with: node --test tests/js/background.test.mjs
// Covers the pure helpers behind the animated background; the canvas loop is checked in the browser.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { envelope, pickTargets, ringStrength, SPACING, TOP_K, waveAlpha } from '../../static/js/background.js';

function grid(cols, rows) {
  const dots = [];
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) dots.push({ x: c * SPACING, y: r * SPACING });
  return dots;
}

function seeded(seed) {
  let s = seed;
  return () => {
    s = (s * 1664525 + 1013904223) % 4294967296;
    return s / 4294967296;
  };
}

test('envelope fades in, holds, fades out and ends at zero', () => {
  assert.equal(envelope(-1), 0);
  assert.equal(envelope(0), 0);
  assert.ok(envelope(0.1) > 0 && envelope(0.1) < 1);
  assert.equal(envelope(1), 1);
  assert.ok(envelope(2.2) > 0 && envelope(2.2) < 1);
  assert.equal(envelope(10), 0);
});

test('wave stays between 0 and 1', () => {
  for (let i = 0; i < 500; i++) {
    const v = waveAlpha(i * 37.1, i * 11.3, i * 0.17);
    assert.ok(v >= 0 && v <= 1, `out of range: ${v}`);
  }
});

test('ring is strongest on its moving edge and gone after its lifetime', () => {
  const age = 0.5;
  const edge = 0.5 * 240;
  assert.ok(ringStrength(edge, age) > 0.7);
  assert.ok(ringStrength(edge + 80, age) < 0.01);
  // The ring fades as it travels: on its own edge it is weaker later than earlier.
  assert.ok(ringStrength(1.5 * 240, 1.5) < ringStrength(0.5 * 240, 0.5));
  assert.equal(ringStrength(edge, -0.1), 0);
  assert.equal(ringStrength(edge, 5), 0);
});

test('picks exactly four distinct dots at a comfortable distance', () => {
  const dots = grid(30, 20);
  const origin = { x: 400, y: 260 };
  const picked = pickTargets(origin, dots, seeded(7));
  assert.equal(picked.length, TOP_K);
  assert.equal(new Set(picked).size, TOP_K);
  for (const d of picked) {
    const dist = Math.hypot(d.x - origin.x, d.y - origin.y);
    assert.ok(dist >= 60 && dist <= 260, `dot at distance ${dist}`);
  }
});

test('copes with tiny areas that have fewer candidate dots', () => {
  const dots = grid(3, 1);
  assert.ok(pickTargets({ x: 0, y: 0 }, dots, seeded(1)).length <= TOP_K);
  assert.deepEqual(pickTargets({ x: 0, y: 0 }, [], seeded(1)), []);
});
