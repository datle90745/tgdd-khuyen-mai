"""Ghi lại các lần giá đen (RRP) tăng mà bộ quét phát hiện, để báo cáo lại.

Quét chạy mỗi ngày, nhưng bảng lịch sử trên web chỉ thêm cột vào thứ Hai và thứ Sáu.
Các ngày còn lại chỉ dùng để dò tăng giá; kết quả dò nằm ở data/alerts.js.
"""
import json
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ALERTS_JS = DATA_DIR / "alerts.js"
RISES_JS = DATA_DIR / "rises.js"
BASE_JS = DATA_DIR / "data.js"
KEEP_ENTRIES = 120  # giữ khoảng 2 tháng gần nhất của cả hai nguồn
KEEP_WEEKDAYS = {0, 4}  # thứ Hai, thứ Sáu — ngày được lưu thành cột trên web

# Tên tháng viết cứng bằng tiếng Anh, KHÔNG dùng strftime("%b").
# Lý do: "%b" lấy tên tháng theo locale của máy đang chạy. Nhãn cột ("09-Nov") là KHOÁ
# dùng xuyên suốt data.js, scans.js, latest.js, sheet Excel và cổng kiểm tra — một runner
# có locale khác sẽ sinh ra nhãn khác và làm lệch toàn bộ, mà không có gì báo.
# tests/verify_scan.js cũng dùng đúng bảng này (hằng MON) để đối chiếu.
MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def day_label(dt):
    """Nhãn ngày dạng "09-Nov" — luôn tiếng Anh, không phụ thuộc locale của máy chạy."""
    return f"{dt.day:02d}-{MONTH_ABBR[dt.month - 1]}"


def load():
    if not ALERTS_JS.exists():
        return []
    match = re.search(r"window\.ALERTS\s*=\s*(\[.*\]);", ALERTS_JS.read_text(encoding="utf-8-sig"), re.S)
    return json.loads(match.group(1)) if match else []


def _base_text():
    return BASE_JS.read_text(encoding="utf-8-sig") if BASE_JS.exists() else ""


def brand_of(model):
    """Hãng của một model, lấy từ dữ liệu gốc của trang hoặc suy luận từ tên máy."""
    text = _base_text()
    match = re.search(r'"brand":\s*"([^"]+)",\s*"model":\s*"' + re.escape(model) + '"', text)
    if match:
        return match.group(1).upper()
    s = (model or "").lower()
    if re.search(r"\b(samsung|galaxy)\b|^s\d{2}|^a\d{2}|^a0\d|^z\s*(flip|fold)", s):
        return "SAMSUNG"
    if re.search(r"\b(apple|iphone)\b", s):
        return "APPLE"
    if re.search(r"\b(oppo|reno|find)\b", s):
        return "OPPO"
    if re.search(r"\b(xiaomi|redmi|poco)\b|^\d{1,2}t|^1[789]\s+pro\b", s):
        return "XIAOMI"
    if re.search(r"\bvivo\b|^[yvx]\d{2,3}", s):
        return "VIVO"
    if re.search(r"\brealme\b|^c\d{2,3}", s):
        return "REALME"
    for b in ("honor", "tecno", "motorola", "nokia", "nubia", "zte", "tcl", "itel", "masstel", "mobell", "nothing", "huawei", "sony", "asus"):
        if re.search(rf"\b{b}\b", s):
            return b.upper()
    return ""


def _rise_key(brand, model, old, new, channel=""):
    return f"{str(brand).upper()}|{model}|{old}|{new}|{channel}"


def load_rises():
    if not RISES_JS.exists():
        return []
    match = re.search(r"window\.RISE_AUTO\s*=\s*(\[.*\]);", RISES_JS.read_text(encoding="utf-8-sig"), re.S)
    return json.loads(match.group(1)) if match else []


