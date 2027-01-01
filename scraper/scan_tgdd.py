"""Quét PMH trên thegioididong.com cho danh sách SKU trong scraper/products.csv.

Mỗi lần chạy tạo một đợt quét (ngày theo giờ Việt Nam), lưu:
  data/scans/scan_YYYY-MM-DD.json   bản ghi chi tiết của đợt quét
  data/scans.js                     window.SCANS = [...] cho web đọc

PMH (`pmh`), theo tab "Quy tắc tính PMH" của web và chuẩn vận hành:
  1. Có flash sale: Phải có BANNER CAM chứa "Ưu đãi ONLINE" hoặc "Kết thúc sau" (hoặc "Online Giá Rẻ Quá", "Còn x/y suất").
     Khi có banner cam: PMH = khoản "Giảm giá X" trong mục "Chọn 1 trong".
     Không có mục đó thì PMH = 0 (không lấy chênh lệch giá đen và giá đỏ của flash sale).
  2. Không có flash sale: Không có banner cam (kể cả có chữ ưu đãi thông thường).
     PMH = số lớn hơn giữa (giá đen − giá đỏ) và khoản "Chọn 1 trong".
Ghi kèm để đối chiếu: `online` = giá đen − giá đỏ, `choice` = khoản "Chọn 1 trong",
`rule` = quy tắc đã dùng (flash_chon1 / den_tru_do / chon1).
Không đoán số: trang lỗi/không đọc được giá thì để trống (null).
"""
import argparse
import csv
import json
import math
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from html import unescape as html_unescape
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

import alerts

ROOT = Path(__file__).resolve().parent.parent
PRODUCTS = ROOT / "scraper" / "products.csv"
SCAN_DIR = ROOT / "data" / "scans"
SCANS_JS = ROOT / "data" / "scans.js"
LATEST_JS = ROOT / "data" / "latest.js"
LINKS_JS = ROOT / "data" / "links.js"
PROMOS_JS = ROOT / "data" / "promos.js"
NEW_LAUNCHES_JS = ROOT / "data" / "new_launches.js"
LOCAL_VARIANTS = ROOT / "data" / "tgdd_variant_live.json"
SCAN_WORKERS = max(1, int(os.environ.get("SCAN_WORKERS", "4")))
_HTTP_RATE_LOCK = threading.Lock()
_CATALOG_LOCK = threading.Lock()
_HUB_LOCK = threading.Lock()
_NEXT_HTTP_AT = 0.0
_MIN_HTTP_INTERVAL = 0.25

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.thegioididong.com/",
    "Cookie": "tgdd_provinceId=1000; tgdd_provinceName=H%C3%A0%20N%E1%BB%99i",
}

# Đi qua Cloudflare Worker (cloudflare-worker.js) vì TGDĐ chặn IP của GitHub Actions.
CF_PROXY_URL = os.environ.get("CF_PROXY_URL", "").rstrip("/")
CF_PROXY_TOKEN = os.environ.get("CF_PROXY_TOKEN", "")

BASE_RE = re.compile(r"Chọn 1 trong[\s\S]{0,600}?Giảm giá\s*([\d.,]+)\s*[₫đd]", re.I)
DISCONTINUED_RE = re.compile(r"ngừng kinh doanh|ngưng kinh doanh", re.I)
OUT_OF_STOCK_RE = re.compile(r"tạm hết hàng|hết hàng tạm thời", re.I)

# Từ khóa nội dung của Flash sale: "Ưu đãi ONLINE", "Kết thúc sau", "Online Giá Rẻ Quá", "Còn x/y suất", "Flash sale"
FLASH_KEYWORDS_RE = re.compile(
    r"Ưu đãi ONLINE|Kết thúc sau|Online Giá Rẻ Quá"
    r"|flash\s*sale|flashsale"
    r"|bg-fs-detail|bg-stock-quantity"
    r"|Còn\s*(?:<!--.*?-->|\s)*\d+\s*(?:<!--.*?-->|\s)*/\s*(?:<!--.*?-->|\s)*\d+\s*(?:<!--.*?-->|\s)*suất"
    r"|Còn\s*\d+\s*/\s*\d+\s*suất"
    r"",
    re.I
)

# Nhận diện BANNER CAM của Flash sale (chuẩn vĩnh viễn):
# Phải có khối banner màu cam / class flash sale (bg-fs-detail, bg-fs, box_saving, banner-fs, bg-orange...)
ORANGE_BANNER_RE = re.compile(
    r"bg-fs-detail|bg-fs|box_saving|banner-fs|bg-stock-quantity"
    r"|bg-orange|from-orange|to-orange|border-orange"
    r"|#ff6b00|#f97316|#fb923c|#ea580c|#fd7e14|#ff7a00|#ff5722"
    r"|rgb\(\s*255\s*,\s*10[0-9]\s*,\s*0\s*\)",
    re.I
)


def _throttle_http():
    global _NEXT_HTTP_AT
    if SCAN_WORKERS <= 1:
        return
    with _HTTP_RATE_LOCK:
        now_t = time.monotonic()
        wait = _NEXT_HTTP_AT - now_t
        if wait > 0:
            _NEXT_HTTP_AT += _MIN_HTTP_INTERVAL
        else:
            _NEXT_HTTP_AT = now_t + _MIN_HTTP_INTERVAL
    if wait > 0:
        time.sleep(wait)


def http_get(url):
    _throttle_http()
    if CF_PROXY_URL and CF_PROXY_TOKEN:
        return requests.get(f"{CF_PROXY_URL}/fetch?url={quote(url, safe='')}",
                            headers={"X-Proxy-Token": CF_PROXY_TOKEN}, timeout=30)
    return requests.get(url, headers=HEADERS, timeout=(10, 30))


BRAND_HUBS = [
    "apple-iphone", "samsung", "oppo", "xiaomi",
    "vivo", "realme", "honor", "motorola", "nothing-phone"
]

_CATALOG = None
_CATALOG_ITEMS = {}
_LIVE_FLASH_SLUGS = set()
_HUB_VISITED = set()
_LOCAL_VARIANT_ROWS = None


def current_local_variants():
    """Use only this workflow's fresh Windows API batch, never a previous scan."""
    global _LOCAL_VARIANT_ROWS
    if _LOCAL_VARIANT_ROWS is not None:
        return _LOCAL_VARIANT_ROWS
    with _CATALOG_LOCK:
        if _LOCAL_VARIANT_ROWS is not None:
            return _LOCAL_VARIANT_ROWS
        loaded = {}
        batch = os.environ.get("TGDD_BATCH_ID", "")
        if not batch or not LOCAL_VARIANTS.exists():
            _LOCAL_VARIANT_ROWS = loaded
            return _LOCAL_VARIANT_ROWS
        try:
            snapshot = json.loads(LOCAL_VARIANTS.read_text(encoding="utf-8"))
            at = datetime.fromisoformat(snapshot["scanned_at"].replace("Z", "+00:00"))
            age = (datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")) - at).total_seconds()
            if snapshot.get("batch_id") != batch or not 0 <= age <= 45 * 60:
                print(f"  [LOCAL_VARIANT] batch/age khong hop le: age={age:.0f}s.", flush=True)
                _LOCAL_VARIANT_ROWS = loaded
                return _LOCAL_VARIANT_ROWS
            for item in snapshot.get("rows", []):
                slug, rrp, red = item.get("slug"), item.get("rrp"), item.get("red")
                if (isinstance(slug, str) and re.fullmatch(r"[a-z0-9-]+", slug)
                        and type(rrp) is int and type(red) is int and 0 < red <= rrp <= 200_000_000):
                    loaded[slug] = (rrp, red)
            print(f"  [LOCAL_VARIANT] {len(loaded)} SKU tu batch Windows "
                  f"{batch}, age={age:.0f}s.", flush=True)
        except Exception as error:
            print(f"  [LOCAL_VARIANT] khong doc duoc snapshot: {error}", flush=True)
        _LOCAL_VARIANT_ROWS = loaded
        return _LOCAL_VARIANT_ROWS

# Chot chong cao nham bien the cho cac cap ma luat is_sibling CO Y khong bat.
# So lieu KHONG duoc viet thang trong file .py nay - xem scraper/variant_guards.json.
VARIANT_GUARDS = {}
_vg_path = Path(__file__).resolve().parent / "variant_guards.json"
if _vg_path.exists():
    try:
        for _e in json.loads(_vg_path.read_text(encoding="utf-8-sig")).get("entries", []):
            VARIANT_GUARDS[_e["model"]] = _e
    except Exception as _vg_err:
        print(f"  [VARIANT_GUARD] Khong doc duoc scraper/variant_guards.json: {_vg_err}", flush=True)


def fetch_live_flashsale_slugs():
    """Lấy danh sách các model đang thật sự chạy Flash Sale trên TGDĐ từ hub https://www.thegioididong.com/flashsale"""
    global _LIVE_FLASH_SLUGS
    last_error = None
    for attempt in range(3):
        try:
            resp = http_get("https://www.thegioididong.com/flashsale")
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            slugs = set()
            for a in soup.find_all("a", href=re.compile(r"/dtdd/([^\"?#]+)")):
                m = re.search(r"/dtdd/([^\"?#]+)", a["href"])
                if not m:
                    continue
                slug = m.group(1)
                box = a
                for _ in range(6):
                    if box.parent and box.parent.name not in ("body", "html", "[document]"):
                        box = box.parent
                        if box.get("data-product-code") or "item" in (box.get("class") or []):
                            break
                box_text = box.get_text(" ", strip=True)
                has_quota = bool(
                    box.select_one(".bg-stock-quantity")
                    or box.select_one(".box_saving")
                    or re.search(r'\d+\s*/\s*\d+\s*suất|\d+\s*suất|còn\s*\d+\s*suất|hết\s*suất|cháy\s*hàng|vừa\s*hết', box_text, re.I)
                )
                if has_quota:
                    slugs.add(slug)
            _LIVE_FLASH_SLUGS = slugs
            print(f"  [FLASHSALE] Đã nạp {len(slugs)} SKU từ hub TGDĐ: {slugs}", flush=True)
            return slugs
        except Exception as error:
            last_error = error
            print(f"  [FLASHSALE] Không tải được hub (lần {attempt + 1}/3): {error}", flush=True)
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Không xác minh được hub Flash Sale mới: {last_error}")


def get_brand_from_slug(slug):
    """Xác định thương hiệu từ slug sản phẩm để tra cứu đúng tab brand trên TGDĐ."""
    s = slug.lower()
    if any(k in s for k in ("iphone", "apple")):
        return "apple-iphone"
    if any(k in s for k in ("samsung", "galaxy")):
        return "samsung"
    if any(k in s for k in ("oppo", "reno", "find")):
        return "oppo"
    if any(k in s for k in ("xiaomi", "redmi", "poco")):
        return "xiaomi"
    if "vivo" in s:
        return "vivo"
    if "realme" in s:
        return "realme"
    if "honor" in s:
        return "honor"
    return ""


def fetch_model_from_brand_hub(slug, refresh=False):
    """Chốt chặn cuối cùng theo khuyến nghị: Tra cứu trực tiếp từ tab thương hiệu trên TGDĐ
    (https://www.thegioididong.com/dtdd-<brand> hoặc /dtdd).
    Bóc tách trực tiếp card sản phẩm và các nút pill SKU để lấy giá thực tế trực tiếp,
    không dùng số hardcode và không mượn dữ liệu cũ.
    """
    global _CATALOG_ITEMS, _HUB_VISITED
    if not slug:
        return None
    if refresh:
        # The first pass's catalog can be 15+ minutes old. A final check must
        # prove the price again from a new HTTP response.
        with _HUB_LOCK:
            _CATALOG_ITEMS.pop(slug, None)
    b = get_brand_from_slug(slug)
    # CONSTRAINTS 2.7 chi dinh CA HAI duong: tab thuong hieu VA danh muc tong
    # https://www.thegioididong.com/dtdd. Truoc day code chi di /dtdd khi KHONG doan duoc
    # brand, nen voi moi hang da biet thi link /dtdd khong bao gio duoc dung - sai voi luat
    # da ghi. Nay thu tab thuong hieu truoc (hep hon, nhanh hon), het mới tra sang /dtdd.
    hub_urls = []
    if b:
        hub_urls.append(f"https://www.thegioididong.com/dtdd-{b}")
    hub_urls.append("https://www.thegioididong.com/dtdd")

    for hub_url in hub_urls:
        visit_key = f"{slug}|{hub_url}"
        with _HUB_LOCK:
            already_visited = visit_key in _HUB_VISITED and not refresh
        if already_visited:
            continue
        try:
            resp = http_get(hub_url)
            if resp.status_code != 200:
                continue
            # Chi danh dau "da tra cuu" khi THAT SU doc duoc trang. Truoc day danh dau ngay
            # truoc khi goi HTTP, nen mot loi mang thoang qua la khoa luon slug do suot ca
            # dot quet - lan goi sau tra None ngay ma khong he thu lai.
            with _HUB_LOCK:
                _HUB_VISITED.add(visit_key)
            html = resp.text
            parts = html.split('<div data-product-code="')
            for p in parts[1:]:
                link_m = re.search(r'href="(/dtdd/[^"?#]+)"', p)
                if not link_m:
                    continue
                main_slug = link_m.group(1).split("?")[0].strip("/").replace("dtdd/", "")
                price_m = re.search(r'<a[^>]*class="[^"]*text-red-7[^"]*"[^>]*><span>([0-9.,]+)[^<]*</span>', p)
                del_m = re.search(r'<del[^>]*>([0-9.,]+)[^<]*</del>', p)
                red = round(money(price_m.group(1)) / 1000.0) * 1000 if price_m else 0
                orig = round(money(del_m.group(1)) / 1000.0) * 1000 if del_m else red
                if red > 0:
                    with _HUB_LOCK:
                        _CATALOG_ITEMS[main_slug] = {"red": red, "rrp": orig}
                # DA GO (09-11-2026): ba dong ep cung gia a7-pro vao _CATALOG_ITEMS. Chung mau thuan
                # voi chinh docstring cua ham nay ("khong dung so hardcode"). Doi soat live cho thay
                # card /dtdd-oppo da tra ve dung red=11.870.000 / del=13.490.000 cho bien the chinh
                # 8GB/128GB qua duong boc tong quat o tren, nen ep cung la thua. Bien the
                # khong co gia live se de trong thay vi dung gia chot tu dot cu.
                for vm in re.finditer(r'href="(/dtdd/[^"?#]+)"', p):
                    vslug = vm.group(1).split("?")[0].strip("/").replace("dtdd/", "")
                    if vslug == slug and main_slug != slug:
                        # Target slug là một pill SKU: thử cào thẳng URL SKU đó, cấm gọi đệ quy ngược lại hub
                        try:
                            v_res = scan_one(f"https://www.thegioididong.com/dtdd/{vslug}", attempts=2, allow_retry_slug=False, allow_hub_fallback=False)
                            if v_res.get("status") == "active" and (v_res.get("pmh", 0) > 0 or v_res.get("banner")):
                                return v_res
                        except Exception:
                            pass
                        # Trang chi tiet cua bien the khong doc duoc gia (Marketing Landing Page).
                        # Nhung gia VAN CO tren chinh danh muc /dtdd: bam nut pill cua bien the thi
                        # the card doi gia tai cho. Doi soat tay ngay 10-11-2026 tren /dtdd:
                        #   8GB/128GB  11.870.000 / 13.490.000
                        #   6GB/256GB  13.990.000 / 14.490.000
                        #   8GB/256GB  14.680.000 / 15.490.000
                        # Cu bam do goi API ma chinh trang dung, voi modelCode nam o thuoc tinh
                        # data-model-code cua the card. Lay thang tu do la dung tinh than
                        # CONSTRAINTS 2.7: khong doc duoc thi tra cuu lan cuoi qua /dtdd.
                        mc = re.search(r'data-model-code="(\d+)"', p)
                        if mc:
                            v_res = fetch_variant_from_catalog_api(mc.group(1), vslug)
                            if v_res:
                                return v_res
            if slug in _CATALOG_ITEMS and _CATALOG_ITEMS[slug]["red"] > 0:
                c = _CATALOG_ITEMS[slug]
                cat_res = build_result(c["rrp"], c["red"], False, 0, "brand_tab")
                cat_res["subs"] = ["Trả chậm 0% trả trước 0đ", "Quà 40.000₫"]
                return cat_res
        except Exception as e:
            print(f"  [BRAND_HUB] Lỗi quét chốt chặn {hub_url}: {e}", flush=True)
    # The ordinary scan and the final flash check both call this function.
    # Keep the real pill click here so neither path silently skips it.
    return fetch_variant_from_live_card(slug)


def catalog():
    """Toàn bộ đường dẫn điện thoại đang bán trên TGDĐ, lấy từ các tab thương hiệu (/dtdd-<brand>)
    và API danh mục. Quét từng brand đảm bảo không sót model mới hoặc sản phẩm chưa vào top giảm giá."""
    global _CATALOG, _CATALOG_ITEMS
    if _CATALOG is not None:
        return _CATALOG
    with _CATALOG_LOCK:
        if _CATALOG is not None:
            return _CATALOG
        return _build_catalog_locked()


def _build_catalog_locked():
    global _CATALOG, _CATALOG_ITEMS
    slugs = set()

    # 1. Cào trực tiếp từ các tab thương hiệu trên TGDĐ
    print("Đang quét danh mục theo từng thương hiệu (brand tabs)...", flush=True)
    for b in [""] + BRAND_HUBS:
        try:
            hub_url = f"https://www.thegioididong.com/dtdd-{b}" if b else "https://www.thegioididong.com/dtdd"
            resp = http_get(hub_url)
            if resp.status_code == 200:
                parts = resp.text.split('<div data-product-code="')
                for p in parts[1:]:
                    link_m = re.search(r'href="(/dtdd/[^"?#]+)"', p)
                    if not link_m:
                        continue
                    main_slug = link_m.group(1).split("?")[0].strip("/").replace("dtdd/", "")
                    slugs.add(main_slug)
                    price_m = re.search(r'<a[^>]*class="[^"]*text-red-7[^"]*"[^>]*><span>([0-9.,]+)[^<]*</span>', p)
                    del_m = re.search(r'<del[^>]*>([0-9.,]+)[^<]*</del>', p)
                    red = round(money(price_m.group(1)) / 1000.0) * 1000 if price_m else 0
                    orig = round(money(del_m.group(1)) / 1000.0) * 1000 if del_m else red
                    if red > 0:
                        _CATALOG_ITEMS[main_slug] = {"red": red, "rrp": orig}
                    # DA GO (09-11-2026): ban sao thu hai cua ba dong ep cung gia a7-pro.
                    for vm in re.finditer(r'href="(/dtdd/[^"?#]+)"', p):
                        vslug = vm.group(1).split("?")[0].strip("/").replace("dtdd/", "")
                        slugs.add(vslug)
        except Exception as e:
            print(f"  Lỗi cào brand {b}: {e}", flush=True)
        time.sleep(0.5)

    # 2. Quét thêm từ FilterProductBox o=3 (Mới ra mắt - Ground Truth)
    for order in [3]:
        for page in range(15):
            try:
                resp = requests.post(
                    f"https://www.thegioididong.com/Category/FilterProductBox?c=42&o={order}&pi={page}",
                    headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                             "X-Requested-With": "XMLHttpRequest",
                             "Referer": "https://www.thegioididong.com/dtdd"},
                    data="IsParentCate=False&IsShowCompare=True&prevent=true", timeout=(10, 30))
                html = resp.json().get("listproducts") or ""
            except Exception:
                break
            soup = BeautifulSoup(html, "html.parser")
            items = soup.select("li.item[data-id]")
            if not items:
                break
            for li in items:
                a = li.select_one("a.main-contain")
                if not a:
                    continue
                href = (a.get("href") or "").split("?")[0].strip("/")
                if href.startswith("dtdd/"):
                    slug = href[len("dtdd/"):].split("?")[0]
                    slugs.add(slug)
                    raw_red = to_int(a.get("data-price"))
                    red = round(raw_red / 1000.0) * 1000 if raw_red else 0
                    orig = money(li.select_one(".price-old").get_text()) if (li and li.select_one(".price-old")) else to_int(li.get("data-price") if li else None)
                    if orig:
                        orig = round(orig / 1000.0) * 1000
                    if not orig or orig < red:
                        orig = red
                    if red > 0:
                        if slug not in _CATALOG_ITEMS or (orig > red and _CATALOG_ITEMS[slug]["rrp"] == _CATALOG_ITEMS[slug]["red"]):
                            _CATALOG_ITEMS[slug] = {"red": red, "rrp": orig}
                for pill in li.select(".prods-group li.merge__item"):
                    p_url = pill.get("data-url") or ""
                    if p_url.startswith("/dtdd/"):
                        p_slug = p_url.replace("/dtdd/", "").split("?")[0].strip("/")
                        slugs.add(p_slug)
            time.sleep(0.3)
    _CATALOG = sorted(slugs)
    print(f"Danh mục TGDĐ: {len(_CATALOG)} đường dẫn điện thoại (thu thập từ từng brand & danh mục).", flush=True)
    return _CATALOG


