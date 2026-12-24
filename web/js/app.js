/* Gensh — UI shell, router, views */
(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const view = $('#view');
  const topbar = $('#topbar');

  const SRC_LABEL = { ddr: 'دراما كافيه', akwam: 'أكوام', laroza: 'لاروزا', myseed: 'ماي سيد' };
  const SRC_ORDER = ['all', 'ddr', 'akwam', 'laroza', 'myseed'];
  const SORTS = [
    { v: 'new', t: 'الأحدث' },
    { v: 'rating', t: 'الأعلى تقييمًا' },
    { v: 'year', t: 'الأحدث إنتاجًا' },
    { v: 'year_asc', t: 'الأقدم إنتاجًا' },
    { v: 'title', t: 'أبجديًا' },
  ];
  const SRC_KEY = 'gensh_home_src';
  const srcLabel = (s) => SRC_LABEL[s] || (s ? String(s) : '');
  const fmtN = (n) => Number(n || 0).toLocaleString('en-US');

  const state = {
    route: '',
    home: null,
    homeMap: new Map(),
    homeSource: 'all',
    cats: null,
    items: new Map(),
    browse: null,
    browsePage: 1,
    browseKind: null,
    browseLoading: false,
    browseEnd: false,
    browseGen: 0,
    browseIO: null,
    hubFacets: null,
    hubTotal: null,
    detail: null,
    detailId: null,
    heroStop: null,
    abort: null,
  };
  let viewSeq = 0;

  /* ---------------------------------------------------------------- utils */
  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

  const PLACE = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0f1512"/><stop offset="1" stop-color="#060907"/></linearGradient></defs><rect width="300" height="450" fill="url(#g)"/></svg>');

  const ARROW = '<svg viewBox="0 0 24 24" class="ic"><path d="M15.4 6.4L14 5l-7 7 7 7 1.4-1.4L9.8 12z"/></svg>';
  const PLAY = '<svg viewBox="0 0 24 24" class="ic"><path d="M8 5.1v13.8c0 .8.9 1.3 1.6.9l10.8-6.9c.7-.4.7-1.4 0-1.8L9.6 4.2C8.9 3.8 8 4.3 8 5.1z"/></svg>';
  const INFO = '<svg viewBox="0 0 24 24" class="ic"><path d="M12 2a10 10 0 100 20 10 10 0 000-20zm1 15h-2v-6h2zm0-8h-2V7h2z"/></svg>';
  const STAR = '<svg viewBox="0 0 24 24" class="ic" style="width:11px;height:11px"><path d="M12 2l3 6.3 6.9 1-5 4.9 1.2 6.9L12 17.8 5.9 21.1 7.1 14.2l-5-4.9 6.9-1z"/></svg>';

  function toast(msg, ms = 2200) {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(t._t);
    t._t = setTimeout(() => t.classList.remove('show'), ms);
  }

  function epsLabel(n) {
    n = Number(n) || 0;
    if (n <= 0) return 'حلقات';
    if (n === 2) return 'حلقتان';
    if (n >= 3 && n <= 10) return n + ' حلقات';
    return n + ' حلقة';
  }

  // Direct CDN images first (fast, edge-cached upstream); /img proxy is the
  // fallback for any host that blocks hotlinking.
  const proxyOf = (u) => (u && /^https?:/i.test(u)) ? '/img?u=' + encodeURIComponent(u) : (u || PLACE);
  const artOf = (it) => (it && (it.backdrop || it.poster || it.backdropProxy || it.posterProxy)) || '';
  const posterOf = (it) => (it && (it.poster || it.backdrop || it.posterProxy || it.backdropProxy)) || '';
  document.addEventListener('error', (e) => {
    const img = e.target;
    if (!img || img.tagName !== 'IMG') return;
    const cur = img.getAttribute('src') || '';
    if (!img.dataset.fb && /^https?:/i.test(cur)) {
      img.dataset.fb = '1';
      img.src = proxyOf(cur);
      return;
    }
    if (cur !== PLACE) { img.classList.add('loaded'); img.src = PLACE; }
  }, true);

  function beginView() {
    viewSeq += 1;
    if (state.abort) { try { state.abort.abort(); } catch (e) {} }
    state.abort = new AbortController();
    if (state.heroStop) { try { state.heroStop(); } catch (e) {} state.heroStop = null; }
    if (state.browseIO) { try { state.browseIO.disconnect(); } catch (e) {} state.browseIO = null; }
    clearTimeout(pollTimer);
    state.browseLoading = false;
    return viewSeq;
  }
  const isCurrent = (seq) => seq === viewSeq;

  /* ---------------------------------------------------------- lazy images */
  // A failed artwork URL walks the fallback chain (direct CDN -> app proxy
  // /img -> local placeholder) instead of leaving a hole in the card.
  const PLACE_FINAL = 'data:image/svg+xml;utf8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450" viewBox="0 0 300 450">' +
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#1c1530"/>' +
    '<stop offset="1" stop-color="#2a1f3f"/></linearGradient></defs>' +
    '<rect width="300" height="450" fill="url(#g)"/>' +
    '<circle cx="150" cy="190" r="46" fill="rgba(255,255,255,.07)"/>' +
    '<path d="M150 160v60M120 190h60" stroke="rgba(255,255,255,.16)" stroke-width="6" stroke-linecap="round"/>' +
    '</svg>');
  function posterFallbacks(img, raw) {
    const list = [];
    if (!raw) return list;
    try {
      const u = new URL(raw, location.href);
      // Cloudflare image resizing variants are the usual culprit when a CDN
      // refuses direct hotlinks: retry the bare original through the proxy.
      if (!/\/img$/.test(location.pathname) && u.origin !== location.origin && /^https?:$/.test(u.protocol)) {
        list.push('/img?u=' + encodeURIComponent(raw));
      }
    } catch (e) { /* ignore */ }
    return list;
  }
  // Reflect the loaded artwork's own aspect ratio on the card. Wide artwork
  // gets a 16:9 frame, posters a 2:3 frame: no cropping, no empty bands, and
  // cards in a row size themselves to the picture they actually show.
  function shapeMedia(img) {
    const media = img.closest && img.closest('.card-media');
    if (!media || !img.naturalWidth || !img.naturalHeight) return;
    const w = img.naturalWidth, h = img.naturalHeight;
    let ratio = Math.max(0.6, Math.min(1.9, w / h));
    ratio = Math.round(ratio * 10) / 10;
    const key = String(ratio);
    if (media.dataset.ratio !== key) {
      media.dataset.ratio = key;
      media.style.setProperty('--ar', String(ratio));
      // the card takes the width its picture needs at the shared row height;
      // grid cells are already flexible, so only the carousels set an
      // explicit width (a fixed width in a grid track overflows its column)
      const rowH = media.closest('.grid') ? 250 : (media.closest('.scroller') && media.closest('.card.wide') ? 164 : 172);
      const cardEl = media.closest('.card');
      if (cardEl && !cardEl.closest('.grid')) {
        const maxW = cardEl.classList.contains('wide') ? 460 : 340;
        const minW = cardEl.classList.contains('wide') ? 180 : 110;
        cardEl.style.width = Math.round(Math.max(minW, Math.min(maxW, ratio * rowH))) + 'px';
      }
    }
    media.classList.toggle('media-wide', ratio > 1.12);
    media.classList.toggle('media-contain', ratio < 0.62);
  }
  function armImg(img) {
    if (img._armed) return;
    img._armed = true;
    img.addEventListener('load', () => { img.classList.add('loaded'); shapeMedia(img); }, { once: true });
    let prev = img.getAttribute('src') || '';
    if (img.currentSrc) prev = img.currentSrc;
    img._alts = posterFallbacks(img, img.getAttribute('data-src'));
    const step = function () {
      if (img._alts && img._alts.length) {
        const nxt = img._alts.shift();
        if (nxt && nxt !== prev) { prev = nxt; img.src = nxt; return; }
      }
      img.onerror = null;
      img.src = PLACE_FINAL;
      img.classList.add('art-fail');
    };
    img.addEventListener('error', step);
  }
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      const img = e.target;
      io.unobserve(img);
      const src = img.getAttribute('data-src');
      if (!src) continue;
      img.addEventListener('load', () => img.classList.add('loaded'), { once: true });
      armImg(img);
      img.src = src;
    }
  }, { rootMargin: '500px 0px' });

  function hydrateImages(root = document) {
    $$('img[data-src]', root).forEach((img) => io.observe(img));
  }

  /* ------------------------------------------------------- scroll reveal */
  const revealIO = ('IntersectionObserver' in window) ? new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      revealIO.unobserve(e.target);
      e.target.classList.add('in');
    }
  }, { rootMargin: '0px 0px -6% 0px', threshold: 0.01 }) : null;
  function hydrateReveal(root = document) {
    if (!revealIO) { $$('.reveal', root).forEach((el) => el.classList.add('in')); return; }
    $$('.reveal', root).forEach((el) => {
      if (el.classList.contains('in')) return;
      const r = el.getBoundingClientRect();
      if (r.top < window.innerHeight * 0.96) el.classList.add('in');
      else revealIO.observe(el);
    });
  }

  /* --------------------------------------------------------------- 3D tilt */
  const finePointer = !window.matchMedia || (window.matchMedia('(hover:hover) and (pointer:fine)').matches &&
    !window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  let tiltEl = null, tiltRAF = 0, tiltX = 0, tiltY = 0;
  if (finePointer) document.addEventListener('pointermove', (e) => {
    const card = e.target.closest ? e.target.closest('.card') : null;
    if (card !== tiltEl) {
      if (tiltEl) {
        const prev = tiltEl.querySelector('.card-inner');
        if (prev) prev.style.transform = '';
      }
      tiltEl = card;
    }
    if (!card) return;
    const r = card.getBoundingClientRect();
    tiltX = ((e.clientY - r.top) / r.height - 0.5) * -7;
    tiltY = ((e.clientX - r.left) / r.width - 0.5) * 7;
    if (tiltRAF) return;
    tiltRAF = requestAnimationFrame(() => {
      tiltRAF = 0;
      if (!tiltEl) return;
      const inner = tiltEl.querySelector('.card-inner');
      if (inner) inner.style.transform = `rotateX(${tiltX.toFixed(2)}deg) rotateY(${tiltY.toFixed(2)}deg) translateY(-4px)`;
    });
  }, { passive: true });

  /* --------------------------------------------------- warm-up / prefetch */
  const warmed = new Set();
  function warm(id) {
    if (!id) return;
    if (warmed.size > 500) warmed.clear();
    if (!warmed.has(id)) {
      warmed.add(id);
      API.warm(id).catch(() => warmed.delete(id));
    }
  }
  const warmIO = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      warmIO.unobserve(e.target);
      if (warmed.size >= 90) continue;
      warm(e.target.dataset.id);
    }
  }, { rootMargin: '0px 0px -6% 0px' });
  function hydrateWarm(root = document) {
    if (!('IntersectionObserver' in window)) return;
    $$('.card[data-id]', root).forEach((c) => { if (!warmed.has(c.dataset.id)) warmIO.observe(c); });
  }
  document.addEventListener('pointerenter', (e) => {
    const card = e.target.closest ? e.target.closest('.card[data-id]') : null;
    if (card && card.dataset.id) warm(card.dataset.id);
  }, true);
  document.addEventListener('focusin', (e) => {
    const card = e.target.closest ? e.target.closest('.card[data-id]') : null;
    if (card && card.dataset.id) warm(card.dataset.id);
  });

  /* --------------------------------------------- episode-level prefetching */
  const warmedEps = new Set();
  function warmEp(ep) {
    if (!ep || warmedEps.has(ep)) return;
    if (warmedEps.size > 600) warmedEps.clear();
    warmedEps.add(ep);
    API.warmEp(ep).catch(() => warmedEps.delete(ep));
  }
  const warmEpIO = ('IntersectionObserver' in window) ? new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      warmEpIO.unobserve(e.target);
      if (warmedEps.size >= 160) continue;
      warmEp(e.target.dataset.ep);
    }
  }, { rootMargin: '400px 0px' }) : null;
  function hydrateWarmEps(root = document) {
    if (!warmEpIO) return;
    $$('.ep-card[data-ep]', root).forEach((el) => {
      if (!warmedEps.has(el.dataset.ep)) warmEpIO.observe(el);
    });
  }
  document.addEventListener('pointerenter', (e) => {
    const el = e.target.closest ? e.target.closest('.ep-card[data-ep], .ep-row[data-ep]') : null;
    if (el && el.dataset.ep) warmEp(el.dataset.ep);
  }, true);

  const S_EP = 'مسلسل', S_MOVIE = 'فيلم', S_OPEN = 'افتح الصفحة', S_WATCH = 'شاهد';
  /* --------------------------------------------------------------- cards */
  function remember(items) {
    (items || []).forEach((it) => { if (it && it.id) state.items.set(it.id, it); });
    if (state.items.size > 2500) {
      const keep = new Set();
      (items || []).forEach((it) => keep.add(it.id));
      Array.from(state.items.keys()).slice(0, 600).forEach((k) => { if (!keep.has(k)) state.items.delete(k); });
    }
    return items || [];
  }

  function itemHash(id) {
    return '#/item/' + encodeURIComponent(id || '');
  }

  function card(item, opts = {}) {
    const wide = opts.wide;
    const pct = opts.pct;
    const sub = [item.year, item.kind === 'series' ? S_EP : S_MOVIE, item.quality].filter(Boolean);
    const badge = item.kind === 'series'
      ? `<span class="card-badge">${item.ep_count ? epsLabel(item.ep_count) : S_EP}</span>` : '';
    const rate = item.rating ? `<span class="card-rate">${STAR}${item.rating.toFixed(1)}</span>` : '';
    // A real anchor: cards can be dragged into a new Chrome tab, middle-clicked
    // and copied like any other link. The click delegation still handles play.
    return `
    <article class="card ${wide ? 'wide' : ''} enter" style="--i:${opts.i != null ? opts.i : 0}" data-id="${esc(item.id)}" data-kind="${esc(item.kind)}" tabindex="0">
      <a class="card-inner" href="${esc(itemHash(item.id))}" draggable="true" aria-label="${esc(item.title)}">
        <span class="card-media">
          <img data-src="${esc(posterOf(item))}" alt="${esc(item.title)}" loading="lazy" decoding="async" draggable="false" src="${PLACE}">
          ${badge}${rate}
          ${pct != null ? `<span class="card-progress"><i style="width:${Math.max(3, Math.min(100, pct))}%"></i></span>` : ''}
          <span class="card-hover">
            <span class="card-play">${PLAY}</span>
            <span>${item.kind === 'series' ? S_OPEN : S_WATCH}</span>
          </span>
        </span>
        <span class="card-body">
          <span class="card-name">${esc(item.title)}</span>
          <span class="card-sub">${sub.map(esc).join('<i></i>')}</span>
        </span>
      </a>
    </article>`;
  }

  function skeletons(n = 8) {
    return Array.from({ length: n }).map(() => `
      <div class="sk-card"><div class="sk poster"></div><div class="sk line"></div><div class="sk line short"></div></div>`).join('');
  }

  /* ---------------------------------------------------------------- hero */
  function heroBlock(items) {
    if (!items.length) return '';
    const first = items[0];
    return `
    <section class="hero" id="hero">
      <div class="hero-media"><img id="hero-img" src="${esc(artOf(first))}" alt=""></div>
      <div class="hero-inner" id="hero-inner">
        <div class="hero-badges" id="hero-badges">
          <span class="pill green">${first.kind === 'series' ? 'مسلسل' : 'فيلم'}</span>
          ${first.quality ? `<span class="pill">${esc(first.quality)}</span>` : ''}
          ${first.rating ? `<span class="pill star">${STAR} ${first.rating.toFixed(1)}</span>` : ''}
          ${first.year ? `<span class="pill">${esc(first.year)}</span>` : ''}
        </div>
        <h1 class="hero-title" id="hero-title">${esc(first.title)}</h1>
        <div class="hero-meta" id="hero-meta">
          ${first.kind === 'series' ? `<span>${epsLabel(first.ep_count)}</span><span class="dot"></span>` : ''}
          <span>${esc(srcLabel(first.source))}</span>
          ${first.genres ? `<span class="dot"></span><span>${esc(first.genres.split(',')[0])}</span>` : ''}
        </div>
        <p class="hero-plot" id="hero-plot">${esc(first.plot || '')}</p>
        <div class="hero-actions">
          <button class="btn primary" data-hero-play>${PLAY}<span>${first.kind === 'series' ? 'شاهد الحلقة الأولى' : 'شاهد'}</span></button>
          <button class="btn ghost" data-hero-info>${INFO}<span>التفاصيل</span></button>
        </div>
      </div>
      <div class="hero-dots">${items.map((_, i) => `<i class="${i === 0 ? 'on' : ''}"></i>`).join('')}</div>
    </section>`;
  }

  function heroWire(items, seq) {
    if (!items.length) return;
    const hero = $('#hero');
    if (!hero) return;
    let idx = 0, timer = 0;
    const img = $('#hero-img'), title = $('#hero-title'), meta = $('#hero-meta'), plot = $('#hero-plot');
    const inner = $('#hero-inner'), dots = $$('.hero-dots i');
    const playBtn = $('[data-hero-play]', hero), infoBtn = $('[data-hero-info]', hero);

    const preload = (i) => {
      const it = items[(i + items.length) % items.length];
      if (!it) return;
      const u = artOf(it);
      if (u) { const im = new Image(); im.src = u; }
    };
    let applySeq = 0;
    const apply = (i, animate) => {
      if (!isCurrent(seq)) return;
      idx = i;
      const it = items[i];
      const s = ++applySeq;
      const src = artOf(it);
      const swap = () => {
        if (s !== applySeq || !isCurrent(seq)) return;
        img.src = src;
        img.style.opacity = 1;
      };
      img.style.opacity = 0;
      const next = new Image();
      next.onload = swap;
      next.onerror = swap;
      next.src = src;
      if (animate && inner) {
        inner.classList.remove('swap');
        void inner.offsetWidth;
        inner.classList.add('swap');
      }
      title.textContent = it.title;
      meta.innerHTML = `${it.kind === 'series' ? `<span>${epsLabel(it.ep_count)}</span><span class="dot"></span>` : ''}
        <span>${esc(srcLabel(it.source))}</span>
        ${it.year ? `<span class="dot"></span><span>${esc(it.year)}</span>` : ''}
        ${it.rating ? `<span class="dot"></span><span>${it.rating.toFixed(1)} ★</span>` : ''}`;
      plot.textContent = it.plot || '';
      dots.forEach((d, k) => d.classList.toggle('on', k === i));
      wrapBadges(it);
      preload(i + 1);
      warm(it.id);
    };
    const wrapBadges = (it) => {
      const badges = $('#hero-badges');
      if (!badges) return;
      badges.innerHTML = `<span class="pill green">${it.kind === 'series' ? 'مسلسل' : 'فيلم'}</span>
        ${it.quality ? `<span class="pill">${esc(it.quality)}</span>` : ''}
        ${it.rating ? `<span class="pill star">${STAR} ${it.rating.toFixed(1)}</span>` : ''}
        ${it.year ? `<span class="pill">${esc(it.year)}</span>` : ''}`;
    };
    const go = (i) => { apply((i + items.length) % items.length, true); restart(); };
    const restart = () => {
      clearInterval(timer);
      timer = setInterval(() => { if (isCurrent(seq)) apply((idx + 1) % items.length, true); else clearInterval(timer); }, 9000);
    };

    playBtn.onclick = () => {
      const it = items[idx];
      warm(it.id);
      openWatch(it.id, null, null, it);
    };
    infoBtn.onclick = () => { location.hash = '#/item/' + encodeURIComponent(items[idx].id); };
    dots.forEach((d, i) => d.addEventListener('click', () => go(i)));

    if (finePointer) {
      hero.addEventListener('pointermove', (e) => {
        if (!isCurrent(seq)) return;
        const r = hero.getBoundingClientRect();
        const x = (e.clientX - r.left) / r.width - 0.5;
        const y = (e.clientY - r.top) / r.height - 0.5;
        inner.style.transform = `translate3d(${(-x * 14).toFixed(1)}px, ${(-y * 10).toFixed(1)}px, 0)`;
      }, { passive: true });
      hero.addEventListener('pointerleave', () => { inner.style.transform = ''; });
    }

    apply(0);
    restart();
    state.heroStop = () => clearInterval(timer);
  }

  function rowBlock(title, items, opts = {}) {
    if (!items || !items.length) return '';
    const id = 'row-' + Math.random().toString(36).slice(2, 8);
    const more = opts.more ? `<a class="row-more" href="${esc(opts.more)}" aria-label="عرض كل ${esc(title)}"><span>عرض الكل</span>${ARROW}</a>` : '';
    return `
    <section class="row reveal">
      <div class="row-head"><h2 class="row-title">${esc(title)}</h2>${more}</div>
      <div class="row-wrap">
        <button class="arrow prev" data-arrow="prev" aria-label="السابق">${ARROW}</button>
        <div class="scroller" id="${id}">${items.map((it, i) => card(it, Object.assign({}, opts, { i }))).join('')}</div>
        <button class="arrow next" data-arrow="next" aria-label="التالي">${ARROW}</button>
      </div>
    </section>`;
  }

  function wireArrows() {
    $$('.row-wrap').forEach((wrap) => {
      const sc = $('.scroller', wrap);
      if (!sc) return;
      const rtl = getComputedStyle(document.documentElement).direction === 'rtl';
      const step = () => Math.max(320, Math.floor(sc.clientWidth * 0.82));
      $$('.arrow', wrap).forEach((btn) => {
        btn.onclick = () => {
          const dir = btn.dataset.arrow === 'next' ? -1 : 1;
          sc.scrollBy({ left: (rtl ? dir : -dir) * step(), behavior: 'smooth' });
        };
      });
    });
  }

  /* ---------------------------------------------------------------- views */
  let pollTimer = 0;
  function homeSkeleton() {
    return `
      <section class="hero"><div class="hero-inner" style="max-width:520px">
        <div class="sk" style="height:26px;width:120px;border-radius:8px;margin-bottom:18px"></div>
        <div class="sk" style="height:56px;width:min(420px,80vw);border-radius:12px;margin-bottom:16px"></div>
        <div class="sk" style="height:16px;width:min(340px,70vw);border-radius:8px"></div>
      </div></section>
      <div class="rows">
        <section class="row"><div class="row-head"><h2 class="row-title">بنجهّز المحتوى…</h2></div>
        <div class="scroller">${skeletons(10)}</div></section>
        <section class="row"><div class="row-head"><h2 class="row-title"> </h2></div>
        <div class="scroller">${skeletons(10)}</div></section>
      </div>`;
  }

  /* ------------------------------------------------------- home (4 sources) */
  function savedHomeSource() {
    let s = '';
    try { s = localStorage.getItem(SRC_KEY) || ''; } catch (e) {}
    return SRC_ORDER.includes(s) ? s : 'all';
  }
  function saveHomeSource(s) { try { localStorage.setItem(SRC_KEY, s); } catch (e) {} }
  function ramadanDefaultYear() { return String((state.cats && state.cats.ramadan_year) || '2026'); }
  function sectionById(id) {
    const all = (state.cats && state.cats.sections) || [];
    return all.find((x) => x.id === id) || null;
  }
  function hubSections(kind) {
    const all = (state.cats && state.cats.sections) || [];
    const list = all.filter((x) => x.kind === kind && x.id !== '__ramadan__' && (x.count == null || x.count > 0));
    if (kind === 'series') {
      const r = all.find((x) => x.id === '__ramadan__')
        || { id: '__ramadan__', label: 'رمضان', kind: 'series', source: '', count: 0 };
      return [r].concat(list);
    }
    return list;
  }
  function moreLink(row, source) {
    const cat = row.cat || '';
    const src = (source && source !== 'all') ? source : '';
    const q = (o) => {
      const p = new URLSearchParams();
      Object.keys(o).forEach((k) => {
        const v = o[k];
        if (v === undefined || v === null || v === '' || v === false) return;
        p.set(k, v === true ? '1' : String(v));
      });
      const s = p.toString();
      return s ? '?' + s : '';
    };
    if (cat === '__ramadan__') return '#/series' + q({ ramadan: 1, year: ramadanDefaultYear(), source: src });
    if (cat === '__eg__' || cat === '__hot__') return '#/series' + q({ sort: 'rating', source: src });
    if (cat === '__series_new__') return '#/series' + q({ sort: 'new', source: src });
    if (cat === '__movies_new__') return '#/movies' + q({ sort: 'new', source: src });
    if (cat === '__fresh__') return '';
    const sec = sectionById(cat);
    let kind = sec ? sec.kind : '';
    if (!kind) kind = /(moslslat|ramdan|series|turkish-3isk-seriess)/.test(cat) ? 'series' : 'movie';
    const finalSrc = src || (sec && sec.source) || '';
    return '#/' + (kind === 'movie' ? 'movies' : 'series') + q({ cat, source: finalSrc });
  }

  function srcChipHTML(s, on, n, sm) {
    const lbl = s === 'all' ? 'الكل' : srcLabel(s);
    const cnt = (n === undefined || n === null) ? '' : `<span>${fmtN(n)}</span>`;
    return `<button type="button" class="src-chip ${sm ? 'sm' : ''} ${on ? 'on' : ''}" data-${sm ? 'hub' : 'home'}-src="${s}"><b>${esc(lbl)}</b>${cnt}</button>`;
  }
  function homeSrcRailHTML(solo) {
    const counts = (state.cats && state.cats.counts) || null;
    return `<div class="src-rail${solo ? ' solo' : ''}" id="src-rail" role="tablist" aria-label="المنصات">${SRC_ORDER.map((s) =>
      srcChipHTML(s, state.homeSource === s, counts ? counts[s] : null, false)).join('')}</div>`;
  }
  function fillHomeCounts() {
    const counts = (state.cats && state.cats.counts) || null;
    if (!counts) return;
    $$('#src-rail .src-chip[data-home-src]').forEach((b) => {
      const n = counts[b.dataset.homeSrc];
      if (n == null) return;
      let sp = $('span', b);
      if (!sp) { sp = document.createElement('span'); b.appendChild(sp); }
      sp.textContent = fmtN(n);
    });
  }
  async function ensureCats(force) {
    if (state.cats && !force) return state.cats;
    try { state.cats = await API.cats(force); } catch (e) { /* keep previous */ }
    return state.cats;
  }
  function skeletonRows(n = 2) {
    return Array.from({ length: n }).map(() => `<section class="row"><div class="row-head"><h2 class="row-title"> </h2></div>
      <div class="scroller">${skeletons(10)}</div></section>`).join('');
  }

  function wireHomeRail(seq) {
    const rail = $('#src-rail');
    if (!rail) return;
    fillHomeCounts();
    rail.onclick = (e) => {
      const b = e.target.closest('.src-chip[data-home-src]');
      if (!b) return;
      switchHomeSource(b.dataset.homeSrc, seq);
    };
  }

  function paintHomeEmpty(seq) {
    if (!isCurrent(seq) || state.route !== 'home') return;
    view.innerHTML = `${homeSrcRailHTML(true)}<div class="rows"><div class="empty">${INFO}<p>مفيش محتوى على المنصة دي لسه.</p></div></div>`;
    wireHomeRail(seq);
    hydrateReveal(view);
  }

  function paintHome(seq) {
    if (!isCurrent(seq) || state.route !== 'home') return;
    const h = state.home;
    const hasHero = !!(h && h.hero && h.hero.length);
    const hasRows = !!(h && h.rows && h.rows.some((r) => r.items && r.items.length));
    if (!hasHero && !hasRows) { paintHomeEmpty(seq); return; }
    const hero = h.hero || [];
    const rows = (h.rows || []).filter((r) => r.items && r.items.length);
    remember(hero);
    rows.forEach((r) => { remember(r.items); });
    view.innerHTML = `
      ${heroBlock(hero)}
      ${homeSrcRailHTML(false)}
      <div class="rows">
        ${rows.map((r) => rowBlock(r.title, r.items, { wide: r.style === 'wide', more: moreLink(r, state.homeSource) })).join('')}
      </div>`;
    heroWire(hero, seq);
    wireArrows();
    wireHomeRail(seq);
    hydrateImages(view);
    hydrateWarm(view);
    hydrateReveal(view);
  }

  async function switchHomeSource(src, seq) {
    if (!SRC_ORDER.includes(src) || src === state.homeSource) return;
    state.homeSource = src;
    saveHomeSource(src);
    const h = '#/' + (src === 'all' ? '' : '?source=' + src);
    if (location.hash !== h) { try { history.replaceState(null, '', h); } catch (e) {} }
    $$('#src-rail .src-chip[data-home-src]').forEach((b) => b.classList.toggle('on', b.dataset.homeSrc === src));
    const cached = state.homeMap.get(src);
    if (cached && ((cached.hero && cached.hero.length) || (cached.rows && cached.rows.length))) {
      state.home = cached;
      paintHome(seq);
      return;
    }
    // keep what is on screen, shimmer the rows while the new platform arrives
    const rowsEl = $('.rows', view);
    if (rowsEl) rowsEl.innerHTML = skeletonRows(2);
    try {
      const d = await API.home(src);
      if (!isCurrent(seq) || state.route !== 'home' || state.homeSource !== src) return;
      state.homeMap.set(src, d);
      state.home = d;
      if (d && ((d.hero && d.hero.length) || (d.rows && d.rows.length))) paintHome(seq);
      else paintHomeEmpty(seq);
    } catch (e) {
      if (!isCurrent(seq) || state.route !== 'home' || state.homeSource !== src) return;
      const r = $('.rows', view);
      if (r) {
        r.innerHTML = `<div class="empty">${INFO}<p>مش قادر أحمّل المنصة دي دلوقتي.</p><button class="btn ghost" id="src-retry">جرّب تاني</button></div>`;
        const rb = $('#src-retry');
        if (rb) rb.onclick = () => { state.homeSource = src === 'all' ? 'x' : 'all'; switchHomeSource(src, seq); };
      }
    }
  }

  function renderHome(seq) {
    document.title = 'Gensh';
    let src = '';
    try { src = parseHash().params.get('source') || ''; } catch (e) {}
    if (src && SRC_ORDER.includes(src)) { state.homeSource = src; saveHomeSource(src); }
    else state.homeSource = savedHomeSource();
    ensureCats().then(() => { if (isCurrent(seq) && state.route === 'home') fillHomeCounts(); });
    const cached = state.homeMap.get(state.homeSource);
    if (cached && ((cached.hero && cached.hero.length) || (cached.rows && cached.rows.length))) {
      state.home = cached;
      paintHome(seq);
      return;
    }
    state.home = null;
    view.innerHTML = homeSkeleton();
    loadHomeSource(state.homeSource, seq);
  }

  async function loadHomeSource(src, seq) {
    try {
      const d = await API.home(src);
      if (!isCurrent(seq) || state.route !== 'home' || state.homeSource !== src) return;
      state.homeMap.set(src, d);
      state.home = d;
      if (d && ((d.hero && d.hero.length) || (d.rows && d.rows.length))) { paintHome(seq); return; }
      paintHomeEmpty(seq);
      pollUntilReady(seq);
    } catch (e) {
      if (!isCurrent(seq) || state.route !== 'home' || state.homeSource !== src) return;
      view.innerHTML = `${homeSrcRailHTML(true)}<div class="rows"><div class="empty">${INFO}<p>مش قادر أحمّل المحتوى دلوقتي.</p><button class="btn ghost" id="home-retry">جرّب تاني</button></div></div>`;
      wireHomeRail(seq);
      const rb = $('#home-retry');
      if (rb) rb.onclick = () => { clearTimeout(pollTimer); view.innerHTML = homeSkeleton(); loadHomeSource(src, seq); };
    }
  }

  function pollUntilReady(seq) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      if (!isCurrent(seq) || state.route !== 'home') return;
      const src = state.homeSource;
      try {
        API.clear('home:' + (src || 'all'));
        const d = await API.home(src);
        if (!isCurrent(seq) || state.route !== 'home' || state.homeSource !== src) return;
        if (d && ((d.hero && d.hero.length) || (d.rows && d.rows.length))) {
          state.homeMap.set(src, d);
          state.home = d;
          paintHome(seq);
        } else pollUntilReady(seq);
      } catch (e) { if (isCurrent(seq)) pollUntilReady(seq); }
    }, 1500);
  }

  /* ----------------------------------------------- hubs (series / movies) */
  function parseBrowseParams(params) {
    const s = params.get('source') || '';
    const sort = params.get('sort') || 'new';
    return {
      source: (SRC_ORDER.includes(s) && s !== 'all') ? s : '',
      cat: params.get('cat') || '',
      year: (params.get('year') || '').trim(),
      genre: (params.get('genre') || '').trim(),
      sort: SORTS.some((x) => x.v === sort) ? sort : 'new',
      ramadan: (params.get('ramadan') === '1' || params.get('ramadan') === 'true') ? 1 : 0,
      q: (params.get('q') || '').trim(),
    };
  }

  function browseQuery(b) {
    const p = new URLSearchParams();
    if (b.source) p.set('source', b.source);
    if (b.cat) p.set('cat', b.cat);
    if (b.ramadan) p.set('ramadan', '1');
    if (b.year) p.set('year', b.year);
    if (b.genre) p.set('genre', b.genre);
    if (b.sort && b.sort !== 'new') p.set('sort', b.sort);
    if (b.q) p.set('q', b.q);
    const s = p.toString();
    return s ? '?' + s : '';
  }

  function syncBrowseHash() {
    const b = state.browse;
    if (!b) return;
    const url = '#/' + (state.browseKind === 'movie' ? 'movies' : 'series') + browseQuery(b);
    if (location.hash === url) return;
    try { history.replaceState(null, '', url); } catch (e) { /* ignore */ }
  }

  function sectionLabelOf(cat) {
    if (!cat) return '';
    if (cat === '__ramadan__') return 'رمضان';
    const sec = sectionById(cat);
    if (sec) return sec.label + (sec.source && !String(sec.label).includes(srcLabel(sec.source)) ? ' · ' + srcLabel(sec.source) : '');
    if (cat.indexOf(':') < 0) return cat + ' · ' + srcLabel('ddr');
    const p = cat.split(':');
    return p[1] + (SRC_LABEL[p[0]] ? ' · ' + SRC_LABEL[p[0]] : '');
  }

  function hubDirty() {
    const b = state.browse;
    if (!b) return false;
    return !!(b.source || b.cat || b.year || b.genre || b.ramadan || b.q || (b.sort && b.sort !== 'new'));
  }

  function hubSubText() {
    const b = state.browse;
    if (!b) return '';
    if (b.ramadan) {
      return b.year ? `رمضان ${b.year} · مسلسلات وبرامج رمضان من كل المنصات`
        : `رمضان · كل السنين لحد ${ramadanDefaultYear()}`;
    }
    return state.browseKind === 'series'
      ? 'كل المسلسلات من المنصات الأربعة، مفلترة بدقة'
      : 'كل الأفلام من المنصات الأربعة، مفلترة بدقة';
  }

  function ramadanTabCounts() {
    const glob = {};
    ((state.cats && state.cats.ramadan_years) || []).forEach((x) => { glob[String(x.year)] = x.total || 0; });
    const f = state.hubFacets;
    const local = (f && f.ramadan_years) ? f.ramadan_years : null;
    const set = [];
    Object.keys(glob).forEach((y) => set.push(y));
    if (local) Object.keys(local).forEach((y) => set.push(y));
    if (state.browse && state.browse.year) set.push(String(state.browse.year));
    const cur = Number(ramadanDefaultYear()) || 2026;
    const nums = set.map(Number).filter((n) => n >= 2000 && n <= cur);
    const minY = Math.min(2013, ...(nums.length ? nums : [2013]));
    const maxY = Math.max(cur, ...nums);
    const out = [];
    for (let y = minY; y <= maxY; y++) {
      const ys = String(y);
      out.push({ year: ys, count: local ? (local[ys] || 0) : (glob[ys] || 0), known: !!(local || state.cats) });
    }
    return out;
  }

  function paintHubFilters() {
    const bar = $('#hub-bar');
    if (!bar || !state.browse) return;
    const b = state.browse;
    const kind = state.browseKind;
    const f = state.hubFacets || {};
    const hasF = !!(state.hubFacets && state.hubFacets.sources);

    // section picker: a compact native <select> so every category (all of them,
    // not a long horizontal strip) is reachable on phone and desktop.
    const secs = hubSections(kind);
    const curSec = b.ramadan && !b.cat ? '__ramadan__' : (b.cat || '');
    const optFor = (val, label, on) =>
      `<option value="${esc(val)}" ${on ? 'selected' : ''}>${esc(label)}</option>`;
    const secH = [`<label class="sec-pick" for="hub-sec">
        <span class="sec-pick-l">القسم</span>
        <select id="hub-sec" aria-label="اختر القسم">
          ${optFor('', 'كل الأقسام', !curSec)}
          ${secs.map((s) => {
            const isRam = s.id === '__ramadan__';
            const tag = (!isRam && s.source && !String(s.label).includes(srcLabel(s.source))) ? ' · ' + srcLabel(s.source) : '';
            const cnt = (s.count != null && s.count > 0) ? ` (${fmtN(s.count)})` : '';
            return optFor(s.id, (isRam ? 'رمضان' : s.label) + tag + cnt, curSec === s.id);
          }).join('')}
        </select>
        <i class="caret"></i>
      </label>`];
    const elSec = $('#hub-sections');
    if (elSec) elSec.innerHTML = secH.join('');

    // platform strip with exact counts for the current scope
    const sc = f.sources || {};
    const scTotal = Object.keys(sc).reduce((a, k) => a + (sc[k] || 0), 0);
    const srcH = SRC_ORDER.filter((s) => s === 'all' || !hasF || sc[s] > 0 || b.source === s).map((s) => {
      const on = s === 'all' ? !b.source : b.source === s;
      const n = hasF ? (s === 'all' ? scTotal : (sc[s] || 0)) : null;
      return srcChipHTML(s, on, n, true);
    });
    const elSrc = $('#hub-sources');
    if (elSrc) elSrc.innerHTML = srcH.join('');

    // dropdown filters
    const curSort = SORTS.find((x) => x.v === b.sort) || SORTS[0];
    const optHTML = (drop, val, label, count, on) =>
      `<button type="button" class="fopt ${on ? 'on' : ''}" data-drop="${drop}" data-val="${esc(val)}"><span>${esc(label)}</span>${count != null ? `<i>${fmtN(count)}</i>` : ''}</button>`;
    const drops = [];
    drops.push(`<div class="fdrop" data-drop="sort">
      <button type="button" class="fbtn ${b.sort !== 'new' ? 'has' : ''}" data-drop-btn="sort" aria-haspopup="listbox"><span class="fbtn-l">الترتيب</span><b>${esc(curSort.t)}</b><i class="caret"></i></button>
      <div class="fmenu" data-menu="sort">${SORTS.map((s) => optHTML('sort', s.v, s.t, null, s.v === b.sort)).join('')}</div>
    </div>`);
    // The API returns facets as {value: count} objects; older snapshots used
    // [{year, count}] / [{genre, count}] arrays. Accept both shapes.
    const asList = (v, key) => {
      if (!v) return [];
      if (Array.isArray(v)) return v;
      if (typeof v === 'object') return Object.keys(v).map((k) => ({ [key]: k, count: Number(v[k]) || 0 }));
      return [];
    };
    if (!b.ramadan) {
      const yrs = asList(f.years, 'year');
      drops.push(`<div class="fdrop" data-drop="year">
        <button type="button" class="fbtn ${b.year ? 'has' : ''}" data-drop-btn="year" aria-haspopup="listbox"><span class="fbtn-l">سنة الإنتاج</span><b>${esc(b.year || 'كل السنين')}</b><i class="caret"></i></button>
        <div class="fmenu" data-menu="year">${optHTML('year', '', 'كل السنين', null, !b.year)}${yrs.map((y) => optHTML('year', y.year, y.year, y.count, String(y.year) === String(b.year))).join('')}</div>
      </div>`);
    }
    const gens = asList(f.genres, 'genre').sort((a, c) => (c.count || 0) - (a.count || 0));
    drops.push(`<div class="fdrop" data-drop="genre">
      <button type="button" class="fbtn ${b.genre ? 'has' : ''}" data-drop-btn="genre" aria-haspopup="listbox"><span class="fbtn-l">النوع</span><b>${esc(b.genre || 'كل الأنواع')}</b><i class="caret"></i></button>
      <div class="fmenu" data-menu="genre">${optHTML('genre', '', 'كل الأنواع', null, !b.genre)}${gens.map((g) => optHTML('genre', g.genre, g.genre, g.count, String(g.genre) === String(b.genre))).join('')}</div>
    </div>`);
    const elDrop = $('#hub-drop');
    if (elDrop) elDrop.innerHTML = drops.join('');

    // Ramadan year tabs: earliest year -> current (كل السنين + 2013 ... 2026)
    const elRam = $('#hub-ram');
    if (elRam) {
      if (b.ramadan) {
        elRam.classList.remove('hidden');
        const tabs = ramadanTabCounts();
        const allCnt = tabs.reduce((a, x) => a + (x.count || 0), 0);
        const h = [`<button type="button" class="fchip ramy ${!b.year ? 'on' : ''}" data-hub-year="">كل السنين${tabs.length ? `<span>${fmtN(allCnt)}</span>` : ''}</button>`];
        tabs.forEach((t) => {
          const on = String(b.year) === t.year;
          const dis = t.known && !on && !t.count;
          h.push(`<button type="button" class="fchip ramy ${on ? 'on' : ''}" data-hub-year="${t.year}" ${dis ? 'disabled' : ''}>${t.year}${t.known ? `<span>${fmtN(t.count)}</span>` : ''}</button>`);
        });
        elRam.innerHTML = h.join('');
      } else {
        elRam.classList.add('hidden');
        elRam.innerHTML = '';
      }
    }

    // active filter summary + clear
    const elSum = $('#hub-sum');
    if (elSum) {
      const tags = [];
      if (b.ramadan) tags.push(['القسم', 'رمضان']);
      else if (b.cat) tags.push(['القسم', sectionLabelOf(b.cat)]);
      if (b.source) tags.push(['المنصة', srcLabel(b.source)]);
      if (b.year) tags.push([b.ramadan ? 'سنة رمضان' : 'السنة', b.year]);
      if (b.genre) tags.push(['النوع', b.genre]);
      if (b.sort && b.sort !== 'new') tags.push(['الترتيب', curSort.t]);
      if (b.q) tags.push(['بحث', b.q]);
      elSum.innerHTML = tags.length
        ? `<button type="button" class="fclear" id="hub-clear">مسح الفلاتر</button>` +
          tags.map((t) => `<span class="hub-tag"><small>${esc(t[0])}</small>${esc(t[1])}</span>`).join('')
        : '';
    }
  }

  function wireHubBar() {
    const bar = $('#hub-bar');
    if (!bar) return;
    bar.onchange = (e) => {
      const sel = e.target.closest && e.target.closest('#hub-sec');
      if (sel) { applyBrowse({ cat: sel.value }); }
    };
    bar.onclick = (e) => {
      const opt = e.target.closest('.fopt');
      if (opt) { applyBrowse({ [opt.dataset.drop]: opt.dataset.val }); return; }
      const cat = e.target.closest('[data-hub-cat]');
      if (cat) { applyBrowse({ cat: cat.dataset.hubCat }); return; }
      const src = e.target.closest('.src-chip[data-hub-src]');
      if (src) {
        const v = src.dataset.hubSrc;
        if (v === 'all') applyBrowse({ source: '' });
        else applyBrowse({ source: (state.browse && state.browse.source === v) ? '' : v });
        return;
      }
      const yr = e.target.closest('[data-hub-year]');
      if (yr) { if (yr.disabled) return; applyBrowse({ year: yr.dataset.hubYear }); return; }
      const clr = e.target.closest('#hub-clear');
      if (clr) { applyBrowse({ source: '', cat: '', year: '', genre: '', sort: 'new', ramadan: 0, q: '' }); return; }
      const btn = e.target.closest('.fbtn[data-drop-btn]');
      if (btn) {
        const drop = btn.closest('.fdrop');
        const menu = drop ? $('.fmenu', drop) : null;
        const was = !!(menu && menu.classList.contains('open'));
        $$('.fmenu.open', bar).forEach((m) => m.classList.remove('open'));
        $$('.fdrop.open', bar).forEach((d) => d.classList.remove('open'));
        if (!was && menu) { menu.classList.add('open'); drop.classList.add('open'); }
      }
    };
  }

  function applyBrowse(patch) {
    const b = state.browse;
    if (!b) return;
    patch = patch || {};
    const kind = state.browseKind;
    const next = Object.assign({}, b, patch);
    if ('cat' in patch) {
      const c = patch.cat || '';
      const sec = c ? sectionById(c) : null;
      if (c === '__ramadan__') {
        next.cat = '';
        next.ramadan = 1;
        if (patch.year === undefined) next.year = ramadanDefaultYear();
      } else if (!c) {
        next.cat = '';
        if (next.ramadan) {
          // leaving Ramadan => back to every section, all years
          next.ramadan = 0;
          if (patch.year === undefined) next.year = '';
        }
      } else {
        next.cat = c;
        next.ramadan = 0;
        if (patch.year === undefined) next.year = '';
        if (sec && sec.source) next.source = sec.source;
      }
    }
    if ('source' in patch && next.cat) {
      const sec = sectionById(next.cat);
      if (sec && sec.source && next.source && sec.source !== next.source) next.cat = '';
    }
    if ('year' in patch) next.year = patch.year || '';
    if ('genre' in patch) next.genre = patch.genre || '';
    if ('sort' in patch) next.sort = patch.sort || 'new';
    if ('q' in patch) next.q = patch.q || '';
    if ('ramadan' in patch) next.ramadan = patch.ramadan ? 1 : 0;
    // a normal section can never be combined with the Ramadan flag
    if (next.cat && next.ramadan) next.ramadan = 0;
    state.browse = next;
    state.browsePage = 1;
    state.browseEnd = false;
    state.browseLoading = false;
    state.browseGen += 1;
    const gen = state.browseGen;
    const seq = viewSeq;
    syncBrowseHash();
    const sub = $('#hub-sub');
    if (sub) sub.textContent = hubSubText();
    paintHubFilters();
    const grid = $('#grid');
    if (grid) grid.innerHTML = skeletons(14);
    loadBrowse(seq, gen);
  }

  async function renderBrowse(kind, seq) {
    state.browseKind = kind;
    state.hubFacets = null;
    state.hubTotal = null;
    const { params } = parseHash();
    const pb = parseBrowseParams(params);
    state.browse = pb;
    state.browsePage = 1;
    state.browseEnd = false;
    state.browseLoading = false;
    state.browseGen += 1;
    const gen = state.browseGen;
    document.title = (kind === 'series' ? 'المسلسلات' : 'الأفلام') + ' — Gensh';
    view.innerHTML = `
      <div class="page hub">
        <div class="page-head">
          <div>
            <h1 class="page-title">${kind === 'series' ? 'المسلسلات' : 'الأفلام'}</h1>
            <p class="page-sub" id="hub-sub"></p>
          </div>
          <div class="hub-count" id="hub-count"></div>
        </div>
        <div class="hub-bar" id="hub-bar">
          <div class="fstrip" id="hub-sections" role="tablist" aria-label="الأقسام"></div>
          <div class="fstrip" id="hub-sources" aria-label="المنصات"></div>
          <div class="fdrop-row" id="hub-drop"></div>
          <div class="fstrip hidden" id="hub-ram" aria-label="سنوات رمضان"></div>
          <div class="hub-sum" id="hub-sum"></div>
        </div>
        <div class="grid" id="grid">${skeletons(14)}</div>
        <div id="sentinel"></div>
      </div>`;
    wireHubBar();
    const gridEl = $('#grid');
    if (gridEl) gridEl.onclick = (e) => {
      if (e.target.closest('#hub-clear2')) {
        applyBrowse({ source: '', cat: '', year: '', genre: '', sort: 'new', ramadan: 0, q: '' });
        return;
      }
      if (e.target.closest('#hub-retry')) {
        state.browseLoading = false;
        state.browseEnd = false;
        state.browsePage = 1;
        const g = $('#grid');
        if (g) g.innerHTML = skeletons(14);
        loadBrowse(viewSeq, state.browseGen);
      }
    };
    const sub = $('#hub-sub');
    if (sub) sub.textContent = hubSubText();
    await ensureCats();
    if (!isCurrent(seq)) return;
    if (state.browse.ramadan && !state.browse.year) { state.browse.year = ramadanDefaultYear(); syncBrowseHash(); }
    paintHubFilters();
    await loadBrowse(seq, gen);
    if (!isCurrent(seq)) return;
    observeSentinel(seq, gen);
  }

  async function loadBrowse(seq, gen) {
    if (state.browseLoading || state.browseEnd) return;
    state.browseLoading = true;
    const page = state.browsePage;
    const b = Object.assign({}, state.browse);
    try {
      const d = await API.browse({
        kind: state.browseKind,
        page,
        sort: b.sort || 'new',
        limit: 48,
        source: b.source,
        cat: b.cat,
        year: b.year,
        genre: b.genre,
        ramadan: b.ramadan ? 1 : '',
        q: b.q,
        facets: page === 1 ? 1 : '',
      });
      if (!isCurrent(seq) || gen !== state.browseGen) return;
      const grid = $('#grid');
      if (!grid) return;
      if (page === 1) {
        state.hubFacets = d.facets || null;
        state.hubTotal = Number(d.total || 0);
        paintHubFilters();
        const hc = $('#hub-count');
        if (hc) {
          const stale = d._stale ? '<span class="hub-stale">نسخة محفوظة</span>' : '';
          hc.innerHTML = `<b>${fmtN(state.hubTotal)}</b><span>نتيجة</span>${stale}`;
        }
        grid.innerHTML = '';
        if (!d.items.length) {
          state.browseEnd = true;
          grid.innerHTML = `<div class="empty">${INFO}<p>مفيش نتايج بالفلاتر دي. جرّب تغيّر فلتر أو امسح الفلاتر.</p>${hubDirty() ? '<button class="btn ghost" id="hub-clear2">مسح الفلاتر</button>' : ''}</div>`;
          return;
        }
      }
      if (!d.items.length) { state.browseEnd = true; const g0 = $('#grid'); if (g0) g0.classList.remove('stale'); return; }
      const grid2 = $('#grid');
      if (grid2) {
        grid2.classList.toggle('stale', !!d._stale);
        grid2.insertAdjacentHTML('beforeend', d.items.map((it, i) => card(it, { i: i % 16 })).join(''));
      }
      remember(d.items);
      hydrateImages(grid2);
      hydrateWarm(grid2);
      hydrateReveal(grid2);
      state.browsePage = page + 1;
      state.browseEnd = !d.has_more;
    } catch (e) {
      if (window.__genshDebug) { window.__genshDebug.push('loadBrowse p' + page + ': ' + (e && e.stack || e)); }
      if (!isCurrent(seq) || gen !== state.browseGen) return;
      if (page === 1) {
        const grid = $('#grid');
        if (grid) grid.innerHTML = `<div class="empty">${INFO}<p>مشكلة في تحميل القائمة.</p><button class="btn ghost" id="hub-retry">جرّب تاني</button></div>`;
      } else {
        toast('مشكلة في تحميل المزيد');
      }
    } finally {
      if (gen === state.browseGen) state.browseLoading = false;
    }
  }

  function observeSentinel(seq, gen) {
    const s = $('#sentinel');
    if (!s || !('IntersectionObserver' in window)) return;
    if (state.browseIO) { try { state.browseIO.disconnect(); } catch (e) {} }
    const ob = new IntersectionObserver((en) => {
      if (!isCurrent(seq) || gen !== state.browseGen) { ob.disconnect(); return; }
      if (en[0].isIntersecting && !state.browseEnd && !state.browseLoading) loadBrowse(seq, gen);
    }, { rootMargin: '700px' });
    ob.observe(s);
    state.browseIO = ob;
  }

  async function renderContinue(seq) {
    document.title = 'أكمل المشاهدة — Gensh';
    view.innerHTML = `<div class="page"><div class="page-head"><div><h1 class="page-title">أكمل المشاهدة</h1>
      <p class="page-sub">من حيث ما وقفت</p></div></div>
      <div class="grid" id="grid">${skeletons(8)}</div></div>`;
    try {
      const d = await API.cont();
      if (!isCurrent(seq)) return;
      const grid = $('#grid');
      if (!grid) return;
      if (!d.items.length) {
        grid.innerHTML = `<div class="empty">${PLAY}<p>لسه مبدأتش أي حاجة. اختار حاجة وشغّلها.</p></div>`;
        return;
      }
      grid.innerHTML = d.items.map((r) => `
        <article class="card" data-cont="${esc(r.item_id)}" data-ep="${esc(r.ep_id)}" tabindex="0">
          <div class="card-inner">
            <div class="card-media">
              <img data-src="${esc(r.poster)}" alt="" loading="lazy" src="${PLACE}">
              <div class="card-progress"><i style="width:${Math.max(3, Math.min(100, r.pct))}%"></i></div>
              <div class="card-hover"><div class="card-play">${PLAY}</div><span>كمّل</span></div>
            </div>
            <div class="card-body">
              <div class="card-name">${esc(r.item_title)}</div>
              <div class="card-sub">${r.kind === 'series' ? `الموسم ${r.season} · الحلقة ${r.num}` : 'فيلم'}</div>
            </div>
          </div>
        </article>`).join('');
      hydrateImages(grid);
      hydrateReveal(grid);
    } catch (e) {
      if (!isCurrent(seq)) return;
      const grid = $('#grid');
      if (grid) grid.innerHTML = `<div class="empty"><p>تعذر التحميل</p></div>`;
    }
  }

  async function renderSearch(q, seq) {
    document.title = (q ? 'بحث: ' + q + ' — ' : '') + 'Gensh';
    if (!q) {
      view.innerHTML = `<div class="page">
        <div class="page-head"><div><h1 class="page-title">ابحث</h1>
        <p class="page-sub">اكتب اسم فيلم أو مسلسل فوق</p></div></div>
        <div class="empty">${INFO}<p>اكتب في خانة البحث عشان تلاقي أي حاجة.</p></div></div>`;
      return;
    }
    view.innerHTML = `<div class="page">
      <div class="page-head"><div><h1 class="page-title">نتائج البحث</h1>
      <p class="page-sub">«${esc(q)}»</p></div></div>
      <div class="grid" id="grid">${skeletons(10)}</div></div>`;
    try {
      const signal = state.abort ? state.abort.signal : undefined;
      const d = await API.search(q, signal);
      if (!isCurrent(seq)) return;
      const grid = $('#grid');
      if (!grid) return;
      if (!d.items.length) {
        grid.innerHTML = `<div class="empty">${INFO}<p>مفيش نتايج لـ «${esc(q)}». جرّب اسم تاني.</p></div>`;
        return;
      }
      grid.innerHTML = d.items.map((it, i) => card(it, { i: i % 16 })).join('');
      remember(d.items);
      hydrateImages(grid);
      hydrateWarm(grid);
      hydrateReveal(grid);
    } catch (e) {
      if (!isCurrent(seq) || (e && e.name === 'AbortError')) return;
      const grid = $('#grid');
      if (grid) grid.innerHTML = `<div class="empty"><p>حصلت مشكلة في البحث</p></div>`;
    }
  }

  async function renderDetail(id, seq) {
    state.detailId = id;
    view.innerHTML = `
      <div class="detail-hero"><div class="hero-media"><img src="${PLACE}" id="d-img" alt=""></div>
        <div class="detail-content">
          <div class="detail-poster"><div class="sk" style="width:100%;height:100%"></div></div>
          <div class="detail-info">
            <div class="sk" style="height:38px;width:min(420px,70vw);border-radius:10px;margin-bottom:14px"></div>
            <div class="sk" style="height:16px;width:min(300px,60vw);border-radius:8px"></div>
          </div>
        </div>
      </div>
      <div class="section"><div class="ep-grid">${Array.from({ length: 8 }).map(() => '<div class="sk" style="height:74px;border-radius:14px"></div>').join('')}</div></div>`;
    let d;
    try {
      const signal = state.abort ? state.abort.signal : undefined;
      d = await API.item(id, signal);
    } catch (e) {
      if (!isCurrent(seq) || state.detailId !== id || (e && e.name === 'AbortError')) return;
      view.innerHTML = `<div class="page"><div class="empty">${INFO}<p>مش قادر أحمّل تفاصيل العمل ده دلوقتي.</p>
        <div style="display:flex;gap:10px"><button class="btn primary" id="d-retry">جرّب تاني</button>
        <button class="btn ghost" onclick="location.hash='#/'">رجوع</button></div></div></div>`;
      const b = $('#d-retry');
      if (b) b.onclick = () => { API.clear('item:' + id); renderDetail(id, beginView()); };
      return;
    }
    if (!isCurrent(seq) || state.detailId !== id) return;
    state.detail = d;
    remember(d.siblings);
    const it = d.item;
    const isSeries = it.kind === 'series';
    document.title = it.title + ' — Gensh';

    const seasons = isSeries ? (d.seasons || []) : [];
    const totalEps = d.episodes ? d.episodes.length : 0;
    const sibs = d.siblings || [];
    const prog = d.progress || {};
    const firstEp = (d.episodes && d.episodes[0]) || null;
    const lastWatched = Object.keys(prog).sort((a, b) => (prog[b].pos || 0) - (prog[a].pos || 0))[0];
    const resumeEp = lastWatched ? (d.episodes.find((e) => e.id === lastWatched) || firstEp) : firstEp;

    view.innerHTML = `
      <section class="detail-hero">
        <div class="hero-media"><img src="${esc(artOf(it))}" alt=""></div>
        <div class="detail-content enter-fast">
          <div class="detail-poster"><img src="${esc(posterOf(it))}" alt="${esc(it.title)}"></div>
          <div class="detail-info">
            <div class="hero-badges">
              <span class="pill green">${it.kind === 'series' ? 'مسلسل' : 'فيلم'}</span>
              ${it.quality ? `<span class="pill">${esc(it.quality)}</span>` : ''}
              ${it.rating ? `<span class="pill star">${STAR} ${it.rating.toFixed(1)}</span>` : ''}
              ${it.year ? `<span class="pill">${esc(it.year)}</span>` : ''}
              ${isSeries && seasons.length > 1 ? `<span class="pill">${seasons.length} مواسم</span>` : ''}
              ${isSeries ? `<span class="pill">${epsLabel(totalEps)}</span>` : ''}
              <span class="pill">${esc(srcLabel(it.source))}</span>
            </div>
            <h1 class="detail-title">${esc(it.title)}</h1>
            <p class="detail-plot">${esc(it.plot || '')}</p>
            <div class="hero-actions">
              <button class="btn primary" id="d-play">${PLAY}<span>${isSeries ? (lastWatched ? 'كمّل من حيث وقفت' : 'شاهد الحلقة الأولى') : 'شاهد'}</span></button>
              ${isSeries ? `<button class="btn ghost" id="d-first">${INFO}<span>من البداية</span></button>` : ''}
            </div>
          </div>
        </div>
      </section>

      ${isSeries ? (seasons.length ? `
      <section class="section reveal">
        <div class="season-bar" style="padding:0 56px">
          ${seasons.map((s, i) => `<button class="fchip ${i === 0 ? 'on' : ''}" data-season="${s.season}">
            ${seasons.length > 1 ? 'الموسم ' + s.season : 'كل الحلقات'} <span style="opacity:.6">(${s.episodes.length})</span></button>`).join('')}
        </div>
        <div class="ep-grid" id="ep-grid"></div>
      </section>` : `
      <section class="section"><div class="empty">${INFO}<p>لسه مفيش حلقات متاحة للمسلسل ده على المصدر.</p></div></section>`) : ''}
      ${sibs.length ? `
      <section class="section">
        <h2 class="section-title">مواسم / أجزاء أخرى</h2>
        <div class="row-wrap"><div class="scroller">${sibs.map((s) => card(s)).join('')}</div></div>
      </section>` : ''}
    `;

    const renderEps = (season) => {
      const grid = $('#ep-grid');
      if (!grid) return;
      const group = seasons.find((s) => String(s.season) === String(season));
      const eps = group ? group.episodes : (d.episodes || []);
      grid.innerHTML = eps.map((e, i) => {
        const p = prog[e.id];
        return `
        <button class="ep-card enter" style="--i:${i % 14}" data-ep="${esc(e.id)}">
          <div class="ep-thumb">
            ${e.poster ? `<img data-src="${esc(e.poster || e.posterProxy)}" alt="" loading="lazy" src="${PLACE}">` : ''}
            <div class="ep-num">${e.num}</div>
          </div>
          <div class="ep-meta">
            <b>الحلقة ${e.num}</b>
            <span>${p ? 'متبقي ' + Math.max(0, Math.round((p.dur - p.pos) / 60)) + ' دقيقة' : (seasons.length > 1 ? 'الموسم ' + e.season : esc(it.kind === 'series' ? 'تشغيل' : 'فيلم'))}</span>
          </div>
          <div class="ep-play">${PLAY}</div>
        </button>`;
      }).join('');
      hydrateImages(grid);
      hydrateWarmEps(grid);
    };
    renderEps(seasons.length ? seasons[0].season : 1);

    $$('.fchip[data-season]').forEach((b) => {
      b.onclick = () => {
        $$('.fchip[data-season]').forEach((x) => x.classList.toggle('on', x === b));
        renderEps(b.dataset.season);
      };
    });

    $('#d-play').onclick = () => {
      warm(it.id);
      if (isSeries) {
        if (!resumeEp) return toast('الحلقات لسه بتتحمّل…');
        openWatch(it.id, resumeEp.id, resumeEp, it);
      } else {
        openWatch(it.id, null, null, it);
      }
    };
    const firstBtn = $('#d-first');
    if (firstBtn) firstBtn.onclick = () => {
      if (!firstEp) return toast('الحلقات لسه بتتحمّل…');
      openWatch(it.id, firstEp.id, firstEp, it);
    };
    const grid = $('#ep-grid');
    if (grid) {
      grid.onclick = (e) => {
        const epb = e.target.closest('.ep-card');
        if (!epb) return;
        const ep = (d.episodes || []).find((x) => x.id === epb.dataset.ep);
        openWatch(it.id, epb.dataset.ep, ep, it);
      };
    }
    hydrateWarm(view);
    hydrateReveal(view);
  }

  /* ------------------------------------------------------------- navigation */
  function openWatch(itemId, epId, ep, item) {
    Player.open({ itemId, epId, item, ep, title: item ? item.title : '' });
  }

  /* global click delegation for cards / episodes */
  document.addEventListener('click', (e) => {
    const cont = e.target.closest('.card[data-cont]');
    if (cont) {
      Player.open({ itemId: cont.dataset.cont, epId: cont.dataset.ep });
      return;
    }
    const cardEl = e.target.closest('.card[data-id]');
    if (!cardEl) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button === 1) return;
    const id = cardEl.dataset.id;
    const item = state.items.get(id);
    const playHit = !!e.target.closest('.card-play') || !!e.target.closest('.card-hover');
    warm(id);
    if (item && item.kind === 'movie') {
      openWatch(item.id, null, null, item);
      return;
    }
    if (!item) {
      location.hash = '#/item/' + encodeURIComponent(id);
      return;
    }
    if (playHit) {
      openWatch(item.id, null, null, item);
    } else {
      location.hash = '#/item/' + encodeURIComponent(item.id);
    }
  });

  // Dragging a card into the tab strip opens a real URL (works in Chrome/Edge).
  document.addEventListener('dragstart', (e) => {
    const cardEl = e.target.closest ? e.target.closest('.card[data-id]') : null;
    if (!cardEl) return;
    const id = cardEl.dataset.id;
    const item = state.items.get(id);
    const url = itemUrl(id);
    try {
      e.dataTransfer.effectAllowed = 'copyLink';
      e.dataTransfer.setData('text/uri-list', url);
      e.dataTransfer.setData('text/plain', url);
      if (item && item.title) e.dataTransfer.setData('text/html', `<a href="${url}">${esc(item.title)}</a>`);
    } catch (err) {}
  });

  /* ------------------------------------------- right-click card/detail menu */
  const ctxEl = $('#ctx-menu');
  let ctxUrl = '';
  function hideCtx() { if (ctxEl) ctxEl.classList.add('hidden'); }
  function showCtx(x, y, url) {
    if (!ctxEl || !url) return;
    ctxUrl = url;
    ctxEl.classList.remove('hidden');
    const r = ctxEl.getBoundingClientRect();
    const vw = window.innerWidth, vh = window.innerHeight;
    const left = Math.min(Math.max(8, x), vw - r.width - 8);
    const top = Math.min(Math.max(8, y), vh - r.height - 8);
    ctxEl.style.left = left + 'px';
    ctxEl.style.top = top + 'px';
  }
  function itemUrl(id) {
    return location.origin + location.pathname + '#/item/' + encodeURIComponent(id);
  }
  document.addEventListener('contextmenu', (e) => {
    const cardEl = e.target.closest ? e.target.closest('.card[data-id]') : null;
    let id = cardEl ? cardEl.dataset.id : '';
    if (!id && state.route === 'item' && state.detailId) id = state.detailId;
    if (!id) { hideCtx(); return; }
    // inside a selection of plot/title text keep the native copy menu
    const sel = window.getSelection ? String(window.getSelection()) : '';
    if (sel && sel.trim() && e.target.closest && e.target.closest('.detail-title,.detail-plot,.hero-title,.hero-plot')) {
      hideCtx();
      return;
    }
    e.preventDefault();
    showCtx(e.clientX, e.clientY, itemUrl(id));
  });
  if (ctxEl) {
    ctxEl.addEventListener('click', (e) => {
      const b = e.target.closest('.ctx-item');
      if (!b) return;
      const act = b.dataset.ctx;
      const url = ctxUrl;
      hideCtx();
      if (act === 'tab') {
        try { window.open(url, '_blank', 'noopener'); } catch (err) { location.hash = url.slice(url.indexOf('#')); }
      } else if (act === 'copy') {
        const done = () => toast('تم نسخ الرابط');
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(url).then(done, () => fallbackCopy(url, done));
          } else fallbackCopy(url, done);
        } catch (err) { fallbackCopy(url, done); }
      }
    });
  }
  function fallbackCopy(txt, done) {
    try {
      const ta = document.createElement('textarea');
      ta.value = txt; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      document.execCommand('copy');
      ta.remove();
      done();
    } catch (e) { toast('مش قادر ينسخ الرابط'); }
  }
  document.addEventListener('click', (e) => { if (ctxEl && !ctxEl.contains(e.target)) hideCtx(); }, true);
  window.addEventListener('scroll', hideCtx, { passive: true });
  window.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideCtx(); });

  /* ----------------------------------------------------------------- router */
  function parseHash() {
    const h = location.hash.replace(/^#\/?/, '');
    const [path, query] = h.split('?');
    const parts = path.split('/').filter(Boolean);
    return { parts, params: new URLSearchParams(query || '') };
  }

  function setNav(name) {
    $$('.nav-link').forEach((a) => a.classList.toggle('active', a.dataset.nav === name));
  }

  function route() {
    const seq = beginView();
    const { parts, params } = parseHash();
    const head = parts[0] || 'home';
    state.route = head;
    if (state.detailId && head !== 'item') state.detailId = null;
    if (head !== 'search') resetSearchInput();

    if (head === 'home') { setNav('home'); renderHome(seq); }
    else if (head === 'series') { setNav('series'); renderBrowse('series', seq); }
    else if (head === 'movies') { setNav('movies'); renderBrowse('movie', seq); }
    else if (head === 'continue') { setNav('continue'); renderContinue(seq); }
    else if (head === 'search') { setNav(''); renderSearch((params.get('q') || '').trim(), seq); }
    else if (head === 'watch' && parts[1]) {
      const wid = decodeURIComponent(parts[1]);
      const wep = parts[2] ? decodeURIComponent(parts[2]) : null;
      const wit = state.items.get(wid) || null;
      Player.open({ itemId: wid, epId: wep, item: wit });
      setNav('');
      return;
    }
    else if (head === 'item' && parts[1]) { setNav(''); renderDetail(decodeURIComponent(parts[1]), seq); }
    else { setNav('home'); renderHome(seq); }

    window.scrollTo(0, 0);
    view.classList.remove('view-enter');
    void view.offsetWidth;
    view.classList.add('view-enter');
    hydrateImages(view);
    hydrateReveal(view);
    wireArrows();
  }

  window.addEventListener('hashchange', route);
  window.addEventListener('popstate', () => {
    const h = location.hash.replace(/^#\/?/, '');
    if (h.startsWith('watch/') && Player.isOpen()) { Player.close(true); }
  });

  /* --------------------------------------------------------------- topbar */
  let lastScroll = 0, scrollTick = false;
  window.addEventListener('scroll', () => {
    if (scrollTick) return;
    scrollTick = true;
    requestAnimationFrame(() => {
      scrollTick = false;
      const y = window.scrollY;
      if (Math.abs(y - lastScroll) < 6) return;
      lastScroll = y;
      topbar.classList.toggle('solid', y > 24);
    });
  }, { passive: true });

  /* --------------------------------------------------------------- search */
  const si = $('#search-input');
  const sBox = $('#search-box');
  const sugEl = $('#search-sug');
  let sTimer = 0, sSeq = 0, sugIdx = -1, sugList = [];
  const HIST_KEY = 'gensh_search_hist_v1';
  const readHist = () => { try { const a = JSON.parse(localStorage.getItem(HIST_KEY) || '[]'); return Array.isArray(a) ? a.filter((x) => typeof x === 'string' && x) : []; } catch (e) { return []; } };
  function pushHist(q) {
    q = String(q || '').trim();
    if (!q) return;
    const a = readHist().filter((x) => x !== q);
    a.unshift(q);
    try { localStorage.setItem(HIST_KEY, JSON.stringify(a.slice(0, 12))); } catch (e) {}
  }
  function paintSug(items, withHist) {
    // items: [{q, sub}] ; history entries appended (with a clock icon)
    const rows = [];
    if (withHist) readHist().forEach((h) => rows.push({ q: h, sub: 'بحث سابق', hist: true }));
    items.forEach((x) => { if (!rows.some((r) => r.q === x.q)) rows.push(x); });
    sugList = rows.slice(0, 12);
    sugIdx = -1;
    if (!sugList.length) { sugEl.hidden = true; sugEl.innerHTML = ''; return; }
    sugEl.innerHTML = sugList.map((r, i) => `<button type="button" class="sug-item" data-i="${i}" role="option">
        <span class="sug-ic">${r.hist ? '<svg viewBox="0 0 24 24" class="ic"><path d="M12 3a9 9 0 100 18 9 9 0 000-18zm1 4v5l4 2.2-1 1.7-5-2.7V7z"/></svg>' : '<svg viewBox="0 0 24 24" class="ic"><path d="M10.5 3a7.5 7.5 0 015.9 12.1l4.3 4.3-1.4 1.4-4.3-4.3A7.5 7.5 0 1110.5 3zm0 2a5.5 5.5 0 100 11 5.5 5.5 0 000-11z"/></svg>'}</span>
        <span class="sug-q">${esc(r.q)}</span><small class="sug-sub">${esc(r.sub || '')}</small></button>`).join('');
    sugEl.hidden = false;
  }
  function hideSug() { sugEl.hidden = true; sugIdx = -1; }
  function setSugActive() {
    $$('.sug-item', sugEl).forEach((el, i) => el.classList.toggle('on', i === sugIdx));
    const cur = sugIdx >= 0 ? $$('.sug-item', sugEl)[sugIdx] : null;
    if (cur) cur.scrollIntoView({ block: 'nearest' });
  }
  let sugWarm = 0;
  function suggest(q) {
    const seq = ++sSeq;
    q = (q || '').trim();
    if (q.length < 1) { paintSug([], true); return; }
    clearTimeout(sugWarm);
    sugWarm = setTimeout(async () => {
      try {
        const typed = q;
        let rows = readHist().filter((h) => h !== typed).slice(0, 4).map((h) => ({ q: h, sub: 'بحث سابق', hist: true }));
        try {
          const s = await API.suggest(typed, state.abort ? state.abort.signal : undefined);
          (s.items || []).forEach((it) => {
            const t = String(it.q || '').trim();
            if (!t || t === typed) return;
            if (!rows.some((r) => r.q === t)) rows.push({ q: t, sub: it.sub || '', id: it.id || '' });
          });
        } catch (e2) { /* fall back to the search api below */ }
        if (!rows.some((r) => r.q !== typed && !r.hist)) {
          const d = await API.search(typed, state.abort ? state.abort.signal : undefined);
          const seen = new Set();
          (d.items || []).forEach((it) => {
            const t = (it.title || '').trim();
            if (!t || seen.has(t) || t === typed) return; seen.add(t);
            rows.push({ q: t, sub: (it.kind === 'series' ? 'مسلسل' : 'فيلم') + (it.year ? ' · ' + it.year : ''), id: it.id });
          });
        }
        if (seq !== sSeq || document.activeElement !== si) return;
        // keep the typed text first so Enter still means "search what I typed"
        rows.unshift({ q: typed, sub: 'ابحث عن «' + typed + '»', typed: true });
        sugList = rows.slice(0, 12);
        sugIdx = -1;
        sugEl.innerHTML = sugList.map((r, i) => `<button type="button" class="sug-item ${i === 0 ? 'sug-typed' : ''}" data-i="${i}" role="option">
            <span class="sug-ic">${r.hist ? '<svg viewBox="0 0 24 24" class="ic"><path d="M12 3a9 9 0 100 18 9 9 0 000-18zm1 4v5l4 2.2-1 1.7-5-2.7V7z"/></svg>' : r.typed ? '<svg viewBox="0 0 24 24" class="ic"><path d="M10.5 3a7.5 7.5 0 015.9 12.1l4.3 4.3-1.4 1.4-4.3-4.3A7.5 7.5 0 1110.5 3zm0 2a5.5 5.5 0 100 11 5.5 5.5 0 000-11z"/></svg>' : '<svg viewBox="0 0 24 24" class="ic"><path d="M4 6h16v12H4zm2 2v8h12V8zm2 1.5h8v1.5H8zm0 3h5v1.5H8z"/></svg>'}</span>
            <span class="sug-q">${esc(r.q)}</span><small class="sug-sub">${esc(r.sub || '')}</small></button>`).join('');
        sugEl.hidden = false;
      } catch (e) { /* suggestions are best-effort; history stays visible */ }
    }, 120);
  }
  function resetSearchInput() {
    clearTimeout(sTimer);
    sTimer = 0;
    if (si.value) si.value = '';
    sBox.classList.remove('has-value');
    hideSug();
    si.blur();
  }
  function runSearch(q) {
    q = (q || '').trim();
    if (q.length < 1) return;
    pushHist(q);
    if (location.hash.startsWith('#/search')) location.replace('#/search?q=' + encodeURIComponent(q));
    else location.hash = '#/search?q=' + encodeURIComponent(q);
  }
  si.addEventListener('focus', () => { if (!si.value.trim()) paintSug([], true); });
  si.addEventListener('input', () => {
    sBox.classList.toggle('has-value', !!si.value);
    clearTimeout(sTimer);
    const q = si.value.trim();
    if (q.length < 1) { sSeq++; paintSug([], true); return; }
    suggest(q);
    sTimer = setTimeout(() => { sTimer = 0; }, 300);
  });
  si.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (sugEl.hidden || !sugList.length) return;
      e.preventDefault();
      const n = sugList.length;
      sugIdx = e.key === 'ArrowDown' ? (sugIdx + 1) % n : (sugIdx <= 0 ? n - 1 : sugIdx - 1);
      setSugActive();
      return;
    }
    if (e.key === 'Escape') { hideSug(); return; }
    if (e.key === 'Enter') {
      e.preventDefault();
      let q = si.value.trim();
      if (sugIdx >= 0 && sugList[sugIdx]) q = sugList[sugIdx].q;
      clearTimeout(sTimer); sTimer = 0;
      if (q.length >= 1) {
        runSearch(q);
        si.value = '';
        sBox.classList.remove('has-value');
        hideSug();
        si.blur();
      }
    }
  });
  sugEl.addEventListener('mousedown', (e) => {
    // mousedown (not click) so the input keeps focus until we navigate
    const b = e.target.closest && e.target.closest('.sug-item');
    if (!b) return;
    e.preventDefault();
    const r = sugList[Number(b.dataset.i)];
    if (!r) return;
    clearTimeout(sTimer); sTimer = 0;
    if (r.id && !r.hist) {
      // a real title from the catalog: go straight to its page like a Google
      // result would, instead of running a text search
      pushHist(r.q);
      location.hash = '#/item/' + encodeURIComponent(r.id);
    } else {
      runSearch(r.q);
    }
    si.value = '';
    sBox.classList.remove('has-value');
    hideSug();
    si.blur();
  });
  document.addEventListener('pointerdown', (e) => { if (!sBox.contains(e.target)) hideSug(); }, true);
  $('#search-clear').onclick = () => {
    clearTimeout(sTimer); sTimer = 0;
    si.value = '';
    sBox.classList.remove('has-value');
    hideSug();
    si.blur();
    if (state.route === 'search') location.hash = '#/';
  };

  /* ---------------------------------------------------------- notifications */
  const SEEN_KEY = 'gensh_seen_v1';
  let lastSeen = Number(localStorage.getItem(SEEN_KEY) || 0);
  let notifItems = [];
  let notifKnown = -1;
  const bell = $('#notif-btn');
  const badge = $('#notif-badge');
  const panel = $('#notif-panel');
  const notifList = $('#notif-list');

  function paintNotif() {
    const n = notifItems.length;
    if (n > 0) {
      badge.textContent = n > 99 ? '99+' : String(n);
      badge.classList.remove('hidden');
    } else {
      badge.classList.add('hidden');
    }
    notifList.innerHTML = n
      ? notifItems.map((it) => `
        <button class="notif-item" data-id="${esc(it.id)}">
          <img src="${esc(posterOf(it))}" alt="" loading="lazy">
          <span><b>${esc(it.title)}</b><small>${it.kind === 'series' ? 'مسلسل' : 'فيلم'}${it.year ? ' · ' + esc(it.year) : ''}</small></span>
        </button>`).join('')
      : '<div class="notif-empty">مفيش إضافات جديدة دلوقتي</div>';
  }

  function nativeNotify(list) {
    if (!list || !list.length) return;
    const first = list[0];
    const body = list.length > 1 ? `${first.title} و${list.length - 1} حاجة تانية` : first.title;
    try {
      if (window.Android && typeof Android.notify === 'function') { Android.notify('Gensh', 'وصل جديد: ' + body); return; }
    } catch (e) {}
    try {
      if ('Notification' in window && Notification.permission === 'granted') {
        new Notification('Gensh', { body: 'وصل جديد: ' + body, icon: '/img/icon-192.png' });
      }
    } catch (e) {}
  }

  function syncNativeSeen(ts) {
    try {
      if (window.Android && typeof Android.syncSeen === 'function') Android.syncSeen(Number(ts) || 0);
    } catch (e) {}
  }

  async function refreshHomeLive() {
    try {
      API.clear('home');
      const src = state.homeSource;
      const h = await API.home(src, true);
      if (!h || (!(h.rows && h.rows.length) && !(h.hero && h.hero.length))) return;
      if (src !== state.homeSource) return;
      const changed = JSON.stringify(h.hero || []).slice(0, 4000) !== JSON.stringify((state.home && state.home.hero) || []).slice(0, 4000)
        || JSON.stringify(h.rows || []).slice(0, 8000) !== JSON.stringify((state.home && state.home.rows) || []).slice(0, 8000);
      state.homeMap.set(src, h);
      state.home = h;
      if (changed && state.route === 'home' && !Player.isOpen()) {
        paintHome(viewSeq);
        const rowsEl = $('.rows', view);
        if (rowsEl) rowsEl.classList.add('rows-fresh');
      }
    } catch (e) {}
  }

  async function checkUpdates(manual) {
    try {
      if (!lastSeen) {
        const d0 = await API.updates(0);
        const now = Math.floor(d0.now || Date.now() / 1000);
        lastSeen = now;
        try { localStorage.setItem(SEEN_KEY, String(lastSeen)); } catch (e) {}
        syncNativeSeen(lastSeen);
        notifItems = [];
        notifKnown = 0;
        paintNotif();
        return 0;
      }
      const d = await API.updates(lastSeen);
      notifItems = d.items || [];
      paintNotif();
      const n = d.total || 0;
      if (n > 0 && notifKnown >= 0 && n > notifKnown) {
        nativeNotify(notifItems);
        toast('وصل جديد: ' + (notifItems[0] ? notifItems[0].title : n + ' حاجة'), 3200);
        refreshHomeLive();
      } else if (manual && n > 0) {
        toast('فيه ' + n + ' إضافة جديدة');
      }
      if (n === 0 && manual) refreshHomeLive();
      notifKnown = n;
      return n;
    } catch (e) { return 0; }
  }

  bell.onclick = (e) => {
    e.stopPropagation();
    panel.classList.toggle('hidden');
    if (!panel.classList.contains('hidden')) checkUpdates(false);
  };
  panel.addEventListener('click', (e) => {
    const b = e.target.closest('.notif-item');
    if (b && b.dataset.id) {
      panel.classList.add('hidden');
      location.hash = '#/item/' + encodeURIComponent(b.dataset.id);
    }
  });
  document.addEventListener('click', (e) => {
    if (!panel.classList.contains('hidden') && !panel.contains(e.target) && !bell.contains(e.target)) panel.classList.add('hidden');
  });
  $('#notif-read').onclick = async () => {
    try {
      const d = await API.updates(0);
      lastSeen = Math.floor(d.now || Date.now() / 1000);
      try { localStorage.setItem(SEEN_KEY, String(lastSeen)); } catch (e) {}
    } catch (e) { lastSeen = Math.floor(Date.now() / 1000); }
    syncNativeSeen(lastSeen);
    notifItems = [];
    notifKnown = 0;
    paintNotif();
    panel.classList.add('hidden');
    API.clear('updates:');
  };

  /* -------------------------------------------------------------- refresh */
  const rb = $('#refresh-btn');
  rb.onclick = async () => {
    if (rb.classList.contains('spinning')) return;
    rb.classList.add('spinning');
    try {
      await API.refresh();
      toast('بنجيب أحدث حاجة من المنصات الأربعة…');
      const pull = async () => {
        try {
          API.clear('home');
          API.clear('browse:');
          state.hubFacets = null;
          const src = state.homeSource;
          const d = await API.home(src, true);
          if (d && (d.rows || d.hero) && state.homeSource === src) {
            state.homeMap.set(src, d);
            state.home = d;
            if (state.route === 'home') paintHome(viewSeq);
          }
          const u = await checkUpdates(false);
          return u;
        } catch (e) { return 0; }
      };
      setTimeout(pull, 3000);
      setTimeout(async () => {
        const u = await pull();
        rb.classList.remove('spinning');
        if (u) toast('المكتبة اتحدثت · ' + u + ' جديد');
      }, 8000);
    } catch (e) {
      rb.classList.remove('spinning');
      toast('تعذر التحديث');
    }
  };

  /* ------------------------------------------------------- online update */
  let pendingUpdate = null;
  function appBase() {
    try {
      if (window.Android && typeof Android.baseUrl === 'function') {
        const b = Android.baseUrl();
        if (b) return b.endsWith('/') ? b : b + '/';
      }
    } catch (e) {}
    return location.origin + '/';
  }
  function updateUrl(v) {
    const raw = (v && v.apk) || '/gensh.apk';
    try { return new URL(raw, appBase()).href; } catch (e) { return raw; }
  }
  // Compact, non-configurable update state for native. Version code comes from
  // the installed package, so a 1.5 APK always gets the 1.6 prompt exactly once
  // its update lands, and a 1.6 APK clears any gate left behind by an earlier build.
  function nativeVer() {
    try { return (window.Android && typeof Android.appVersion === 'function') ? (Number(Android.appVersion()) || 0) : 0; }
    catch (e) { return 0; }
  }
  function clearUpdateGate() {
    pendingUpdate = null;
    const gate = $('#update-gate');
    if (gate) gate.classList.add('hidden');
    const bar = $('#update-bar');
    if (bar) bar.classList.add('hidden');
    document.body.classList.remove('locked');
  }
  function showUpdateGate(v) {
    pendingUpdate = v || {};
    const gate = $('#update-gate');
    if (!gate) return;
    const ver = $('#gate-ver'), notes = $('#gate-notes');
    if (ver) ver.textContent = v.versionName ? ('الإصدار ' + v.versionName) : '';
    // one short message only; long release notes belong in the store/release page
    if (notes) notes.textContent = v.message || 'نزّل الإصدار الجديد عشان تكمّل بشكل أحسن.';
    gate.classList.remove('hidden');
    document.body.classList.add('locked');
    const bar = $('#update-bar');
    if (bar) bar.classList.add('hidden');
    const st = $('#gate-state'), pr = $('#gate-progress');
    if (pr) { pr.hidden = true; pr.classList.add('hidden'); }
    if (st) st.textContent = '';
  }
  async function checkAppUpdate(first) {
    try {
      const cur = nativeVer();
      if (!cur) return; // plain web: nothing to force, the site is always current
      const ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
      const to = ctl ? setTimeout(() => ctl.abort(), 6000) : 0;
      let r;
      try {
        r = await fetch(appBase() + 'version.json?_=' + Date.now(), { cache: 'no-store', signal: ctl ? ctl.signal : undefined });
      } finally { if (to) clearTimeout(to); }
      if (!r.ok) return;
      const v = await r.json();
      if (!v || !v.versionCode) return;
      if (Number(v.versionCode) <= cur) { clearUpdateGate(); return; }
      // newer APK published: the full-screen gate stays until the new build is installed
      showUpdateGate(v);
      if (first) {
        try { if (window.Android && typeof Android.notify === 'function') Android.notify('تحديث Gensh', 'إصدار ' + (v.versionName || '') + ' جاهز للتحميل'); } catch (e) {}
      }
    } catch (e) { if (first && nativeVer() > 0) { /* offline: keep any visible gate as is */ } }
  }
  window.__checkAppUpdate = () => checkAppUpdate(true);
  function downloadUpdate() {
    const v = pendingUpdate || {};
    const url = updateUrl(v);
    const st = $('#gate-state'), pr = $('#gate-progress');
    if (st) st.textContent = 'جاري تحميل التحديث… هيبدأ التثبيت تلقائيًا.';
    if (pr) { pr.hidden = false; pr.classList.remove('hidden'); }
    try {
      if (window.Android && typeof Android.installUpdate === 'function') { Android.installUpdate(url); return; }
      if (window.Android && typeof Android.openExternal === 'function') { Android.openExternal(url); return; }
    } catch (e) {}
    window.location.href = url;
  }
  const updGo = $('#update-go'), updX = $('#update-x'), updBar = $('#update-bar');
  const gateGo = $('#gate-go');
  if (gateGo) gateGo.onclick = downloadUpdate;
  if (updGo) updGo.onclick = () => { showUpdateGate(pendingUpdate || {}); };
  if (updX) updX.onclick = () => { if (updBar) updBar.classList.add('hidden'); };

  /* --------------------------------------------------------- native insets */
  function applyNativeInsets() {
    try {
      if (window.Android && typeof Android.topInset === 'function') {
        const px = Number(Android.topInset()) || 0;
        document.documentElement.style.setProperty('--sat', px.toFixed(1) + 'px');
      }
    } catch (e) {}
  }
  window.__applyInsets = applyNativeInsets;
  applyNativeInsets();
  window.addEventListener('resize', () => { applyNativeInsets(); setTimeout(applyNativeInsets, 120); });
  window.addEventListener('orientationchange', () => { setTimeout(applyNativeInsets, 200); });

  /* --------------------------------------------------------- back handling */
  window.GenshBack = () => {
    if (Player.isOpen()) {
      if (Player.handleBack && Player.handleBack()) return true;
      Player.close();
      return true;
    }
    if (si.value) { resetSearchInput(); return true; }
    if (!panel.classList.contains('hidden')) { panel.classList.add('hidden'); return true; }
    return false;
  };

  /* ------------------------------------------------------------------ boot */
  async function boot() {
    if ('serviceWorker' in navigator && (location.protocol === 'http:' || location.protocol === 'https:')) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
    checkAppUpdate(true); // first thing on app open: forced update gate if a newer APK is published
    route();
    if (state.route === 'home') loadHomeSource(state.homeSource, viewSeq);
    setTimeout(() => { const b = $('#boot'); if (b) b.classList.add('gone'); }, 250);
    setTimeout(() => { const b = $('#boot'); if (b) b.remove(); }, 1100);
    checkUpdates(false);
    try { if (window.Android && typeof Android.schedulePolls === 'function') Android.schedulePolls(); } catch (e) {}
    setInterval(() => { if (!document.hidden) checkAppUpdate(false); }, 1800000);
    setInterval(() => { if (!document.hidden) checkUpdates(false); }, 45000);
    setInterval(() => { if (!document.hidden && state.route === 'home' && !Player.isOpen()) refreshHomeLive(); }, 120000);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) { checkUpdates(false); if (state.route === 'home' && !Player.isOpen()) refreshHomeLive(); }
    });
  }

  boot();
})();
