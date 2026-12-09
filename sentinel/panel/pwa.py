"""Static PWA metadata and the deliberately non-caching service worker."""
from __future__ import annotations

import json


MAX_DOCUMENT_AGE_SECONDS = 45

# Only bounded text crosses a browser restart. A saved overview has no scripts,
# controls, health color, relative clock or reusable verification metadata.
REOPEN_SCRIPT = r"""
const overviewStorageKey = 'sentinel.paper.overview.v1';
function savedOverview() {
  try {
    const raw = localStorage.getItem(overviewStorageKey);
    if (!raw || raw.length > 16384) return null;
    const value = JSON.parse(raw);
    if (!value || typeof value.at !== 'string' || !Number.isFinite(Date.parse(value.at)) ||
        !Array.isArray(value.cards) || !value.cards.length || value.cards.length > 4) return null;
    return value.cards.every(card => Array.isArray(card) && card.length > 0 && card.length <= 10 &&
      card.every(line => typeof line === 'string' && line.length <= 320)) ? value : null;
  } catch (_) { return null; }
}
function rememberOverview() {
  try {
    const body = document.body.dataset;
    if (body.observationCurrent !== 'true' || body.refreshPending !== 'false') return;
    const at = body.generatedAt;
    if (!Number.isFinite(Date.parse(at))) return;
    const cards = [];
    for (const section of document.querySelectorAll('#portfolio-overview .overview-card[data-current="true"]')) {
      const heading = section.querySelector('h2');
      if (!heading) continue;
      const lines = [heading.textContent.trim().slice(0,320)];
      const fields = section.querySelectorAll('.plan-schedule strong:not(#market-open-countdown), .plan-legs li, .account-stats > div, .slot-counts span, .overview-unavailable');
      for (const field of Array.from(fields).slice(0,8)) {
        const line = Array.from(field.childNodes, n => n.textContent.trim()).filter(Boolean).join(' ');
        if (line) lines.push(line.slice(0,320));
      }
      const stamp = section.querySelector('.overview-evidence');
      if (stamp) lines.push(stamp.textContent.trim().slice(0,320));
      cards.push(lines);
      if (cards.length === 4) break;
    }
    if (!cards.length) return;
    const prior = savedOverview();
    if (prior && Date.parse(prior.at) > Date.parse(at)) return;
    localStorage.setItem(overviewStorageKey,JSON.stringify({at:at,cards:cards}));
  } catch (_) { /* Storage is optional on a private or full device. */ }
}
function paintSavedOverview() {
  const value = savedOverview();
  if (!value) return;
  const preview = document.getElementById('launch-overview');
  const fragment = document.createDocumentFragment();
  for (const [title,...lines] of value.cards) {
    const card = document.createElement('section');
    const heading = document.createElement('h2');
    heading.textContent = title;
    card.append(heading);
    for (const line of lines) {
      const p = document.createElement('p');
      p.textContent = line;
      card.append(p);
    }
    fragment.append(card);
  }
  document.getElementById('launch-stamp').textContent =
    'Last known · Last updated ' + new Date(value.at).toLocaleString();
  preview.replaceChildren(fragment);
}
""".strip()

