// Apply the saved Appearance choice before the page paints, so there is no flash of the wrong theme.
(function () {
  try {
    var t = localStorage.getItem('cw-theme');
    if (t === 'light' || t === 'dark') document.documentElement.setAttribute('data-theme', t);
  } catch (e) { /* storage unavailable: follow the iPhone's setting */ }
})();
