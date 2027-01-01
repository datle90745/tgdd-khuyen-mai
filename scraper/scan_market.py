"""Quét giá điện thoại toàn thị trường (tab "Toàn thị trường" của web) — chỉ để tham khảo.

Lấy từ trang danh sách của 4 nhà bán lẻ, chỉ 6 hãng đang theo dõi
(Apple, Samsung, OPPO, Xiaomi gồm Redmi/POCO, Vivo, Realme):
  - TGDĐ:          POST /Category/FilterProductBox?c=42&pi=N (20 máy/trang)
  - CellphoneS:    GraphQL api.cellphones.com.vn, danh mục 3, chỉ hàng đang bán (stock 46)
  - FPT Shop:      mở /dien-thoai/<hãng> bằng trình duyệt thật (FPT chặn kết nối từ máy chủ)
  - Viettel Store: POST /Site/_Sys/GetUserControlAsync.aspx (CatID=010001)
Mỗi máy ghi: giá gốc (giá gạch), giá online (giá bán), giá trị KM = giá gốc − giá online.
Lưu data/market.js (window.MARKET), giữ tối đa KEEP_SCANS đợt gần nhất; quét lại trong
cùng ngày thì ghi đè đợt của ngày đó.
"""
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

import alerts

ROOT = Path(__file__).resolve().parent.parent
MARKET_JS = ROOT / "data" / "market.js"
MARKET_LATEST_JS = ROOT / "data" / "market_latest.js"
LAST_JSON = ROOT / "data" / "market_last.json"  # giá lần quét trước, chỉ dùng để dò tăng giá
KEEP_SCANS = 20
TGDD_NAME = "TGD\u0110"
KM_NAME = "Khuy\u1ebfn m\u00e3i"

CF_PROXY_URL = os.environ.get("CF_PROXY_URL", "").rstrip("/")
CF_PROXY_TOKEN = os.environ.get("CF_PROXY_TOKEN", "")
ERP_PORTAL_COOKIE = os.environ.get("ERP_PORTAL_COOKIE", "").strip()
FPT_BATCH_ID = os.environ.get("FPT_BATCH_ID", "").strip()
_FPT_HTTP_BLOCKED_BRANDS = set()
# Trình duyệt cho FPT: có màn hình ảo (xvfb-run) thì để hiện, chạy máy thường thì ẩn.
HEADLESS = os.environ.get("DISPLAY", "") == ""
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

BRANDS = [  # (tên hiển thị, các từ nhận diện trong tên/hãng)
    ("Apple", ("apple", "iphone")),
    ("Samsung", ("samsung", "galaxy")),
    ("OPPO", ("oppo",)),
    ("Xiaomi", ("xiaomi", "redmi", "poco")),
    ("Vivo", ("vivo",)),
    ("Realme", ("realme",)),
]


def brand_of(*texts):
    text = " ".join(t or "" for t in texts).lower()
    for name, words in BRANDS:
        if any(re.search(rf"\b{w}\b", text) for w in words):
            return name
    return None


def money(text):
    """Giá dạng chữ hiển thị trên trang, ví dụ '45.490.000 ₫' -> 45490000."""
    if not text:
        return 0
    m = re.search(r"(\d{1,3}(?:[.,]\d{3})+|\d+)", str(text))
    if not m:
        return 0
    digits = re.sub(r"[^0-9]", "", m.group(1))
    val = int(digits) if digits else 0
    return val if val <= 200_000_000 else 0


def num(value):
    """Số dạng 3.899e+07 / 6490000.0 / 6490000 -> int."""
    try:
        val = int(round(float(value)))
        return val if val <= 200_000_000 else 0
    except (TypeError, ValueError):
        return 0


def request(method, url, *, headers=None, data=None, json_body=None, timeout=40):
    """Gửi thẳng; nếu lỗi mạng/bị chặn thì đi qua Cloudflare Worker (nếu có cấu hình)."""
    headers = {"User-Agent": UA, "Accept-Language": "vi-VN,vi;q=0.9", **(headers or {})}
    body = json.dumps(json_body) if json_body is not None else data
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    errors = []
    for via_proxy in (False, True):
        if via_proxy and not (CF_PROXY_URL and CF_PROXY_TOKEN):
            break
        try:
            if via_proxy:
                resp = requests.request(method, f"{CF_PROXY_URL}/fetch?url={quote(url, safe='')}",
                                        headers={**headers, "X-Proxy-Token": CF_PROXY_TOKEN},
                                        data=body, timeout=timeout)
            else:
                resp = requests.request(method, url, headers=headers, data=body, timeout=(10, timeout))
            resp.raise_for_status()
            resp.encoding = "utf-8"
            return resp
        except Exception as error:
            errors.append(f"{'proxy' if via_proxy else 'direct'}: {error}")
    raise RuntimeError("; ".join(errors))


def row(retailer, brand, name, url, price, orig, kind=KM_NAME):
    black_verified = bool(orig and orig > price)
    orig = orig if black_verified else price
    return {"r": retailer, "b": brand, "n": " ".join(name.split()), "u": url,
            "p": price, "o": orig, "k": kind, "black_verified": black_verified}


