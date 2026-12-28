"""Regression checks for the final flash-sale recheck."""
import sys
import json
import tempfile
import unittest
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
import scan_tgdd
import scan_market


class FlashVerifyTests(unittest.TestCase):
    def test_wrong_province_cannot_mark_hanoi_sku_discontinued(self):
        html = r'<main>Ngừng kinh doanh</main><script>province\":{\"id\":1027}</script>'
        result = scan_tgdd.parse_page(html)
        self.assertEqual(result, {"status": "no_price", "debug": "wrong-province:1027"})

    def test_direct_product_page_uses_hanoi_region(self):
        with (patch.object(scan_tgdd, "CF_PROXY_URL", ""),
              patch.object(scan_tgdd.requests, "get", return_value=SimpleNamespace(status_code=200)) as get):
            scan_tgdd.http_get("https://www.thegioididong.com/dtdd/oppo-reno13-5g")
            self.assertEqual(get.call_args.kwargs["headers"]["Cookie"],
                             "tgdd_provinceId=1000; tgdd_provinceName=H%C3%A0%20N%E1%BB%99i")

    def test_windows_variant_snapshot_requires_same_batch_and_fresh_time(self):
        now = datetime.now(timezone.utc)
        snapshot = {"batch_id": "batch-this-run", "scanned_at": now.isoformat(),
                    "rows": [{"slug": "oppo-a7-pro-5g-6gb-256gb", "rrp": 14490000, "red": 13990000}]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tgdd_variant_live.json"
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            old_cache = scan_tgdd._LOCAL_VARIANT_ROWS
            try:
                with (patch.object(scan_tgdd, "LOCAL_VARIANTS", path),
                      patch.dict("os.environ", {"TGDD_BATCH_ID": "batch-this-run"})):
                    scan_tgdd._LOCAL_VARIANT_ROWS = None
                    self.assertEqual(scan_tgdd.current_local_variants()["oppo-a7-pro-5g-6gb-256gb"],
                                     (14490000, 13990000))
                    snapshot["batch_id"] = "previous-run"
                    path.write_text(json.dumps(snapshot), encoding="utf-8")
                    scan_tgdd._LOCAL_VARIANT_ROWS = None
                    self.assertEqual(scan_tgdd.current_local_variants(), {})
                    snapshot["batch_id"] = "batch-this-run"
                    snapshot["scanned_at"] = (now - timedelta(minutes=46)).isoformat()
                    path.write_text(json.dumps(snapshot), encoding="utf-8")
                    scan_tgdd._LOCAL_VARIANT_ROWS = None
                    self.assertEqual(scan_tgdd.current_local_variants(), {})
            finally:
                scan_tgdd._LOCAL_VARIANT_ROWS = old_cache

    def test_final_flat_a7_uses_exact_live_windows_batch(self):
        first = {"model": "A7 Pro 5G 6GB/256GB",
                 "url": "https://www.thegioididong.com/dtdd/oppo-a7-pro-5g-6gb-256gb",
                 "status": "active", "rrp": 13490000, "red": 13490000, "pmh": 0,
                 "banner": False, "kind": "moi", "flash_src": []}
        with (patch.object(scan_tgdd, "fetch_live_flashsale_slugs", return_value=set()),
              patch.object(scan_tgdd, "scan_one", return_value=first.copy()),
              patch.object(scan_tgdd, "last_check_tu_danh_muc", return_value=None),
              patch.object(scan_tgdd, "current_local_variants", return_value={
                  "oppo-a7-pro-5g-6gb-256gb": (14490000, 13990000)}),
              patch.object(scan_tgdd, "apply_variant_guard", side_effect=lambda model, row, base: row)):
            result = scan_tgdd.verify_flash_rows([first])[0]
        self.assertEqual((result["status"], result["rrp"], result["red"], result["pmh"]),
                         ("active", 14490000, 13990000, 500000))

    def test_final_rechecks_exact_a7_api_after_pdp_loses_red(self):
        first = {"model": "A7 Pro 5G 6GB/256GB",
                 "url": "https://www.thegioididong.com/dtdd/oppo-a7-pro-5g-6gb-256gb",
                 "status": "active", "rrp": 14490000, "red": 13990000, "pmh": 500000,
                 "banner": False, "kind": "brand_tab", "flash_src": []}
        sibling_pdp = scan_tgdd.build_result(13490000, 13490000, False, 0, "moi")
        exact = scan_tgdd.build_result(14490000, 13990000, False, 0, "brand_tab")
        with (patch.object(scan_tgdd, "fetch_live_flashsale_slugs", return_value=set()),
              patch.object(scan_tgdd, "scan_one", return_value=sibling_pdp),
              patch.object(scan_tgdd, "last_check_tu_danh_muc", return_value=exact) as popup,
              patch.object(scan_tgdd, "current_local_variants", return_value={}),
              patch.object(scan_tgdd, "apply_variant_guard", side_effect=lambda model, row, base: row)):
            result = scan_tgdd.verify_flash_rows([first])[0]
        popup.assert_called_once_with(first)
        self.assertEqual((result["status"], result["rrp"], result["red"], result["pmh"]),
                         ("active", 14490000, 13990000, 500000))

    def test_selected_variant_card_rejects_main_sku_price(self):
        target = "oppo-a7-pro-5g-6gb-256gb"
        main = "oppo-a7-pro-5g-8gb-128gb"
        card = (f'<div data-product-code="1"><a title="OPPO A7 Pro" href="/dtdd/{main}">A7</a>'
                f'<a data-disable-progress="true" href="/dtdd/{target}">6GB/256GB</a>'
                f'<a class="font-700 text-red-7" href="/dtdd/{main}"><span>11.870.000đ</span></a>'
                f'<a href="/dtdd/{main}"><del>13.490.000đ</del></a></div>')
        self.assertIsNone(scan_tgdd.parse_selected_variant_card(card, target))
        switched = (card.replace(f'href="/dtdd/{main}"', f'href="/dtdd/{target}"')
                    .replace('11.870.000đ', '13.990.000đ')
                    .replace('13.490.000đ', '14.490.000đ'))
        result = scan_tgdd.parse_selected_variant_card(switched, target)
        self.assertEqual((result["status"], result["red"], result["rrp"]),
                         ("active", 13990000, 14490000))

    def test_fpt_batch_requires_matching_id_freshness_and_valid_prices(self):
        now = datetime.now(timezone.utc)
        rows = [{"r": "FPT Shop", "b": ["Apple", "Samsung", "OPPO", "Xiaomi"][i % 4],
                 "n": f"Model {i}", "u": f"https://fptshop.com.vn/dien-thoai/model-{i}?sku={i}",
                 "p": 5000000, "o": 6000000, "k": "Khuyến mãi"} for i in range(80)]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fpt_live.json"
            snapshot = {"batch_id": "this-run", "scanned_at": now.isoformat(), "rows": rows}
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            self.assertEqual(len(scan_market.fpt_rows_via_local_batch(path, "this-run", now)), 80)
            self.assertEqual(scan_market.fpt_rows_via_local_batch(path, "other-run", now), [])
            self.assertEqual(scan_market.fpt_rows_via_local_batch(path, "this-run", now + timedelta(hours=2)), [])
            rows[0]["p"] = 7000000
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            self.assertEqual(scan_market.fpt_rows_via_local_batch(path, "this-run", now), [])

    def verify(self, first, second):
        with (patch.object(scan_tgdd, "fetch_live_flashsale_slugs", return_value=set()),
              patch.object(scan_tgdd, "scan_one", return_value=second),
              patch.object(scan_tgdd, "fetch_model_from_brand_hub", return_value=None),
              patch.object(scan_tgdd, "last_check_tu_danh_muc", return_value=None),
              patch.object(scan_tgdd, "apply_variant_guard", side_effect=lambda model, row, base: row)):
            return scan_tgdd.verify_flash_rows([first])[0]

    def test_final_no_price_rechecks_live_brand_card(self):
        first = {"model": "iPhone Duo 256GB", "url": "https://www.thegioididong.com/dtdd/iphone-duo",
                 "status": "active", "rrp": 60000000, "red": 60000000, "pmh": 0,
                 "banner": False, "kind": "brand_tab", "flash_src": []}
        live = scan_tgdd.build_result(64990000, 64990000, False, 0, "brand_tab")
        with (patch.object(scan_tgdd, "fetch_live_flashsale_slugs", return_value=set()),
              patch.object(scan_tgdd, "scan_one", return_value={"status": "no_price"}),
              patch.object(scan_tgdd, "fetch_model_from_brand_hub", return_value=live) as hub,
              patch.object(scan_tgdd, "apply_variant_guard", side_effect=lambda model, row, base: row)):
            result = scan_tgdd.verify_flash_rows([first])[0]
        hub.assert_called_once_with("iphone-duo", refresh=True)
        self.assertEqual((result["status"], result["rrp"], result["pmh"]),
                         ("active", 64990000, 0))

    def test_final_hub_refresh_does_not_use_old_catalog_cache(self):
        old_items, old_visited = scan_tgdd._CATALOG_ITEMS, scan_tgdd._HUB_VISITED
        html = ('<div data-product-code="1" data-model-code="2">'
                '<a href="/dtdd/iphone-duo">iPhone Duo 256GB</a>'
                '<a class="text-red-7"><span>64.990.000đ</span></a></div>')
        scan_tgdd._CATALOG_ITEMS = {"iphone-duo": {"rrp": 60000000, "red": 60000000}}
        scan_tgdd._HUB_VISITED = {"iphone-duo|https://www.thegioididong.com/dtdd-apple-iphone"}
        try:
            with patch.object(scan_tgdd, "http_get", return_value=SimpleNamespace(status_code=200, text=html)) as get:
                result = scan_tgdd.fetch_model_from_brand_hub("iphone-duo", refresh=True)
            self.assertGreater(get.call_count, 0)
            self.assertEqual(result["rrp"], 64990000)
        finally:
            scan_tgdd._CATALOG_ITEMS = old_items
            scan_tgdd._HUB_VISITED = old_visited

    def test_current_scan_cannot_load_pinned_prices(self):
        self.assertFalse(hasattr(scan_tgdd, "PINNED_PRICES"))
        self.assertFalse(hasattr(scan_tgdd, "apply_pinned_prices"))

    def test_popup_reads_exact_variant_and_rejects_conflicting_colors(self):
        target = "oppo-a7-pro-5g-8gb-256gb"
        data = {"data": {"boxBuys": [
            {"url": "dtdd/oppo-a7-pro-5g-6gb-256gb", "productPrices": [
                {"price": 13990000, "sysPrice": 14490000, "isCanBuy": True}]},
            {"url": f"dtdd/{target}", "productPrices": [
                {"price": 14680000, "sysPrice": 15490000, "isCanBuy": True}]},
        ]}}
        result = scan_tgdd.parse_popup_variant_prices(data, target)
        self.assertEqual((result["rrp"], result["red"], result["pmh"]),
                         (15490000, 14680000, 810000))
        data["data"]["boxBuys"].append({"url": f"dtdd/{target}", "productPrices": [
            {"price": 14990000, "sysPrice": 15490000, "isCanBuy": True}]})
        self.assertIsNone(scan_tgdd.parse_popup_variant_prices(data, target))

    def test_popup_selects_only_current_timed_promotion(self):
        target = "samsung-galaxy-a18-4gb-128gb"
        now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
        def stamp(minutes):
            return (now + timedelta(minutes=minutes)).replace(tzinfo=None).isoformat()
        prices = [
            {"price": 6590000, "sysPrice": 6590000, "isCanBuy": True},
            {"price": 6090000, "sysPrice": 6590000, "isCanBuy": True,
             "startDate": stamp(-10), "endDate": stamp(10)},
            {"price": 5590000, "sysPrice": 6590000, "isCanBuy": True,
             "startDate": stamp(20), "endDate": stamp(60)},
        ]
        data = {"data": {"boxBuys": [{"url": f"dtdd/{target}",
                                        "productPrices": prices}]}}
        result = scan_tgdd.parse_popup_variant_prices(data, target)
        self.assertEqual((result["rrp"], result["red"]), (6590000, 6090000))
        prices[1]["startDate"] = stamp(-60)
        prices[1]["endDate"] = stamp(-20)
        result = scan_tgdd.parse_popup_variant_prices(data, target)
        self.assertEqual((result["rrp"], result["red"]), (6590000, 6590000))

    def test_missing_red_on_second_pass_does_not_reuse_first_pass_discount(self):
        first = {"model": "Sample 8GB/256GB", "url": "https://www.thegioididong.com/dtdd/sample",
                 "status": "active", "rrp": 10990000, "red": 9770000, "pmh": 1220000,
                 "banner": False, "kind": "moi", "flash_src": []}
        second = {"status": "active", "rrp": 9770000, "red": 9770000, "pmh": 0,
                  "banner": False, "kind": "moi", "flash_src": []}
        result = self.verify(first, second)
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["rrp"])
        self.assertIsNone(result["red"])
        self.assertIsNone(result["pmh"])
        self.assertEqual(result["flash_src"], [])

    def test_new_flash_evidence_still_updates_row(self):
        first = {"model": "Sample 8GB/256GB", "url": "https://www.thegioididong.com/dtdd/sample",
                 "status": "active", "rrp": 10990000, "red": 9770000, "pmh": 1220000,
                 "banner": False, "kind": "moi", "flash_src": []}
        second = {"status": "active", "rrp": 10990000, "red": 9770000, "pmh": 0,
                  "banner": True, "kind": "moi-banner", "flash_src": ["quota"]}
        result = self.verify(first, second)
        self.assertEqual(result["pmh"], 0)
        self.assertTrue(result["banner"])
        self.assertEqual(result["flash_src"], ["quota"])

    def test_failed_final_check_does_not_reuse_first_pass_price(self):
        first = {"model": "Sample 8GB/256GB", "url": "https://www.thegioididong.com/dtdd/sample",
                 "status": "active", "rrp": 10990000, "red": 9770000, "pmh": 1220000,
                 "banner": True, "kind": "moi-banner", "flash_src": ["quota"]}
        result = self.verify(first, {"status": "no_price"})
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["pmh"])
        self.assertIsNone(result["rrp"])
        self.assertFalse(result["banner"])
        self.assertEqual(result["flash_src"], [])

    def test_failed_hub_refresh_does_not_return_previous_snapshot(self):
        old = scan_tgdd._LIVE_FLASH_SLUGS
        scan_tgdd._LIVE_FLASH_SLUGS = {"stale-product"}
        try:
            with (patch.object(scan_tgdd, "http_get", side_effect=RuntimeError("hub offline")) as get,
                  patch.object(scan_tgdd.time, "sleep")):
                with self.assertRaisesRegex(RuntimeError, "Không xác minh được hub"):
                    scan_tgdd.fetch_live_flashsale_slugs()
                self.assertEqual(get.call_count, 3)
        finally:
            scan_tgdd._LIVE_FLASH_SLUGS = old

    def test_fpt_failure_does_not_use_file_from_earlier_scan(self):
        # Test này kiểm: MỌI nguồn FPT đều hỏng thì phải báo lỗi, tuyệt đối không công bố
        # số cũ. Nhưng nó chỉ patch ba đường lấy trực tiếp, bỏ sót đường đọc file do máy
        # Windows sinh ra — test anh em ngay bên dưới (cloud_hard_403) thì có patch cả bốn.
        # Trước đây nó vẫn xanh một cách tình cờ, vì fpt_rows_via_local_batch bắt buộc phải
        # có FPT_BATCH_ID, mà biến đó chỉ có khi gọi tay workflow — nên trong test nó luôn
        # trả rỗng. Chính ràng buộc đó là thứ làm cột FPT trống 11 ngày liền (19→25-11, chỉ
        # 23-11 có số vì hôm đó có người gọi tay), nên nó đã được gỡ.
        # Ý của test vẫn được giữ nguyên: khi không còn nguồn nào, phải báo lỗi chứ không
        # lấy số cũ. Cửa sổ tươi 60 phút trong fpt_rows_via_local_batch vẫn còn nguyên.
        with (patch.object(scan_market, "fpt_rows_via_local_batch", return_value=[]),
              patch.object(scan_market, "fpt_rows_via_erp_api", return_value=[]),
              patch.object(scan_market, "fpt_rows_via_http", return_value=[]),
              patch.object(scan_market, "fpt_rows_via_browser", return_value=[])):
            with self.assertRaisesRegex(RuntimeError, "không dùng dữ liệu cũ"):
                scan_market.scan_fpt()

    def test_fpt_local_batch_van_tu_choi_file_qua_cu(self):
        """Gỡ ràng buộc batch id KHÔNG được làm mất rào tươi: file quá 60 phút vẫn phải bị từ chối."""
        import json as _json
        import tempfile
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        rows = [{"r": "FPT Shop", "b": b, "n": f"{b} Sample {i}",
                 "u": "https://fptshop.com.vn/dien-thoai/sample", "p": 1_000_000, "o": 2_000_000}
                for b in ("Apple", "Samsung", "OPPO", "Xiaomi") for i in range(25)]
        for nhan, tre, mong_doi in (("tuoi", timedelta(minutes=5), True),
                                    ("qua cu", timedelta(minutes=90), False)):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
                _json.dump({"batch_id": "x", "scanned_at": (now - tre).isoformat(), "rows": rows}, fh)
                duong_dan = fh.name
            ket_qua = scan_market.fpt_rows_via_local_batch(path=duong_dan, batch_id="", now=now)
            self.assertEqual(bool(ket_qua), mong_doi, f"file {nhan} bi xu ly sai")

    def test_fpt_cloud_hard_403_skips_slow_browser_without_old_prices(self):
        def blocked_http():
            scan_market._FPT_HTTP_BLOCKED_BRANDS = {"apple-iphone", "oppo", "xiaomi"}
            return []
        with (patch.dict(scan_market.os.environ, {"GITHUB_ACTIONS": "true"}),
              patch.object(scan_market, "CF_PROXY_URL", "https://proxy.example"),
              patch.object(scan_market, "fpt_rows_via_local_batch", return_value=[]),
              patch.object(scan_market, "fpt_rows_via_erp_api", return_value=[]),
              patch.object(scan_market, "fpt_rows_via_http", side_effect=blocked_http),
              patch.object(scan_market, "fpt_rows_via_browser") as browser):
            with self.assertRaisesRegex(RuntimeError, "không dùng dữ liệu cũ"):
                scan_market.scan_fpt()
            browser.assert_not_called()

    def test_fpt_erp_rows_require_recent_scraped_at(self):
        now = datetime(2026, 11, 10, 15, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
        base = {"category": "Điện thoại", "name": "OPPO Sample",
                "sale_price": 9000000, "original_price": 10000000}
        deals = [
            {**base, "url": "https://example.com/fresh",
             "scraped_at": "2026-11-10 14:00:00"},
            {**base, "url": "https://example.com/old",
             "scraped_at": "2026-10-09 14:38:16"},
            {**base, "url": "https://example.com/no-date"}
        ]
        rows = scan_market._parse_erp_portal_deals(deals, now=now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["u"], "https://example.com/fresh")

    def test_full_dtdd_reads_all_pages_and_exact_popup(self):
        slug = "samsung-galaxy-a18-6gb-128gb"
        def response(data):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
        pages = [
            response({"code": 0, "data": {"products": [{"id": "1", "url": "dtdd/unrelated"}],
                                          "totalProduct": 2, "remainingQuantity": 1}}),
            response({"code": 0, "data": {"products": [{"id": "234423", "url": f"dtdd/{slug}"}],
                                          "totalProduct": 2, "remainingQuantity": 0}}),
        ]
        exact = scan_tgdd.build_result(7190000, 7190000, False, 0, "brand_tab")
        with (patch.object(scan_tgdd, "CF_PROXY_URL", ""),
              patch.object(scan_tgdd.requests, "post", side_effect=pages) as post,
              patch.object(scan_tgdd, "fetch_variant_from_catalog_api", return_value=exact) as popup):
            found = scan_tgdd.fetch_full_dtdd_prices({slug})
        self.assertEqual([c.kwargs["json"]["pageIndex"] for c in post.call_args_list], [0, 1])
        popup.assert_called_once_with("234423", slug)
        self.assertEqual(found[slug]["dtdd_verification"]["pages_scanned"], 2)
        self.assertEqual(found[slug]["red"], 7190000)

    def test_full_dtdd_uses_only_exact_card_when_popup_missing(self):
        slug = "samsung-galaxy-a07-5g-4gb-128gb"
        card = {"id": "201912", "url": f"dtdd/{slug}",
                "productPrices": [{"price": 5890000, "sysPrice": 5890000,
                                   "isCanBuy": True}]}
        sibling = {**card, "url": "dtdd/samsung-galaxy-a07-5g-6gb-128gb"}
        def response(products):
            data = {"code": 0, "data": {"products": products,
                    "totalProduct": len(products), "remainingQuantity": 0}}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
        with (patch.object(scan_tgdd, "CF_PROXY_URL", ""),
              patch.object(scan_tgdd.requests, "post", return_value=response([card])),
              patch.object(scan_tgdd, "fetch_variant_from_catalog_api", return_value=None)):
            found = scan_tgdd.fetch_full_dtdd_prices({slug})
        self.assertEqual(found[slug]["red"], 5890000)
        self.assertEqual(found[slug]["dtdd_verification"]["source"],
                         "dtdd_full_catalog_card")
        with (patch.object(scan_tgdd, "CF_PROXY_URL", ""),
              patch.object(scan_tgdd.requests, "post", return_value=response([sibling])),
              patch.object(scan_tgdd, "fetch_variant_from_catalog_api", return_value=None)):
            found = scan_tgdd.fetch_full_dtdd_prices({slug})
        self.assertNotIn(slug, found)

    def test_current_dtdd_popup_confirms_flat_price_without_old_data(self):
        slug = "samsung-galaxy-a18-6gb-128gb"
        current = {"model": "Galaxy A18 6GB/128GB",
                   "url": f"https://www.thegioididong.com/dtdd/{slug}",
                   "status": "active", "rrp": 7190000, "red": 7190000,
                   "pmh": 0, "banner": False, "flash_src": []}
        previous = [{"model": current["model"], "status": "active", "pmh": 500000}]
        exact = scan_tgdd.build_result(7190000, 7190000, False, 0, "brand_tab")
        exact["dtdd_verification"] = {"source": "dtdd_full_catalog_popup", "slug": slug}
        with patch.object(scan_tgdd, "_LIVE_FLASH_SLUGS", set()):
            scan_tgdd.recover_unverified_from_dtdd([current], previous, {slug: exact})
        result = scan_tgdd.blank_flat_regressions([current], previous)[0]
        self.assertEqual((result["status"], result["rrp"], result["red"], result["pmh"]),
                         ("active", 7190000, 7190000, 0))
        self.assertEqual(result["dtdd_verification"]["slug"], slug)

    def test_unexplained_flat_drop_is_unknown_not_old_price_or_zero(self):
        previous = [{"model": "A7 sample", "status": "active", "pmh": 500000}]
        current = [{"model": "A7 sample", "status": "active", "rrp": 14490000,
                    "red": 14490000, "pmh": 0, "online": 0, "choice": 0,
                    "banner": False, "kind": "moi", "rule": "den_tru_do"}]
        row = scan_tgdd.blank_flat_regressions(current, previous)[0]
        self.assertEqual(row["status"], "error")
        self.assertIsNone(row["rrp"])
        self.assertIsNone(row["red"])
        self.assertIsNone(row["pmh"])
        self.assertEqual(row["flash_src"], [])

    def test_no_previous_discount_keeps_live_flat_price(self):
        current = [{"model": "Sample", "status": "active", "rrp": 1000000,
                    "red": 1000000, "pmh": 0}]
        row = scan_tgdd.blank_flat_regressions(
            current, [{"model": "Sample", "status": "active", "pmh": 0}])[0]
        self.assertEqual(row["status"], "active")
        self.assertEqual(row["pmh"], 0)

    def test_sibling_variant_price_is_unknown_not_derived_from_baseline(self):
        result = {"status": "active", "rrp": 5590000, "red": 4990000,
                  "pmh": 600000, "banner": False, "choice": 0}
        row = scan_tgdd.apply_variant_guard(
            "A08 4GB/64GB", result, {"A08 4GB/64GB": 4790000})
        self.assertEqual(row["status"], "error")
        self.assertIsNone(row["rrp"])
        self.assertIsNone(row["red"])
        self.assertIsNone(row["pmh"])

    def test_parse_page_rejects_mismatched_canonical_slug(self):
        html = (
            '<html><head><link rel="canonical" href="https://www.thegioididong.com/dtdd/xiaomi-18-pro-12gb-256gb"></head>'
            '<body><main><div><span class="text-24 font-700 text-red-5">39.990.000 đ</span>'
            '<del>43.990.000 đ</del></div></main></body></html>'
        )
        res = scan_tgdd.parse_page(html, expected_slug="vivo-v80-8gb-256gb")
        self.assertEqual(res.get("status"), "no_price")

    def test_parse_page_ignores_foreign_card_and_unbound_json_prices(self):
        html = (
            '<html><head><link rel="canonical" href="https://www.thegioididong.com/dtdd/oppo-find-x10-12gb-512gb"></head>'
            '<body><main><h1>Điện thoại OPPO Find X10 5G 12GB/512GB</h1>'
            '<section><div data-product-code="999">'
            '<a href="/dtdd/xiaomi-18-pro-12gb-256gb"><span class="font-700 text-red-7">39.990.000₫</span><del>43.990.000₫</del></a>'
            '</div></section>'
            '<script>self.__next_f.push([1,"{\\"url\\":\\"dtdd/xiaomi-18-pro-12gb-256gb\\",\\"price\\":39990000,\\"sysPrice\\":43990000}"])</script>'
            '</main></body></html>'
        )
        res = scan_tgdd.parse_page(html, expected_slug="oppo-find-x10-12gb-512gb")
        self.assertEqual(res.get("status"), "no_price")

    def test_parse_page_and_verify_preserve_tam_het_hang(self):
        html = (
            '<html><head><link rel="canonical" href="https://www.thegioididong.com/dtdd/vivo-y11d-6gb-128gb"></head>'
            '<body><main><h1>Điện thoại Vivo Y11d 6GB/128GB</h1><div>TẠM HẾT HÀNG</div></main></body></html>'
        )
        parsed = scan_tgdd.parse_page(html, expected_slug="vivo-y11d-6gb-128gb")
        self.assertEqual(parsed.get("status"), "tam_het_hang")
        row = {
            "model": "Y11d 6GB/128GB",
            "url": "https://www.thegioididong.com/dtdd/vivo-y11d-6gb-128gb",
            "status": "tam_het_hang", "rrp": None, "red": None, "pmh": None,
            "banner": False, "flash_src": [],
        }
        with (patch.object(scan_tgdd, "fetch_live_flashsale_slugs", return_value=set()),
              patch.object(scan_tgdd, "scan_one", return_value={"status": "tam_het_hang"}),
              patch.object(scan_tgdd, "fetch_model_from_brand_hub", return_value=None),
              patch.object(scan_tgdd, "last_check_tu_danh_muc", return_value=None),
              patch.object(scan_tgdd, "current_local_variants", return_value={})):
            out = scan_tgdd.verify_flash_rows([row])[0]
        self.assertEqual(out["status"], "tam_het_hang")
        self.assertIsNone(out["rrp"])
        self.assertIsNone(out["pmh"])

    def test_alerts_record_runs_after_verify_flash_rows_in_main(self):
        src = (scan_tgdd.ROOT / "scraper" / "scan_tgdd.py").read_text(encoding="utf-8")
        main_body = src.split("def main():", 1)[1]
        pos_verify = main_body.find("rows = verify_flash_rows(rows)")
        pos_recover = main_body.find("rows = recover_unverified_from_dtdd(rows, previous_rows)")
        pos_cach_ly = main_body.find("rows = cach_ly_dong_khong_chung_minh_duoc(rows)")
        pos_alerts = main_body.find('alerts.record("tgdd-86"')
        self.assertGreater(pos_verify, 0)
        self.assertGreater(pos_cach_ly, pos_recover)
        self.assertGreater(pos_alerts, pos_cach_ly,
                           "alerts.record('tgdd-86') must run AFTER verify_flash_rows and final verification steps")

    def test_parallel_verify_flash_rows_preserves_order_and_updates(self):
        rows = [
            {"model": f"Sample {i} 8GB/256GB",
             "url": f"https://www.thegioididong.com/dtdd/sample-{i}",
             "status": "active", "rrp": 10000000 + i * 1000000,
             "red": 9500000 + i * 1000000, "pmh": 500000,
             "banner": False, "flash_src": []}
            for i in range(6)
        ]
        def fake_scan_one(url, **_kwargs):
            idx = int(url.rsplit("-", 1)[1])
            rrp = 10000000 + idx * 1000000
            return scan_tgdd.build_result(rrp, rrp - 700000, False, 0, "moi")

        with (patch.object(scan_tgdd, "SCAN_WORKERS", 4),
              patch.object(scan_tgdd, "fetch_live_flashsale_slugs", return_value=set()),
              patch.object(scan_tgdd, "scan_one", side_effect=fake_scan_one),
              patch.object(scan_tgdd, "current_local_variants", return_value={})):
            out = scan_tgdd.verify_flash_rows(rows)
        self.assertEqual([r["model"] for r in out], [f"Sample {i} 8GB/256GB" for i in range(6)])
        self.assertTrue(all(r["pmh"] == 700000 for r in out))

    def test_clean_launch_name_strips_color_and_prefix(self):
        self.assertEqual(
            scan_tgdd._clean_launch_name("Điện thoại vivo V80 8GB/128GB Xanh tím"),
            "vivo V80 8GB/128GB",
        )
        self.assertEqual(
            scan_tgdd._clean_launch_name("HONOR X6E 4GB/256GB Đen"),
            "HONOR X6E 4GB/256GB",
        )

    def test_extract_choice_ignores_seo_article_expired_prose_and_reads_real_promo_box(self):
        from bs4 import BeautifulSoup
        seo_only_html = (
            '<html><head><link rel="canonical" href="https://www.thegioididong.com/dtdd/oppo-reno16-5g-8gb-256gb"></head>'
            '<body><main><span class="text-24 font-700 text-red-5">18.990.000₫</span>'
            '<article><p>Đến hết ngày 30/11/2026, khi mua máy bạn được chọn 1 trong các quà như giảm giá 1.900.000đ '
            'hoặc phiếu mua hàng 2.300.000đ dùng cho smartphone.</p></article></main></body></html>'
        )
        soup_seo = BeautifulSoup(seo_only_html, "html.parser")
        self.assertEqual(scan_tgdd.extract_choice(soup_seo, soup_seo.get_text(" ", strip=True)), 0)
        parsed_seo = scan_tgdd.parse_page(seo_only_html, expected_slug="oppo-reno16-5g-8gb-256gb")
        self.assertEqual((parsed_seo["rrp"], parsed_seo["red"], parsed_seo["choice"], parsed_seo["pmh"]),
                         (18990000, 18990000, 0, 0))

        active_box_html = (
            '<html><head><link rel="canonical" href="https://www.thegioididong.com/dtdd/oppo-reno16-pro"></head>'
            '<body><main><span class="text-24 font-700 text-red-5">23.390.000₫</span><del>25.990.000₫</del>'
            '<div class="rounded-12px border"><div>Chọn 1 trong các quà:</div>'
            '<div><label>Giảm giá 2.600.000₫</label></div></div>'
            '<script>self.__next_f.push([1,"{\\"giftPromotions\\":[{\\"title\\":\\"Chọn 1 trong các quà:\\",'
            '\\"lstGift\\":[{\\"name\\":\\"Giảm giá 2.600.000₫\\",\\"discountValue\\":2600000}]}]}"])</script>'
            '</main></body></html>'
        )
        soup_active = BeautifulSoup(active_box_html, "html.parser")
        self.assertEqual(scan_tgdd.extract_choice(soup_active, soup_active.get_text(" ", strip=True)), 2600000)


if __name__ == "__main__":
    unittest.main()