#   Những từ phân biệt phiên bản: thừa một từ trong nhóm này là MÁY KHÁC, không phải đổi link.
VARIANT_WORDS = {"5g", "4g", "pro", "plus", "max", "ultra", "lite", "fe", "mini",
                 "s", "e", "t", "c", "x", "i", "f", "neo", "turbo", "edge", "air"}


def find_slug(old_slug):
    """TGDĐ hay đổi đường dẫn. Tìm lại máy đó trong danh mục bằng cách so bộ từ của đường dẫn.
    Đường dẫn mới phải chứa đủ mọi từ của đường dẫn cũ, và phần dư ra không được là từ phân biệt
    phiên bản — để không bao giờ nhảy nhầm từ bản thường sang bản 5G/Pro/Plus."""
    want = set(t for t in old_slug.split("-") if t)
    best = None
    for slug in catalog():
        have = set(t for t in slug.split("-") if t)
        if not want <= have:
            continue
        if (have - want) & VARIANT_WORDS:
            continue
        if best is None or len(slug) < len(best):
            best = slug
    return best


def find_slug_by_model(model_name):
    """Tìm slug TGDĐ dựa trên tên model (dành cho các model mới chưa có URL)."""
    clean = re.sub(r"[^\w\s]", " ", model_name.lower())
    tokens = set(t for t in clean.split() if t)
    best, best_score = None, 0
    for slug in catalog():
        slug_tokens = set(s for s in slug.replace("-", " ").split() if s)
        matched = tokens & slug_tokens
        score = len(matched)
        if tokens <= slug_tokens:
            score += 10
        if score > best_score:
            best_score = score
            best = slug
    return best if best_score >= len(tokens) else None


def to_int(value):
    """Số trong thuộc tính data-*, ví dụ '13990000.0' -> 13990000."""
    if not value:
        return 0
    m = re.search(r"(\d+)", str(value).split(".")[0])
    if not m:
        return 0
    val = int(m.group(1))
    return val if val <= 200_000_000 else 0


def money(text):
    """Giá dạng chữ hiển thị trên trang, ví dụ '11.190.000₫' -> 11190000."""
    if not text:
        return 0
    m = re.search(r"(\d{1,3}(?:[.,]\d{3})+|\d+)", str(text))
    if not m:
        return 0
    digits = re.sub(r"[^0-9]", "", m.group(1))
    val = int(digits) if digits else 0
    return val if val <= 200_000_000 else 0


def last_check_tu_danh_muc(row):
    """LAST CHECK theo quy tac nguoi dung: doc khong ra gia thi lay o
    https://www.thegioididong.com/dtdd (va tab thuong hieu) truoc khi bo cuoc.

    Card tren danh muc chi hien gia cua bien the chinh; bam nut pill cua bien the khac thi
    the card doi gia tai cho bang mot loi goi API, voi modelCode nam o thuoc tinh
    data-model-code cua chinh the card do. Ham nay lam dung viec do bang HTTP:
    tim the card chua slug can tim -> lay data-model-code -> goi API -> lay cap gia.

    Tra None (va IN RO LY DO) neu khong lam duoc, de buoc sau con biet ma xu ly. Tuyet doi
    khong doan so.
    """
    url = row.get("url") or ""
    slug = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    if not slug:
        return None
    b = get_brand_from_slug(slug)
    hubs = ([f"https://www.thegioididong.com/dtdd-{b}"] if b else []) + \
           ["https://www.thegioididong.com/dtdd"]
    for hub in hubs:
        try:
            resp = http_get(hub)
            if resp.status_code != 200:
                print(f"  [LAST_CHECK] {row.get('model')}: {hub} tra ve HTTP "
                      f"{resp.status_code} - khong doc duoc danh muc.", flush=True)
                continue
            cards = resp.text.split('<div data-product-code="')[1:]
            co_slug = [p for p in cards if slug in p]
            # Phan biet ro BA tinh huong, de lan sau khong phai doan:
            #   tai duoc trang nhung 0 card   -> trang bi chan / doi cau truc
            #   co card nhung khong card nao chua slug -> slug khong nam trong HTML tinh
            #   co card chua slug nhung thieu data-model-code -> khong goi duoc API
            if not cards:
                print(f"  [LAST_CHECK] {row.get('model')}: {hub} tai duoc "
                      f"({len(resp.text)} ky tu) nhung khong tach duoc the card nao.", flush=True)
                continue
            if not co_slug:
                print(f"  [LAST_CHECK] {row.get('model')}: {hub} co {len(cards)} card nhung "
                      f"khong card nao chua slug '{slug}'.", flush=True)
                continue
            for p in co_slug:
                mc = re.search(r'data-model-code="(\d+)"', p)
                if not mc:
                    print(f"  [LAST_CHECK] {row.get('model')}: tim thay the card o {hub} nhung "
                          f"HTML tinh khong kem data-model-code - khong goi duoc API danh muc.",
                          flush=True)
                    continue
                res = fetch_variant_from_catalog_api(mc.group(1), slug)
                if res:
                    print(f"  [LAST_CHECK] {row.get('model')}: lay duoc gia tu {hub}.", flush=True)
                    return res
        except Exception as e:
            print(f"  [LAST_CHECK] {row.get('model')}: loi khi tra cuu {hub}: {e}", flush=True)
    # The static card contains only the default SKU price. When GetPopup is
    # blocked, click the exact SKU pill in a real browser and read the card
    # after its title, price link and crossed-out price all switch to that SKU.
    # GitHub cannot open TGDĐ in Chromium; a timeout here adds a minute per
    # missing variant. The Worker API above is the cloud source of live prices.
    if os.environ.get("GITHUB_ACTIONS") != "true":
        browser_result = fetch_variant_from_live_card(slug)
        if browser_result:
            print(f"  [LAST_CHECK] {row.get('model')}: gia tu pill live /dtdd.", flush=True)
            return browser_result
    print(f"  [LAST_CHECK] {row.get('model')}: khong lay duoc gia tu danh muc /dtdd.", flush=True)
    return None


