/* Varro RAG landing page: reveals, the live answer, the wheel of screens and copy buttons.
   Loaded in <head> so the page knows at once that the script runs (html.js); everything else
   waits for the document. With reduced motion, nothing moves and the screens are a plain row. */
(function () {
  'use strict';
  var root = document.documentElement;
  var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  root.classList.add('js');
  if (still) root.classList.add('no-motion');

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

  /* ---------- The live answer: typed, cited, highlighted, again ---------- */
  function liveAnswer() {
    if (still) return;
    var answer = document.querySelector('.live-a');
    var parts = ['.t1', '.t2', '.t3'].map(function (s) { return answer.querySelector(s); });
    var texts = parts.map(function (el) { return el.textContent; });
    var cites = [answer.querySelector('.c1'), answer.querySelector('.c2')];
    var mark = document.querySelector('.hl');

    async function type(el, text) {
      for (var i = 1; i <= text.length; i++) {
        el.textContent = text.slice(0, i);
        await sleep(text.charAt(i - 1) === ' ' ? 34 : 22);
      }
    }
    function reset() {
      parts.forEach(function (el) { el.textContent = ''; });
      cites.forEach(function (c) { c.style.opacity = '0'; c.classList.remove('pop'); });
      mark.classList.remove('marking');
      mark.style.backgroundSize = '0% 100%';
    }
    function cite(c) {
      c.style.opacity = '1';
      void c.offsetWidth; // restart the animation
      c.classList.add('pop');
    }
    async function loop() {
      for (;;) {
        reset();
        answer.classList.add('typing');
        await sleep(900);
        await type(parts[0], texts[0]);
        cite(cites[0]);
        mark.style.backgroundSize = '';
        mark.classList.add('marking');
        await sleep(350);
        await type(parts[1], texts[1]);
        cite(cites[1]);
        await sleep(250);
        await type(parts[2], texts[2]);
        answer.classList.remove('typing');
        await sleep(5200);
        while (document.hidden) await sleep(1000);
      }
    }
    loop();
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
        card.style.transform = 'translateZ(' + radius + 'px) rotateY(' + a + 'deg) translateZ(' + (-radius) + 'px)';
        card.style.opacity = String(off < 50 ? 1 : Math.max(0, 1 - (off - 50) / 28));
        card.style.filter = 'brightness(' + (0.55 + 0.45 * Math.max(0, cos)).toFixed(3) + ')';
        card.style.zIndex = String(200 - Math.round(off));
        card.style.visibility = off > 80 ? 'hidden' : 'visible';
        if (!card.dataset.copy) card.setAttribute('aria-hidden', off > step / 2 ? 'true' : 'false');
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

  document.addEventListener('DOMContentLoaded', function () {
    reveals();
    copyButtons();
    liveAnswer();
    wheel();
    wordmark();
  });
})();
