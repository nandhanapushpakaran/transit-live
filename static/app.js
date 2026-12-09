/* Client model: map state + cache.
 * Kept deliberately small. All data processing (simulation, ETAs, timetables)
 * happens in the Python backend; this file only renders what arrives,
 * remembers the last state, and handles connectivity changes.
 */
'use strict';

const $ = (s) => document.querySelector(s);
const MAX_SAMPLES = 5000;
const WATCHDOG_MS = 5000;      // no frame for this long -> treat socket as dead
const SAVE_EVERY_MS = 5000;    // how often the last frame is persisted

// Exposed for the automated experiments (experiments/pwa_audit.py).
const stats = {
  frames: 0, latency: [], rtt: [], reconnects: 0, reconnectMs: [],
  mode: 'connecting', lastFrameTs: null, restoredFromCache: false,
  swRegistered: false, installPromptAvailable: false, installed: false,
  displayMode: 'browser', networkSource: null, timetableSource: null,
};
window.__pwaStats = stats;
const push = (arr, v) => { arr.push(v); if (arr.length > MAX_SAMPLES) arr.shift(); };

const store = {
  get(k) { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* quota / private mode */ } },
};

// ------------------------------------------------------------------ map
const map = L.map('map', { zoomControl: false }).setView([56.951, 24.11], 12);
L.control.zoom({ position: 'topright' }).addTo(map);
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
  maxZoom: 19, crossOrigin: true,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).addTo(map);

const routes = {};          // id -> route
const routeLayers = {};     // id -> L.layerGroup (line + stops)
const hidden = new Set();   // route ids switched off by the user
const markers = {};         // vehicle id -> L.marker
const stopsById = {};
let timetables = null;
let lastFrame = null;

async function loadNetwork() {
  const res = await fetch('/api/network');
  stats.networkSource = res.headers.get('x-sw-source') || 'network';
  const net = await res.json();
  net.stops.forEach((s) => { stopsById[s.id] = s; });
  const chips = $('#chips');
  net.routes.forEach((r) => {
    routes[r.id] = r;
    const group = L.layerGroup().addTo(map);
    L.polyline(r.shape, { color: r.color, weight: 5, opacity: 0.75 }).addTo(group);
    r.stops.forEach((sid) => {
      const s = stopsById[sid];
      L.circleMarker([s.lat, s.lon], { radius: 6, color: r.color, weight: 3, fillColor: '#fff', fillOpacity: 1 })
        .bindTooltip(s.name).on('click', () => openStop(sid)).addTo(group);
    });
    routeLayers[r.id] = group;
    const chip = document.createElement('button');
    chip.className = 'chip';
    chip.style.setProperty('--c', r.color);
    chip.setAttribute('aria-pressed', 'true');
    chip.innerHTML = `<b>${r.short_name}</b>${r.name}`;
    chip.onclick = () => toggleRoute(r.id, chip);
    chips.appendChild(chip);
  });
  const all = L.latLngBounds(net.routes.flatMap((r) => r.shape));
  map.fitBounds(all, { padding: [24, 24] });
}

async function loadTimetables() {
  try {
    const res = await fetch('/api/timetables');
    stats.timetableSource = res.headers.get('x-sw-source') || 'network';
    timetables = await res.json();
  } catch { timetables = null; }
}

function toggleRoute(id, chip) {
  const on = hidden.has(id);
  on ? hidden.delete(id) : hidden.add(id);
  chip.setAttribute('aria-pressed', String(on));
  on ? routeLayers[id].addTo(map) : routeLayers[id].remove();
  if (lastFrame) applyFrame(lastFrame, stats.mode === 'live');
}

// ------------------------------------------------------------- vehicles
function busIcon(v) {
  const r = routes[v.route] || { color: '#555', short_name: '?' };
  return L.divIcon({
    className: 'bus-marker', iconSize: [26, 26], iconAnchor: [13, 13],
    html: `<div class="bus" style="--c:${r.color}"><span>${r.short_name}</span>` +
          `<i class="arrow" style="transform:rotate(${v.bearing}deg)"></i></div>`,
  });
}

