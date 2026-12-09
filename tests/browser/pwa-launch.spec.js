'use strict';
const {test,expect}=require('@playwright/test');
const http=require('node:http');
const assert=require('node:assert/strict');
const {panelAssets,servePanelAsset}=require('./panel-assets.cjs');

async function fixture(request,{workerOnly=false,legacyWorker=false,partial=false,externalStyle=false,preview=false}={}) {
  let source=await (await request.get('/service-worker.js')).text();
  const match=source.match(/^const LAUNCH_DOCUMENT = (.+);$/m);
  expect(match,'shipped worker must expose only its static launch document').not.toBeNull();
  const launch=JSON.parse(match[1]);
  if(legacyWorker) {
    const current=source;
    source=source.replace(/  var url = new URL\(event.request.url\);[\s\S]*?\n    return;\n  }\n/,'');
    expect(source).not.toBe(current);
  }
  let template=await (await request.get('/?document=1')).text();
  if(preview) {
    template=template.replace(/(<div id="portfolio-overview"><main\b[^>]*>)/,
      '$1<section class="overview-card" data-current="true" data-reopen-kind="account"><h2>Recorded paper account</h2><div class="account-stats"><div><span>Cash</span><strong>$321.00</strong></div></div><p data-reopen-date>Account snapshot: test date</p></section>');
  }
  if(externalStyle) {
    const inline=/<style id="dashboard-stylesheet" data-source-href="([^"]+)">[\s\S]*?<\/style>/;
    expect(template).toMatch(inline);
    template=template.replace(inline,'<link id="dashboard-stylesheet" rel="stylesheet" href="$1">');
  }
  const assets=await panelAssets(request,template);
  const pending=new Set(),sockets=new Set(),requests=[];
  let held=true;
  function current(response) {
    // The private ASGI fixture has unconfigured/negative rows. Move only its
    // synthetic document time; never fabricate a healthy financial verdict.
    const html=template.replace(/data-generated-at="[^"]+"/,
      `data-generated-at="${new Date().toISOString()}"`)
      .replace(/(<body\b[^>]*\bdata-observation-current=")[^"]+("[^>]*>)/,
        `$1${partial?'false':'true'}$2`);
    response.writeHead(200,{'Content-Type':'text/html','Cache-Control':'no-store',
      'X-Sentinel-Panel-Status':partial?'PARTIAL':'CURRENT'});response.end(html);
  }
  const server=http.createServer((req,res)=>{
    const path=new URL(req.url,'http://fixture.invalid').pathname;
    if(assets.has(path)) {
      servePanelAsset(res,assets.get(path));return;
    }
    if(path==='/service-worker.js') {
      res.writeHead(200,{'Content-Type':'application/javascript','Cache-Control':'no-store'});
      res.end(source);return;
    }
    if(path==='/install') {
      res.writeHead(200,{'Content-Type':'text/html','Cache-Control':'no-store'});
      res.end('<!doctype html><title>Private worker installation</title><script>navigator.serviceWorker.register("/service-worker.js",{scope:"/",updateViaCache:"none"});</script>');return;
    }
    if(path==='/') {
      const navigation=req.headers['sec-fetch-mode']==='navigate'||
        req.headers['sec-fetch-dest']==='document'||(req.headers.accept||'').includes('text/html');
      requests.push({navigation,at:Date.now()});
      if(navigation && !workerOnly) {
        res.writeHead(200,{'Content-Type':'text/html','Cache-Control':'no-store',
          'X-Sentinel-Panel-Status':'CONNECTING'});res.end(launch);return;
      }
      if(held) {pending.add(res);res.once('close',()=>pending.delete(res));return;}
      current(res);return;
    }
    res.writeHead(404);res.end();
  });
  server.on('connection',socket=>{sockets.add(socket);socket.once('close',()=>sockets.delete(socket));});
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
  return {url:`http://127.0.0.1:${server.address().port}/`,requests,
    hold(){held=true;},
    waiting(){return pending.size;},
    interrupt(){
      for(const response of pending) {
        response.writeHead(200,{'Content-Type':'text/html','X-Sentinel-Panel-Status':'CURRENT','Content-Length':'65536'});
        response.write('<!doctype html>',()=>response.destroy());
      }
    },
    release(){held=false;for(const response of pending) current(response);pending.clear();},
    async close(){for(const response of pending)response.destroy();
      const stopped=new Promise(resolve=>server.close(resolve));
      for(const socket of sockets)socket.destroy();await stopped;}};
}

