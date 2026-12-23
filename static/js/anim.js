/* Small dot animations. <canvas class="anim" data-anim="drone"> plays once and then rests.
   Pointing at it or tapping it plays it again. Several names ("drone tick") are shown one after another. data-play="hover" waits for the mouse.
   Nothing runs while a picture is off screen or resting, or if the device asks for less motion. */
(function () {
  "use strict";
  var W = 21, H = 17, FRAME = 1000 / 16, RED = 2;

  // Each picture: seconds it moves, and draw(t, put). put(x, y, level, colour); its last moment is its resting state.
  function art(put, x, y, rows, level) {
    rows.forEach(function (row, j) {
      for (var i = 0; i < row.length; i++) if (row[i] !== ".") put(x + i, y + j, level || 1, row[i] === "r" ? RED : 1);
    });
  }
  function line(put, x1, y1, x2, y2, fn) {
    var n = Math.max(Math.abs(x2 - x1), Math.abs(y2 - y1));
    for (var i = 0; i <= n; i++) fn(Math.round(x1 + (x2 - x1) * i / n), Math.round(y1 + (y2 - y1) * i / n), i / n);
  }
  function ease(v) { v = Math.min(1, Math.max(0, v)); return v * v * (3 - 2 * v); }

  var PICTURES = {
    drone: [4, function (t, put) {
      var y = 5 - Math.round(1.6 * Math.sin(t * Math.PI / 2)), wide = t >= 4 ? 3 : [3, 2, 1, 2][Math.floor(t * 12) % 4];
      for (var i = -wide; i <= wide; i++) { put(4 + i, y, 1); put(16 + i, y, 1); }
      art(put, 4, y + 1, ["#...........#", "#############", "...#######...", "...###r###...", "....#####....", "...#.....#...", "..##.....##.."]);
    }],
    robot: [4, function (t, put) {
      var look = t < .7 ? 0 : t < 1.5 ? -1 : t < 2.4 ? 1 : 0, shut = (t > .35 && t < .5) || (t > 2.7 && t < 2.85) || (t > 3.1 && t < 3.25);
      art(put, 4, 1, ["......r......", "......#......", ".###########.", "#...........#", "#...........#", "#...........#", "#...........#", "#...........#", "#...........#", "#...#####...#", "#...........#", ".###########."]);
      [2, 18].forEach(function (x) { put(x, 7, 1); put(x, 8, 1); });
      [7, 12].forEach(function (x) { for (var i = 0; i < 2; i++) { put(x + look + i, 7, 1); if (!shut) put(x + look + i, 6, 1); } });
    }],
    ai: [4, function (t, put) {
      var a = [[3, 4], [3, 12]], b = [[10, 2], [10, 8], [10, 14]], c = [[17, 8]], wave = (t % 1.33) / 1.33 * 26 - 3, done = t >= 4;
      function glow(x) { return done ? 0 : Math.max(0, 1 - Math.abs(x - wave) / 3); }
      function join(p, q) { p.forEach(function (m) { q.forEach(function (n) { line(put, m[0], m[1], n[0], n[1], function (x, y) { put(x, y, .3 + .7 * glow(x)); }); }); }); }
      join(a, b); join(b, c);
      a.concat(b, c).forEach(function (n) {
        var on = done || glow(n[0]) > .2 ? 1 : .55, colour = n[0] === 17 ? RED : 1;
        art(function (x, y) { put(x, y, on, colour); }, n[0] - 1, n[1] - 1, [".#.", "###", ".#."]);
      });
    }],
    code: [3.6, function (t, put) {
      var typed = Math.floor((t - .3) / .45) + 1, i;
      for (i = 0; i < 9; i++) {
        var d = Math.abs(i - 4), s = Math.round((8 - i) / 2);
        if (typed > 0) { put(1 + d, 3 + i, 1); put(2 + d, 3 + i, 1); }
        if (typed > 1) { put(8 + s, 3 + i, 1); }
        if (typed > 2) { put(19 - d, 3 + i, 1); put(18 - d, 3 + i, 1); }
      }
      if (t >= 3.6 || t < 1.7 || Math.floor(t * 2.5) % 2) for (i = 0; i < 4; i++) put([1, 8, 15, 15][Math.max(0, Math.min(3, typed))] + i, 14, 1, RED);
    }],
    lock: [3.8, function (t, put) {
      var up = t < .7 ? 2 : t < .85 ? 1 : 0, scan = t > 1.2 && t < 3.4 ? 5 + Math.round(10 * Math.abs(Math.sin((t - 1.2) / 2.2 * Math.PI))) : -1;
      art(put, 7, 2 - up + 1, [".#####.", "#.....#", "#.....#", "#.....#"]);
      put(7, 7 - up, 1); if (up) { put(7, 7, 1); put(7, 6, 1); } else put(13, 7, 1);
      art(function (x, y) { put(x, y, 1, x === scan ? RED : 1); }, 5, 8, ["###########", "###########", "#####.#####", "#####.#####", "#####.#####", "###########", "###########"]);
      if (t >= 3.4) for (var y = 10; y < 13; y++) put(10, y, 1, RED);
    }],
    iot: [4, function (t, put) {
      art(put, 7, 13, ["#######", "#..r..#", "#######"]);
      [3, 6, 9].forEach(function (r, i) {
        var at = (t % 1.33) / 1.33 * 4, on = t >= 4 || (at > i + .4 && at < i + 2.2) ? 1 : .22;
        for (var a = -50; a <= 50; a += 4) put(Math.round(10 + r * 1.15 * Math.sin(a * Math.PI / 180)), Math.round(12 - r * Math.cos(a * Math.PI / 180)) , on);
      });
      put(10, 11, 1, RED);
    }],
    plant: [3.6, function (t, put) {
      var grown = t / 3 * 15;
      function leaf(y, side, rows) {
        art(function (x, j) { if (grown > (14 - y) + 1 + (6 - x) * .7) put(side < 0 ? 4 + x - 1 : 17 - x, y - 2 + j, 1); }, 0, 0, rows);
      }
      art(put, 5, 15, ["###########"]);
      for (var y = 14; y > 3; y--) if (grown > 14 - y) put(10, y, 1);
      leaf(12, -1, [".###..", "#####.", "..####"]); leaf(9, 1, [".###..", "#####.", "..####"]); leaf(6, -1, ["..##..", ".####.", "...###"]);
      if (grown > 11) art(put, 9, 2, [".r.", "rrr", ".r."]);
    }],
    mask: [3.6, function (t, put) {
      var smile = ease((t - 1) / .9);
      art(put, 3, 1, ["###############", "#.............#", "#.............#", "#.............#", "#.............#", "#.............#", "#.............#", "#.............#", "#.............#", ".#...........#.", ".#...........#.", "..#.........#..", "...##.....##...", ".....#####....."]);
      [6, 12].forEach(function (x) { put(x, 5, 1); put(x + 1, smile > .5 ? 4 : 5, 1); put(x + 2, 5, 1); if (smile <= .5) put(x + 1, 6, 1); });
      for (var x = -4; x <= 4; x++) { var bend = (x * x / 16) * 3; put(10 + x, Math.round((8 + bend) * (1 - smile) + (11 - bend) * smile), 1, RED); }
    }],
    dots: [4, function (t, put) {
      for (var y = 0; y < H; y++) for (var x = 0; x < W; x++) {
        var d = Math.sqrt((x - 10) * (x - 10) + (y - 8) * (y - 8));
        if (d < 8.4) put(x, y, d < .5 ? 1 : Math.max(.08, .5 + .5 * Math.cos(d * 1.55 - t * Math.PI)), d < .5 ? RED : 1);
      }
    }],
    tick: [1, function (t, put) {
      var n = 0;
      function step(x, y) { if (n++ < t * 26) { put(x, y, 1); put(x, y + 1, 1); put(x, y + 2, 1); } }
      line(put, 4, 7, 8, 11, step); line(put, 9, 10, 17, 2, step);
    }]
  };

  var still = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;

  function Player(canvas) {
    var names = canvas.dataset.anim.split(" ").filter(function (n) { return PICTURES[n]; });
    if (!names.length) names = ["dots"];
    var ctx = canvas.getContext("2d"), dark = !!canvas.closest(".dark"), hold = names.length > 1 ? .5 : 0;
    var level = new Float32Array(W * H), colour = new Uint8Array(W * H), want = new Float32Array(W * H), next = new Uint8Array(W * H);
    var at = 0, clock = 0, last = 0, timer = 0, visible = false, finished = false;

    function target(name, t, mask) {
      PICTURES[name][1](Math.min(t, PICTURES[name][0]), function (x, y, v, c) {
        var i = y * W + x;
        if (x >= 0 && x < W && y >= 0 && y < H && (!mask || mask(x, y))) { want[i] = v; next[i] = c || 1; }
      });
    }
    function paint(speed) {
      var w = canvas.width, cell = w / W, i;
      ctx.clearRect(0, 0, w, canvas.height);
      for (i = 0; i < level.length; i++) {
        level[i] += (want[i] - level[i]) * speed;
        if (want[i]) colour[i] = next[i];
        var x = (i % W + .5) * cell, y = (Math.floor(i / W) + .5) * cell, v = level[i];
        ctx.beginPath(); ctx.arc(x, y, cell * .15, 0, 7); ctx.fillStyle = dark ? "#38383c" : "#dedee3"; ctx.fill();
        if (v > .03) {
          ctx.globalAlpha = Math.min(1, v * 1.1);
          ctx.beginPath(); ctx.arc(x, y, cell * (.15 + .29 * v), 0, 7);
          ctx.fillStyle = colour[i] === RED ? (dark ? "#ff3b43" : "#d71921") : dark ? "#fff" : "#0b0b0c"; ctx.fill();
          ctx.globalAlpha = 1;
        }
      }
    }
    function rest() { want.fill(0); target(names[names.length - 1], 99); paint(1); }
    function size() {
      var w = Math.round(canvas.clientWidth * Math.min(2, window.devicePixelRatio || 1));
      if (!w || w === canvas.width) return;
      canvas.width = w; canvas.height = Math.round(w * H / W);
      if (!timer) { if (finished || still || canvas.dataset.play === "hover") rest(); else paint(0); }
    }
    function tick(now) {
      if (!visible) { timer = 0; return; }
      timer = requestAnimationFrame(tick);
      if (now - last < FRAME - 4) return;
      clock += Math.min(.1, (now - last) / 1000); last = now;
      want.fill(0);
      // a new picture sweeps in from the top left over the one before it
      var sweep = clock / .6 * (W + H);
      if (at) target(names[at - 1], 99, function (x, y) { return x + y > sweep; });
      target(names[at], clock, at ? function (x, y) { return x + y <= sweep; } : null);
      paint(.4);
      if (clock > PICTURES[names[at]][0] + hold + (at === names.length - 1 ? .5 : 0)) {
        if (at < names.length - 1) { at++; clock = 0; }
        else { cancelAnimationFrame(timer); timer = 0; finished = true; rest(); }
      }
    }
    function run() { if (!timer && visible && !finished && !still) { last = performance.now(); timer = requestAnimationFrame(tick); } }

    this.size = size;
    this.see = function (yes) { visible = yes; if (yes && canvas.dataset.play !== "hover") run(); };
    this.replay = function () { if (timer || still) return; at = 0; clock = 0; finished = false; visible = true; run(); };
    size();
  }

  function start() {
    var all = document.querySelectorAll("canvas.anim"), players = new Map();
    if (!all.length || !window.IntersectionObserver || !window.ResizeObserver) return;
    var mouse = matchMedia("(hover: hover)").matches;
    var seen = new IntersectionObserver(function (list) { list.forEach(function (e) { players.get(e.target).see(e.isIntersecting); }); }, { threshold: .6 });
    var sized = new ResizeObserver(function (list) { list.forEach(function (e) { players.get(e.target).size(); }); });
    all.forEach(function (c) {
      if (c.dataset.play === "hover" && !mouse) delete c.dataset.play;
      var p = new Player(c), box = c.closest("a") || c;
      players.set(c, p); seen.observe(c); sized.observe(c);
      box.addEventListener("pointerenter", function (e) { if (e.pointerType === "mouse") p.replay(); });
      if (box === c) c.addEventListener("click", p.replay); else box.addEventListener("focus", p.replay);
    });
  }
  // after everything else on the page has loaded
  if (document.readyState === "complete") start(); else window.addEventListener("load", start);
})();
