import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const root=fileURLToPath(new URL('..',import.meta.url));
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'tgdd-daily-sales-'));
try {
  fs.mkdirSync(path.join(dir,'scraper'));
  fs.mkdirSync(path.join(dir,'data'));
  for(const file of ['weekly_sales.mjs','scan_weekly_sales.mjs'])
    fs.copyFileSync(path.join(root,'scraper',file),path.join(dir,'scraper',file));
  fs.writeFileSync(path.join(dir,'data','sales_weekly.js'),
    'window.SALES_WEEKLY = '+JSON.stringify({version:1,snapshots:[],reports:[]})+';\n');
  const mock=path.join(dir,'mock.cjs');
  fs.writeFileSync(mock,`global.fetch=async (url,options)=>{
    if (!String(url).includes('GetproductCateV2') || options?.method!=='POST')
      throw new Error('Daily mode requested a non-category endpoint');
    return {ok:true,json:async()=>({code:0,data:{totalProduct:1,remainingQuantity:0,
      products:[{id:123,url:'/dtdd/test-model',totalSold:'Đã bán 1,2k'}]}})};
  };\n`);
  const env={...process.env};
  delete env.CF_PROXY_URL;
  delete env.CF_PROXY_TOKEN;
  for(let i=0;i<2;i++){
    const result=spawnSync(process.execPath,['--require',mock,
      path.join(dir,'scraper','scan_weekly_sales.mjs'),'--daily'],
      {cwd:dir,env,encoding:'utf8'});
    assert.equal(result.status,0,result.stderr||result.stdout);
  }
  const raw=fs.readFileSync(path.join(dir,'data','sales_weekly.js'),'utf8');
  const saved=JSON.parse(raw.match(/window\.SALES_WEEKLY\s*=\s*(.*);/)[1]);
  assert.equal(saved.snapshots.length,0);
  assert.equal(saved.reports.length,0);
  assert.equal(saved.dailySnapshots.length,1); // same-day retry replaces, never duplicates
  assert.equal(saved.dailySnapshots[0].totalProduct,1);
  assert.deepEqual(saved.dailySnapshots[0].rows[0].sold,{low:1100,high:1299});
  assert.equal(saved.dailySnapshots[0].rows[0].growth7,null);
  assert.equal(saved.dailySnapshots[0].rows[0].growth28,null);
  console.log('daily category-only scan and same-day retry: PASS');
} finally {
  fs.rmSync(dir,{recursive:true,force:true});
}
