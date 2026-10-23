/* Applies the saved light/dark choice before first paint. Without a saved choice the page
 * follows the operating system (prefers-color-scheme). */
(function () {
  var theme = null;
  try {
    theme = localStorage.getItem('sentinel.theme');
  } catch (e) {
    /* storage unavailable: follow the system theme */
  }
  if (theme === 'light' || theme === 'dark') {
    document.documentElement.setAttribute('data-theme', theme);
  }
})();