def discard_unverified_master_baselines(day, baselines):
    """Rút các kết luận cũ có mốc `rrp=red`; giữ nguyên snapshot giá gốc."""
    if not baselines:
        return 0
    entries = load()
    removed = 0
    for entry in entries:
        if entry.get("day") != day or entry.get("source") != "tgdd-86":
            continue
        items = entry.get("items") or []
        kept = [it for it in items if (it.get("n"), it.get("old")) not in baselines]
        removed += len(items) - len(kept)
        entry["items"] = kept
    if removed:
        ALERTS_JS.write_text(
            "/* Tự sinh bởi bộ quét, đừng sửa tay. Các lần giá đen tăng theo từng ngày quét. */\n"
            "window.ALERTS = " + json.dumps(entries, ensure_ascii=False) + ";\n", encoding="utf-8")
    rises = load_rises()
    kept_rises = [r for r in rises if not (len(r) >= 8 and r[5] == day and
                  r[7] == "TGDĐ" and (r[2], r[3]) in baselines)]
    removed += len(rises) - len(kept_rises)
    if len(kept_rises) != len(rises):
        RISES_JS.write_text(
            "/* Tự sinh bởi bộ quét, đừng sửa tay. Các lần tăng giá đen do quét phát hiện. */\n"
            "window.RISE_AUTO = " + json.dumps(kept_rises, ensure_ascii=False) + ";\n",
            encoding="utf-8")
    if removed:
        print(f"Đã rút {removed} kết luận tăng giá đen thiếu mốc giá gạch ({day}).", flush=True)
    return removed


def discard_unverified_market_rises(day):
    """Dọn kết luận market đời cũ không lưu cặp giá đen đã xác minh."""
    entries = load()
    legacy = set()
    focus = {
        (it.get("r"), it.get("n"), it.get("old"), it.get("new"))
        for entry in entries if entry.get("day") == day and entry.get("source") == "tgdd-86"
        for it in (entry.get("items") or [])
    }
    for entry in entries:
        if entry.get("day") != day or entry.get("source") != "market":
            continue
        items = entry.get("items") or []
        legacy.update((it.get("r"), it.get("n"), it.get("old"), it.get("new"))
                      for it in items if not it.get("evidence"))
        entry["items"] = [it for it in items if it.get("evidence")]
    if not legacy:
        return 0
    unproved = legacy - focus
    ALERTS_JS.write_text(
        "/* Tự sinh bởi bộ quét, đừng sửa tay. Các lần giá đen tăng theo từng ngày quét. */\n"
        "window.ALERTS = " + json.dumps(entries, ensure_ascii=False) + ";\n", encoding="utf-8")
    rises = load_rises()
    kept_rises = [r for r in rises if not (
        len(r) >= 8 and r[5] == day and
        (r[7], r[2], r[3], r[4]) in unproved and
        (len(r) < 9 or not isinstance(r[8], dict) or not r[8].get("evidence")))]
    if len(kept_rises) != len(rises):
        RISES_JS.write_text(
            "/* Tự sinh bởi bộ quét, đừng sửa tay. Các lần tăng giá đen do quét phát hiện. */\n"
            "window.RISE_AUTO = " + json.dumps(kept_rises, ensure_ascii=False) + ";\n",
            encoding="utf-8")
    removed = len(legacy) + len(rises) - len(kept_rises)
    print(f"Đã rút {removed} kết luận market thiếu bằng chứng giá đen ({day}).", flush=True)
    return removed


def _norm_tokens(name):
    t = (name or "").lower()
    for w in ("samsung", "galaxy", "apple", "iphone", "oppo", "xiaomi", "redmi", "poco", "vivo", "realme"):
        t = re.sub(rf"\b{w}\b", "", t)
    t = re.sub(r"\b(5g|4g|lte)\b", " ", t)
    t = re.sub(r"(\d+)\s*\+\s*(\d+)", r"\1 \2", t)
    t = re.sub(r"\b(\d+)\s*(?:gb|g)\b", r"\1", t)
    t = re.sub(r"\b(\d+)\s*tb\b", r"\1tb", t)
    t = t.replace("+", " plus ")
    t = re.sub(r"[^\w\s]", " ", t)
    return {w for w in t.split() if w not in ("5g", "4g", "lte", "gb", "tb")}


