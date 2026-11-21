(() => {
  'use strict';
  const allowed = new Set(['midnight', 'ocean', 'emerald', 'violet', 'pearl']);
  const themeColors = { midnight:'#080808', ocean:'#07131e', emerald:'#07140f', violet:'#110d1b', pearl:'#f2f5f8' };
  const apply = id => {
    if (!allowed.has(id)) id = 'midnight';
    document.documentElement.setAttribute('data-app-theme', id);
    const colorMeta = document.querySelector('meta[name="theme-color"]');
    if (colorMeta) colorMeta.setAttribute('content', themeColors[id]);
    try { localStorage.setItem('marzouqiflix-theme', id); } catch (_) {}
    document.dispatchEvent(new CustomEvent('marzouqiflix:themechange', { detail: { themeId: id } }));
    return id;
  };
  window.MarzouqiTheme = { apply, allowed };
  try {
    const saved = localStorage.getItem('marzouqiflix-theme');
    if (allowed.has(saved)) apply(saved);
  } catch (_) {}
  fetch('/api/theme', { cache: 'no-store', credentials: 'same-origin' })
    .then(response => response.ok ? response.json() : null)
    .then(data => { if (data && allowed.has(data.theme_id)) apply(data.theme_id); })
    .catch(() => {});
})();
