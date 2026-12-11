"""
weekly_image.py — 把「本週回顧」畫成一張圖（搭配產品條件）

render_weekly(data, out_path)
data = {
  "range": "2026/12/07–12/11",
  "up":   [mover...],   # 漲幅（最多 5 檔）
  "down": [mover...],   # 跌幅（最多 5 檔）
  "new":  [bond...], "new_total": 16,
  "cutoff_n": 13, "mats": [{"date": "12/14(一)", "name": "...", "ccy": "AUD", "coupon": "3.5"}],
  "sectors": [{"sector","med_ytm","med_spread","n","avg_years","avg_chg30"}],
}
mover = {name, ccy, tier, old, new, pct, ytm_old, ytm_new, coupon, freq, maturity, rating, min_amt}
bond  = {name, ccy, tier, coupon, freq, maturity, rating, ytm, min_amt}
"""
import re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

FONT_PATH = Path(__file__).parent / "fonts" / "NotoSansTC-Regular.tff.ttf"
W = 1080
PAD = 48
BG = (244, 246, 250)
NAVY = (18, 42, 84)
INK = (30, 34, 44)
MUTED = (110, 118, 132)
CARD = (255, 255, 255)
LINE_C = (226, 230, 238)
ACCENT = (31, 138, 192)
UP = (214, 48, 49)      # 台灣習慣：漲＝紅
DOWN = (0, 140, 80)     # 跌＝綠
GOLD = (190, 140, 20)

_fc = {}


def _font(size):
    if size not in _fc:
        _fc[size] = ImageFont.truetype(str(FONT_PATH), size)
    return _fc[size]


def _t(d, xy, s, size, fill=INK, bold=False, anchor="la"):
    d.text(xy, str(s), font=_font(size), fill=fill, anchor=anchor,
           stroke_width=1 if bold else 0, stroke_fill=fill)


def _w(d, s, size):
    return d.textlength(str(s), font=_font(size))


def _clip(d, s, size, max_w):
    s = str(s)
    if _w(d, s, size) <= max_w:
        return s
    while s and _w(d, s + "…", size) > max_w:
        s = s[:-1]
    return s + "…"


def _v(x, suffix=""):
    x = "" if x is None else str(x).strip()
    return (x + suffix) if x else "—"


def _section(d, y, title, sub=""):
    d.rectangle([PAD, y + 6, PAD + 8, y + 46], fill=ACCENT)
    _t(d, (PAD + 24, y), title, 36, fill=NAVY, bold=True)
    if sub:
        _t(d, (PAD + 24 + _w(d, title, 36) + 20, y + 10), sub, 26, fill=MUTED)
    return y + 66


def _is_zero(v):
    try:
        return float(v) == 0
    except Exception:
        return False


def _cond_line(b):
    parts = []
    if b.get("coupon") not in (None, ""):
        cp = "零息" if _is_zero(b["coupon"]) else f"票面 {b['coupon']}%"
        parts.append(cp + (f" {b['freq']}" if b.get("freq") and not _is_zero(b["coupon"]) else ""))
    if b.get("maturity"):
        parts.append(f"到期 {b['maturity']}")
    if b.get("rating"):
        parts.append(f"評等 {b['rating']}")
    if b.get("min_amt"):
        parts.append(f"最低 {b['min_amt']}")
    return "｜".join(parts)


def _mover_cards(d, y, items, color):
    x0, x1 = PAD, W - PAD
    for i, m in enumerate(items, 1):
        h = 168
        d.rounded_rectangle([x0, y, x1, y + h], radius=18, fill=CARD, outline=LINE_C, width=2)
        d.rectangle([x0, y + 14, x0 + 6, y + h - 14], fill=color)
        # 名稱 + 幣別 + 專投
        nx = x0 + 30
        _t(d, (nx, y + 18), f"{i}", 32, fill=color, bold=True)
        nx += 40
        badge = f"{m.get('ccy', '')}" + ("｜專投" if "專投" in str(m.get("tier", "")) else "")
        name = _clip(d, m["name"], 34, x1 - nx - 360)
        _t(d, (nx, y + 16), name, 34, bold=True)
        _t(d, (nx + _w(d, name, 34) + 16, y + 26), badge, 24, fill=MUTED)
        # 右上：漲跌幅
        _t(d, (x1 - 28, y + 14), f"{m['pct']:+.1f}%", 40, fill=color, bold=True, anchor="ra")
        # 第二行：價格 / YTM
        _t(d, (nx, y + 70), f"Offer {m['old']} → ", 28, fill=MUTED)
        px = nx + _w(d, f"Offer {m['old']} → ", 28)
        _t(d, (px, y + 70), f"{m['new']}", 28, fill=INK, bold=True)
        if m.get("ytm_old") not in (None, "") and m.get("ytm_new") not in (None, ""):
            yx = x0 + 560
            _t(d, (yx, y + 70), f"YTM {m['ytm_old']} → ", 28, fill=MUTED)
            _t(d, (yx + _w(d, f"YTM {m['ytm_old']} → ", 28), y + 70), f"{m['ytm_new']}%", 28, fill=INK, bold=True)
        # 第三行：條件
        _t(d, (nx, y + 118), _clip(d, _cond_line(m) or "條件請見報價檔", 24, x1 - nx - 28), 24, fill=ACCENT)
        y += h + 16
    return y


