/* Applies the saved colour theme before first paint (light by default, or the OS preference). */
(function () {
  var t = null;
  try { t = localStorage.getItem("vs_theme"); } catch (e) {}
  if (!t) t = "dark"; // dark is the default look; the toggle in the header switches to light
  if (t === "dark") document.documentElement.setAttribute("data-theme", "dark");
})();

/* Home page intro: hide the page from the very first paint so the intro never starts "in the middle" of an already visible page. */
(function () {
  try {
    if (/(^|\/)(index\.html)?$/.test(location.pathname) && !sessionStorage.getItem("vs_intro2") && !(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches)) {
      document.documentElement.classList.add("intro-pending");
      setTimeout(function () { document.documentElement.classList.remove("intro-pending"); }, 6000); // safety: never keep the page hidden
    }
  } catch (e) {}
})();
