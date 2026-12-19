import assert from 'node:assert/strict';
import worker from '../cloudflare-fpt-api.mjs';

const endpoint = 'https://gtmvn-fpt-api.example/category';
const env = {PROXY_TOKEN:'test-only'};
const body = JSON.stringify({slug:'dien-thoai/samsung',skipCount:0});
const call = (token, input = body) => worker.fetch(new Request(endpoint, {
  method:'POST', headers:{'X-Proxy-Token':token,'Content-Type':'application/json'}, body:input
}), env);

assert.equal((await call('wrong')).status, 401);
assert.equal((await call('test-only', JSON.stringify({slug:'dien-thoai/laptop',skipCount:0}))).status, 400);
assert.equal((await call('test-only', JSON.stringify({slug:'dien-thoai/samsung',skipCount:25}))).status, 400);

const originalFetch = globalThis.fetch;
let upstream;
try {
  globalThis.fetch = async (url, init) => {
    upstream = {url, init};
    return Response.json({items:[{id:1}],totalCount:1});
  };
  const response = await call('test-only');
  assert.equal(response.status, 200);
  assert.equal((await response.json()).items.length, 1);
  assert.equal(upstream.url, 'https://papi.fptshop.com.vn/gw/v1/public/fulltext-search-service/category');
  assert.equal(JSON.parse(upstream.init.body).slug, 'dien-thoai/samsung');
  assert.equal(JSON.parse(upstream.init.body).maxResultCount, 50);
} finally { globalThis.fetch = originalFetch; }
console.log('FPT_CLOUD_GATEWAY_PASS');