def _table(d, y, headers, rows, widths, aligns, size=26, row_h=58, colors=None):
    x0, x1 = PAD, W - PAD
    d.rounded_rectangle([x0, y, x1, y + row_h], radius=12, fill=NAVY)
    cx = x0 + 20
    for h, w, a in zip(headers, widths, aligns):
        _t(d, (cx + (w if a == "r" else 0), y + row_h / 2), h, 24, fill=(255, 255, 255),
           anchor="rm" if a == "r" else "lm")
        cx += w
    y += row_h
    for ri, r in enumerate(rows):
        d.rectangle([x0, y, x1, y + row_h], fill=CARD if ri % 2 == 0 else (248, 250, 253))
        cx = x0 + 20
        for ci, (c, w, a) in enumerate(zip(r, widths, aligns)):
            fill = INK
            if colors and colors[ri] and colors[ri][ci]:
                fill = colors[ri][ci]
            s = _clip(d, c, size, w - 14)
            _t(d, (cx + (w if a == "r" else 0), y + row_h / 2), s, size, fill=fill,
               bold=(ci == 0), anchor="rm" if a == "r" else "lm")
            cx += w
        y += row_h
    d.line([x0, y, x1, y], fill=LINE_C, width=2)
    return y + 10


def render_weekly(data, out_path):
    img = Image.new("RGB", (W, 6000), BG)
    d = ImageDraw.Draw(img)
    # 標題
    d.rectangle([0, 0, W, 210], fill=NAVY)
    _t(d, (PAD, 44), "本週海外債回顧", 64, fill=(255, 255, 255), bold=True)
    _t(d, (PAD, 140), f"{data['range']}｜依總行報價檔 Offer 計算", 30, fill=(200, 210, 228))
    d.rectangle([0, 210, W, 218], fill=ACCENT)
    y = 260

    # 1) 漲跌
    up, down = data.get("up") or [], data.get("down") or []
    y = _section(d, y, "本週價格漲幅", f"漲 2% 以上，前 {len(up)} 檔" if up else "")
    if up:
        y = _mover_cards(d, y, up, UP)
    else:
        _t(d, (PAD + 24, y), "本週無漲幅達 2% 的債券", 28, fill=MUTED); y += 60
    y += 20
    if down:
        y = _section(d, y, "本週價格跌幅", f"跌 2% 以上，前 {len(down)} 檔")
        y = _mover_cards(d, y, down, DOWN)
        y += 20
    else:
        _t(d, (PAD + 24, y - 10), "本週無跌幅達 2% 的債券", 26, fill=MUTED)
        y += 50

    # 2) 新上架
    new = data.get("new") or []
    if new:
        tot = data.get("new_total") or len(new)
        y = _section(d, y, f"本週新上架 {tot} 檔", f"列前 {len(new)} 檔" if tot > len(new) else "")
        rows = []
        for b in new:
            cp = ("零息" if _is_zero(b["coupon"]) else f"{b['coupon']}%") if b.get("coupon") not in (None, "") else "—"
            rows.append([b["name"], _v(b.get("ccy")), cp, _v(b.get("maturity")),
                         _v(b.get("ytm"), "%" if b.get("ytm") not in (None, "") and "%" not in str(b.get("ytm")) else ""),
                         _v(b.get("rating"))])
        last_h = "評等 S&P/穆迪/惠譽"
        if not any(b.get("rating") for b in new):      # 沒有評等資料 → 改顯示最低申購
            last_h = "最低申購"
            for r, b in zip(rows, new):
                r[-1] = _v(b.get("min_amt"))
        y = _table(d, y, ["債券", "幣別", "票面", "到期日", "YTM", last_h],
                   rows, [236, 76, 124, 160, 104, 244], ["l", "l", "r", "r", "r", "r"], size=24)
        y += 24

    # 3) 下週
    y = _section(d, y, "下週要注意", data.get("next_range", ""))
    _t(d, (PAD + 24, y), f"配息前申購截止：{data.get('cutoff_n', 0)} 檔", 30, bold=True)
    _t(d, (PAD + 24 + _w(d, f"配息前申購截止：{data.get('cutoff_n', 0)} 檔", 30) + 16, y + 6),
       "（每日配息雷達會提醒）", 24, fill=MUTED)
    y += 56
    mats = data.get("mats") or []
    _t(d, (PAD + 24, y), f"到期回流：{len(mats)} 檔" if mats else "到期回流：無", 30, bold=True)
    y += 52
    for m in mats[:5]:
        _t(d, (PAD + 48, y), f"{m['date']}　{m['name']}　{m.get('ccy', '')} {m.get('coupon', '')}%", 26, fill=INK)
        y += 44
    y += 24

    # 4) 產業利差
    secs = data.get("sectors") or []
    if secs:
        y = _section(d, y, "本行上架產業別利差", "USD，窄 → 寬")
        rows, colors = [], []
        for r in secs[:8]:
            sp = f"{r['med_spread']:+.0f}bp" if r.get("med_spread") is not None else "—"
            ch = "—"
            if r.get("avg_chg30") is not None:
                ch = "0.0%" if abs(r["avg_chg30"]) < 0.05 else f"{r['avg_chg30']:+.1f}%"
            rows.append([r["sector"], f"{r['med_ytm']:.2f}%", sp, f"{r['n']}",
                         f"{r['avg_years']:.1f}年" if r.get("avg_years") is not None else "—", ch])
            c = None
            if r.get("avg_chg30") is not None and abs(r["avg_chg30"]) >= 0.05:
                c = UP if r["avg_chg30"] > 0 else DOWN
            colors.append([None, None, None, None, None, c])
        y = _table(d, y, ["產業", "YTM中位數", "較美債", "檔數", "平均年期", "近30天價格"],
                   rows, [190, 160, 140, 90, 150, 214], ["l", "r", "r", "r", "r", "r"], colors=colors)
        y += 6
        note = ("僅計入本行上架債券，非市場指數；較美債＝與同剩餘年期美債殖利率之利差；"
                "近30天價格＝Offer 平均漲跌（紅＝漲、綠＝跌）。")
        for ln in _wrap(d, note, 22, W - 2 * PAD - 24):
            _t(d, (PAD + 12, y), ln, 22, fill=MUTED); y += 34
        y += 16

    # 頁尾
    y += 10
    d.line([PAD, y, W - PAD, y], fill=LINE_C, width=2)
    y += 24
    _t(d, (W / 2, y), "完整條件與最低申購面額請以總行報價檔為準｜內部參考，非投資建議，請勿外傳",
       22, fill=MUTED, anchor="ma")
    y += 60
    img.crop((0, 0, W, y)).save(out_path, "JPEG", quality=92)
    return out_path


