(() => {
  'use strict';
  const isStandalone = () => (
    typeof window.matchMedia === 'function' && window.matchMedia('(display-mode: standalone)').matches
  ) || window.navigator.standalone === true;
  const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
  let installPrompt = null;
  let serviceWorkerReady = null;
  let pushConfig = null;

  const installButton = document.createElement('button');
  installButton.type = 'button';
  installButton.id = 'pwa-install-button';
  installButton.className = 'pwa-install-button';
  installButton.setAttribute('aria-label', 'تثبيت MarzouqiFlix على الجهاز');
  installButton.innerHTML = '<span aria-hidden="true">＋</span><span>تثبيت التطبيق</span>';
  installButton.hidden = true;
  document.body.appendChild(installButton);

  const notificationButton = document.createElement('button');
  notificationButton.type = 'button';
  notificationButton.id = 'pwa-notification-button';
  notificationButton.className = 'pwa-install-button pwa-notification-button';
  notificationButton.setAttribute('aria-label', 'تفعيل إشعارات MarzouqiFlix');
  notificationButton.innerHTML = '<span aria-hidden="true">◉</span><span>تفعيل الإشعارات</span>';
  notificationButton.hidden = true;
  document.body.appendChild(notificationButton);

  const showInstallButton = () => { if (!isStandalone()) installButton.hidden = false; };
  const urlBase64ToUint8Array = value => {
    const normalized = String(value || '').trim();
    if (!normalized || !/^[A-Za-z0-9_-]+={0,2}$/.test(normalized)) throw new Error('مفتاح VAPID العام غير صالح.');
    const padding = '='.repeat((4 - normalized.length % 4) % 4);
    const raw = window.atob((normalized + padding).replace(/-/g, '+').replace(/_/g, '/'));
    const result = Uint8Array.from([...raw].map(char => char.charCodeAt(0)));
    if (result.length !== 65) throw new Error('طول مفتاح VAPID العام غير صالح.');
    return result;
  };
  const isPushSubscriptionRetrievalError = error => /(?:retrieving|retrieve|retrieval).{0,24}push.{0,24}subscription/i.test(String(error?.message || ''));
  const pushSubscriptionRecoveryMessage = 'تعذر استعادة اشتراك Push المحفوظ في هذا المتصفح. امسح بيانات الموقع لهذا العنوان، بما فيها Service Worker، ثم أغلق التطبيق وكل تبويباته وافتحه مجدداً وأعد الاشتراك.';

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      serviceWorkerReady = navigator.serviceWorker.register('/service-worker.js', { scope: '/' }).catch(error => {
        console.warn('تعذر تسجيل Service Worker:', error);
        return null;
      });
      setupPush();
    }, { once: true });
  }
  window.addEventListener('online', () => {
    if (!('serviceWorker' in navigator)) return;
    const refresh = registration => {
      if (!registration) return;
      registration.update().catch(() => {});
      const worker = registration.active || registration.waiting || registration.installing;
      if (worker) worker.postMessage({ type: 'refresh-shell' });
    };
    (serviceWorkerReady || navigator.serviceWorker.ready).then(refresh).catch(() => {});
  });
  window.addEventListener('beforeinstallprompt', event => { event.preventDefault(); installPrompt = event; showInstallButton(); });
  window.addEventListener('appinstalled', () => { installPrompt = null; installButton.hidden = true; });
  if (isMobile && !isStandalone()) showInstallButton();
  if (isMobile && !window.isSecureContext) {
    notificationButton.hidden = false;
    notificationButton.innerHTML = '<span aria-hidden="true">◉</span><span>الإشعارات تحتاج HTTPS</span>';
  }

  async function setupPush() {
    if (!('Notification' in window) || !('PushManager' in window) || !('serviceWorker' in navigator)) return;
    try {
      const response = await fetch('/api/push/config', { credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) return;
      pushConfig = await response.json();
      if (!pushConfig.enabled || !pushConfig.public_key) return;
      const registration = await (serviceWorkerReady || navigator.serviceWorker.ready);
      if (!registration) return;
      notificationButton.hidden = false;
      try {
        const subscription = await registration.pushManager.getSubscription();
        notificationButton.hidden = Boolean(subscription);
      } catch (error) {
        console.warn('تعذر استعادة اشتراك Push المحفوظ:', error);
      }
    } catch (error) { console.warn('تعذر تهيئة واجهة Push:', error); }
  }

  installButton.addEventListener('click', async () => {
    if (installPrompt) {
      const promptEvent = installPrompt;
      installPrompt = null;
      promptEvent.prompt();
      try { if ((await promptEvent.userChoice)?.outcome === 'accepted') installButton.hidden = true; } catch (_) {}
      return;
    }
    if (/iPhone|iPad|iPod/i.test(navigator.userAgent)) {
      alert('لإضافة التطبيق على iPhone أو iPad: افتح الصفحة في Safari، اضغط زر المشاركة، ثم اختر «إضافة إلى الشاشة الرئيسية».');
      return;
    }
    const secure = location.protocol === 'https:' || ['localhost', '127.0.0.1'].includes(location.hostname);
    alert(secure ? 'افتح قائمة المتصفح ثم اختر «تثبيت التطبيق» أو «إضافة إلى الشاشة الرئيسية».' : 'يلزم تشغيل الموقع عبر HTTPS لتثبيته كتطبيق.');
  });

  notificationButton.addEventListener('click', async () => {
    if (!window.isSecureContext) {
      alert('تعمل صفحات التطبيق عبر HTTP، لكن إشعارات النظام وPush يفرض المتصفح تشغيل الموقع عبر HTTPS بشهادة موثوقة. يمكن استخدام تنبيهات الصفحة ما دامت مفتوحة.');
      return;
    }
    notificationButton.disabled = true;
    try {
      // Call the permission API before any await so the user's tap remains a trusted activation.
      const permissionRequest = Notification.requestPermission();
      const permission = await permissionRequest;
      if (permission !== 'granted') throw new Error('لم يتم السماح بالإشعارات من المتصفح.');
      if (!pushConfig || !pushConfig.enabled || !pushConfig.public_key) {
        const response = await fetch('/api/push/config', { credentials: 'same-origin', cache: 'no-store' });
        if (!response.ok) throw new Error('تعذر التحقق من إعداد الإشعارات على الخادم.');
        pushConfig = await response.json();
      }
      if (!pushConfig.enabled || !pushConfig.public_key) throw new Error('الإشعارات غير مهيأة على الخادم.');
      const registration = await (serviceWorkerReady || navigator.serviceWorker.ready);
      if (!registration) throw new Error('تعذر تشغيل خدمة التطبيق على هذا الجهاز.');
      let subscription;
      try {
        subscription = await registration.pushManager.getSubscription();
        if (!subscription) subscription = await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(pushConfig.public_key),
        });
      } catch (error) {
        if (isPushSubscriptionRetrievalError(error)) throw new Error(pushSubscriptionRecoveryMessage);
        throw error;
      }
      const response = await fetch('/api/push/subscribe', {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify(subscription),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || 'تعذر حفظ اشتراك الإشعارات.');
      notificationButton.hidden = true;
      alert('تم تسجيل الاشتراك على هذا المتصفح. لم يُختبر وصول إشعار إلى الهاتف بعد.');
    } catch (error) {
      alert(error.message || 'تعذر تفعيل الإشعارات.');
    } finally {
      notificationButton.disabled = false;
    }
  });
})();