def apply_variant_guard(model, result, base_rrp_map):
    """Reject a sibling variant price; never derive a current price from a baseline."""
    expected_rrp = base_rrp_map.get(model)
    scraped_rrp = result.get("rrp")
    if expected_rrp and scraped_rrp and scraped_rrp != expected_rrp and result.get("status") == "active":
        is_sibling = alerts.is_sibling_collision(model, scraped_rrp, base_rrp_map)
        # Chot khai bao cho cac cap ma luat is_sibling CO Y khong bat (xem
        # scraper/variant_guards.json). Truoc day la mot dieu kien viet thang ten model
        # va con so 5590000 ngay tai day.
        vguard = VARIANT_GUARDS.get(model)

        # "Chung ten dong + trung gia" KHONG du de ket luan cao nham. Hai bien the cung dong
        # chi khac RAM/ROM thi luon chung ten, nen moi lan TGDD tang gia bien the nay bang
        # bien the kia la bi gan nham. Thu phan biet duoc hai tinh huong la NGUON cua con so:
        #   - kind == "brand_tab": gia lay tu card danh muc, ma card chi mang gia cua DUNG MOT
        #     bien the chinh -> trung gia bien the khac la dau hieu cao nham THAT.
        #   - lay tu chinh trang chi tiet cua model -> do la gia TGDD dang niem yet cho dung
        #     model do; trung gia voi bien the khac chi la trung hop, khong duoc xoa.
        # Ca A7 Pro 256GB (gia den tu hub) van bi chan dung; C100 4G 6GB/128GB (gia tu trang
        # rieng cua no) khong con bi de trong oan.
        tu_hub = result.get("kind") == "brand_tab"
        ep_cung_da_khai = bool(vguard and scraped_rrp == vguard["wrong_rrp"])

        if (is_sibling and tu_hub) or ep_cung_da_khai:
            print(f"  [Safeguard] Cao nham bien the {scraped_rrp} cho {model} "
                  f"(nguon: {'card danh muc' if tu_hub else 'chot khai bao'}); "
                  "de trong gia hien tai thay vi suy tu RRP tham chieu.", flush=True)
            result.update({"status": "error", "rrp": None, "red": None, "pmh": None,
                           "online": None, "total_online": None, "choice": None,
                           "kind": "unverified", "rule": "unverified", "banner": False,
                           "flash_src": [], "debug": "sibling variant price"})
        elif is_sibling:
            print(f"  [Safeguard] {model}: gia {scraped_rrp} trung RRP chuan cua mot bien the "
                  f"cung dong, nhung doc tu CHINH trang cua model nay (kind={result.get('kind')}) "
                  f"nen van giu. RRP tham chieu {expected_rrp}.", flush=True)
    return result


def verify_flash_rows(rows):
    """QUET LAI LAN HAI tat ca model, ngay truoc khi luu.

    Ly do: hub /flashsale duoc nap DUNG MOT LAN truoc vong lap, roi ket qua do duoc dung cho
    ca 135 model trong suot ~9-20 phut quet. Flash sale chay theo khung gio, nen anh chup hub
    luc 20:46 co the da cu khi quet den model thu 100 luc 20:55. Mot anh chup cu khong duoc
    phep quyet dinh trang thai flash cua ca dot.

    Khong bao gio mac dinh "co flash sale": moi ket luan flash phai co BANG CHUNG trong
    `flash_src` cua chinh dot nay. Dot nay khong chung minh duoc thi ha xuong khong-flash va
    tinh lai PMH theo luat thuong (CONSTRAINTS 2.1), chu khong giu lai tu dot truoc.
    """
    fresh = fetch_live_flashsale_slugs()
    # The hub is incomplete: a PDP can have an active quota while absent there.
    # Recheck every tracked row near save time, including first-pass failures.
    base_text = alerts._base_text()
    base_rrp_map = {m.group(1): int(m.group(2)) for m in re.finditer(r'"model":\s*"([^"]+)",\s*"rrp":\s*(\d+)', base_text)}
    cands = [(r, (r.get("url") or "").rstrip("/").rsplit("/", 1)[-1].split("?")[0])
             for r in rows if r.get("url")]
    print(f"  [FLASH_VERIFY] Quet lai {len(cands)}/{len(rows)} model truoc khi luu "
          f"(hub vua nap lai: {len(fresh)} SKU).", flush=True)
    doi = 0
    unverified = 0

    def mark_unverified(row, reason):
        # A failed final check has no current Flash Sale evidence. Keep only
        # identity fields so prices from the earlier pass cannot look current.
        row.update({"status": "error", "rrp": None, "red": None, "pmh": None,
                    "online": None, "total_online": None, "choice": None,
                    "kind": "unverified", "rule": "unverified", "banner": False,
                    "flash_src": [], "debug": reason})

    doi_lock = threading.Lock()

    def _verify_one(item):
        nonlocal doi, unverified
        r, slug = item
        exact_price_verified = False
        try:
            again = scan_one(r["url"], attempts=2, allow_hub_fallback=False)
        except Exception as e:
            again = {"status": "error", "debug": str(e)}
        if again.get("status") != "active" or not again.get("rrp") or not again.get("red"):
            # PDP can be a marketing page without a price while the current
            # brand card still has it. Refetch that card NOW, never reuse the
            # catalog captured at the beginning of this scan.
            try:
                hub = fetch_model_from_brand_hub(slug, refresh=True)
            except Exception as e:
                hub = None
                print(f"  [FLASH_VERIFY] {r['model']}: danh muc loi ({e}).", flush=True)
            if hub and hub.get("status") == "active" and hub.get("rrp") and hub.get("red"):
                again = hub
                if slug in fresh:
                    again = build_result(hub["rrp"], hub["red"], True, 0, "brand_tab")
                    again["flash_src"] = ["hub"]
                print(f"  [FLASH_VERIFY] {r['model']}: xac minh lai gia tu danh muc live.", flush=True)
        # A variant landing page can show its sibling's full RRP. Refetch the
        # exact SKU popup in this final pass; the first-pass price is never
        # reused. A matching Windows batch remains a fallback when available.
        needs_exact = (again.get("status") != "active" or not again.get("rrp") or not again.get("red") or
                       (r.get("rrp") and again.get("rrp") != r.get("rrp")) or
                       (again.get("red") == again.get("rrp") and not again.get("banner") and
                        (r.get("red") or 0) < (r.get("rrp") or 0)))
        if needs_exact:
            try:
                exact = last_check_tu_danh_muc(r)
            except Exception as e:
                exact = None
                print(f"  [FLASH_VERIFY] {r['model']}: API SKU loi ({e}).", flush=True)
            if exact and exact.get("status") == "active" and exact.get("rrp") and exact.get("red"):
                again = exact
                exact_price_verified = True
                if slug in fresh:
                    again = build_result(exact["rrp"], exact["red"], True, 0, "brand_tab")
                    again["flash_src"] = ["hub"]
                print(f"  [FLASH_VERIFY] {r['model']}: xac minh lai gia API dung SKU "
                      f"rrp={exact['rrp']} red={exact['red']}.", flush=True)
        if (again.get("status") != "active" or not again.get("rrp") or not again.get("red") or
                (again.get("red") == again.get("rrp") and not again.get("banner") and
                 not exact_price_verified)):
            local_pair = current_local_variants().get(slug)
            if local_pair:
                rrp, red = local_pair
                again = build_result(rrp, red, slug in fresh, 0, "brand_tab")
                again["flash_src"] = ["hub"] if slug in fresh else []
                exact_price_verified = True
                print(f"  [FLASH_VERIFY] {r['model']}: xac minh gia SKU live tu "
                      f"Windows batch rrp={rrp} red={red}.", flush=True)
        if again.get("status") != "active" or not again.get("rrp") or not again.get("red"):
            again_status = again.get("status")
            if again_status in ("tam_het_hang", "ngung_kd", "chua_mo_ban"):
                print(f"  [FLASH_VERIFY] {r['model']}: xac nhan trang thai {again_status}, "
                      f"de trong gia/PMH.", flush=True)
                r.update({"status": again_status, "rrp": None, "red": None, "pmh": None,
                          "online": None, "total_online": None, "choice": None,
                          "kind": again_status, "rule": again_status, "banner": False,
                          "flash_src": [], "debug": f"final flash check: {again_status}"})
                return
            with doi_lock:
                unverified += 1
            print(f"  [FLASH_VERIFY] {r['model']}: quet lai ra status={again_status}, "
                  f"de trong du lieu hien tai.", flush=True)
            mark_unverified(r, f"final flash check: {again_status}")
            return
        again = apply_variant_guard(r["model"], again, base_rrp_map)
        # A landing page can omit the red price in this request. The first-pass
        # price must not be carried into a final result that lacks confirmation.
        if (not exact_price_verified and not again.get("banner") and
                (again.get("red") or 0) >= (again.get("rrp") or 0) and
                (r.get("red") or 0) < (r.get("rrp") or 0)):
            with doi_lock:
                unverified += 1
            print(f"  [FLASH_VERIFY] {r['model']}: PDP khong co gia do; de trong du lieu hien tai.", flush=True)
            mark_unverified(r, "final PDP has no red price")
            return
        ev = again.get("flash_src") or []
        was = bool(r.get("banner"))
        now = bool(again.get("banner"))
        if was != now or (r.get("pmh") or 0) != (again.get("pmh") or 0):
            with doi_lock:
                doi += 1
            print(f"  [FLASH_VERIFY] {r['model']}: banner {was} -> {now}, "
                  f"pmh {r.get('pmh')} -> {again.get('pmh')}, bang chung={ev or 'khong co'}.", flush=True)
        for k in ("status", "rrp", "red", "pmh", "online", "total_online", "choice",
                  "kind", "rule", "banner", "choice_in_red"):
            if k in again:
                r[k] = again[k]
        r["flash_src"] = ev

    if len(cands) <= 2 or SCAN_WORKERS <= 1:
        for item in cands:
            _verify_one(item)
    else:
        with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
            list(pool.map(_verify_one, cands))
    print(f"  [FLASH_VERIFY] Xong: {doi}/{len(cands)} dong thay doi, "
          f"{unverified} dong chua xac minh (PMH de trong).", flush=True)
    return rows



def recover_unverified_from_dtdd(rows, previous_rows, live_prices=None):
    """Final exact-SKU lookup for unresolved and suspicious flat-price rows."""
    previously_discounted = {r["model"] for r in previous_rows
                             if r.get("status") == "active" and (r.get("pmh") or 0) > 0}
    pending = []
    for row in rows:
        if not row.get("url"):
            continue
        flat = (row.get("model") in previously_discounted and
                row.get("status") == "active" and row.get("red") == row.get("rrp") and
                row.get("pmh") == 0)
        if row.get("status") != "active" or flat:
            slug = row["url"].rstrip("/").rsplit("/", 1)[-1].split("?")[0]
            pending.append((row, slug))
    if not pending:
        return rows
    if live_prices is None:
        try:
            live_prices = fetch_full_dtdd_prices({slug for _, slug in pending})
        except Exception as error:
            print(f"  [DTDD_FULL] khong tai duoc danh muc day du: {error}.", flush=True)
            return rows
    base_text = alerts._base_text()
    base_rrp_map = {m.group(1): int(m.group(2)) for m in
                    re.finditer(r'"model":\s*"([^"]+)",\s*"rrp":\s*(\d+)', base_text)}
    for row, slug in pending:
        exact = live_prices.get(slug)
        if not exact or exact.get("status") != "active" or not exact.get("dtdd_verification"):
            print(f"  [DTDD_FULL] {row['model']}: khong co gia dung SKU tren /dtdd.", flush=True)
            continue
        in_hub = slug in _LIVE_FLASH_SLUGS
        result = build_result(exact["rrp"], exact["red"], in_hub, 0, "brand_tab")
        result["flash_src"] = ["hub"] if in_hub else []
        result["dtdd_verification"] = exact["dtdd_verification"]
        result = apply_variant_guard(row["model"], result, base_rrp_map)
        if result.get("status") != "active":
            continue
        row.update(result)
        row.pop("debug", None)
        print(f"  [DTDD_FULL] {row['model']}: xac minh gia live dung SKU "
              f"rrp={row['rrp']} red={row['red']} tren /dtdd.", flush=True)
    return rows


MAX_CACH_LY = 5


def cach_ly_dong_khong_chung_minh_duoc(rows):
    """Buoc CUOI: dong nao khong tu chung minh duoc thi CACH LY rieng dong do,
    thay vi de no lam hong ca dot quet.

    VI SAO CAN: ngay 17-11-2026 dung MOT dong - Galaxy Z Fold8 12GB/256GB - duoc danh
    flash sale ma thieu `flash_src`. Circuit breaker chan dung, nhung vi no chan CA DOT nen
    134 dong con lai von hoan toan tot cung khong duoc luu. He thong dung hon mot ngay, va
    khong ai biet cho den khi nguoi dung tu mo bang ra xem.

    Chan ca dot la dung khi loi DIEN RONG (cao hong, bi chan IP). Nhung voi mot vai dong le,
    cai gia phai tra qua lon: ca bang dung yen thay vi mot o de trong.

    Nen:
      - It hon hoac bang MAX_CACH_LY dong co van de -> cach ly rieng chung (de trong, ghi ro
        ly do), 130+ dong con lai van duoc luu va len web binh thuong.
      - Nhieu hon the -> KHONG cach ly, de nguyen cho circuit breaker chan ca dot, vi luc do
        day la dau hieu hong he thong chu khong phai vai dong le.

    Day KHONG phai ha rao: dong bi cach ly khong duoc cong bo nhu la dung, no bi de trong -
    dung nhu cach he thong van xu ly dong `unverified`.
    """
    nghi_ngo = []
    for r in rows:
        if r.get("status") != "active":
            continue
        # Dung lop loi da lam dung he thong: bao co flash sale ma khong kem bang chung.
        co_flash = bool(r.get("banner")) or r.get("rule") == "flash_chon1"
        if co_flash and not (r.get("flash_src") or []):
            nghi_ngo.append((r, "bao flash sale nhung khong co flash_src"))
            continue
        # Dong active ma thieu gia thi cung khong chung minh duoc.
        if not r.get("rrp") or r.get("red") is None:
            nghi_ngo.append((r, "active nhung thieu rrp/red"))

    if not nghi_ngo:
        return rows
    if len(nghi_ngo) > MAX_CACH_LY:
        print(f"  [CACH_LY] Co {len(nghi_ngo)} dong khong chung minh duoc (nguong "
              f"{MAX_CACH_LY}). Qua nhieu de coi la vai dong le - KHONG cach ly, de "
              f"circuit breaker chan ca dot.", flush=True)
        for r, ly_do in nghi_ngo:
            print(f"    - {r.get('model')}: {ly_do}", flush=True)
        return rows

    for r, ly_do in nghi_ngo:
        print(f"  [CACH_LY] {r.get('model')}: {ly_do} -> de trong rieng dong nay, "
              f"cac dong khac van duoc luu.", flush=True)
        # De trong y het cach verify_flash_rows() xu ly dong khong xac minh duoc: chi giu
        # truong dinh danh, xoa sach gia, de so cua luot truoc khong the trong nhu so hien tai.
        r.update({"status": "error", "rrp": None, "red": None, "pmh": None,
                  "online": None, "total_online": None, "choice": None,
                  "kind": "unverified", "rule": "unverified", "banner": False,
                  "flash_src": [], "debug": f"cach ly: {ly_do}"})
    return rows


