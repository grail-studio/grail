// Offline audio cache.
//
// Deliberately does NOT cache on ordinary playback: a track is only stored
// when the user explicitly saves it (SAVE_TRACKS below). Caching whatever
// happens to play would mean downloading whole FLACs — often 30-40MB — in
// full before the first byte could be served, and would fill the phone
// silently. Ordinary playback stays a straight network passthrough, which is
// already cheap now that /api/stream sends long-lived cache headers
// (player/routes.py) and the browser's own HTTP cache handles replays.
//
// What this adds on top is guaranteed availability: saved tracks play with no
// network at all.

// Besides saved audio this worker also keeps three small, disposable caches so
// the app opens fast and survives a flaky connection:
//   groove-shell   pages + static assets (JS/CSS/icons)
//   groove-covers  cover art (bounded by entry count)
//   groove-data    library listings, network-first so they are never stale
//                  when online — only a fallback offline
// All three can be emptied from the Storage panel; audio is only ever stored
// by an explicit save (or the opt-in "keep upcoming tracks" setting).

const CACHE = 'groove-audio-v1';       // music the USER chose to save offline — never auto-removed
const BUFFER = 'groove-buffer-v1';     // rolling playback buffer: a few tracks around the current one,
                                       // kept only to ride out connection drops, pruned automatically
const SHELL = 'groove-shell-v1';
const COVERS = 'groove-covers-v1';
const DATA = 'groove-data-v1';
const KEEP = [CACHE, BUFFER, SHELL, COVERS, DATA];
const BUFFER_INDEX_URL = '/__groove_buffer_index__';
const INDEX_URL = '/__groove_offline_index__';   // synthetic key, never fetched
const LIMIT_URL = '/__groove_offline_limit__';   // synthetic key: user's size limit
const DEFAULT_MAX_BYTES = 5 * 1024 * 1024 * 1024; // a few GB: lossless tracks are 25-40 MB each
const MAX_COVERS = 600;
const NETWORK_TIMEOUT_MS = 4000;

// Library listings that are safe to share across accounts and useful offline.
// Anything per-user (playlists, likes) is deliberately absent.
const DATA_RE = /^\/api\/(beets\/(songs\/all|albums|album\/\d+\/tracks|stats)|library\/(artists|artist_albums|artist_tracks)|lyrics\/\d+)$/;

const STREAM_RE = /\/api\/stream\/(\d+)/;

self.addEventListener('install', e => e.waitUntil(self.skipWaiting()));
self.addEventListener('activate', e => e.waitUntil((async () => {
  // Drop caches left behind by older worker versions.
  for (const name of await caches.keys()) if (!KEEP.includes(name)) await caches.delete(name);
  await self.clients.claim();
})()));

// ── Index (what's saved, how big, when) ──────────────────────────────────────

async function readIndex() {
  const cache = await caches.open(CACHE);
  const res = await cache.match(INDEX_URL);
  if (!res) return {};
  try { return await res.json(); } catch { return {}; }
}

async function writeIndex(index) {
  const cache = await caches.open(CACHE);
  await cache.put(INDEX_URL, new Response(JSON.stringify(index), {
    headers: {'Content-Type': 'application/json'},
  }));
}

async function readLimit() {
  const cache = await caches.open(CACHE);
  const res = await cache.match(LIMIT_URL);
  if (!res) return DEFAULT_MAX_BYTES;
  try { return (await res.json()).bytes || DEFAULT_MAX_BYTES; } catch { return DEFAULT_MAX_BYTES; }
}

async function writeLimit(bytes) {
  const cache = await caches.open(CACHE);
  await cache.put(LIMIT_URL, new Response(JSON.stringify({bytes}), {headers: {'Content-Type': 'application/json'}}));
}