function applyFrame(frame, live) {
  lastFrame = frame;
  const seen = new Set();
  frame.vehicles.forEach((v) => {
    if (hidden.has(v.route)) return;
    seen.add(v.id);
    let m = markers[v.id];
    if (!m) {
      m = markers[v.id] = L.marker([v.lat, v.lon], { icon: busIcon(v), keyboard: false }).addTo(map);
    } else {
      m.setLatLng([v.lat, v.lon]);
      const arrow = m.getElement()?.querySelector('.arrow');
      if (arrow) arrow.style.transform = `rotate(${v.bearing}deg)`;
    }
    m.bindTooltip(`Line ${routes[v.route]?.short_name ?? ''} → ${v.headsign}<br>${v.speed_kmh} km/h · ${v.status.replace('_', ' ')}`);
  });
  Object.keys(markers).forEach((id) => {
    if (!seen.has(id)) { markers[id].remove(); delete markers[id]; }
  });
  document.body.classList.toggle('stale', !live);
  stats.lastFrameTs = frame.server_ts;
  if (live) {
    stats.frames += 1;
    if (!frame.initial) push(stats.latency, Date.now() - frame.server_ts);
    if (!applyFrame.savedAt || Date.now() - applyFrame.savedAt > SAVE_EVERY_MS) {
      store.set('lastFrame', frame);
      applyFrame.savedAt = Date.now();
    }
  }
  renderMeta();
}

function restoreLastKnown() {
  if (lastFrame) { applyFrame(lastFrame, false); return; }
  const saved = store.get('lastFrame');
  if (saved) {
    document.body.classList.add('no-anim');
    applyFrame(saved, false);
    document.body.classList.remove('no-anim');
    stats.restoredFromCache = true;
  }
}

// ------------------------------------------------------------ WebSocket
let ws = null;
let backoff = 1000;
let reconnectTimer = null;
let lastMsgAt = 0;
let reported = { latency: 0, rtt: 0 };

