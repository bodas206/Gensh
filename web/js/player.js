/* Gensh — player (Artplayer + hls.js): quality menu, episode rail, resume, PiP, lock */
const Player = (() => {
  const wrap = document.getElementById('watch');
  const playerEl = document.getElementById('player');
  const loadingEl = document.getElementById('player-loading');
  const loadingText = document.getElementById('player-loading-text');
  const bufferEl = document.getElementById('player-buffer');
  const errorEl = document.getElementById('player-error');
  const nameEl = document.getElementById('watch-name');
  const subEl = document.getElementById('watch-sub');
  const listEl = document.getElementById('ep-list');
  const seasonsEl = document.getElementById('ep-seasons');
  const railEl = document.getElementById('ep-rail');
  const bgEl = document.getElementById('watch-bg');
  const nextBtn = document.getElementById('watch-next');
  const prevBtn = document.getElementById('watch-prev');
  const epsBtn = document.getElementById('watch-eps');
  const fsBtn = document.getElementById('watch-fs');
  const pipBtn = document.getElementById('watch-pip');
  const qWrap = document.getElementById('q-wrap');
  const qBtn = document.getElementById('watch-quality');
  const qMenu = document.getElementById('quality-menu');
  const qLabel = document.getElementById('watch-quality-label');
  const lockOverlay = document.getElementById('lock-overlay');
  const lockUnlock = document.getElementById('lock-unlock');

  const SV = (d) => `<svg viewBox="0 0 24 24" style="width:22px;height:22px;fill:currentColor"><path d="${d}"/></svg>`;
  const IC_REW = SV('M11 5V1L6 6l5 5V7a5 5 0 11-5 5H4a7 7 0 107-7z');
  const IC_FWD = SV('M13 5V1l5 5-5 5V7a5 5 0 105 5h2a7 7 0 11-7-7z');
  const IC_LOCK = SV('M12 2a5 5 0 015 5v3h1v12H6V10h1V7a5 5 0 015-5zm0 2a3 3 0 00-3 3v3h6V7a3 3 0 00-3-3zm-1 9v3h2v-3z');
  const IC_PIP = SV('M3 5h18v14H3zm2 2v10h14V7zm7 4h6v4h-6z');

  let art = null;
  let hls = null;
  let data = null;
  let levels = [];
  let lastSave = 0;
  let prefetchedNext = false;
  let openToken = 0;
  let aliveTimer = 0;
  let currentItem = null;
  let reqSeq = 0;
  let qBusy = false;
  let qSeq = 0;
  let qTimer = 0;
  let mutedHint = false;
  let autoLevel = true;
  let locked = false;
  let settingSig = '';
  let retryN = 0;
  let retryTimer = 0;

  function onStreamError() {
    if (retryTimer) return;
    if (data && retryN < 2) {
      retryN += 1;
      loadingText.textContent = retryN === 1 ? 'الرابط اتجدد — بنكمل المشاهدة…' : 'محاولة أخيرة لتشغيل الفيديو…';
      retryTimer = setTimeout(() => {
        retryTimer = 0;
        const ep = data && data.episode ? data.episode.id : null;
        if (currentItem) load(ep, true);
      }, 600);
      return;
    }
    fail();
  }

  function nativePlaying(on) {
    try { if (window.Android && typeof Android.setPlaying === 'function') Android.setPlaying(!!on); } catch (e) {}
  }

  function startAlive() {
    stopAlive();
    const ping = () => { fetch('/api/alive', { cache: 'no-store' }).catch(() => {}); };
    ping();
    aliveTimer = setInterval(ping, 8000);
  }

  function stopAlive() {
    if (aliveTimer) { clearInterval(aliveTimer); aliveTimer = 0; }
  }

  const HLS_OPTS = {
    enableWorker: true,
    lowLatencyMode: false,
    backBufferLength: 40,
    maxBufferLength: 40,
    maxMaxBufferLength: 90,
    maxBufferSize: 70 * 1000 * 1000,
    startLevel: -1,
    capLevelToPlayerSize: true,
    manifestLoadingTimeOut: 15000,
    manifestLoadingMaxRetry: 2,
    levelLoadingTimeOut: 15000,
    fragLoadingTimeOut: 25000,
  };

  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

  function setLabel(text) {
    if (qLabel) qLabel.textContent = text || 'تلقائي';
  }

  function markActive(label) {
    if (!qMenu) return;
    Array.from(qMenu.children).forEach((b) => {
      const on = b.dataset.q === label || b.dataset.label === label;
      b.classList.toggle('on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    });
  }

  function closeMenu() { if (qWrap) qWrap.classList.remove('open'); }

  function openMenu() {
    if (!qBtn || qBtn.classList.contains('hidden')) return;
    qWrap.classList.add('open');
  }

  /* ------------------------------------------------------------- quality */
  function hlsOptions() {
    if (!hls || !levels.length) return [];
    const seen = new Set();
    const out = [{ label: 'تلقائي', value: 'auto' }];
    levels
      .slice()
      .sort((a, b) => (b.height || 0) - (a.height || 0) || (b.bitrate || 0) - (a.bitrate || 0))
      .forEach((l) => {
        const key = l.height || Math.round((l.bitrate || 0) / 1000);
        if (seen.has(key)) return;
        seen.add(key);
        out.push({
          label: l.height ? l.height + 'p' : Math.round((l.bitrate || 0) / 1000) + 'k',
          value: String(l.i),
        });
      });
    return out;
  }

  function currentQualityLabel() {
    if (!data) return 'تلقائي';
    if (data.raw_kind === 'hls') {
      if (!hls || autoLevel) return 'تلقائي';
      const l = hls.levels && hls.levels[hls.currentLevel];
      return l && l.height ? l.height + 'p' : 'تلقائي';
    }
    return data.quality || (data.qualities && data.qualities[0] && data.qualities[0].label) || 'تلقائي';
  }

  function syncSettingQuality(opts, active) {
    if (!art || !art.setting) return;
    if (!opts || opts.length < 2) {
      if (settingSig) { try { art.setting.remove('quality'); } catch (e) {} settingSig = ''; }
      return;
    }
    const sig = opts.map((o) => o.label + ':' + o.value).join('|') + '#' + active;
    if (sig === settingSig) return;
    settingSig = sig;
    try {
      art.setting.update({
        name: 'quality',
        html: 'الجودة',
        tooltip: active || 'تلقائي',
        index: 1,
        selector: opts.map((o) => ({ html: o.label, value: String(o.value), default: o.label === active })),
        onSelect: (opt) => {
          const o = opts.find((x) => String(x.value) === String(opt.value));
          if (o) applyQuality(String(o.value), o.url || '', o.label);
          return opt.html;
        },
      });
    } catch (e) {}
  }

  function renderQuality() {
    if (!qBtn || !qMenu) return;
    let opts = [];
    if (data && data.raw_kind === 'hls') {
      opts = hlsOptions();
    } else if (data && data.qualities && data.qualities.length) {
      opts = data.qualities.map((q) => ({ label: q.label, value: q.label, url: q.url }));
    }
    const active = currentQualityLabel();
    syncSettingQuality(opts, active);
    if (opts.length < 2) {
      qBtn.classList.add('hidden');
      qMenu.innerHTML = '';
      closeMenu();
      return;
    }
    qBtn.classList.remove('hidden');
    qMenu.innerHTML = opts.map((o) => `
      <button class="q-item ${o.label === active ? 'on' : ''}" role="menuitemradio"
              aria-checked="${o.label === active ? 'true' : 'false'}"
              data-q="${esc(o.value)}" data-label="${esc(o.label)}" data-url="${esc(o.url || '')}">
        <span>${esc(o.label)}</span>
        ${o.label === active ? '<i class="q-dot"></i>' : ''}
      </button>`).join('');
    setLabel(active);
  }

  function endQualitySwitch() {
    qSeq++;
    clearTimeout(qTimer);
    qTimer = 0;
    qBusy = false;
    if (qBtn) qBtn.classList.remove('busy');
  }

  function pickQuality(btn) {
    if (!btn) return;
    applyQuality(btn.dataset.q, btn.dataset.url, btn.dataset.label);
  }

  function applyQuality(value, rawUrl, label) {
    if (!art || !data || qBusy) return;
    closeMenu();
    if (data.raw_kind === 'hls') {
      if (!hls) return;
      if (value === 'auto') {
        autoLevel = true;
        hls.nextLevel = -1;
        hls.currentLevel = -1;
        setLabel('تلقائي');
        markActive('تلقائي');
        syncSettingQuality(hlsOptions(), 'تلقائي');
      } else {
        const idx = Number(value);
        if (!Number.isFinite(idx)) return;
        autoLevel = false;
        hls.currentLevel = idx;
        setLabel(currentQualityLabel());
        markActive(currentQualityLabel());
        syncSettingQuality(hlsOptions(), currentQualityLabel());
      }
      return;
    }
    if (!rawUrl) return;
    let absUrl;
    try { absUrl = new URL(rawUrl, location.href).href; } catch (e) { return; }
    label = label || value || '';
    const cur = art;
    if (absUrl === cur.url) {
      data.quality = label;
      setLabel(label);
      renderQuality();
      return;
    }
    const prevLabel = data.quality || '';
    const prevUrl = cur.url;
    qBusy = true;
    qBtn.classList.add('busy');
    const seq = ++qSeq;
    data.quality = label;
    setLabel(label);
    markActive(label);
    loadingText.textContent = 'جاري تبديل الجودة…';
    setLoading(true);
    let settled = false;
    const finish = (ok) => {
      if (settled || seq !== qSeq) return;
      settled = true;
      clearTimeout(qTimer);
      qTimer = 0;
      qBusy = false;
      qBtn.classList.remove('busy');
      if (ok) {
        setLoading(false);
        if (art === cur) renderQuality();
        return;
      }
      // revert label/UI; try to resume the previous stream if the new one failed
      setLoading(false);
      if (data && data.raw_kind !== 'hls') {
        data.quality = prevLabel;
        setLabel(prevLabel);
        if (art === cur && prevUrl && cur.url !== prevUrl) {
          try { const p = cur.switchQuality(prevUrl); if (p && p.catch) p.catch(() => {}); } catch (e) {}
        }
        renderQuality();
      }
    };
    const ok = () => finish(true);
    const bad = () => finish(false);
    cur.once('video:canplay', ok);
    cur.once('video:playing', ok);
    cur.once('video:error', bad);
    // Artplayer's switchQuality resolves only after the new stream canplay + play();
    // don't rely on its promise alone — watchdog covers stalls/destroyed instances.
    qTimer = setTimeout(() => {
      if (art !== cur) { finish(false); return; }
      finish(cur.url === absUrl && cur.readyState >= 3 && !cur.paused);
    }, 24000);
    try {
      const p = cur.switchQuality(absUrl);
      if (p && p.then) p.then(() => finish(true), () => finish(false));
    } catch (e) {
      finish(false);
    }
  }

  /* ------------------------------------------------------ seek / pip / lock */
  function seekBy(sec) {
    if (!art) return;
    let t = (art.currentTime || 0) + sec;
    const d = art.duration || 0;
    if (d > 0) t = Math.max(0, Math.min(d - 0.5, t));
    else t = Math.max(0, t);
    try { art.currentTime = t; } catch (e) {}
  }

  async function enterPip() {
    const v = playerEl.querySelector('video');
    try {
      if (v && document.pictureInPictureEnabled && v.requestPictureInPicture && !v.disablePictureInPicture) {
        if (document.pictureInPictureElement) { await document.exitPictureInPicture(); return; }
        await v.requestPictureInPicture();
        return;
      }
    } catch (e) {}
    try {
      if (window.Android && typeof Android.pip === 'function') { Android.pip(); return; }
    } catch (e) {}
    try { if (art) art.pip = true; } catch (e) {}
  }

  function setLocked(on) {
    locked = !!on;
    wrap.classList.toggle('screen-locked', locked);
    if (art && !!art.lock !== locked) {
      try { art.lock = locked; } catch (e) {}
    }
    if (lockOverlay) {
      lockOverlay.classList.toggle('show', locked);
      lockOverlay.setAttribute('aria-hidden', locked ? 'false' : 'true');
    }
    if (locked) {
      closeMenu();
      try { if (art && !art.fullscreen) art.fullscreen = true; } catch (e) {}
    }
  }

  function syncLockFromArt(state) {
    locked = !!state;
    wrap.classList.toggle('screen-locked', locked);
    if (lockOverlay) lockOverlay.classList.toggle('show', locked);
    if (locked) closeMenu();
  }

  document.addEventListener('fullscreenchange', () => {
    wrap.classList.toggle('fs-on', !!document.fullscreenElement);
  });
  document.addEventListener('webkitfullscreenchange', () => {
    wrap.classList.toggle('fs-on', !!document.fullscreenElement);
  });

  function handleBack() {
    if (locked) { setLocked(false); return true; }
    if (qWrap && qWrap.classList.contains('open')) { closeMenu(); return true; }
    return false;
  }

  /* ------------------------------------------------------- lazy vendors */
  // Artplayer and hls.js are only needed when a stream actually mounts, so they
  // are injected on demand instead of blocking first paint of the shell.
  let artReady = null, hlsReady = null;
  function loadVendor(fromSrc, globalName, key) {
    if (window[globalName]) return Promise.resolve(true);
    if (key === 'art' && artReady) return artReady;
    if (key === 'hls' && hlsReady) return hlsReady;
    const p = new Promise((resolve) => {
      const s = document.createElement('script');
      s.src = fromSrc;
      s.async = true;
      s.onload = () => resolve(!!window[globalName]);
      s.onerror = () => resolve(false);
      document.head.appendChild(s);
      setTimeout(() => resolve(!!window[globalName]), 9000);
    });
    if (key === 'art') artReady = p;
    if (key === 'hls') hlsReady = p;
    return p;
  }
  function ensureArt() { return loadVendor('/vendor/artplayer.js', 'Artplayer', 'art'); }
  function ensureHls() { return loadVendor('/vendor/hls.min.js', 'Hls', 'hls'); }

  /* ---------------------------------------------------------------- hls */
  function m3u8(video, url, instance) {
    if (window.Hls && Hls.isSupported()) {
      const h = new Hls(HLS_OPTS);
      hls = h;
      levels = [];
      try { instance.hls = h; } catch (e) {}
      h.loadSource(url);
      h.attachMedia(video);
      h.on(Hls.Events.MANIFEST_PARSED, () => {
        levels = (h.levels || []).map((l, i) => ({ i, height: l.height || 0, bitrate: l.bitrate || 0 }));
        renderQuality();
      });
      h.on(Hls.Events.LEVEL_SWITCHED, () => {
        if (!data || data.raw_kind !== 'hls') return;
        const lbl = autoLevel ? 'تلقائي' : currentQualityLabel();
        setLabel(lbl);
        markActive(lbl);
        if (autoLevel) syncSettingQuality(hlsOptions(), lbl);
      });
      h.on(Hls.Events.ERROR, (_e, d) => {
        if (!d || !d.fatal) return;
        if (d.type === Hls.ErrorTypes.NETWORK_ERROR) {
          try { h.startLoad(); } catch (e) { onStreamError(); }
        } else if (d.type === Hls.ErrorTypes.MEDIA_ERROR) {
          try { h.recoverMediaError(); } catch (e) { onStreamError(); }
        } else {
          onStreamError();
        }
      });
      instance.on('destroy', () => { try { h.destroy(); } catch (e) {} hls = null; });
    } else if (!window.Hls) {
      // lazy vendor: load hls.js the first time an HLS stream mounts in Chromium.
      // Defer one tick so Artplayer finishes assigning `.hls` to the instance.
      setTimeout(() => ensureHls().then((ok) => {
        if (!ok) {
          if (video.canPlayType('application/vnd.apple.mpegurl')) video.src = url;
          else onStreamError();
          return;
        }
        if (data && data.raw_kind === 'hls' && !(instance.hls && instance.hls.media)) m3u8(video, url, instance);
      }), 0);
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = url;
    } else {
      onStreamError();
    }
  }

  /* ------------------------------------------------------------- states */
  function fail() {
    loadingEl.classList.add('gone');
    bufferEl.classList.remove('show');
    errorEl.classList.remove('hidden');
  }

  function setLoading(on) {
    loadingEl.classList.toggle('gone', !on);
    if (on) errorEl.classList.add('hidden');
  }

  function clearError() { errorEl.classList.add('hidden'); }

  function buffer(on) { bufferEl.classList.toggle('show', !!on); }

  function destroyArt() {
    endQualitySwitch();
    settingSig = '';
    if (locked) setLocked(false);
    if (art) {
      const a = art;
      art = null;
      try { a.destroy(false); } catch (e) {}
    }
    hls = null;
    levels = [];
    playerEl.innerHTML = '';
  }

  function save(force) {
    if (!art || !data) return;
    const now = Date.now();
    if (!force && now - lastSave < 8000) return;
    lastSave = now;
    const pos = art.currentTime || 0;
    const dur = art.duration || 0;
    if (pos > 3) API.progress(data.episode.id, data.item.id, pos, dur);
  }

  /* --------------------------------------------------------------- mount */
  function mount() {
    destroyArt();
    clearError();
    if (!window.Artplayer) {
      ensureArt().then((ok) => {
        if (!ok) { fail(); return; }
        if (!data) return;
        mount();
      });
      return;
    }
    const type = data.raw_kind === 'hls' ? 'm3u8' : 'mp4';
    art = new Artplayer({
      container: playerEl,
      url: data.url,
      type,
      autoplay: true,
      theme: '#30d158',
      volume: 0.85,
      lang: 'en',
      setting: true,
      playbackRate: true,
      aspectRatio: true,
      fullscreen: true,
      fullscreenWeb: true,
      miniProgressBar: true,
      pip: true,
      airplay: true,
      autoOrientation: true,
      lock: true,
      fastForward: true,
      autoPlayback: true,
      hotkey: true,
      muted: false,
      customType: { m3u8 },
      controls: [
        {
          position: 'right',
          html: '<span style="font-size:12px;font-weight:700;color:#30d158;letter-spacing:.08em">GENSH</span>',
          index: 0,
        },
        {
          name: 'rew10',
          position: 'left',
          index: 5,
          html: IC_REW,
          tooltip: 'رجوع 10 ثواني',
          click: () => seekBy(-10),
        },
        {
          name: 'fwd10',
          position: 'left',
          index: 6,
          html: IC_FWD,
          tooltip: 'تقديم 10 ثواني',
          click: () => seekBy(10),
        },
        {
          name: 'genlock',
          position: 'right',
          index: 55,
          html: IC_LOCK,
          tooltip: 'قفل الشاشة',
          click: () => setLocked(true),
        },
        {
          name: 'genpip',
          position: 'right',
          index: 60,
          html: IC_PIP,
          tooltip: 'تشغيل مصغر',
          click: () => enterPip(),
        },
      ],
    });
    if (lockOverlay) playerEl.appendChild(lockOverlay);
    art.on('lock', syncLockFromArt);
    nativePlaying(true);

    art.on('ready', () => {
      setLoading(false);
      if (data.resume && data.resume > 8) {
        try { art.currentTime = data.resume; } catch (e) {}
      }
      const p = art.play();
      if (p && p.catch) {
        p.catch(() => {
          // browser blocked audible autoplay: play muted, unmute on first tap
          try {
            art.muted = true;
            mutedHint = true;
            subEl.textContent = subText() + ' · الصوت مقفول — اضغط للتشغيل بالصوت';
            const pr = art.play();
            if (pr && pr.catch) pr.catch(() => {});
          } catch (e) {}
        });
      }
      renderQuality();
    });
    art.on('video:timeupdate', () => {
      save(false);
      if (!prefetchedNext && data && data.next && art && art.duration && art.currentTime > art.duration * 0.86) {
        prefetchedNext = true;
        API.play(data.item.id, data.next.id).catch(() => { prefetchedNext = false; });
      }
    });
    art.on('video:waiting', () => buffer(true));
    art.on('video:playing', () => { buffer(false); setLoading(false); });
    art.on('video:canplay', () => buffer(false));
    art.on('video:pause', () => save(true));
    art.on('video:ended', () => {
      save(true);
      if (data && data.next) openEpisode(data.next.id);
    });
    art.on('video:error', onStreamError);
    art.on('destroy', () => { buffer(false); });

    playerEl.addEventListener('click', () => {
      if (!mutedHint || !art) return;
      mutedHint = false;
      try { art.muted = false; } catch (e) {}
      subEl.textContent = subText();
    }, { once: false });
  }

  /* ---------------------------------------------------------------- rail */
  function subText() {
    if (!data) return '';
    const e = data.episode;
    const isSeries = data.item.kind === 'series';
    const parts = [];
    if (isSeries) {
      parts.push('الموسم ' + e.season);
      parts.push('الحلقة ' + e.num);
    } else {
      parts.push('فيلم');
    }
    if (data.item.year) parts.push(data.item.year);
    const qn = (data.qualities || []).length;
    if (data.raw_kind === 'hls') parts.push('جودة متعددة');
    else if (qn > 1) parts.push(qn + ' جودات');
    return parts.join(' · ');
  }

  function buildRail() {
    const eps = data.episodes || [];
    if (data.item.kind !== 'series') {
      seasonsEl.innerHTML = '';
      listEl.innerHTML = '';
      railEl.classList.add('collapsed');
      epsBtn.classList.remove('on');
      return;
    }
    const narrow = window.matchMedia && window.matchMedia('(max-width: 900px)').matches;
    railEl.classList.toggle('collapsed', narrow);
    epsBtn.classList.toggle('on', !narrow);
    const seasons = {};
    eps.forEach((e) => { (seasons[e.season] = seasons[e.season] || []).push(e); });
    const keys = Object.keys(seasons).sort((a, b) => a - b);

    if (keys.length > 1) {
      seasonsEl.innerHTML = keys.map((s) => `<button class="fchip ${String(s) === String(data.episode.season) ? 'on' : ''}" data-s="${s}">م ${s}</button>`).join('');
    } else {
      seasonsEl.innerHTML = '';
    }

    const renderList = (season) => {
      const list = seasons[season] || eps;
      listEl.innerHTML = list.map((e) => `
        <button class="ep-row ${e.id === data.episode.id ? 'on' : ''}" data-ep="${e.id}">
          <span class="n">${e.num}</span>
          <span style="min-width:0;flex:1"><b>الحلقة ${e.num}</b><small>${e.season > 1 ? 'الموسم ' + e.season : 'تشغيل'}</small></span>
          ${e.id === data.episode.id ? '<span class="now">الآن</span>' : ''}
        </button>`).join('');
      const on = listEl.querySelector('.ep-row.on');
      if (on && on.scrollIntoView) on.scrollIntoView({ block: 'center' });
    };

    renderList(data.episode.season);
    railEl._renderList = renderList;
    railEl._seasons = seasons;
  }

  function paintHead() {
    nameEl.textContent = data.item.title;
    subEl.textContent = subText();
    wrap.classList.toggle('movie-mode', data.item.kind !== 'series');
    const bg = data.item.backdropProxy || data.item.backdrop;
    if (bg) bgEl.style.backgroundImage = `url("${bg}")`;
    document.title = data.item.title + ' — Gensh';
    try {
      if ('mediaSession' in navigator && window.MediaMetadata) {
        const art0 = data.item.backdropProxy || data.item.backdrop || data.item.posterProxy || data.item.poster || '';
        navigator.mediaSession.metadata = new MediaMetadata({
          title: data.item.title,
          artist: 'Gensh' + (data.item.year ? ' · ' + data.item.year : ''),
          album: data.item.kind === 'series' ? ('الموسم ' + data.episode.season + ' · الحلقة ' + data.episode.num) : 'فيلم',
          artwork: art0 ? [{ src: art0, sizes: '512x512', type: 'image/jpeg' }] : [],
        });
        if (navigator.mediaSession.setActionHandler) {
          const h = (name, fn) => { try { navigator.mediaSession.setActionHandler(name, fn); } catch (e) {} };
          h('play', () => { try { art && art.play(); } catch (e) {} });
          h('pause', () => { try { art && art.pause(); } catch (e) {} });
          h('seekbackward', () => seekBy(-10));
          h('seekforward', () => seekBy(10));
          h('nexttrack', data.next ? () => openEpisode(data.next.id) : null);
          h('previoustrack', data.prev ? () => openEpisode(data.prev.id) : null);
        }
      }
    } catch (e) {}
    const hasPrev = !!data.prev;
    prevBtn.disabled = !hasPrev;
    prevBtn.style.opacity = hasPrev ? 1 : 0.35;
    nextBtn.disabled = !data.next;
    nextBtn.style.opacity = data.next ? 1 : 0.35;
    if (data.item.kind !== 'series') {
      prevBtn.classList.add('hidden');
      nextBtn.classList.add('hidden');
      epsBtn.classList.add('hidden');
    } else {
      prevBtn.classList.remove('hidden');
      nextBtn.classList.remove('hidden');
      epsBtn.classList.remove('hidden');
    }
  }

  /* ---------------------------------------------------------------- open */
  async function load(epId, force) {
    const token = ++openToken;
    const req = { seq: ++reqSeq, item: currentItem, ep: epId || '' };
    if (!force) retryN = 0;
    destroyArt();
    clearError();
    autoLevel = true;
    setLoading(true);
    loadingText.textContent = 'جاري تجهيز المشاهدة…';
    prefetchedNext = false;
    mutedHint = false;
    let res;
    try {
      res = await new Promise((resolve, reject) => {
        const t = setTimeout(() => reject(new Error('timeout')), 26000);
        API.play(req.item, req.ep || null, !!force).then((v) => { clearTimeout(t); resolve(v); }, (e) => { clearTimeout(t); reject(e); });
      });
    } catch (e) {
      if (token !== openToken) return;
      data = null;
      listEl.innerHTML = '';
      seasonsEl.innerHTML = '';
      fail();
      return;
    }
    if (token !== openToken) return;
    // hard safety: never play anything other than what the user asked for
    if (!res || !res.item || res.item.id !== req.item || !res.episode || (req.ep && res.episode.id !== req.ep)) {
      data = null;
      fail();
      return;
    }
    data = res;
    paintHead();
    buildRail();
    renderQuality();
    mount();
    // resolve neighbouring episodes in the background so التالي/السابق are instant
    try {
      const all = res.episodes || [];
      const i = all.findIndex((e) => e.id === res.episode.id);
      if (i >= 0) {
        [all[i + 1], all[i + 2], all[i - 1]].forEach((e) => { if (e) API.warmEp(e.id).catch(() => {}); });
      }
    } catch (e) {}
  }

  let sourceUrl = '';   // exact /api/play URL while a watch overlay is open

  function open({ itemId, epId, item }) {
    if (!itemId) return;
    if (wrap.classList.contains('hidden')) {
      wrap.classList.remove('hidden');
      wrap.setAttribute('aria-hidden', 'false');
      document.body.classList.add('locked');
      // keep the watch url in history so refreshing or middle-clicking the
      // address reopens the exact same item/episode
      try {
        sourceUrl = location.origin + location.pathname + location.hash;
        const h = '#/watch/' + encodeURIComponent(itemId) + (epId ? '/' + encodeURIComponent(epId) : '');
        if (location.hash !== h) history.pushState({ genshWatch: 1, back: sourceUrl }, '', h);
      } catch (e) {}
    }
    currentItem = itemId;
    if (retryTimer) { clearTimeout(retryTimer); retryTimer = 0; }
    retryN = 0;
    startAlive();
    wrap.classList.toggle('movie-mode', !!item && item.kind === 'movie');
    data = null;
    closeMenu();
    qBtn.classList.add('hidden');
    if (item) {
      nameEl.textContent = item.title;
      subEl.textContent = item.kind === 'series' ? 'جاري تجهيز الحلقة…' : 'جاري تجهيز الفيلم…';
      const bg = item.backdropProxy || item.backdrop;
      if (bg) bgEl.style.backgroundImage = `url("${bg}")`;
    } else {
      nameEl.textContent = 'جاري التحميل…';
      subEl.textContent = '';
    }
    listEl.innerHTML = '';
    seasonsEl.innerHTML = '';
    load(epId);
  }

  function openEpisode(epId) {
    if (epId && data && data.episode && data.episode.id === epId) return;
    load(epId);
  }

  function close(silentHistory) {
    openToken++;
    stopAlive();
    save(true);
    destroyArt();
    setLocked(false);
    wrap.classList.add('hidden');
    wrap.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('locked');
    wrap.classList.remove('movie-mode');
    closeMenu();
    data = null;
    currentItem = null;
    listEl.innerHTML = '';
    seasonsEl.innerHTML = '';
    document.title = 'Gensh';
    nativePlaying(false);
    if (!silentHistory && sourceUrl) {
      const back = sourceUrl;
      sourceUrl = '';
      try {
        if (history.state && history.state.genshWatch) history.back();
        else history.replaceState(null, '', back);
      } catch (e) {}
      return true;
    }
    sourceUrl = '';
    return false;
  }

  function toggleFullscreen() {
    if (!art) return;
    try {
      if (art.fullscreen) art.fullscreen = false;
      else art.fullscreen = true;
    } catch (e) {
      const v = playerEl.querySelector('video');
      if (!v) return;
      if (document.fullscreenElement) document.exitFullscreen();
      else if (v.requestFullscreen) v.requestFullscreen();
      else if (v.webkitEnterFullscreen) v.webkitEnterFullscreen();
    }
  }

  /* -------------------------------------------------------------- wiring */
  document.getElementById('watch-back').onclick = () => { close(); };
  document.getElementById('player-retry').onclick = () => {
    if (currentItem) load(data && data.episode ? data.episode.id : null, true);
  };
  nextBtn.onclick = () => { if (data && data.next) openEpisode(data.next.id); };
  prevBtn.onclick = () => { if (data && data.prev) openEpisode(data.prev.id); };
  if (fsBtn) fsBtn.onclick = toggleFullscreen;
  if (pipBtn) pipBtn.onclick = enterPip;
  if (lockOverlay) lockOverlay.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); setLocked(false); });
  if (lockUnlock) lockUnlock.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); setLocked(false); });
  epsBtn.onclick = () => {
    if (!data || data.item.kind !== 'series') return;
    railEl.classList.toggle('collapsed');
    epsBtn.classList.toggle('on', !railEl.classList.contains('collapsed'));
  };
  qBtn.onclick = (e) => {
    e.stopPropagation();
    if (qWrap.classList.contains('open')) closeMenu();
    else openMenu();
  };
  qMenu.onclick = (e) => {
    const b = e.target.closest('.q-item');
    if (b) pickQuality(b);
  };
  document.addEventListener('click', (e) => {
    if (!qWrap.contains(e.target)) closeMenu();
  });
  listEl.onclick = (e) => {
    const b = e.target.closest('.ep-row');
    if (!b || !data) return;
    if (b.dataset.ep !== data.episode.id) openEpisode(b.dataset.ep);
  };
  seasonsEl.onclick = (e) => {
    const b = e.target.closest('.fchip');
    if (!b || !data || !railEl._renderList) return;
    seasonsEl.querySelectorAll('.fchip').forEach((x) => x.classList.toggle('on', x === b));
    railEl._renderList(b.dataset.s);
  };
  if (railEl) {
    railEl.addEventListener('pointerenter', (e) => {
      const row = e.target.closest('.ep-row');
      if (row) API.warmEp(row.dataset.ep).catch(() => {});
    }, true);
  }

  window.addEventListener('keydown', (e) => {
    if (wrap.classList.contains('hidden')) return;
    const tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA') return;
    if (e.key === 'Escape') {
      e.preventDefault();
      if (locked) { setLocked(false); return; }
      if (qWrap && qWrap.classList.contains('open')) { closeMenu(); return; }
      close();
    }
    else if (e.key === 'n' && data && data.next) openEpisode(data.next.id);
    else if (e.key === 'p' && data && data.prev) openEpisode(data.prev.id);
    else if (e.key === 'f') { e.preventDefault(); toggleFullscreen(); }
  });

  window.addEventListener('beforeunload', () => save(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) save(true); });

  return { open, close, isOpen: () => !wrap.classList.contains('hidden'), handleBack };
})();
