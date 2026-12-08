(() => {
  'use strict';

  const state = { view: 'overview', contentPage: 1, contentPerPage: 25, contentTotal: 0, searchTimer: null, taskTimer: null, taskLoading: false, libraryLoading: false, tmdbConfigured: false, tmdbSource: null, appTheme: 'midnight', tmdbSyncToken: null, tmdbSyncOffset: 0, contentEditOriginal: null, liveConfig: { channels: [], matches: [] }, updatesTimer: null };
  const titles = { overview: 'نظرة عامة', libraries: 'المكتبات المحلية', content: 'فهرس الوسائط', tasks: 'حالة الفحص', updates: 'تحديثات التطبيق', homepage: 'إعدادات الصفحة الرئيسية', live: 'البث وجدول المباريات', notifications: 'الشعار والإشعارات', settings: 'إعدادات الخادم' };
  const CATEGORY_ICON_CHOICES = [['fa-folder','مجلد'],['fa-tag','وسم'],['fa-film','فيلم'],['fa-tv','تلفاز'],['fa-clapperboard','سينما'],['fa-star','نجمة'],['fa-globe','عالمي'],['fa-earth-asia','آسيا'],['fa-dragon','أنمي'],['fa-masks-theater','مسرح'],['fa-book','كتب'],['fa-book-open','قرآن وقراءة'],['fa-music','موسيقى'],['fa-gamepad','ألعاب'],['fa-fire','رائج'],['fa-heart','مفضلة'],['fa-child','عائلي']];
  const APP_THEMES = [
    { id:'midnight', name:'الليل الذهبي', bg:'#080808', panel:'#191b1f', accent:'#ff9f1c' },
    { id:'ocean', name:'المحيط الأزرق', bg:'#07131e', panel:'#163044', accent:'#43c5f1' },
    { id:'emerald', name:'الزمرد الأخضر', bg:'#07140f', panel:'#193328', accent:'#45d391' },
    { id:'violet', name:'المجرة البنفسجية', bg:'#110d1b', panel:'#2b203c', accent:'#b690ff' },
    { id:'pearl', name:'اللؤلؤ الفاتح', bg:'#f2f5f8', panel:'#ffffff', accent:'#b45c00' },
  ];
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[ch]));
  const fmtBytes = value => {
    let n = Number(value || 0);
    if (!Number.isFinite(n) || n < 0) n = 0;
    if (n < 1024) return `${n} B`;
    const units = ['KB', 'MB', 'GB', 'TB'];
    let i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < units.length - 1);
    return `${n.toFixed(n >= 10 ? 0 : 1)} ${units[i]}`;
  };
  const fmtDate = value => {
    if (!value) return 'لم يُفحص بعد';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('ar');
  };
  const contentDetailUrl = item => {
    const id = Number(item?.id);
    if (item?.group_type === 'album' && Number(item.library_id) > 0 && Number(item.subcategory_id) > 0) {
      const params = new URLSearchParams({ view: 'folders', library_id: String(item.library_id), path: String(item.collection_path || ''), open_album: '1' });
      return `/category/${Number(item.subcategory_id)}?${params.toString()}`;
    }
    return Number.isFinite(id) && id > 0 ? `/details/${id}` : '#';
  };

  async function api(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body && !(options.body instanceof FormData) && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
    const response = await fetch(url, { credentials: 'same-origin', ...options, headers });
    if (response.status === 401) {
      window.location.assign('/login');
      throw new Error('انتهت جلسة تسجيل الدخول.');
    }
    let data = {};
    try { data = await response.json(); } catch (_) {}
    if (!response.ok) {
      const detail = data.details ? `\nالتفاصيل: ${data.details}` : '';
      throw new Error(`${data.error || `تعذر إكمال الطلب (${response.status}).`}${detail}`);
    }
    return data;
  }

  function toast(message, isError = false) {
    const el = $('#toast');
    if (!el) return;
    el.textContent = message;
    el.classList.toggle('error', isError);
    el.style.display = 'block';
    clearTimeout(el._timer);
    el._timer = setTimeout(() => { el.style.display = 'none'; }, 4200);
  }

  function showView(view, updateHash = true) {
    if (!titles[view]) view = 'overview';
    state.view = view;
    $$('[data-page]').forEach(page => page.classList.toggle('active', page.dataset.page === view));
    $$('.nav-link[data-view]').forEach(link => link.classList.toggle('active', link.dataset.view === view));
    $('#topTitle').textContent = titles[view];
    if (updateHash && location.hash !== `#${view}`) history.replaceState(null, '', `#${view}`);
    if (view !== 'updates') {
      clearInterval(state.updatesTimer);
      state.updatesTimer = null;
    }
    $('#sidebar').classList.remove('open');
    $('#navOverlay').classList.remove('show');
    if (view === 'overview') loadOverview();
    if (view === 'libraries') loadLibraries();
    if (view === 'content') loadContent();
    if (view === 'tasks') loadTasks();
    if (view === 'updates') loadUpdates();
    if (view === 'homepage') loadHomepageSettings();
    if (view === 'live') loadLiveConfig();
    if (view === 'notifications') loadNotificationsView();
    if (view === 'settings') loadSettings();
  }

  async function loadIdentity() {
    try {
      const identity = await api('/api/whoami');
      const username = identity.username || 'المدير';
      $('#adminName').textContent = username;
      $('#adminInitial').textContent = username.trim().charAt(0) || 'م';
      $('#serverSideStatus').textContent = 'الخادم متصل';
      $('#serverDot').style.background = 'var(--green)';
    } catch (_) { /* api() يعيد المستخدم إلى صفحة تسجيل الدخول عند انتهاء الجلسة */ }
  }

  async function loadOverview() {
    try {
      const [stats, libraries, recent] = await Promise.all([
        api('/api/stats'), api('/api/libraries'), api('/api/content?sort_by=latest&limit=6')
      ]);
      $('#statContent').textContent = Number(stats.total_content || 0).toLocaleString('ar');
      $('#statLibraries').textContent = `${Number(stats.available_libraries || 0)} / ${Number(stats.total_libraries || 0)}`;
      $('#statLibrariesNote').textContent = stats.offline_libraries ? `${stats.offline_libraries} مسار غير متاح` : 'كل المسارات المسجلة متاحة';
      $('#statStorage').textContent = fmtBytes(stats.total_storage_bytes);
      $('#statViews').textContent = Number(stats.total_views || 0).toLocaleString('ar');
      renderOverviewLibraries(libraries);
      renderTypeBreakdown(stats.type_stats || {});
      renderRecentContent(recent, libraries);
    } catch (error) { toast(error.message, true); }
  }

  function renderOverviewLibraries(libraries) {
    const box = $('#overviewLibraries');
    if (!libraries.length) { box.innerHTML = '<div class="empty"><i class="fa-regular fa-folder-open"></i>لا توجد مكتبات مسجلة بعد.</div>'; return; }
    box.innerHTML = libraries.slice(0, 5).map(lib => `
      <div class="library-mini"><div class="library-mini-info"><div class="library-mini-name">${esc(lib.name)}</div><div class="library-mini-sub">${esc(lib.media_type)} • ${Number(lib.item_count || 0)} عنصر</div></div>
      <span class="status-pill ${lib.available ? 'online' : 'offline'}">${lib.available ? 'متاحة' : 'غير متاحة'}</span></div>`).join('');
  }

  function renderTypeBreakdown(typeStats) {
    const box = $('#typeBreakdown');
    const entries = Object.entries(typeStats).sort((a, b) => Number(b[1]) - Number(a[1]));
    if (!entries.length) { box.innerHTML = '<div class="empty"><i class="fa-solid fa-photo-film"></i>سيظهر ملخص الأنواع بعد فهرسة ملفات.</div>'; return; }
    box.innerHTML = entries.slice(0, 6).map(([name, count]) => `
      <div class="library-mini"><div class="library-mini-info"><div class="library-mini-name">${esc(name)}</div></div><span class="type-tag">${Number(count).toLocaleString('ar')} عنصر</span></div>`).join('');
  }

  function renderRecentContent(items, libraries) {
    const tbody = $('#recentContent');
    if (!items.length) { tbody.innerHTML = '<tr><td colspan="4" class="empty">لا يوجد محتوى في الفهرس بعد.</td></tr>'; return; }
    const byId = new Map(libraries.map(lib => [Number(lib.id), lib.name]));
    tbody.innerHTML = items.map(item => {
      const detailHref = contentDetailUrl(item);
      return `<tr><td><a class="item-name" href="${detailHref}">${esc(item.title)}</a><div class="item-sub">${item.year ? esc(item.year) : '—'}</div></td>
      <td><span class="type-tag">${esc(item.type)}</span></td><td>${esc(byId.get(Number(item.library_id)) || 'محتوى قديم')}</td><td>${fmtBytes(item.file_size)}</td></tr>`;
    }).join('');
  }

  async function loadCategories() {
    const select = $('#libraryCategory');
    if (!select) return;
    try {
      const categories = await api('/api/categories');
      select.replaceChildren(new Option('بدون قسم', ''));
      categories.forEach(category => {
        const option = new Option(`${Number(category.parent_id) > 0 ? '↳ ' : ''}${category.name}`, category.id);
        select.add(option);
      });
    } catch (_) { /* الأقسام اختيارية */ }
  }

  async function loadAdminCategories() {
    const box = $('#adminCategories'), parent = $('#categoryParent');
    if (!box || !parent) return;
    try {
      const categories = await api('/api/categories');
      parent.replaceChildren(new Option('قسم رئيسي', ''));
      categories.filter(c => c.parent_id == null || Number(c.parent_id) === 0).forEach(c => parent.add(new Option(c.name, c.id)));
      const parentKey = value => Number(value) > 0 ? Number(value) : null;
      box.innerHTML = categories.length ? categories.map(c => {
        const siblings = categories.filter(item => parentKey(item.parent_id) === parentKey(c.parent_id));
        const siblingIndex = siblings.findIndex(item => Number(item.id) === Number(c.id));
        const upDisabled = siblingIndex <= 0 ? 'disabled' : '';
        const downDisabled = siblingIndex >= siblings.length - 1 ? 'disabled' : '';
        const iconOptions = CATEGORY_ICON_CHOICES.map(([value, label]) => `<option value="${value}" ${value === c.icon ? 'selected' : ''}>${label}</option>`).join('');
        return `<div class="library-card"><div class="library-card-head"><div><h3><i class="fa-solid ${esc(c.icon)}" aria-hidden="true"></i> ${esc(c.name)}</h3><div class="library-meta">${Number(c.parent_id) > 0 ? 'قسم فرعي' : 'قسم رئيسي'} • معرّف ${Number(c.id)}</div></div><div class="library-actions"><button class="btn move-category" data-id="${Number(c.id)}" data-direction="up" type="button" title="تحريك لأعلى" aria-label="تحريك ${esc(c.name)} لأعلى" ${upDisabled}><i class="fa-solid fa-arrow-up"></i></button><button class="btn move-category" data-id="${Number(c.id)}" data-direction="down" type="button" title="تحريك لأسفل" aria-label="تحريك ${esc(c.name)} لأسفل" ${downDisabled}><i class="fa-solid fa-arrow-down"></i></button><button class="btn edit-category" data-id="${Number(c.id)}" data-name="${esc(c.name)}" data-parent="${Number(c.parent_id) > 0 ? Number(c.parent_id) : ''}"><i class="fa-solid fa-pen"></i> تعديل</button><button class="btn danger delete-category" data-id="${Number(c.id)}"><i class="fa-regular fa-trash-can"></i> حذف</button></div></div><div class="toolbar" style="margin-top:10px"><label for="category-icon-${Number(c.id)}">أيقونة القسم</label><select class="select category-icon-choice" id="category-icon-${Number(c.id)}">${iconOptions}</select><button class="btn save-category-icon" data-id="${Number(c.id)}" data-name="${esc(c.name)}" data-parent="${Number(c.parent_id) > 0 ? Number(c.parent_id) : ''}" type="button"><i class="fa-solid fa-floppy-disk"></i> حفظ الأيقونة</button></div></div>`;
      }).join('') : '<div class="empty">لا توجد أقسام.</div>';
      $$('.move-category').forEach(btn => btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          await api(`/api/admin/categories/${Number(btn.dataset.id)}/move`, {method:'POST', body:JSON.stringify({direction:btn.dataset.direction})});
          toast('تم تحديث ترتيب الأقسام.');
          await loadAdminCategories();
          await loadCategories();
          if (state.view === 'homepage') await loadHomepageSettings();
        } catch (error) { toast(error.message, true); }
        finally { btn.disabled = false; }
      }));
      $$('.save-category-icon').forEach(btn => btn.addEventListener('click', async () => {
        const row = btn.closest('.library-card');
        const icon = $('.category-icon-choice', row)?.value;
        btn.disabled = true;
        try {
          await api(`/api/admin/categories/${Number(btn.dataset.id)}`, {method:'PUT', body:JSON.stringify({name:btn.dataset.name, parent_id:btn.dataset.parent || null, icon})});
          toast('تم حفظ أيقونة القسم.');
          await loadAdminCategories();
          await loadCategories();
          if (state.view === 'homepage') await loadHomepageSettings();
        } catch (error) { toast(error.message, true); }
        finally { btn.disabled = false; }
      }));
      $$('.delete-category').forEach(btn => btn.addEventListener('click', async () => { if (!confirm('حذف هذا القسم؟')) return; try { await api(`/api/admin/categories/${Number(btn.dataset.id)}`, {method:'DELETE'}); toast('تم حذف القسم.'); await loadAdminCategories(); await loadCategories(); } catch (e) { toast(e.message, true); } }));
      $$('.edit-category').forEach(btn => btn.addEventListener('click', async () => { const name=prompt('الاسم الجديد:', btn.dataset.name); if (name===null || !name.trim()) return; try { await api(`/api/admin/categories/${Number(btn.dataset.id)}`, {method:'PUT', body:JSON.stringify({name:name.trim(), parent_id:btn.dataset.parent||null})}); toast('تم تعديل القسم.'); await loadAdminCategories(); await loadCategories(); } catch (e) { toast(e.message, true); } }));
    } catch (error) { box.innerHTML = `<div class="empty">${esc(error.message)}</div>`; }
  }

  async function loadLibraries() {
    if (state.libraryLoading) return;
    state.libraryLoading = true;
    try {
      const [libraries, settings] = await Promise.all([api('/api/libraries'), api('/api/admin/settings')]);
      state.tmdbConfigured = Boolean(settings.tmdb_configured);
      state.tmdbSource = settings.tmdb_source || null;
      const online = libraries.filter(lib => lib.available).length;
      $('#librarySummary').textContent = `${libraries.length} مكتبة مسجلة • ${online} متاحة على الخادم`;
      const list = $('#libraryList');
      if (!libraries.length) { list.innerHTML = '<div class="empty"><i class="fa-regular fa-folder-open"></i>لا توجد مكتبات. أضف مساراً من النموذج.</div>'; return; }
      list.innerHTML = libraries.map(lib => libraryCard(lib)).join('');
      $$('.scan-library').forEach(button => button.addEventListener('click', () => startScan(Number(button.dataset.id), button.dataset.refresh === 'true')));
      $$('.sync-sidecars').forEach(button => button.addEventListener('click', () => syncLibrarySidecars(Number(button.dataset.id), button)));
      $$('.remove-library').forEach(button => button.addEventListener('click', () => removeLibrary(Number(button.dataset.id), button.dataset.name)));
      loadTasks();
    } catch (error) { $('#librarySummary').textContent = 'تعذر تحميل المكتبات'; toast(error.message, true); }
    finally { state.libraryLoading = false; }
  }

  function libraryCard(lib) {
    const stateText = lib.available ? '<span class="status-pill online"><i class="fa-solid fa-circle-check"></i> المسار متاح</span>' : '<span class="status-pill offline"><i class="fa-solid fa-triangle-exclamation"></i> المسار غير متاح</span>';
    return `<article class="library-card" id="library-${Number(lib.id)}"><div class="library-card-head"><div><h3>${esc(lib.name)}</h3><div class="library-meta">${esc(lib.media_type)} • ${Number(lib.item_count || 0).toLocaleString('ar')} عنصر مفهرس<br>آخر فحص: ${esc(fmtDate(lib.last_scanned_at))}</div></div>${stateText}</div>
      <div class="library-root">${esc(lib.root)}</div><div class="library-actions"><button class="btn primary scan-library" data-id="${Number(lib.id)}" ${lib.available ? '' : 'disabled'}><i class="fa-solid fa-rotate"></i> فحص وجلب الناقص</button><button class="btn scan-library" data-refresh="true" data-id="${Number(lib.id)}" ${lib.available && state.tmdbConfigured ? '' : 'disabled'} title="${state.tmdbConfigured ? 'يعيد طلب بيانات TMDb لكل عنصر فيديو' : 'أضف مفتاح TMDb من الإعدادات أولاً'}"><i class="fa-solid fa-arrows-rotate"></i> تحديث TMDb</button><button class="btn sync-sidecars" data-id="${Number(lib.id)}" ${lib.available ? '' : 'disabled'} title="تحديث ملفات metadata والملصقات الجانبية دون إعادة الفهرسة"><i class="fa-regular fa-file-lines"></i> مزامنة metadata</button><button class="btn danger remove-library" data-id="${Number(lib.id)}" data-name="${esc(lib.name)}"><i class="fa-regular fa-trash-can"></i> إزالة من الفهرس</button></div></article>`;
  }

  async function syncLibrarySidecars(id, button) {
    if (!window.confirm('سيتم إنشاء/تحديث JSON والملصقات المحلية الجانبية لهذه المكتبة فقط. لن يعاد فحص الملفات أو نقل/حذف أي فيديو. متابعة؟')) return;
    if (button) button.disabled = true;
    try {
      const result = await api(`/api/libraries/${id}/sync-sidecars`, { method: 'POST', body: JSON.stringify({}) });
      const stats = result.sidecar_sync || {};
      toast(`اكتملت مزامنة metadata: ${Number(stats.written || 0)} ملف محدث، ${Number(stats.unchanged || 0)} بلا تغيير، ${Number(stats.posters_copied || 0)} ملصق منسوخ${stats.errors?.length ? `، ${stats.errors.length} أخطاء` : ''}.`);
    } catch (error) { toast(error.message, true); }
    finally { if (button) button.disabled = false; }
  }

  async function startScan(id, refreshTmdb = false) {
    if (refreshTmdb && !window.confirm('سيعيد هذا الخيار البحث عن بيانات TMDb لكل ملف فيديو في المكتبة، وقد يرسل عدة طلبات ويستغرق وقتاً. متابعة؟')) return;
    try {
      await api(`/api/libraries/${id}/scan`, { method: 'POST', body: JSON.stringify({ refresh_tmdb: refreshTmdb }) });
      toast(refreshTmdb ? 'بدأ فحص الملفات وتحديث بيانات TMDb والبوسترات.' : 'بدأ الفحص؛ سيجلب بيانات TMDb الناقصة عند ضبط المفتاح.');
      await loadTasks();
      if (state.view === 'libraries') await loadLibraries();
    } catch (error) { toast(error.message, true); }
  }

  async function removeLibrary(id, name) {
    if (!window.confirm(`إزالة «${name}» من لوحة الخادم؟ تُحذف سجلات الفهرس فقط، ولا تُحذف ملفات القرص.`)) return;
    try {
      await api(`/api/libraries/${id}`, { method: 'DELETE' });
      toast('أُزيلت المكتبة من الفهرس، والملفات الأصلية ما زالت على القرص.');
      await loadLibraries();
      if (state.view === 'overview') loadOverview();
    } catch (error) { toast(error.message, true); }
  }

  async function loadContent() {
    const query = new URLSearchParams({ page: String(state.contentPage), per_page: String(state.contentPerPage) });
    const search = $('#contentSearch').value.trim();
    const type = $('#contentTypeFilter').value;
    if (search) query.set('q', search);
    if (type) query.set('type', type);
    try {
      const data = await api(`/api/admin/content?${query.toString()}`);
      state.contentTotal = Number(data.total || 0);
      const select = $('#contentTypeFilter');
      const selected = select.value;
      select.replaceChildren(new Option('كل الأنواع', ''));
      (data.types || []).forEach(typeName => select.add(new Option(typeName, typeName)));
      select.value = selected;
      const tbody = $('#contentRows');
      tbody.replaceChildren();
      if (!data.items.length) {
        const row = document.createElement('tr'); const cell = document.createElement('td');
        cell.colSpan = 6; cell.className = 'empty'; cell.textContent = 'لا توجد نتائج مطابقة.'; row.appendChild(cell); tbody.appendChild(row);
      } else data.items.forEach(item => {
        const displayTitle = item.display_title || item.title || 'بدون عنوان';
        const count = Math.max(1, Number(item.grouped_count || 1));
        const row = document.createElement('tr');
        const titleCell = document.createElement('td');
        const title = document.createElement('span'); title.className = 'item-name'; title.textContent = displayTitle;
        const sub = document.createElement('div'); sub.className = 'item-sub';
        sub.textContent = item.group_type === 'series' ? `مجلد مسلسل · ${count.toLocaleString('ar')} حلقة${item.tmdb_sync_locked ? ' · محمي من المزامنة' : ''}`
          : item.group_type === 'album' ? `ألبوم مجلد · ${count.toLocaleString('ar')} مقطع${item.tmdb_sync_locked ? ' · محمي من المزامنة' : ''}`
          : `معرّف ${Number(item.id)}${item.tmdb_sync_locked ? ' · محمي من المزامنة' : ''}`;
        titleCell.append(title, sub);
        const typeCell = document.createElement('td'); typeCell.className='type-tag'; typeCell.textContent = item.group_type === 'album' ? 'ألبوم صوتي' : item.type || 'عنصر';
        const yearCell = document.createElement('td'); yearCell.textContent = item.year ? String(item.year) : '—';
        const libraryCell = document.createElement('td'); libraryCell.textContent = item.library_name || 'محتوى قديم';
        const sizeCell = document.createElement('td'); sizeCell.textContent = fmtBytes(item.file_size);
        const actions = document.createElement('td');
        const detail = document.createElement('a'); detail.className='text-link'; detail.href=contentDetailUrl(item);
        detail.textContent = item.group_type === 'album' ? 'فتح الألبوم' : item.group_type === 'series' ? 'تفاصيل المسلسل' : 'التفاصيل';
        actions.appendChild(detail);
        if (item.group_type === 'series' || item.group_type === 'album') {
          const expand = document.createElement('button'); expand.type='button'; expand.className='btn admin-expand-group';
          expand.dataset.id=String(Number(item.id)); expand.setAttribute('aria-expanded','false');
          expand.textContent = item.group_type === 'series' ? 'عرض المواسم والحلقات' : 'عرض المقاطع';
          actions.appendChild(expand);
        }
        const edit = document.createElement('button'); edit.type='button'; edit.className='btn edit-content'; edit.textContent='تعديل';
        edit.addEventListener('click', () => openContentEdit(item)); actions.appendChild(edit);
        const remove = document.createElement('button'); remove.type='button'; remove.className='btn danger delete-content'; remove.textContent='حذف';
        remove.addEventListener('click', () => deleteContent(Number(item.id), displayTitle, count, item.group_type || 'item')); actions.appendChild(remove);
        row.append(titleCell,typeCell,yearCell,libraryCell,sizeCell,actions); tbody.appendChild(row);
        const expand = actions.querySelector('.admin-expand-group');
        if (expand) expand.addEventListener('click', () => toggleAdminGroup(expand, item, row));
      });
      const pages = Math.max(1, Math.ceil(state.contentTotal / state.contentPerPage));
      $('#contentPageInfo').textContent = `الصفحة ${state.contentPage} من ${pages} • ${state.contentTotal.toLocaleString('ar')} عنصر`;
      $('#contentPrev').disabled = state.contentPage <= 1;
      $('#contentNext').disabled = state.contentPage >= pages;
    } catch (error) {
      const body=$('#contentRows'); body.replaceChildren(); const row=document.createElement('tr'); const cell=document.createElement('td');
      cell.colSpan=6; cell.className='empty'; cell.textContent=error.message; row.appendChild(cell); body.appendChild(row);
    }
  }

  function adminDetailLine(container, text, href, label) {
    const line=document.createElement('div'); line.className='admin-detail-line';
    const name=document.createElement('span'); name.textContent=text || 'بدون عنوان'; line.appendChild(name);
    if (href) { const link=document.createElement('a'); link.href=href; link.className='btn primary'; link.textContent=label; line.appendChild(link); }
    container.appendChild(line); return line;
  }

  async function toggleAdminGroup(button, item, ownerRow) {
    const next=ownerRow.nextElementSibling;
    if (next?.classList.contains('admin-group-detail')) {
      next.remove(); button.setAttribute('aria-expanded','false'); return;
    }
    button.setAttribute('aria-expanded','true');
    const detailRow=document.createElement('tr'); detailRow.className='admin-group-detail';
    const cell=document.createElement('td'); cell.colSpan=6; const panel=document.createElement('div'); panel.className='admin-group-panel';
    const status=document.createElement('p'); status.className='admin-group-status'; status.setAttribute('role','status'); status.textContent='جارٍ تحميل عناصر المجموعة…';
    panel.appendChild(status); cell.appendChild(panel); detailRow.appendChild(cell); ownerRow.after(detailRow);
    try {
      if (item.group_type === 'series') {
        const response=await fetch(`/api/content/${Number(item.id)}/seasons`,{credentials:'same-origin'});
        const seasons=await response.json(); if (!response.ok || !Array.isArray(seasons)) throw new Error(seasons.error || 'تعذر تحميل المواسم');
        panel.replaceChildren();
        if (!seasons.length) { status.textContent='لا توجد مواسم مفهرسة.'; panel.appendChild(status); return; }
        seasons.forEach(season => {
          const n=Number(season.season_number); const section=document.createElement('section'); section.className='admin-season';
          const opener=document.createElement('button'); opener.type='button'; opener.className='btn admin-season-toggle'; opener.setAttribute('aria-expanded','false');
          opener.textContent=`${n===0?'حلقات خاصة':`الموسم ${n}`} · ${Number(season.episode_count||0).toLocaleString('ar')} حلقة`;
          const episodes=document.createElement('div'); episodes.className='admin-season-episodes'; episodes.hidden=true;
          opener.addEventListener('click',async()=>{
            const opening=episodes.hidden; episodes.hidden=!opening; opener.setAttribute('aria-expanded',String(opening));
            if (!opening || episodes.dataset.loaded==='true') return;
            episodes.dataset.loaded='loading'; episodes.textContent='جارٍ تحميل الحلقات…';
            try { const r=await fetch(`/api/content/${Number(item.id)}/season/${n}/episodes`,{credentials:'same-origin'}); const list=await r.json();
              if(!r.ok||!Array.isArray(list)) throw new Error(list.error||'تعذر تحميل الحلقات'); episodes.replaceChildren();
              list.forEach((ep,index)=>adminDetailLine(episodes,`الحلقة ${Number(ep.episode_number)||index+1} — ${ep.title||'بدون عنوان'}`,`/watch/${Number(ep.id)}`,'مشاهدة'));
              if(!list.length) episodes.textContent='لا توجد حلقات لهذا الموسم.'; episodes.dataset.loaded='true';
            } catch(error){episodes.textContent=error.message; episodes.dataset.loaded='false';}
          });
          section.append(opener,episodes); panel.appendChild(section);
        });
      } else {
        const url=`/api/admin/content/${Number(item.id)}/children`;
        await renderAdminAlbumChildren(panel,url);
      }
    } catch(error) { panel.replaceChildren(); const message=document.createElement('p'); message.className='admin-group-status'; message.textContent=error.message; panel.appendChild(message); }
  }

  async function renderAdminAlbumChildren(panel,url) {
    panel.replaceChildren(); const status=document.createElement('p'); status.className='admin-group-status'; status.textContent='جارٍ تحميل المقاطع…'; panel.appendChild(status);
    const response=await fetch(url,{credentials:'same-origin'}); const data=await response.json();
    if(!response.ok) throw new Error(data.error||'تعذر تحميل الألبوم');
    panel.replaceChildren();
    (data.folders||[]).forEach(folder=>{
      const section=document.createElement('section'); section.className='admin-season admin-subfolder';
      const button=document.createElement('button'); button.type='button'; button.className='btn admin-season-toggle'; button.setAttribute('aria-expanded','false'); button.textContent=`فتح المجلد: ${folder.name}`;
      const contents=document.createElement('div'); contents.className='admin-season-episodes'; contents.hidden=true;
      button.addEventListener('click',async()=>{const opening=contents.hidden;contents.hidden=!opening;button.setAttribute('aria-expanded',String(opening));if(opening&&!contents.dataset.loaded){contents.dataset.loaded='true';try{await renderAdminAlbumChildren(contents,`/api/admin/content/${Number(data.id)}/children?path=${encodeURIComponent(folder.path)}`);}catch(e){contents.textContent=e.message;}}});
      section.append(button,contents); panel.appendChild(section);
    });
    (data.items||[]).forEach((media,index)=>adminDetailLine(panel,`${Number(media.episode_number)||index+1}. ${media.title||'بدون عنوان'}`,media.audio?`/listen/${Number(media.id)}`:media.video?`/watch/${Number(media.id)}`:`/details/${Number(media.id)}`,media.audio?'استماع':media.video?'مشاهدة':'فتح'));
    if (!(data.folders||[]).length && !(data.items||[]).length) { const empty=document.createElement('p'); empty.className='admin-group-status'; empty.textContent='هذا المجلد لا يحتوي على عناصر مفهرسة.'; panel.appendChild(empty); }
  }

  function formatTmdbList(value, detailKey) {
    let entries = [];
    try { entries = JSON.parse(value || '[]'); } catch (_) { return String(value || ''); }
    if (!Array.isArray(entries)) return '';
    return entries.map(entry => {
      if (typeof entry === 'string') return entry;
      if (!entry || typeof entry !== 'object') return '';
      const name = String(entry.name || entry.original_name || '').trim();
      const detail = String(entry[detailKey] || '').trim();
      return name ? `${name}${detail ? ` — ${detail}` : ''}` : '';
    }).filter(Boolean).join('\n');
  }

  function openContentEdit(item) {
    $('#editContentId').value = item.id;
    $('#editTitle').value = ['series', 'album'].includes(item.group_type) ? (item.display_title || item.series_title || item.collection_title || item.title || '') : (item.title || '');
    $('#editSeriesTitle').value = item.series_title || '';
    $('#editOriginalTitle').value = item.original_title || '';
    $('#editDescription').value = item.description || '';
    $('#editYear').value = item.year || '';
    $('#editCountry').value = item.country || '';
    $('#editDuration').value = item.duration || '';
    $('#editTmdbRating').value = item.tmdb_rating ?? '';
    $('#editVoteCount').value = item.tmdb_vote_count ?? '';
    $('#editAgeRating').value = item.age_rating || '';
    $('#editTmdbId').value = item.tmdb_id || '';
    $('#editTmdbType').value = item.tmdb_media_type || (['مسلسل', 'أنمي', 'انمي'].some(type => String(item.type || '').includes(type)) ? 'tv' : 'movie');
    $('#editGenres').value = formatTmdbList(item.genres_json, '');
    $('#editCast').value = formatTmdbList(item.cast_json, 'character');
    $('#editCrew').value = formatTmdbList(item.crew_json, 'job');
    $('#editProtectManual').checked = true;
    const refreshTmdb = $('#editRefreshTmdb');
    if (refreshTmdb) {
      const tmdbEligible = ['فيلم', 'مسلسل', 'أنمي', 'انمي'].some(type => String(item.type || '').includes(type));
      refreshTmdb.disabled = !tmdbEligible;
      refreshTmdb.checked = false;
    }
    $('#editPoster').value = '';
    $('#editBackdrop').value = '';
    state.contentEditOriginal = Object.fromEntries(['editSeriesTitle','editYear','editCountry','editDuration','editTmdbRating','editVoteCount','editAgeRating','editOriginalTitle','editGenres','editCast','editCrew'].map(id => [id, $(`#${id}`).value]));
    const modal = $('#contentEditModal');
    modal.hidden = false;
    modal.style.display = 'grid';
  }

  function closeContentEdit() {
    const modal = $('#contentEditModal');
    modal.hidden = true;
    modal.style.display = 'none';
  }

  async function deleteContent(id, title, count = 1, group = 'item') {
    const groupDescription = group === 'series' ? ` وجميع حلقاته (${count})` : group === 'album' ? ` وجميع ملفاته (${count})` : '';
    if (!confirm(`حذف «${title}»${groupDescription} من فهرس SQLite فقط؟ لن تُحذف أو تُعدّل أي ملفات أصلية على القرص.`)) return;
    try { await api(`/api/admin/content/${id}`, {method:'DELETE'}); toast('تم حذف العنصر من الفهرس.'); await loadContent(); }
    catch (e) { toast(e.message, true); }
  }

  function renderTmdbBulkPreview(data) {
    state.tmdbSyncToken = data.token || null;
    const container = $('#tmdbBulkResults');
    const rows = Array.isArray(data.items) ? data.items : [];
    const errors = Array.isArray(data.errors) ? data.errors : [];
    container.hidden = false;
    const failuresHtml = errors.length ? `<div class="warning-box" style="margin-bottom:12px">تعذر جلب ${errors.length} عنصر: ${errors.map(item => `${esc(item.title)} — ${esc(item.message)}`).join(' • ')}</div>` : '';
    const rowsHtml = rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>اختيار</th><th>الاسم الحالي</th><th>اسم TMDb</th><th>السنة</th><th>التقييم</th><th>الاختلافات</th></tr></thead><tbody>${rows.map(item => {
      const enabled = item.changed ? '' : 'disabled';
      const checked = item.changed ? 'checked' : '';
      return `<tr><td><input class="tmdb-sync-check" type="checkbox" data-key="${esc(item.key)}" ${checked} ${enabled} aria-label="اختيار ${esc(item.current_title)}"></td><td>${esc(item.current_title || '—')}</td><td>${esc(item.tmdb_title || '—')}</td><td>${esc(item.year_before || '—')} ← ${esc(item.year_after || '—')}</td><td>${esc(item.rating_before ?? '—')} ← ${esc(item.rating_after ?? '—')}</td><td>${item.changed ? esc((item.changed_fields || []).join('، ')) : 'لا توجد تغييرات'}</td></tr>`;
    }).join('')}</tbody></table></div>` : '<div class="empty">لم تُرجع TMDb نتائج قابلة للمعاينة لهذه الدفعة.</div>';
    container.innerHTML = `<p class="section-sub" style="margin-bottom:12px">عُثر على ${Number(data.eligible_groups || 0)} مجموعة مؤهلة؛ عُرضت ${rows.length} مجموعة. ${Number(data.skipped_locked || 0)} مجموعة محمية يدوياً مستثناة. المعاينة لا تعدّل قاعدة البيانات.</p>${failuresHtml}${rowsHtml}`;
    $('#tmdbBulkApply').disabled = !container.querySelector('.tmdb-sync-check:checked');
    $('#tmdbBulkPrev').disabled = !data.has_previous;
    $('#tmdbBulkNext').disabled = !data.more_available;
    $('#tmdbBulkStatus').textContent = `المعاينة جاهزة · الدفعة ${Math.floor(Number(data.offset || 0) / 50) + 1} · ${rows.filter(item => item.changed).length} تغييرات`;
  }

  async function previewTmdbBulk() {
    const button = $('#tmdbBulkPreview');
    const status = $('#tmdbBulkStatus');
    button.disabled = true;
    $('#tmdbBulkApply').disabled = true;
    status.textContent = 'جارٍ جلب المعاينة من TMDb…';
    try {
      const data = await api('/api/admin/tmdb/sync-preview', { method: 'POST', body: JSON.stringify({ limit: 50, offset: state.tmdbSyncOffset }) });
      renderTmdbBulkPreview(data);
    } catch (error) {
      status.textContent = 'تعذرت المعاينة';
      toast(error.message, true);
    } finally { button.disabled = false; }
  }

  async function applyTmdbBulk() {
    const selected = $$('.tmdb-sync-check:checked', $('#tmdbBulkResults')).map(input => input.dataset.key);
    if (!state.tmdbSyncToken || !selected.length) { toast('أجرِ المعاينة وحدد عنصراً واحداً على الأقل.', true); return; }
    if (!confirm(`سيُحدّث ${selected.length} مجموعة من البيانات المحددة. سيُنشئ التطبيق نسخة احتياطية تلقائية قبل التعديل. هل تريد المتابعة؟`)) return;
    const button = $('#tmdbBulkApply');
    button.disabled = true;
    $('#tmdbBulkStatus').textContent = 'جارٍ إنشاء النسخة الاحتياطية وتطبيق التحديث…';
    try {
      const result = await api('/api/admin/tmdb/sync-apply', { method: 'POST', body: JSON.stringify({ token: state.tmdbSyncToken, selected }) });
      state.tmdbSyncToken = null;
      $('#tmdbBulkResults').hidden = true;
      $('#tmdbBulkStatus').textContent = `اكتمل · حُدّث ${Number(result.updated_groups || 0)} مجموعة`;
      toast(`اكتملت المزامنة وحُدّث ${Number(result.updated_rows || 0)} سجل. النسخة الاحتياطية: ${result.backup_path}`);
      await loadContent();
    } catch (error) {
      $('#tmdbBulkStatus').textContent = 'لم تُطبّق التغييرات';
      toast(error.message, true);
    } finally { button.disabled = false; }
  }

  async function loadTasks() {
    if (state.taskLoading) return;
    state.taskLoading = true;
    try {
      const tasks = await api('/api/admin/tasks');
      const box = $('#taskList');
      if (!box) return;
      if (!tasks.length) box.innerHTML = '<div class="empty"><i class="fa-solid fa-circle-check"></i>لا توجد مكتبات أو عمليات فحص.</div>';
      else box.innerHTML = tasks.map(task => {
        const status = task.status || 'idle';
        const labels = { running: 'جارٍ الفحص', completed: 'اكتمل آخر فحص', failed: 'فشل الفحص', idle: 'لم يبدأ فحص بعد' };
        const progress = task.found ? Math.min(100, Math.round(Number(task.processed || 0) / Number(task.found) * 100)) : (status === 'completed' ? 100 : 4);
        const details = status === 'running' ? `${task.phase === 'tmdb' ? 'جلب معلومات TMDb… ' : ''}${Number(task.processed || 0)} من ${Number(task.found || 0)} ملف • أُضيف ${Number(task.added || 0)} • حُدّث ${Number(task.updated || 0)}`
          : status === 'completed' ? `اكتمل • عُثر على ${Number(task.found || 0)} • أُضيف ${Number(task.added || 0)} • حُدّث ${Number(task.updated || 0)} • إثراء TMDb: ${Number(task.tmdb_enriched || 0)} • تعذر TMDb: ${Number(task.tmdb_failures || 0)} • أُزيل من الفهرس ${Number(task.removed || 0)}`
          : status === 'failed' ? (task.error || 'تعذر إكمال الفحص.') : (task.available ? 'جاهزة لبدء فحص من صفحة المكتبات.' : 'المجلد غير متاح على الخادم حالياً.');
        return `<article class="task-card"><div class="task-top"><span class="task-name">${esc(task.library_name)}${task.origin === 'automatic' ? ' · فحص تلقائي' : ''}</span><span class="status-pill ${esc(status)}">${esc(labels[status] || status)}</span></div>
          ${status === 'running' || status === 'completed' ? `<div class="progress"><i style="width:${progress}%"></i></div>` : ''}<div class="task-details">${esc(details)}</div>
          ${status !== 'running' ? `<div class="library-actions" style="margin-top:10px"><button class="btn primary task-scan" data-id="${Number(task.library_id)}" ${task.available ? '' : 'disabled'}><i class="fa-solid fa-rotate"></i> بدء فحص</button></div>` : ''}</article>`;
      }).join('');
      $$('.task-scan').forEach(button => button.addEventListener('click', () => startScan(Number(button.dataset.id))));
      const running = tasks.some(task => task.status === 'running');
      if (running && !state.taskTimer) state.taskTimer = setInterval(loadTasks, 1400);
      if (!running && state.taskTimer) { clearInterval(state.taskTimer); state.taskTimer = null; }
    } catch (error) { const box = $('#taskList'); if (box) box.innerHTML = `<div class="empty">${esc(error.message)}</div>`; }
    finally { state.taskLoading = false; }
  }

  async function loadSettings() {
    try {
      const data = await api('/api/admin/settings');
      renderThemeOptions(data.app_theme || 'midnight');
      state.tmdbConfigured = Boolean(data.tmdb_configured);
      state.tmdbSource = data.tmdb_source || null;
      const autoSyncToggle = $('#autoSyncEnabled');
      const autoSyncStatus = $('#autoSyncStatus');
      const autoSyncEnabled = data.auto_sync_enabled !== false;
      if (autoSyncToggle) autoSyncToggle.checked = autoSyncEnabled;
      if (autoSyncStatus) {
        autoSyncStatus.textContent = !autoSyncEnabled ? 'متوقف' : (data.auto_sync_running ? 'مفعّل — كل دقيقة' : 'غير نشط في نمط التشغيل الحالي');
        autoSyncStatus.className = `status-pill ${!autoSyncEnabled ? 'idle' : (data.auto_sync_running ? 'online' : 'failed')}`;
      }
      const entries = [
        ['نمط المكتبة', data.library_mode], ['قاعدة بيانات الفهرس', data.storage],
        ['رفع ملفات من المتصفح', data.uploads_enabled ? 'مفعّل' : 'متوقف'],
        ['تحويل ترميز الفيديو', data.transcoding_enabled ? 'مفعّل' : 'متوقف'],
        ['حساب المدير', data.admin_username], ['نقل الملفات الأصلية', 'لا يتم النقل أو النسخ'],
        ['بيانات TMDb', data.tmdb_configured ? (data.tmdb_source === 'environment' ? 'مفعّلة من البيئة' : 'مفعّلة من اللوحة') : 'غير مهيأة'],
      ];
      $('#serverSettings').innerHTML = entries.map(([label, value]) => {
        const good = ['متوقف', 'لا يتم النقل أو النسخ', 'SQLite'].includes(value);
        return `<div class="setting-item"><span class="setting-label">${esc(label)}</span><strong class="setting-value ${good ? 'good' : ''}">${esc(value)}</strong></div>`;
      }).join('');
      const status = $('#tmdbStatus');
      status.textContent = data.tmdb_configured ? (data.tmdb_source === 'environment' ? 'مفعّل من ملف البيئة' : 'مفتاح محفوظ محلياً') : 'غير مهيأ';
      status.className = `status-pill ${data.tmdb_configured ? 'online' : 'idle'}`;
      const environmentConfigured = data.tmdb_source === 'environment';
      $('#tmdbApiKey').disabled = environmentConfigured;
      $('#tmdbBearer').disabled = environmentConfigured;
      $('#saveTmdbButton').disabled = environmentConfigured;
      $('#clearTmdbButton').disabled = environmentConfigured || !data.tmdb_configured;
      $('#tmdbNote').textContent = environmentConfigured
        ? 'المفتاح مضبوط عبر ملف البيئة؛ لا يُعرض هنا ولا يمكن استبداله من اللوحة.'
        : data.tmdb_configured
          ? 'يوجد اعتماد محفوظ محلياً. اترك الحقول فارغة للحفاظ عليه؛ لا تُعاد قيمة المفتاح إلى المتصفح.'
          : 'أدخل مفتاح API v3 أو رمز Bearer v4. تُحفظ القيمة محلياً في إعدادات الخادم، ولا تُرسل إلى المستخدمين.';
      await loadDatabaseBackups();
    } catch (error) { $('#serverSettings').innerHTML = `<div class="empty">${esc(error.message)}</div>`; }
  }

  async function loadDatabaseBackups() {
    const list = $('#databaseBackupList');
    if (!list) return;
    list.innerHTML = '<div class="empty">جارٍ تحميل النسخ الاحتياطية…</div>';
    try {
      const data = await api('/api/admin/backups');
      $('#databaseBackupEnabled').checked = data.enabled === true;
      $('#databaseBackupOnNewContent').checked = data.on_new_content === true;
      $('#databaseBackupInterval').value = String(data.interval_hours || 24);
      $('#databaseBackupKeep').value = String(data.keep_count || 30);
      const status = $('#databaseBackupStatus');
      if (status) {
        const state = data.backup_status?.status || 'idle';
        status.textContent = state === 'failed' ? 'تعذر إنشاء آخر نسخة' : state === 'success' ? 'آخر عملية ناجحة' : (data.scheduler_running ? 'المجدول يعمل' : 'المجدول ينتظر تشغيل الخادم');
        status.className = `status-pill ${state === 'failed' ? 'failed' : state === 'success' || data.scheduler_running ? 'online' : 'idle'}`;
      }
      const summaryParts = [];
      summaryParts.push(data.last_scheduled_at ? `آخر نسخة مجدولة: ${fmtDate(data.last_scheduled_at)}` : 'لم تُنشأ نسخة مجدولة بعد');
      summaryParts.push(`النسخ المحفوظة: ${Number(data.backups?.length || 0)}`);
      if (data.backup_status?.last_at) summaryParts.push(`آخر عملية: ${fmtDate(data.backup_status.last_at)}`);
      if (!data.scheduler_running) summaryParts.push('يبدأ الجدول عند تشغيل التطبيق بوضعه المعتاد');
      if (data.backup_status?.status === 'failed' && data.backup_status?.last_error) summaryParts.push(`الخطأ: ${data.backup_status.last_error}`);
      $('#databaseBackupSummary').textContent = summaryParts.join(' — ');
      const backups = Array.isArray(data.backups) ? data.backups : [];
      if (!backups.length) {
        list.innerHTML = '<div class="empty">لا توجد نسخ بعد. أنشئ نسخة الآن أو انتظر موعد النسخ المجدول.</div>';
        return;
      }
      list.innerHTML = backups.map(item => `<div class="setting-item" style="display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap">
        <div style="min-width:0;flex:1"><strong class="setting-label" style="overflow-wrap:anywhere">${esc(item.filename)}</strong><div class="hint">${esc(item.kind)} · ${esc(fmtDate(item.created_at))} · ${esc(fmtBytes(item.size_bytes))}</div></div>
        <button type="button" class="btn restore-database-backup" data-backup-filename="${esc(item.filename)}"><i class="fa-solid fa-clock-rotate-left"></i> استعادة</button>
      </div>`).join('');
    } catch (error) {
      list.innerHTML = `<div class="empty">${esc(error.message)}</div>`;
      const status = $('#databaseBackupStatus');
      if (status) { status.textContent = 'تعذر تحميل حالة النسخ'; status.className = 'status-pill failed'; }
    }
  }

  async function restoreDatabaseBackup(filename, button) {
    if (!window.confirm(`سيتم التحقق من «${filename}» ثم استبدال قاعدة SQLite الحالية بها. سيحفظ الخادم نسخة أمان من القاعدة الحالية أولاً. هل تريد المتابعة؟`)) return;
    const originalText = button.textContent;
    button.disabled = true;
    try {
      const preview = await api('/api/admin/backups/restore-preview', {
        method: 'POST', body: JSON.stringify({ filename })
      });
      const password = window.prompt(`اجتازت النسخة فحص السلامة. أدخل كلمة مرور المدير للتأكيد النهائي:\n\nالنسخة: ${filename}`);
      if (password === null) return;
      if (!password) { toast('يجب إدخال كلمة مرور المدير؛ أُلغيت الاستعادة.', true); return; }
      const panelStatus = $('#databaseBackupStatus');
      if (panelStatus) { panelStatus.textContent = 'جارٍ الاستعادة؛ يرجى عدم إغلاق الصفحة…'; panelStatus.className = 'status-pill idle'; }
      const result = await api('/api/admin/backups/restore', {
        method: 'POST',
        body: JSON.stringify({ filename, password, confirmation_token: preview.confirmation_token })
      });
      toast(`${result.message} أمان القاعدة الحالية: ${result.preservation_folder || 'تم الحفظ'}`);
      await loadDatabaseBackups();
    } catch (error) {
      toast(error.message, true);
      await loadDatabaseBackups();
    } finally {
      button.disabled = false;
      button.textContent = originalText;
    }
  }

  function renderThemeOptions(currentTheme) {
    const grid = $('#themeOptions');
    if (!grid) return;
    const current = APP_THEMES.some(theme => theme.id === currentTheme) ? currentTheme : 'midnight';
    state.appTheme = current;
    grid.innerHTML = APP_THEMES.map(theme => `<button type="button" class="theme-choice${theme.id === current ? ' selected' : ''}" data-theme-id="${theme.id}" aria-pressed="${theme.id === current}">
      <span class="theme-swatch" style="background:${theme.bg};color:${theme.accent}">Aa</span><strong>${esc(theme.name)}</strong><small>معاينة ألوان الواجهة</small></button>`).join('');
    const status = $('#themeStatus');
    if (status) { status.textContent = `الحالي: ${APP_THEMES.find(theme => theme.id === current).name}`; status.className = 'status-pill online'; }
    $$('.theme-choice', grid).forEach(button => button.addEventListener('click', () => {
      const themeId = button.dataset.themeId;
      state.appTheme = themeId;
      if (window.MarzouqiTheme) window.MarzouqiTheme.apply(themeId);
      else document.documentElement.setAttribute('data-app-theme', themeId);
      $$('.theme-choice', grid).forEach(choice => {
        const selected = choice.dataset.themeId === themeId;
        choice.classList.toggle('selected', selected);
        choice.setAttribute('aria-pressed', String(selected));
      });
      if (status) { status.textContent = `معاينة: ${APP_THEMES.find(theme => theme.id === themeId).name}`; status.className = 'status-pill running'; }
    }));
    const saveButton = $('#saveThemeButton');
    if (saveButton && !saveButton.dataset.bound) {
      saveButton.dataset.bound = 'true';
      saveButton.addEventListener('click', async () => {
        saveButton.disabled = true;
        try {
          const result = await api('/api/admin/theme', { method:'POST', body:JSON.stringify({ theme_id:state.appTheme }) });
          if (window.MarzouqiTheme) window.MarzouqiTheme.apply(result.theme_id);
          if (status) { status.textContent = `مُطبّق: ${result.theme_name}`; status.className = 'status-pill online'; }
          toast(`تم تطبيق ثيم ${result.theme_name} على صفحات التطبيق.`);
        } catch (error) {
          if (status) { status.textContent = 'تعذر حفظ الثيم'; status.className = 'status-pill failed'; }
          toast(error.message, true);
        } finally { saveButton.disabled = false; }
      });
    }
  }

  async function loadHomepageSettings() {
    const list = $('#homepageSectionList');
    const categoryList = $('#homepageCategorySectionList');
    if (!list || !$('#homepageShowCategories')) return;
    try {
      const data = await api('/api/admin/homepage-settings');
      $('#homepageShowCategories').checked = data.show_categories !== false;
      list.innerHTML = (data.sections || []).map(section => `
        <article class="library-card homepage-setting-row" data-home-section data-id="${esc(section.id)}">
          <div class="library-card-head"><div style="display:grid;gap:8px;flex:1;min-width:0">
            <label class="setting-label"><input type="checkbox" class="homepage-enabled" ${section.enabled ? 'checked' : ''}> إظهار هذا القسم</label>
            <input class="input homepage-title" maxlength="80" value="${esc(section.title)}" aria-label="عنوان القسم">
          </div><div class="library-actions"><button class="btn home-move-up" type="button" title="تحريك لأعلى"><i class="fa-solid fa-arrow-up"></i></button><button class="btn home-move-down" type="button" title="تحريك لأسفل"><i class="fa-solid fa-arrow-down"></i></button></div></div>
        </article>`).join('') || '<div class="empty">لا توجد أقسام مميزة.</div>';
      if (categoryList) categoryList.innerHTML = (data.category_sections || []).map(section => `
        <article class="library-card homepage-category-row" data-home-category-section data-id="${Number(section.id)}">
          <div class="library-card-head"><div style="display:grid;gap:8px;flex:1;min-width:0">
            <strong class="setting-label"><i class="fa-solid ${esc(section.icon || 'fa-folder')}"></i> ${esc(section.title)}</strong>
            <label class="setting-label"><input type="checkbox" class="homepage-category-enabled" ${section.enabled ? 'checked' : ''}> إظهار هذا الصف</label>
          </div><div class="library-actions"><button class="btn home-category-move-up" type="button" title="تحريك لأعلى"><i class="fa-solid fa-arrow-up"></i></button><button class="btn home-category-move-down" type="button" title="تحريك لأسفل"><i class="fa-solid fa-arrow-down"></i></button></div></div>
        </article>`).join('') || '<div class="empty">لا توجد أقسام فرعية. أضف الأقسام من صفحة المكتبات المحلية.</div>';
    } catch (error) {
      list.innerHTML = `<div class="empty">${esc(error.message)}</div>`;
      if (categoryList) categoryList.innerHTML = `<div class="empty">${esc(error.message)}</div>`;
    }
  }

  const yemenToday = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Aden', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());

  function renderLiveChannels() {
    const list = $('#liveChannelsList');
    const channels = state.liveConfig.channels || [];
    if (!channels.length) { list.innerHTML = '<div class="empty">لا توجد قنوات بعد. أضف رابط بث من الزر أعلاه.</div>'; return; }
    list.innerHTML = channels.map(channel => `
      <article class="library-card live-channel-row" data-live-channel data-id="${Number(channel.id)}">
        <div class="library-card-head"><div><h3>${esc(channel.title || 'قناة جديدة')}</h3><div class="library-meta">عدّل البيانات ثم احفظ الإعدادات</div></div><div class="library-actions"><button class="btn danger delete-live-channel" data-id="${Number(channel.id)}" type="button"><i class="fa-regular fa-trash-can"></i> حذف</button></div></div>
        <div class="form-grid" style="margin-top:12px">
          <div class="field"><label>اسم القناة</label><input class="input" data-live-field="title" maxlength="100" value="${esc(channel.title)}"></div>
          <div class="field"><label>التصنيف</label><input class="input" data-live-field="category" maxlength="80" value="${esc(channel.category || 'مباشر')}"></div>
          <div class="field full"><label>رابط البث</label><input class="input" data-live-field="url" dir="ltr" maxlength="2048" value="${esc(channel.url)}" placeholder="https://example.com/stream.m3u8"></div>
          <div class="field full"><label>رابط شعار القناة (اختياري)</label><input class="input" data-live-field="logo" dir="ltr" maxlength="2048" value="${esc(channel.logo || '')}" placeholder="https://example.com/logo.png"></div>
        </div>
      </article>`).join('');
  }

  function renderLiveMatches() {
    const tbody = $('#liveMatchesRows');
    const matches = state.liveConfig.matches || [];
    if (!matches.length) { tbody.innerHTML = '<tr><td colspan="5" class="empty">لم تُضف مباريات يدويًا بعد.</td></tr>'; return; }
    tbody.innerHTML = matches.map(match => `<tr>
      <td><span class="item-name">${esc(match.home)} — ${esc(match.away)}</span></td><td>${esc(match.league)}</td>
      <td dir="ltr">${esc(match.day)} ${esc(match.kickoff || '—')}</td><td><span class="type-tag">${esc(match.status || 'قادمة')}</span></td>
      <td><div class="library-actions"><button class="btn edit-live-match" data-id="${Number(match.id)}" type="button">تعديل</button><button class="btn danger delete-live-match" data-id="${Number(match.id)}" type="button">حذف</button></div></td>
    </tr>`).join('');
  }

  async function loadLiveConfig() {
    try {
      const data = await api('/api/admin/live/config');
      state.liveConfig = { channels: data.channels || [], matches: data.matches || [] };
      renderLiveChannels();
      renderLiveMatches();
      const status = $('#liveFootballStatus');
      status.textContent = data.football_api_configured ? 'جدول آلي مفعّل' : 'جدول يدوي فقط';
      status.className = `status-pill ${data.football_api_configured ? 'online' : 'idle'}`;
      $('#footballApiKey').value = '';
      $('#clearFootballApiKey').checked = false;
      $('#apiFootballKey').value = '';
      $('#clearApiFootballKey').checked = false;
    } catch (error) {
      $('#liveChannelsList').innerHTML = `<div class="empty">${esc(error.message)}</div>`;
      $('#liveMatchesRows').innerHTML = `<tr><td colspan="5" class="empty">${esc(error.message)}</td></tr>`;
    }
  }

  async function saveLiveConfig() {
    const channels = $$('[data-live-channel]', $('#liveChannelsList')).map(row => ({
      id: Number(row.dataset.id),
      title: $('[data-live-field="title"]', row).value.trim(),
      category: $('[data-live-field="category"]', row).value.trim(),
      url: $('[data-live-field="url"]', row).value.trim(),
      logo: $('[data-live-field="logo"]', row).value.trim(),
    }));
    const button = $('#saveLiveConfig');
    button.disabled = true;
    try {
      const payload = { channels, matches: state.liveConfig.matches || [] };
      const footballKey = $('#footballApiKey').value.trim();
      const apiFootballKey = $('#apiFootballKey').value.trim();
      if (footballKey) payload.football_api_key = footballKey;
      if (apiFootballKey) payload.api_football_key = apiFootballKey;
      if ($('#clearFootballApiKey').checked) payload.clear_football_api_key = true;
      if ($('#clearApiFootballKey').checked) payload.clear_api_football_key = true;
      const result = await api('/api/admin/live/config', { method: 'POST', body: JSON.stringify(payload) });
      state.liveConfig = { channels: result.channels || [], matches: result.matches || [] };
      renderLiveChannels(); renderLiveMatches();
      $('#footballApiKey').value = ''; $('#clearFootballApiKey').checked = false;
      $('#apiFootballKey').value = ''; $('#clearApiFootballKey').checked = false;
      const status = $('#liveFootballStatus');
      status.textContent = result.football_api_configured ? 'جدول آلي مفعّل' : 'جدول يدوي فقط';
      status.className = `status-pill ${result.football_api_configured ? 'online' : 'idle'}`;
      toast(result.message || 'تم حفظ إعدادات البث.');
    } catch (error) { toast(error.message, true); }
    finally { button.disabled = false; }
  }

  function resetLiveMatchForm() {
    $('#liveMatchForm').reset();
    $('#liveMatchId').value = '';
    $('#liveMatchDay').value = yemenToday();
    $('#liveMatchStatus').value = 'قادمة';
    $('#saveLiveMatch').innerHTML = '<i class="fa-solid fa-plus"></i> إضافة المباراة';
    $('#cancelLiveMatchEdit').hidden = true;
  }

  async function refreshCurrentView() {
    if (state.view === 'overview') return loadOverview();
    if (state.view === 'libraries') return loadLibraries();
    if (state.view === 'content') return loadContent();
    if (state.view === 'tasks') return loadTasks();
    if (state.view === 'updates') return loadUpdates();
    if (state.view === 'homepage') return loadHomepageSettings();
    if (state.view === 'live') return loadLiveConfig();
    if (state.view === 'notifications') return loadNotificationsView();
    if (state.view === 'settings') return loadSettings();
  }

  async function loadNotificationsView() {
    const status = $('#pushStatus');
    const logoPreview = $('#logoPreview');
    if (logoPreview) logoPreview.src = `/static/img/logo.png?v=${Date.now()}`;
    try {
      const info = await api('/api/admin/push/info');
      if (status) {
        if (info.enabled) {
          status.textContent = `مفعّلة · ${Number(info.subscribers || 0).toLocaleString('ar')} مشترك`;
          status.className = 'status-pill online';
        } else {
          status.textContent = info.library_installed ? 'غير مهيأة — مفاتيح VAPID ناقصة' : 'غير مهيأة — مكتبة pywebpush غير مثبتة';
          status.className = 'status-pill offline';
        }
      }
    } catch (error) {
      if (status) { status.textContent = 'تعذر التحقق'; status.className = 'status-pill offline'; }
      toast(error.message, true);
    }
  }

  async function uploadLogo(event) {
    event.preventDefault();
    const input = $('#logoFile');
    const status = $('#logoStatus');
    if (!input || !input.files || !input.files.length) {
      if (status) status.textContent = 'اختر ملف صورة للشعار أولاً.';
      return;
    }
    const button = $('#logoUploadButton');
    if (button) button.disabled = true;
    if (status) status.textContent = 'جارٍ رفع الشعار…';
    try {
      const formData = new FormData();
      formData.append('logo', input.files[0]);
      const result = await api('/api/admin/logo', { method: 'POST', body: formData });
      if (status) status.textContent = `تم تحديث الشعار وأيقونات التطبيق والإشعارات (${Number(result.icons_updated || 0).toLocaleString('ar')} أيقونات). حدّث الصفحة؛ وقد يحتاج رمز الشاشة الرئيسية لإعادة التثبيت.`;
      const logoPreview = $('#logoPreview');
      if (logoPreview) logoPreview.src = result.url || `/static/img/logo.png?v=${Date.now()}`;
      input.value = '';
      toast('تم تحديث الشعار بنجاح.');
    } catch (error) {
      if (status) status.textContent = error.message;
      toast(error.message, true);
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function sendPushNotification(event) {
    event.preventDefault();
    const result = $('#pushResult');
    const button = $('#pushSendButton');
    if (button) button.disabled = true;
    if (result) result.textContent = 'جارٍ إرسال الإشعار…';
    try {
      const response = await api('/api/admin/push/send', {
        method: 'POST',
        body: JSON.stringify({
          title: $('#pushTitle').value.trim(),
          body: $('#pushBody').value.trim(),
          url: $('#pushUrl').value.trim() || '/',
        }),
      });
      const parts = [`أُرسل إلى ${Number(response.sent || 0).toLocaleString('ar')} من ${Number(response.total || 0).toLocaleString('ar')} مشترك`];
      if (response.failed) parts.push(`فشل ${Number(response.failed).toLocaleString('ar')}`);
      if (response.removed) parts.push(`أُزيل ${Number(response.removed).toLocaleString('ar')} اشتراك منتهي`);
      if (result) result.textContent = parts.join(' · ');
      $('#pushBody').value = '';
      toast('تم إرسال الإشعار.');
      loadNotificationsView();
    } catch (error) {
      if (result) result.textContent = error.message;
      toast(error.message, true);
    } finally {
      if (button) button.disabled = false;
    }
  }

  function formatRemaining(seconds) {
    if (seconds === null || seconds === undefined) return '—';
    const n = Math.max(0, Number(seconds));
    if (!Number.isFinite(n)) return '—';
    if (n < 60) return `${Math.round(n)} ثانية`;
    return `${Math.floor(n / 60)} دقيقة ${Math.round(n % 60)} ثانية`;
  }

  async function loadUpdates() {
    try {
      const [status, settings, history] = await Promise.all([
        api('/api/admin/updates/status'),
        api('/api/admin/updates/settings'),
        api('/api/admin/updates/history'),
      ]);
      const percent = Number(status.percentage || 0);
      $('#updatesProgressBar').style.width = `${Math.max(0, Math.min(100, percent))}%`;
      $('#updatesProgressText').textContent = `${percent.toFixed(percent % 1 ? 1 : 0)}% — ${fmtBytes(status.downloaded_bytes)} / ${fmtBytes(status.total_bytes)}`;
      $('#updatesSpeed').textContent = `${fmtBytes(status.speed_bytes_per_second)}/s`;
      $('#updatesRemaining').textContent = formatRemaining(status.remaining_seconds);
      $('#updatesStatusPill').textContent = status.status || 'idle';
      $('#updatesStatusPill').className = `status-pill ${status.status === 'error' ? 'failed' : status.status === 'update_available' ? 'running' : status.status === 'up_to_date' ? 'completed' : ''}`;
      $('#updatesStatusText').textContent = status.status === 'error' ? 'حدث خطأ أثناء التحديث.' : status.status === 'downloading' ? 'جارٍ تنزيل حزمة التحديث.' : status.status === 'installing' ? 'جارٍ تجهيز التثبيت.' : status.status === 'install_started' ? 'بدأ التثبيت؛ يلزم التحقق الخارجي من اكتماله.' : status.status === 'completed' ? 'تم التحقق من اكتمال التثبيت.' : status.status === 'checking' ? 'جارٍ فحص الإصدار الرسمي.' : status.status === 'update_available' ? 'يتوفر إصدار أحدث.' : status.status === 'up_to_date' ? 'أنت تستخدم أحدث إصدار.' : 'لا توجد عملية تحديث نشطة.';
      $('#updatesCurrentVersion').textContent = status.current_version || 'غير معروف';
      $('#updatesLatestVersion').textContent = status.latest_version || status.release?.version || 'لا يوجد تحديث';
      const rollback = $('#updatesRollbackInfo');
      if (rollback) rollback.textContent = status.rollback_available ? `ملفات الاستعادة الموجودة: ${(status.rollback_files || []).map(item => item.name).join('، ')}` : 'لا توجد ملفات .previous صالحة للاستعادة.';
      const release = status.release;
      $('#updatesReleaseName').textContent = release?.name || (release?.version ? `الإصدار ${release.version}` : 'لا يوجد إصدار محدد');
      $('#updatesReleaseMeta').textContent = release?.version ? `الإصدار ${release.version}${release.published_at ? ` — ${fmtDate(release.published_at)}` : ''}` : 'لم يُحدد إصدار بعد';
      $('#updatesAutoCheck').checked = settings.auto_check_enabled !== false;
      $('#updatesInterval').value = Number(settings.check_interval_hours || 12);
      const start = $('#updatesStart');
      start.disabled = status.status !== 'update_available';
      const error = $('#updatesError');
      if (status.error) { error.style.display = 'block'; error.textContent = status.error; } else { error.style.display = 'none'; error.textContent = ''; }
      renderUpdateHistory(history.history || status.history || []);
      clearInterval(state.updatesTimer);
      state.updatesTimer = null;
      if (['checking', 'downloading', 'installing'].includes(status.status)) {
        state.updatesTimer = window.setInterval(() => { if (state.view === 'updates' && document.visibilityState === 'visible') loadUpdates(); }, 2000);
      }
    } catch (error) {
      const box = $('#updatesError');
      if (box) { box.style.display = 'block'; box.textContent = error.message; }
    }
  }

  function renderUpdateHistory(entries) {
    const list = $('#updatesHistoryList');
    if (!list) return;
    if (!entries.length) { list.innerHTML = '<div class="empty">لا توجد أحداث مسجلة.</div>'; return; }
    list.innerHTML = entries.map(entry => `<article class="task-card"><div class="task-top"><span class="task-name">${esc(entry.message || 'حدث تحديث')}</span><span class="status-pill ${entry.level === 'error' ? 'failed' : 'completed'}">${esc(entry.level || 'info')}</span></div><div class="task-details">${esc(entry.timestamp || '')}</div></article>`).join('');
  }

  async function loadErrorLog() {
    const list = $('#errorLogList');
    if (!list) return;
    try {
      const data = await api('/api/admin/errors?limit=50', {method:'GET'});
      const entries = Array.isArray(data.entries) ? data.entries : [];
      list.innerHTML = entries.length ? entries.map(entry => `<article class="task-card"><div class="task-top"><span class="task-name">${esc(entry.source || 'تطبيق')}</span><span class="status-pill failed">${esc(entry.level || 'error')}</span></div><div class="task-details">${esc(entry.timestamp || '')}</div><div class="task-details">${esc(entry.message || '')}</div></article>`).join('') : '<div class="empty">لا توجد أخطاء مهمة مسجلة.</div>';
    } catch (error) {
      list.innerHTML = `<div class="empty">تعذر تحميل سجل الأخطاء: ${esc(error.message)}</div>`;
    }
  }

  function bindEvents() {
    $$('.nav-link[data-view]').forEach(button => button.addEventListener('click', () => showView(button.dataset.view)));
    $$('[data-goto]').forEach(button => button.addEventListener('click', () => showView(button.dataset.goto)));
    $('#refreshButton').addEventListener('click', refreshCurrentView);
    $('#logoForm').addEventListener('submit', uploadLogo);
    $('#pushForm').addEventListener('submit', sendPushNotification);
    $('#reloadLibraries').addEventListener('click', loadLibraries);
    $('#refreshTasks').addEventListener('click', loadTasks);
    $('#updatesCheck').addEventListener('click', async () => {
      try { await api('/api/admin/updates/check', {method:'POST', body:'{}'}); toast('بدأ فحص التحديثات.'); await loadUpdates(); }
      catch (error) { toast(error.message, true); }
    });
    $('#updatesStart').addEventListener('click', async () => {
      const current = $('#updatesCurrentVersion')?.textContent?.trim();
      const latest = $('#updatesLatestVersion')?.textContent?.trim();
      if (!window.confirm(`تحديث MarzouqiFlix؟\nالإصدار الحالي: ${current || 'غير معروف'}\nالإصدار الجديد: ${latest || 'غير معروف'}\nسيتم إيقاف الخادم مؤقتاً وتثبيت التحديث تلقائياً.`)) return;
      try {
        const confirmation = await api('/api/admin/updates/confirm', {method:'POST', body:'{}'});
        await api('/api/admin/updates/start', {method:'POST', body: JSON.stringify({confirmed:true, expected_version:confirmation.expected_version, confirmation_token:confirmation.confirmation_token})});
        toast('بدأ تنزيل التحديث.'); await loadUpdates();
      }
      catch (error) { toast(error.message, true); }
    });
    $('#updatesHistoryRefresh').addEventListener('click', loadUpdates);
    $('#errorLogRefresh')?.addEventListener('click', loadErrorLog);
    $('#updatesSettingsForm').addEventListener('submit', async event => {
      event.preventDefault();
      try {
        await api('/api/admin/updates/settings', {method:'POST', body:JSON.stringify({auto_check_enabled:$('#updatesAutoCheck').checked, check_interval_hours:Number($('#updatesInterval').value)})});
        toast('تم حفظ إعدادات التحديثات.'); await loadUpdates();
      } catch (error) { toast(error.message, true); }
    });
    $('#addLiveChannel').addEventListener('click', () => {
      state.liveConfig.channels.push({ id: Date.now(), title: '', category: 'مباشر', url: '', logo: '' });
      renderLiveChannels();
    });
    $('#saveLiveConfig').addEventListener('click', saveLiveConfig);
    $('#liveChannelsList').addEventListener('click', async event => {
      const button = event.target.closest('.delete-live-channel');
      if (!button) return;
      if (!confirm('حذف هذه القناة من صفحة البث؟')) return;
      const row = button.closest('[data-live-channel]');
      row.remove();
      if (!$('#liveChannelsList').querySelector('[data-live-channel]')) $('#liveChannelsList').innerHTML = '<div class="empty">لا توجد قنوات بعد. أضف رابط بث من الزر أعلاه.</div>';
      await saveLiveConfig();
    });
    $('#liveMatchDay').value = yemenToday();
    $('#liveMatchForm').addEventListener('submit', async event => {
      event.preventDefault();
      const existingId = Number($('#liveMatchId').value);
      const match = {
        id: existingId || Date.now(), day: $('#liveMatchDay').value, kickoff: $('#liveMatchKickoff').value,
        league: $('#liveMatchLeague').value.trim(), home: $('#liveMatchHome').value.trim(), away: $('#liveMatchAway').value.trim(),
        status: $('#liveMatchStatus').value,
        homeScore: $('#liveMatchHomeScore').value === '' ? null : Number($('#liveMatchHomeScore').value),
        awayScore: $('#liveMatchAwayScore').value === '' ? null : Number($('#liveMatchAwayScore').value),
      };
      const current = state.liveConfig.matches || [];
      state.liveConfig.matches = existingId ? current.map(item => Number(item.id) === existingId ? match : item) : [...current, match];
      await saveLiveConfig();
      resetLiveMatchForm();
    });
    $('#liveMatchesRows').addEventListener('click', async event => {
      const editButton = event.target.closest('.edit-live-match');
      const deleteButton = event.target.closest('.delete-live-match');
      const id = Number((editButton || deleteButton)?.dataset.id);
      if (!id) return;
      const matches = state.liveConfig.matches || [];
      const match = matches.find(item => Number(item.id) === id);
      if (!match) return;
      if (editButton) {
        $('#liveMatchId').value = String(match.id); $('#liveMatchLeague').value = match.league || '';
        $('#liveMatchDay').value = match.day || yemenToday(); $('#liveMatchHome').value = match.home || '';
        $('#liveMatchAway').value = match.away || ''; $('#liveMatchKickoff').value = match.kickoff || '';
        $('#liveMatchStatus').value = match.status || 'قادمة';
        $('#liveMatchHomeScore').value = match.homeScore ?? ''; $('#liveMatchAwayScore').value = match.awayScore ?? '';
        $('#saveLiveMatch').innerHTML = '<i class="fa-solid fa-floppy-disk"></i> حفظ المباراة';
        $('#cancelLiveMatchEdit').hidden = false;
        $('#liveMatchForm').scrollIntoView({ behavior: 'smooth', block: 'center' });
      } else if (confirm('حذف هذه المباراة من الجدول؟')) {
        state.liveConfig.matches = matches.filter(item => Number(item.id) !== id);
        await saveLiveConfig();
      }
    });
    $('#cancelLiveMatchEdit').addEventListener('click', resetLiveMatchForm);
    $('#contentSearchButton').addEventListener('click', () => { state.contentPage = 1; loadContent(); });
    $('#contentTypeFilter').addEventListener('change', () => { state.contentPage = 1; loadContent(); });
    $('#contentSearch').addEventListener('input', () => {
      clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(() => { state.contentPage = 1; loadContent(); }, 300);
    });
    $('#contentSearch').addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); state.contentPage = 1; loadContent(); } });
    $('#contentPrev').addEventListener('click', () => { if (state.contentPage > 1) { state.contentPage--; loadContent(); } });
    $('#contentNext').addEventListener('click', () => { if (state.contentPage * state.contentPerPage < state.contentTotal) { state.contentPage++; loadContent(); } });
    const saveAutoSyncButton = $('#saveAutoSync');
    if (saveAutoSyncButton) saveAutoSyncButton.addEventListener('click', async event => {
      const toggle = $('#autoSyncEnabled');
      if (!toggle) return;
      event.currentTarget.disabled = true;
      try {
        const result = await api('/api/admin/auto-sync', { method: 'POST', body: JSON.stringify({ enabled: toggle.checked }) });
        toast(result.message || 'تم حفظ إعداد المزامنة.');
        await loadSettings();
      } catch (error) { toast(error.message, true); }
      finally { event.currentTarget.disabled = false; }
    });
    const saveBackupSettingsButton = $('#saveDatabaseBackupSettings');
    if (saveBackupSettingsButton) saveBackupSettingsButton.addEventListener('click', async event => {
      const button = event.currentTarget;
      const interval = Number($('#databaseBackupInterval').value);
      const keep = Number($('#databaseBackupKeep').value);
      if (!Number.isInteger(interval) || interval < 1 || interval > 720 || !Number.isInteger(keep) || keep < 1 || keep > 1000) {
        toast('الفترة يجب أن تكون 1–720 ساعة، وعدد النسخ 1–1000.', true); return;
      }
      button.disabled = true;
      try {
        const result = await api('/api/admin/backups/settings', { method: 'POST', body: JSON.stringify({
          enabled: $('#databaseBackupEnabled').checked,
          on_new_content: $('#databaseBackupOnNewContent').checked,
          interval_hours: interval,
          keep_count: keep,
        }) });
        toast(result.message || 'تم حفظ إعدادات النسخ.');
        await loadDatabaseBackups();
      } catch (error) { toast(error.message, true); }
      finally { button.disabled = false; }
    });
    const createBackupButton = $('#createDatabaseBackupNow');
    if (createBackupButton) createBackupButton.addEventListener('click', async event => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const result = await api('/api/admin/backups/create', { method: 'POST', body: JSON.stringify({}) });
        toast(`${result.message} ${result.filename || ''}`);
        await loadDatabaseBackups();
      } catch (error) { toast(error.message, true); }
      finally { button.disabled = false; }
    });
    $('#refreshDatabaseBackups')?.addEventListener('click', loadDatabaseBackups);
    $('#databaseBackupList')?.addEventListener('click', event => {
      const button = event.target.closest('.restore-database-backup');
      if (button) restoreDatabaseBackup(button.dataset.backupFilename, button);
    });
    const homepageSectionList = $('#homepageSectionList');
    if (homepageSectionList) homepageSectionList.addEventListener('click', event => {
      const button = event.target.closest('.home-move-up, .home-move-down');
      if (!button) return;
      const row = button.closest('[data-home-section]');
      if (button.classList.contains('home-move-up')) {
        const previous = row.previousElementSibling;
        if (previous) row.parentElement.insertBefore(row, previous);
      } else {
        const next = row.nextElementSibling;
        if (next) row.parentElement.insertBefore(next, row);
      }
    });
    const homepageCategorySectionList = $('#homepageCategorySectionList');
    if (homepageCategorySectionList) homepageCategorySectionList.addEventListener('click', event => {
      const button = event.target.closest('.home-category-move-up, .home-category-move-down');
      if (!button) return;
      const row = button.closest('[data-home-category-section]');
      if (button.classList.contains('home-category-move-up')) {
        const previous = row.previousElementSibling;
        if (previous) row.parentElement.insertBefore(row, previous);
      } else {
        const next = row.nextElementSibling;
        if (next) row.parentElement.insertBefore(next, row);
      }
    });
    const saveHomepageButton = $('#saveHomepageSettings');
    if (saveHomepageButton) saveHomepageButton.addEventListener('click', async event => {
      event.preventDefault();
      const button = event.currentTarget;
      const sections = $$('[data-home-section]', $('#homepageSectionList')).map(row => ({
        id: row.dataset.id,
        title: $('.homepage-title', row).value.trim(),
        enabled: $('.homepage-enabled', row).checked,
      }));
      const category_sections = $$('[data-home-category-section]', $('#homepageCategorySectionList')).map(row => ({
        id: Number(row.dataset.id),
        enabled: $('.homepage-category-enabled', row).checked,
      }));
      if (sections.some(section => !section.title)) { toast('اكتب عنواناً لكل قسم قبل الحفظ.', true); return; }
      button.disabled = true;
      try {
        await api('/api/admin/homepage-settings', { method: 'POST', body: JSON.stringify({ sections, category_sections, show_categories: $('#homepageShowCategories').checked }) });
        toast('تم حفظ إعدادات الصفحة الرئيسية.');
      } catch (error) { toast(error.message, true); }
      finally { button.disabled = false; }
    });
    $('#tmdbBulkPreview').addEventListener('click', () => { state.tmdbSyncOffset = 0; previewTmdbBulk(); });
    $('#tmdbBulkPrev').addEventListener('click', () => { state.tmdbSyncOffset = Math.max(0, state.tmdbSyncOffset - 50); previewTmdbBulk(); });
    $('#tmdbBulkNext').addEventListener('click', () => { state.tmdbSyncOffset += 50; previewTmdbBulk(); });
    $('#tmdbBulkApply').addEventListener('click', applyTmdbBulk);
    $('#tmdbBulkResults').addEventListener('change', event => {
      if (event.target.matches('.tmdb-sync-check')) {
        $('#tmdbBulkApply').disabled = !$('#tmdbBulkResults').querySelector('.tmdb-sync-check:checked');
      }
    });
    $('#closeContentEdit').addEventListener('click', closeContentEdit);
    $('#cancelContentEdit').addEventListener('click', closeContentEdit);
    $('#contentEditModal').addEventListener('click', event => {
      if (event.target === event.currentTarget) closeContentEdit();
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !$('#contentEditModal').hidden) closeContentEdit();
    });
    $('#contentEditForm').addEventListener('submit', async event => {
      event.preventDefault();
      const submitButton = event.currentTarget.querySelector('button[type="submit"]');
      if (submitButton && submitButton.disabled) return;
      if (submitButton) submitButton.disabled = true;
      const form = new FormData();
      form.append('title', $('#editTitle').value.trim());
      form.append('description', $('#editDescription').value);
      form.append('tmdb_id', $('#editTmdbId').value.trim());
      form.append('tmdb_media_type', $('#editTmdbType').value);
      form.append('tmdb_sync_locked', $('#editProtectManual').checked ? '1' : '0');
      const original = state.contentEditOriginal || {};
      const editFields = { editSeriesTitle: 'series_title', editYear: 'year', editCountry: 'country', editDuration: 'duration', editTmdbRating: 'tmdb_rating', editVoteCount: 'tmdb_vote_count', editAgeRating: 'age_rating', editOriginalTitle: 'original_title', editGenres: 'genres', editCast: 'cast', editCrew: 'crew' };
      Object.entries(editFields).forEach(([id, field]) => {
        const value = $(`#${id}`).value;
        if (value !== original[id]) form.append(field, value);
      });
      const refreshTmdb = $('#editRefreshTmdb');
      form.append('refresh_tmdb', refreshTmdb && refreshTmdb.checked ? '1' : '0');
      if ($('#editPoster').files[0]) form.append('poster', $('#editPoster').files[0]);
      if ($('#editBackdrop').files[0]) form.append('backdrop', $('#editBackdrop').files[0]);
      if (refreshTmdb && refreshTmdb.checked) toast('جارٍ حفظ التعديل وتحديث البيانات من TMDb…');
      try {
        const response = await fetch(`/api/admin/content/${Number($('#editContentId').value)}`, {method:'POST', body:form, credentials:'same-origin'});
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || 'تعذر حفظ التعديلات.');
        closeContentEdit();
        if (data.tmdb_refreshed) toast('تم حفظ التعديلات وتحديث بيانات المحتوى من TMDb.');
        else if (data.tmdb_message) toast(`حُفظ التعديل محلياً. ${data.tmdb_message}`);
        else toast('تم حفظ تعديلات المحتوى.');
        await loadContent();
      } catch (error) { toast(error.message, true); }
      finally { if (submitButton) submitButton.disabled = false; }
    });
    $('#categoryForm').addEventListener('submit', async event => {
      event.preventDefault();
      const button = event.currentTarget.querySelector('button[type="submit"]');
      button.disabled = true;
      try {
        const parentValue = Number($('#categoryParent').value);
        await api('/api/admin/categories', {method:'POST', body:JSON.stringify({name:$('#categoryName').value.trim(), parent_id:parentValue > 0 ? parentValue : null, icon:$('#categoryIcon')?.value || 'fa-folder'})});
        event.currentTarget.reset(); toast('تمت إضافة القسم.'); await loadAdminCategories(); await loadCategories();
      } catch (error) { toast(error.message, true); }
      finally { button.disabled = false; }
    });
    $('#libraryForm').addEventListener('submit', async event => {
      event.preventDefault();
      const form = event.currentTarget;
      const button = $('#addLibraryButton');
      button.disabled = true;
      try {
        const payload = Object.fromEntries(new FormData(form));
        await api('/api/libraries', { method: 'POST', body: JSON.stringify(payload) });
        form.reset();
        toast('أُضيفت المكتبة. ابدأ الفحص من بطاقتها عند التأكد من توفر المسار.');
        await loadLibraries();
      } catch (error) { toast(error.message, true); }
      finally { button.disabled = false; }
    });
    $('#passwordForm').addEventListener('submit', async event => {
      event.preventDefault();
      const current = $('#currentPassword').value;
      const next = $('#newPassword').value;
      if (next !== $('#confirmPassword').value) { toast('كلمتا المرور الجديدتان غير متطابقتين.', true); return; }
      try {
        const result = await api('/api/admin/settings', { method: 'POST', body: JSON.stringify({ current_password: current, new_password: next }) });
        event.currentTarget.reset();
        toast(result.message || 'تم تحديث كلمة المرور.');
      } catch (error) { toast(error.message, true); }
    });
    $('#tmdbForm').addEventListener('submit', async event => {
      event.preventDefault();
      const apiKey = $('#tmdbApiKey').value.trim();
      const bearer = $('#tmdbBearer').value.trim();
      if (Boolean(apiKey) === Boolean(bearer)) { toast('أدخل مفتاح API v3 أو رمز Bearer v4 واحداً فقط.', true); return; }
      try {
        const result = await api('/api/admin/settings/tmdb', { method: 'POST', body: JSON.stringify({ api_key: apiKey, bearer_token: bearer }) });
        event.currentTarget.reset();
        toast(result.message || 'حُفظ اعتماد TMDb.');
        await loadSettings();
        if (state.view === 'libraries') await loadLibraries();
      } catch (error) { toast(error.message, true); }
    });
    $('#clearTmdbButton').addEventListener('click', async () => {
      if (!window.confirm('إزالة اعتماد TMDb المحفوظ من إعدادات هذا الخادم؟')) return;
      try {
        const result = await api('/api/admin/settings/tmdb', { method: 'POST', body: JSON.stringify({ clear: true }) });
        toast(result.message || 'أُزيل مفتاح TMDb.');
        await loadSettings();
        if (state.view === 'libraries') await loadLibraries();
      } catch (error) { toast(error.message, true); }
    });
    $('#mobileMenu').addEventListener('click', () => { $('#sidebar').classList.add('open'); $('#navOverlay').classList.add('show'); });
    $('#navOverlay').addEventListener('click', () => { $('#sidebar').classList.remove('open'); $('#navOverlay').classList.remove('show'); });
    window.addEventListener('hashchange', () => showView(location.hash.slice(1) || 'overview', false));
    window.setInterval(() => { if (document.visibilityState === 'visible') loadLibraries(); }, 60000);
  }

  document.addEventListener('DOMContentLoaded', async () => {
    const contentModal = $('#contentEditModal');
    if (contentModal) { contentModal.hidden = true; contentModal.style.display = 'none'; }
    bindEvents();
    await loadIdentity();
    loadCategories();
    loadAdminCategories();
    showView(location.hash.slice(1) || 'overview', false);
  });
})();