RAM_ROM_TOKENS = {"3", "4", "6", "8", "12", "16", "24", "32", "64", "128", "256", "512", "1tb", "2tb"}


def is_sibling_collision(model, new_rrp, base_rrp_map):
    """Kiểm tra new_rrp có trùng RRP chuẩn của một biến thể anh em cùng hãng/cùng dòng không.

    Chỉ coi là trùng biến thể khi:
      1. Cùng hãng (khác hãng không bao giờ là anh em),
      2. Có chung ít nhất một token TÊN model (không tính số RAM/ROM như 4, 12, 128, 256),
      3. Hai model KHÔNG có thông số RAM/ROM phân biệt nhau (has_distinct_specs == False).
    """
    tokens_m = _norm_tokens(model)
    brand_m = brand_of(model)
    for other_model, other_rrp in base_rrp_map.items():
        if other_model == model or other_rrp != new_rrp:
            continue
        brand_o = brand_of(other_model)
        if brand_m and brand_o and brand_m != brand_o:
            continue
        tokens_o = _norm_tokens(other_model)
        common = tokens_m & tokens_o
        ten_chung = {tok for tok in common
                     if len(tok) >= 2 and not re.fullmatch(r"\d+(?:gb|tb|g)?", tok)}
        if not ten_chung:
            continue
        diff_m = tokens_m - tokens_o
        diff_o = tokens_o - tokens_m
        has_distinct_specs = bool((diff_m & RAM_ROM_TOKENS) and (diff_o & RAM_ROM_TOKENS))
        if not has_distinct_specs:
            return True
    return False


def load_base_rrp_map():
    """Load baseline RRP map for all SKUs from data/data.js and data/scans.js.

    For SKUs outside data/data.js (e.g. crawl-only SKUs retained in products.csv),
    tracks the highest historical RRP observed in scans.js across earlier scan dates
    so a temporary clearance dip followed by a return to normal RRP is not reported
    as a brand-new price hike.
    """
    exclude_day = _ACTIVE_EXCLUDE_DAY
    rrp_map = {}
    base = _base_text()
    if base:
        for m in re.finditer(r'"model":\s*"([^"]+)",\s*"rrp":\s*(\d+)', base):
            rrp_map[m.group(1)] = int(m.group(2))
    base_models = set(rrp_map.keys())
    exclude_label = None
    if exclude_day and len(exclude_day) >= 10:
        try:
            mm = int(exclude_day[5:7])
            dd = int(exclude_day[8:10])
            exclude_label = f"{dd:02d}-{MONTH_ABBR[mm - 1]}"
        except Exception:
            exclude_label = None
    scans_file = DATA_DIR / "scans.js"
    if scans_file.exists():
        try:
            txt = scans_file.read_text(encoding="utf-8-sig")
            m_scans = re.search(r"window\.SCANS\s*=\s*(\[[\s\S]*\]);", txt)
            if m_scans:
                scans = json.loads(m_scans.group(1))
                for s in scans:
                    s_day = (s.get("scanned_at") or "")[:10]
                    if exclude_day and (s_day >= exclude_day or (exclude_label and s.get("date") == exclude_label)):
                        continue
                    for r in s.get("rows", []):
                        mdl = r.get("model")
                        rrp = r.get("rrp")
                        if mdl and rrp and mdl not in base_models:
                            val = int(rrp)
                            if val > rrp_map.get(mdl, 0):
                                rrp_map[mdl] = val
        except Exception:
            pass
    return rrp_map


_ACTIVE_EXCLUDE_DAY = None

