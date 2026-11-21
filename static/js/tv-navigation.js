(() => {
  'use strict';

  const userAgent = String(navigator.userAgent || '').toLowerCase();
  const tvUserAgent = /(smart[- ]?tv|smarttv|hbbtv|tizen|webos|bravia|android tv|google tv|netcast|appletv|aftb)/i.test(userAgent);
  const search = typeof URLSearchParams === 'function'
    ? new URLSearchParams(window.location.search)
    : { get: name => (window.location.search.match(new RegExp('[?&]' + name + '=([^&]*)')) || [])[1] || null };
  let manualTvMode = false;
  try {
    if (search.get('tv') === '1') localStorage.setItem('marzouqiflix.tv-mode', '1');
    if (search.get('tv') === '0') localStorage.removeItem('marzouqiflix.tv-mode');
    manualTvMode = localStorage.getItem('marzouqiflix.tv-mode') === '1';
  } catch (_) {
    manualTvMode = search.get('tv') === '1';
  }

  const largeCoarseScreen = typeof window.matchMedia === 'function' &&
    window.matchMedia('(min-width: 1200px) and (min-height: 650px) and (pointer: coarse)').matches;
  if (!tvUserAgent && !manualTvMode && !largeCoarseScreen) return;

  document.documentElement.classList.add('tv-mode');
  const tvStylesheet = document.createElement('link');
  tvStylesheet.rel = 'stylesheet';
  tvStylesheet.href = '/static/css/tv-mode.css?v=20261030-tv1';
  document.head.appendChild(tvStylesheet);

  const focusableSelector = [
    'a[href]', 'button:not([disabled])', 'input:not([disabled])',
    'select:not([disabled])', 'textarea:not([disabled])', 'video[controls]', 'audio[controls]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  function isVisible(element) {
    if (!(element instanceof HTMLElement) || element.matches(':disabled')) return false;
    if (element.closest('[hidden], [inert], [aria-hidden="true"]')) return false;
    const style = window.getComputedStyle(element);
    if (style.display === 'none' || style.visibility === 'hidden' || style.pointerEvents === 'none') return false;
    const rect = element.getBoundingClientRect();
    return rect.width > 1 && rect.height > 1 && element.getClientRects().length > 0;
  }

  function isNativeControl(element) {
    return Boolean(element.closest('input, textarea, select, video, audio, iframe, [contenteditable="true"]'));
  }

  function visibleControls() {
    return Array.from(document.querySelectorAll(focusableSelector)).filter(isVisible);
  }

  function focusElement(element) {
    try { element.focus({ preventScroll: true }); } catch (_) { element.focus(); }
    try { element.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'auto' }); }
    catch (_) { element.scrollIntoView(false); }
  }

  function focusInDirection(origin, direction) {
    const current = origin.getBoundingClientRect();
    const cx = current.left + current.width / 2;
    const cy = current.top + current.height / 2;
    let best = null;
    let bestScore = Infinity;

    for (const candidate of visibleControls()) {
      if (candidate === origin || origin.contains(candidate) || candidate.contains(origin)) continue;
      const rect = candidate.getBoundingClientRect();
      const x = rect.left + rect.width / 2;
      const y = rect.top + rect.height / 2;
      const forward = direction === 'right' ? x - cx
        : direction === 'left' ? cx - x
        : direction === 'down' ? y - cy
        : cy - y;
      if (forward <= 4) continue;
      const cross = direction === 'right' || direction === 'left' ? Math.abs(y - cy) : Math.abs(x - cx);
      const score = forward + cross * 2.1 + (cross * cross) / Math.max(forward, 24);
      if (score < bestScore) { bestScore = score; best = candidate; }
    }

    if (!best) return false;
    focusElement(best);
    return true;
  }

  document.addEventListener('keydown', event => {
    const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const modal = document.querySelector('[role="dialog"]:not([hidden]), .modal.show, .match-modal-backdrop:not([hidden])');
    const key = event.key || ({ 37: 'ArrowLeft', 38: 'ArrowUp', 39: 'ArrowRight', 40: 'ArrowDown', 8: 'Backspace', 13: 'Enter', 23: 'Select', 66: 'Select' }[event.keyCode] || '');
    const isBack = ['Escape', 'Backspace', 'BrowserBack', 'GoBack'].indexOf(key) !== -1 || event.keyCode === 10009 || event.keyCode === 461;

    if (isBack && modal) {
      const close = modal.querySelector('[aria-label*="إغلاق"], [aria-label*="Close"], .close, .match-dialog-close, button');
      if (close instanceof HTMLElement) {
        event.preventDefault();
        close.click();
        return;
      }
    }

    if (isNativeControl(active)) return;
    if (['Select', 'Accept', 'OK'].indexOf(key) !== -1 && active && active.matches(focusableSelector)) {
      event.preventDefault();
      active.click();
      return;
    }
    const directions = { ArrowRight: 'right', ArrowLeft: 'left', ArrowDown: 'down', ArrowUp: 'up' };
    const direction = directions[key];
    if (!direction) return;

    const origin = active && active !== document.body && isVisible(active) ? active : null;
    if (origin && focusInDirection(origin, direction)) {
      event.preventDefault();
      return;
    }
    if (!origin) {
      const controls = visibleControls();
      if (controls.length) {
        focusElement(controls[0]);
        event.preventDefault();
      }
    }
  }, true);

  window.addEventListener('load', () => {
    if (document.activeElement === document.body) {
      const first = visibleControls()[0];
      if (first) focusElement(first);
    }
  }, { once: true });
})();
