"""Verify PDP PMH for category cards and variants absent from the main scan."""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

import scan_tgdd


ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "data" / "variant_pmh_live.js"
VN = ZoneInfo("Asia/Ho_Chi_Minh")


def read_js(path: Path, name: str) -> dict:
    source = path.read_text(encoding="utf-8-sig")
    match = re.search(r"window\." + name + r"\s*=\s*(\{.*\});", source, re.S)
    if not match:
        raise ValueError(f"{path} lacks window.{name}")
    return json.loads(match.group(1))


def check_variant(variant: dict) -> dict:
    url = variant["url"]
    slug = url.rsplit("/", 1)[-1]
    result = {"url": url, "status": "unverified", "pmh": None,
              "rrp": None, "red": None, "choice": None, "banner": None,
              "rule": None, "checked_at": None, "reason": None}
    for attempt in range(2):
        result["checked_at"] = datetime.now(VN).isoformat(timespec="seconds")
        try:
            fresh = f"https://www.thegioididong.com{url}?_={time.time_ns()}"
            response = scan_tgdd.http_get(fresh)
            if response.status_code != 200:
                result["reason"] = f"http_{response.status_code}"
                continue
            response.encoding = "utf-8"
            soup = BeautifulSoup(response.text, "html.parser")
            canonical = scan_tgdd.slug_from_soup(soup)
            if not canonical or canonical.lower() != slug.lower():
                result["reason"] = "canonical_mismatch_or_missing"
                continue
            parsed = scan_tgdd.parse_page(response.text, expected_slug=slug)
            if parsed.get("status") != "active":
                result["reason"] = parsed.get("debug") or parsed.get("status", "no_price")
                continue
            parsed = scan_tgdd.enforce_domain_invariants({**parsed, "model": variant["name"]})
            if parsed["status"] != "active":
                result["reason"] = parsed["status"]
                continue
            result.update(status="active", pmh=parsed["pmh"], rrp=parsed["rrp"],
                          red=parsed["red"], choice=parsed["choice"],
                          banner=parsed["banner"], rule=parsed["rule"], reason=None)
            return result
        except Exception as error:
            result["reason"] = type(error).__name__
        if attempt == 0:
            time.sleep(1)
    return result


def main() -> None:
    latest = read_js(ROOT / "data" / "latest.js", "LATEST")
    weekly = read_js(ROOT / "data" / "sales_weekly.js", "SALES_WEEKLY")
    snapshot = weekly["snapshots"][-1]
    targets = [row for row in [*snapshot["rows"], *snapshot["variants"]]
               if row["pmh"] is None]
    if len({v["url"] for v in targets}) != len(targets):
        raise ValueError("duplicate variant URL")
    rows = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = [pool.submit(check_variant, variant) for variant in targets]
        for job in as_completed(jobs):
            rows.append(job.result())
    rows.sort(key=lambda row: row["url"])
    payload = {"version": 1, "scanned_at": latest["scanned_at"],
               "run_id": latest.get("run_id"), "weekly_at": snapshot["scannedAt"],
               "target_count": len(targets), "rows": rows}
    OUTPUT.write_text("/* Verified PMH for exact secondary SKU URLs. */\n"
                      "window.VARIANT_PMH_LIVE = " + json.dumps(payload, ensure_ascii=False,
                      separators=(",", ":")) + ";\n", encoding="utf-8")
    verified = sum(row["status"] == "active" for row in rows)
    positive = sum(row["status"] == "active" and row["pmh"] > 0 for row in rows)
    print(f"Category SKU PMH: {len(targets)} checked, {verified} verified, "
          f"{positive} positive; {len(targets)-verified} unresolved.", flush=True)


if __name__ == "__main__":
    main()
