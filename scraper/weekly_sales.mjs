// Pure calculations for the weekly TGDĐ sold-count report.
export function soldRange(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  const m = raw.trim().match(/^Đã bán\s+(\d+(?:[.,]\d+)?)\s*(k)?$/i);
  if (!m) return null;
  if (!m[2]) {
    if (/[.,]/.test(m[1])) return null;
    const n = Number(m[1]);
    return Number.isSafeInteger(n) ? {low:n, high:n} : null;
  }
  const decimal = m[1].replace(',', '.');
  const precision = (decimal.split('.')[1] || '').length;
  const shown = Math.round(Number(decimal) * 1000);
  const step = 1000 / 10 ** precision;
  if (!Number.isSafeInteger(shown) || !Number.isSafeInteger(step)) return null;
  // Allow truncation or rounding by the retailer. Never claim an exact unit count.
  return {low:Math.max(0, shown-step), high:shown+step-1};
}

export function segment(price) {
  if (!Number.isFinite(price) || price <= 0) return null;
  return price < 5e6 ? '<5M' : price < 7e6 ? '5-7M' :
    price < 1e7 ? '7-10M' : price < 1.5e7 ? '10-15M' :
    price < 2e7 ? '15-20M' : price <= 3e7 ? '20-30M' : '>30M';
}

export function brandName(value) {
  const raw=typeof value==='string' ? value : value?.brandName;
  if(typeof raw!=='string'||!raw.trim()) return 'Chưa rõ';
  const name=raw.trim();
  if(/^(vivo)$/i.test(name)) return 'Vivo';
  if(/^(iphone \(apple\)|apple)$/i.test(name)) return 'Apple';
  if(/^(honor)$/i.test(name)) return 'Honor';
  if(/^(oppo)$/i.test(name)) return 'OPPO';
  if(/^(realme)$/i.test(name)) return 'Realme';
  return name;
}

export function productColor(variantName) {
  if(typeof variantName!=='string'||!variantName.trim()) return null;
  const parts=variantName.split('/');
  const last=parts.at(-1)?.trim();
  if(!last||/\d|\b(?:GB|TB)\b/i.test(last)) return null;
  return last.toLocaleLowerCase('vi-VN').replace(/^./u,c=>c.toLocaleUpperCase('vi-VN'));
}

export function availability(row) {
  const priced=Number.isFinite(row.rrp)&&row.rrp>0;
  const sold=!!row.sold;
  if(priced&&sold) return null;
  if(!priced&&!sold) return 'Chưa có giá và chưa công bố số bán';
  return priced?'Chưa công bố số bán':'Chưa có giá';
}

export function weeklyDelta(before, after) {
  if (!before || !after) return null;
  if (after.high < before.low) return {state:'reset'};
  return {state:'comparable', low:Math.max(0, after.low-before.high),
    high:Math.max(0, after.high-before.low)};
}

export function isoWeek(date) {
  const d = new Date(Date.UTC(date.getUTCFullYear(),date.getUTCMonth(),date.getUTCDate()));
  d.setUTCDate(d.getUTCDate()+4-(d.getUTCDay()||7));
  const year=d.getUTCFullYear();
  const first=new Date(Date.UTC(year,0,1));
  return `${year}-W${String(Math.ceil((((d-first)/86400000)+1)/7)).padStart(2,'0')}`;
}

export function buildReport(previous, current) {
  if (!previous) return null;
  const prior=new Map(previous.rows.map(r=>[r.id,r]));
  const rows=current.rows.map(r=>{
    const old=prior.get(r.id);
    const sameSku=old && old.url===r.url;
    const sales=sameSku ? weeklyDelta(old.sold, r.sold) : null;
    const pmh=(sameSku && Number.isInteger(old.pmh) && Number.isInteger(r.pmh))
      ? {before:old.pmh, after:r.pmh, change:r.pmh-old.pmh} : null;
    return {...r, priorSold:sameSku ? old.sold : null, priorText:sameSku ? old.soldText : null,
      sales, pmh, assessment:null};
  });
  const groups={};
  for (const r of rows) {
    if (r.sales?.state!=='comparable' || !r.segment) continue;
    (groups[r.segment] ||= []).push(r);
  }
  const segments=[];
  for (const [name, peers] of Object.entries(groups)) {
    const lows=peers.map(r=>r.sales.low).sort((a,b)=>a-b);
    const highs=peers.map(r=>r.sales.high).sort((a,b)=>a-b);
    const median=a=>a[Math.floor((a.length-1)/2)];
    const peerLow=median(lows), peerHigh=median(highs);
    for (const r of peers) {
      r.assessment=peers.length<5 ? 'Thiếu mẫu phân khúc' :
        r.sales.low>peerHigh ? 'Bán nhanh hơn trung vị' :
        r.sales.high<peerLow ? 'Bán chậm hơn trung vị' : 'Chưa phân biệt được';
    }
    segments.push({segment:name, comparable:peers.length,
      increaseLow:peers.reduce((s,r)=>s+r.sales.low,0),
      increaseHigh:peers.reduce((s,r)=>s+r.sales.high,0),
      medianLow:peerLow, medianHigh:peerHigh});
  }
  const pmhGroups=[];
  for (const name of Object.keys(groups)) for (const direction of ['Tăng','Giảm','Không đổi']) {
    const members=groups[name].filter(r=>r.master&&r.pmh&&
      (r.pmh.change>0?'Tăng':r.pmh.change<0?'Giảm':'Không đổi')===direction);
    if(!members.length) continue;
    const middle=values=>values.sort((a,b)=>a-b)[Math.floor((values.length-1)/2)];
    pmhGroups.push({segment:name,direction,count:members.length,
      increaseLow:members.reduce((sum,r)=>sum+r.sales.low,0),
      increaseHigh:members.reduce((sum,r)=>sum+r.sales.high,0),
      medianLow:middle(members.map(r=>r.sales.low)),
      medianHigh:middle(members.map(r=>r.sales.high))});
  }
  return {week:current.week, from:previous.scannedAt, to:current.scannedAt,
    total:rows.length, withSold:rows.filter(r=>r.sold).length,
    comparable:rows.filter(r=>r.sales?.state==='comparable').length,
    tracked:rows.filter(r=>r.master).length, rows, segments, pmhGroups};
}