# Current foreground pages write the v1 text format read by installed workers.
# Keep the launcher's original script above byte-stable for existing push clients.
REOPEN_SAVE_SCRIPT = r"""
function rememberOverview() {
  try {
    const page = document.body.dataset;
    const main = document.querySelector('#portfolio-overview main');
    if (!main || page.refreshPending !== 'false' || !Number.isFinite(Date.parse(page.generatedAt))) return;
    const storageKey = 'sentinel.paper.overview.v1';
    const raw = localStorage.getItem(storageKey);
    let prior = null;
    if (raw && raw.length <= 16384) {
      try { prior = JSON.parse(raw); } catch (_) { /* Replace corrupt device text. */ }
    }
    if (prior && Date.parse(prior.checkedAt || prior.at) > Date.parse(page.generatedAt)) return;
    const kinds = ['plan', 'run', 'account', 'book'];
    const cards = new Map();
    const scope = main.dataset.reopenScope;
    const removePlan = main.dataset.reopenPlanAbsent === 'true';
    if (!scope && prior && !removePlan) return;
    if (prior && Array.isArray(prior.keys) && Array.isArray(prior.cards) &&
        prior.keys.length === prior.cards.length && prior.keys.length <= kinds.length &&
        ((scope && scope === prior.scope) || (!scope && removePlan))) {
      prior.keys.forEach((kind, index) => {
        const lines = prior.cards[index];
        if (kinds.includes(kind) && Array.isArray(lines) && lines.length > 0 && lines.length <= 10 &&
            lines.every(line => typeof line === 'string' && line.length <= 320)) cards.set(kind, lines);
      });
    }
    if (removePlan) cards.delete('plan');
    let updated = removePlan;
    for (const section of main.querySelectorAll('[data-reopen-kind][data-current="true"]')) {
      const heading = section.querySelector('h2');
      const kind = section.dataset.reopenKind;
      if (!heading || !kinds.includes(kind) || (heading.id === 'preparation-title' && !removePlan)) continue;
      // Without a common account identity, a retirement can still remove the old
      // plan. Never combine new data from an unidentified account with prior cards.
      if (!scope && removePlan && prior && prior.scope) continue;
      const lines = [(section.dataset.reopenTitle || heading.textContent).trim().slice(0,320)];
      if (kind === 'book') lines.push('Book session '+section.dataset.reopenSession);
      for (const date of section.querySelectorAll('[data-reopen-date]')) lines.push(date.textContent.trim().slice(0,320));
      const selector = '.plan-schedule strong:not(#market-open-countdown), .plan-leg-main, .no-plan-changes, .account-stats > div, .slot-counts span, .run-order-counts';
      for (const field of section.querySelectorAll(selector)) {
        if (lines.length >= 10) break;
        const text = Array.from(field.childNodes, node => node.textContent.trim()).filter(Boolean).join(' ');
        if (text) lines.push(text.slice(0,320));
      }
      cards.set(kind,lines);
      updated = true;
    }
    if (!updated) return;
    const keys = kinds.filter(kind => cards.has(kind));
    const record = {scope:scope || (removePlan && prior && prior.scope) || '',
      keys:keys, cards:keys.map(kind => cards.get(kind)), checkedAt:page.generatedAt};
    const same = prior && record.scope === prior.scope && JSON.stringify(record.keys) === JSON.stringify(prior.keys) &&
      JSON.stringify(record.cards) === JSON.stringify(prior.cards) && Number.isFinite(Date.parse(prior.at));
    record.at = same ? prior.at : page.generatedAt;
    const encoded = JSON.stringify(record);
    if (encoded.length <= 16384) localStorage.setItem(storageKey,encoded);
  } catch (_) { /* Storage can be unavailable in a private or full browser. */ }
}
""".strip()

REQUEST_DEADLINE_SCRIPT = r"""
function dashboardDeadline(controller, operation) {
  var timer;
  var start = performance.now();
  var signal = controller.signal;
  var interrupted;
  var timeout = new Promise(function(_, reject) {
    interrupted = function() { reject(new Error("Dashboard request interrupted")); };
    signal.addEventListener("abort", interrupted, {once:true});
    timer = setTimeout(function() {
      reject(new Error("Dashboard request deadline exceeded"));
      controller.abort();
    }, 15000);
  });
  var read = operation().then(function(value) {
    if (performance.now() - start >= 15000) {
      controller.abort();
      throw new Error("Dashboard request deadline exceeded");
    }
    return value;
  });
  return Promise.race([timeout, read]).finally(function() {
    clearTimeout(timer);
    signal.removeEventListener("abort", interrupted);
  });
}

"""

