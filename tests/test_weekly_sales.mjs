import assert from 'node:assert/strict';
import fs from 'node:fs';
import {availability,brandName,buildReport,catalogPricePair,isoWeek,popupSkuPrices,productColor,rollingDelta,segment,soldRange,uncertainAssessment,weeklyDelta} from '../scraper/weekly_sales.mjs';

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
assert.deepEqual(catalogPricePair({productPrices:[{isCanBuy:true,sysPrice:49990000,price:43990000}]}),
  {black:49990000,red:43990000});
assert.equal(catalogPricePair({productPrices:[{isCanBuy:true,sysPrice:49990000,price:null}]}),null);
assert.equal(catalogPricePair({productPrices:[
  {isCanBuy:true,sysPrice:49990000,price:43990000},
  {isCanBuy:true,sysPrice:49990000,price:44990000}]}),null);
const popup={code:0,data:{boxBuys:[
  {url:'dtdd/samsung-a18-4gb-128gb',name:'Điện thoại Samsung A18 4GB/128GB',
    productPrices:[{isCanBuy:true,sysPrice:6590000,price:6390000}]},
  {url:'dtdd/samsung-a18-4gb-128gb',name:'Điện thoại Samsung A18 4GB/128GB',
    productPrices:[{isCanBuy:true,sysPrice:6590000,price:6390000}]},
  {url:'dtdd/samsung-a18-8gb-128gb',name:'Điện thoại Samsung A18 8GB/128GB',
    productPrices:[{isCanBuy:true,sysPrice:8490000,price:8290000}]}
]}};
const skuPrices=popupSkuPrices(popup);
assert.equal(skuPrices.length,2);
assert.deepEqual(skuPrices.map(x=>[x.url,x.black,x.red]),[
  ['/dtdd/samsung-a18-4gb-128gb',6590000,6390000],
  ['/dtdd/samsung-a18-8gb-128gb',8490000,8290000]]);
popup.data.boxBuys[1].productPrices[0].price=6290000;
assert.equal(popupSkuPrices(popup)[0].status,'conflicting_prices');
assert.equal(isoWeek(new Date('2027-01-01T00:00:00Z')),'2026-W53');
assert.deepEqual(weeklyDelta({low:100,high:100},{low:130,high:130}),
  {state:'comparable',low:30,high:30});
assert.deepEqual(weeklyDelta({low:200,high:200},{low:100,high:100}),{state:'reset'});
assert.equal(uncertainAssessment({state:'comparable',low:0,high:399}),'Chưa xác nhận tăng');
assert.equal(uncertainAssessment({state:'comparable',low:101,high:499}),'Có bán thêm, chưa rõ tốc độ');
assert.equal(uncertainAssessment({state:'reset'}),null);
const dailyHistory=[
  {scannedAt:'2026-12-01T09:00:00+07:00',rows:[{id:'1',url:'/dtdd/a',sold:{low:100,high:100}}]},
  {scannedAt:'2026-12-22T09:00:00+07:00',rows:[{id:'1',url:'/dtdd/a',sold:{low:150,high:150}}]},
  {scannedAt:'2026-12-29T09:00:00+07:00',rows:[{id:'1',url:'/dtdd/a',sold:{low:170,high:170}}]}
];
assert.deepEqual(rollingDelta(dailyHistory,dailyHistory[2],'1','/dtdd/a',7),
  {state:'comparable',low:20,high:20,from:dailyHistory[1].scannedAt,to:dailyHistory[2].scannedAt});
assert.deepEqual(rollingDelta(dailyHistory,dailyHistory[2],'1','/dtdd/a',28),
  {state:'comparable',low:70,high:70,from:dailyHistory[0].scannedAt,to:dailyHistory[2].scannedAt});
assert.equal(rollingDelta(dailyHistory,dailyHistory[2],'1','/dtdd/b',7),null);
assert.equal(rollingDelta(dailyHistory,dailyHistory[2],'2','/dtdd/a',7),null);
assert.equal(rollingDelta(dailyHistory,dailyHistory[2],'1','/dtdd/a',14),null);
const before={scannedAt:'2026-12-18T09:00:00+07:00',rows:[
  {id:'1',url:'/dtdd/a',sold:{low:100,high:100},soldText:'Đã bán 100',pmh:500000},
  {id:'2',url:'/dtdd/b',sold:{low:100,high:100},pmh:null},
  {id:'4',url:'/dtdd/d',sold:{low:100,high:100},pmh:null,catalogPmh:100000}]};