test.describe('First document before current evidence',()=>{
  test.use({serviceWorkers:'block'});
  test('independent account refresh and verified plan retirement survive a browser reopen',async({page,request})=>{
    const source=await (await request.get('/?document=1')).text();
    const script=source.slice(source.indexOf('function rememberOverview()'),source.indexOf('function rememberOverview()')+10000)
      .split('\n}')[0]+'\n}';
    const fixture='http://127.0.0.1:18947/';
    await page.route(fixture, route=>route.fulfill({contentType:'text/html',body:'<body></body>'}));
    await page.goto(fixture);
    const result=await page.evaluate(source=>{
      const save=new Function(source+';rememberOverview();');
      const key='sentinel.paper.overview.v1';
      document.body.innerHTML='<div id="portfolio-overview"><main data-reopen-scope="bound" data-reopen-plan-absent="false">'+
        '<section data-reopen-kind="plan" data-current="true" data-reopen-title="Saved paper plan"><h2>Next trading plan</h2>'+
        '<p data-reopen-date>Trading session Dec 9 · Saved Dec 8</p><div class="plan-leg-main"><b>AAA</b><b>Buy</b><b>1 share</b></div>'+
        '<details>Private client and broker IDs</details><strong id="market-open-countdown">Market open in 5 minutes</strong></section>'+
        '<section data-reopen-kind="account" data-current="true"><h2>Recorded paper account</h2><p>Cash last checked: old</p>'+
        '<p data-reopen-date>Account snapshot: Dec 8</p><div class="account-stats"><div><span>Cash</span><strong>$321</strong></div></div></section></main></div>';
      const body=document.body.dataset, main=document.querySelector('main');
      const plan=document.querySelector('[data-reopen-kind="plan"]'), cash=document.querySelector('.account-stats strong');
      body.refreshPending='false'; body.observationCurrent='true';
      const write=seconds=>{
        body.generatedAt=new Date(Date.UTC(2031,3,21,12,0,seconds)).toISOString();
        save(); return JSON.parse(localStorage.getItem(key));
      };
      const first=write(0);
      body.observationCurrent='false'; plan.dataset.current='false'; cash.textContent='$450';
      const partial=write(2);
      body.refreshPending='true'; main.dataset.reopenPlanAbsent='true';
      const expired=write(3);
      body.refreshPending='false';
      const absent=write(4);
      main.dataset.reopenPlanAbsent='false'; plan.dataset.current='true';
      const late=write(1);
      plan.querySelector('[data-reopen-date]').textContent='Trading session Dec 10 · Saved Dec 9';
      const successor=write(6);
      return {first,partial,expired,absent,late,successor};
    },script);
    expect(result.first.cards.flat().join(' ')).toContain('AAA Buy 1 share');
    expect(result.first.cards.flat().join(' ')).not.toMatch(/Private client|Market open in|Cash last checked/);
    expect(result.partial.cards[0]).toEqual(result.first.cards[0]);
    expect(result.partial.cards[1]).toContain('Cash $450');
    expect(result.expired).toEqual(result.partial);
    expect(result.absent.keys).toEqual(['account']);
    expect(result.late).toEqual(result.absent);
    expect(result.successor.cards[0]).toContain('Trading session Dec 10 · Saved Dec 9');
  });
  async function firstStyledDocument(page,request,{externalStyle=false,failed=false}={}) {
    const f=await fixture(request,{externalStyle});
    let cssRequests=0,releaseCSS;
    const held=new Promise(resolve=>{releaseCSS=resolve;});
    await page.route('**/*.css',async route=>{
      cssRequests++;
      if(failed)return route.abort('failed');
      await held;return route.continue();
    });
    try {
      await page.goto(f.url,{waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-status')).toBeVisible();
      f.release();await expect(page.locator('#operational-state')).toBeAttached();
      const state=await page.evaluate(()=>{
        const sheet=document.getElementById('dashboard-stylesheet');
        return {inline:sheet.tagName==='STYLE',ready:!!sheet.sheet&&sheet.sheet.cssRules.length>0,
          ratio:getComputedStyle(document.querySelector('.brand')).aspectRatio};
      });
      return {...state,cssRequests};
    } finally {releaseCSS();f.release();await page.goto('about:blank',{waitUntil:'commit'});await f.close();}
  }
  function atomicStyle(state) {
    assert.equal(state.inline,true,'essential styles depended on another request');
    assert.equal(state.ready,true,'meaningful dashboard appeared before its styles');
    assert.equal(state.ratio,'3 / 1','meaningful dashboard was unstyled');
    assert.equal(state.cssRequests,0,'essential styles started another request');
  }
  for(const failed of [false,true]) {
    test(`cold launch is styled when external CSS is ${failed?'unavailable':'held'}`,async({page,request})=>{
      atomicStyle(await firstStyledDocument(page,request,{failed}));
    });
  }
  test('restoring an external stylesheet reproduces the cold-launch failure',async({page,request})=>{
    const state=await firstStyledDocument(page,request,{externalStyle:true});
    expect(()=>atomicStyle(state)).toThrow(/essential styles depended on another request/);
  });
  test('a visible cold launch recovers from a lost first status request',async({page,request})=>{
    const f=await fixture(request);
    let interrupted=false;
    try {
      await page.route(f.url,async route=>{
        if (!interrupted && !route.request().isNavigationRequest()) {
          interrupted=true;
          return route.abort('connectionreset');
        }
        return route.continue();
      });
      await page.goto(f.url,{waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-status')).toContainText('CONNECTION DELAYED');
      await expect(page.locator('body')).toHaveAttribute('data-link','connection');
      expect(interrupted).toBe(true);
      await expect(page.locator('#operational-state')).toHaveCount(0);
      f.release();
      await expect(page.locator('#operational-state')).toBeVisible({timeout:12000});
    } finally {await page.goto('about:blank');await f.close();}
  });
  for(const kind of ['busy','deployment','invalid document']) {
    test(`connected launch explains ${kind} and recovers on retry`, async({page,request})=>{
      const f=await fixture(request);
      let failed=false;
      try {
        await page.route(f.url, async route=>{
          if(route.request().isNavigationRequest()||failed)return route.continue();
          failed=true;
          const headers={'Content-Type':'text/html'};
          if(kind==='deployment')headers['X-Sentinel-Deployment-Progress']='Verifying%20installation';
          if(kind==='invalid document')headers['X-Sentinel-Panel-Status']='CURRENT';
          return route.fulfill({status:kind==='invalid document'?200:503,headers,body:'<html>Waiting</html>'});
        });
        await page.goto(f.url,{waitUntil:'domcontentloaded'});
        await expect(page.locator('body')).toHaveAttribute('data-link','connected');
        await expect(page.locator('#launch-status')).toHaveText(kind==='deployment'?'Verifying installation':'Connected · waiting for current status');
        await expect(page.locator('#launch-status')).toHaveCSS('color','rgb(141, 210, 251)');
        f.release();
        await page.locator('#launch-retry').click();
        await expect(page.locator('#operational-state')).toBeVisible();
      } finally {f.release();await page.goto('about:blank');await f.close();}
    });
  }
  test('a fresh partial response installs with explicit non-current observation metadata',async({page,request})=>{
    const f=await fixture(request,{partial:true});
    try {
      await page.goto(f.url,{waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-status')).toBeVisible();
      f.release();await expect(page.locator('.brand')).toBeVisible();
      await expect(page.locator('body')).toHaveAttribute('data-observation-current','false');
      await expect(page.locator('body')).toHaveAttribute('data-refresh-pending','false');
      await expect(page.locator('#review-acknowledge')).toHaveCount(0);
    } finally {f.release();await page.goto('about:blank',{waitUntil:'commit',timeout:3000}).catch(()=>{});await f.close();}
  });
  test('uncontrolled iPhone-sized launch paints while the status request is held',async({page,request},testInfo)=>{
    const f=await fixture(request);
    try {
      const started=Date.now();await page.goto(f.url,{waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-status')).toBeVisible();
      expect(Date.now()-started).toBeLessThan(2000);
      await expect.poll(()=>f.requests.filter(x=>!x.navigation).length).toBe(1);
      await expect(page.locator('#operational-state')).toHaveCount(0);
      await testInfo.attach('launch-before-status',{body:await page.screenshot(),contentType:'image/png'});
      f.release();await expect(page.locator('.brand')).toBeVisible();
      await expect(page.locator('[data-panel-launch]')).toHaveCount(0);
    } finally {f.release();await page.goto('about:blank',{waitUntil:'commit',timeout:3000}).catch(()=>{});await f.close();}
  });
});

test.describe('Installed worker launch',()=>{
  test.skip(({browserName})=>browserName!=='chromium');
  test.use({serviceWorkers:'allow'});
  test('saved overview survives stalled, interrupted and offline reopen until fresh data arrives',async({context,page,request})=>{
    const f=await fixture(request,{workerOnly:true,preview:true});
    try {
      await page.goto(f.url+'install');
      await expect.poll(()=>page.evaluate(()=>Boolean(navigator.serviceWorker.controller))).toBe(true);
      await page.goto(f.url);
      await expect(page.locator('#launch-stamp')).toContainText('first verified update');
      await expect(page.locator('#launch-overview h2')).toHaveCount(2);
      f.release();
      await expect.poll(()=>page.evaluate(()=>localStorage.getItem('sentinel.paper.overview.v1'))).toContain('$321.00');
      f.hold();
      await page.reload({waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-overview')).toContainText('Cash $321.00');
      await expect(page.locator('#launch-stamp')).toContainText('Last known · Last updated');
      await expect(page.locator('#operational-state')).toHaveCount(0);
      await expect.poll(()=>f.waiting()).toBeGreaterThan(0);
      f.interrupt();
      await expect(page.locator('#launch-status')).toContainText('CONNECTION DELAYED');
      await expect(page.locator('#launch-overview')).toContainText('$321.00');
      await context.setOffline(true);
      await page.reload({waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-status')).toContainText('OFFLINE');
      await expect(page.locator('#launch-overview')).toContainText('Account snapshot: test date');
      f.release();
      await context.setOffline(false);
      await expect(page.locator('#operational-state')).toBeVisible();
      await expect(page.locator('#launch-overview')).toHaveCount(0);
    } finally {await context.setOffline(false);f.release();await page.goto('about:blank');await f.close();}
  });
  test('a previous network-first worker also receives the fast server launch document',async({page,request})=>{
    const f=await fixture(request,{legacyWorker:true});
    try {
      await page.goto(f.url+'install');await page.evaluate(()=>navigator.serviceWorker.ready);
      await expect.poll(()=>page.evaluate(()=>Boolean(navigator.serviceWorker.controller))).toBe(true);
      const started=Date.now();await page.goto(f.url,{waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-status')).toBeVisible();
      expect(Date.now()-started).toBeLessThan(2000);
      await expect.poll(()=>f.requests.filter(x=>!x.navigation).length).toBe(1);
      expect(f.requests.filter(x=>x.navigation)).toHaveLength(1);
      await expect(page.locator('#operational-state')).toHaveCount(0);
      f.release();await expect(page.locator('.brand')).toBeVisible();
    } finally {f.release();await page.goto('about:blank',{waitUntil:'commit',timeout:3000}).catch(()=>{});await f.close();}
  });
  test('closed page reopens immediately through the real worker with no cached health',async({context,page,request},testInfo)=>{
    const f=await fixture(request,{workerOnly:true});
    let reopened;
    try {
      await page.goto(f.url+'install');
      await page.evaluate(()=>navigator.serviceWorker.ready);
      await expect.poll(()=>page.evaluate(()=>Boolean(navigator.serviceWorker.controller))).toBe(true);
      await page.close();reopened=await context.newPage();
      const started=Date.now();const response=await reopened.goto(f.url,{waitUntil:'domcontentloaded'});
      expect(response.fromServiceWorker()).toBe(true);
      expect(response.headers()['x-sentinel-panel-status']).toBe('CONNECTING');
      await expect(reopened.locator('#launch-status')).toBeVisible();
      expect(Date.now()-started).toBeLessThan(2000);
      await expect.poll(()=>f.requests.length).toBe(1);
      expect(f.requests[0].navigation).toBe(false);
      await expect(reopened.locator('#operational-state')).toHaveCount(0);
      expect(await reopened.evaluate(()=>caches.keys())).toEqual([]);
      await testInfo.attach('controlled-reopen-before-status',{body:await reopened.screenshot(),contentType:'image/png'});
      f.release();await expect(reopened.locator('.brand')).toBeVisible();
    } finally {if(reopened)await reopened.goto('about:blank');await f.close();}
  });
  test('offline reopening paints a neutral document and stores no financial snapshot',async({context,page,request})=>{
    const f=await fixture(request,{workerOnly:true});
    try {
      await page.goto(f.url+'install');await page.evaluate(()=>navigator.serviceWorker.ready);
      await expect.poll(()=>page.evaluate(()=>Boolean(navigator.serviceWorker.controller))).toBe(true);
      await context.setOffline(true);await page.goto(f.url,{waitUntil:'domcontentloaded'});
      await expect(page.locator('#launch-status')).toContainText('OFFLINE');
      await expect(page.locator('#operational-state')).toHaveCount(0);
      expect(await page.evaluate(()=>caches.keys())).toEqual([]);
      expect(f.requests).toHaveLength(0);
    } finally {await context.setOffline(false);await page.goto('about:blank');await f.close();}
  });
});