CURRENT_DOCUMENT_SCRIPT = REQUEST_DEADLINE_SCRIPT + r"""
function sameDashboardOrigin(response) {
  return new URL(response.url || location.href, location.href).origin === location.origin;
}

function dashboardReadFailure(response, receivingBody) {
  if (!navigator.onLine) { return {kind:'offline', label:'Device offline', retryable:true}; }
  if (response && !sameDashboardOrigin(response)) {
    return {kind:'unverified', label:'Dashboard response unverified', retryable:false};
  }
  if (!response || receivingBody) {
    return {kind:'connection', label:'Connection delayed', retryable:true};
  }
  var busy = response.status === 503;
  var progress = '';
  if (busy) {
    try { progress = decodeURIComponent(response.headers.get('X-Sentinel-Deployment-Progress') || ''); }
    catch (_) { /* An unreadable optional header does not change connection status. */ }
  }
  return {kind:'connected', label:'Connected · waiting for current status', progress:progress,
    retryable:busy || response.headers.get('X-Sentinel-Panel-Status') === 'LAST_KNOWN'};
}

function dashboardRequests() {
  var active = null;
  var retry = null;
  function pending() { return active !== null || retry !== null; }
  function clearRetry() {
    clearTimeout(retry);
    retry = null;
  }
  return {
    pending: pending,
    begin() {
      if (pending()) { return null; }
      active = new AbortController();
      return active;
    },
    owns(request) { return active === request; },
    finish(request) {
      if (active !== request) { return false; }
      active = null;
      return true;
    },
    retryAfter(read, delay) {
      var scheduled = setTimeout(function() {
        if (retry !== scheduled) { return; }
        retry = null;
        read();
      }, delay);
      retry = scheduled;
    },
    clearRetry: clearRetry,
    cancel() {
      clearRetry();
      var request = active;
      active = null;
      if (request) { request.abort(); }
    }
  };
}

class ExpiredDashboardDocument extends Error {}

function currentDocument(html, status, response, started) {
  if (typeof html !== "string" || html.length > 2097152) {
    throw new Error("Dashboard response exceeds its document bound");
  }
  var next = new DOMParser().parseFromString(html, "text/html");
  var tick = performance.now();
  var generation = Date.parse(next.body.dataset.generatedAt);
  var stamp = response.headers.get("X-Sentinel-Server-Time");
  var serverTime = /^\d{13}$/.test(stamp || "") ? Number(stamp) :
    Date.parse(response.headers.get("Date")) + 999;
  var roundTrip = tick - started;
  var work = response.headers.get('X-Sentinel-Server-Work-Ms');
  if (/^\d{1,5}$/.test(work || '') && Number(work) <= roundTrip) {
    roundTrip -= Number(work);
  }
  var nextAge = serverTime + roundTrip - generation;
  var nextBudget = Number(next.body.dataset.maxAgeSeconds) * 1000;
  if (!next.getElementById("operational-state") ||
      !["CURRENT", "PARTIAL"].includes(status) ||
      next.body.dataset.observationCurrent !== (status === "CURRENT" ? "true" : "false") ||
      next.body.dataset.refreshPending !== "false" ||
      !Number.isFinite(nextAge) || !Number.isFinite(nextBudget) ||
      !Number.isFinite(roundTrip) || roundTrip < 0 ||
      nextBudget <= 0 || nextBudget > __MAX_AGE_MS__ ||
      serverTime < generation || nextAge < 0) {
    throw new Error("Dashboard response is incomplete");
  }
  if (nextAge >= nextBudget) {
    if (serverTime - generation >= nextBudget) {
      throw new Error("Dashboard evidence was already stale at the server");
    }
    throw new ExpiredDashboardDocument("Dashboard evidence expired during delivery");
  }
  next.sentinelClock = {generation:generation, budget:nextBudget, age:nextAge, tick:tick};
  return next;
}
""".replace('__MAX_AGE_MS__', str(MAX_DOCUMENT_AGE_SECONDS * 1000)).strip()


SNAPSHOT_SCRIPT = r"""
async function boundedDashboardBody(response) {
  if (!response.body || !response.body.getReader) {
    throw new Error("Dashboard response stream unavailable");
  }
  var stream = response.body.getReader();
  var decoder = new TextDecoder("utf-8", {fatal:true});
  var chunks = [];
  var total = 0;
  try {
    while (true) {
      var part = await stream.read();
      if (part.done) { break; }
      total += part.value.byteLength;
      if (total > 2097152) {
        throw new Error("Dashboard response exceeds its body bound");
      }
      chunks.push(decoder.decode(part.value, {stream:true}));
    }
    chunks.push(decoder.decode());
    return chunks.join("");
  } catch (error) {
    stream.cancel().catch(function() {});
    throw error;
  } finally {
    stream.releaseLock();
  }
}

function currentDashboardSnapshot(raw, status, response, started, controller) {
  if (!/^application\/json(?:\s*;|$)/i.test(response.headers.get("Content-Type") || "")) {
    throw new Error("Dashboard snapshot content type is invalid");
  }
  var value = JSON.parse(raw);
  if (!value || value.schema !== "sentinel.dashboard-snapshot/1") {
    throw new Error("Dashboard snapshot schema is invalid");
  }
  var keys = ["generated-at", "server-time", "health", "refresh-pending", "opening-refresh",
    "closing-refresh", "observation-current", "strict-observation-current", "controller-version",
    "max-age-seconds"];
  if (!value.metadata || !keys.every(function(key) { return typeof value.metadata[key] === "string"; }) ||
      !["heading", "errors", "overview", "details"].every(function(key) { return typeof value[key] === "string"; }) ||
      !/^[0-9a-f]{64}$/.test(value.metadata["controller-version"])) {
    throw new Error("Dashboard snapshot structure is invalid");
  }
  if (value.metadata["controller-version"] !== controller) {
    return {replacementController:value.metadata["controller-version"]};
  }
  function attribute(value) {
    return value.replace(/&/g, "&amp;").replace(/"/g, "&quot;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  var metadata = keys.map(function(key) {
    return 'data-' + key + '="' + attribute(value.metadata[key]) + '"';
  }).join(" ");
  var html = '<body ' + metadata + '><div class="wrap">' + value.heading +
    value.errors + value.overview + value.details + '</div></body>';
  // The whole measured handler interval lies inside this request. Charging it
  // again would count server work twice against the original evidence clock.
  var next = currentDocument(html, status, response, started);
  var wrap = next.querySelector(".wrap");
  if (!wrap || !wrap.querySelector("header #operational-state") ||
      !wrap.querySelector("#portfolio-overview") || !wrap.querySelector("#system-details")) {
    throw new Error("Dashboard snapshot regions are missing");
  }
  next.title = document.title;
  return next;
}
""".strip()