async function enforceQuota(index) {
  const MAX_BYTES = await readLimit();
  let total = Object.values(index).reduce((s, e) => s + (e.size || 0), 0);
  if (total <= MAX_BYTES) return index;
  const cache = await caches.open(CACHE);
  // Oldest saved first — a plain LRU by save time.
  const oldest = Object.entries(index).sort((a, b) => (a[1].savedAt || 0) - (b[1].savedAt || 0));
  for (const [url, entry] of oldest) {
    if (total <= MAX_BYTES) break;
    await cache.delete(url);
    total -= entry.size || 0;
    delete index[url];
  }
  return index;
}

// ── Saving ───────────────────────────────────────────────────────────────────

async function saveTrack(url) {
  const cache = await caches.open(CACHE);
  if (await cache.match(url)) return {url, skipped: true};
  // Explicitly no Range header: we want the complete file so it can be
  // served offline and sliced for any future range request.
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const body = await res.blob();
  await cache.put(url, new Response(body, {
    headers: {
      'Content-Type': res.headers.get('Content-Type') || 'audio/mpeg',
      'Content-Length': String(body.size),
    },
  }));
  const index = await readIndex();
  index[url] = {size: body.size, savedAt: Date.now()};
  await writeIndex(await enforceQuota(index));
  return {url, size: body.size};
}

async function removeTrack(url) {
  const cache = await caches.open(CACHE);
  await cache.delete(url);
  const index = await readIndex();
  delete index[url];
  await writeIndex(index);
}

async function countEntries(name) {
  return (await (await caches.open(name)).keys()).length;
}

async function status() {
  const index = await readIndex();
  const items = Object.entries(index)
    .map(([u, e]) => ({id: Number((u.match(STREAM_RE) || [])[1]), size: e.size || 0, savedAt: e.savedAt || 0}))
    .filter(i => i.id);
  return {
    count: items.length,
    ids: items.map(i => i.id),
    items,
    bytes: items.reduce((s, i) => s + i.size, 0),
    maxBytes: await readLimit(),
    buffer: await bufferStatus(),
    covers: await countEntries(COVERS),
    pages: await countEntries(SHELL),
    data: await countEntries(DATA),
  };
}

// ── Playback buffer ──────────────────────────────────────────────────────────
// Separate from saved-offline music on purpose. The page tells us which tracks
// surround the one playing (the next few to fetch, plus the few just played to
// keep for stepping back). Everything outside that window is deleted, so the
// buffer never grows: it follows the queue and cleans up behind it. It is there
// only so a dropped connection doesn't stop the music. Saved-offline tracks are
// never touched here, and are not downloaded twice.

async function readBufIndex() {
  const res = await (await caches.open(BUFFER)).match(BUFFER_INDEX_URL);
  if (!res) return {};
  try { return await res.json(); } catch { return {}; }
}
async function writeBufIndex(index) {
  await (await caches.open(BUFFER)).put(BUFFER_INDEX_URL, new Response(JSON.stringify(index), {
    headers: {'Content-Type': 'application/json'},
  }));
}
async function bufferStatus() {
  const idx = await readBufIndex();
  const ids = Object.keys(idx).map(u => Number((u.match(STREAM_RE) || [])[1])).filter(Boolean);
  return {count: ids.length, ids, bytes: Object.values(idx).reduce((s, e) => s + (e.size || 0), 0)};
}

let _bufPending = null;     // latest request, coalesced: only the newest window matters
let _bufRunning = null;

function bufferSync(want, keep) {
  _bufPending = {want, keep};
  if (!_bufRunning) _bufRunning = runBufferSync().finally(() => { _bufRunning = null; });
  return _bufRunning;
}

