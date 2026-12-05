import test from 'node:test';
import assert from 'node:assert/strict';
import { parseExactPopup } from '../scraper/scan_tgdd_local.mjs';

test('parseExactPopup picks active timed promo over base price and ignores expired promos', () => {
  const slug = 'oppo-a6-pro-5g-8gb-256gb';
  const payload = {
    data: {
      boxBuys: [{
        url: `dtdd/${slug}`,
        productPrices: [
          { price: 10990000, sysPrice: 10990000, isCanBuy: true },
          { price: 9990000, sysPrice: 10990000, isCanBuy: true,
            startDate: '2026-12-05T00:00:00', endDate: '2026-12-05T23:59:59' },
          { price: 9490000, sysPrice: 10990000, isCanBuy: true,
            startDate: '2026-11-01T00:00:00', endDate: '2026-11-02T23:59:59' },
        ],
      }],
    },
  };
  const duringPromo = Date.parse('2026-12-05T12:00:00+07:00');
  const afterPromo = Date.parse('2026-12-06T12:00:00+07:00');
  assert.deepEqual(parseExactPopup(payload, slug, duringPromo),
    { slug, rrp: 10990000, red: 9990000 });
  assert.deepEqual(parseExactPopup(payload, slug, afterPromo),
    { slug, rrp: 10990000, red: 10990000 });
});

test('parseExactPopup rejects conflicting active promo prices across colors', () => {
  const slug = 'sample-8gb-256gb';
  const payload = {
    data: {
      boxBuys: [{
        url: `dtdd/${slug}`,
        productPrices: [
          { price: 9990000, sysPrice: 10990000, isCanBuy: true,
            startDate: '2026-12-05T00:00:00', endDate: '2026-12-05T23:59:59' },
          { price: 9490000, sysPrice: 10990000, isCanBuy: true,
            startDate: '2026-12-05T00:00:00', endDate: '2026-12-05T23:59:59' },
        ],
      }],
    },
  };
  assert.equal(parseExactPopup(payload, slug, Date.parse('2026-12-05T12:00:00+07:00')), null);
});
