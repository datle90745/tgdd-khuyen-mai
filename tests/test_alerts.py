import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))

import alerts
import scan_market
import scan_tgdd


class PriceRiseDetectionTests(unittest.TestCase):
    def test_market_legacy_viettel_alert_and_rise_are_retracted(self):
        day = "2027-01-01"
        legacy = {"r": "Viettel Store", "n": "C85", "old": 6_290_000, "new": 6_410_000}
        proven = {"r": "Viettel Store", "n": "Y05", "old": 4_000_000,
                  "new": 4_200_000, "evidence": "explicit-black-both-scans"}
        with tempfile.TemporaryDirectory() as tmp:
            alerts_js, rises_js = Path(tmp) / "alerts.js", Path(tmp) / "rises.js"
            alerts_js.write_text("window.ALERTS = " + json.dumps([
                {"source": "market", "day": day, "items": [legacy, proven]}
            ]) + ";", encoding="utf-8")
            rises_js.write_text("window.RISE_AUTO = " + json.dumps([
                ["T1", "REALME", legacy["n"], legacy["old"], legacy["new"], day, 1.9, "Viettel Store"],
                ["T1", "VIVO", proven["n"], proven["old"], proven["new"], day, 5.0, "Viettel Store",
                 {"evidence": proven["evidence"]}],
            ]) + ";", encoding="utf-8")
            with (patch.object(alerts, "ALERTS_JS", alerts_js), patch.object(alerts, "RISES_JS", rises_js)):
                self.assertEqual(alerts.discard_unverified_market_rises(day), 2)
                self.assertEqual(alerts.load()[0]["items"], [proven])
                self.assertEqual(len(alerts.load_rises()), 1)

    def test_c85_false_legacy_alert_and_auto_rise_are_retracted(self):
        day = "2027-01-01"
        false_item = {"r": "TGDĐ", "n": "C85 Pro 8GB/256GB",
                      "old": 7_230_000, "new": 7_840_000}
        true_item = {"r": "TGDĐ", "n": "Redmi 17 5G 4GB/128GB",
                     "old": 6_490_000, "new": 7_490_000}
        with tempfile.TemporaryDirectory() as tmp:
            alerts_js, rises_js = Path(tmp) / "alerts.js", Path(tmp) / "rises.js"
            alerts_js.write_text("window.ALERTS = " + json.dumps([
                {"source": "tgdd-86", "day": day, "items": [false_item, true_item]}
            ]) + ";", encoding="utf-8")
            rises_js.write_text("window.RISE_AUTO = " + json.dumps([
                ["T1", "REALME", false_item["n"], false_item["old"], false_item["new"], day, 8.4, "TGDĐ"],
                ["T1", "XIAOMI", true_item["n"], true_item["old"], true_item["new"], day, 15.4, "TGDĐ"],
            ]) + ";", encoding="utf-8")
            with (patch.object(alerts, "ALERTS_JS", alerts_js), patch.object(alerts, "RISES_JS", rises_js)):
                self.assertEqual(alerts.discard_unverified_master_baselines(
                    day, {(false_item["n"], false_item["old"])}), 2)
                self.assertEqual(alerts.load()[0]["items"], [true_item])
                self.assertEqual(len(alerts.load_rises()), 1)

    def test_master_c85_fallback_red_is_not_historical_black_price(self):
        url = "https://www.thegioididong.com/dtdd/realme-c85-pro"
        old = {"model": "C85 Pro 8GB/256GB", "url": url, "status": "active",
               "rrp": 7_230_000, "red": 7_230_000}
        new = {"model": old["model"], "url": url, "status": "active",
               "rrp": 7_840_000, "red": 6_680_000}
        self.assertFalse(scan_tgdd.black_price_rise(old, new))
        old["red"] = 6_530_000
        self.assertTrue(scan_tgdd.black_price_rise(old, new))
        new["url"] += "-other-sku"
        self.assertFalse(scan_tgdd.black_price_rise(old, new))

    def test_windows_fpt_row_without_black_proof_does_not_break_market_snapshot(self):
        imported = {"r": "FPT Shop", "n": "A18", "u": "https://fptshop.com.vn/a18?sku=1",
                    "p": 6_490_000, "o": 7_190_000}
        saved = scan_market.market_last_snapshot("2027-01-01", "10:00", [imported])
        self.assertEqual(saved["black_verified"],
                         {"FPT Shop|https://fptshop.com.vn/a18?sku=1|A18": False})

    def test_market_rerun_discards_unverified_legacy_tgdd_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            alerts_js = Path(tmp) / "alerts.js"
            rises_js = Path(tmp) / "rises.js"
            legacy = [{"source": "market", "day": "2027-01-01", "at": "09:00",
                       "items": [{"r": "TGDĐ", "b": "OPPO", "n": "Reno16 Pro",
                                  "old": 26_480_000, "new": 26_970_000}]}]
            with (patch.object(alerts, "ALERTS_JS", alerts_js),
                  patch.object(alerts, "RISES_JS", rises_js),
                  patch.object(alerts, "load", return_value=legacy),
                  patch.object(alerts, "filter_unregistered_rises", return_value=[])):
                alerts.record("market", "2027-01-01", "12:00", [])
            saved = json.loads(alerts_js.read_text(encoding="utf-8").split("=", 1)[1].strip().rstrip(";"))
            self.assertEqual(saved[-1]["items"], [])

    def test_market_rise_requires_two_explicit_black_prices_and_live_tgdd_url(self):
        url = "https://www.thegioididong.com/dtdd/oppo-reno16-pro"
        old = scan_market.row("TGDĐ", "OPPO", "Reno16 Pro", url, 23_350_000, 25_990_000)
        new = scan_market.row("TGDĐ", "OPPO", "Reno16 Pro", url, 23_350_000, 26_480_000)
        key = "TGDĐ|" + url + "|Reno16 Pro"
        previous = {"prices": {key: old["o"]}, "black_verified": {key: True}}
        self.assertEqual(len(scan_market.market_rise_candidates(
            [new], previous, {}, {"/dtdd/oppo-reno16-pro": 26_480_000})), 1)
        self.assertEqual(scan_market.market_rise_candidates(
            [new], previous, {}, {"/dtdd/oppo-reno16-pro": 26_970_000}), [])
        self.assertEqual(scan_market.market_rise_candidates(
            [new], previous, {"/dtdd/oppo-reno16-pro": 26_480_000},
            {"/dtdd/oppo-reno16-pro": 26_480_000}), [])  # PDP already covers Master
        self.assertEqual(scan_market.market_rise_candidates(
            [new], {"prices": {key: old["o"]}}, {},
            {"/dtdd/oppo-reno16-pro": 26_480_000}), [])  # legacy baseline lacks proof
        missing_black = scan_market.row("TGDĐ", "OPPO", "Reno16 Pro", url,
                                        23_350_000, 0)
        self.assertFalse(missing_black["black_verified"])
        self.assertEqual(scan_market.market_rise_candidates(
            [new], {"prices": {key: missing_black["o"]},
                    "black_verified": {key: False}}, {},
            {"/dtdd/oppo-reno16-pro": 26_480_000}), [])
        self.assertEqual(scan_market.market_rise_candidates(
            [missing_black], previous, {}, {"/dtdd/oppo-reno16-pro": 26_480_000}), [])

    def test_true_rises_not_blocked_by_ram_rom_or_cross_brand_collision(self):
        # Exact real-world cases from 2026-12-01 where RRP rose on TGDĐ:
        # - Find X9s 12GB/512GB (26.99M -> 31.99M) collided with Galaxy Z Flip8 5G 12GB/256GB (31.99M)
        # - Find X9s 12GB/256GB (24.99M -> 29.99M) collided with S26 5G 12GB/256GB (29.99M)
        # - A6c 4GB/128GB (5.69M -> 7.09M) collided with A6x 4GB/128GB (7.09M)
        # - A6c 4GB/64GB (4.69M -> 5.69M) collided with A6c 4GB/128GB (5.69M) and A17 4GB/128GB (5.69M)
        base_rrp = {
            "Find X9s 12GB/512GB": 26990000,
            "Find X9s 12GB/256GB": 24990000,
            "Galaxy Z Flip8 5G 12GB/256GB": 31990000,
            "S26 5G 12GB/256GB": 29990000,
            "A6x 4GB/128GB": 7090000,
            "A6c 4GB/128GB": 5690000,
            "A6c 4GB/64GB": 4690000,
            "A17 4GB/128GB": 5690000,
            "Redmi 15 5G 4GB/128GB": 5690000,
        }
        items = [
            {"r": "TGDĐ", "n": "Find X9s 12GB/512GB", "old": 26990000, "new": 31990000},
            {"r": "TGDĐ", "n": "Find X9s 12GB/256GB", "old": 24990000, "new": 29990000},
            {"r": "TGDĐ", "n": "A6c 4GB/128GB", "old": 5690000, "new": 7090000},
            {"r": "TGDĐ", "n": "A6c 4GB/64GB", "old": 4690000, "new": 5690000},
        ]
        with (patch.object(alerts, "load_base_rrp_map", return_value=base_rrp),
              patch.object(alerts, "load_rises", return_value=[])):
            cleaned = alerts.filter_unregistered_rises(items)
        got = {x["n"] for x in cleaned}
        self.assertEqual(
            got,
            {"Find X9s 12GB/512GB", "Find X9s 12GB/256GB", "A6c 4GB/128GB", "A6c 4GB/64GB"},
        )

    def test_same_day_rerun_preserves_alerts_and_deduplicates_rises(self):
        base_rrp = {
            "Find X9s 12GB/512GB": 26990000,
            "A6x 4GB/128GB": 7090000,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            alerts_js = tmp_path / "alerts.js"
            rises_js = tmp_path / "rises.js"
            with (patch.object(alerts, "ALERTS_JS", alerts_js),
                  patch.object(alerts, "RISES_JS", rises_js),
                  patch.object(alerts, "load_base_rrp_map", return_value=base_rrp)):
                # First run of the day at 00:41 catches rises
                first_items = [
                    {"r": "TGDĐ", "n": "Find X9s 12GB/512GB", "old": 26990000, "new": 31990000},
                    {"r": "TGDĐ", "n": "A6x 4GB/128GB", "old": 7090000, "new": 7990000},
                ]
                alerts.record("tgdd-86", "2026-12-01", "00:41", first_items)
                # Second run of the same day at 08:01 sees the same rises again
                alerts.record("tgdd-86", "2026-12-01", "08:01", [dict(x) for x in first_items])
                # Third run of market with empty items (after market_last.json updated)
                alerts.record("market", "2026-12-01", "00:51", [
                    {"r": "CellphoneS", "b": "OPPO", "n": "OPPO Find X9s 12GB 512GB", "old": 26990000, "new": 31990000,
                     "evidence": "explicit-black-both-scans"}
                ])
                alerts.record("market", "2026-12-01", "08:18", [])

                saved_alerts = alerts.load()
                saved_rises = alerts.load_rises()

            tgdd_entry = [e for e in saved_alerts if e["source"] == "tgdd-86" and e["day"] == "2026-12-01"][0]
            mkt_entry = [e for e in saved_alerts if e["source"] == "market" and e["day"] == "2026-12-01"][0]
            self.assertEqual(len(tgdd_entry["items"]), 2, "Second scan on same day must not wipe today's tgdd-86 alerts")
            self.assertEqual(len(mkt_entry["items"]), 1, "Later empty market scan on same day must not wipe today's market alerts")
            self.assertEqual(len(saved_rises), 3, "rises.js must deduplicate across same-day reruns")

    def test_tracks_all_market_models_and_rejects_flapping_rises(self):
        base_rrp = {"A6x 4GB/128GB": 7090000}
        # Historical market max prices before 2026-12-01
        mkt_max = {
            ("CellphoneS", "OPPO", frozenset(alerts._norm_tokens("OPPO A6t 4GB 128GB"))): 7090000,
            ("Viettel Store", "VIVO", frozenset(alerts._norm_tokens("Vivo Y03T 4GB 64GB"))): 2940000,
            # Redmi Note 13 Pro Plus already hit 10.99M earlier -> flapping, not a real new rise
            ("CellphoneS", "XIAOMI", frozenset(alerts._norm_tokens("Xiaomi Redmi Note 13 Pro Plus 5G 8GB 256GB"))): 10990000,
        }
        items = [
            {"r": "CellphoneS", "b": "OPPO", "n": "OPPO A6t 4GB 128GB", "old": 7090000, "new": 7990000},
            {"r": "Viettel Store", "b": "Vivo", "n": "Vivo Y03T 4GB 64GB", "old": 2940000, "new": 3990000},
            {"r": "CellphoneS", "b": "Xiaomi", "n": "Xiaomi Redmi Note 13 Pro Plus 5G 8GB 256GB", "old": 10780000, "new": 10990000},
        ]
        with (patch.object(alerts, "load_base_rrp_map", return_value=base_rrp),
              patch.object(alerts, "load_market_max_rrp_map", return_value=mkt_max),
              patch.object(alerts, "load_rises", return_value=[])):
            cleaned = alerts.filter_unregistered_rises(items, exclude_day="2026-12-01")
        got = {(x["b"], x["n"], x["old"], x["new"]) for x in cleaned}
        self.assertEqual(
            got,
            {
                ("OPPO", "A6t 4GB/128GB", 7090000, 7990000),
                ("VIVO", "Y03T 4GB/64GB", 2940000, 3990000),
            },
        )

    def test_crawl_only_sku_recovery_to_historical_max_rrp_is_not_reported_as_new_rise(self):
        # Xiaomi 17 Ultra 5G 16GB/512GB was removed from Master List (data.js), had RRP 39.99M -> 47.99M in Nov,
        # dipped to 33.69M during clearance, and returned to 47.99M on 2026-12-28.
        fake_scans_js = 'window.SCANS = ' + json.dumps([
            {"date": "19-Oct", "scanned_at": "2026-10-19 20:00", "rows": [{"model": "Xiaomi 17 Ultra 5G 16GB/512GB", "rrp": 39990000}]},
            {"date": "20-Nov", "scanned_at": "2026-11-20 20:00", "rows": [{"model": "Xiaomi 17 Ultra 5G 16GB/512GB", "rrp": 47990000}]},
            {"date": "25-Dec", "scanned_at": "2026-12-25 23:12", "rows": [{"model": "Xiaomi 17 Ultra 5G 16GB/512GB", "rrp": 32730000}]},
            {"date": "28-Dec", "scanned_at": "2026-12-28 09:52", "rows": [{"model": "Xiaomi 17 Ultra 5G 16GB/512GB", "rrp": 47990000}]},
        ]) + ';'
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / "scans.js").write_text(fake_scans_js, encoding="utf-8")
            (tmp_dir / "data.js").write_text('window.BASE = {"rows": []};', encoding="utf-8")
            with (patch.object(alerts, "DATA_DIR", tmp_dir),
                  patch.object(alerts, "BASE_JS", tmp_dir / "data.js"),
                  patch.object(alerts, "load_rises", return_value=[
                      ["T11", "XIAOMI", "Xiaomi 17 Ultra 5G 16GB/512GB", 39990000, 47990000, "2026-11-17", 20.0, "TGDĐ"]
                  ])):
                cleaned = alerts.filter_unregistered_rises(
                    [{"r": "TGDĐ", "n": "Xiaomi 17 Ultra 5G 16GB/512GB", "old": 33690000, "new": 47990000}],
                    exclude_day="2026-12-28",
                )
        self.assertEqual(cleaned, [])


if __name__ == "__main__":
    unittest.main()