async function runBufferSync() {
  while (_bufPending) {
    const {want, keep} = _bufPending;
    _bufPending = null;
    const cache = await caches.open(BUFFER);
    const idx = await readBufIndex();
    const keepSet = new Set(keep.map(String));

    // 1. Clean up behind: anything outside the window goes.
    for (const url of Object.keys(idx)) {
      const id = (url.match(STREAM_RE) || [])[1];
      if (!keepSet.has(id)) { await cache.delete(url); delete idx[url]; }
    }
    await writeBufIndex(idx);

    // 2. Fetch what is missing, nearest first. Stop when a newer window arrives
    //    (the old one is stale) or on the first failure (probably offline).
    const saved = await readIndex();
    for (const id of want) {
      if (_bufPending) break;
      const url = `/api/stream/${id}`;
      if (idx[url] || saved[url]) continue;          // already buffered, or saved offline by the user
      try {
        const res = await fetch(url);
        if (!res.ok) break;
        const body = await res.blob();
        await cache.put(url, new Response(body, {headers: {
          'Content-Type': res.headers.get('Content-Type') || 'audio/mpeg',
          'Content-Length': String(body.size),
        }}));
        idx[url] = {size: body.size, savedAt: Date.now()};
        await writeBufIndex(idx);
      } catch { break; }
    }
  }
}

// ── Serving ──────────────────────────────────────────────────────────────────

// <audio> asks for byte ranges (iOS especially, and any seek does). The Cache
// API stores one complete response, so a range has to be cut from it by hand —
// returning the whole body for a range request breaks seeking.
async function serveFromCache(cached, request) {
  const range = request.headers.get('range');
  const buf = await cached.arrayBuffer();
  const type = cached.headers.get('Content-Type') || 'audio/mpeg';
  if (!range) {
    return new Response(buf, {
      status: 200,
      headers: {'Content-Type': type, 'Content-Length': String(buf.byteLength),
                'Accept-Ranges': 'bytes'},
    });
  }
  const m = /bytes=(\d*)-(\d*)/.exec(range);
  const start = m && m[1] ? parseInt(m[1], 10) : 0;
  const end = m && m[2] ? parseInt(m[2], 10) : buf.byteLength - 1;
  const slice = buf.slice(start, end + 1);
  return new Response(slice, {
    status: 206,
    headers: {
      'Content-Type': type,
      'Content-Length': String(slice.byteLength),
      'Content-Range': `bytes ${start}-${end}/${buf.byteLength}`,
      'Accept-Ranges': 'bytes',
    },
  });
}

// ── Network strategies for the disposable caches ────────────────────────────

async function putIfOk(cacheName, request, response) {
  // Only plain, successful, non-redirected responses — a bounce to /login
  // must never be stored as if it were the page.
  if (!response || response.status !== 200 || response.redirected || response.type === 'opaque') return;
  // Clone before the first await: the caller hands this same response to the
  // page right away, and a body that has started being read can't be cloned.
  const copy = response.clone();
  const cache = await caches.open(cacheName);
  await cache.put(request, copy);
}

// Fresh when online, cached copy when the network is down or slow.
// With NO cached copy the real answer is awaited however long it takes — a
// slow Pi must make a page slow, never empty. The timeout only applies when
// there is something to fall back on.
async function networkFirst(request, cacheName) {
  const cache = await caches.open(cacheName);
  const network = fetch(request).then(res => { putIfOk(cacheName, request, res); return res; });
  network.catch(() => {});                       // a late failure after the cached copy was served
  const cached = await cache.match(request);
  if (!cached) return network;
  return Promise.race([
    network,
    new Promise(resolve => setTimeout(() => resolve(cached), NETWORK_TIMEOUT_MS)),
  ]).catch(() => cached);
}

// Instant from cache, refreshed in the background.
async function staleWhileRevalidate(request, cacheName) {
  const cache = await caches.open(cacheName);
  const cached = await cache.match(request);
  const refresh = fetch(request).then(res => { putIfOk(cacheName, request, res); return res; }).catch(() => null);
  return cached || (await refresh) || Response.error();
}