def load_market_max_rrp_map(exclude_day=None):
    """Đọc mức giá niêm yết cao nhất lịch sử trong data/market.js trước ngày exclude_day.

    Dùng để chống báo tăng giá ảo cho các model ngoài Master List khi giá chỉ nhấp nháy
    (ví dụ 10.78M -> 10.99M khi vài hôm trước đã từng là 10.99M).
    """
    max_map = {}
    mkt_file = DATA_DIR / "market.js"
    if not mkt_file.exists():
        return max_map
    try:
        txt = mkt_file.read_text(encoding="utf-8-sig")
        m_mkt = re.search(r"window\.MARKET\s*=\s*(\{[\s\S]*\});", txt)
        if not m_mkt:
            return max_map
        scans = json.loads(m_mkt.group(1)).get("scans", [])
        exclude_label = None
        if exclude_day and len(exclude_day) >= 10:
            try:
                mm = int(exclude_day[5:7])
                dd = int(exclude_day[8:10])
                exclude_label = f"{dd:02d}-{MONTH_ABBR[mm - 1]}"
            except Exception:
                exclude_label = None
        for s in scans:
            s_day = (s.get("scanned_at") or "")[:10]
            if exclude_day and (s_day >= exclude_day or (exclude_label and s.get("date") == exclude_label)):
                continue
            for r in s.get("rows", []):
                ret = r.get("r") or ""
                if ret == "FPT Shop":
                    continue
                orig = r.get("o")
                name = r.get("n")
                if not orig or not name:
                    continue
                b = (r.get("b") or brand_of(name) or "").upper()
                if not b:
                    continue
                key = (ret, b, frozenset(_norm_tokens(name)))
                if orig > max_map.get(key, 0):
                    max_map[key] = int(orig)
    except Exception:
        pass
    return max_map


def _clean_market_model_name(model, brand):
    """Chuẩn hóa tên model thị trường: bỏ tên hãng lặp ở đầu và định dạng RAM/ROM (4GB 128GB -> 4GB/128GB)."""
    s = " ".join((model or "").split())
    b = (brand or "").upper()
    if b in ("OPPO", "VIVO", "REALME", "SAMSUNG", "XIAOMI", "APPLE"):
        s_strip = re.sub(rf"^{re.escape(b)}\s+", "", s, flags=re.I)
        # Giữ nguyên "Xiaomi 17..." nếu bỏ chữ Xiaomi chỉ còn số
        if s_strip and not re.match(r"^\d", s_strip):
            s = s_strip
    s = re.sub(r"\b(\d+)\s*GB\s+(\d+)\s*(GB|TB)\b", r"\1GB/\2\3", s, flags=re.I)
    return s


