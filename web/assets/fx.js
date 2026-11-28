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
})();
