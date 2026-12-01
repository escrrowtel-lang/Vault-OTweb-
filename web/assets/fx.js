/* Visual effects: scroll progress, reveal-on-scroll, animated counters, card spotlight, back-to-top. No dependencies. */
(function () {
  var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var bar = document.createElement("div"); bar.className = "progress"; document.body.appendChild(bar);
  var up = document.createElement("button"); up.className = "totop"; up.type = "button"; up.setAttribute("aria-label", "Back to top"); up.textContent = "↑";
  up.onclick = function () { window.scrollTo({ top: 0, behavior: reduce ? "auto" : "smooth" }); };
  document.body.appendChild(up);
  var tick = false;
  window.addEventListener("scroll", function () {
    if (tick) return; tick = true;
    requestAnimationFrame(function () {
      var h = document.documentElement, max = h.scrollHeight - h.clientHeight;
      bar.style.transform = "scaleX(" + (max > 0 ? Math.min(1, h.scrollTop / max) : 0) + ")";
      up.classList.toggle("show", h.scrollTop > 700);
      tick = false;
    });
  }, { passive: true });

  function reveal() {
    var els = document.querySelectorAll(".rv:not(.in)");
    if (!("IntersectionObserver" in window) || reduce) { els.forEach(function (e) { e.classList.add("in"); }); return; }
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (x) { if (x.isIntersecting) { x.target.classList.add("in"); io.unobserve(x.target); } });
    }, { threshold: 0.12, rootMargin: "0px 0px -40px 0px" });
    els.forEach(function (e) { io.observe(e); });
  }
  function counters() {
    document.querySelectorAll(".stat b:not([data-done])").forEach(function (b) {
      var m = /^(\D*)(\d+(?:\.\d+)?)(.*)$/.exec(b.textContent.trim());
      b.dataset.done = "1";
      if (!m || reduce) return;
      var pre = m[1], end = parseFloat(m[2]), post = m[3], dec = (m[2].split(".")[1] || "").length, t0 = null;
      function step(t) {
        if (t0 === null) t0 = t;
        var p = Math.min(1, (t - t0) / 900), e = 1 - Math.pow(1 - p, 3);
        b.textContent = pre + (end * e).toFixed(dec) + post;
        if (p < 1) requestAnimationFrame(step);
      }
      b.textContent = pre + (0).toFixed(dec) + post;
      requestAnimationFrame(step);
    });
  }
  document.addEventListener("pointermove", function (e) {
    var c = e.target.closest && e.target.closest(".card,.pcard,.feat,.stat");
    if (!c) return;
    var r = c.getBoundingClientRect();
    c.style.setProperty("--mx", (e.clientX - r.left) + "px"); c.style.setProperty("--my", (e.clientY - r.top) + "px");
  }, { passive: true });
  reveal(); setTimeout(reveal, 600); setTimeout(function () { reveal(); counters(); }, 1200);
  new MutationObserver(function () { reveal(); counters(); }).observe(document.body, { childList: true, subtree: true });

  /* ---- confetti (after a successful order) ---- */
  window.Fx = window.Fx || {};
  window.Fx.confetti = function () {
    if (reduce) return;
    var c = document.createElement("canvas"); c.className = "confetti";
    c.width = innerWidth; c.height = innerHeight; document.body.appendChild(c);
    var x = c.getContext("2d"), cols = ["#1d6fe8", "#38bdf8", "#22c55e", "#fbbf24", "#a78bfa", "#fb7185"], P = [];
    for (var i = 0; i < 120; i++) P.push({ x: innerWidth / 2, y: innerHeight * 0.35, vx: (Math.random() - 0.5) * 14, vy: Math.random() * -13 - 3, s: 5 + Math.random() * 6, r: Math.random() * 6, vr: (Math.random() - 0.5) * 0.4, c: cols[i % cols.length] });
    var t0 = null;
    (function f(t) {
      if (t0 === null) t0 = t;
      x.clearRect(0, 0, c.width, c.height);
      P.forEach(function (p) { p.vy += 0.35; p.x += p.vx; p.y += p.vy; p.r += p.vr; x.save(); x.translate(p.x, p.y); x.rotate(p.r); x.fillStyle = p.c; x.fillRect(-p.s / 2, -p.s / 3, p.s, p.s * 0.6); x.restore(); });
      if (t - t0 < 2600) requestAnimationFrame(f); else c.remove();
    })(performance.now());
  };

  /* ---- quick search: press / or Ctrl+K anywhere ---- */
  var cache = null;
  function esc(v) { return String(v).replace(/[&<>"']/g, function (m) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]; }); }
  function openSearch() {
    if (document.querySelector(".qs") || !window.Core) return;
    var o = document.createElement("div"); o.className = "qs";
    o.innerHTML = '<div class="qs-box" role="dialog" aria-label="Quick search"><input id="qs-i" type="search" placeholder="Search products and categories…  (Esc to close)" autocomplete="off"><div id="qs-r" class="qs-r"></div><div class="qs-f"><span>↑↓ to move</span><span>Enter to open</span><span>Esc to close</span></div></div>';
    document.body.appendChild(o);
    var inp = o.querySelector("#qs-i"), res = o.querySelector("#qs-r"), items = [], sel = 0;
    var close = function () { o.remove(); document.removeEventListener("keydown", key, true); };
    function paint() {
      res.innerHTML = items.length ? items.map(function (x, i) { return '<a class="qs-it' + (i === sel ? " on" : "") + '" href="' + x.href + '"><b>' + esc(x.name) + "</b><small>" + esc(x.cat) + "</small><em>" + x.price + "</em></a>"; }).join("") : '<div class="qs-e">No matches</div>';
    }
    function find(q) {
      q = q.trim().toLowerCase(); var out = [];
      (cache || []).forEach(function (c) { c.products.forEach(function (p) {
        if (!q || (p.name + " " + c.name).toLowerCase().indexOf(q) > -1) {
          var lo = Math.min.apply(null, p.variations.map(function (v) { return v.price; }));
          out.push({ name: p.name, cat: c.name, price: Core.money(lo), href: "plans.html?q=" + encodeURIComponent(p.name) });
        }
      }); });
      items = out.slice(0, 8); sel = 0; paint();
    }
    function key(e) {
      if (e.key === "Escape") { e.preventDefault(); close(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(items.length - 1, sel + 1); paint(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(0, sel - 1); paint(); }
      else if (e.key === "Enter" && items[sel]) { location.href = items[sel].href; }
    }
    document.addEventListener("keydown", key, true);
    o.addEventListener("mousedown", function (e) { if (e.target === o) close(); });
    inp.addEventListener("input", function () { find(inp.value); });
    inp.focus();
    (cache ? Promise.resolve(cache) : Core.api("GET", "/api/catalog").then(function (d) { cache = d.categories || d; return cache; })).then(function () { find(inp.value); }).catch(function () { res.innerHTML = '<div class="qs-e">Could not load the catalog</div>'; });
  }
  document.addEventListener("keydown", function (e) {
    var t = e.target, typing = t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable);
    if ((e.key === "k" && (e.ctrlKey || e.metaKey)) || (e.key === "/" && !typing)) { e.preventDefault(); openSearch(); }
  });
  window.Fx.openSearch = openSearch;
})();

/* cinematic intro: once per browser session, home page only, tap to skip */
(function () {
  try {
    var home = /(^|\/)(index\.html)?$/.test(location.pathname);
    if (!home || sessionStorage.getItem("vs_intro2")) return;
    sessionStorage.setItem("vs_intro2", "1");
  } catch (e) { return; }
  if (window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  var dots = "";
  for (var k = 0; k < 18; k++) dots += '<b style="left:' + Math.round(Math.random() * 100) + "%;animation-delay:" + (Math.random() * 3).toFixed(2) + "s;animation-duration:" + (3 + Math.random() * 3).toFixed(2) + 's"></b>';
  var el = document.createElement("div");
  el.className = "intro";
  el.setAttribute("aria-hidden", "true");
  el.innerHTML =
    '<div class="in-l"></div><div class="in-r"></div><div class="in-bg"></div><div class="in-grid"></div><div class="in-dots">' + dots + "</div>" +
    '<button class="in-skip" type="button">Skip &#8250;</button>' +
    '<div class="in-c">' +
      '<div class="in-badge"><div class="in-ring"><i></i><i></i><i></i></div><img src="assets/logo.png" alt="" width="124" height="124"></div>' +
      '<div class="in-hi">Welcome to</div>' +
      '<div class="in-t">VAULT</div>' +
      '<div class="in-s"><span></span>STORE<span></span></div>' +
      '<div class="in-tag">Your trusted <em>digital subscriptions</em> marketplace</div>' +
      '<div class="in-chips"><span>&#10003; 100% Secure</span><span>&#9889; Instant Delivery</span><span>&#9742; 24/7 Support</span></div>' +
      '<div class="in-bar"><i></i></div><div class="in-load">Opening the vault&hellip;</div>' +
    "</div>";
  document.documentElement.classList.add("intro-lock");
  document.body.appendChild(el);
  var done = false;
  function end() {
    if (done) return; done = true;
    el.classList.add("open");
    setTimeout(function () { el.remove(); document.documentElement.classList.remove("intro-lock"); }, 1000);
  }
  el.addEventListener("click", end);
  setTimeout(end, 4600);
})();

/* home extras: app tile rows, hero parallax, 3D tilt, cursor glow */
(function () {
  var fine = window.matchMedia && matchMedia("(hover:hover) and (pointer:fine)").matches;
  var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var A = document.getElementById("appsA"), B = document.getElementById("appsB");
  if (A && B) {
    fetch("assets/apps/apps.json").then(function (r) { return r.json(); }).then(function (list) {
      var pick = list.filter(function (a) { return /Streaming|Music|AI Tools|Design|VPN|Gaming|Learning/.test(a.group); });
      function row(el, items) {
        var h = items.map(function (a) { return '<img src="assets/apps/' + a.slug + '.png" alt="" width="84" height="84" loading="lazy">'; }).join("");
        el.innerHTML = h + h; /* doubled for a seamless loop */
      }
      var half = Math.ceil(pick.length / 2);
      row(A, pick.slice(0, half)); row(B, pick.slice(half));
    }).catch(function () { var s = A.closest("section"); if (s) s.hidden = true; });
  }
  if (reduce) return;
  var art = document.querySelector(".hero-art");
  if (art) window.addEventListener("scroll", function () {
    var y = window.scrollY; if (y < 900) art.style.transform = "translate3d(0," + Math.round(y * 0.22) + "px,0) scale(1.06)";
  }, { passive: true });
  if (!fine) return;
  var glow = document.createElement("div"); glow.className = "cur-glow"; document.body.appendChild(glow);
  document.addEventListener("pointermove", function (e) { glow.style.transform = "translate(" + (e.clientX - 200) + "px," + (e.clientY - 200) + "px)"; glow.style.opacity = 1; });
  document.addEventListener("pointermove", function (e) {
    var t = e.target.closest && e.target.closest(".feat,.step,.g-cats>*,.pv-row");
    document.querySelectorAll(".tilt-on").forEach(function (n) { if (n !== t) { n.classList.remove("tilt-on"); n.style.transform = ""; } });
    if (!t) return;
    var r = t.getBoundingClientRect(), x = (e.clientX - r.left) / r.width - .5, y = (e.clientY - r.top) / r.height - .5;
    t.classList.add("tilt-on");
    t.style.transform = "perspective(700px) rotateX(" + (-y * 7).toFixed(2) + "deg) rotateY(" + (x * 9).toFixed(2) + "deg) translateY(-3px)";
  });
})();