TGDD_SOURCES = [
    ("https://www.thegioididong.com/dtdd", None),
    ("https://www.thegioididong.com/dtdd-apple-iphone", "Apple"),
    ("https://www.thegioididong.com/dtdd-samsung", "Samsung"),
    ("https://www.thegioididong.com/dtdd-oppo", "OPPO"),
    ("https://www.thegioididong.com/dtdd-xiaomi", "Xiaomi"),
    ("https://www.thegioididong.com/dtdd-vivo", "Vivo"),
    ("https://www.thegioididong.com/dtdd-realme", "Realme"),
    ("https://www.thegioididong.com/dtdd-honor", "Honor"),
    ("https://www.thegioididong.com/dtdd?p=duoi-2-trieu", None),
    ("https://www.thegioididong.com/dtdd?p=tu-2-4-trieu", None),
    ("https://www.thegioididong.com/dtdd?p=tu-4-7-trieu", None),
    ("https://www.thegioididong.com/dtdd?p=tu-7-13-trieu", None),
    ("https://www.thegioididong.com/dtdd?p=tu-13-20-trieu", None),
    ("https://www.thegioididong.com/dtdd?p=tren-20-trieu", None),
]


def scan_tgdd():
    rows, seen = [], set()

    # 1. Cào toàn bộ danh mục TGDĐ (trang chủ dtdd, brand hubs, và các bộ lọc phân khúc giá)
    print("  TGDĐ: Đang quét danh mục toàn thị trường (trang dtdd + brand tabs + phân khúc giá)...", flush=True)
    unseen_variants = []
    for url, b_hint in TGDD_SOURCES:
        try:
            resp = request("GET", url, headers={"Referer": "https://www.thegioididong.com/dtdd"})
            html = resp.text
            parts = html.split('<div data-product-code="')
            for p in parts[1:]:
                link_m = re.search(r'href="(/dtdd/[^"?#]+)"', p)
                if not link_m:
                    continue
                href = link_m.group(1).split("?")[0]
                name_m = re.search(r'<img [^>]*alt="([^"]+)"', p) or re.search(r'<a[^>]*title="([^"]+)"', p)
                base_name = re.sub(r"^Điện thoại\s+", "", name_m.group(1) if name_m else "", flags=re.I).strip()
                brand = brand_of(b_hint, base_name)
                
                # Bắt các biến thể RAM/ROM trong cùng thẻ card
                variant_links = re.findall(r'<a[^>]*href="(/dtdd/[^"?#]+)"[^>]*>([0-9]+\s*(?:GB|TB))</a>', p)
                for v_href, v_cap in variant_links:
                    v_clean = v_href.split("?")[0]
                    if v_clean not in seen and v_clean != href:
                        unseen_variants.append((v_clean, base_name, brand, v_cap))

                if href in seen or not brand or not base_name:
                    continue
                price_m = re.search(r'<a[^>]*class="[^"]*text-red-7[^"]*"[^>]*><span>([0-9.,]+)[^<]*</span>', p)
                del_m = re.search(r'<del[^>]*>([0-9.,]+)[^<]*</del>', p)
                price = money(price_m.group(1)) if price_m else 0
                orig = money(del_m.group(1)) if del_m else 0
                if price <= 0:
                    continue
                seen.add(href)
                rows.append(row(TGDD_NAME, brand, base_name, "https://www.thegioididong.com" + href,
                                price, orig, KM_NAME))
            time.sleep(0.3)
        except Exception as e:
            print(f"    Lỗi cào URL {url}: {e}", flush=True)

    # 2. Bo sung toan bo SKU Master List tu latest.js cho TGDD
    latest_file = ROOT / "data" / "latest.js"
    if latest_file.exists():
        try:
            l_txt = latest_file.read_text(encoding="utf-8")
            lm = re.search(r'window\.LATEST\s*=\s*(\{.*?\});', l_txt, re.DOTALL)
            if lm:
                latest_data = json.loads(lm.group(1))
                focus_at = datetime.fromisoformat(latest_data["scanned_at"])
                age_seconds = (datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")) - focus_at).total_seconds()
                run_id = os.environ.get("GITHUB_RUN_ID")
                if not -60 <= age_seconds <= 600:
                    raise ValueError("latest.js khong phai du lieu moi cua luot quet nay")
                if run_id and latest_data.get("run_id") != run_id:
                    raise ValueError("latest.js thuoc luot GitHub Actions khac")
                b_map = {}
                data_file = ROOT / "data" / "data.js"
                if data_file.exists():
                    d_txt = data_file.read_text(encoding="utf-8")
                    dm = re.search(r'window\.BASE\s*=\s*(\{.*?\});', d_txt, re.DOTALL)
                    if dm:
                        base_data = json.loads(dm.group(1))
                        for br in base_data.get("rows", []):
                            b_map[br.get("model")] = br.get("brand")
                links_map = {}
                links_file = ROOT / "data" / "links.js"
                if links_file.exists():
                    lk_txt = links_file.read_text(encoding="utf-8")
                    lkm = re.search(r'window\.LINKS\s*=\s*(\{.*?\});', lk_txt, re.DOTALL)
                    if lkm:
                        links_map = json.loads(lkm.group(1))
                for lr in latest_data.get("rows", []):
                    if (lr.get("status") != "active" or
                            not isinstance(lr.get("rrp"), int) or
                            not isinstance(lr.get("red"), int) or
                            lr["rrp"] <= 0 or lr["red"] <= 0):
                        continue
                    u = lr.get("url") or links_map.get(lr.get("model")) or ""
                    u_key = u.replace("https://www.thegioididong.com", "").split("?")[0] if u else lr.get("model")
                    if u_key not in seen:
                        seen.add(u_key)
                        brand = b_map.get(lr.get("model")) or brand_of("", lr.get("model"))
                        m_name = lr.get("model") if brand and lr.get("model", "").startswith(brand) else f"{brand} {lr.get('model')}".strip()
                        p = lr.get("red") or lr.get("rrp") or 0
                        o = lr.get("rrp") or lr.get("red") or 0
                        k = "Flash Sale Online" if lr.get("rule") == "flash_chon1" else KM_NAME
                        rows.append(row(TGDD_NAME, brand, m_name, u, p, o, k))
        except Exception as e:
            print(f"  Loi bo sung Master List vao TGDD: {e}", flush=True)

    print(f"  TGDĐ: Đã thu thập {len(rows)} sản phẩm.", flush=True)
    return rows

CPS_QUERY = """query { products(filter:{static:{categories:["3"],province_id:30,stock:{from:0},
 filter_price:{from:0,to:200000000}},dynamic:{}}, page:%d, size:100,
 sort:[{view:desc}]) { general{ name url_path manufacturer } filterable{ price special_price } } }"""


def scan_cellphones():
    rows = []
    for page in range(1, 15):
        data = request("POST", "https://api.cellphones.com.vn/v2/graphql/query",
                       json_body={"query": CPS_QUERY % page, "variables": {}}).json()
        items = (data.get("data") or {}).get("products") or []
        for it in items:
            g, f = it.get("general") or {}, it.get("filterable") or {}
            name = re.sub(r"\s*\|.*$", "", g.get("name") or "")
            brand = brand_of(g.get("manufacturer"), name)
            orig, special = num(f.get("price")), num(f.get("special_price"))
            price = special if special else orig
            if brand and price:
                rows.append(row("CellphoneS", brand, name, "https://cellphones.com.vn/" + (g.get("url_path") or ""),
                                price, orig))
        if len(items) < 100:
            break
        time.sleep(1)
    return rows


FPT_BRAND_PAGES = ["apple-iphone", "samsung", "oppo", "xiaomi", "vivo", "realme"]


# Bóc từng thẻ sản phẩm ngay trên giao diện: tên ở <h3> hoặc aria-label (chứa dung lượng),
# giá gạch ở .line-through, giá bán ở đoạn b1-semibold.
FPT_EXTRACT_JS = """() => {
  const money = s => +String(s || '').replace(/[^0-9]/g, '') || 0;
  const capRe = /\\b(128gb|256gb|512gb|1tb|2tb|64gb|32gb)\\b/i;
  return [...document.querySelectorAll('a[href^="/dien-thoai/"]')]
    .filter(a => a.querySelector('h3'))
    .map(a => {
      const h3 = a.querySelector('h3').textContent.trim();
      const aria = a.getAttribute('aria-label') || '';
      const title = a.getAttribute('title') || '';
      let name = h3;
      if (capRe.test(aria)) name = aria.trim();
      else if (capRe.test(title)) name = title.trim();
      return {
        n: name,
        u: a.getAttribute('href'),
        o: money((a.querySelector('.line-through') || {}).textContent),
        p: money((a.querySelector('p[class*="b1-semibold"]') || {}).textContent),
      };
    });
}"""

FPT_SHOW_ALL_JS = """async () => {
  const count = () => document.querySelectorAll('a[href^="/dien-thoai/"] h3').length;
  for (let i = 0; i < 10; i++) {
    const btn = [...document.querySelectorAll('button')]
      .find(b => /xem thêm/i.test(b.textContent) && b.offsetParent !== null);
    if (!btn) break;
    const before = count();
    btn.scrollIntoView({block: 'center'});
    btn.click();
    await new Promise(r => setTimeout(r, 2500));
    if (count() === before) break;
  }
  return count();
}"""


def parse_fpt_nextjs(html):
    """Trích xuất dữ liệu sản phẩm từ khối Next.js nhúng sẵn trong HTML của FPT Shop."""
    clean_html = html.replace(r'\"', '"')
    raw_items = []
    seen = set()
    for m in re.finditer(r'"currentPrice":(\d+)', clean_html):
        pos = m.start()
        start = max(0, pos - 2500)
        back = clean_html[start:pos]
        slug_matches = list(re.finditer(r'"slug":"(dien-thoai/[^"]+)"', back))
        if not slug_matches:
            continue
        raw_slug = slug_matches[-1].group(1)
        base_slug = raw_slug.split("?")[0]
        sku_m = re.search(r'sku=(\d+)', raw_slug)
        sku = sku_m.group(1) if sku_m else ""
        after = back[slug_matches[-1].start():]
        orig_m = re.findall(r'"originalPrice":(\d+)', after)
        orig = int(orig_m[-1]) if orig_m else 0
        before = back[:slug_matches[-1].start()]
        names = re.findall(r'"(?:displayName|name)":"([^"]{3,80})"', before)
        name = names[-1] if names else base_slug.split("/")[-1]
        norm_name = " ".join(name.split())
        dedup_key = f"{base_slug}|{norm_name}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        url = f"https://fptshop.com.vn/{base_slug}?sku={sku}" if sku else f"https://fptshop.com.vn/{base_slug}"
        raw_items.append({
            "n": norm_name,
            "u": url,
            "p": int(m.group(1)),
            "o": orig,
            "slug": base_slug,
        })
    cap_re = re.compile(r'\b(128gb|256gb|512gb|1tb|2tb|64gb|32gb)\b', re.IGNORECASE)
    slugs_with_cap = {it["slug"] for it in raw_items if cap_re.search(it["n"])}
    by_model = {}
    for it in raw_items:
        if it["slug"] in slugs_with_cap and not cap_re.search(it["n"]):
            continue
        norm_key = it["n"].lower()
        canonical_url = it["u"].split("?")[0]
        canonical_url = re.sub(r"-5g-256gb$", "", canonical_url)
        cur = by_model.get(norm_key)
        if cur is None:
            by_model[norm_key] = {"n": it["n"], "u": canonical_url, "p": it["p"], "o": it["o"]}
        else:
            if it["o"] > cur["o"] or (it["o"] == cur["o"] and len(canonical_url) < len(cur["u"])):
                by_model[norm_key] = {"n": it["n"], "u": canonical_url, "p": it["p"], "o": it["o"]}
    return list(by_model.values())


def fpt_rows_via_http():
    """Tải nhanh danh mục FPT Shop bằng HTTP request (qua Cloudflare proxy nếu có).
    Cực nhanh (1-2s/trang), không tốn RAM và tránh tải nặng Playwright."""
    global _FPT_HTTP_BLOCKED_BRANDS
    _FPT_HTTP_BLOCKED_BRANDS = set()
    rows, seen = [], set()
    fpt_headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": "https://fptshop.com.vn/",
        "sec-ch-ua": '"Chromium";v="138", "Not?A_Brand";v="8", "Google Chrome";v="138"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": "same-origin",
        "upgrade-insecure-requests": "1",
    }
    for slug in FPT_BRAND_PAGES:
        url = f"https://fptshop.com.vn/dien-thoai/{slug}"
        items = []
        for attempt in range(2):
            try:
                resp = request("GET", url, headers=fpt_headers, timeout=20)
                if resp.status_code == 200 and "currentPrice" in resp.text:
                    items = parse_fpt_nextjs(resp.text)
                    if items:
                        break
            except Exception as e:
                if attempt == 1:
                    if str(e).count("403") >= 2:
                        _FPT_HTTP_BLOCKED_BRANDS.add(slug)
                    print(f"  FPT HTTP {slug} không thành công: {e}", flush=True)
                time.sleep(2)
        print(f"  FPT HTTP {slug}: {len(items)} máy", flush=True)
        for it in items:
            brand = brand_of(it["n"], it["u"])
            if not brand or not it["p"] or it["u"] in seen:
                continue
            seen.add(it["u"])
            rows.append(row("FPT Shop", brand, it["n"], it["u"], it["p"], it["o"]))
        time.sleep(1)
    return rows


