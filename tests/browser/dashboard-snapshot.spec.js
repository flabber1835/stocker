const {test, expect} = require('@playwright/test');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

test.use({serviceWorkers: 'block'});

test('snapshot recovers after suspension, rejects a torn view and keeps the shell', async ({page}) => {
  const fixture = JSON.parse(fs.readFileSync(process.env.SENTINEL_DOM_FIXTURE, 'utf8')).snapshot_transport;
  let snapshots = 0;
  let navigations = 0;
  let invalid = false;
  let deployed = false;
  let testClock = fixture.time;
  const server = http.createServer((request, response) => {
    const path = new URL(request.url, 'http://localhost').pathname;
    if (path === '/') {
      navigations += 1;
      response.setHeader('Content-Type', 'text/html; charset=utf-8');
      return response.end(fixture.document);
    }
    if (path !== '/dashboard/snapshot') {
      response.writeHead(404);
      return response.end();
    }
    snapshots += 1;
    const metadata = {...fixture.snapshot.metadata, 'generated-at': new Date(testClock).toISOString()};
    if (invalid) metadata['observation-current'] = 'false';
    if (deployed) metadata['controller-version'] = '8'.repeat(64);
    const value = {...fixture.snapshot, metadata,
      heading: fixture.snapshot.heading.replace(
        /(id="operational-state"[^>]*>)[^<]+/,
        '$1Current snapshot ' + snapshots)};
    response.writeHead(200, {'Content-Type':'application/json',
      'X-Sentinel-Panel-Status':'CURRENT', 'X-Sentinel-Server-Time':String(testClock)});
    const body = JSON.stringify(value);
    response.write(body.slice(0, 100));
    response.end(body.slice(100));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const url = 'http://127.0.0.1:' + server.address().port;
  try {
    await page.clock.install({time: new Date(fixture.time)});
    await page.goto(url);
    await page.evaluate(() => {
      window.originalOverview = document.querySelector('#portfolio-overview');
      window.originalBrand = document.querySelector('.brand');
      document.querySelector('#system-details').open = true;
    });
    testClock += 5000;
    await page.clock.runFor(5000);
    await expect(page.locator('#operational-state')).toHaveText('Current snapshot 1');
    expect(navigations).toBe(1);
    expect(await page.evaluate(() =>
      document.querySelector('#portfolio-overview') === window.originalOverview &&
      document.querySelector('.brand') === window.originalBrand)).toBe(true);
    await expect(page.locator('#system-details')).toHaveAttribute('open', '');

    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', {configurable:true, value:'hidden'});
      document.dispatchEvent(new Event('visibilitychange'));
    });
    testClock += 60000;
    await page.clock.fastForward(60000);
    expect(snapshots).toBe(1);

    invalid = true;
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', {configurable:true, value:'visible'});
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await expect(page.locator('body')).toHaveAttribute('data-link','unverified');
    await expect(page.locator('#operational-state')).not.toHaveText('Current snapshot 2');
    expect(snapshots).toBe(2);

    invalid = false;
    testClock += 5000;
    await page.clock.runFor(5000);
    await expect(page.locator('#operational-state')).toHaveText('Current snapshot 3');
    expect(navigations).toBe(1);

    deployed = true;
    testClock += 5000;
    await page.clock.runFor(5000);
    await expect(page).toHaveURL(url + '/?document=1');
    // The fixture deliberately serves the old shell across the navigation.
    await expect(page.locator('body')).toHaveAttribute('data-link','unverified');
    testClock += 10000;
    await page.clock.runFor(10000);
    expect(navigations).toBe(2);
  } finally {
    server.close();
  }
});