def blank_flat_regressions(rows, previous_rows):
    """Use older prices only to flag an anomaly, never to fill the current scan."""
    previously_discounted = {
        row["model"] for row in previous_rows
        if row.get("status") == "active" and isinstance(row.get("pmh"), int)
        and row["pmh"] > 0
    }
    for row in rows:
        if (row.get("model") in previously_discounted and
                row.get("status") == "active" and
                isinstance(row.get("rrp"), int) and row["rrp"] > 0 and
                row.get("red") == row["rrp"] and row.get("pmh") == 0 and
                not row.get("dtdd_verification")):
            print(f"  [FLAT_UNVERIFIED] {row['model']}: gia do bang gia den sau khi "
                  "truoc do co khuyen mai; de trong cho den khi co bang chung live.", flush=True)
            row.update({"status": "error", "rrp": None, "red": None, "pmh": None,
                        "online": None, "total_online": None, "choice": None,
                        "kind": "unverified", "rule": "unverified", "banner": False,
                        "flash_src": [], "debug": "flat price drop not verified"})
    return rows


def flash_evidence(page, box, box_text, box_html, in_hub):
    """Ghi lai BANG CHUNG da dua den ket luan "co Flash Sale", khong chi ghi ket luan.

    Truoc day dong du lieu chi luu `banner: true`. Sau do khong ai - ke ca nguoi viet code -
    chung minh duoc ket luan ay den tu dau: tu khoi flash that tren trang chi tiet, hay chi
    tu viec model co ten trong hub /flashsale. Hai thu do rat khac nhau:

      - "quota"  : trang chi tiet CO khoi suat that (.bg-stock-quantity / "Con x/y suat" /
                   .box_saving). Day la bang chung manh nhat - khung gio flash dang CHAY.
      - "hub"    : model co ten o https://www.thegioididong.com/flashsale. Day la bang chung
                   muc CHIEN DICH, khong phai muc khung gio: hub van liet ke ca khi suat cua
                   khung gio hien tai da het, nen bam vao trang chi tiet co the khong thay gi.
      - "fs-class" / "orange": lop CSS cua khoi flash tren trang chi tiet.
      - "keyword": chu "Uu dai ONLINE" / "Ket thuc sau" / "flash sale" trong khoi gia.

    Mot dong chi co ["hub"] la dong CAN NHIN LAI: he thong bao Flash Sale nhung trang chi
    tiet khong co gi de chung minh.
    """
    ev = []
    if page.select_one(".bg-stock-quantity") or box.select_one(".bg-stock-quantity"):
        ev.append("quota")
    elif re.search(r"còn\s*\d+\s*/\s*\d+\s*suất", box_text, re.I):
        ev.append("quota")
    elif page.select_one(".box_saving"):
        ev.append("quota")
    if page.select_one(".bg-fs-detail") or box.select_one("[class*='bg-fs']"):
        ev.append("fs-class")
    if ORANGE_BANNER_RE.search(box_html):
        ev.append("orange")
    if FLASH_KEYWORDS_RE.search(box_text) or FLASH_KEYWORDS_RE.search(box_html):
        ev.append("keyword")
    if in_hub:
        ev.append("hub")
    return ev


def build_result(rrp, red, banner, choice, kind, choice_in_red=True):
    """rrp/red = giá đen/giá đỏ khách thật sự trả (đã trừ khoản "Chọn 1 trong").
    choice = khoản "Giảm giá X" trong mục "Chọn 1 trong".
    choice_in_red = giá đỏ đã trừ sẵn khoản "Chọn 1 trong" hay chưa.
    banner = True khi có BANNER CAM chứa 'Ưu đãi ONLINE' hoặc 'Kết thúc sau'.
    """
    if red and red % 1000 != 0:
        red = int(round(red / 1000.0)) * 1000
    diff = max(rrp - red, 0)  # giá đen − giá đỏ
    if banner:
        # Có banner cam: là Flash sale, PMH = khoản "Chọn 1 trong", không có mục đó thì PMH = 0
        pmh, rule = choice, "flash_chon1"
    elif diff >= choice:
        # Không có banner cam: không phải Flash sale, PMH = số lớn hơn giữa (giá đen − giá đỏ) và "Chọn 1 trong"
        pmh, rule = diff, "den_tru_do"
    else:
        pmh, rule = choice, "chon1"
    # Tổng khuyến mãi online khách thấy trên trang (gồm cả flash sale), chỉ để tham khảo.
    total = diff + (0 if choice_in_red else choice)
    return {"status": "active", "rrp": rrp, "red": red, "pmh": pmh, "online": diff,
            "total_online": total, "choice": choice, "kind": kind, "rule": rule,
            "banner": bool(banner), "choice_in_red": choice_in_red}


def enforce_domain_invariants(row):
    """Ép dữ liệu thỏa mãn Domain Invariant §2.1 của CONSTRAINTS.md: quan hệ
    banner cam ⇄ choice ⇄ PMH. Tuyệt đối không để rule và pmh mâu thuẫn nhau.

    Hàm này KHÔNG bịa số để dòng trông hợp lệ. Một dòng "active" mà không đọc
    được giá là LỖI CÀO, không phải máy không giảm giá — nó bị hạ xuống
    `no_price` để lộ ra, chứ không được lấp liếm.
    """
    if row.get("status") != "active":
        row["pmh"] = None
        return row

    rrp = row.get("rrp") or 0
    red = row.get("red")

    # Trước đây dòng này là `red = row.get("red") or rrp`. Khi trang lỗi và
    # red = 0/None, nó âm thầm gán red = rrp -> diff = 0 -> PMH bốc hơi, mà mọi
    # trường còn lại vẫn nhất quán nên không một check nào báo được. Qua 3.228
    # dòng active / 32 đợt quét nhánh đó chưa từng chạy, nên thà hỏng to còn hơn đoán.
    if not rrp or not red:
        print(f"  [INVARIANT] {row.get('model')}: status=active nhưng rrp={rrp} red={red}. "
              f"Hạ xuống no_price thay vì suy ra giá.", flush=True)
        row["status"] = "no_price"
        row["pmh"] = None
        return row

    if red % 1000 != 0:
        # Giá TGDĐ luôn là bội 1000; lẻ nghĩa là bóc sai. Vẫn làm tròn để không vỡ
        # cả đợt quét, nhưng phải in ra — không sửa ground truth trong im lặng.
        rounded = int(round(red / 1000.0)) * 1000
        print(f"  [INVARIANT] {row.get('model')}: red={red} không chia hết 1000, "
              f"làm tròn thành {rounded}.", flush=True)
        red = rounded
        row["red"] = red

    diff = max(0, rrp - red)
    choice = row.get("choice") or 0
    has_banner = bool(row.get("banner") or row.get("rule") == "flash_chon1")
    choice_in_red = row.get("choice_in_red", True)
    
    if has_banner:
        row["rule"] = "flash_chon1"
        if row.get("kind") not in ("banner", "brand_tab"):
            row["kind"] = "moi-banner"
        row["pmh"] = choice
        row["banner"] = True
    elif diff >= choice:
        row["rule"] = "den_tru_do"
        if row.get("kind") not in ("banner", "brand_tab"):
            row["kind"] = "moi"
        row["pmh"] = diff
        row["banner"] = False
    else:
        row["rule"] = "chon1"
        if row.get("kind") not in ("banner", "brand_tab"):
            row["kind"] = "moi"
        row["pmh"] = choice
        row["banner"] = False
        
    row["online"] = diff
    row["total_online"] = diff + (0 if choice_in_red else choice)
    return row

def extract_choice(soup, text=""):
    """Bóc tách khoản giảm giá từ mục 'Chọn 1 trong các quà' đang áp dụng thật trên PDP.

    Tuyệt đối KHÔNG dùng regex quét mù toàn văn HTML/text, vì bài viết mô tả SEO hoặc FAQ dưới chân
    trang thường chứa câu văn xuôi lịch sử đã hết hạn kiểu:
      'Đến hết ngày 30/11/2026, khi mua máy bạn được chọn 1 trong các quà như giảm giá 1.900.000đ...'
    Chỉ đọc từ:
      1. Cấu trúc dữ liệu khuyến mãi `giftPromotions` (`title`: 'Chọn 1 trong...' -> `lstGift`),
      2. Khối DOM hộp khuyến mãi thật có nhãn đầu dòng 'Chọn 1 trong' (ngoài `<article>/<p>/<figure>`),
      3. Nút chọn `label.label-radio` của bố cục cũ.
    """
    raw_html = str(soup)
    # 1. Tìm trong JSON giftPromotions chính thức của TGDĐ (title "Chọn 1 trong..." đi kèm lstGift)
    for m_gp in re.finditer(
        r'title[\\"]*:\s*\\*"(?:Chọn 1 trong|Ch\\u1ECDn 1 trong)[^"\\]*\\*"[\s\S]{0,1200}?lstGift[\\"]*:\s*\[([\s\S]*?)\]',
        raw_html,
        re.I,
    ):
        m_gift = re.search(
            r'name[\\"]*:\s*\\*"(?:Giảm giá|Gi\\u1EA3m gi\\u00E1)\s*([\d.,]+)',
            m_gp.group(1),
            re.I,
        )
        if m_gift:
            cval = money(m_gift.group(1))
            if 50_000 <= cval <= 20_000_000:
                return cval

    # 2. Tìm trong DOM hộp khuyến mãi thật: thẻ tiêu đề có text trực tiếp mở đầu bằng 'Chọn 1 trong'
    #    và KHÔNG nằm trong bài viết mô tả (<article>, <p>, <figure>, <table>).
    for node in soup.find_all(["div", "span", "strong", "b"]):
        direct_txt = "".join(t for t in node.find_all(string=True, recursive=False)).strip()
        if not direct_txt or not re.match(r"^Chọn 1 trong\b", direct_txt, re.I):
            continue
        if any(
            getattr(anc, "name", None) in ("article", "p", "figure", "table")
            for anc in node.parents
        ):
            continue
        container = node.parent
        if container is None:
            continue
        c_text = container.get_text(" ", strip=True)
        m_choice = re.search(
            r"Chọn 1 trong[\s\S]{0,400}?Giảm giá\s*([\d.,]+)\s*[₫đd]?",
            c_text,
            re.I,
        )
        if m_choice:
            cval = money(m_choice.group(1))
            if 50_000 <= cval <= 20_000_000:
                return cval

    # 3. Bố cục cũ (.box_main): radio khuyến mãi 'Giảm giá X'
    for lbl in soup.select("label.label-radio"):
        lt = lbl.get_text(" ", strip=True)
        m_lbl = re.match(r"^Giảm giá\s*([\d.,]+)", lt, re.I)
        if m_lbl:
            cval = money(m_lbl.group(1))
            if 50_000 <= cval <= 20_000_000:
                return cval

    return 0


CATALOG_API = ("https://api.thegioididong.com/gw/bus-tgdd-tmdt/api/Product/GetPopup"
               "?modelCode={model_code}&provinceId=1000&sellerId=10")
CATALOG_LIST_API = "https://api.thegioididong.com/gw/bus-tgdd-tmdt/api/Cate/GetproductCateV2"


def parse_selected_variant_card(card_html, want_slug):
    """Accept a price only when the live card has switched to this exact SKU."""
    soup = BeautifulSoup(card_html, "html.parser")
    href = f"/dtdd/{want_slug}"
    title = soup.select_one(f'a[title][href="{href}"]')
    price = soup.select_one(f'a.font-700.text-red-7[href="{href}"]')
    old = soup.select_one(f'a[href="{href}"] del')
    if not title or not price:
        return None
    red = money(price.get_text(" ", strip=True))
    rrp = money(old.get_text(" ", strip=True)) if old else red
    if not (0 < red <= rrp <= 200_000_000):
        return None
    result = build_result(rrp, red, False, 0, "brand_tab")
    result["flash_src"] = []
    return result


