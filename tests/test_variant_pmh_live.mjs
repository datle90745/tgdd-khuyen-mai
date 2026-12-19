import assert from 'node:assert/strict';
import fs from 'node:fs';

function read(file,name){
  const source=fs.readFileSync(new URL('../data/'+file,import.meta.url),'utf8');
  const match=source.match(new RegExp('window\\.'+name+'\\s*=\\s*(.*);'));
  assert.ok(match,`${file}: missing ${name}`);
  return JSON.parse(match[1]);
}
const latest=read('latest.js','LATEST');
const weekly=read('sales_weekly.js','SALES_WEEKLY').snapshots.at(-1);
const live=read('variant_pmh_live.js','VARIANT_PMH_LIVE');
assert.equal(live.scanned_at,latest.scanned_at);
assert.equal(live.run_id,latest.run_id);
assert.equal(live.weekly_at,weekly.scannedAt);
const targets=[...weekly.rows,...weekly.variants].filter(v=>v.pmh===null).map(v=>v.url).sort();
assert.equal(live.target_count,targets.length);
assert.deepEqual(live.rows.map(r=>r.url),targets);
for(const row of live.rows){
  assert.match(row.url,/^\/dtdd\/[a-z0-9-]+$/);
  assert.ok(Date.parse(row.checked_at));
  if(row.status==='active'){
    assert.ok(Number.isInteger(row.rrp)&&row.rrp>0);
    assert.ok(Number.isInteger(row.red)&&row.red>0&&row.red<=row.rrp);
    assert.ok(Number.isInteger(row.choice)&&row.choice>=0);
    assert.ok(Number.isInteger(row.pmh)&&row.pmh>=0);
    assert.equal(row.pmh,row.banner?row.choice:Math.max(row.rrp-row.red,row.choice));
    assert.ok(row.rule);
    assert.equal(row.reason,null);
  }else{
    assert.equal(row.status,'unverified');
    assert.equal(row.pmh,null);
    assert.ok(row.reason);
  }
}
console.log(`category PMH exact-URL overlay: PASS (${live.rows.length} checked)`);