test.describe('Service-worker-controlled dashboard', () => {
  test.use({serviceWorkers: 'allow'});

  test('recovery retains decoded art and accepts a usable short evidence window', async ({browserName, context, page}) => {
    test.setTimeout(45_000);
    if (browserName === 'webkit') {
      // The Windows WebKit loopback fixture hangs during a second registration
      // from the rewritten launch document when its native push API is exposed.
      // Exercise the actual worker and artwork here, without initializing push.
      await context.addInitScript(() => { delete window.PushManager; });
    }
    const fixture = JSON.parse(fs.readFileSync(process.env.SENTINEL_DOM_FIXTURE, 'utf8')).snapshot_transport;
    const assets = path.join(__dirname, '../../sentinel/panel/static');
    let reads = 0;
    let releaseAmber;
    const waitAmber = new Promise(resolve => { releaseAmber = resolve; });
    const server = http.createServer(async (request, response) => {
      const pathname = new URL(request.url, 'http://localhost').pathname;
      if (pathname === '/install') {
        response.writeHead(200, {'Content-Type':'text/html'});
        return response.end('<script>navigator.serviceWorker.register("/service-worker.js")</script>');
      }
      if (pathname === '/service-worker.js') {
        response.writeHead(200, {'Content-Type':'text/javascript','Cache-Control':'no-store',
          'Service-Worker-Allowed':'/'});
        return response.end(fixture.worker);
      }
      if (pathname === '/manifest.webmanifest') {
        response.writeHead(200, {'Content-Type':'application/manifest+json','Cache-Control':'no-store'});
        return response.end(JSON.stringify(fixture.manifest));
      }
      if (pathname === fixture.device_path) {
        response.writeHead(200, {'Content-Type':'text/javascript'});
        return response.end(fixture.device_script);
      }
      if (/^\/static\/caesars-status-(green|amber|red)(-still)?\.gif$/.test(pathname)) {
        if (pathname.includes('amber')) await waitAmber;
        response.writeHead(200, {'Content-Type':'image/gif'});
        return response.end(fs.readFileSync(path.join(assets, path.basename(pathname))));
      }
      if (/^\/static\/caesars-palace-(180|192|512)\.png$/.test(pathname)) {
        response.writeHead(200, {'Content-Type':'image/png'});
        return response.end(fs.readFileSync(path.join(assets, path.basename(pathname))));
      }
      if (pathname === '/') {
        await new Promise(resolve => setTimeout(resolve, 900));
        const now = Date.now();
        const document = fixture.document
          .replace(/data-generated-at="[^"]+"/, `data-generated-at="${new Date(now).toISOString()}"`)
          .replace(/data-server-time="[^"]+"/, `data-server-time="${now}"`)
          .replace(/(<body\b[^>]*\bdata-health=")[^"]+"/, '$1green"');
        response.writeHead(200, {'Content-Type':'text/html','X-Sentinel-Panel-Status':'CURRENT',
          'X-Sentinel-Server-Time':String(now)});
        return response.end(document.replace(/caesars-status-amber/g, 'caesars-status-green'));
      }
      if (pathname !== '/dashboard/snapshot') { response.writeHead(404); return response.end(); }
      reads += 1;
      const attempt = reads;
      if (attempt === 1) {
        response.writeHead(503, {'X-Sentinel-Panel-Status':'RETRY_EVIDENCE'});
        return response.end();
      }
      if (attempt === 2) await new Promise(resolve => setTimeout(resolve, 1150));
      const now = Date.now();
      const value = {...fixture.snapshot, metadata:{...fixture.snapshot.metadata,
        'generated-at':new Date(now).toISOString(), 'server-time':String(now), health:'amber',
        'max-age-seconds':attempt === 2 ? '1.1' : '30'},
      heading:fixture.snapshot.heading.replace(/(id="operational-state"[^>]*>)[^<]+/,
        '$1Verified warning ' + attempt)};
      response.writeHead(200, {'Content-Type':'application/json','X-Sentinel-Panel-Status':'CURRENT',
        'X-Sentinel-Server-Time':String(now),'X-Sentinel-Server-Work-Ms':attempt === 2 ? '1000' : '0'});
      return response.end(JSON.stringify(value));
    });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const url = 'http://127.0.0.1:' + server.address().port;
    let reopened;
    try {
      await page.goto(url + '/install');
      await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
      await expect.poll(() => page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);
      await page.close();
      reopened = await context.newPage();
      await reopened.goto(url, {waitUntil:'domcontentloaded'});
      await expect(reopened.locator('#launch-status')).toBeVisible();
      const artwork = reopened.locator('.brand img[data-banner-src]');
      await expect(reopened.locator('#operational-state')).toBeVisible({timeout:15_000});
      await expect.poll(() => reopened.evaluate(() =>
        document.querySelector('.brand img[data-banner-src]')?.naturalWidth), {timeout:10_000}).toBe(1086);
      await expect(reopened.locator('.brand-fallback')).toBeHidden();
      await expect(reopened.locator('#operational-state')).toHaveText('Verified warning 2');
      await expect(artwork).toBeVisible();
      expect(await artwork.evaluate(img => img.naturalWidth)).toBe(1086);
      await expect(reopened.locator('.brand-fallback')).toBeHidden();
      releaseAmber();
      await expect(artwork).toHaveAttribute('src', /amber(?:-still)?\.gif$/);
    } finally {
      releaseAmber();
      if (reopened) await reopened.close();
      server.closeAllConnections();
      await new Promise(resolve => server.close(resolve));
    }
  });
});
