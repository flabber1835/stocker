"""Recover only a failed brand resource, independently of financial evidence."""

MARQUEE_ASSETS = frozenset(
    f'caesars-status-{color}{suffix}.gif'
    for color in ('green', 'amber', 'red')
    for suffix in ('', '-still')
)

BANNER_SCRIPT = r"""
(function(){
  var image = document.querySelector('.brand img[data-banner-src]');
  var fallback = document.querySelector('.brand-fallback');
  if (!image || !fallback) { return; }
  var body = document.body;
  var root = document.documentElement;
  var motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  var states = window.__sentinelMarqueeResources || Object.create(null);
  window.__sentinelMarqueeResources = states;
  var asset, selected, neutral, progressLabel;
  var brandName = fallback.textContent;
  function paint() {
    var ready = image.complete && image.naturalWidth > 0;
    if (progressLabel && (!selected || image !== selected.image || !ready)) {
      image.hidden = true;
      fallback.textContent = progressLabel;
      fallback.hidden = false;
      return;
    }
    fallback.textContent = brandName;
    image.classList.toggle('unknown-sign', neutral || !selected || image !== selected.image);
    image.hidden = !ready;
    fallback.hidden = ready;
  }
  function inspect(selection) {
    if (selection !== selected || selection.state.failed || !selection.image.complete) { return; }
    var candidate = selection.image;
    var state = selection.state;
    if (candidate.naturalWidth > 0) {
      if (image !== candidate) { image.replaceWith(candidate); image = candidate; }
      if (progressLabel === 'Status updated') { progressLabel = null; }
      paint();
      return;
    }
    if (state.recovered) { state.failed = true; paint(); return; }
    // A failed URL gets one new identity. Retain a decoded marquee while the
    // candidate loads, and ignore completion from a superseded selection.
    state.recovered = true;
    state.url = asset + '?banner-load=' + Date.now().toString(36) + '-' +
      Math.random().toString(36).slice(2,10);
    candidate.src = state.url;
  }
  function sync() {
    var color = body.dataset.health;
    var retained = color === 'blue' && ['amber', 'red'].includes(body.dataset.lastWarning);
    if (retained) { color = body.dataset.lastWarning; }
    var known = ['green', 'amber', 'red'].includes(color);
    var disconnected = root.classList.contains('not-current');
    var checking = retained || root.classList.contains('checking-status') || body.dataset.refreshPending === 'true';
    var transportProgress = color === 'green' && body.dataset.refreshProgress === 'owned' &&
      root.classList.contains('checking-status') && !root.classList.contains('expired-status') && !disconnected;
    if (transportProgress) { color = 'amber'; }
    // A stale green must lose its color. Retain dated warnings during a check.
    var unknown = !known || disconnected || (checking && color === 'green');
    var still = unknown || checking || motion.matches;
    if (transportProgress || (!unknown && color === 'amber' &&
        (body.dataset.openingRefresh === 'true' || body.dataset.closingRefresh === 'true'))) {
      progressLabel = 'Refreshing status';
    } else if (progressLabel && !unknown && color === 'green') {
      progressLabel = 'Status updated';
    } else {
      progressLabel = null;
    }
    var next = '/static/caesars-status-' + (unknown ? 'green' : color) +
      (still ? '-still' : '') + '.gif';
    neutral = unknown;
    if (asset === next) { paint(); return; }
    asset = next;
    var state = states[asset];
    if (!state || (state.url !== asset &&
        !(typeof state.url === 'string' && state.url.startsWith(asset + '?banner-load=') &&
          /^[a-z0-9-]+$/.test(state.url.slice(asset.length + '?banner-load='.length))))) {
      state = {url:asset, recovered:false, failed:false};
      states[asset] = state;
    }
    if (state.failed) { selected = null; paint(); return; }
    var candidate = image;
    if (image.getAttribute('src') !== state.url) {
      candidate = document.createElement('img');
      candidate.width = image.width;
      candidate.height = image.height;
      candidate.alt = image.alt;
      candidate.setAttribute('data-banner-src', image.getAttribute('data-banner-src'));
    }
    var selection = {image:candidate, state:state};
    selected = selection;
    if (candidate !== image) {
      candidate.addEventListener('load', function(){ inspect(selection); });
      candidate.addEventListener('error', function(){ inspect(selection); });
      candidate.src = state.url;
    }
    paint();
    inspect(selection);
  }
  image.addEventListener('error', function(){ if (selected && image === selected.image) { inspect(selected); } });
  image.addEventListener('load', function(){ if (selected && image === selected.image) { inspect(selected); } else { paint(); } });
  window.addEventListener('pageshow', function(){ if (selected) { inspect(selected); } });
  if (motion.addEventListener) { motion.addEventListener('change', sync); }
  else if (motion.addListener) { motion.addListener(sync); }
  var update = new MutationObserver(sync);
  update.observe(body, {attributes:true, attributeFilter:['data-health','data-refresh-pending','data-last-warning',
    'data-refresh-progress','data-opening-refresh','data-closing-refresh']});
  update.observe(root, {attributes:true, attributeFilter:['class']});
  sync();
})();
"""