function connect() {
  clearTimeout(reconnectTimer);
  if (ws && ws.readyState <= 1) return;
  if (!navigator.onLine) { setMode('offline'); return; }
  setMode(stats.offlineSince ? 'reconnecting' : 'connecting');
  const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`;
  try { ws = new WebSocket(url); } catch { scheduleReconnect(); return; }

  ws.onopen = () => {
    backoff = 1000;
    lastMsgAt = Date.now();
    if (stats.offlineSince) {
      push(stats.reconnectMs, Date.now() - stats.offlineSince);
      stats.reconnects += 1;
      stats.offlineSince = null;
    }
    setMode('live');
  };
  ws.onmessage = (e) => {
    lastMsgAt = Date.now();
    const msg = JSON.parse(e.data);
    if (msg.type === 'vehicles') applyFrame(msg, true);
    else if (msg.type === 'pong') push(stats.rtt, performance.now() - msg.t);
  };
  ws.onclose = () => {
    if (!stats.offlineSince) stats.offlineSince = Date.now();
    setMode(navigator.onLine ? 'reconnecting' : 'offline');
    restoreLastKnown();
    scheduleReconnect();
  };
  ws.onerror = () => ws.close();
}

function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  if (!navigator.onLine) return; // the 'online' event will reconnect
  reconnectTimer = setTimeout(connect, backoff + Math.random() * 300);
  backoff = Math.min(backoff * 2, 15000);
}

function send(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }

setInterval(() => {
  if (stats.mode === 'live' && Date.now() - lastMsgAt > WATCHDOG_MS) ws.close();
  renderMeta();
}, 1000);
setInterval(() => send({ type: 'ping', t: performance.now() }), 5000);
setInterval(() => {  // share measured latency with the server's /api/metrics
  send({ type: 'report', latency_ms: stats.latency.slice(reported.latency), rtt_ms: stats.rtt.slice(reported.rtt) });
  reported = { latency: stats.latency.length, rtt: stats.rtt.length };
}, 10000);

addEventListener('offline', () => { stats.offlineSince ??= Date.now(); setMode('offline'); if (ws) ws.close(); restoreLastKnown(); });
addEventListener('online', () => { backoff = 1000; connect(); });

// ----------------------------------------------------------------- UI
const MODE_TEXT = { live: 'Live', connecting: 'Connecting…', reconnecting: 'Reconnecting…', offline: 'Offline' };

function setMode(mode) {
  stats.mode = mode;
  $('#status').dataset.mode = mode;
  $('#status-text').textContent = MODE_TEXT[mode];
  const banner = $('#banner');
  if (mode === 'offline' || mode === 'reconnecting') {
    const when = stats.lastFrameTs ? new Date(stats.lastFrameTs).toLocaleTimeString() : null;
    banner.dataset.kind = mode;
    banner.textContent = mode === 'offline'
      ? `You are offline. ${when ? `Bus positions are from ${when}.` : 'No saved bus positions yet.'} The timetable still works.`
      : `Connection lost. Reconnecting… ${when ? `Last update ${when}.` : ''}`;
    banner.hidden = false;
  } else {
    banner.hidden = true;
  }
  if (mode === 'live') document.body.classList.remove('stale');
}

function renderMeta() {
  if (!stats.lastFrameTs) return;
  const age = Math.max(0, Math.round((Date.now() - stats.lastFrameTs) / 1000));
  $('#updated').textContent = age <= 2 ? 'Updated just now' : `Updated ${fmtAge(age)} ago`;
  const lat = stats.latency.at(-1);
  $('#latency').textContent = stats.mode === 'live' && lat != null ? `latency ${Math.round(lat)} ms` : '';
}
const fmtAge = (s) => (s < 90 ? `${s}s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`);

// --------------------------------------------------------------- stop sheet
let openStopId = null;

async function openStop(sid) {
  openStopId = sid;
  const s = stopsById[sid];
  $('#sheet-title').textContent = s.name;
  $('#sheet-lines').innerHTML = s.routes.map((r) =>
    `<span class="line-badge" style="--c:${routes[r].color}">${routes[r].short_name}</span>`).join('');
  renderTimetable(sid);
  $('#sheet').hidden = false;
  $('#ios-hint').hidden = true;
  const list = $('#arrivals');
  if (stats.mode !== 'live') {
    list.innerHTML = '<li class="empty">Live arrivals need a connection. Use the timetable below.</li>';
    return;
  }
  list.innerHTML = '<li class="empty">Loading…</li>';
  try {
    const res = await fetch(`/api/stops/${sid}/arrivals`);
    const data = await res.json();
    if (openStopId !== sid) return;
    list.innerHTML = data.arrivals.length ? data.arrivals.map((a) =>
      `<li><span class="line-badge" style="--c:${routes[a.route].color}">${routes[a.route].short_name}</span>` +
      `→ ${a.headsign}<span class="when">${a.eta_s < 60 ? 'now' : Math.round(a.eta_s / 60) + ' min'}</span></li>`).join('')
      : '<li class="empty">No buses approaching right now.</li>';
  } catch {
    list.innerHTML = '<li class="empty">Live arrivals unavailable. Use the timetable below.</li>';
  }
}

function renderTimetable(sid) {
  const list = $('#timetable');
  const rows = timetables?.[sid];
  if (!rows) { list.innerHTML = '<li class="empty">Timetable not available.</li>'; return; }
  const now = new Date();
  const nowMin = now.getHours() * 60 + now.getMinutes();
  const toMin = (t) => +t.slice(0, 2) * 60 + +t.slice(3, 5);
  list.innerHTML = rows.map((row) => {
    const next = row.times.filter((t) => toMin(t) >= nowMin).slice(0, 3);
    const r = routes[row.route];
    return `<li><span class="line-badge" style="--c:${r.color}">${r.short_name}</span>→ ${row.headsign}` +
      `<span class="when">${next.length ? next.join(' · ') : 'Tomorrow ' + row.times[0]}</span></li>`;
  }).join('');
}

$('#sheet-close').onclick = () => { $('#sheet').hidden = true; openStopId = null; };

// ------------------------------------------------------- PWA: SW + install
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').then(() => { stats.swRegistered = true; })
    .catch((e) => console.warn('Service Worker registration failed', e));
}
window.__getSwStats = () => new Promise((resolve) => {
  const ctrl = navigator.serviceWorker?.controller;
  if (!ctrl) return resolve(null);
  const ch = new MessageChannel();
  ch.port1.onmessage = (e) => resolve(e.data);
  ctrl.postMessage({ type: 'stats' }, [ch.port2]);
  setTimeout(() => resolve(null), 2000);
});

let deferredPrompt = null;
addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredPrompt = e;
  stats.installPromptAvailable = true;
  $('#install').hidden = false;
});
$('#install').onclick = async () => {
  if (!deferredPrompt) return;
  deferredPrompt.prompt();
  stats.installOutcome = (await deferredPrompt.userChoice).outcome;
  deferredPrompt = null;
  $('#install').hidden = true;
};
addEventListener('appinstalled', () => { stats.installed = true; $('#install').hidden = true; });

const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
stats.displayMode = standalone ? 'standalone' : 'browser';
const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
if (isIOS && !standalone && !store.get('iosHintDismissed')) $('#ios-hint').hidden = false;
$('#ios-hint-close').onclick = () => { $('#ios-hint').hidden = true; store.set('iosHintDismissed', true); };

// ----------------------------------------------------------------- start
(async function start() {
  try {
    await loadNetwork();
  } catch {
    $('#banner').dataset.kind = 'offline';
    $('#banner').textContent = 'Map data is not available yet. Open the app once while online so it can be saved for offline use.';
    $('#banner').hidden = false;
  }
  loadTimetables();
  if (!navigator.onLine) { setMode('offline'); restoreLastKnown(); }
  connect();
})();