def fpt_rows_via_browser():
    """FPT chặn mọi kết nối từ máy chủ bằng trang kiểm tra chống bot ("Just a moment").
    Mở bằng trình duyệt thật một lần để lấy cookie hợp lệ, kèm stealth script chống phát hiện
    automation, rồi tải 6 trang hãng."""
    from playwright.sync_api import sync_playwright

    rows, seen, failed = [], set(), []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=HEADLESS, args=[
            "--disable-blink-features=AutomationControlled", "--no-sandbox",
            "--disable-infobars", "--disable-dev-shm-usage"])
        context = browser.new_context(user_agent=UA, locale="vi-VN",
                                      timezone_id="Asia/Ho_Chi_Minh",
                                      viewport={"width": 1366, "height": 900})
        page = context.new_page()
        page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            window.chrome = { runtime: {} };
            Object.defineProperty(navigator, 'languages', { get: () => ['vi-VN', 'vi', 'en-US', 'en'] });
            Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
        """)

        passed = False
        for attempt in range(2):
            try:
                page.goto("https://fptshop.com.vn/dien-thoai/samsung",
                          wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector('a[href^="/dien-thoai/"] h3', timeout=15000)
                passed = True
                break
            except Exception as error:
                print(f"  FPT vượt trang kiểm tra lần {attempt + 1}: "
                      f"{page.title()[:40]} | {str(error)[:80]}", flush=True)
                page.wait_for_timeout(3000)
        if not passed:
            browser.close()
            raise RuntimeError("không vượt được trang kiểm tra chống bot của FPT")

        for slug in FPT_BRAND_PAGES:
            items = []
            for attempt in range(2):
                try:
                    page.goto(f"https://fptshop.com.vn/dien-thoai/{slug}",
                              wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_selector('a[href^="/dien-thoai/"] h3', timeout=15000)
                    page.evaluate(FPT_SHOW_ALL_JS)
                    items = page.evaluate(FPT_EXTRACT_JS)
                except Exception as error:
                    print(f"  FPT {slug} lần {attempt + 1}: [{page.title()[:40]}] "
                          f"{str(error)[:80]}", flush=True)
                if items:
                    break
                page.wait_for_timeout(3000)
            print(f"  FPT Browser {slug}: {len(items)} máy", flush=True)
            if not items:
                failed.append(slug)
            for it in items:
                url_full = "https://fptshop.com.vn" + it["u"]
                brand = brand_of(it["n"], it["u"])
                if not brand or not it["p"] or url_full in seen:
                    continue
                seen.add(url_full)
                rows.append(row("FPT Shop", brand, it["n"], url_full, it["p"], it["o"]))
            page.wait_for_timeout(2000)
        browser.close()
    if failed:
        print(f"  FPT Browser không đọc được trang: {', '.join(failed)}", flush=True)
    return rows


def _parse_erp_portal_deals(deals, now=None):
    now = now or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    rows, seen = [], set()
    for it in deals:
        if it.get("category") != "Điện thoại":
            continue
        # HTTP 200 only proves the API responded now. Each deal must itself
        # have been scraped recently or the API can serve last month's prices.
        try:
            scraped_at = datetime.fromisoformat(str(it.get("scraped_at") or ""))
            if scraped_at.tzinfo is None:
                scraped_at = scraped_at.replace(tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
            age_seconds = (now - scraped_at).total_seconds()
        except (TypeError, ValueError):
            continue
        if not -60 <= age_seconds <= 3 * 60 * 60:
            continue
        p = int(it.get("sale_price") or 0)
        o = int(it.get("original_price") or 0)
        u = it.get("url") or ""
        name = (it.get("name") or "").strip()
        brand = brand_of(name, u) or it.get("brand") or "Khác"
        if not u or not p or u in seen:
            continue
        seen.add(u)
        rows.append(row("FPT Shop", brand, name, u, p, o, it.get("promo_type") or KM_NAME))
    return rows


def fpt_rows_via_erp_api():
    """Tải dữ liệu FPT Shop từ API nội bộ promotion.erp-portal.vn nếu có ERP_PORTAL_COOKIE."""
    cookie = ERP_PORTAL_COOKIE
    if not cookie:
        return []

    url = "https://promotion.erp-portal.vn/api/deals?retailer=FPT%20Shop"
    headers = {
        "User-Agent": UA,
        "Accept": "application/json",
        "Cookie": cookie if "auth" in cookie else f"auth-token={cookie}",
    }
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        deals = resp.json()
        rows = _parse_erp_portal_deals(deals)
        print(f"  FPT Retail Deal API: {len(rows)}/{len(deals)} bản ghi điện thoại còn mới.", flush=True)
        return rows
    print(f"  FPT ERP Portal trả về HTTP {resp.status_code}", flush=True)
    return []


def fpt_rows_via_local_batch(path=None, batch_id=None, now=None):
    """Nhan ket qua cao FPT do tac vu tren may Windows sinh ra (FPT chan IP trung tam du lieu
    nen GitHub khong tu cao duoc).

    SUA 25-11-2026: truoc day ham doi BAT BUOC co FPT_BATCH_ID, ma bien do chi duoc truyen khi
    NGUOI TA GOI TAY workflow (`inputs.fpt_batch_id`). Luot chay theo lich khong co no, nen
    dong 518-519 tra [] ngay lap tuc. Ket qua do duoc tren market.js:

        19-Nov FPT=0   20-Nov FPT=0   21-Nov FPT=0   22-Nov FPT=0
        23-Nov FPT=99  (dung hom co nguoi goi tay kem batch id)
        24-Nov FPT=0   25-Nov FPT=0

    Tuc la cot FPT chi co du lieu khi co nguoi ngoi goi tay - dung cai ma he thong tu dong
    phai khong can. Tac vu tren may van chay deu moi 3 tieng va van day fpt_live.json len,
    nhung khong luot tu dong nao dung toi.

    Nay batch_id la TUY CHON:
      - Co truyen (goi tay) -> van bat buoc khop dung, nhu cu.
      - Khong truyen (chay theo lich) -> nhan theo DO TUOI, la thu that su quan trong.
    Cua so tuoi 60 phut giu nguyen. Hai lich von da khop nhau: tac vu tren may chay luc
    00:00/03:00/.../21:00 gio VN, GitHub quet luc 00:05/03:05/... - cach nhau 5 phut.
    """
    batch_id = FPT_BATCH_ID if batch_id is None else batch_id
    path = path or ROOT / "data" / "fpt_live.json"
    try:
        snapshot = json.loads(Path(path).read_text(encoding="utf-8"))
        if batch_id and snapshot.get("batch_id") != batch_id:
            return []
        scanned_at = datetime.fromisoformat(snapshot["scanned_at"].replace("Z", "+00:00"))
        if scanned_at.tzinfo is None:
            return []
        age = ((now or datetime.now(timezone.utc)) - scanned_at).total_seconds()
        if not -60 <= age <= 60 * 60:
            return []
        rows = snapshot["rows"]
        if not isinstance(rows, list) or len(rows) < 80:
            return []
        seen, brands = set(), set()
        for item in rows:
            if (item.get("r") != "FPT Shop" or item.get("b") not in {"Apple", "Samsung", "OPPO", "Xiaomi", "Vivo", "Realme"}
                    or not isinstance(item.get("n"), str) or not item["n"].strip()
                    or not re.fullmatch(r"https://fptshop\.com\.vn/dien-thoai/[a-z0-9-]+(?:\?sku=[a-zA-Z0-9]+)?", item.get("u", ""))
                    or type(item.get("p")) is not int or type(item.get("o")) is not int
                    or not 0 < item["p"] <= item["o"] <= 200_000_000
                    or item["n"].casefold() in seen):
                return []
            seen.add(item["n"].casefold())
            brands.add(item["b"])
        if not {"Apple", "Samsung", "OPPO", "Xiaomi"}.issubset(brands):
            return []
        return rows
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def scan_fpt():
    """Chỉ lấy dữ liệu LIVE trong đợt quét này:
    1. Thử Retail Deal Crawler API nội bộ (promotion.erp-portal.vn) nếu có cookie/token.
    2. Thử HTTP NextJS request (nhanh, qua proxy nếu có cấu hình).
    3. Thử Playwright trình duyệt thật có stealth script.
    Nếu cả 3 cách live đều không đủ máy, đánh dấu nguồn FPT chưa xác minh.
    Không lấy file của lượt khác để lấp dữ liệu hiện tại."""

    # Windows machine reads FPT production API. The batch ID ties it to this run;
    # scheduled GitHub runs cannot silently reuse its old JSON.
    rows = fpt_rows_via_local_batch()
    if rows:
        print(f"  FPT production API qua Windows: {len(rows)} máy", flush=True)
        return rows

    # 1. Thử Retail Deal Crawler API nội bộ
    try:
        rows = fpt_rows_via_erp_api()
        if len(rows) >= 80:
            print(f"  FPT thành công qua Retail Deal API: {len(rows)} máy", flush=True)
            return rows
    except Exception as e:
        print(f"  FPT Retail Deal API không thành công: {e}", flush=True)

    # 2. Thử HTTP NextJS request trực tiếp / qua proxy (yêu cầu đủ >= 80 máy để tránh thiếu hãng)
    global _FPT_HTTP_BLOCKED_BRANDS
    _FPT_HTTP_BLOCKED_BRANDS = set()
    try:
        rows = fpt_rows_via_http()
        if len(rows) >= 80:
            print(f"  FPT thành công qua HTTP: {len(rows)} máy", flush=True)
            return rows
    except Exception as e:
        print(f"  FPT HTTP không thành công: {e}", flush=True)

    # On GitHub, multiple independent 403 responses from both routes are a
    # hard anti-bot block. A headless browser from the same runner cannot
    # recover enough brands and adds minutes before publishing TGDĐ results.
    if (os.environ.get("GITHUB_ACTIONS") == "true" and CF_PROXY_URL and
            len(_FPT_HTTP_BLOCKED_BRANDS) >= 3):
        raise RuntimeError("FPT Shop chặn từ GitHub ở cả đường trực tiếp lẫn Cloudflare; "
                           "không dùng dữ liệu cũ")

    # 3. Thử Playwright trình duyệt thật có stealth chống bot
    try:
        rows = fpt_rows_via_browser()
        if len(rows) >= 80:
            print(f"  FPT thành công qua Browser: {len(rows)} máy", flush=True)
            return rows
    except Exception as e:
        print(f"  FPT Browser không thành công: {e}", flush=True)

    # Không đoán số, không dùng số của lượt khác: để trống và báo lỗi nguồn.
    raise RuntimeError("FPT Shop chặn chống bot trong đợt này (không dùng dữ liệu cũ để tránh gây hiểu lầm)")


def scan_viettel():
    rows = []
    for page in range(1, 10):
        body = ("path=ProductList5Col2026&PaginationVisiable=0&CatID=010001&ManID=&Tags=&PageSize=100"
                f"&CurrentPage={page}&SpecOrder=DangHot&SpecFilter=&FeatureFilter=&PriceFrom=-1&PriceTo=-1&isHot=")
        html = request("POST", "https://viettelstore.vn/Site/_Sys/GetUserControlAsync.aspx",
                       headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                                "X-Requested-With": "XMLHttpRequest",
                                "Referer": "https://viettelstore.vn/dien-thoai"}, data=body).text
        cards = BeautifulSoup(html, "html.parser").select(".product-info-container")
        for card in cards:
            a = card.select_one("a[data-name]")
            if a is None:
                continue
            name = re.sub(r"^Điện thoại\s+", "", a.get("data-name", ""))
            brand = brand_of(name)
            price_el, old_el = card.select_one(".price"), card.select_one(".price-old")
            price = money(price_el.get_text()) if price_el else 0
            if brand and price:
                rows.append(row("Viettel Store", brand, name, "https://viettelstore.vn" + a.get("href", ""),
                                price, money(old_el.get_text()) if old_el else 0))
        if len(cards) < 100:
            break
        time.sleep(1)
    return rows


def tgdd_path(url):
    path = urlparse(url or "").path.lower().rstrip("/")
    return path if path.startswith("/") else "/" + path


def focus_black_prices(now):
    """URL Master luôn thuộc quét PDP; giá chỉ lấy từ lượt vừa hoàn tất."""
    master = {}
    try:
        with (ROOT / "scraper" / "products.csv").open(encoding="utf-8-sig", newline="") as file:
            master = {tgdd_path(r["url"]): None for r in csv.DictReader(file) if r.get("url")}
    except (OSError, KeyError):
        pass
    try:
        latest_text = (ROOT / "data" / "latest.js").read_text(encoding="utf-8-sig")
        m = re.search(r"window\.LATEST\s*=\s*(\{.*\});", latest_text, re.S)
        latest = json.loads(m.group(1))
        scan = json.loads((ROOT / "data" / "scans" /
                           f"scan_{now.date().isoformat()}.json").read_text(encoding="utf-8-sig"))
        at = datetime.fromisoformat(scan["scanned_at"])
        if (scan["scanned_at"] != latest["scanned_at"] or
                not -60 <= (now - at).total_seconds() <= 1200 or
                (os.environ.get("GITHUB_RUN_ID") and latest.get("run_id") != os.environ["GITHUB_RUN_ID"])):
            return master
        master.update({tgdd_path(r.get("url")): r["rrp"] for r in scan["rows"]
                       if r.get("status") == "active" and isinstance(r.get("rrp"), int) and
                       r["rrp"] > 0 and r.get("url")})
        return master
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return master


def catalog_black_prices():
    """Chỉ chấp nhận giá gạch duy nhất từ đầy đủ danh mục /dtdd, tỉnh Hà Nội."""
    api = "https://api.thegioididong.com/gw/bus-tgdd-tmdt/api/Cate/GetproductCateV2"
    prices, ids, urls = {}, set(), set()
    total = None
    try:
        for index in range(100):
            payload = {"pageIndex": index, "pageSize": 20, "provinceId": 1000,
                       "urlCate": "/dtdd", "cateId": "42", "sortType": 3, "filters": []}
            result = request("POST", api, json_body=payload,
                             headers={"Origin": "https://www.thegioididong.com",
                                      "Referer": "https://www.thegioididong.com/dtdd"}, timeout=25).json()
            data = result.get("data") if result.get("code") == 0 else None
            if not isinstance(data, dict) or not isinstance(data.get("products"), list) or \
                    not isinstance(data.get("totalProduct"), int) or \
                    not isinstance(data.get("remainingQuantity"), int):
                raise ValueError("invalid category response")
            if total is None:
                total = data["totalProduct"]
            if total <= 0 or total != data["totalProduct"] or not data["products"]:
                raise ValueError("catalog changed or empty page")
            for product in data["products"]:
                sku, url = str(product.get("id") or ""), tgdd_path(product.get("url"))
                if not sku.isdigit() or not url.startswith("/dtdd/") or sku in ids or url in urls:
                    raise ValueError("duplicate or invalid catalog card")
                ids.add(sku)
                urls.add(url)
                offered = [num(p.get("sysPrice")) for p in product.get("productPrices") or []
                           if p.get("isCanBuy") is True and num(p.get("price")) > 0]
                unique = {p for p in offered if p > 0}
                if len(unique) == 1:
                    prices[url] = unique.pop()
            if data["remainingQuantity"] == 0:
                if len(ids) != total:
                    raise ValueError(f"incomplete catalog: {len(ids)}/{total}")
                return prices
        raise ValueError("category pagination did not finish")
    except (RuntimeError, ValueError, KeyError, TypeError, AttributeError, requests.RequestException) as error:
        print(f"  TGDĐ: Không xác minh được giá đen danh mục cho cảnh báo: {error}", flush=True)
        return {}


def market_rise_candidates(rows, previous, focus_prices, catalog_prices):
    """Chỉ so hai giá đen thật; TGDĐ phải khớp thêm nguồn Hà Nội đúng URL."""
    prices = previous.get("prices") or {}
    verified = previous.get("black_verified") or {}
    rises = []
    for r in rows:
        if r.get("r") == "FPT Shop" or not r.get("black_verified"):
            continue
        key = r["r"] + "|" + r["u"] + "|" + r["n"]
        before = prices.get(key)
        if not verified.get(key) or not isinstance(before, int) or r["o"] <= before:
            continue
        evidence = "explicit-black-both-scans"
        if r["r"] == TGDD_NAME:
            url = tgdd_path(r["u"])
            if url in focus_prices:
                continue  # Master List đã được quét PDP và ghi cảnh báo riêng.
            if catalog_prices.get(url) != r["o"]:
                continue  # HTML khác vùng/cũ hoặc SKU phụ chưa đối chứng: không kết luận tăng.
            evidence = "catalog-hanoi-exact-url"
        rises.append({"r": r["r"], "b": r["b"], "n": r["n"],
                      "old": before, "new": r["o"], "u": r["u"], "evidence": evidence})
    return rises


def market_last_snapshot(day, at, rows):
    """Dữ liệu FPT nhập từ Windows có thể chưa có cờ bằng chứng giá đen."""
    key = lambda r: r["r"] + "|" + r["u"] + "|" + r["n"]
    return {"day": day, "at": at,
            "prices": {key(r): r["o"] for r in rows},
            "black_verified": {key(r): bool(r.get("black_verified")) for r in rows}}


def main():
    now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    rows, report = [], {}
    for name, fn in ((TGDD_NAME, scan_tgdd), ("CellphoneS", scan_cellphones),
                     ("Viettel Store", scan_viettel), ("FPT Shop", scan_fpt)):
        try:
            got = fn()
            if not got:
                raise RuntimeError("nguồn trả về 0 sản phẩm")
            rows += got
            report[name] = len(got)
            print(f"{name}: {len(got)} máy", flush=True)
        except Exception as error:  # một sàn lỗi không làm hỏng các sàn còn lại
            report[name] = f"lỗi: {error}"[:300]
            print(f"{name}: LỖI {error}", flush=True)
    if not rows:
        sys.exit("ERROR: không sàn nào đọc được, không lưu.")

    # Dò giá gốc tăng so với lần quét trước (bất kể ngày nào).
    today, label, at = now.date().isoformat(), alerts.day_label(now), now.strftime("%H:%M")
    previous = {}
    if LAST_JSON.exists():
        previous = json.loads(LAST_JSON.read_text(encoding="utf-8-sig"))
    focus_prices = focus_black_prices(now)
    # Danh mục chỉ cần mở khi có giá đen TGDĐ cần kiểm chứng; thất bại thì để trống cảnh báo.
    market_tgdd = any(
        r["r"] == TGDD_NAME and r.get("black_verified") and
        previous.get("black_verified", {}).get(r["r"] + "|" + r["u"] + "|" + r["n"]) and
        r["o"] > previous.get("prices", {}).get(r["r"] + "|" + r["u"] + "|" + r["n"], 0)
        for r in rows)
    catalog_prices = catalog_black_prices() if market_tgdd else {}
    ups = market_rise_candidates(rows, previous, focus_prices, catalog_prices)
    alerts.record("market", today, at, ups)
    LAST_JSON.write_text(json.dumps(market_last_snapshot(today, at, rows),
                                    ensure_ascii=False), encoding="utf-8")
    print(f"Giá gốc tăng (toàn thị trường): {len(ups)}"
          + ("; " + "; ".join(f"{u['r']} {u['n']} {u['old']:,}→{u['new']:,}" for u in ups[:10]) if ups else ""),
          flush=True)

    # Tab "Toàn thị trường" chỉ để tham khảo nên cập nhật mỗi ngày; quy tắc chỉ lưu
    # thứ Hai/thứ Sáu là dành cho cột KM base của 91 SKU, không áp vào đây.
    market = {"scans": []}
    if MARKET_JS.exists():
        text = MARKET_JS.read_text(encoding="utf-8-sig")
        match = re.search(r"window\.MARKET\s*=\s*(\{.*\});", text, re.S)
        if match:
            market = json.loads(match.group(1))
    scan = {"date": label, "at": at,
            "scanned_at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(timespec="seconds"),
            "report": report, "rows": rows}
    market["scans"] = [s for s in market.get("scans", []) if s.get("date") != label] + [scan]
    market["scans"] = market["scans"][-KEEP_SCANS:]
    MARKET_JS.write_text("/* Tự sinh bởi scraper/scan_market.py, đừng sửa tay. */\n"
                         "window.MARKET = " + json.dumps(market, ensure_ascii=False, separators=(",", ":")) + ";\n",
                         encoding="utf-8")
    market_latest = {"scans": market["scans"][-2:]}
    MARKET_LATEST_JS.write_text("/* Tự sinh bởi scraper/scan_market.py (2 đợt gần nhất cho web mở nhanh), đừng sửa tay. */\n"
                                "window.MARKET = " + json.dumps(market_latest, ensure_ascii=False, separators=(",", ":")) + ";\n",
                                encoding="utf-8")
    print(f"Đã lưu đợt {label} {at}: {len(rows)} máy. {report}")


if __name__ == "__main__":
    main()
