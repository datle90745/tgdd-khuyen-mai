import assert from 'node:assert/strict';
import {checkScanner, checkWeeklySales, latestAgeMs, marketHealth} from '../cloudflare-watchdog.mjs';

const now = Date.parse('2026-11-12T12:00:00Z');
const env = {GH_DISPATCH_TOKEN: 'test-secret'};
const latest = mins => `window.LATEST = ${JSON.stringify({
  scanned_at: new Date(now - mins * 60_000).toISOString(),
  rows: [{status: 'active'}]
})};`;
assert.equal(latestAgeMs(latest(60), now), 60 * 60_000);
assert.equal(latestAgeMs('broken', now), Infinity);

function mock(source, runs = [], dispatchStatus = 204, pageSource = source,
  build = {status: 'built', created_at: new Date(now - 60 * 60_000).toISOString()}) {
  const calls = [];
  const request = async (url, options = {}) => {
    calls.push({url: String(url), method: options.method || 'GET'});
    if (String(url).includes('raw.githubusercontent.com')) return new Response(source);
    if (String(url).includes('github.io')) return new Response(pageSource);
    if (String(url).endsWith('/pages/builds/latest')) return Response.json(build);
    if (String(url).endsWith('/pages/builds')) return new Response(null, {status: 201});
    if (String(url).endsWith('/dispatches')) return new Response(null, {status: dispatchStatus});
    return Response.json({workflow_runs: runs});
  };
  return {request, calls};
}

let t = mock(latest(60));
assert.deepEqual(await checkScanner(env, t.request, now),
  {state: 'fresh', ageMinutes: 60, publishedAgeMinutes: 60});
assert.equal(t.calls.length, 2);
t = mock(latest(60), [], 204, latest(220));
assert.equal((await checkScanner(env, t.request, now, true)).state, 'would_rebuild');
assert.equal(t.calls.length, 3);
t = mock(latest(60), [], 204, latest(220));
assert.equal((await checkScanner(env, t.request, now)).state, 'pages_rebuild_requested');
assert.equal(t.calls.at(-1).method, 'POST');
t = mock(latest(60), [], 204, latest(220),
  {status: 'building', created_at: new Date(now - 60 * 60_000).toISOString()});
assert.equal((await checkScanner(env, t.request, now)).state, 'pages_building');
assert.equal(t.calls.length, 3);
t = mock(latest(190), [{status: 'in_progress'}]);
assert.equal((await checkScanner(env, t.request, now)).state, 'running');
assert.equal(t.calls.length, 2);
t = mock(latest(190));
assert.equal((await checkScanner(env, t.request, now, true)).state, 'would_dispatch');
assert.equal(t.calls.length, 2);
t = mock(latest(190));
assert.equal((await checkScanner(env, t.request, now)).state, 'dispatched');
assert.equal(t.calls.length, 3);
t = mock(latest(190), [], 401);
await assert.rejects(checkScanner(env, t.request, now), /GitHub dispatch HTTP 401/);
console.log('CLOUD_WATCHDOG_PASS');

const weeklyNow=Date.parse('2026-12-24T03:00:00Z'); // Thursday 10:00 VN
const weeklySource=(week,scannedAt)=>`window.SALES_WEEKLY = ${JSON.stringify({snapshots:[
  {week,totalProduct:168,scannedAt}]})};`;
function weeklyMock(week,runs=[],scannedAt='2026-12-24T02:40:00Z') {
  const calls=[];
  const request=async(url,options={})=>{
    calls.push({url:String(url),method:options.method||'GET',body:options.body});
    if(String(url).includes('raw.githubusercontent.com')) return new Response(weeklySource(week,scannedAt));
    if(String(url).endsWith('/dispatches')) return new Response(null,{status:204});
    return Response.json({workflow_runs:runs});
  };
  return {request,calls};
}
let w=weeklyMock('2026-W52');
assert.deepEqual(await checkWeeklySales(env,w.request,weeklyNow),{state:'fresh',week:'2026-W52'});
assert.equal(w.calls.length,1);
w=weeklyMock('2026-W52',[],'2026-12-23T04:14:00Z');
assert.equal((await checkWeeklySales(env,w.request,weeklyNow,true)).state,'would_dispatch');
w=weeklyMock('2026-W52',[],'2026-12-23T04:14:00Z');
assert.equal((await checkWeeklySales(env,w.request,weeklyNow)).state,'dispatched');
assert.deepEqual(JSON.parse(w.calls.at(-1).body).inputs,{refresh_week:'true'});
w=weeklyMock('2026-W51');
assert.equal((await checkWeeklySales(env,w.request,weeklyNow,true)).state,'would_dispatch');
assert.equal(w.calls.length,2);
w=weeklyMock('2026-W51',[{status:'in_progress'}]);
assert.equal((await checkWeeklySales(env,w.request,weeklyNow)).state,'running');
w=weeklyMock('2026-W51');
assert.equal((await checkWeeklySales(env,w.request,weeklyNow)).state,'dispatched');
assert.equal(w.calls.at(-1).method,'POST');
assert.deepEqual(JSON.parse(w.calls.at(-1).body).inputs,{});
w=weeklyMock('2026-W51');
assert.equal((await checkWeeklySales(env,w.request,Date.parse('2026-12-24T01:00:00Z'))).state,'not_due');
assert.equal(w.calls.length,0);
console.log('WEEKLY_WATCHDOG_PASS');

const market = (report, mins = 40) => `window.MARKET = ${JSON.stringify({scans:[{
  scanned_at: new Date(now - mins * 60_000).toISOString(), report, rows:[{r:'TGDĐ'}]
}]})};`;
const allSources = {'TGDĐ':154, CellphoneS:633, 'FPT Shop':100, 'Viettel Store':97};
assert.equal(marketHealth(market(allSources), now).state, 'fresh');
const missingFpt = {...allSources, 'FPT Shop':'lỗi: HTTP 403'};
assert.deepEqual(marketHealth(market(missingFpt), now).missing, ['FPT Shop']);
assert.equal(marketHealth(market(missingFpt), now).state, 'degraded');
assert.equal(marketHealth(market(allSources, 190), now).state, 'stale');
assert.equal(marketHealth('invalid', now).state, 'invalid');
console.log('MARKET_HEALTH_PASS');