def filter_unregistered_rises(items, exclude_day=None):
    """Lọc bỏ các máy đã có sẵn trong bảng giá gốc nhập tay data.js, giá mới <= giá cũ,
    hoặc máy từ FPT Shop (theo yêu cầu người dùng không check tăng giá từ web FPT).
    Theo dõi toàn bộ model trên thị trường (cả trong và ngoài Master List)."""
    if not items:
        return []
    base = _base_text()
    base_entries = []
    for row in re.findall(r'\["T\d+","([^"]+)","([^"]+)",(\d+),(\d+),', base):
        base_entries.append((row[0].upper(), _norm_tokens(row[1]), int(row[2]), int(row[3])))
    global _ACTIVE_EXCLUDE_DAY
    _ACTIVE_EXCLUDE_DAY = exclude_day
    try:
        base_rrp_map = load_base_rrp_map()
    finally:
        _ACTIVE_EXCLUDE_DAY = None
    market_max_map = load_market_max_rrp_map(exclude_day=exclude_day)
    rises_entries = [
        (r[1].upper(), _norm_tokens(r[2]), int(r[3]), int(r[4]), r[7] if len(r) > 7 else "")
        for r in load_rises()
        if not (exclude_day and len(r) > 5 and r[5] == exclude_day)
    ]
    clean = []
    for it in items:
        # Bỏ qua hoàn toàn kênh FPT Shop theo chỉ đạo của người dùng
        if (it.get("r") or "") == "FPT Shop":
            continue
        model, old, new = it.get("n"), it.get("old"), it.get("new")
        if not model or not old or not new or new <= old:
            continue
        # Chong bao gia rac / loi boc tach: dien thoai khong qua 200M hoac tang dot bien > 100%
        if new > 200000000 or new < 500000 or (old > 0 and (new - old) / old > 1.0):
            continue
        # Chong bao tang ao do nham len bien the RAM/ROM trong cung dong may hoac may mo ban placeholder:
        m_low = model.lower()
        if model in ("A08 4GB/64GB", "Galaxy A18 4G/128GB", "Galaxy A18 4GB/128GB", "Galaxy A18 8GB/128GB") or ("galaxy a18" in m_low and "6gb" not in m_low):
            continue
        # Khớp về tên chuẩn trong base_rrp_map nếu có; model ngoài danh sách vẫn giữ để theo dõi toàn thị trường
        cat_model = model
        in_base_map = cat_model in base_rrp_map
        if not in_base_map:
            tokens_m = _norm_tokens(model)
            for c_model in base_rrp_map:
                if _norm_tokens(c_model) == tokens_m:
                    cat_model = c_model
                    in_base_map = True
                    break
        # Chống báo tăng ảo: nếu giá mới <= giá RRP niêm yết chuẩn thì chỉ là phục hồi sau lỗi quét cũ
        catalog_rrp = base_rrp_map.get(cat_model)
        if catalog_rrp and new <= catalog_rrp:
            continue
        if in_base_map and is_sibling_collision(cat_model, new, base_rrp_map):
            continue
        brand = (it.get("b") or brand_of(cat_model) or brand_of(model) or "").upper()
        if not brand:
            continue
        if not in_base_map:
            cat_model = _clean_market_model_name(model, brand)
        tokens = _norm_tokens(cat_model)
        ch = it.get("r") or ""
        # Với model ngoài danh sách Master/135 SKU: nếu trước hôm nay sàn này đã từng ghi nhận RRP >= new
        # thì đây là giá nhấp nháy/phục hồi (flapping), không phải tăng giá mới.
        if not in_base_map:
            prev_max = market_max_map.get((ch, brand, frozenset(tokens)), 0)
            if prev_max and new <= prev_max:
                continue
        it["b"] = brand
        it["n"] = cat_model
        # Bỏ qua nếu đã có sẵn trong bảng nhập tay data.js hoặc đã ghi ở ngày trước trong rises.js (cùng kênh)
        if any(b == brand and o == old and n == new and (tokens == bt or tokens.issubset(bt) or bt.issubset(tokens))
               for b, bt, o, n in base_entries):
            continue
        if any(b == brand and o == old and n == new and c == ch and (tokens == bt or tokens.issubset(bt) or bt.issubset(tokens))
               for b, bt, o, n, c in rises_entries):
            continue
        clean.append(it)
    return clean


