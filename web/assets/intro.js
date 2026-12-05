/* cinematic intro: once per browser session, home page only, tap to skip */
(function () {
  try {
    var home = /(^|\/)(index\.html)?$/.test(location.pathname);
    if (!home || sessionStorage.getItem("vs_intro2")) return;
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
  document.documentElement.classList.remove("intro-pending");   // the intro now covers the page
  var done = false;
  function end() {
    if (done) return; done = true;
    try { sessionStorage.setItem("vs_intro2", "1"); } catch (e) {}   // counted as seen only once it has really played
    el.classList.add("open");
    setTimeout(function () { el.remove(); document.documentElement.classList.remove("intro-lock"); }, 1000);
  }
  el.addEventListener("click", end);
  setTimeout(end, 4600);
})();

