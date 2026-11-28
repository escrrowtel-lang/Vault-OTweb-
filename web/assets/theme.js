/* Applies the saved colour theme before first paint (light by default, or the OS preference). */
(function () {
  var t = null;
  try { t = localStorage.getItem("vs_theme"); } catch (e) {}
  if (!t) t = "dark"; // dark is the default look; the toggle in the header switches to light
  if (t === "dark") document.documentElement.setAttribute("data-theme", "dark");
})();
