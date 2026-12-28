// Theme bootstrap: runs before first paint to avoid a light flash.
// Loaded as a plain <script> from index.html so CSP script-src 'self'
// holds without inline-script hashes.
(function() {
  var t = localStorage.getItem('viswall-theme') || 'system';
  var d = t === 'dark' || (t === 'system' && matchMedia('(prefers-color-scheme: dark)').matches);
  if (d) document.documentElement.classList.add('dark');
})();