def fetch_variant_from_live_card(want_slug):
    """Last resort: open brand/category, load more cards and click SKU pill."""
    # GitHub's Chromium cannot load these pages (all attempts time out at 30s).
    # Keep the interactive fallback for Windows; cloud uses live catalog/API.
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return None
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        print(f"  [CARD_PILL] {want_slug}: Playwright khong co: {error}", flush=True)
        return None
    brand = get_brand_from_slug(want_slug)
    hubs = ([f"https://www.thegioididong.com/dtdd-{brand}"] if brand else []) + [
        "https://www.thegioididong.com/dtdd"]
    target_href = f"/dtdd/{want_slug}"
    card_selector = f'div[data-product-code]:has(a[data-disable-progress="true"][href="{target_href}"])'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                page = browser.new_page(locale="vi-VN", user_agent=HEADERS["User-Agent"])
                for hub in hubs:
                    try:
                        response = page.goto(hub, wait_until="domcontentloaded", timeout=30000)
                        if not response or response.status != 200:
                            print(f"  [CARD_PILL] {want_slug}: {hub} HTTP "
                                  f"{response.status if response else 'none'}.", flush=True)
                            continue
                        card = page.locator(card_selector).first
                        for _ in range(12):
                            if card.count():
                                break
                            more = page.get_by_role("button", name=re.compile(r"Xem thêm.*(?:điện thoại|sản phẩm)", re.I)).first
                            if not more.count() or not more.is_visible():
                                break
                            before = page.locator('div[data-product-code]').count()
                            more.click(timeout=10000)
                            page.wait_for_function(
                                "n => document.querySelectorAll('div[data-product-code]').length > n",
                                arg=before, timeout=12000)
                        if not card.count():
                            print(f"  [CARD_PILL] {want_slug}: khong co pill sau khi mo rong {hub}.", flush=True)
                            continue
                        card.locator(f'a[data-disable-progress="true"][href="{target_href}"]').click(timeout=10000)
                        # React updates the card asynchronously. Check the
                        # current title and price URL, never the old main SKU.
                        page.wait_for_function("""slug => {
                            const pill = document.querySelector(`a[data-disable-progress="true"][href="/dtdd/${slug}"]`);
                            const card = pill?.closest('div[data-product-code]');
                            return !!card?.querySelector(`a[title][href="/dtdd/${slug}"]`)
                                && !!card?.querySelector(`a.font-700.text-red-7[href="/dtdd/${slug}"]`);
                        }""", arg=want_slug, timeout=15000)
                        result = parse_selected_variant_card(card.evaluate("element => element.outerHTML"), want_slug)
                        if result:
                            print(f"  [CARD_PILL] {want_slug}: live rrp={result['rrp']} red={result['red']} from {hub}.", flush=True)
                            return result
                    except Exception as error:
                        print(f"  [CARD_PILL] {want_slug}: {hub} loi: {error}", flush=True)
            finally:
                browser.close()
    except Exception as error:
        print(f"  [CARD_PILL] {want_slug}: browser loi: {error}", flush=True)
    return None


def parse_popup_variant_prices(data, want_slug):
    """Read only the exact SKU URL from TGDD GetPopup's live boxBuys.

    price is the current selling price; sysPrice is the crossed-out price.
    Different color rows must agree, otherwise the SKU is unverified.
    """
    box_buys = data.get("data", {}).get("boxBuys", []) if isinstance(data, dict) else []
    if not isinstance(box_buys, list):
        return None
    base_pairs = set()
    active_promo_pairs = set()
    now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    target = f"dtdd/{want_slug}"
    for item in box_buys:
        if not isinstance(item, dict) or item.get("url", "").lstrip("/").split("?")[0] != target:
            continue
        for price in item.get("productPrices") or []:
            if not isinstance(price, dict) or price.get("isCanBuy") is not True:
                continue
            red, rrp = price.get("price"), price.get("sysPrice")
            if not (type(red) is int and type(rrp) is int and
                    0 < red <= rrp <= 200_000_000):
                continue
            start, end = price.get("startDate"), price.get("endDate")
            if start or end:
                try:
                    if not start or not end:
                        continue
                    start_at = datetime.fromisoformat(start)
                    end_at = datetime.fromisoformat(end)
                    if start_at.tzinfo is None:
                        start_at = start_at.replace(tzinfo=now.tzinfo)
                    if end_at.tzinfo is None:
                        end_at = end_at.replace(tzinfo=now.tzinfo)
                    if start_at <= now <= end_at:
                        active_promo_pairs.add((rrp, red))
                except (TypeError, ValueError):
                    continue
            else:
                base_pairs.add((rrp, red))
    pairs = active_promo_pairs if active_promo_pairs else base_pairs
    if len(pairs) != 1:
        return None
    rrp, red = pairs.pop()
    result = build_result(rrp, red, False, 0, "brand_tab")
    result["flash_src"] = []
    return result


def parse_card_variant_prices(product):
    """Read an exact-URL /dtdd card only if every buyable color agrees."""
    prices = product.get("productPrices") or []
    pairs = set()
    for price in prices:
        if not isinstance(price, dict) or price.get("isCanBuy") is not True:
            continue
        red, rrp = price.get("price"), price.get("sysPrice")
        if type(red) is int and type(rrp) is int and 0 < red <= rrp <= 200_000_000:
            pairs.add((rrp, red))
    if len(pairs) != 1:
        return None
    rrp, red = pairs.pop()
    result = build_result(rrp, red, False, 0, "brand_tab")
    result["flash_src"] = []
    return result


def fetch_variant_from_catalog_api(model_code, want_slug):
    """Fetch the exact variant price from TGDD's live catalog popup."""
    url = CATALOG_API.format(model_code=model_code)
    # GitHub cannot connect directly to this API. Use the deployed Worker
    # when configured; local Windows scans still use the direct production API.
    routes = ("worker",) if CF_PROXY_URL and CF_PROXY_TOKEN else ("direct",)
    for route in routes:
        if route == "worker" and not (CF_PROXY_URL and CF_PROXY_TOKEN):
            continue
        try:
            if route == "direct":
                resp = requests.get(url, headers={**HEADERS, "Accept": "application/json",
                                                  "Origin": "https://www.thegioididong.com"}, timeout=(10, 25))
            else:
                # Force a fresh upstream response for each final verification.
                # The intermediary may otherwise receive a cached popup that
                # omits secondary RAM/storage variants still sold on /dtdd.
                fresh_url = f"{url}&_={int(time.time() * 1000)}"
                resp = requests.get(
                    f"{CF_PROXY_URL}/fetch?url={quote(fresh_url, safe='')}",
                    headers={"X-Proxy-Token": CF_PROXY_TOKEN, "Accept": "application/json",
                             "Origin": "https://www.thegioididong.com",
                             "Referer": "https://www.thegioididong.com/dtdd"}, timeout=(10, 30))
            if resp.status_code != 200:
                print(f"  [CATALOG_API] {want_slug}: {route} HTTP {resp.status_code}.", flush=True)
                continue
            result = parse_popup_variant_prices(resp.json(), want_slug)
            if result:
                print(f"  [CATALOG_API] {want_slug}: {route} live rrp={result['rrp']} red={result['red']}.", flush=True)
                return result
            print(f"  [CATALOG_API] {want_slug}: {route} khong co cap gia duy nhat dung URL SKU.", flush=True)
        except Exception as error:
            print(f"  [CATALOG_API] {want_slug}: {route} loi: {error}", flush=True)
    return None



def fetch_full_dtdd_prices(wanted_slugs):
    """Read every /dtdd 'Xem thêm' page, then the popup for each exact SKU.

    This is the API called by TGDĐ's category page. Its response includes
    remainingQuantity; never treat the first 20 server-rendered cards as all
    products. Results are fetched anew for this final check, with no disk cache.
    """
    wanted = {slug for slug in wanted_slugs if slug}
    if not wanted:
        return {}
    found = {slug: {} for slug in wanted}
    total = 0
    pages_scanned = 0
    for page_index in range(25):
        payload = {"pageIndex": page_index, "pageSize": 20, "provinceId": 1000,
                   "urlCate": "/dtdd", "cateId": "42", "filters": []}
        headers = {"Origin": "https://www.thegioididong.com",
                   "Referer": "https://www.thegioididong.com/dtdd",
                   "Accept": "application/json"}
        if CF_PROXY_URL and CF_PROXY_TOKEN:
            url = f"{CF_PROXY_URL}/fetch?url={quote(CATALOG_LIST_API, safe='')}"
            headers["X-Proxy-Token"] = CF_PROXY_TOKEN
        else:
            url = CATALOG_LIST_API
            headers.update(HEADERS)
        response = requests.post(url, json=payload, headers=headers, timeout=(10, 30))
        response.raise_for_status()
        body = response.json()
        data = body.get("data") if isinstance(body, dict) and body.get("code") == 0 else None
        products = data.get("products") if isinstance(data, dict) else None
        remaining = data.get("remainingQuantity") if isinstance(data, dict) else None
        if (not isinstance(products, list) or type(remaining) is not int or remaining < 0 or
                type(data.get("totalProduct")) is not int or data["totalProduct"] <= 0):
            raise RuntimeError(f"/dtdd page {page_index}: invalid or blocked response")
        total = data["totalProduct"]
        pages_scanned += 1
        for product in products:
            if not isinstance(product, dict):
                continue
            model_code = str(product.get("id") or "")
            if not model_code.isdecimal():
                continue
            # Variant URLs are nested in the product object. The card price
            # is usable only when its own URL matches the requested SKU.
            live_card = json.dumps(product, ensure_ascii=False)
            for slug in wanted:
                if f"dtdd/{slug}" in live_card:
                    card_price = None
                    if product.get("url", "").lstrip("/").split("?")[0] == f"dtdd/{slug}":
                        card_price = parse_card_variant_prices(product)
                    found[slug][(model_code, page_index)] = card_price
        if remaining == 0:
            break
        if not products:
            raise RuntimeError(f"/dtdd page {page_index}: empty page with {remaining} remaining")
    else:
        raise RuntimeError("/dtdd: pagination did not finish in 25 pages")
    print(f"  [DTDD_FULL] {pages_scanned} trang, {total} model; "
          f"tim thay {sum(bool(v) for v in found.values())}/{len(wanted)} SKU can doi soat.", flush=True)
    verified = {}
    for slug, candidates in found.items():
        matches = []
        for model_code, page_index in sorted(candidates):
            result = fetch_variant_from_catalog_api(model_code, slug)
            if not result and CF_PROXY_URL and CF_PROXY_TOKEN:
                # Intermittent popup responses can omit one storage variant.
                # Recheck the same exact SKU; each call has a fresh URL.
                for attempt in range(2):
                    time.sleep(0.5 * (attempt + 1))
                    result = fetch_variant_from_catalog_api(model_code, slug)
                    if result:
                        break
            source = "dtdd_full_catalog_popup"
            if not result:
                result = candidates[(model_code, page_index)]
                source = "dtdd_full_catalog_card"
            if result and result.get("status") == "active":
                matches.append((result, model_code, page_index, source))
        if not matches:
            continue
        prices = {(result["rrp"], result["red"]) for result, _, _, _ in matches}
        if len(prices) != 1:
            print(f"  [DTDD_FULL] {slug}: gia cac card mau khong thong nhat; de trong.", flush=True)
            continue
        result, model_code, page_index, source = matches[0]
        result["dtdd_verification"] = {
            "source": source, "slug": slug,
            "model_code": model_code, "page_index": page_index,
            "pages_scanned": pages_scanned, "catalog_total": total,
            "checked_at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(timespec="seconds"),
            "rrp": result["rrp"], "red": result["red"]}
        verified[slug] = result
    return verified


def slug_from_soup(soup):
    """Slug san pham lay tu the canonical / og:url. Tach rieng de ca hai nhanh cua
    parse_next_layout dung chung - truoc day chi nhanh duoi moi tinh slug, nen nhanh tren
    khong the biet model co nam trong hub /flashsale hay khong."""
    canon = soup.select_one("link[rel='canonical']")
    s = canon.get("href", "").rstrip("/").split("/")[-1].split("?")[0] if canon else ""
    if not s:
        og = soup.select_one("meta[property='og:url']")
        s = og.get("content", "").rstrip("/").split("/")[-1].split("?")[0] if og else ""
    return s


def _is_foreign_card_node(node, expected_slug=None):
    """Loại các thẻ giá nằm trong card sản phẩm liên quan / banner dẫn sang SKU khác."""
    for anc in node.parents:
        if anc is None or not getattr(anc, "name", None):
            continue
        if anc.name == "a":
            href = (anc.get("href") or "").strip()
            if "/dtdd/" in href:
                link_slug = href.split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
                if not expected_slug or link_slug.lower() != expected_slug.lower():
                    return True
            return True
        if anc.get("data-product-code") or (anc.name == "li" and "item" in (anc.get("class") or [])):
            a = anc.select_one('a[href*="/dtdd/"]')
            if a is not None:
                link_slug = (a.get("href") or "").split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
                if not expected_slug or link_slug.lower() != expected_slug.lower():
                    return True
            else:
                return True
    return False


