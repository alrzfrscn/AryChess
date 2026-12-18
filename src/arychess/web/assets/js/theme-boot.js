/* Resolve the saved Light/Dark/System mode before first paint (CSP-safe, blocking). */
(function () {
  var root = document.documentElement;
  var mode = "system";
  try {
    mode = localStorage.getItem("aryChess.uiTheme") || "system";
  } catch (e) {}
  if (mode !== "light" && mode !== "dark" && mode !== "system") mode = "system";
  var dark =
    mode === "dark" ||
    (mode === "system" &&
      window.matchMedia &&
      window.matchMedia("(prefers-color-scheme: dark)").matches);
  root.classList.toggle("dark", dark);
  root.dataset.themeMode = mode;
  document.querySelector('meta[name="color-scheme"]').setAttribute("content", dark ? "dark" : "light");
  document.querySelector('meta[name="theme-color"]').setAttribute("content", dark ? "#0b0e0d" : "#f5f5f0");
})();
