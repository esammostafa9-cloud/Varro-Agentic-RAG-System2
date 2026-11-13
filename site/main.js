/* Varro RAG landing page: reveals, the live answer, the wheel of screens and copy buttons.
   Loaded in <head> so the page knows at once that the script runs (html.js); everything else
   waits for the document. With reduced motion, nothing moves and the screens are a plain row. */
(function () {
  'use strict';
  var root = document.documentElement;
  var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  root.classList.add('js');
  if (still) root.classList.add('no-motion');
  // A refresh starts at the top, not wherever the reader had scrolled to.
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
  window.addEventListener('load', function () { if (!location.hash) window.scrollTo(0, 0); });

  function sleep(ms) { return new Promise(function (done) { setTimeout(done, ms); }); }

  /* ---------- Reveal on scroll, staggered within each group ---------- */
  function reveals() {
    var items = Array.prototype.slice.call(document.querySelectorAll('.reveal'));
    var groups = new Map();
    items.forEach(function (el) {
      var list = groups.get(el.parentElement) || [];
      list.push(el);
      groups.set(el.parentElement, list);
      el.style.setProperty('--d', Math.min(list.length - 1, 5) * 90 + 'ms');
    });
    if (still || !('IntersectionObserver' in window)) {
      items.forEach(function (el) { el.classList.add('in'); });
      return;
    }
    var seen = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add('in');
          seen.unobserve(entry.target);
        }
      });
    }, { rootMargin: '0px 0px -8% 0px', threshold: 0.12 });
    items.forEach(function (el) { seen.observe(el); });

    var steps = document.getElementById('steps');
    var stepsSeen = new IntersectionObserver(function (entries) {
      if (entries[0].isIntersecting) {
        steps.style.setProperty('--steps-w', steps.offsetWidth + 'px');
        steps.classList.add('in');
        stepsSeen.disconnect();
      }
    }, { threshold: 0.4 });
    stepsSeen.observe(steps);
  }

  /* ---------- Copy buttons ---------- */
  function copyButtons() {
    document.querySelectorAll('.copy').forEach(function (button) {
      var label = button.textContent;
      button.addEventListener('click', function () {
        var text = button.parentElement.querySelector('code').textContent;
        var done = function () {
          button.textContent = 'Copied';
          button.classList.add('done');
          setTimeout(function () { button.textContent = label; button.classList.remove('done'); }, 1600);
        };
        if (navigator.clipboard && window.isSecureContext) {
          navigator.clipboard.writeText(text).then(done, function () { select(button); });
        } else {
          select(button);
        }
      });
    });
    function select(button) {
      // Clipboard refused (an old browser, or not https): select the text so it can be copied.
      var range = document.createRange();
      range.selectNodeContents(button.parentElement.querySelector('code'));
      var picked = window.getSelection();
      picked.removeAllRanges();
      picked.addRange(range);
    }
  }

  /* ---------- The wheel: screens on a slowly turning ring ---------- */
  function wheel() {
    var stage = document.getElementById('wheel-stage');
    var cards = Array.prototype.slice.call(stage.querySelectorAll('.wheel-card'));
    var title = document.getElementById('wheel-title');
    var desc = document.getElementById('wheel-desc');
    var textBox = title.parentElement;
    var count = cards.length;
    var step = 360 / count;  // recomputed once the ring is filled
    var front = 0;

    function caption(index) {
      if (index === front) return;
      front = index;
      title.textContent = cards[index].dataset.title;
      desc.textContent = cards[index].dataset.text;
      textBox.classList.remove('swap');
      void textBox.offsetWidth;
      textBox.classList.add('swap');
    }

    if (still) {
      // A plain row: the arrows scroll it, and the caption follows the centred screen.
      var by = function (dir) { stage.scrollBy({ left: dir * (cards[0].offsetWidth + 16), behavior: 'auto' }); };
      document.getElementById('wheel-prev').addEventListener('click', function () { by(-1); });
      document.getElementById('wheel-next').addEventListener('click', function () { by(1); });
      stage.addEventListener('scroll', function () {
        var mid = stage.scrollLeft + stage.clientWidth / 2;
        var best = 0;
        cards.forEach(function (c, i) {
          if (Math.abs(c.offsetLeft + c.offsetWidth / 2 - mid) < Math.abs(cards[best].offsetLeft + cards[best].offsetWidth / 2 - mid)) best = i;
        });
        caption(best);
      }, { passive: true });
      return;
    }

    // Seen from inside the ring, as in a gallery: the nearest screens on either side come toward
    // you. Ten cards fill the ring, so each screen appears twice; the copies are hidden from
    // assistive technology, which reads the five originals.
    var originals = cards.length;
    for (var copy = 0; cards.length < 10; copy++) {
      var clone = cards[copy % originals].cloneNode(true);
      clone.setAttribute('aria-hidden', 'true');
      clone.dataset.copy = String(copy % originals);
      clone.querySelector('img').alt = '';
      stage.appendChild(clone);
      cards.push(clone);
    }
    count = cards.length;
    step = 360 / count;
    cards.forEach(function (card) {
      card.shade = document.createElement('span');
      card.shade.className = 'wheel-shade';
      card.appendChild(card.shade);
    });

    var radius = 0;
    var rot = 0; // degrees; going up turns the ring to the left
    var speed = 6; // degrees a second
    var target = null; // set while an arrow press is easing to a screen
    var paused = false;
    var visible = true;
    var resumeAt = 0;
    var last = performance.now();

    function measure() {
      var width = stage.offsetWidth;
      // Neighbouring screens a little apart: the chord between them is the width plus a gap.
      radius = Math.round((width * 1.08) / (2 * Math.sin(Math.PI / count)));
    }
    function norm(a) { a = ((a % 360) + 540) % 360 - 180; return a; }
    function draw() {
      var best = 0;
      var bestCos = -2;
      cards.forEach(function (card, i) {
        var a = norm(i * step - rot);
        var off = Math.abs(a);
        var cos = Math.cos(a * Math.PI / 180);
        // Only transform and opacity change each frame: both stay on the GPU, so the ring turns
        // smoothly. (A filter or a reflection here repainted ten large screenshots every frame.)
        card.style.transform = 'translateZ(' + radius + 'px) rotateY(' + a.toFixed(3) + 'deg) translateZ(' + (-radius) + 'px)';
        card.style.opacity = (off < 50 ? 1 : Math.max(0, 1 - (off - 50) / 28)).toFixed(3);
        card.shade.style.opacity = (0.5 * (1 - Math.max(0, cos))).toFixed(3);
        var shown = off <= 80;
        if (card.shown !== shown) { card.shown = shown; card.style.visibility = shown ? 'visible' : 'hidden'; }
        var front = off <= step / 2;
        if (!card.dataset.copy && card.front !== front) { card.front = front; card.setAttribute('aria-hidden', front ? 'false' : 'true'); }
        var index = card.dataset.copy ? Number(card.dataset.copy) : i;
        if (cos > bestCos) { bestCos = cos; best = index; }
      });
      caption(best);
    }
    function frame(now) {
      var dt = Math.min(64, now - last) / 1000;
      last = now;
      if (target !== null) {
        var gap = target - rot;
        rot += gap * Math.min(1, dt * 7);
        if (Math.abs(gap) < 0.05) { rot = target; target = null; }
      } else if (!paused && !stopped && visible && !document.hidden && now > resumeAt) {
        rot += speed * dt;
      }
      draw();
      requestAnimationFrame(frame);
    }
    var stopped = false; // the pause button
    var captionBox = document.getElementById('wheel-caption');
    var toggle = document.getElementById('wheel-toggle');
    toggle.addEventListener('click', function () {
      stopped = !stopped;
      toggle.setAttribute('aria-pressed', String(stopped));
      toggle.setAttribute('aria-label', stopped ? 'Keep turning' : 'Pause the turning');
    });
    function nudge(dir) {
      // Ease to the next screen to the left (dir 1) or right (dir -1), then rest a moment. Only
      // now is the caption announced: while the ring turns by itself it would never stop talking.
      captionBox.setAttribute('aria-live', 'polite');
      var base = target !== null ? target : rot;
      target = Math.round((base + dir * step) / step) * step;
      resumeAt = performance.now() + 4000;
    }

    document.getElementById('wheel-next').addEventListener('click', function () { nudge(1); });
    document.getElementById('wheel-prev').addEventListener('click', function () { nudge(-1); });
    var region = document.getElementById('wheel');
    region.addEventListener('pointerenter', function () { paused = true; });
    region.addEventListener('pointerleave', function () { paused = false; });
    region.addEventListener('focusin', function () { paused = true; });
    region.addEventListener('focusout', function () { paused = false; });

    var dragX = null;
    stage.addEventListener('pointerdown', function (e) {
      dragX = e.clientX;
      target = null;
      stage.classList.add('dragging');
      stage.setPointerCapture(e.pointerId);
    });
    stage.addEventListener('pointermove', function (e) {
      if (dragX === null) return;
      rot -= (e.clientX - dragX) * 0.12;
      dragX = e.clientX;
    });
    function release() {
      if (dragX === null) return;
      dragX = null;
      stage.classList.remove('dragging');
      target = Math.round(rot / step) * step; // settle on the nearest screen
      resumeAt = performance.now() + 3000;
    }
    stage.addEventListener('pointerup', release);
    stage.addEventListener('pointercancel', release);

    if ('IntersectionObserver' in window) {
      new IntersectionObserver(function (entries) { visible = entries[0].isIntersecting; }).observe(region);
    }
    window.addEventListener('resize', measure);
    measure();
    draw();
    requestAnimationFrame(frame);
  }

  /* ---------- The name in points: it gathers when it scrolls in, then shimmers ---------- */
  function wordmark() {
    var canvas = document.getElementById('wordmark');
    if (!canvas || !canvas.getContext) return;
    var ctx = canvas.getContext('2d');
    var dots = [];
    var width = 0;
    var height = 0;
    var ratio = 1;
    var born = 0; // when the points started gathering; 0 until the wordmark is seen
    var running = false;
    var pointer = { x: -1e4, y: -1e4 };

    function build() {
      ratio = Math.min(window.devicePixelRatio || 1, 2);
      width = canvas.clientWidth;
      height = canvas.clientHeight;
      if (!width || !height) return;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      // Draw the word once, off screen, and keep a point wherever the letters are.
      var off = document.createElement('canvas');
      off.width = Math.round(width);
      off.height = Math.round(height);
      var o = off.getContext('2d');
      // Edge to edge: the word is sized to the width, and the canvas's proportions leave room above.
      o.font = '400 100px "IBM Plex Sans", sans-serif';
      var size = (width * 0.98) / (o.measureText('Varro').width / 100);
      o.font = '400 ' + size + 'px "IBM Plex Sans", sans-serif';
      o.textBaseline = 'alphabetic';
      o.fillStyle = '#fff';
      o.fillText('Varro', (width - o.measureText('Varro').width) / 2, height * 0.88);
      var data = o.getImageData(0, 0, off.width, off.height).data;
      var step = Math.max(3, Math.round(width / 300));
      dots = [];
      for (var y = 0; y < off.height; y += step) {
        for (var x = 0; x < off.width; x += step) {
          if (data[(y * off.width + x) * 4 + 3] > 140 && Math.random() < 0.72) {
            var jx = x + (Math.random() - 0.5) * step;
            var jy = y + (Math.random() - 0.5) * step;
            var angle = Math.random() * Math.PI * 2;
            var far = 120 + Math.random() * 260;
            dots.push({
              x: jx, y: jy,
              sx: jx + Math.cos(angle) * far, sy: jy + Math.sin(angle) * far * 0.5,
              ox: 0, oy: 0,
              phase: Math.random() * Math.PI * 2,
              delay: Math.random() * 0.5,
              r: 0.6 + Math.random() * 0.7,
            });
          }
        }
      }
    }

    function draw(now) {
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.clearRect(0, 0, width, height);
      var t = still ? 99 : (born ? (now - born) / 1000 : 0);
      for (var i = 0; i < dots.length; i++) {
        var d = dots[i];
        // Gather: ease from the scatter into the letters, each point a little late.
        var p = Math.min(1, Math.max(0, (t - d.delay) / 1.6));
        var e = 1 - Math.pow(1 - p, 3);
        var x = d.sx + (d.x - d.sx) * e;
        var y = d.sy + (d.y - d.sy) * e;
        if (!still && p >= 1) {
          // Part around the pointer, and settle back.
          var dx = x - pointer.x;
          var dy = y - pointer.y;
          var dist = Math.sqrt(dx * dx + dy * dy);
          var push = dist < 70 ? (70 - dist) / 70 * 14 : 0;
          d.ox += ((dist ? dx / dist : 0) * push - d.ox) * 0.12;
          d.oy += ((dist ? dy / dist : 0) * push - d.oy) * 0.12;
          x += d.ox;
          y += d.oy;
        }
        var shimmer = still ? 0.62 : 0.45 + 0.35 * (0.5 + 0.5 * Math.sin(t * 1.4 + d.phase));
        ctx.globalAlpha = shimmer * (0.25 + 0.75 * e);
        ctx.fillStyle = 'rgb(150, 170, 180)';
        ctx.fillRect(x, y, d.r * 1.6, d.r * 1.6);
      }
      ctx.globalAlpha = 1;
    }

    function frame(now) {
      if (!running) return;
      draw(now);
      requestAnimationFrame(frame);
    }

    function start() {
      if (still) { draw(0); return; }
      if (!born) born = performance.now();
      if (!running) { running = true; requestAnimationFrame(frame); }
    }

    var ready = document.fonts && document.fonts.load ? document.fonts.load('400 100px "IBM Plex Sans"') : Promise.resolve();
    ready.then(function () {
      build();
      if (still) { draw(0); return; }
      if (!('IntersectionObserver' in window)) { start(); return; }
      new IntersectionObserver(function (entries) {
        if (entries[0].isIntersecting) start();
        else running = false;
      }, { threshold: 0.2 }).observe(canvas);
    });

    canvas.addEventListener('pointermove', function (e) {
      var box = canvas.getBoundingClientRect();
      pointer.x = e.clientX - box.left;
      pointer.y = e.clientY - box.top;
    });
    canvas.addEventListener('pointerleave', function () { pointer.x = pointer.y = -1e4; });
    var resizing = 0;
    window.addEventListener('resize', function () {
      clearTimeout(resizing);
      resizing = setTimeout(function () { build(); if (still || !running) draw(performance.now()); }, 150);
    });
  }

  /* ---------- In-page links: scroll there without leaving a #hash behind ---------- */
  function inPageLinks() {
    document.querySelectorAll('a[href^="#"]').forEach(function (link) {
      link.addEventListener('click', function (e) {
        var id = link.getAttribute('href').slice(1);
        var target = id ? document.getElementById(id) : null;
        if (!target) return;
        e.preventDefault();
        target.scrollIntoView({ behavior: still ? 'auto' : 'smooth' });
        if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
        target.focus({ preventScroll: true });
      });
    });
  }

  /* ---------- GitHub stars, from GitHub's public API (kept for an hour) ---------- */
  function githubStars() {
    var box = document.getElementById('gh-stars');
    var out = document.getElementById('gh-count');
    if (!box || !window.fetch) return;
    function show(n) {
      if (typeof n !== 'number' || n < 0) return;
      out.textContent = n < 1000 ? String(n) : (n / 1000).toFixed(n < 10000 ? 1 : 0).replace(/\.0$/, '') + 'k';
      box.hidden = false;
    }
    var key = 'varro.stars';
    try {
      var kept = JSON.parse(sessionStorage.getItem(key) || 'null');
      if (kept && Date.now() - kept.at < 3600e3) { show(kept.n); return; }
    } catch (e) { /* storage blocked: ask GitHub */ }
    fetch('https://api.github.com/repos/esammostafa9-cloud/Varro-Agentic-RAG-System2', { headers: { Accept: 'application/vnd.github+json' } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) return; // a private repository, or the hourly limit: the button stays plain
        show(data.stargazers_count);
        try { sessionStorage.setItem(key, JSON.stringify({ n: data.stargazers_count, at: Date.now() })); } catch (e) { /* fine */ }
      })
      .catch(function () { /* offline: the button stays plain */ });
  }

  /* ---------- Hero: a stack of pages in points, turning; a scan lights the cited passage ---------- */
  function scene() {
    var canvas = document.getElementById('scene');
    if (!canvas || !canvas.getContext) return;
    var ctx = canvas.getContext('2d');
    var tagA = document.getElementById('tag-a');
    var tagB = document.getElementById('tag-b');
    var PAGES = 5;
    var GAP = 0.15; // height between sheets
    var W = 0.5;
    var H = 0.68;
    var pts = [];
    var corners = []; // each sheet's four corners, drawn as an opaque page under its points
    var anchorA = null;
    var topAt = null;
    var anchorB = null;
    var seed = 7;
    function rand() { seed = (seed * 16807) % 2147483647; return (seed - 1) / 2147483646; } // the same scene every visit

    // Each sheet lies flat (x across, z down the page), a little turned and shifted from the one below.
    function sheet(p) {
      var turn = (p - 2) * 0.11;
      var shiftX = (p - 2) * 0.05;
      var shiftZ = (2 - p) * 0.035;
      var y = p * GAP;
      var top = p === PAGES - 1;
      function at(u, v) {
        return { x: u * Math.cos(turn) - v * Math.sin(turn) + shiftX, y: y, z: u * Math.sin(turn) + v * Math.cos(turn) + shiftZ };
      }
      function add(u, v, kind) {
        var q = at(u, v);
        q.v = v; q.kind = kind; q.top = top; q.layer = p;
        pts.push(q);
      }
      var e, f;
      corners[p] = [at(-W, -H), at(W, -H), at(W, H), at(-W, H)];
      for (e = -W; e <= W; e += 0.02) { add(e, -H, 0); add(e, H, 0); }
      for (f = -H; f <= H; f += 0.02) { add(-W, f, 0); add(W, f, 0); }
      var row = 0;
      for (var r = -H + 0.1; r < H - 0.06; r += 0.068, row++) {
        if (row % 6 === 5) continue; // a paragraph break
        var length = (row % 6 === 4 ? 0.35 : 0.72) + rand() * 0.2;
        var passage = top && row >= 6 && row <= 8;
        for (var c = -W + 0.07; c < -W + 0.07 + length * (2 * W - 0.14); c += 0.016) {
          add(c, r + (rand() - 0.5) * 0.006, passage ? 2 : 1);
        }
        if (passage && row === 7) anchorA = at(0.1, r);
      }
      if (p === 0) anchorB = at(-W, H * 0.7);
      if (top) topAt = at;
    }
    for (var p = 0; p < PAGES; p++) sheet(p);

    var width = 0, height = 0, ratio = 1;
    function size() {
      ratio = Math.min(window.devicePixelRatio || 1, 2);
      width = canvas.clientWidth;
      height = canvas.clientHeight;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }

    var yaw = -0.55;
    var pitch = 0.92;
    var lookX = 0, lookY = 0, aimX = 0, aimY = 0;
    var start = performance.now();
    var running = false;

    function project(pt, cy, sy, cp, sp, scale) {
      // Turn around the vertical axis, tilt towards the viewer, then perspective.
      var x = pt.x * cy - pt.z * sy;
      var z = pt.x * sy + pt.z * cy;
      var yy = pt.y - GAP * 2;
      var y2 = yy * cp - z * sp;
      var z2 = yy * sp + z * cp;
      var d = 3.4 / (3.4 + z2);
      return { x: width / 2 + x * scale * d, y: height * 0.57 - y2 * scale * d, d: d, z: z2 };
    }

    function place(tag, q, on) {
      tag.style.transform = 'translate(' + q.x.toFixed(1) + 'px, ' + q.y.toFixed(1) + 'px)';
      tag.classList.toggle('on', on);
      // A label keeps to its own side of its point unless that runs off a narrow screen. It is
      // measured once (its text never changes), so no frame waits on layout.
      if (tag.boxW === undefined) {
        tag.prefLeft = tag.classList.contains('tag-left');
        tag.boxW = tag.lastElementChild.offsetWidth + 14;
      }
      var roomLeft = q.x, roomRight = width - q.x;
      var fits = tag.prefLeft ? roomLeft >= tag.boxW : roomRight >= tag.boxW;
      var left = fits ? tag.prefLeft : roomLeft > roomRight;
      if (tag.isLeft !== left) { tag.isLeft = left; tag.classList.toggle('tag-left', left); }
    }

    // Paper: grey at the bottom of the stack, off-white on top, each sheet casting a soft shadow.
    function sheetFill(layer, cy, sy, cp, sp, scale) {
      var k = layer / (PAGES - 1);
      ctx.globalAlpha = 1;
      ctx.beginPath();
      corners[layer].forEach(function (corner, n) {
        var c = project(corner, cy, sy, cp, sp, scale);
        if (n) ctx.lineTo(c.x, c.y); else ctx.moveTo(c.x, c.y);
      });
      ctx.closePath();
      ctx.shadowColor = 'rgba(0, 0, 0, 0.55)';
      ctx.shadowBlur = 24;
      ctx.shadowOffsetY = 8;
      var shade = Math.round(150 + 86 * k);
      ctx.fillStyle = 'rgb(' + shade + ', ' + shade + ', ' + Math.round(shade * 0.975) + ')';
      ctx.fill();
      ctx.shadowColor = 'transparent';
      ctx.shadowBlur = 0;
      ctx.shadowOffsetY = 0;
      ctx.strokeStyle = 'rgba(0, 0, 0, 0.18)';
      ctx.lineWidth = 1;
      ctx.stroke();
    }

    // The cited passage, marked as the app marks it: a highlighter band under the text, laid
    // down where the scan has passed.
    function highlight(from, cy, sy, cp, sp, scale, scanV) {
      ctx.fillStyle = '#c8ef5d';
      ctx.globalAlpha = 0.85;
      for (var j = from; j < pts.length; j++) {
        var pt = pts[j];
        if (pt.kind !== 2 || !(still || scanV > pt.v)) continue;
        var q = project(pt, cy, sy, cp, sp, scale);
        var w = 5 * q.d;
        ctx.fillRect(q.x - w / 2, q.y - w / 2, w, w);
      }
    }

    function draw(now) {
      var t = (now - start) / 1000;
      if (!still) {
        lookX += (aimX - lookX) * 0.05;
        lookY += (aimY - lookY) * 0.05;
      }
      var a = yaw + (still ? 0 : t * 0.09) + lookX * 0.35;
      var b = pitch + lookY * 0.12;
      var cy = Math.cos(a), sy = Math.sin(a), cp = Math.cos(b), sp = Math.sin(b);
      var scale = Math.min(width, height * 1.2) * 0.46;
      // The scan runs down the top page every 6 seconds; the passage stays lit once it has passed.
      var cycle = still ? 1 : (t % 6) / 6;
      var scanV = -0.75 + cycle * 1.6;
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.clearRect(0, 0, width, height);
      var layer = -1;
      var top = PAGES - 1;
      for (var i = 0; i < pts.length; i++) {
        var pt = pts[i];
        if (pt.layer !== layer) {
          layer = pt.layer;
          sheetFill(layer, cy, sy, cp, sp, scale);
          if (layer === top) highlight(i, cy, sy, cp, sp, scale, scanV);
        }
        if (pt.kind === 0) continue; // the paper's edge is drawn with the sheet
        var q = project(pt, cy, sy, cp, sp, scale);
        var near = pt.top && !still ? Math.max(0, 1 - Math.abs(pt.v - scanV) / 0.05) : 0;
        ctx.globalAlpha = (0.55 + 0.4 * layer / top) * (1 - near * 0.4);
        ctx.fillStyle = near > 0.3 ? 'rgb(96, 128, 24)' : 'rgb(48, 56, 62)';
        var s2 = 1.35 * q.d;
        ctx.fillRect(q.x, q.y, s2, s2);
      }
      if (!still && scanV > -H && scanV < H) {
        // The scan: a thin lime line across the top page.
        var l = project(topAt(-W, scanV), cy, sy, cp, sp, scale);
        var r = project(topAt(W, scanV), cy, sy, cp, sp, scale);
        ctx.globalAlpha = 0.9;
        ctx.strokeStyle = '#a6d93a';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(l.x, l.y);
        ctx.lineTo(r.x, r.y);
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      place(tagA, project(anchorA, cy, sy, cp, sp, scale), still || cycle > 0.62);
      place(tagB, project(anchorB, cy, sy, cp, sp, scale), true);
    }

    function frame(now) {
      if (!running) return;
      draw(now);
      requestAnimationFrame(frame);
    }

    size();
    if (still) {
      draw(start);
      window.addEventListener('resize', function () { size(); draw(start); }); // one still frame, redrawn to fit
      return;
    }
    canvas.parentElement.addEventListener('pointermove', function (e) {
      var box = canvas.getBoundingClientRect();
      aimX = ((e.clientX - box.left) / box.width - 0.5) * 2;
      aimY = ((e.clientY - box.top) / box.height - 0.5) * 2;
    });
    canvas.parentElement.addEventListener('pointerleave', function () { aimX = aimY = 0; });
    window.addEventListener('resize', size);
    function go(on) {
      if (on && !running) { running = true; requestAnimationFrame(frame); }
      if (!on) running = false;
    }
    if ('IntersectionObserver' in window) {
      new IntersectionObserver(function (entries) { go(entries[0].isIntersecting); }).observe(canvas);
    } else {
      go(true);
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    reveals();
    copyButtons();
    scene();
    githubStars();
    inPageLinks();
    wheel();
    wordmark();
  });
})();
