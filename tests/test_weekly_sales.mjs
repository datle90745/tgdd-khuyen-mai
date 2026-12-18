import assert from 'node:assert/strict';
import fs from 'node:fs';
import {availability,brandName,buildReport,isoWeek,productColor,segment,soldRange,weeklyDelta} from '../scraper/weekly_sales.mjs';

assert.deepEqual(soldRange('Đã bán 347'),{low:347,high:347});
assert.deepEqual(soldRange('Đã bán 149,8k'),{low:149700,high:149899});
assert.deepEqual(soldRange('Đã bán 17k'),{low:16000,high:17999});
assert.equal(soldRange(''),null);
assert.equal(soldRange('Đã bán ???'),null);
assert.equal(segment(30_000_000),'20-30M');
assert.equal(segment(30_000_001),'>30M');
assert.equal(brandName({brandName:'vivo'}),'Vivo');
assert.equal(brandName({brandName:'iPhone (Apple)'}),'Apple');
assert.equal(brandName('OPPO'),'OPPO');
assert.equal(productColor('6GB/128GB/Nâu Đỏ'),'Nâu đỏ');
assert.equal(productColor('512 GB/Đen'),'Đen');
assert.equal(productColor('6GB/128GB'),null);
assert.equal(availability({rrp:null,sold:null}),'Chưa có giá và chưa công bố số bán');
assert.equal(availability({rrp:7000000,sold:null}),'Chưa công bố số bán');
assert.equal(availability({rrp:7000000,sold:{low:10,high:10}}),null);
assert.equal(isoWeek(new Date('2027-01-01T00:00:00Z')),'2026-W53');
assert.deepEqual(weeklyDelta({low:100,high:100},{low:130,high:130}),
  {state:'comparable',low:30,high:30});
assert.deepEqual(weeklyDelta({low:200,high:200},{low:100,high:100}),{state:'reset'});
const before={scannedAt:'2026-12-18T09:00:00+07:00',rows:[
  {id:'1',url:'/dtdd/a',sold:{low:100,high:100},soldText:'Đã bán 100',pmh:500000},
  {id:'2',url:'/dtdd/b',sold:{low:100,high:100},pmh:null}]};
const after={week:'2026-W52',scannedAt:'2026-12-25T09:00:00+07:00',rows:[
  {id:'1',url:'/dtdd/a',sold:{low:120,high:120},soldText:'Đã bán 120',pmh:700000,segment:'5-7M',master:'A'},
  {id:'2',url:'/dtdd/c',sold:{low:130,high:130},soldText:'Đã bán 130',pmh:0,segment:'5-7M'},
  {id:'3',url:'/dtdd/d',sold:null,soldText:null,pmh:null,segment:'5-7M'}]};
const report=buildReport(before,after);
assert.equal(report.comparable,1);
assert.deepEqual(report.rows[0].sales,{state:'comparable',low:20,high:20});
assert.equal(report.rows[0].pmh.change,200000);
assert.deepEqual(report.pmhGroups,[{segment:'5-7M',direction:'Tăng',count:1,
  increaseLow:20,increaseHigh:20,medianLow:20,medianHigh:20}]);
assert.equal(report.rows[1].sales,null); // same ID, different SKU URL
assert.equal(report.rows[2].sales,null); // absent last week
const source=fs.readFileSync(new URL('../data/sales_weekly.js',import.meta.url),'utf8');
const published=JSON.parse(source.match(/window\.SALES_WEEKLY\s*=\s*(.*);/)[1]);
for(const snapshot of published.snapshots){
  assert.equal(snapshot.rows.length,snapshot.totalProduct);
  assert.equal(new Set(snapshot.rows.map(r=>r.id)).size,snapshot.rows.length);
  assert.equal(new Set(snapshot.rows.map(r=>r.url)).size,snapshot.rows.length);
  assert.ok(Date.parse(snapshot.scannedAt));
  for(const row of snapshot.rows) {
    assert.deepEqual(row.sold,soldRange(row.soldText));
    assert.equal(typeof row.brand,'string');
    assert.ok(row.color===null||typeof row.color==='string');
    assert.equal(row.availability,availability(row));
  }
}
console.log('weekly sales parsing, rounding, SKU identity and PMH comparison: PASS');
