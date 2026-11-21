(() => {
  'use strict';

  const path = window.location.pathname;
  const isBrowsePage = path === '/' || path === '/latest' || path === '/series' || /^\/category\/\d+\/?$/.test(path);
  if (!isBrowsePage) return;

  const marker = document.getElementById('contentRevisionMarker');
  let revision = marker ? String(marker.dataset.revision || '') : '';
  if (!revision) return;

  let bannerShown = false;
  let requestInFlight = false;

  const style = document.createElement('style');
  style.textContent = `
    .content-refresh-banner{position:fixed;z-index:2000;top:max(12px,env(safe-area-inset-top));left:50%;transform:translateX(-50%);width:min(560px,calc(100% - 24px));display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;border:1px solid rgba(255,159,28,.42);border-radius:12px;background:#151d26;color:#fff;box-shadow:0 10px 32px rgba(0,0,0,.45);direction:rtl;font:600 14px/1.45 system-ui,sans-serif}
    .content-refresh-banner button{flex:0 0 auto;border:0;border-radius:8px;padding:9px 12px;background:#ff9f1c;color:#151515;font:700 13px/1.2 system-ui,sans-serif;cursor:pointer}
    .content-refresh-banner .content-refresh-dismiss{padding:4px 7px;background:transparent;color:#ddd;font-size:18px}
    @media(max-width:420px){.content-refresh-banner{font-size:12px;padding:9px 10px;gap:7px}.content-refresh-banner button{padding:8px 9px;font-size:12px}}
  `;
  document.head.appendChild(style);

  function showBanner() {
    if (bannerShown || document.getElementById('contentRefreshBanner')) return;
    bannerShown = true;
    const banner = document.createElement('div');
    banner.id = 'contentRefreshBanner';
    banner.className = 'content-refresh-banner';
    banner.setAttribute('role', 'status');
    banner.setAttribute('aria-live', 'polite');

    const text = document.createElement('span');
    text.textContent = 'تم تحديث مكتبة المحتوى. حدّث القائمة لرؤية أحدث التغييرات.';
    const refresh = document.createElement('button');
    refresh.type = 'button';
    refresh.textContent = 'تحديث الآن';
    refresh.addEventListener('click', () => window.location.reload());
    const dismiss = document.createElement('button');
    dismiss.type = 'button';
    dismiss.className = 'content-refresh-dismiss';
    dismiss.textContent = '×';
    dismiss.setAttribute('aria-label', 'إخفاء التنبيه');
    dismiss.addEventListener('click', () => banner.remove());

    banner.append(text, refresh, dismiss);
    document.body.appendChild(banner);
  }

  async function checkForChanges() {
    if (requestInFlight || document.visibilityState !== 'visible') return;
    requestInFlight = true;
    try {
      const response = await fetch('/api/content/revision', {
        method: 'GET', credentials: 'same-origin', cache: 'no-store',
        headers: { Accept: 'application/json' }
      });
      if (!response.ok) return;
      const data = await response.json();
      const nextRevision = String(data.revision || '');
      if (nextRevision && nextRevision !== revision) showBanner();
    } catch (_) {
      // Browsing and offline mode continue normally if the update check is unavailable.
    } finally {
      requestInFlight = false;
    }
  }

  window.setTimeout(checkForChanges, 15000);
  window.setInterval(checkForChanges, 30000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') checkForChanges();
  });
})();
