// Narrow, authenticated gateway to FPT's current phone catalog.
const ENDPOINT = 'https://papi.fptshop.com.vn/gw/v1/public/fulltext-search-service/category';
const BRANDS = new Set(['apple-iphone', 'samsung', 'oppo', 'xiaomi', 'vivo', 'realme']);
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36';

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== '/category' || request.method !== 'POST')
      return new Response('Not found', {status: 404});
    if (!env.PROXY_TOKEN || request.headers.get('X-Proxy-Token') !== env.PROXY_TOKEN)
      return new Response('Unauthorized', {status: 401});
    let input;
    try { input = await request.json(); }
    catch { return new Response('Invalid JSON', {status: 400}); }
    const slug = String(input?.slug || '').replace(/^dien-thoai\//, '');
    const skip = input?.skipCount;
    if (!BRANDS.has(slug) || !Number.isSafeInteger(skip) || skip < 0 || skip > 500 || skip % 50 !== 0)
      return new Response('Invalid category', {status: 400});
    const upstream = await fetch(ENDPOINT, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', Origin: 'https://fptshop.com.vn',
        Referer: `https://fptshop.com.vn/dien-thoai/${slug}`, 'User-Agent': UA,
        Accept: 'application/json', 'Accept-Language': 'vi-VN,vi;q=0.9'},
      body: JSON.stringify({slug:`dien-thoai/${slug}`,skipCount:skip,maxResultCount:50,
        sortMethod:'noi-bat',categoryType:'category'})
    });
    return new Response(await upstream.arrayBuffer(), {status:upstream.status,
      headers:{'Content-Type':upstream.headers.get('Content-Type') || 'application/json',
        'Cache-Control':'no-store'}});
  }
};
