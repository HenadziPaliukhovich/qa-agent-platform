// Loaded before the page is drawn, so a chosen theme does not flash.
(() => {
  const theme = localStorage.getItem('theme');
  if (theme) document.documentElement.dataset.theme = theme;
})();
