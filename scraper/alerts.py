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
    if re.search(r"\b(xiaomi|redmi|poco)\b|^\d{1,2}t", s):
        return "XIAOMI"
    if re.search(r"\bvivo\b|^[yvx]\d{2,3}", s):
        return "VIVO"
    if re.search(r"\brealme\b|^c\d{2,3}", s):
        return "REALME"
    return ""


def _rise_key(brand, model, old, new, channel=""):
    return f"{str(brand).upper()}|{model}|{old}|{new}|{channel}"


def load_rises():
    if not RISES_JS.exists():
        return []
    match = re.search(r"window\.RISE_AUTO\s*=\s*(\[.*\]);", RISES_JS.read_text(encoding="utf-8-sig"), re.S)
    return json.loads(match.group(1)) if match else []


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
    """Load baseline RRP map for all SKUs from data/data.js and data/scans.js."""
    rrp_map = {}
    base = _base_text()
    if base:
        for m in re.finditer(r'"model":\s*"([^"]+)",\s*"rrp":\s*(\d+)', base):
            rrp_map[m.group(1)] = int(m.group(2))
    scans_file = DATA_DIR / "scans.js"
    if scans_file.exists():
        try:
            txt = scans_file.read_text(encoding="utf-8-sig")
            m_scans = re.search(r"window\.SCANS\s*=\s*(\[[\s\S]*\]);", txt)
            if m_scans:
                scans = json.loads(m_scans.group(1))
                for s in scans:
                    for r in s.get("rows", []):
                        mdl = r.get("model")
                        rrp = r.get("rrp")
                        if mdl and rrp and mdl not in rrp_map:
                            rrp_map[mdl] = int(rrp)
        except Exception:
            pass
    return rrp_map

def filter_unregistered_rises(items, exclude_day=None):
    """Lọc bỏ các máy đã có sẵn trong bảng giá gốc nhập tay data.js, giá mới <= giá cũ,
    hoặc máy từ FPT Shop (theo yêu cầu người dùng không check tăng giá từ web FPT)."""
    if not items:
        return []
    base = _base_text()
    base_entries = []
    for row in re.findall(r'\["T\d+","([^"]+)","([^"]+)",(\d+),(\d+),', base):
        base_entries.append((row[0].upper(), _norm_tokens(row[1]), int(row[2]), int(row[3])))
    base_rrp_map = load_base_rrp_map()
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
        # Chống báo tăng ảo: nếu giá mới <= giá RRP niêm yết chuẩn trong data.js thì đây chỉ là
        # đợt quét phục hồi lại đúng giá chuẩn sau khi đợt trước bị lỗi đọc nhầm giá biến thể khác.
        catalog_rrp = base_rrp_map.get(model)
        if catalog_rrp and new <= catalog_rrp:
            continue
        # Chong bao tang ao do nham len bien the RAM/ROM trong cung dong may hoac may mo ban placeholder:
        if model in ("A08 4GB/64GB", "Galaxy A18 4G/128GB", "Galaxy A18 4GB/128GB", "Galaxy A18 8GB/128GB") or (model.startswith("Galaxy A18") and model != "Galaxy A18 6GB/128GB"):
            continue
        # Chi theo doi tang gia cho cac SKU da theo doi (chuan hoa bo brand neu co)
        cat_model = model
        if cat_model not in base_rrp_map:
            tokens_m = _norm_tokens(model)
            for c_model in base_rrp_map:
                if _norm_tokens(c_model) == tokens_m:
                    cat_model = c_model
                    break
        if cat_model not in base_rrp_map:
            continue
        if is_sibling_collision(cat_model, new, base_rrp_map):
            continue
        brand = (it.get("b") or brand_of(cat_model) or brand_of(model) or "").upper()
        if not brand:
            continue
        it["b"] = brand
        it["n"] = cat_model
        tokens = _norm_tokens(cat_model)
        ch = it.get("r") or ""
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
                      round((new - old) / old * 100, 1), it.get("r") or ""])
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
    record_rises(day, clean_items)
    existing = load()
    prev_same_day = [
        it for e in existing
        if e.get("source") == source and e.get("day") == day
        for it in (e.get("items") or [])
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