async function cacheFirst(request, cacheName, maxEntries = 0) {
  const cache = await caches.open(cacheName);
  const cached = await cache.match(request);
  if (cached) return cached;
  const res = await fetch(request);
  await putIfOk(cacheName, request, res);
  if (maxEntries) {
    const keys = await cache.keys();
    for (const k of keys.slice(0, Math.max(0, keys.length - maxEntries))) await cache.delete(k);
  }
  return res;
}

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Saved audio: served from the explicit-save cache, whole or by byte range.
  if (STREAM_RE.test(url.pathname)) {
    event.respondWith((async () => {
      const key = url.pathname + url.search;
      const cached = (await (await caches.open(CACHE)).match(key)) || (await (await caches.open(BUFFER)).match(key));
      if (cached) return serveFromCache(cached, req);
      // Not saved — normal network request. If the network is gone this
      // rejects exactly as it would without a service worker.
      return fetch(req);
    })());
    return;
  }

  // Everything below must never see the player/auth/admin endpoints.
  if (url.pathname.startsWith('/api/cover/')) {
    event.respondWith(cacheFirst(req, COVERS, MAX_COVERS));
    return;
  }
  if (DATA_RE.test(url.pathname)) {
    event.respondWith(networkFirst(req, DATA));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    // URLs carrying ?v=<mtime> change with every deploy, so they can be kept
    // forever; the rest (style.css, icons) are refreshed in the background.
    event.respondWith(url.searchParams.has('v') ? cacheFirst(req, SHELL) : staleWhileRevalidate(req, SHELL));
    return;
  }
  if (req.mode === 'navigate' && !url.pathname.startsWith('/login') && !url.pathname.startsWith('/api/')) {
    event.respondWith(networkFirst(req, SHELL));
  }
});

// ── Page ↔ worker ────────────────────────────────────────────────────────────

self.addEventListener('message', event => {
  const {type, urls, url} = event.data || {};   // see also event.data.which / .bytes
  const reply = payload => event.ports[0]?.postMessage(payload);

  if (type === 'SAVE_TRACKS') {
    event.waitUntil((async () => {
      let saved = 0, failed = 0;
      for (const u of urls || []) {
        try { await saveTrack(u); saved++; } catch { failed++; }
      }
      reply({saved, failed, ...(await status())});
    })());
  } else if (type === 'REMOVE_TRACK') {
    event.waitUntil(removeTrack(url).then(async () => reply(await status())));
  } else if (type === 'CLEAR_ALL') {
    event.waitUntil((async () => {
      await caches.delete(CACHE);
      reply(await status());
    })());
  } else if (type === 'STATUS') {
    event.waitUntil(status().then(reply));
  } else if (type === 'SET_LIMIT') {
    event.waitUntil((async () => {
      await writeLimit(Math.max(50 * 1024 * 1024, Number(event.data.bytes) || DEFAULT_MAX_BYTES));
      await writeIndex(await enforceQuota(await readIndex()));   // shrink right away if now over
      reply(await status());
    })());
  } else if (type === 'BUFFER_SYNC') {
    // The downloads continue after we answer; the reply is just an acknowledgement.
    const want = (event.data.want || []).map(Number).filter(Boolean);
    const keep = (event.data.keep || []).map(Number).filter(Boolean);
    event.waitUntil(bufferSync(want, keep));
    reply({ok: true});
  } else if (type === 'BUFFER_CLEAR') {
    event.waitUntil((async () => { _bufPending = null; await caches.delete(BUFFER); reply(await status()); })());
  } else if (type === 'CLEAR_CACHE') {
    // which: 'covers' | 'pages' | 'data' | 'all' (everything except saved audio)
    const which = event.data.which;
    const names = {covers: [COVERS], pages: [SHELL], data: [DATA], buffer: [BUFFER], all: [COVERS, SHELL, DATA, BUFFER]}[which] || [];
    event.waitUntil((async () => {
      for (const n of names) await caches.delete(n);
      reply(await status());
    })());
  }
});
