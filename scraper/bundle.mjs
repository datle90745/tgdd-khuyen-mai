#!/usr/bin/env node
// Cross-platform counterpart of bundle.py for machines without Python.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root=path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const read=name=>fs.readFileSync(path.join(root,name),'utf8').replace(/\r\n?/g,'\n');
const write=(name,content)=>{
  const dest=path.join(root,name);
  fs.mkdirSync(path.dirname(dest),{recursive:true});
  fs.writeFileSync(dest,content.replace(/\n/g,'\r\n'));
};
const dataFiles=['data.js','scans.js','latest.js','links.js','rises.js',
  'fpt.js','alerts.js','market.js','market_latest.js','promos.js',
  'new_launches.js','sales_weekly.js','variant_pmh_live.js'];
const index=read('index.html');
let bundled=index;
const xlsx=path.join(root,'xlsx.full.min.js');
if(fs.existsSync(xlsx)) {
  const uri='data:text/javascript;base64,'+fs.readFileSync(xlsx).toString('base64');
  bundled=bundled.replace(/<script src="xlsx\.full\.min\.js"><\/script>\s*<script>if\(!window\.XLSX\).*?<\/script>|<script src="https:\/\/cdnjs\.cloudflare\.com\/ajax\/libs\/xlsx\/0\.18\.5\/xlsx\.full\.min\.js"><\/script>/s,
    '<script src="'+uri+'"></script>');
}
for(const file of dataFiles) {
  const source=path.join(root,'data',file);
  if(!fs.existsSync(source)) continue;
  const pattern=new RegExp('<script\\b[^>]*\\bsrc="data/'+file.replaceAll('.','\\.')+'[^\"]*"[^>]*><\\/script>','gs');
  bundled=bundled.replace(pattern,()=>'<script>\n/* Embedded data/'+file+' */\n'+read('data/'+file)+'\n</script>');
}
for(const target of ['promotion tgdd.html','promotion tgdd standalone.html',
  'promotion tgdd/promotion tgdd.html']) write(target,bundled);
write('promotion tgdd/index.html',index);
if(fs.existsSync(xlsx)) fs.copyFileSync(xlsx,path.join(root,'promotion tgdd','xlsx.full.min.js'));
for(const file of dataFiles) {
  if(fs.existsSync(path.join(root,'data',file))) write('promotion tgdd/data/'+file,read('data/'+file));
}
console.log('Đã đồng bộ HTML offline và dữ liệu bằng Node.');