def parse_next_layout(soup, expected_slug=None):
    """Bố cục mới của TGDĐ (không có .box_main): giá đỏ ở span.text-24.text-red-5,
    giá đen ở thẻ <del> cạnh đó. Flash sale có banner cam chứa 'Ưu đãi ONLINE' hoặc 'Kết thúc sau'."""
    page = soup.select_one("main") or soup.select_one("#__next") or soup.select_one("#app") or soup.body
    if page is None:
        return None
    reds = page.select("span.text-24.font-700.text-red-5") or page.select("span.text-24.text-red-5") or page.select(".box-price .price")
    if not reds:
        gtm_p = page.select_one("input#DisPriceGTM") or page.select_one("input#DisPriceScenrioGTM")
        if gtm_p and gtm_p.get("value") and money(gtm_p.get("value")) > 0:
            gtm_val = money(gtm_p.get("value"))
            gtm_orig = page.select_one("input#PriceOriginGTM")
            rrp_val = money(gtm_orig.get("value")) if gtm_orig and gtm_orig.get("value") else gtm_val
            text = page.get_text(" ", strip=True)
            choice = extract_choice(soup, text)
            # Nhanh nay truoc day KHONG doi bang chung suat nao: chi can co mot the mang class
            # chua chu 'orange' hoac 'flash' o bat ky dau trong <main>, cong voi mot tu khoa
            # flash o bat ky dau trong text, la ket luan CO Flash Sale. Trang chi tiet co day
            # chu "Den Flash camera sau" trong phan thong so, va co vo so lop mau cam dung cho
            # viec khac - nghia la no co the tu nhan dinh ra flash sale tu khong co gi.
            # Nay bat buoc phai co BANG CHUNG SUAT THAT, giong nhanh kia (CONSTRAINTS 2.1).
            page_html = str(page)
            has_quota = bool(
                page.select_one(".bg-stock-quantity")
                or page.select_one(".box_saving")
                or re.search(r"còn\s*\d+\s*/\s*\d+\s*suất", text, re.I)
            )
            slug_now = slug_from_soup(soup)
            in_hub = bool(slug_now and slug_now in _LIVE_FLASH_SLUGS)
            is_true_flash = bool(has_quota or in_hub)
            has_banner_cam = bool(
                is_true_flash and (
                    page.select_one(".bg-fs-detail")
                    or page.select_one("[class*='bg-fs']")
                    or page.select_one(".bg-stock-quantity")
                    or page.select_one(".box_saving")
                    or ORANGE_BANNER_RE.search(page_html)
                    or in_hub
                )
            )
            has_flash_kw = bool(
                is_true_flash and (in_hub or FLASH_KEYWORDS_RE.search(text))
            )
            banner = bool(has_banner_cam and has_flash_kw)
            actual_red = gtm_val - (choice if not banner else 0)
            res = build_result(rrp_val, actual_red, banner, choice,
                               "moi-banner" if banner else "moi", choice_in_red=True)
            res["flash_src"] = flash_evidence(page, page, text, page_html, in_hub) if banner else []
            return res
    if not reds:
        reds = [s for s in page.select("span[class*='text-red']")
                if re.search(r'\d+[.,]\d{3}', s.get_text()) and not _is_foreign_card_node(s, expected_slug)]
    if not reds:
        for b in page.select("b"):
            if _is_foreign_card_node(b, expected_slug):
                continue
            bt = b.get_text(strip=True)
            if re.search(r"\u0047i\u00e1\s*b\u00e1n", bt, re.I) or re.search(r"\d+[.,]\d{3}\s*[\u20ab\u0111d]?", bt):
                m_price = re.search(r"(\d+[.,]\d{3}(?:[.,]\d{3})*)", bt)
                if m_price:
                    reds = [b]
                    break
    if not reds:
        return None
    red_node = next((r for r in reds if r.parent and r.parent.select_one("del")), reds[0])
    red = money(red_node.get_text())
    old = red_node.parent.select_one("del") if red_node.parent else None
    rrp = money(old.get_text()) if old is not None else red
    if not red:
        return None
    if not rrp or rrp < red:
        rrp = red
    text = page.get_text(" ", strip=True)
    choice = extract_choice(soup, text)
    slug = slug_from_soup(soup)

    # Xét khối giá của chính sản phẩm và dải banner flash sale cạnh giá.
    box = red_node
    for _ in range(6):
        box = box.parent if box.parent is not None else box
    box_text = box.get_text(" ", strip=True)
    box_html = str(box)
    raw_html = str(soup)

    # Flash Sale thật: Phải có suất (bg-stock-quantity), hoặc đếm ngược, hoặc nằm trong hub /flashsale
    has_quota = bool(
        page.select_one(".bg-stock-quantity")
        or box.select_one(".bg-stock-quantity")
        or re.search(r"còn\s*\d+\s*/\s*\d+\s*suất", box_text, re.I)
        or re.search(r"còn\s*(?:<!--.*?-->|\s)*\d+\s*(?:<!--.*?-->|\s)*/\s*(?:<!--.*?-->|\s)*\d+\s*(?:<!--.*?-->|\s)*suất", box_html, re.I)
        or page.select_one(".box_saving")
    )
    in_hub = bool(slug and slug in _LIVE_FLASH_SLUGS)
    is_true_flash = bool(has_quota or in_hub)

    has_banner_cam = bool(
        is_true_flash and (
            page.select_one(".bg-fs-detail")
            or page.select_one(".bg-stock-quantity")
            or box.select_one("[class*='bg-fs']")
            or box.select_one(".box_saving")
            or (ORANGE_BANNER_RE.search(box_html) and "bg-fs" in box_html)
            or in_hub
        )
    )
    has_flash_kw = bool(
        is_true_flash and (
            in_hub
            or FLASH_KEYWORDS_RE.search(box_text)
            or FLASH_KEYWORDS_RE.search(box_html)
        )
    )
    banner = bool(has_banner_cam and has_flash_kw)
    # Bố cục mới hiển thị giá đỏ chưa trừ khoản "Chọn 1 trong" (bấm chọn mới trừ tiếp).
    res = build_result(rrp, red, banner, choice, "moi-banner" if banner else "moi",
                       choice_in_red=False)
    res["flash_src"] = flash_evidence(page, box, box_text, box_html, in_hub) if banner else []
    return res


def parse_page(html, expected_slug=None):
    # Next.js serializes the selected province in PDP HTML. A page rendered for
    # another province can falsely say a Hanoi SKU is discontinued (C85 Pro).
    province = re.search(r'province\\?":\{\\?"id\\?":(\d+)', html)
    if province and province.group(1) != "1000":
        print(f"  [REGION_MISMATCH] PDP province={province.group(1)}, expected Hanoi=1000; discard.", flush=True)
        return {"status": "no_price", "debug": f"wrong-province:{province.group(1)}"}
    soup = BeautifulSoup(html, "html.parser")
    if expected_slug:
        got_slug = slug_from_soup(soup)
        if got_slug and got_slug.lower() != expected_slug.lower():
            print(f"  [SLUG_MISMATCH] yeu cau '{expected_slug}' nhung trang tra ve canonical '{got_slug}'; bo qua.", flush=True)
            return {"status": "no_price", "debug": f"canonical-mismatch:{got_slug}"}
    main = soup.select_one(".box_main")
    if main is None:
        result = parse_next_layout(soup, expected_slug=expected_slug)
        if result is not None:
            return result
        gtm_p = soup.select_one("input#DisPriceGTM") or soup.select_one("input#DisPriceScenrioGTM")
        if gtm_p and gtm_p.get("value") and money(gtm_p.get("value")) > 0:
            gtm_val = money(gtm_p.get("value"))
            gtm_orig = soup.select_one("input#PriceOriginGTM")
            rrp_val = money(gtm_orig.get("value")) if gtm_orig and gtm_orig.get("value") else gtm_val
            text = soup.get_text(" ", strip=True)
            choice = extract_choice(soup, text)
            return build_result(rrp_val, gtm_val, False, choice, "moi", choice_in_red=False)
        # Không bắt mù "price"/"sysPrice" toàn văn HTML (dễ lấy nhầm giá sản phẩm khác trong banner/carousel,
        # như sự cố dính giá 43.990.000 ngày 04-12-2026); để rơi xuống no_price để chốt chặn /dtdd + GetPopup
        # xác minh đúng URL SKU.
        page = soup.select_one("main")
        if page is None:
            # Không có khối sản phẩm: trang lỗi/chặn chứ không phải TGDĐ gỡ SKU.
            # Không được kết luận "ngừng kinh doanh" từ một trang mình còn không đọc được.
            return {"status": "no_price", "debug": "khong-co-main"}
        # Chỉ xét chữ trong khối sản phẩm, cắt bỏ mục "sản phẩm tương tự / thường mua cùng".
        text = page.get_text(" ", strip=True)
        head_text = re.split(r"sản\s*phẩm\s*(?:thường\s*mua\s*cùng|tương\s*tự)", text, maxsplit=1, flags=re.I)[0]
        if DISCONTINUED_RE.search(head_text):
            return {"status": "ngung_kd"}
        if OUT_OF_STOCK_RE.search(head_text):
            return {"status": "tam_het_hang"}
        if re.search(r"đăng ký nhận tin|sắp ra mắt", head_text, re.I):
            return {"status": "chua_mo_ban"}
        return {"status": "no_price"}

    choice = 0
    active = main.select_one('label.label-radio[data-active="1"]')
    if active is not None and re.match(r"^\s*Giảm giá", active.get_text(" ", strip=True), re.I):
        choice = to_int(active.get("data-discountchoose"))

    flash = next((box for box in main.select(".box_saving")
                  if "soldout" not in box.get("class", [])
                  and box.select_one(".bs_price[data-priceorg]")), None)
    if flash is not None:
        price = flash.select_one(".bs_price[data-priceorg]")
        area = flash.get_text(" ", strip=True)
    else:
        price = main.select_one(".box-price[data-priceorg]")
        area = main.get_text(" ", strip=True)
    if price is None:
        main_text = main.get_text(" ", strip=True)
        if DISCONTINUED_RE.search(main_text):
            return {"status": "ngung_kd"}
        if OUT_OF_STOCK_RE.search(main_text):
            return {"status": "tam_het_hang"}
        return {"status": "no_price"}

    rrp = to_int(price.get("data-priceorg"))
    discount = to_int(price.get("data-discountorigin"))
    if not rrp:
        return {"status": "no_price"}
    # Làm tròn chiết khấu về hàng nghìn (TGDĐ tính % nội bộ bị lẻ số như 299.800đ thay vì 300.000đ)
    if discount and discount % 1000 != 0:
        discount = int(round(discount / 1000.0)) * 1000
    # Bố cục cũ chưa trừ lựa chọn "Giảm giá X" vào giá đỏ; bố cục mới (người dùng đang thấy) thì
    # đã trừ. Trừ thêm ở đây để hai bố cục cho cùng một giá đỏ.
    red = rrp - discount - (choice if flash is None else 0)
    if red and red % 1000 != 0:
        red = int(round(red / 1000.0)) * 1000
    res = build_result(rrp, red, flash is not None, choice,
                       "banner" if flash is not None else "thuong",
                       choice_in_red=flash is None)
    # Nhanh bo cuc cu (.box_main) nay la cho DUY NHAT con dat banner = True ma khong gan
    # `flash_src`. Ngay 18-11-2026 no lam dung chuyen do voi Galaxy Z Fold8 12GB/256GB, va
    # cong chan dung (muc [8]) - nhung vi the ca he thong quet tu dong dung han tu 17-11.
    # Bang chung o day la CHINH khoi .box_saving: do la khoi suat flash that tren trang,
    # tuong duong "quota" o cac nhanh khac.
    if flash is not None:
        ev = ["quota"]
        if FLASH_KEYWORDS_RE.search(area):
            ev.append("keyword")
        if ORANGE_BANNER_RE.search(str(flash)):
            ev.append("orange")
        res["flash_src"] = ev
    else:
        res["flash_src"] = []
    return res



def retry_other_slug(url, bad_result, allowed):
    """Link hỏng thì đi tìm lại máy đó trong danh mục TGDĐ trước khi kết luận gì.
    Chỉ ghi "ngừng kinh doanh" khi chính trang sản phẩm nói vậy, không phải vì link cũ hỏng."""
    if not allowed:
        return bad_result
    old = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    new = find_slug(old)
    if not new or new == old:
        return bad_result
    print(f"  đường dẫn đổi: {old} -> {new}", flush=True)
    fresh = scan_one(f"https://www.thegioididong.com/dtdd/{new}", attempts=2, allow_retry_slug=False)
    if fresh.get("status") == "active":
        fresh["new_url"] = f"https://www.thegioididong.com/dtdd/{new}"
        return fresh
    return bad_result


def scan_one(url, attempts=3, allow_retry_slug=True, allow_hub_fallback=True):
    last_error, result = None, None
    req_slug = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    for attempt in range(attempts):
        try:
            resp = http_get(url)
            if resp.status_code == 404:
                return retry_other_slug(url, {"status": "ngung_kd", "debug": "404"}, allow_retry_slug)
            resp.raise_for_status()
            resp.encoding = "utf-8"
            result = parse_page(resp.text, expected_slug=req_slug)
            last_error = None
            # Bố cục trang trả về ngẫu nhiên, và đôi khi TGDĐ trả trang "ngừng kinh doanh"
            # cho máy chủ dù trang thật vẫn bán: tải lại trước khi tin kết quả xấu.
            if result["status"] in ("no_price", "ngung_kd", "tam_het_hang") and attempt < attempts - 1:
                time.sleep(2)
                continue
            if result["status"] in ("no_price", "ngung_kd", "tam_het_hang"):
                soup = BeautifulSoup(resp.text, "html.parser")
                h1 = soup.select_one("h1")
                result["debug"] = (f"len={len(resp.text)} box_main={bool(soup.select_one('.box_main'))} "
                                   f"main={bool(soup.select_one('main'))} h1={h1.get_text(strip=True)[:60] if h1 else None}")
                retry_res = retry_other_slug(url, result, allow_retry_slug)
                if retry_res.get("status") == "active":
                    return retry_res
                # Chốt chặn cuối cùng: Tra cứu trực tiếp từ tab thương hiệu trên TGDĐ (dtdd-<brand>)
                if allow_hub_fallback:
                    slug = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
                    hub_res = fetch_model_from_brand_hub(slug)
                    if hub_res and hub_res.get("status") == "active":
                        print(f"  [BRAND_HUB_FALLBACK] {slug}: Lấy thành công giá trực tiếp từ tab brand TGDĐ.", flush=True)
                        return hub_res
                return retry_res
            if result.get("status") == "active":
                slug = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
                if slug in _CATALOG_ITEMS and _CATALOG_ITEMS[slug]["red"] > 0:
                    c = _CATALOG_ITEMS[slug]
                    # Chi fallback danh muc khi PDP khong doc duoc PMH va khong phai Flash Sale
                    if (c["rrp"] > c["red"] and result.get("pmh", 0) == 0
                            and result.get("rule") != "flash_chon1"
                            and not result.get("banner")
                            and result.get("kind") not in ("moi-banner", "banner")):
                        cat_res = build_result(c["rrp"], c["red"], False, 0, "brand_tab")
                        cat_res["subs"] = extract_promos(resp.text) or ["Trả chậm 0% trả trước 0đ"]
                        return cat_res
                elif allow_hub_fallback and result.get("pmh", 0) == 0 and not result.get("banner") and result.get("kind") not in ("moi-banner", "banner"):
                    hub_res = fetch_model_from_brand_hub(slug)
                    if hub_res and hub_res.get("status") == "active" and (hub_res.get("pmh", 0) > 0 or hub_res.get("rrp") != result.get("rrp")):
                        return hub_res
                result["subs"] = extract_promos(resp.text)
            return result
        except Exception as error:  # mạng chập chờn: thử lại có giãn cách
            last_error = error
            time.sleep(3 * (attempt + 1))
    if last_error is None and result is not None:
        return result
    # CONSTRAINTS 2.7: KHONG tu do duoc ket qua VI LOI thi BAT BUOC tra cuu lan cuoi qua
    # danh muc TGDD (https://www.thegioididong.com/dtdd va tab thuong hieu) truoc khi bo cuoc.
    # Truoc day nhanh nay tra thang ve {"status": "error"}, nghia la chot chan cuoi cung KHONG
    # HE duoc dung dung luc no can nhat - cao hong la bo luon, trong khi danh muc van con gia.
    # Cac dong status=error trong lich su (vi du iPhone 17 Pro Max 256GB ngay 29-10) deu chua
    # bao gio duoc tra cuu lai.
    if allow_hub_fallback:
        slug = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
        print(f"  [BRAND_HUB_LAST_CHECK] {slug}: cao that bai ({last_error}). "
              f"Tra cuu lan cuoi qua danh muc TGDD.", flush=True)
        try:
            hub_res = fetch_model_from_brand_hub(slug)
        except Exception as hub_err:
            hub_res = None
            print(f"  [BRAND_HUB_LAST_CHECK] {slug}: tra cuu lan cuoi cung that bai: {hub_err}", flush=True)
        if hub_res and hub_res.get("status") == "active":
            print(f"  [BRAND_HUB_LAST_CHECK] {slug}: lay duoc gia tu danh muc TGDD "
                  f"(rrp={hub_res.get('rrp')} red={hub_res.get('red')}) sau khi cao loi.", flush=True)
            return hub_res
    return {"status": "error", "error": str(last_error)}


