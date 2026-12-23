import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {availability, brandName, buildReport, catalogPricePair, isoWeek, popupSkuPrices, productColor, rollingDelta, segment, soldRange} from './weekly_sales.mjs';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const api='https://api.thegioididong.com/gw/bus-tgdd-tmdt/api/Cate/GetproductCateV2';
const output=path.join(root,'data/sales_weekly.js');
const vnNow=()=>new Date().toLocaleString('sv-SE',{timeZone:'Asia/Ho_Chi_Minh'}).replace(' ','T')+'+07:00';
const readVar=(file,name)=>{
  const text=fs.readFileSync(path.join(root,file),'utf8');
  const m=text.match(new RegExp(`window\\.${name}\\s*=\\s*([\\s\\S]*?);`));
  if(!m) throw new Error(`${file}: missing ${name}`);
  return JSON.parse(m[1]);
};
const cleanUrl=value=>{
  try {const u=new URL(value,'https://www.thegioididong.com');
    return u.host==='www.thegioididong.com' ? u.pathname.toLowerCase().replace(/\/$/,'') : null;
  } catch {return null;}
};
const priceOf=product=>{
  const prices=product.productPrices||[];
  for(const p of prices){
    const rrp=Number(p.sysPrice), sale=Number(p.price);
    if(Number.isFinite(rrp)&&rrp>0) return rrp;
    if(Number.isFinite(sale)&&sale>0) return sale;
  }
  return null;
};
async function page(index) {
  const payload={pageIndex:index,pageSize:20,provinceId:1000,urlCate:'/dtdd',cateId:'42',sortType:3,filters:[]};
  const headers={Origin:'https://www.thegioididong.com',Referer:'https://www.thegioididong.com/dtdd',
    Accept:'application/json','Content-Type':'application/json','User-Agent':'Mozilla/5.0'};
  const routes=[];
  if(process.env.CF_PROXY_URL&&process.env.CF_PROXY_TOKEN)
    routes.push(`${process.env.CF_PROXY_URL.replace(/\/$/,'')}/fetch?url=${encodeURIComponent(api)}`);
  routes.push(api);
  let lastError;
  for(const route of routes) for(let attempt=0;attempt<3;attempt++) {
    try {
      const h={...headers};
      if(route!==api) h['X-Proxy-Token']=process.env.CF_PROXY_TOKEN;
      const resp=await fetch(route,{method:'POST',headers:h,body:JSON.stringify(payload),signal:AbortSignal.timeout(25000)});
      if(!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const body=await resp.json();
      const data=body?.code===0 ? body.data : null;
      if(!Array.isArray(data?.products)||!Number.isInteger(data.totalProduct)||
        !Number.isInteger(data.remainingQuantity)||data.totalProduct<=0||data.remainingQuantity<0)
        throw new Error('invalid category response');
      return data;
    } catch(error) {
      lastError=error;
      if(attempt<2) await new Promise(resolve=>setTimeout(resolve,500*(attempt+1)));
    }
  }
  throw new Error(`TGDĐ page ${index}: ${lastError}`);
}

async function collect() {
  const products=[], ids=new Set(), urls=new Set();
  let total=null, remaining=null;
  for(let i=0;i<100;i++) {
    const data=await page(i);
    if(total!==null&&total!==data.totalProduct) throw new Error('catalog total changed during scan');
    total=data.totalProduct;
    if(!data.products.length) throw new Error(`empty page ${i} before completion`);
    for(const product of data.products) {
      const id=String(product.id||''), url=cleanUrl(product.url);
      if(!/^\d+$/.test(id)||!url?.startsWith('/dtdd/')||ids.has(id)||urls.has(url))
        throw new Error(`invalid or duplicate SKU on page ${i}: ${id} ${url}`);
      ids.add(id); urls.add(url); products.push(product);
    }
    remaining=data.remainingQuantity;
    console.log(`TGDĐ /dtdd page ${i+1}: ${products.length}/${total}, remaining ${remaining}`);
    if(remaining===0) break;
  }
  if(remaining!==0||products.length!==total) throw new Error(`incomplete catalog: ${products.length}/${total}`);
  return products;
}

function embeddedSkuUrls(product) {
  return [...new Set((JSON.stringify(product).match(/dtdd\/[a-z0-9-]+/gi)||[])
    .map(x=>'/'+x.toLowerCase()))];
}

async function fetchPopup(modelCode) {
  const target=`https://api.thegioididong.com/gw/bus-tgdd-tmdt/api/Product/GetPopup?modelCode=${modelCode}&provinceId=1000&sellerId=10&_=${Date.now()}`;
  const routes=[];
  if(process.env.CF_PROXY_URL&&process.env.CF_PROXY_TOKEN)
    routes.push(`${process.env.CF_PROXY_URL.replace(/\/$/,'')}/fetch?url=${encodeURIComponent(target)}`);
  routes.push(target);
  for(const route of routes) for(let attempt=0;attempt<2;attempt++) {
    try {
      const headers={Accept:'application/json',Origin:'https://www.thegioididong.com',
        Referer:'https://www.thegioididong.com/dtdd','User-Agent':'Mozilla/5.0'};
      if(route!==target) headers['X-Proxy-Token']=process.env.CF_PROXY_TOKEN;
      const response=await fetch(route,{headers,signal:AbortSignal.timeout(15000)});
      if(!response.ok) continue;
      const body=await response.json();
      if(body?.code===0&&Array.isArray(body.data?.boxBuys)) return body;
    } catch { /* retry, then leave prices unknown */ }
  }
  return null;
}

async function collectSkuVariants(products, primaryRows, masterByUrl, pmhRows) {
  const primary=new Set(primaryRows.map(r=>r.url));
  const primaryByUrl=new Map(primaryRows.map(r=>[r.url,r]));
  const secondary=new Map();
  const targets=[];
  for(const product of products) {
    const parentUrl=cleanUrl(product.url), parentId=String(product.id);
    const urls=embeddedSkuUrls(product).filter(url=>url!==parentUrl);
    if(!urls.length) continue;
    targets.push(product);
    for(const url of urls) {
      if(primary.has(url)) continue;
      if(secondary.has(url)) {secondary.get(url).parentIds.push(parentId);continue;}
      const master=masterByUrl.get(url);
      secondary.set(url,{url,name:master?.model||url,brand:brandName(master?.brand||product.brand),
        master:master?.model||null,parentIds:[parentId],segment:master?.segment||null,
        black:null,red:null,catalogPmh:null,
        pmh:pmhRows.get(url)?.pmh??null,source:'embedded_url_unverified'});
    }
  }
  let cursor=0, fetched=0;
  await Promise.all(Array.from({length:4},async()=>{
    while(cursor<targets.length) {
      const product=targets[cursor++], parentId=String(product.id);
      const body=await fetchPopup(parentId);
      if(!body) continue;
      fetched++;
      for(const item of popupSkuPrices(body)) {
        if(primary.has(item.url)) {
          const card=primaryByUrl.get(item.url);
          if(card.catalogPmh===null&&item.status==='verified') {
            card.catalogBlack=item.black;card.catalogRed=item.red;
            card.catalogPmh=item.black-item.red;
          }
          continue;
        }
        const row=secondary.get(item.url);
        if(!row||!row.parentIds.includes(parentId)) continue;
        row.name=item.name;
        if(item.status==='verified') {
          if(row.source==='popup_conflicting_prices'||row.source==='missing_or_multiple_prices'||
              (row.catalogPmh!==null&&(row.black!==item.black||row.red!==item.red))) {
            row.black=null;row.red=null;row.catalogPmh=null;
            row.segment=masterByUrl.get(item.url)?.segment||null;
            row.source='popup_conflicting_prices';
          } else {
            row.black=item.black;row.red=item.red;row.catalogPmh=item.black-item.red;
            row.segment=segment(item.black);
            row.source='popup_exact_url';
          }
        } else {
          row.black=null;row.red=null;row.catalogPmh=null;
          row.segment=masterByUrl.get(item.url)?.segment||null;
          row.source=item.status;
        }
      }
    }
  }));
  const variants=[...secondary.values()].sort((a,b)=>a.brand.localeCompare(b.brand,'vi')||
    a.name.localeCompare(b.name,'vi'));
  console.log(`SKU pills: ${targets.length} popups, ${fetched} loaded; `+
    `${variants.length} secondary URLs, ${variants.filter(r=>r.catalogPmh!==null).length} exact price pairs.`);
  return variants;
}

function currentPmh(scannedAt) {
  try {
    const latest=readVar('data/latest.js','LATEST');
    const file=path.join(root,'data/scans',`scan_${latest.scanned_at.slice(0,10)}.json`);
    const scan=JSON.parse(fs.readFileSync(file,'utf8'));
    const age=Date.parse(scannedAt)-Date.parse(scan.scanned_at);
    if(scan.scanned_at!==latest.scanned_at||age<0||age>12*3600*1000) return {at:null,byUrl:new Map()};
    const byUrl=new Map();
    for(const row of scan.rows) {
      const url=cleanUrl(row.url);
      if(url&&row.status==='active'&&Number.isInteger(row.pmh)) byUrl.set(url,row);
    }
    return {at:scan.scanned_at,byUrl};
  } catch {return {at:null,byUrl:new Map()};}
}

async function main() {
  const week=isoWeek(new Date(Date.now()+7*60*60*1000));
  const old=fs.existsSync(output)?readVar('data/sales_weekly.js','SALES_WEEKLY'):{snapshots:[],reports:[]};
  const runWeekly=!process.argv.includes('--daily')&&
    (!old.snapshots.some(s=>s.week===week)||process.argv.includes('--force'));
  const products=await collect();
  const scannedAt=vnNow();
  const daily={scannedAt,date:scannedAt.slice(0,10),totalProduct:products.length,
    rows:products.map(product=>({id:String(product.id),url:cleanUrl(product.url),
      soldText:product.totalSold||null,sold:soldRange(product.totalSold)}))};
  const historicDaily=Array.isArray(old.dailySnapshots)?old.dailySnapshots:
    old.snapshots.map(s=>({scannedAt:s.scannedAt,date:s.scannedAt.slice(0,10),
      totalProduct:s.totalProduct,rows:s.rows.map(r=>({id:r.id,url:r.url,
        soldText:r.soldText,sold:r.sold}))}));
  const dailySnapshots=historicDaily.filter(s=>s.date!==daily.date);
  dailySnapshots.push(daily);
  dailySnapshots.sort((a,b)=>a.scannedAt.localeCompare(b.scannedAt));
  for(const row of daily.rows) {
    row.growth7=rollingDelta(dailySnapshots,daily,row.id,row.url,7);
    row.growth28=rollingDelta(dailySnapshots,daily,row.id,row.url,28);
  }
  const retainedDaily=dailySnapshots.slice(-45);
  const save=data=>{
    const temporary=output+'.tmp';
    fs.writeFileSync(temporary,'/* Weekly TGDĐ category sold counts; generated, do not edit. */\nwindow.SALES_WEEKLY = '+JSON.stringify(data)+';\n');
    fs.renameSync(temporary,output);
  };
  if(!runWeekly) {
    save({...old,version:2,dailySnapshots:retainedDaily});
    console.log(`${daily.date}: ${daily.rows.length} category cards saved; weekly snapshot ${week} unchanged`);
    return;
  }
  const {at:pmhAt,byUrl:pmhRows}=currentPmh(scannedAt);
  const base=readVar('data/data.js','BASE');
  const links=readVar('data/links.js','LINKS');
  const masterByUrl=new Map();
  for(const row of base.rows) {
    const url=cleanUrl(links[row.model]);
    if(url){if(masterByUrl.has(url)) throw new Error(`ambiguous Master List URL: ${url}`);
      masterByUrl.set(url,row);}
  }
  const rows=products.map(product=>{
    const url=cleanUrl(product.url), master=masterByUrl.get(url), pmh=master?pmhRows.get(url):null;
    const sold=soldRange(product.totalSold);
    const pair=catalogPricePair(product);
    const rrp=(pmh?.rrp>0?pmh.rrp:pair?.black||priceOf(product));
    const row={id:String(product.id), url, name:product.name,
      brand:brandName(master?.brand||product.brand), color:productColor(product.variantName),
      master:master?.model||null, segment:segment(rrp), rrp,
      soldText:product.totalSold||null, sold, pmh:pmh?.pmh??null,
      catalogBlack:pair?.black??null, catalogRed:pair?.red??null,
      catalogPmh:pair?pair.black-pair.red:null};
    row.availability=availability(row);
    return row;
  });
  const variants=await collectSkuVariants(products,rows,masterByUrl,pmhRows);
  const snapshot={week, scannedAt, pmhAt, source:'https://www.thegioididong.com/dtdd#o=3&pi=0',
    totalProduct:products.length, rows, variants};
  const snapshots=old.snapshots.filter(s=>s.week!==week);
  snapshots.push(snapshot);
  snapshots.sort((a,b)=>a.week.localeCompare(b.week));
  const reports=[];
  for(let i=1;i<snapshots.length;i++) reports.push(buildReport(snapshots[i-1],snapshots[i]));
  const data={version:2,snapshots,reports,dailySnapshots:retainedDaily};
  save(data);
  console.log(`${week}: ${rows.length} products, ${rows.filter(r=>r.sold).length} sold counters, `+
    `${rows.filter(r=>r.master).length} Master List matches; PMH ${pmhAt||'unavailable'}`);
}

main().catch(error=>{console.error(error);process.exitCode=1});
