const {test, expect} = require('@playwright/test');
const fs = require('node:fs');
const http = require('node:http');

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
      document.querySelector('#system-details').open = true;
    });
    testClock += 5000;
    await page.clock.runFor(5000);
    await expect(page.locator('#operational-state')).toHaveText('Current snapshot 1');
    expect(navigations).toBe(1);
    expect(await page.evaluate(() =>
      document.querySelector('#portfolio-overview') === window.originalOverview)).toBe(true);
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