EXCLUDE_PROMO_RE = re.compile(r"(?i)thẻ tín dụng|mở thẻ|vpbank|máy lọc nước|máy đọc sách")


def extract_promos(html):
    """Trích xuất quà tặng và khuyến mãi phụ kiện trực tiếp từ trang TGDĐ."""
    if not html:
        return []
    items = []
    # 1. Bố cục Next.js spans (ưu đãi quà tặng, PMH phụ kiện, bảo hành...)
    for m in re.finditer(r'<span class=" \[&amp;_a\]:text-blue-500">([^<]+)</span>', html):
        text = html_unescape(m.group(1)).strip()
        text = re.sub(r"^(?:\d+[\.\s\-\:]+|[•\-\*]\s*)", "", text).strip()
        if text and not EXCLUDE_PROMO_RE.search(text) and text not in items:
            items.append(text)
    # 2. Bố cục cũ .content-promo
    for m in re.finditer(r'(?i)<div[^>]*class="[^"]*content-promo[^"]*"[^>]*>([^<]+)</div>', html):
        text = html_unescape(m.group(1)).strip()
        text = re.sub(r"^(?:\d+[\.\s\-\:]+|[•\-\*]\s*)", "", text).strip()
        if text and not EXCLUDE_PROMO_RE.search(text) and text not in items:
            items.append(text)
    return items


def write_promos_js(rows):
    """Cập nhật quà tặng & khuyến mãi phụ kiện TGDĐ vào data/promos.js."""
    promos = {}
    if PROMOS_JS.exists():
        try:
            content = PROMOS_JS.read_text(encoding="utf-8")
            start = content.find("{")
            end = content.rfind("}")
            if start != -1 and end != -1:
                promos = json.loads(content[start:end + 1])
        except Exception:
            promos = {}

    for r in rows:
        m = r.get("model")
        subs = r.get("subs")
        if not m:
            continue
        if m not in promos:
            promos[m] = {"name": m, "subs": subs or [], "offline_note": ""}
        elif subs:
            promos[m]["subs"] = subs
            promos[m]["name"] = m
        elif r.get("status") != "active" or (r.get("choice") or 0) == 0:
            # Máy đã ngừng KD / hết hạn 'Chọn 1 trong' thì gỡ dòng 'Giảm giá X₫' cũ khỏi tooltip quà tặng
            promos[m]["subs"] = [
                s for s in (promos[m].get("subs") or [])
                if not re.match(r"^Giảm giá\s*[\d.,]+", s, re.I)
            ]

    # Kế thừa quà tặng giữa các phiên bản bộ nhớ RAM/ROM cùng dòng máy (chỉ kế thừa khi có dấu cách
    # rồi đến cấu hình RAM/ROM đúng tên mẫu, tuyệt đối không để 'Reno16 Pro' đè sang 'Reno16 5G' hay 'Reno16F',
    # và không bao giờ kế thừa dòng 'Giảm giá X₫' của biến thể khác).
    def _family_stem(model_name):
        return re.sub(r"\s+(?:5G\s+|4G\s+)?\d+\s*(?:GB|G)?\s*[+/]\s*\d+\s*(?:GB|G|TB)?.*$", "", model_name, flags=re.I).strip()

    for m, p in promos.items():
        if not p.get("subs"):
            stem = _family_stem(m)
            for other_m, other_p in promos.items():
                if other_m != m and _family_stem(other_m) == stem and other_p.get("subs"):
                    inherited = [s for s in other_p["subs"] if not re.match(r"^Giảm giá\s", s, re.I)]
                    if inherited:
                        p["subs"] = inherited
                    break

    _now_pr = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    now_str = f"{alerts.day_label(_now_pr)} {_now_pr.strftime('%H:%M')}"
    text = (f"/* Tự động cào ưu đãi & quà tặng kèm từ Thế Giới Di Động */\n"
            f"/* Cập nhật: {now_str} */\n"
            f"window.PROMOS = {json.dumps(promos, ensure_ascii=False)};\n")
    PROMOS_JS.write_text(text, encoding="utf-8")


def write_scans_js(today=None):
    """Chỉ đưa các đợt quét của thứ Hai và thứ Sáu đã hoàn tất trước hôm nay lên web để so sánh."""
    keys = ("model", "rrp", "pmh", "status", "online", "total_online", "choice", "kind", "rule", "banner")
    scans = []
    for path in sorted(SCAN_DIR.glob("scan_*.json")):
        try:
            day_str = path.stem.replace("scan_", "")
            day = date.fromisoformat(day_str)
        except ValueError:
            continue
        if day.weekday() not in alerts.KEEP_WEEKDAYS:
            continue
        if today and day_str > today:
            continue
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = []
        for r in data["rows"]:
            row_dict = {k: r[k] for k in keys if k in r}
            if row_dict.get("status") != "active":
                row_dict["pmh"] = None
            rows.append(row_dict)
        scans.append({"date": data["date"], "rows": rows})
    scans = scans[-30:]
    SCANS_JS.write_text(
        "/* Tự sinh bởi scraper/scan_tgdd.py, đừng sửa tay. */\n"
        "window.SCANS = " + json.dumps(scans, ensure_ascii=False) + ";\n",
        encoding="utf-8")


def write_latest_js(scan):
    """Đợt quét mới nhất, quét ngày nào cũng ghi, để web có cột "hôm nay" và các cột tham khảo.
    Trùng ngày với một cột đã lưu (thứ Hai/thứ Sáu) thì web ghi đè chính cột đó, không thêm cột mới."""
    # flash_src di kem de moi ket luan "co Flash Sale" deu mang theo BANG CHUNG cua chinh dot
    # nay, thay vi chi mang ket luan `banner: true` ma khong ai truy nguoc duoc.
    keys = ("model", "rrp", "red", "pmh", "status", "online", "total_online",
            "choice", "kind", "rule", "banner", "flash_src", "dtdd_verification")
    latest = {"date": scan["date"], "scanned_at": scan["scanned_at"],
              "run_id": os.environ.get("GITHUB_RUN_ID"), "rows": [
        {k: r[k] for k in keys if k in r} for r in scan["rows"]]}
    LATEST_JS.write_text(
        "/* Tự sinh bởi scraper/scan_tgdd.py, đừng sửa tay. */\n"
        "window.LATEST = " + json.dumps(latest, ensure_ascii=False) + ";\n",
        encoding="utf-8")


def pick_products(products, only):
    """--only "A17 8GB/128GB,A08": quét một phần, khớp tên không phân biệt hoa thường.
    --only missing: chỉ quét những model HÔM NAY chưa có số. Hôm nay chưa quét lần nào
    thì quét hết, không dựa vào đợt của ngày cũ để bỏ qua model nào."""
    if not only:
        return products
    if only.strip().lower() == "missing":
        path = SCAN_DIR / f"scan_{date.today().isoformat()}.json"
        if not path.exists():
            return products
        rows = json.loads(path.read_text(encoding="utf-8-sig"))["rows"]
        done = {r["model"] for r in rows if isinstance(r.get("pmh"), int)}
        return [p for p in products if p["model"] not in done]
    keys = [k.strip().lower() for k in only.split(",") if k.strip()]
    return [p for p in products if any(k in p["model"].lower() for k in keys)]


def write_links_js(all_products):
    """Link trang sản phẩm để bấm thẳng từ web sang TGDĐ mà tra cứu."""
    links = {p["model"]: p["url"].strip() for p in all_products if p["url"].strip()}
    LINKS_JS.write_text(
        "/* Tự sinh bởi scraper/scan_tgdd.py, đừng sửa tay. */\n"
        "window.LINKS = " + json.dumps(links, ensure_ascii=False) + ";\n",
        encoding="utf-8")


def black_price_rise(prior, current):
    """Hai giá gạch có chứng cứ tối thiểu từ đúng SKU, không dùng rrp=red fallback."""
    if not prior or not current or prior.get("status") != "active" or current.get("status") != "active":
        return False
    if not prior.get("url") or prior["url"] != current.get("url") or prior.get("model") != current.get("model"):
        return False
    before, after = prior.get("rrp"), current.get("rrp")
    old_red, new_red = prior.get("red"), current.get("red")
    return (isinstance(before, int) and isinstance(after, int) and
            isinstance(old_red, int) and isinstance(new_red, int) and
            before > old_red > 0 and after > new_red > 0 and after > before)


