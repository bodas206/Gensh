/* Gensh — tiny API client with in-memory cache + abort support */
const API = (() => {
  const base = '';
  const mem = new Map();
  const TTL = { home: 15000, item: 300000, cont: 8000, browse: 45000, search: 90000, updates: 10000, cats: 60000 };

  function memGet(key, ttl) {
    const e = mem.get(key);
    if (e && Date.now() - e.t < ttl) return e.v;
    return undefined;
  }
  function memSet(key, v) { mem.set(key, { t: Date.now(), v }); if (mem.size > 220) mem.delete(mem.keys().next().value); }

  // canonical querystring: sorted keys, empty/false dropped so cache keys are stable
  function qs(params) {
    if (!params) return '';
    const p = new URLSearchParams();
    Object.keys(params).sort().forEach((k) => {
      const v = params[k];
      if (v === undefined || v === null || v === '' || v === false) return;
      p.set(k, v === true ? '1' : String(v));
    });
    const s = p.toString();
    return s ? '?' + s : '';
  }

  async function get(path, params, signal) {
    const res = await fetch(base + path + qs(params), { signal, headers: { 'Accept': 'application/json' } });
    if (!res.ok) {
      let msg = 'http ' + res.status;
      try { const j = await res.json(); msg = j.error || msg; } catch (_) {}
      throw new Error(msg);
    }
    return res.json();
  }

  async function cached(key, ttl, path, params, signal) {
    const hit = memGet(key, ttl);
    if (hit !== undefined) return hit;
    const v = await get(path, params, signal);
    memSet(key, v);
    return v;
  }

  function set(path, params) {
    return fetch(base + path + qs(params), { method: 'POST', headers: { 'Accept': 'application/json' } });
  }

  return {
    home: (source, force) => {
      const src = (!source || source === 'all') ? '' : source;
      const key = 'home:' + (src || 'all');
      const params = src ? { source: src } : null;
      if (force) {
        mem.delete(key);
        const fp = Object.assign({ fresh: 1, _: Date.now() }, src ? { source: src } : {});
        return get('/api/home', fp).then((v) => { memSet(key, v); return v; });
      }
      return cached(key, TTL.home, '/api/home', params);
    },
    cats: (force) => {
      if (force) mem.delete('cats');
      return cached('cats', TTL.cats, '/api/categories');
    },
    status: () => get('/api/status'),
    item: (id, signal) => cached('item:' + id, TTL.item, '/api/item/' + encodeURIComponent(id), null, signal),
    play: (item, ep, refresh, q) => {
      const p = { item, ep: ep || '' };
      if (refresh) p.refresh = '1';
      if (q) p.q = q;
      return get('/api/play', p);
    },
    warm: (id) => get('/api/warm', { item: id }),
    warmEp: (ep) => get('/api/warm', { ep }),
    search: (q, signal) => cached('search:' + q, TTL.search, '/api/search', { q }, signal),
    browse: (params, signal) => {
      const p = Object.assign({ page: 1, sort: 'new', limit: 48, facets: 1 }, params || {});
      const key = 'browse:' + qs(p);
      return cached(key, TTL.browse, '/api/browse', p, signal);
    },
    cont: () => cached('cont', TTL.cont, '/api/continue'),
    updates: (since) => cached('updates:' + since, TTL.updates, '/api/updates', { since }),
    refresh: () => fetch('/api/refresh', { method: 'POST' }),
    progress: (ep, item, pos, dur) => {
      const body = JSON.stringify({ ep, item, pos, dur });
      if (navigator.sendBeacon) {
        navigator.sendBeacon('/api/progress', new Blob([body], { type: 'application/json' }));
      } else {
        fetch('/api/progress', { method: 'POST', body, headers: { 'Content-Type': 'application/json' }, keepalive: true });
      }
    },
    clear: (prefix) => {
      if (!prefix) { mem.clear(); return; }
      Array.from(mem.keys()).forEach((k) => { if (k.startsWith(prefix)) mem.delete(k); });
    },
  };
})();
