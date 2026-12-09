// Execute the actual rendered refresh controller against failed/overlapping reads.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const stamp = Date.parse(input.generated);
let now = ['resume-initial-pending','transport-expired-initial'].includes(input.wake) ? stamp + 120000 : stamp;
let sequence = 0;
const timers = new Map();
const listeners = {};
const reads = [];
const writes = [];
const installed = [];
let currentRegions = input.case?.currentRegions === true;
const initialHealth = input.case?.warning || (input.wake.startsWith('partial-short-') ? 'blue' :
  ['known-failure','resume-known-failure','hidden-initial-known-failure'].includes(input.wake) || input.case?.knownNegative ? 'red' : 'green');
const badge = { className: {blue:'state checking',amber:'state warn',red:'state fail',green:'state ok'}[initialHealth], textContent: 'current' };
const heartbeat = { textContent: 'current' };
const preparation = { textContent: 'Preparing closing snapshot' };
const planReadiness = { textContent: 'Next trading plan: not ready yet.' };
const classes = new Set();
let focusRestored = false;
const expandedDetail = {dataset: {detailKey: 'shadow-holdings'}, open: true,
  querySelector: () => ({focus: options => { assert.equal(options.preventScroll, true); focusRestored = true; }})};
const document = {
  activeElement: {closest: () => expandedDetail},
  body: { dataset: { health:initialHealth, controllerVersion:input.script.match(/sentinelDashboardControllerVersion = "([^"]+)"/)[1], generatedAt: input.wake === 'invalid-date' ? 'invalid' :
      input.generated,
      maxAgeSeconds: input.budget,
      refreshPending: ['initial-pending','resume-initial-pending','partial-short-pending'].includes(input.wake) ? 'true' : 'false',
      observationCurrent: input.wake === 'transport-unowned-focus' || input.wake.startsWith('partial-short-') ? 'false' : 'true' } },
  documentElement: { classList: { add: (...values) => values.forEach(value=>classes.add(value)),
    remove: (...values) => values.forEach(value=>classes.delete(value)), contains: value => classes.has(value) } },
  visibilityState: input.wake === 'initial-hidden' || input.wake.startsWith('hidden-initial-') ? 'hidden' : 'visible',
  getElementById: id => ({'operational-state': badge, 'preparation-stage': preparation,
    'plan-readiness': planReadiness, 'dashboard-heartbeat': heartbeat})[id] ?? null,
  addEventListener: (name, fn) => { listeners[name] = fn; },
  querySelector: selector => selector === '.row[data-current="true"]' && currentRegions ? {} : null,
  querySelectorAll: selector => selector.includes('[open]') ?
    [expandedDetail].filter(item => item.open) : [expandedDetail],
  open() { writes.push('open'); },
  write(html) { writes.push(html); },
  close() { writes.push('close'); expandedDetail.open = false; },
  acceptSnapshot(next) {
    writes.push(next.fixtureValue);
    Object.assign(this.body.dataset, next.body.dataset);
    currentRegions = next.currentRegions;
    badge.className = next.fixtureValue.startsWith('partial') ? 'state checking' : 'state ok';
  },
};
class Clock extends Date { static now() { return now + (input.case?.deviceSkew || 0); } }
class Parser {
  parseFromString(html) {
    return { fixtureValue:html, currentRegions: ['partial','partial-same','partial-new'].includes(html),
      getElementById: () => html === 'incomplete' ? null : {},
      body: { dataset: { health:html.startsWith('partial')?'blue':'green', controllerVersion:input.script.match(/sentinelDashboardControllerVersion = "([^"]+)"/)[1], generatedAt: html === 'invalid-date' ? 'invalid' :
        new Date(html === 'stale' ? now - 120000 :
          html === 'in-transit' ? now - Number(input.budget)*1000 + 1 : html === 'future' ? now + 10000 :
          html === 'partial-same' ? stamp : now).toISOString(),
        maxAgeSeconds: ({'invalid-budget': 'invalid', 'zero-budget': '0',
          'infinite-budget': 'Infinity', 'oversized-budget': '99999'})[html] ?? input.budget,
        refreshPending: html === 'pending' ? 'true' : 'false',
        observationCurrent: ['partial','partial-same','partial-new','wrong-current-marker'].includes(html)?'false':html==='missing-marker'?undefined:'true' } } };
  }
}
function withdrawn() { return classes.has('not-current') || classes.has('expired-status'); }
function assertFreshness(phase, message) {
  const offline = !context.navigator.onLine;
  const age = now-Date.parse(document.body.dataset.generatedAt);
  const current = phase === 'refreshing' && age >= -5000 && age < Number(input.budget)*1000 &&
    document.body.dataset.refreshPending !== 'true';
  const red = document.body.dataset.health === 'red';
  const progress = phase === 'refreshing' && !current && !offline;
  assert.equal(badge.className, red ? 'state fail' : offline ? 'state neutral' : current ? 'state ok' : progress ? 'state warn' : 'state checking', message);
  assert.equal(classes.has('not-current'), offline, message);
  assert.equal(withdrawn(), phase === 'expired', message);
  assert.equal(classes.has('checking-status'), !offline && !current, message);
}
function schedule(fn, delay) { const id = ++sequence; timers.set(id, {fn, delay, due: now + delay, age:fn.name==='heartbeatTick'}); return id; }
function interval(fn, delay) { const id = schedule(fn, delay); timers.get(id).interval = true; return id; }
const context = {
  document, Date: Clock, DOMParser: Parser, AbortController, URL,
  performance: {now: () => Math.max(0, now-stamp)},
  navigator: { onLine: input.wake !== 'initial-offline' },
  location: { href: 'http://fixture.invalid/', origin: 'http://fixture.invalid' },
  window: { scrollY: 42, scrollTo() {}, addEventListener: (name, fn) => {listeners[name] = fn;} },
  setInterval: interval, setTimeout: schedule,
  clearInterval: id => timers.delete(id), clearTimeout: id => timers.delete(id),
  fetch: (_url, options) => new Promise((resolve, reject) => {
    const read = {reject, options, started: now, aborted: false, resolve(response) {
      const headers = response.headers;
      resolve({status: response.ok ? 200 : 503, ...response, headers: {get(name) {
        return name === 'X-Sentinel-Server-Time' ? String(now) : headers.get(name);
      }}});
    }};
    reads.push(read);
    options.signal.addEventListener('abort', () => {
      read.aborted = true;
      if (!(input.case && input.case.ignoreAbort)) reject(new Error('timeout'));
    });
  }),
};
function fireDelay(delay) {
  const entries = [...timers.entries()];
  const entry = (delay===1000 ? entries.find(([,timer])=>timer.age) : null) ||
    (delay === 15000 ? entries.reverse() : entries).find(([, timer]) => timer.delay === delay);
  assert(entry, 'expected bounded timer');
  if (!entry[1].interval) { timers.delete(entry[0]); }
  entry[1].fn();
}
async function settled() { await new Promise(resolve=>setImmediate(resolve)); }
function failRead(read) {
  if (input.failure === 'timeout') { fireDelay(15000); return; }
  read.resolve({ok: input.failure !== 'busy', status: input.failure === 'busy' ? 503 : 200,
    headers: {get: () => input.failure === 'cached' ? 'LAST_KNOWN' : 'CURRENT'},
    text: async () => input.failure});
}
(async () => {
  const sourceHash = crypto.createHash('sha256').update(input.script).digest('hex');
  vm.runInNewContext(input.script, context, {
    filename: 'sentinel-panel-refresh://' + sourceHash
  });
  if (input.wake === 'in-transit-expiry') {
    const original = document.body.dataset.generatedAt;
    now += 30000; fireDelay(30000);
    for (const delay of [250,5000]) {
      now += 10;
      reads.at(-1).resolve({ok:true, headers:{get:()=> 'CURRENT'}, text:async()=> 'in-transit'});
      await settled();
      assertFreshness('refreshing', 'the prior current proof survives a response that expires en route');
      assert.equal(document.body.dataset.generatedAt,original);
      assert.deepEqual(writes,[]);
      now += delay; fireDelay(delay);
    }
    assert.equal(reads.length,3,'only the first in-transit expiry earns a prompt retry');
    reads[2].resolve({ok:true,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
    await settled();
    assert.deepEqual(writes,['fresh']);
    process.stdout.write('PASS\n'); return;
  }
  if (input.wake === 'retain-warning') {
    now += 30000; fireDelay(30000);
    reads[0].resolve({ok:true,headers:{get:()=> 'PARTIAL'},text:async()=> 'partial'});
    await settled();
    assert.deepEqual(writes,['partial']);
    assert.equal(badge.className,initialHealth==='red'?'state fail':'state warn');
    assert.equal(document.body.dataset.lastWarning, initialHealth);
    assert(badge.textContent.includes(input.generated.replace('+00:00','.000Z')),
      'a less complete projection must show when the prior warning was verified');
    assert.match(badge.textContent,/checking for an update/);
    const retryPoll=[...timers.values()].find(timer=>!timer.age);
    now += retryPoll.delay; fireDelay(retryPoll.delay);
    reads[1].resolve({ok:true,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
    await settled();
    assert.deepEqual(writes,['partial','fresh']);
    assert.equal(badge.className,'state ok','new server proof can clear the local warning');
    assert.equal(document.body.dataset.lastWarning, undefined);
    process.stdout.write('PASS\n');return;
  }
  if (input.wake === 'deadline-recovery' || input.wake === 'server-clock') {
    now += 30000; fireDelay(30000);
    assert.equal(reads.length,1);
    assert(reads[0].options.headers['X-Sentinel-Panel-Fragment'],'normal reads negotiate the compact response');
    if (input.wake === 'deadline-recovery') {
      let completeBody;
      if (input.case.phase==='body') {
        reads[0].resolve({ok:true,headers:{get:()=> 'CURRENT'},text:()=>new Promise(resolve=>{completeBody=resolve;})});
        await settled();
      }
      now += 15000; fireDelay(15000); await settled();
      assert(reads[0].aborted);
      assert([...timers.values()].some(timer=>timer.delay===5000),
        'the refresh slot must be released even if the canceled operation stays pending');
      now += 5000; fireDelay(5000);
      reads[1].resolve({ok:true,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
      await settled();
      if (completeBody) completeBody('late');
      else reads[0].resolve({ok:true,headers:{get:()=> 'CURRENT'},text:async()=> 'late'});
    } else {
      reads[0].resolve({ok:true,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
    }
    await settled();
    assert.deepEqual(writes,['fresh'],'only the valid current request may update the dashboard');
    process.stdout.write('PASS\n'); return;
  }
  if (['partial','wrong-current-marker','wrong-partial-marker','missing-marker'].includes(input.failure)) {
    now += 30000; fireDelay(30000);
    const status = ['partial','wrong-partial-marker'].includes(input.failure) ? 'PARTIAL' : 'CURRENT';
    reads[0].resolve({ok:true,status:200,headers:{get:()=>status},text:async()=>input.failure});
    await settled();
    if (input.failure==='partial') {
      assert.deepEqual(writes,['partial'],'a fresh partial document is successful transport');
      assert.equal(timers.size,2,'partial refresh retains one age timer and one refresh timer');
    } else {
      assert.equal(writes.length,0,'header/body currentness mismatch installed authority');
    }
    process.stdout.write('PASS\n'); return;
  }
  if (input.wake.startsWith('partial-short-')) {
    const budget = Number(input.budget) * 1000;
    const early = Math.max(1, Math.floor(budget / 2));
    const original = document.body.dataset.generatedAt;
    async function advanceTo(target) {
      assert(target >= now);
      for (let guard=0;guard<100;guard++) {
        const entry=[...timers.entries()].filter(([,t])=>t.due<=target)
          .sort((a,b)=>a[1].due-b[1].due || a[0]-b[0])[0];
        if (!entry) { now=target; await settled(); return; }
        now=entry[1].due;
        if (entry[1].interval) entry[1].due += entry[1].delay;
        else timers.delete(entry[0]);
        entry[1].fn(); await settled();
      }
      throw new Error('partial refresh timer loop is unbounded');
    }
    function reply(index, html) {
      reads[index].resolve({ok:true,status:200,headers:{get:()=> 'PARTIAL'},text:async()=>html});
    }
    if (input.wake === 'partial-short-empty') {
      await advanceTo(stamp+budget);
      assert.equal(reads.length,0,'a partial document without current regions keeps the ordinary floor');
      assert(withdrawn(),'an unowned expired partial cannot retain current styling');
      await advanceTo(stamp+5000);
      assert.equal(reads.length,1,'ordinary read remains due at five seconds');
    } else if (input.wake === 'partial-short-pending') {
      assert.equal(reads.length,1,'refresh-pending starts its owned foreground read immediately');
      assert([...timers.values()].some(timer=>timer.due===stamp+5000),
        'refresh-pending retains the ordinary cadence instead of an early timer');
      await advanceTo(stamp+5000);
      assert.equal(reads.length,1,'refresh-pending does not launch an early or overlapping read');
      assert.equal(document.body.dataset.generatedAt,original,'pending transport cannot renew the receipt');
    } else if (input.wake === 'partial-short-hidden') {
      await advanceTo(stamp+100);
      document.visibilityState='hidden'; listeners.visibilitychange();
      await advanceTo(stamp+early);
      assert.equal(reads.length,0,'hidden partial cannot start an early read');
      await advanceTo(stamp+budget-100);
      document.visibilityState='visible'; listeners.visibilitychange();
      assert.equal(reads.length,1,'foreground return starts one owned read');
      await advanceTo(stamp+budget);
      assert.equal(reads.length,1,'expiry cannot overlap the foreground read');
      assert(!withdrawn(),'owned read uses bounded last-known styling');
      await advanceTo(stamp+budget+20);
      reply(0,'partial-new'); await settled();
      assert.deepEqual(writes,['partial-new'],'fresh partial can restore current regions');
      assert.equal(timers.size,2,'hidden return retains one age and one refresh timer');
    } else {
      await advanceTo(stamp+early);
      assert.equal(reads.length,1,'a current region in PARTIAL requires an early read');
      assert.equal(reads[0].started,stamp+early);
      assert.equal(document.body.dataset.generatedAt,original,'early read cannot renew the receipt');
      await advanceTo(stamp+early+20);
      reply(0,'partial-same'); await settled();
      assert.deepEqual(writes,['partial-same'],'same-boundary PARTIAL is accepted as partial');
      assert.equal(Date.parse(document.body.dataset.generatedAt),Date.parse(original),
        'same boundary keeps its original proof');
      await advanceTo(stamp+budget);
      assert.equal(reads.length,2,'one expiry follow-up checks the next partial receipt');
      assert.equal(reads[1].started,stamp+budget-20,'follow-up charges time spent delivering the same proof');
      assert(!withdrawn(),'owned expiry refresh is bounded last-known');
      await advanceTo(stamp+budget+20);
      reply(1,'partial-new'); await settled();
      assert.deepEqual(writes,['partial-same','partial-new']);
      assert(currentRegions && !withdrawn(),
        'new partial keeps independently current regions while its receipt lives');
      const nextBoundary=Date.parse(document.body.dataset.generatedAt)+budget-(now-reads[1].started);
      await advanceTo(nextBoundary-1);
      assert(!withdrawn(),'the new region retains only its own finite proof');
      await advanceTo(nextBoundary);
      assert(withdrawn(),'expired regions cannot borrow later ordinary polling');
      assert.equal(reads.length,2,'recurring short partials cannot bypass the five-second floor');
      await advanceTo(stamp+budget+20+5000);
      assert.equal(reads.length,3,'ordinary refresh eventually rechecks after bounded follow-up');
      assert(reads.every((read,index)=>index===0 || read.started>reads[index-1].started),
        'partial refresh requests remain serialized');
    }
    process.stdout.write('PASS\n'); return;
  }
  if (input.wake.startsWith('transport-')) {
    const config = input.case || {};
    const budget = Number(input.budget) * 1000;
    const poll = Number(input.budget)<45 ? Math.min(30000,Math.max(5000,Math.floor(Number(input.budget)/2)*1000)) : 30000;
    const original = document.body.dataset.generatedAt;
    const observations = [];
    let planned = 0;
    let finished = false;
    function fresh(read) {
      read.resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
    }
    function remember() {
      observations.push({at:now,state:badge.className,generated:Date.parse(document.body.dataset.generatedAt), withdrawn:withdrawn(), refreshing:classes.has('checking-status')});
      if (!writes.length || config.latencyMs === undefined) return;
      assert.deepEqual(writes,['fresh']);
      assert.equal(timers.size,2,'fresh update retains exactly one age/refresh timer');
      installed.push(now);
      if (installed.length >= (config.cycles || 1)) { finished=true; return; }
      document.body.dataset.generatedAt = new Date(now).toISOString();
      badge.className='state ok';badge.textContent='current';
      classes.clear();writes.length=0;
    }
    function planReplies() {
      if (config.latencyMs === undefined) return;
      while (planned < reads.length) {
        const read=reads[planned++];
        schedule(()=>{if (!read.aborted || config.ignoreAbort) fresh(read);},config.latencyMs);
      }
    }
    async function advanceTo(target) {
      assert(target >= now);
      for (let guard=0;guard<5000;guard++) {
        if (finished) return;
        planReplies();
        const entry=[...timers.entries()].filter(([,t])=>t.due<=target)
          .sort((a,b)=>a[1].due-b[1].due || a[0]-b[0])[0];
        if (!entry) {now=target;await settled();remember();return;}
        now=entry[1].due;
        if (entry[1].interval) entry[1].due += entry[1].delay;
        else timers.delete(entry[0]);
        entry[1].fn();await settled();remember();
      }
      throw new Error('actual due-time scheduler is unbounded');
    }
    function lastKnown() {
      assertFreshness('refreshing','owned refresh keeps expired proof explicitly last known');
      assert(classes.has('checking-status'),'expired proof values require last-known styling');
      assert(!withdrawn(),'bounded refresh is not an operational failure');
      assert.equal(preparation.textContent,'Last known preparation stage · refresh required');
      assert.equal(planReadiness.textContent,'Plan readiness not current · refreshing status');
      assert.equal(document.body.dataset.generatedAt,original,'transport cannot renew proof clocks');
    }
    function hide(visibility=true) {
      listeners.pagehide();
      if (visibility) {document.visibilityState='hidden';listeners.visibilitychange();}
    }
    function show(visibility=true) {
      if (visibility) {document.visibilityState='visible';listeners.visibilitychange();}
      if (config.event!=='pageshow' && listeners.focus) listeners.focus();
      if (config.event!=='focus') listeners.pageshow({persisted:false});
    }
    if (input.wake === 'transport-matrix') {
      const cycles=config.cycles || 1;
      if (config.latencyMs < Math.min(15000,budget)) {
        await advanceTo(stamp+cycles*(poll+config.latencyMs+2000));
        assert.equal(installed.length,cycles,'bounded healthy responses replace the document');
        assert.equal(reads.length,cycles);
        const expectedFirst = budget <= poll ? Math.max(1,Math.floor(budget/2)) : poll;
        assert.equal(reads[0].started,stamp+expectedFirst,'short current proof must start its read before expiry');
        assert(reads.every((r,i)=>!i || r.started-reads[i-1].started>=5000),'ordinary polling keeps its five-second floor');
        assert(observations.every(o=>!o.withdrawn),'healthy in-flight refresh cannot flash red');
        if (config.requireAmber) {
          assert(observations.some(o=>o.refreshing && !o.withdrawn),'expired healthy transport must withdraw green');
          assert(observations.some(o=>o.state === 'state warn' && !o.withdrawn),'bounded refresh progress is amber');
        }
        for (const view of observations) {
          const firstExpiredTick=view.generated+budget;
          if (view.at>=firstExpiredTick && !installed.includes(view.at)) {
            assert.notEqual(view.state,'state ok','the original proof boundary cannot retain green');
          }
        }
      } else {
        await advanceTo(stamp+poll+16001);
        assert.equal(installed.length,0,'a response exceeding delivery lifetime must not install');
        assertFreshness('expired','exhausted transport must mark the observation as dated');
      }
    } else if (input.wake === 'transport-unowned-focus') {
      await advanceTo(stamp+2000);
      assertFreshness('expired','unowned expired proof withdraws at its age tick');
      assert.equal(reads.length,0,'proof expiry cannot advance the ordinary read for a partial observation');
      listeners.focus();listeners.focus();
      assert.equal(reads.length,0,'unowned focus cannot buy a resume or bring the ordinary read forward');
      assertFreshness('expired');
      assert.equal(document.body.dataset.generatedAt,original);
      await advanceTo(stamp+poll);
      assert.equal(reads.length,1,'ordinary read keeps its original due time');
    } else if (input.wake === 'transport-expired-initial') {
      assert.equal(reads.length,0,'an expired initial proof waits for ordinary polling');
      listeners.pageshow({persisted:false});
      assert.equal(reads.length,1,'expired initial pageshow starts one bounded recovery');
      lastKnown();
      listeners.focus();listeners.pageshow({persisted:false});
      assert.equal(reads.length,1);
      await advanceTo(now+15001);
      assertFreshness('expired');
    } else {
      await advanceTo(stamp+poll);
      assert.equal(reads.length,1);
      const start=reads[0].started;
      if (input.wake === 'transport-deadline' || input.wake === 'transport-focus') {
        await advanceTo(stamp+10000);lastKnown();
        if (input.wake === 'transport-focus') {
          listeners.focus();listeners.pageshow({persisted:false});
          lastKnown();
        } else {
          for (const [id,timer] of timers) if (timer.interval || timer.age) timers.delete(id);
          // The first transport fails, and the retry owns a later request
          // deadline. The original episode deadline must still withdraw proof.
          reads[0].reject(new Error('connection interrupted'));
          await settled();
        }
        await advanceTo(start+14999);lastKnown();
        await advanceTo(start+15001);
        assertFreshness('expired','the original ordinary transport deadline is absolute');
      } else if (input.wake === 'transport-retry' || input.wake === 'transport-body') {
        await advanceTo(start+(input.wake==='transport-body'?6000:2000));
        if (input.wake==='transport-body') {
          reads[0].resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},text:async()=>{throw new Error('body interrupted');}});
        } else reads[0].resolve({ok:false,status:503,headers:{get:()=> 'LAST_KNOWN'}});
        await settled();
        await advanceTo(start+14999);lastKnown();
        assert.equal(reads.length,2,'one backoff read remains inside the original episode');
        await advanceTo(start+15001);
        assertFreshness('expired','transport retries cannot renew their first deadline');
      } else if (input.wake === 'transport-suspend' || input.wake === 'transport-suspend-retry') {
        const originalStarted=reads[0].started;
        const originalProof=document.body.dataset.generatedAt;
        let completeBody,retiredRetry;
        if (config.oldOutcome==='body') {
          reads[0].resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},
            text:()=>new Promise(resolve=>{completeBody=resolve;})});
          await settled();
          assert.equal(typeof completeBody,'function','the retired body is pending before suspension');
        } else if (input.wake==='transport-suspend-retry') {
          reads[0].resolve({ok:false,status:503,headers:{get:()=> 'LAST_KNOWN'}});
          await settled();
          const scheduled=[...timers].filter(([,timer])=>timer.delay===5000);
          assert.equal(scheduled.length,1,'the pre-suspension failure owns one scheduled retry');
          retiredRetry=scheduled[0];
        }
        await advanceTo(start+1000);
        if (config.trigger==='offline') {
          context.navigator.onLine=false;listeners.offline();
        } else if (config.trigger==='pagehide') {
          listeners.pagehide();
        } else {
          document.visibilityState='hidden';listeners.visibilitychange();
        }
        if (retiredRetry) {
          assert(!timers.has(retiredRetry[0]),'suspension must cancel its scheduled retry synchronously');
        } else {
          assert(reads[0].aborted,'suspension must abort the old request synchronously');
        }
        now=start+1100; // Do not drain old microtasks before a replacement is acquired.
        if (config.trigger==='offline') {
          context.navigator.onLine=true;listeners.online();
        } else if (config.trigger==='pagehide') {
          listeners.pageshow({persisted:true});
        } else {
          document.visibilityState='visible';listeners.visibilitychange();
        }
        const returned=now;
        assert.equal(reads.length,2,'foreground return starts one new request immediately');
        assert.equal(reads[1].started,returned,'new request owns the return instant');
        listeners.focus();listeners.pageshow({persisted:true});
        assert.equal(reads.length,2,'duplicate lifecycle events share the new request');
        if (retiredRetry) { retiredRetry[1].fn(); }
        if (completeBody) { completeBody('late'); }
        else if (!retiredRetry) {
          if (config.oldOutcome==='failure') { reads[0].reject(new Error('late network failure')); }
          else { fresh(reads[0]); }
        }
        await settled();
        listeners.focus();listeners.pageshow({persisted:true});
        assert.equal(reads.length,2,'retired completion cannot release the replacement slot');
        assert.deepEqual(writes,[],'retired response cannot install a document');
        assert(![...timers.values()].some(timer=>timer.delay===5000),
          'retired completion cannot schedule a retry');
        assert.equal(document.body.dataset.generatedAt,originalProof,
          'suspension and replacement cannot renew original evidence');
        assert(!reads[1].aborted,'retired completion cannot cancel its replacement');
        if (config.newOutcome==='stalled') {
          await advanceTo(returned+14999);
          assertFreshness('refreshing','duplicate wakes keep the original foreground budget');
          listeners.focus();listeners.pageshow({persisted:true});
          assert.equal(reads.length,2);
          await advanceTo(returned+15001);
          assertFreshness('expired','repeated wakes cannot extend the first return deadline');
          assert(reads[1].aborted,'the current request has its own finite deadline');
        } else if (config.newOutcome==='failure') {
          await advanceTo(returned+1000);
          reads[1].resolve({ok:false,status:503,headers:{get:()=> 'LAST_KNOWN'}});
          await settled();
          const retry=[...timers.values()].filter(timer=>timer.delay===5000);
          assert.equal(retry.length,1,'new request failure keeps one five-second backoff');
          await advanceTo(returned+5999);
          assert.equal(reads.length,2,'new failure must not retry early');
          await advanceTo(returned+6000);
          assert.equal(reads.length,3,'new failure retries after five seconds');
          fresh(reads[2]);await settled();
          assert.deepEqual(writes,['fresh']);
        } else {
          await advanceTo(returned+1000);
          fresh(reads[1]);await settled();
          assert.deepEqual(writes,['fresh'],'only the new request may install');
          assert.equal(reads[0].started,originalStarted);
        }
      } else if (input.wake === 'transport-hidden') {
        await advanceTo(start+1000);hide(config.visibility!==false);
        if (config.kind==='busy') {
          await advanceTo(start+6000);
          reads[0].resolve({ok:false,status:503,headers:{get:()=> 'LAST_KNOWN'}});
          await settled();
        }
        const returned=start+(config.order==='before-timeout'?14000:20000);
        await advanceTo(returned);
        show(config.visibility!==false);lastKnown();
        const resumeViews=observations.length;
        const resumeEnd=returned+15000;
        await advanceTo(resumeEnd-1);lastKnown();
        assert(observations.slice(resumeViews).every(view=>!view.withdrawn),
          'owned refresh keeps expired proof last known throughout its first resume');
        show(config.visibility!==false);
        await advanceTo(resumeEnd+1);
        assertFreshness('expired','foreground events cannot renew the first resume deadline');
        show(config.visibility!==false);
        assertFreshness('expired','exhausted resume cannot revive last-known amber');
        if (reads.at(-1).aborted || now-reads.at(-1).started>=budget) {
          if (!reads.at(-1).aborted) await advanceTo(reads.at(-1).started+15000);
          await advanceTo(now+5000);
        }
        fresh(reads.at(-1));await settled();
        assert.deepEqual(writes,['fresh'],'a later genuinely fresh server answer can restore the view');
      } else if (input.wake === 'transport-negative') {
        await advanceTo(start+1000);
        if (config.kind==='offline') {context.navigator.onLine=false;listeners.offline();}
        else if (config.kind==='clock') {now=stamp-6000;fireDelay(1000);}
        else {
          const value=config.kind==='future'?'future':'incomplete';
          reads[0].resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},text:async()=>value});
          await settled();
        }
        assertFreshness('expired');
        assert(withdrawn());
        hide();document.visibilityState='visible';show();
        assertFreshness('expired','foreground resume cannot soften a hard negative');
        assert(withdrawn(),'hard-negative last-known styling cannot be cleared by resume');
      } else throw new Error('unrecognized transport case');
    }
    process.stdout.write('PASS\n');return;
  }
  if (input.wake.startsWith('hidden-')) {
    const original = document.body.dataset.generatedAt;
    if (input.wake === 'hidden-timer') {
      document.visibilityState = 'hidden'; listeners.visibilitychange();
      now = stamp + 30000; fireDelay(30000); await settled();
      assert.equal(reads.length, 0, 'hidden timer cannot start a refresh');
    } else if (input.wake === 'hidden-response') {
      now = stamp + 30000; fireDelay(30000); await settled();
      assert.equal(reads.length, 1);
      document.visibilityState = 'hidden'; listeners.visibilitychange();
      now = stamp + 30100;
      reads[0].resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
      await settled();
      assert.equal(writes.length, 0, 'response completed while hidden cannot replace the lifecycle');
      assert.equal(reads.length, 1);
    } else if (input.wake === 'hidden-initial-due') {
      now = stamp + 30000; fireDelay(30000); fireDelay(1000); await settled();
      assert.equal(reads.length, 0, 'initially hidden ordinary read is deferred');
      assert.equal(badge.className, 'state ok');
    } else {
      now = stamp + (input.wake === 'hidden-initial-fresh' ? 1000 : 120000);
      fireDelay(1000); await settled();
      assert.equal(reads.length, 0, 'hidden age checks cannot start traffic');
      if (input.wake !== 'hidden-initial-known-failure') {
        assert.equal(withdrawn(), false, 'hidden expiry waits for bounded foreground resume');
      }
    }
    const previousReads = reads.length;
    document.visibilityState = 'visible'; listeners.visibilitychange();
    if (input.wake === 'hidden-initial-fresh') {
      assert.equal(reads.length, 0, 'fresh first-visible document needs no extra read');
      assert.equal(badge.className, 'state ok');
      process.stdout.write('PASS\n'); return;
    }
    assert.equal(reads.length, previousReads + 1, 'foreground starts exactly one current read');
    const expected = ['hidden-initial-due', 'hidden-timer', 'hidden-response'].includes(input.wake) ? 'state ok' :
      initialHealth === 'red' ? 'state fail' : 'state warn';
    assert.equal(badge.className, expected,
      'foreground resume separates device freshness from server health');
    assert.equal(document.body.dataset.generatedAt, original, 'foreground resume cannot renew original clocks');
    listeners.pageshow({persisted:true});
    assert.equal(reads.length, previousReads + 1, 'foreground wakeups cannot overlap the pending read');
    if (input.wake === 'hidden-initial-expired') {
      now += 14999;
      document.visibilityState = 'hidden'; listeners.visibilitychange();
      document.visibilityState = 'visible'; listeners.visibilitychange();
      listeners.pageshow({persisted:true}); fireDelay(1000);
      assertFreshness('refreshing');
      now += 2; fireDelay(1000);
      assertFreshness('expired', 'first-visible resume keeps its original 15-second deadline');
      assert(reads[previousReads].aborted,'second suspension retires the first foreground request');
      assert.equal(reads.length, previousReads + 2,
        'second foreground return owns one replacement without renewing the episode');
      fireDelay(15000); await settled();
      now += 5000; fireDelay(5000);
    }
    reads.at(-1).resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
    await settled();
    assert.deepEqual(writes, ['fresh']);
    assert.equal(timers.size, 2, 'successful foreground update retains only age/refresh timers');
    process.stdout.write('PASS\n'); return;
  }
  if (input.wake === 'proof-expiry') {
    assert.equal(badge.className,'state ok');
    const original=document.body.dataset.generatedAt;
    now=stamp+(Math.floor(Number(input.budget))+1)*1000;
    fireDelay(1000);
    assertFreshness('expired','original proof expiry withdraws green');
    assert.equal(planReadiness.textContent,'Plan readiness not current · refreshing status');
    assert.equal(document.body.dataset.generatedAt,original,'proof expiry cannot renew the observation');
    assert.equal(reads.length,1);
    listeners.pageshow({persisted:true});
    assert.equal(reads.length,1,'expired proof cannot start competing reads');
    now=stamp;fireDelay(1000);
    assertFreshness('expired','clock rollback cannot restore the historical exception');
    process.stdout.write('PASS\n');return;
  }
  if (input.wake.startsWith('resume-')) {
    async function advance(ms) {
      now += ms;
      for (let guard = 0; guard < 50; guard++) {
        const entry = [...timers.entries()].filter(([, t]) => t.due <= now)
          .sort((a, b) => a[1].due - b[1].due)[0];
        if (!entry) return;
        if (entry[1].interval) entry[1].due = now + entry[1].delay;
        else timers.delete(entry[0]);
        entry[1].fn(); await settled();
      }
      throw new Error('timer loop is unbounded');
    }
    const original = document.body.dataset.generatedAt;
    if (input.wake !== 'resume-initial-pending') {
      document.visibilityState = 'hidden'; listeners.visibilitychange();
      now = stamp + 120000;
      // iOS can deliver an overdue age timer before the visible/pageshow event.
      fireDelay(1000);
      assert.equal(reads.length, 0, 'hidden age checks must not create refresh traffic');
      document.visibilityState = 'visible'; listeners.visibilitychange();
      listeners.pageshow({persisted: true});
    }
    assert.equal(reads.length, 1, 'one network read on app return');
    if (input.wake === 'resume-known-failure') {
      assertFreshness('refreshing', 'server failure does not invalidate browser freshness');
      process.stdout.write('PASS\n'); return;
    }
    assertFreshness('refreshing', 'resume withdraws green without inventing red');
    assert.equal(preparation.textContent, 'Last known preparation stage · refresh required',
      'background return must withdraw live preparation copy');
    assert.equal(planReadiness.textContent, 'Plan readiness not current · refreshing status');
    assert(classes.has('checking-status'), 'saved financial values need last-known styling');
    assert.equal(document.body.dataset.generatedAt, original, 'resume cannot renew evidence clocks');
    if (input.wake === 'resume-offline') {
      context.navigator.onLine = false; listeners.offline();
      assertFreshness('expired', 'offline immediately fails');
      process.stdout.write('PASS\n'); return;
    }
    if (input.wake === 'resume-clock') {
      now -= 10000; fireDelay(1000);
      assertFreshness('expired', 'clock rollback cannot extend resume');
      process.stdout.write('PASS\n'); return;
    }
    if (input.wake === 'resume-malformed') {
      reads[0].resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},text:async()=> 'incomplete'});
      await settled();
      assertFreshness('expired', 'invalid server evidence fails immediately');
      process.stdout.write('PASS\n'); return;
    }
    if (input.wake === 'resume-expiry') {
      // Busy at 10 seconds. Repeated lifecycle events may not buy another budget.
      await advance(10000);
      reads[0].resolve({ok:false,status:503,headers:{get:()=> 'LAST_KNOWN'}});
      await settled();
      document.visibilityState='hidden'; listeners.visibilitychange();
      document.visibilityState='visible'; listeners.visibilitychange();
      listeners.pageshow({persisted:true});
      assertFreshness('refreshing');
      await advance(4999);
      assertFreshness('refreshing');
      await advance(2);
      assertFreshness('expired','the original 15-second foreground deadline must fail red');
      assert(classes.has('expired-status') && !classes.has('not-current'));
      assert.equal(document.body.dataset.generatedAt,original);
      now -= 1000; fireDelay(1000);
      assertFreshness('expired','expired resume remains red until a server answer');
      now += 1000;
    }
    const pending=reads.at(-1);
    pending.resolve({ok:true,status:200,headers:{get:()=> 'CURRENT'},text:async()=> 'fresh'});
    await settled();
    assert.deepEqual(writes,['fresh'],'fresh server document updates last-known view');
    assert.equal(expandedDetail.open,true);
    assert.equal(focusRestored,false,'focus is retained without re-focusing');
    assert.equal(timers.size,2,'successful update cancels foreground deadline and retains age/refresh timers');
    process.stdout.write('PASS\n'); return;
  }
  if (input.wake === 'known-failure') {
    now += 30000; fireDelay(30000); await settled();
    failRead(reads[0]); await settled();
    assertFreshness('refreshing','server negative verdict cannot seed a browser transport failure');
    process.stdout.write('PASS\n'); return;
  }
  if (input.wake === 'early-timer') {
    now += 29999;
    fireDelay(30000);
    assert.equal(reads.length, 0, 'an early timer keeps the original due time');
    now += 1;
    fireDelay(1);
    assert.equal(reads.length, 1, 'early timer must rearm the refresh');
    process.stdout.write('PASS\n'); return;
  }
  if (input.wake.startsWith('ordinary-')) {
    const cycles = input.wake === 'ordinary-healthy' ? 3 : 1;
    for (let cycle = 0; cycle < cycles; cycle++) {
      const original = Date.parse(document.body.dataset.generatedAt);
      const first = reads.length;
      now = original + 30000;
      fireDelay(30000);
      await settled();
      assert.equal(reads.length, first + 1, 'ordinary refresh starts one read');
      assert.equal(badge.className, 'state ok', 'unexpired document stays current');
      assert.equal(Date.parse(document.body.dataset.generatedAt), original,
        'a request must not renew the original document timestamp');
      assert.equal(writes.length, 0);
      if (input.wake === 'ordinary-failure') {
        failRead(reads[first]);
        await settled();
        const expected = ['busy','cached','timeout'].includes(input.failure) ? 'refreshing' : 'expired';
        assertFreshness(expected, 'refresh preserves only bounded transport delays');
        assert(heartbeat.textContent.includes('last known'));
        assert.equal(writes.length, 0);
        now = original + 31000; fireDelay(1000);
        assertFreshness(expected, 'unexpired age cannot clear a known failure or delay');
        listeners.pageshow({persisted: true});
        assert.equal(reads.length, first + 1, 'retry backoff prevents overlapping reads');
        fireDelay(5000);
        assert.equal(reads.length, first + 2);
      } else if (input.wake === 'ordinary-slow') {
        now = original + 44000; fireDelay(1000);
        assert.equal(badge.className, 'state ok', 'slow read retains only unexpired proof');
        assert(heartbeat.textContent.includes('UPDATED 44s'));
        assert.equal(reads.length, first + 1);
      } else if (input.wake === 'ordinary-expiry') {
        now = original + Number(input.budget) * 1000 + 1; fireDelay(1000);
        assertFreshness('expired', 'original expiry withdraws current');
        assert.equal(preparation.textContent, 'Last known preparation stage · refresh required',
          'original expiry must withdraw live preparation copy');
        assert.equal(planReadiness.textContent, 'Plan readiness not current · refreshing status');
        assert.equal(reads.length, first + 1, 'expiry cannot overlap the pending read');
        now = original + 32000; fireDelay(1000);
        assertFreshness('expired', 'clock rollback cannot restore green');
      }
      const pending = reads.at(-1);
      pending.resolve({ok: true, headers: {get: () => 'CURRENT'}, text: async () => 'fresh'});
      await settled();
      assert.deepEqual(writes, ['fresh']);
      assert.equal(timers.size, 2, 'update retains one age timer and one refresh timer');
      if (cycle + 1 < cycles) {
        // Install the next server document and execute its actual controller.
        document.body.dataset.generatedAt = new Date(now).toISOString();
        badge.className = 'state ok'; badge.textContent = 'current';
        writes.length = 0;
      }
    }
    process.stdout.write('PASS\n');
    return;
  }
  if (input.wake === 'fresh-age') {
    listeners.pageshow({persisted: false});
    assert.equal(reads.length, 0);
    assert.equal(badge.className, 'state ok');
    now += 1000; fireDelay(1000);
    assert(heartbeat.textContent.includes('UPDATED 1s'));
    now += Number(input.budget) * 1000; fireDelay(1000);
    assertFreshness('expired');
    assert.equal(preparation.textContent, 'Last known preparation stage · refresh required',
      'original evidence must withdraw live preparation copy');
    now = stamp + 1000; fireDelay(1000);
    assertFreshness('expired', 'a local clock cannot restore green');
  } else if (input.wake === 'invalid-date') {
    listeners.pageshow({persisted: false});
    assertFreshness('expired');
    assert.equal(reads.length, 1);
  } else if (['visibility', 'initial-hidden'].includes(input.wake)) {
    if (input.wake === 'initial-hidden') {
      listeners.visibilitychange();
      document.visibilityState = 'visible'; listeners.visibilitychange();
      assert.equal(reads.length, 0, 'first visible state must not invent an absence');
      document.visibilityState = 'prerender'; listeners.visibilitychange();
    }
    document.visibilityState = 'hidden'; listeners.visibilitychange();
    document.visibilityState = 'hidden'; listeners.visibilitychange();
    document.visibilityState = 'visible'; listeners.visibilitychange();
    assert.equal(reads.length, 1);
    assertFreshness('refreshing');
  } else if (['offline', 'initial-offline'].includes(input.wake)) {
    if (input.wake === 'offline') {
      context.navigator.onLine = false; listeners.offline();
    }
    assert.equal(reads.length, 0, 'offline cannot start a network read');
    assertFreshness('expired');
    assert.equal(preparation.textContent, 'Last known preparation stage · refresh required',
      'offline must withdraw live preparation copy');
    listeners.pageshow({persisted: true});
    assert.equal(reads.length, 0);
    context.navigator.onLine = true; listeners.online();
    assert.equal(reads.length, 1);
  } else if (input.wake === 'online') {
    listeners.online(); assert.equal(reads.length, 0, 'no outage, no recovery read');
  } else if (input.wake === 'initial-pending') {
    assert.equal(reads.length, 1);
    assertFreshness('refreshing');
  }
  fireDelay(30000);
  now += 1000;
  listeners.pageshow({persisted: true});
  listeners.pageshow({persisted: true});
  assert.equal(reads.length, 1, 'overlapping wakeups must not start another refresh');
  assert.equal(writes.length, 0);
  const alreadyFailed=['fresh-age','invalid-date','offline','initial-offline'].includes(input.wake);
  assertFreshness(alreadyFailed ? 'expired' : 'refreshing');
  if (input.failure === 'timeout') {
    fireDelay(15000);
  } else {
    const ok = input.failure !== 'busy';
    const header = input.failure === 'cached' ? 'LAST_KNOWN' : 'CURRENT';
    reads[0].resolve({ok, headers: {get: () => header},
      text: async () => ['stale', 'incomplete', 'pending', 'future', 'invalid-date',
        'invalid-budget', 'zero-budget', 'infinite-budget', 'oversized-budget'].includes(input.failure)
        ? input.failure : 'ignored'});
  }
  await settled();
  assert.equal(writes.length, 0, 'a failed or non-current read must keep the visible dashboard');
  assert(heartbeat.textContent.includes('last known'));
  listeners.pageshow({persisted: true});
  assert.equal(reads.length, 1, 'retry backoff must survive overlapping wakeups');
  fireDelay(5000);
  assert.equal(reads.length, 2);
  reads[1].resolve({ok: true, headers: {get: () => 'CURRENT'}, text: async () => 'fresh'});
  await settled();
  assert.deepEqual(writes, ['fresh']);
  assert.equal(expandedDetail.open, true, 'expanded holdings survive page replacement');
  assert.equal(focusRestored, false, 'keyboard focus survives without forcing focus');
  assert.equal(timers.size, 2, 'update retains exactly one age timer and one refresh timer');
  process.stdout.write('PASS\n');
})().catch(error => { console.error(error.message); process.exitCode = 1; });