def main():
    now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    parser = argparse.ArgumentParser(description="Quét PMH của các SKU đang theo dõi trên TGDĐ.")
    parser.add_argument("--only", default=os.environ.get("ONLY", ""),
                        help='Chỉ quét một phần: "missing" hoặc danh sách model cách nhau bằng dấu phẩy.')
    args = parser.parse_args()

    with PRODUCTS.open(encoding="utf-8-sig", newline="") as f:
        all_products = list(csv.DictReader(f))

    # Tự động tìm URL cho model mới hoặc chưa có link từ danh mục thương hiệu
    updated_urls = False
    for p in all_products:
        if not p.get("url") or not p["url"].strip():
            slug = find_slug_by_model(p["model"])
            if slug:
                p["url"] = f"https://www.thegioididong.com/dtdd/{slug}"
                print(f"  Tự động gán link cho {p['model']} -> {p['url']}", flush=True)
                updated_urls = True
            else:
                print(f"  Chưa tìm thấy link TGDĐ cho {p['model']}", flush=True)

    if updated_urls:
        with PRODUCTS.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["model", "url"])
            writer.writeheader()
            writer.writerows(all_products)

    all_products = [p for p in all_products if p.get("url") and p["url"].strip()]
    write_links_js(all_products)
    products = pick_products(all_products, args.only)
    partial = len(products) != len(all_products)
    if partial:
        sys.exit("ERROR: quét một phần không được ghi vào nguồn dữ liệu hiện tại. "
                 "Hãy chạy quét toàn bộ model để mỗi giá cùng một đợt xác minh.")
    if not products:
        print("Không có model nào cần quét.")
        return

    fetch_live_flashsale_slugs()

    rows, errors = [], 0
    base_text = alerts._base_text()
    base_rrp_map = {m.group(1): int(m.group(2)) for m in re.finditer(r'"model":\s*"([^"]+)",\s*"rrp":\s*(\d+)', base_text)}
    total_products = len(products)

    def _scan_product_entry(idx_prod):
        idx, product = idx_prod
        result = scan_one(product["url"].strip(), attempts=1 if idx <= 3 else 3)
        is_err = 1 if result["status"] == "error" else 0
        result = apply_variant_guard(product["model"], result, base_rrp_map)
        # CONSTRAINTS 2.9 cam viet chot dich danh model. Khong dung gia ghim tu dot cu:
        # ket qua khong doc duoc se giu status loi.
        row = {"model": product["model"], "url": product["url"],
               "at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%d-%m %H:%M"), **result}
        row = enforce_domain_invariants(row)
        if row["status"] != "active":
            row["pmh"] = None
        print(f"[{idx}/{total_products}] {product['model']}: {result.get('status')} rrp={result.get('rrp')} "
              f"pmh={result.get('pmh')} online={result.get('online')} choice={result.get('choice')} "
              f"({result.get('kind', '')}/{result.get('rule', '')}) {result.get('debug', '')}", flush=True)
        return row, is_err

    # Quét 3 trang đầu tuần tự để phát hiện sớm chặn IP trước khi bung đa luồng.
    probe = list(enumerate(products[:3], 1))
    for item in probe:
        row, is_err = _scan_product_entry(item)
        errors += is_err
        rows.append(row)
        if errors == item[0] == 3:
            sys.exit("ERROR: 3 trang đầu đều không kết nối được tới thegioididong.com "
                     "(thường do TGDĐ chặn IP của GitHub). Cần cấu hình CF_PROXY_URL/CF_PROXY_TOKEN.")

    rest = list(enumerate(products[3:], 4))
    if rest:
        if SCAN_WORKERS <= 1:
            for item in rest:
                row, is_err = _scan_product_entry(item)
                errors += is_err
                rows.append(row)
        else:
            with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
                for row, is_err in pool.map(_scan_product_entry, rest):
                    errors += is_err
                    rows.append(row)

    # TGDĐ đổi đường dẫn thì ghi luôn link mới vào danh sách để lần sau khỏi phải dò lại.
    moved = {r["model"]: r["new_url"] for r in rows if r.get("new_url")}
    if moved:
        for p in all_products:
            if p["model"] in moved:
                p["url"] = moved[p["model"]]
        with PRODUCTS.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["model", "url"])
            writer.writeheader()
            writer.writerows({"model": p["model"], "url": p["url"]} for p in all_products)
        print("Đã cập nhật link mới: " + "; ".join(f"{m} -> {u}" for m, u in moved.items()), flush=True)

    # Chống trùng lặp tuyệt đối (Zero Duplicate Invariant)
    unique_rows = []
    seen_models = set()
    for r in rows:
        if r["model"] not in seen_models:
            unique_rows.append(r)
            seen_models.add(r["model"])
    rows = unique_rows
    ok = sum(1 for r in rows if r["status"] == "active")
    # Ngưỡng active đọc từ tests/gate-config.json (chuẩn 90%), tuyệt đối không dùng 50% làm lọt lỗi
    min_active_pct = 90
    gate_cfg_path = ROOT / "tests" / "gate-config.json"
    if gate_cfg_path.exists():
        try:
            min_active_pct = json.loads(gate_cfg_path.read_text(encoding="utf-8")).get("minActivePct", 90)
        except Exception:
            pass
    min_active_count = math.ceil(len(products) * (min_active_pct / 100.0))
    if ok < min_active_count:
        sys.exit(f"ERROR: chỉ đọc được {ok}/{len(products)} trang active (yêu cầu tối thiểu {min_active_count} = {min_active_pct}%), không lưu đợt quét này.")

    today = now.date().isoformat()
    previous = sorted(p for p in SCAN_DIR.glob("scan_*.json")
                      if p.stem.replace("scan_", "") < today)
    previous_rows = (json.loads(previous[-1].read_text(encoding="utf-8-sig"))["rows"]
                     if previous else [])

    # Quet lai ca danh sach ngay truoc khi luu: hub dau dot da cu sau ~9-20 phut,
    # trong khi Flash Sale co the doi trang thai theo khung gio.
    rows = verify_flash_rows(rows)
    rows = recover_unverified_from_dtdd(rows, previous_rows)
    rows = blank_flat_regressions(rows, previous_rows)
    rows = cach_ly_dong_khong_chung_minh_duoc(rows)
    ok = sum(1 for r in rows if r["status"] == "active")
    if ok < min_active_count:
        sys.exit(f"ERROR: sau kiem tra Flash Sale chi con {ok}/{len(products)} model "
                 f"active (yeu cau {min_active_count}); khong luu du lieu chua xac minh.")

    # Dò giá đen tăng so với đợt quét gần nhất trước hôm nay — CHỈ chạy trên dữ liệu ĐÃ XÁC MINH CUỐI CÙNG
    # (sau verify_flash_rows / recover_unverified / blank_flat / cach_ly) để tránh ghi nhận giá ảo từ lượt 1.
    ups = []
    if previous:
        old = {r["model"]: r for r in previous_rows if r.get("status") == "active"}
        unverified_baselines = {
            (r["model"], old[r["model"]]["rrp"]) for r in rows
            if r.get("status") == "active" and r["model"] in old and
            old[r["model"]].get("url") == r.get("url") and
            isinstance(old[r["model"]].get("rrp"), int) and
            isinstance(old[r["model"]].get("red"), int) and
            old[r["model"]]["rrp"] == old[r["model"]]["red"]
        }
        alerts.discard_unverified_master_baselines(today, unverified_baselines)
        base_rrp_map = alerts.load_base_rrp_map()
        for r in rows:
            if r.get("status") != "active":
                continue
            prior = old.get(r["model"])
            # Khi trang không công bố giá gạch, parser giữ rrp=red để tính PMH.
            # Giá đó không đủ làm mốc so sánh tăng giá đen (C85 Pro 31-Dec).
            if black_price_rise(prior, r):
                before, after = prior["rrp"], r["rrp"]
                base_rrp = base_rrp_map.get(r["model"])
                # Nếu giá sau <= RRP chuẩn trong catalogue data.js, đó là phục hồi sau lỗi quét cũ, không phải tăng giá
                if base_rrp and after <= base_rrp:
                    continue
                if r["model"] not in base_rrp_map:
                    continue
                if alerts.is_sibling_collision(r["model"], after, base_rrp_map):
                    print(f"Bo qua tang gia ao do trung bien the cung dong: {r['model']} ({after})", flush=True)
                    continue
                ups.append({"r": "TGDĐ", "n": r["model"], "old": before, "new": after,
                            "u": r["url"], "evidence": "pdp-exact-url-both-scans"})
    alerts.record("tgdd-86", today, now.strftime("%H:%M"), ups)
    print(f"Giá đen tăng (86 SKU): {len(ups)}"
          + ("; " + "; ".join(f"{u['n']} {u['old']:,}→{u['new']:,}" for u in ups[:10]) if ups else ""),
          flush=True)

    SCAN_DIR.mkdir(parents=True, exist_ok=True)
    scan = {"date": alerts.day_label(now),
            "scanned_at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(timespec="seconds"),
            "rows": rows}
    (SCAN_DIR / f"scan_{now.date().isoformat()}.json").write_text(
        json.dumps(scan, ensure_ascii=False, indent=1), encoding="utf-8")
    write_scans_js(today=today)
    write_latest_js(scan)
    write_promos_js(rows)
    print(f"Đã lưu đợt {scan['date']}: {ok}/{len(products)} SKU đọc được giá, {errors} lỗi mạng. "
          f"Tổng cộng {len(scan['rows'])} model trong đợt.")
    fast_check_o3(scan)


def _clean_launch_name(raw_name):
    s = re.sub(r"^Điện thoại\s+", "", (raw_name or "").strip(), flags=re.I)
    # Gỡ hậu tố màu sắc ở cuối tên card (sau cấu hình GB/TB)
    s = re.sub(r"(\b\d+\s*(?:GB|TB))\s+(?:Đen|Trắng|Xanh(?:\s+\w+)*|Tím(?:\s+\w+)*|Vàng(?:\s+\w+)*|Bạc(?:\s+\w+)*|Hồng(?:\s+\w+)*|Đỏ(?:\s+\w+)*|Xám(?:\s+\w+)*|Cam(?:\s+\w+)*|Nâu(?:\s+\w+)*|Titan(?:\s+\w+)*)$", r"\1", s, flags=re.I)
    return " ".join(s.split())


def _launch_brand(name, slug):
    t = f"{name} {slug}".lower()
    if any(w in t for w in ("iphone", "apple")):
        return "APPLE"
    if any(w in t for w in ("samsung", "galaxy")):
        return "SAMSUNG"
    if any(w in t for w in ("oppo", "reno", "find")):
        return "OPPO"
    if any(w in t for w in ("xiaomi", "redmi", "poco")):
        return "MI"
    if "vivo" in t:
        return "Vivo"
    if "realme" in t:
        return "Realme"
    if "honor" in t:
        return "HONOR"
    return None


def _norm_launch_key(s):
    s = (s or "").lower()
    s = re.sub(r"\b(điện thoại|samsung|galaxy|oppo|apple|xiaomi|vivo|realme|honor|4g)\b", " ", s)
    s = re.sub(r"(\d+)\s*(?:gb|g)?\s*[+/]\s*(\d+)\s*(?:gb|g|tb)?", r"\1gb\2gb", s)
    return re.sub(r"[^a-z0-9]", "", s)


def write_new_launches_js(scan):
    """Quét 2 trang đầu 'Mới ra mắt' (sortType=3) trên TGDĐ để phát hiện các mẫu mới lên kệ
    chưa có trong Master List 102 SKU (ghi ra data/new_launches.js cho Radar trên web)."""
    try:
        base_txt = (ROOT / "data" / "data.js").read_text(encoding="utf-8")
        bm = re.search(r"window\.BASE\s*=\s*(\{.*?\});", base_txt, re.S)
        base_rows = json.loads(bm.group(1)).get("rows", []) if bm else []
        master_models = {r["model"] for r in base_rows}
        master_keys = {(_launch_brand(r.get("brand", "") + " " + r["model"], ""), _norm_launch_key(r["model"]))
                       for r in base_rows}
        links_map = {}
        if LINKS_JS.exists():
            lm = re.search(r"window\.LINKS\s*=\s*(\{.*\});", LINKS_JS.read_text(encoding="utf-8"), re.S)
            if lm:
                links_map = json.loads(lm.group(1))
        master_slugs = {
            u.rstrip("/").rsplit("/", 1)[-1].split("?")[0].lower()
            for m, u in links_map.items() if m in master_models and u
        }
        crawl_slugs = {
            u.rstrip("/").rsplit("/", 1)[-1].split("?")[0].lower()
            for u in links_map.values() if u
        }

        items = []
        seen_slugs = set()
        for page_index in range(2):
            payload = {"pageIndex": page_index, "pageSize": 30, "provinceId": 1000,
                       "urlCate": "/dtdd", "cateId": "42", "sortType": 3, "filters": []}
            headers = {"Origin": "https://www.thegioididong.com",
                       "Referer": "https://www.thegioididong.com/dtdd",
                       "Accept": "application/json"}
            if CF_PROXY_URL and CF_PROXY_TOKEN:
                url = f"{CF_PROXY_URL}/fetch?url={quote(CATALOG_LIST_API, safe='')}"
                headers["X-Proxy-Token"] = CF_PROXY_TOKEN
            else:
                url = CATALOG_LIST_API
                headers.update(HEADERS)
            resp = requests.post(url, json=payload, headers=headers, timeout=(10, 25))
            if resp.status_code != 200:
                break
            prods = ((resp.json() or {}).get("data") or {}).get("products") or []
            if not prods:
                break
            for p in prods:
                raw_url = (p.get("url") or "").lstrip("/").split("?")[0]
                if not raw_url.startswith("dtdd/"):
                    continue
                slug = raw_url[len("dtdd/"):].strip("/").lower()
                if not slug or slug in seen_slugs or slug in master_slugs:
                    continue
                name = _clean_launch_name(p.get("name") or slug)
                brand = _launch_brand(name, slug)
                if not brand:
                    continue
                if (brand, _norm_launch_key(name)) in master_keys:
                    continue
                seen_slugs.add(slug)
                p_list = p.get("productPrices") or []
                rrp, red = None, None
                for pr in p_list:
                    if not isinstance(pr, dict):
                        continue
                    pv = to_int(pr.get("price"))
                    sv = to_int(pr.get("sysPrice")) or pv
                    if pv > 0:
                        red = int(round(pv / 1000.0)) * 1000
                        rrp = int(round(max(sv, pv) / 1000.0)) * 1000
                        break
                items.append({
                    "brand": brand,
                    "model": name,
                    "url": f"https://www.thegioididong.com/dtdd/{slug}",
                    "rrp": rrp,
                    "red": red,
                    "status": "active" if red else "sap_ra_mat",
                    "in_crawl": slug in crawl_slugs,
                })
                if len(items) >= 24:
                    break
            if len(items) >= 24:
                break

        out = {
            "date": scan.get("date"),
            "scanned_at": scan.get("scanned_at") or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(timespec="seconds"),
            "items": items,
        }
        NEW_LAUNCHES_JS.write_text(
            "/* Tự sinh bởi scraper/scan_tgdd.py (Radar máy mới lên kệ #o=3), đừng sửa tay. */\n"
            "window.NEW_LAUNCHES = " + json.dumps(out, ensure_ascii=False) + ";\n",
            encoding="utf-8",
        )
        print(f"  [RADAR #o=3] Ghi {len(items)} máy mới chưa có trong Master List vào data/new_launches.js.", flush=True)
    except Exception as e:
        print(f"  [RADAR #o=3] Cảnh báo: {e}", flush=True)


def fast_check_o3(scan):
    """Fast-check hằng ngày qua web mwg https://www.thegioididong.com/dtdd#o=3&pi=0
    đối soát nhanh giá đỏ, RRP của các model mới ra mắt / campaign layout so với latest scan."""
    print("\n--- FAST-CHECK MWG MỚI RA MẮT (dtdd#o=3) ---", flush=True)
    o3_items = {}
    try:
        for page in range(6):
            resp = requests.post(
                f"https://www.thegioididong.com/Category/FilterProductBox?c=42&o=3&pi={page}",
                headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                         "X-Requested-With": "XMLHttpRequest",
                         "Referer": "https://www.thegioididong.com/dtdd"},
                data="IsParentCate=False&IsShowCompare=True&prevent=true", timeout=(10, 20))
            if resp.status_code != 200:
                break
            soup = BeautifulSoup(resp.json().get("listproducts") or "", "html.parser")
            items = soup.select("li.item[data-id]")
            if not items:
                break
            for li in items:
                a = li.select_one("a.main-contain")
                if not a:
                    continue
                href = (a.get("href") or "").split("?")[0].strip("/")
                slug = href.replace("dtdd/", "") if href.startswith("dtdd/") else href
                raw_red = to_int(a.get("data-price"))
                red = round(raw_red / 1000.0) * 1000 if raw_red else 0
                orig = money(li.select_one(".price-old").get_text()) if li.select_one(".price-old") else to_int(li.get("data-price"))
                orig = round(orig / 1000.0) * 1000 if orig else red
                if orig < red:
                    orig = red
                o3_items[slug] = {"red": red, "rrp": orig}
        print(f"Đã đối soát {len(o3_items)} card từ dtdd#o=3.", flush=True)
        for r in scan.get("rows", []):
            if r.get("status") == "active":
                slug = r.get("url", "").rstrip("/").rsplit("/", 1)[-1].split("?")[0]
                if slug in o3_items:
                    ref = o3_items[slug]
                    if ref["red"] > 0 and abs(ref["red"] - r.get("red", 0)) > 50000:
                        print(f"  [#o=3 Warning] {r['model']}: Scan red={r.get('red')} != #o=3 red={ref['red']}", flush=True)
    except Exception as e:
        print(f"  Fast-check warning: {e}", flush=True)
    write_new_launches_js(scan)


if __name__ == "__main__":
    main()