_LAUNCH_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><meta name="theme-color" content="#16111f">
<meta name="apple-mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.webmanifest"><title>Caesar's Palace</title>
<style>
html,body{margin:0;min-height:100%;background:#16111f;color:#e5dfeb;font:18px/1.5 system-ui}
body{padding:max(28px,env(safe-area-inset-top)) max(20px,env(safe-area-inset-right)) max(28px,env(safe-area-inset-bottom)) max(20px,env(safe-area-inset-left));box-sizing:border-box}
main{max-width:38rem;margin:8vh auto}h1{color:#f7d78c;font-size:1.65rem}
section{border:2px solid #54a8d8;border-radius:16px;padding:22px}#launch-status{color:#8dd2fb}p{color:#c2b7c8}
body[data-link="offline"] section,body[data-link="connection"] section{border-color:#756b7b}
body[data-link="offline"] #launch-status,body[data-link="connection"] #launch-status{color:#c2b7c8}
button,a{color:#f7d78c}button{font:inherit;padding:10px 20px;border:1px solid #756b7b;border-radius:10px;background:transparent}
button:disabled{opacity:.6}
#launch-overview section{border:1px solid #756b7b;background:#282031;margin:14px 0}
#launch-overview h2{font:1.25rem Georgia,serif;color:#ebd8ae;margin:0}
#launch-overview p{margin:.45em 0}
</style></head><body data-panel-launch="true"><main>
<h1>Caesar's Palace</h1><section aria-live="polite">
<strong id="launch-status">Connecting to current status…</strong>
<p id="launch-detail">Current system health has not been checked yet.</p>
<button id="launch-retry" type="button">Retry</button>
<noscript><p>JavaScript is disabled. <a href="/?document=1">Open the read-only status page</a>.</p></noscript>
</section><p id="launch-stamp">__LAUNCH_STAMP__</p>
<div id="launch-overview">__LAUNCH_CARDS__</div></main><script>
(function(){
  "use strict";
  __CURRENT_DOCUMENT_SCRIPT__
  __REOPEN_SCRIPT__
  __LAUNCH_PAINT__
  var requests = dashboardRequests();
  var away = false;
  var retryDelay = 5000;
  var status = document.getElementById("launch-status");
  var detail = document.getElementById("launch-detail");
  var retry = document.getElementById("launch-retry");
  function visible() { return !away && document.visibilityState === "visible"; }
  function offline() {
    document.body.dataset.link = 'offline';
    status.textContent = "STATUS NOT CURRENT — OFFLINE";
    detail.textContent = "This device will check system health when it reconnects.";
  }
  async function load() {
    if (document.body.dataset.panelLaunch !== "true" || !visible()) { return; }
    if (!navigator.onLine) { offline(); return; }
    var active = requests.begin();
    if (!active) { return; }
    retry.disabled = true;
    var response;
    var receivingBody = false;
    var started = performance.now();
    try {
      var html = await dashboardDeadline(active, async function() {
        response = await fetch(location.href, {cache:"no-store", credentials:"same-origin", headers:{"X-Sentinel-Refresh":"1"}, signal:active.signal});
        if (!response.ok || !["CURRENT", "PARTIAL"].includes(response.headers.get("X-Sentinel-Panel-Status")) ||
            !sameDashboardOrigin(response)) { throw new Error("Current status is not available"); }
        receivingBody = true;
        return response.text();
      });
      receivingBody = false;
      if (!requests.owns(active) || !visible()) { return; }
      var documentStatus = response.headers.get("X-Sentinel-Panel-Status");
      var next = currentDocument(html, documentStatus, response, started);
      window.sentinelDashboardClock = next.sentinelClock;
      document.open(); document.write(html); document.close();
    } catch (_error) {
      if (requests.owns(active) && visible()) {
        if (!navigator.onLine) { offline(); }
        else {
          var failure = dashboardReadFailure(response, receivingBody);
          document.body.dataset.link = failure.kind;
          var progress = failure.progress;
          var delay = progress ? 5000 : retryDelay;
          retryDelay = progress ? 5000 : Math.min(delay * 2, 30000);
          status.textContent = progress || (failure.kind === 'connection' ? 'STATUS NOT CURRENT — CONNECTION DELAYED' : failure.label);
          detail.textContent = "Current health is unavailable. Checking again in " + delay / 1000 + " seconds.";
          requests.retryAfter(load, delay);
        }
      }
    } finally {
      if (requests.finish(active)) { retry.disabled = false; }
    }
  }
  function resume() {
    if (status.textContent === "STATUS NOT CURRENT — OFFLINE" && navigator.onLine) {
      delete document.body.dataset.link;
      status.textContent = "Connecting to current status…";
      detail.textContent = "Current system health has not been checked yet.";
    }
    load();
  }
  function pause() {
    requests.cancel();
    retryDelay = 5000;
    retry.disabled = false;
  }
  function retryNow() {
    requests.clearRetry();
    retryDelay = 5000;
    resume();
  }
  retry.addEventListener("click", retryNow);
  document.addEventListener("visibilitychange", function(){
    away = document.visibilityState !== "visible";
    if (away) { pause(); } else { resume(); }
  });
  window.addEventListener("pagehide", function(){ away = true; pause(); });
  window.addEventListener("pageshow", function(event){ if (event.persisted) { away = false; resume(); } });
  window.addEventListener("online", retryNow);
  window.addEventListener("offline", function(){ pause(); offline(); });
  // Commit a painted neutral document before beginning the status round trip.
  requestAnimationFrame(function(){ requestAnimationFrame(load); });
})();
</script></body></html>""".replace('__CURRENT_DOCUMENT_SCRIPT__', CURRENT_DOCUMENT_SCRIPT).replace('__REOPEN_SCRIPT__', REOPEN_SCRIPT)


def launch_html(cards=None):
    from html import escape

    if cards:
        stamp = 'Last known records · checking current health.'
        preview = ''.join('<section><h2>'+escape(title)+'</h2>'
                          +''.join('<p>'+escape(line)+'</p>' for line in lines)+'</section>'
                          for title, *lines in cards)
    else:
        stamp = 'Waiting for the first verified update.'
        preview = ('<section><h2>Next trading plan</h2></section>\n'
                   '<section><h2>Recorded paper account</h2></section>')
    return (_LAUNCH_TEMPLATE.replace('__LAUNCH_PAINT__', '' if cards else 'paintSavedOverview();')
            .replace('__LAUNCH_STAMP__', stamp).replace('__LAUNCH_CARDS__', preview))


LAUNCH_HTML = launch_html()


MANIFEST = {
    "id": "/",
    "name": "Caesar's Palace",
    "short_name": "Caesar's",
    "description": "Private Sentinel operational monitoring",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#0e1116",
    "theme_color": "#b3261e",
    "icons": [
        {"src": "/static/caesars-palace-192.png", "sizes": "192x192",
         "type": "image/png", "purpose": "any"},
        {"src": "/static/caesars-palace-512.png", "sizes": "512x512",
         "type": "image/png", "purpose": "any maskable"},
    ],
}


SERVICE_WORKER = r"""
"use strict";
const LAUNCH_DOCUMENT = __LAUNCH_DOCUMENT__;
self.addEventListener("install", function(event) {
  event.waitUntil(self.skipWaiting());
});
self.addEventListener("activate", function(event) {
  event.waitUntil((async function() {
    var names = await caches.keys();
    await Promise.all(names.map(function(name) { return caches.delete(name); }));
    await self.clients.claim();
  })());
});
self.addEventListener("fetch", function(event) {
  if (event.request.mode !== "navigate") { return; }
  var url = new URL(event.request.url);
  if (event.request.method === "GET" && url.origin === self.location.origin &&
      url.pathname === "/" && url.searchParams.get("document") !== "1") {
    event.respondWith(Promise.resolve(new Response(LAUNCH_DOCUMENT, {
      status: 200, headers: {"Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store", "X-Sentinel-Panel-Status": "CONNECTING",
        "X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'"}
    })));
    return;
  }
  event.respondWith(fetch(event.request, {cache: "no-store"}).catch(function() {
    return new Response(
      "<!doctype html><html><head><meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'><meta name=color-scheme content='light dark'><title>Caesar's Palace — offline</title><style>body{margin:0;padding:max(24px,env(safe-area-inset-top)) max(18px,env(safe-area-inset-right)) max(24px,env(safe-area-inset-bottom)) max(18px,env(safe-area-inset-left));background:#16111f;color:#c2b7c8;font:600 18px/1.5 system-ui}main{max-width:38rem;margin:auto;border:2px solid #756b7b;border-radius:16px;padding:20px}small{display:block;margin-top:12px;font-weight:400}</style></head><body><main>STATUS NOT CURRENT — OFFLINE<small>This browser is offline. System health cannot be checked from this device; this notice does not record a system incident. Reconnect to the private Tailscale HTTPS origin.</small></main></body></html>",
      {status: 503, headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}}
    );
  }));
});
self.addEventListener("push", function(event) {
  var data = {};
  try { data = event.data ? event.data.json() : {}; } catch (_) {}
  var title = data.title || "Caesar's Palace — action required";
  var options = {
    body: data.body || "Open the operator panel for current evidence.",
    tag: data.tag || data.alert_id || "caesars-palace-unknown-alert",
    icon: data.icon || "/static/caesars-palace-192.png",
    badge: data.badge || "/static/caesars-palace-192.png",
    data: {url: data.url || "/", alert_id: data.alert_id || null}
  };
  event.waitUntil(self.registration.showNotification(title, options));
});
self.addEventListener("pushsubscriptionchange", function(event) {
  event.waitUntil((async function() {
    var subscription = event.newSubscription || null;
    if (!subscription) {
      var response = await fetch("/push/config", {
        credentials: "same-origin", cache: "no-store"
      });
      if (!response.ok) { throw new Error("Push configuration is unavailable."); }
      var config = await response.json();
      var value = config.applicationServerKey;
      var padding = "=".repeat((4 - value.length % 4) % 4);
      var binary = atob((value + padding).replace(/-/g, "+").replace(/_/g, "/"));
      var key = Uint8Array.from(binary, function(ch) { return ch.charCodeAt(0); });
      subscription = await self.registration.pushManager.subscribe({
        userVisibleOnly: true, applicationServerKey: key
      });
    }
    var replaced = await fetch("/push/subscriptions/refresh", {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        subscription: subscription.toJSON(),
        previous_endpoint: event.oldSubscription
          ? event.oldSubscription.endpoint : null
      })
    });
    if (!replaced.ok) { throw new Error("Push subscription refresh failed."); }
  })());
});
self.addEventListener("notificationclick", function(event) {
  event.notification.close();
  var requested = (event.notification.data && event.notification.data.url) || "/";
  var target = new URL(requested, self.location.origin).href;
  if (new URL(target).origin !== self.location.origin) {
    target = new URL("/", self.location.origin).href;
  }
  event.waitUntil(self.clients.matchAll({type: "window", includeUncontrolled: true})
    .then(function(windows) {
      for (var i = 0; i < windows.length; i += 1) {
        if (new URL(windows[i].url).origin === self.location.origin) {
          return windows[i].navigate(target).then(function(client) { return client.focus(); });
        }
      }
      return self.clients.openWindow(target);
    }));
});
""".replace('__LAUNCH_DOCUMENT__', json.dumps(LAUNCH_HTML)).strip()


__all__ = ["MANIFEST", "SERVICE_WORKER", "LAUNCH_HTML", "CURRENT_DOCUMENT_SCRIPT",
           "MAX_DOCUMENT_AGE_SECONDS"]