def _wrap(d, s, size, max_w):
    out, cur = [], ""
    for ch in s:
        if _w(d, cur + ch, size) > max_w:
            out.append(cur); cur = ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


# ── 從文字版的「報價異動」區塊解析出漲跌清單 ──
_RE_HEAD = re.compile(r"^▪\s*(.+?)\s+([A-Z]{3})｜(.+)$")
_RE_DET = re.compile(r"Offer\s*([\d.]+)→([\d.]+)（([+-][\d.]+)%）(?:｜YTM\s*([\d.]+)→([\d.]+))?")


def parse_movers(movers_txt):
    up, down, sec, cur = [], [], None, None
    for l in (movers_txt or "").split("\n"):
        s = l.strip()
        if s.startswith("📈"):
            sec = up; continue
        if s.startswith("📉"):
            sec = down; continue
        m = _RE_HEAD.match(s)
        if m and sec is not None:
            cur = dict(name=m.group(1).strip(), ccy=m.group(2), tier=m.group(3).strip())
            continue
        m = _RE_DET.search(s)
        if m and cur is not None and sec is not None:
            cur.update(old=m.group(1), new=m.group(2), pct=float(m.group(3)),
                       ytm_old=m.group(4), ytm_new=m.group(5))
            sec.append(cur)
            cur = None
    return up, down