const after={week:'2026-W52',scannedAt:'2026-12-25T09:00:00+07:00',rows:[
  {id:'1',url:'/dtdd/a',sold:{low:120,high:120},soldText:'Đã bán 120',pmh:700000,segment:'5-7M',master:'A'},
  {id:'2',url:'/dtdd/c',sold:{low:130,high:130},soldText:'Đã bán 130',pmh:0,segment:'5-7M'},
  {id:'3',url:'/dtdd/e',sold:null,soldText:null,pmh:null,segment:'5-7M'},
  {id:'4',url:'/dtdd/d',sold:{low:130,high:130},pmh:null,catalogPmh:300000,segment:'5-7M'}]};
const report=buildReport(before,after);
assert.equal(report.comparable,2);
assert.deepEqual(report.rows[0].sales,{state:'comparable',low:20,high:20});
assert.equal(report.rows[0].pmh.change,200000);
assert.deepEqual(report.pmhGroups,[{segment:'5-7M',direction:'Tăng',count:1,
  increaseLow:20,increaseHigh:20,medianLow:20,medianHigh:20}]);
assert.deepEqual(report.catalogPmhGroups,[{segment:'5-7M',direction:'Tăng',count:1,
  increaseLow:30,increaseHigh:30,medianLow:30,medianHigh:30}]);
assert.equal(report.rows[1].sales,null); // same ID, different SKU URL
assert.equal(report.rows[2].sales,null); // absent last week
const source=fs.readFileSync(new URL('../data/sales_weekly.js',import.meta.url),'utf8');
assert.equal(fs.readFileSync(new URL('../promotion tgdd/data/sales_weekly.js',import.meta.url),'utf8'),source);
const published=JSON.parse(source.match(/window\.SALES_WEEKLY\s*=\s*(.*);/)[1]);
for(const snapshot of published.snapshots){
  assert.equal(snapshot.rows.length,snapshot.totalProduct);
  assert.equal(new Set(snapshot.rows.map(r=>r.id)).size,snapshot.rows.length);
  assert.equal(new Set(snapshot.rows.map(r=>r.url)).size,snapshot.rows.length);
  assert.ok(Array.isArray(snapshot.variants));
  assert.equal(new Set(snapshot.variants.map(r=>r.url)).size,snapshot.variants.length);
  const cardUrls=new Set(snapshot.rows.map(r=>r.url));
  for(const variant of snapshot.variants) {
    assert.ok(!cardUrls.has(variant.url));
    assert.ok(Array.isArray(variant.parentIds)&&variant.parentIds.length>0);
    assert.ok(!Object.hasOwn(variant,'sold')); // card total is never copied to a SKU
    assert.equal(variant.catalogPmh,
      Number.isInteger(variant.black)&&Number.isInteger(variant.red)
        ? variant.black-variant.red : null);
  }
  assert.ok(Date.parse(snapshot.scannedAt));
  for(const row of snapshot.rows) {
    assert.deepEqual(row.sold,soldRange(row.soldText));
    assert.equal(typeof row.brand,'string');
    assert.ok(row.color===null||typeof row.color==='string');
    assert.equal(row.availability,availability(row));
    assert.equal(row.catalogPmh,
      Number.isInteger(row.catalogBlack)&&Number.isInteger(row.catalogRed)
        ? row.catalogBlack-row.catalogRed : null);
  }
}
for(const snapshot of published.dailySnapshots||[]){
  assert.equal(snapshot.rows.length,snapshot.totalProduct);
  assert.equal(new Set(snapshot.rows.map(r=>r.id)).size,snapshot.rows.length);
  assert.equal(new Set(snapshot.rows.map(r=>r.url)).size,snapshot.rows.length);
  for(const row of snapshot.rows){
    assert.deepEqual(row.sold,soldRange(row.soldText));
    for(const days of [7,28]){
      const growth=row[`growth${days}`];
      if(growth!=null) assert.deepEqual(growth,
        rollingDelta(published.dailySnapshots,snapshot,row.id,row.url,days));
    }
  }
}
console.log('weekly sales parsing, rounding, SKU identity and PMH comparison: PASS');
