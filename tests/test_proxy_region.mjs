import assert from 'node:assert/strict';
import fs from 'node:fs';

const source = fs.readFileSync(new URL('../cloudflare-worker.js', import.meta.url), 'utf8');
const {default: worker} = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);
const originalFetch = globalThis.fetch;
const upstream = [];
globalThis.fetch = async (url, init) => {
  upstream.push({url, headers: new Headers(init.headers)});
  return new Response('ok', {status: 200});
};

try {
  const call = (target, token = 'test-token') => worker.fetch(new Request(
    `https://worker.test/fetch?url=${encodeURIComponent(target)}`,
    {headers: {'X-Proxy-Token': token, Cookie: 'private_session=should_not_forward'}}
  ), {PROXY_TOKEN: 'test-token'});
  assert.equal((await call('https://www.thegioididong.com/dtdd/oppo-reno13-5g')).status, 200);
  assert.equal(upstream[0].headers.get('cookie'),
    'tgdd_provinceId=1000; tgdd_provinceName=H%C3%A0%20N%E1%BB%99i');
  assert.equal((await call('https://api.thegioididong.com/gw/test')).status, 200);
  assert.equal(upstream[1].headers.get('cookie'), null);
  assert.equal((await call('https://www.thegioididong.com/dtdd/oppo-reno13-5g', 'wrong')).status, 401);
  assert.equal(upstream.length, 2);
  console.log('proxy Hanoi PDP region: PASS');
} finally {
  globalThis.fetch = originalFetch;
}