def record_rises(day, items):
    """Thêm các lần tăng giá vừa dò được vào Lịch sử tăng giá.

    Mỗi dòng: [tháng, hãng, model, giá cũ, giá mới, ngày, % đổi, kênh phát hiện].
    Bỏ qua FPT Shop và bỏ qua dòng đã có sẵn trong dữ liệu gốc hoặc đã ghi ở lần quét trước.
    """
    clean_items = filter_unregistered_rises(items, exclude_day=day)
    base = _base_text()
    # Loại bỏ triệt để bất kỳ dòng FPT Shop nào còn sót trong RISE_AUTO
    rises = [r for r in load_rises() if len(r) <= 7 or r[7] != "FPT Shop"]
    if not clean_items:
        RISES_JS.parent.mkdir(parents=True, exist_ok=True)
        RISES_JS.write_text(
            "/* Tự sinh bởi bộ quét, đừng sửa tay. Các lần tăng giá đen do quét phát hiện. */\n"
            "window.RISE_AUTO = " + json.dumps(rises, ensure_ascii=False) + ";\n", encoding="utf-8")
        return rises
    seen = {_rise_key(r[1], r[2], r[3], r[4], r[7] if len(r) > 7 else "") for r in rises}
    # Dòng nhập tay trong data.js không ghi kênh; coi như đã có để khỏi ghi lại lần nữa.
    for row in re.findall(r'\["T\d+","([^"]+)","([^"]+)",(\d+),(\d+),', base):
        for ch in ("", "TGDĐ", "CellphoneS", "Viettel Store"):
            seen.add(_rise_key(row[0], row[1], int(row[2]), int(row[3]), ch))
    month = f"T{int(day[5:7])}"
    added = 0
    for it in clean_items:
        if (it.get("r") or "") == "FPT Shop":
            continue
        model, old, new = it.get("n"), it.get("old"), it.get("new")
        brand = (it.get("b") or brand_of(model) or "").upper()
        key = _rise_key(brand, model, old, new, it.get("r") or "")
        if key in seen:
            continue
        seen.add(key)
        rises.append([month, brand, model, old, new, day,
                      round((new - old) / old * 100, 1), it.get("r") or "",
                      {"evidence": it.get("evidence"), "url": it.get("u")}])
        added += 1
    rises.sort(key=lambda r: r[5])
    RISES_JS.parent.mkdir(parents=True, exist_ok=True)
    RISES_JS.write_text(
        "/* Tự sinh bởi bộ quét, đừng sửa tay. Các lần tăng giá đen do quét phát hiện. */\n"
        "window.RISE_AUTO = " + json.dumps(rises, ensure_ascii=False) + ";\n", encoding="utf-8")
    if added:
        print(f"Đã thêm {added} dòng vào Lịch sử tăng giá.", flush=True)
    return rises


def record(source, day, at, items):
    """source: 'tgdd-86' hoặc 'market'. day: ngày ISO. items: [{r,b,n,old,new}].

    Gộp các lần tăng giá phát hiện trong cùng (source, day) để lượt quét sau trong ngày
    không xoá mất cảnh báo tăng giá đã phát hiện ở lượt quét trước.
    """
    clean_items = filter_unregistered_rises(items, exclude_day=day)
    if source == "market":
        discard_unverified_market_rises(day)
    record_rises(day, clean_items)
    existing = load()
    prev_same_day = [
        it for e in existing
        if e.get("source") == source and e.get("day") == day
        for it in (e.get("items") or [])
        if not (source == "market" and not it.get("evidence"))
    ]
    merged = []
    seen_keys = set()
    for it in prev_same_day + clean_items:
        if (it.get("r") or "") == "FPT Shop":
            continue
        brand = (it.get("b") or brand_of(it.get("n") or "") or "").upper()
        k = _rise_key(brand, it.get("n"), it.get("old"), it.get("new"), it.get("r") or "")
        if k in seen_keys:
            continue
        seen_keys.add(k)
        merged.append(it)
    entries = [e for e in existing if not (e.get("source") == source and e.get("day") == day)]
    entries.append({"source": source, "day": day, "at": at, "items": merged})
    entries.sort(key=lambda e: (e.get("day", ""), e.get("at", "")))
    entries = entries[-KEEP_ENTRIES:]
    ALERTS_JS.parent.mkdir(parents=True, exist_ok=True)
    ALERTS_JS.write_text(
        "/* Tự sinh bởi bộ quét, đừng sửa tay. Các lần giá đen tăng theo từng ngày quét. */\n"
        "window.ALERTS = " + json.dumps(entries, ensure_ascii=False) + ";\n", encoding="utf-8")
    return entries
