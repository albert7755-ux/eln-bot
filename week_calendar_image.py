"""
week_calendar_image.py — 週一「本週債市行事曆＋市場目前看法」圖（2026/12/21 阿堡要求）

render_week_calendar(data, out_path)
data = {
  "range": "12/21–12/25",
  "stats": [("10年期美債", "4.99%"), ("2年期美債", "4.82%"), ("1月升息機率", "約85%")],
  "view": ["一句話", "一句話", ...],           # 市場目前看法，2~3 句
  "days": [{"date": "12/22", "wd": "二",
            "events": [{"time": "23:00", "name": "美國12月消費者信心", "note": "前值103.3", "key": False}]}],
}
"""
from PIL import Image, ImageDraw

from weekly_image import (W, PAD, BG, NAVY, INK, MUTED, CARD, LINE_C, ACCENT, GOLD,
                          _t, _w, _wrap, _section)

KEY_BG = (255, 246, 222)


def render_week_calendar(data, out_path):
    img = Image.new("RGB", (W, 4000), BG)
    d = ImageDraw.Draw(img)

    # 標題
    d.rectangle([0, 0, W, 210], fill=NAVY)
    _t(d, (PAD, 44), "本週債市行事曆", 64, fill=(255, 255, 255), bold=True)
    _t(d, (PAD, 140), f"{data['range']}｜時間皆為台灣時間", 30, fill=(200, 210, 228))
    d.rectangle([0, 210, W, 218], fill=ACCENT)
    y = 254

    # 關鍵數字
    stats = data.get("stats") or []
    if stats:
        n = len(stats)
        gap = 18
        bw = (W - 2 * PAD - gap * (n - 1)) / n
        for i, (lab, val) in enumerate(stats):
            x0 = PAD + i * (bw + gap)
            d.rounded_rectangle([x0, y, x0 + bw, y + 128], radius=16, fill=CARD, outline=LINE_C, width=2)
            _t(d, (x0 + bw / 2, y + 20), lab, 26, fill=MUTED, anchor="ma")
            _t(d, (x0 + bw / 2, y + 58), val, 44, fill=NAVY, bold=True, anchor="ma")
        y += 128 + 36

    # 市場目前看法
    view = data.get("view") or []
    if view:
        y = _section(d, y, "市場目前看法")
        box_top = y
        inner = W - 2 * PAD - 64
        lines = []
        for s in view:
            lines.append(_wrap(d, s, 30, inner - 30))
        h = sum(len(l) for l in lines) * 46 + (len(lines) - 1) * 18 + 48
        d.rounded_rectangle([PAD, box_top, W - PAD, box_top + h], radius=16, fill=CARD, outline=LINE_C, width=2)
        yy = box_top + 24
        for ls in lines:
            d.ellipse([PAD + 32, yy + 16, PAD + 44, yy + 28], fill=ACCENT)
            for ln in ls:
                _t(d, (PAD + 62, yy), ln, 30, fill=INK)
                yy += 46
            yy += 18
        y = box_top + h + 40

    # 行事曆
    y = _section(d, y, "本週焦點")
    for day in data.get("days") or []:
        evs = day.get("events") or []
        rows_h = []
        for e in evs:
            nm = e["name"] + (f"（{e['note']}）" if e.get("note") else "")
            rows_h.append(_wrap(d, nm, 30, W - 2 * PAD - 300 - (170 if e.get("key") else 0)))
        h = max(120, sum(max(1, len(r)) * 44 + 28 for r in rows_h) + 16)
        d.rounded_rectangle([PAD, y, W - PAD, y + h], radius=16, fill=CARD, outline=LINE_C, width=2)
        # 左側日期欄
        d.rounded_rectangle([PAD, y, PAD + 150, y + h], radius=16, fill=(232, 240, 250))
        d.rectangle([PAD + 134, y, PAD + 150, y + h], fill=(232, 240, 250))
        _t(d, (PAD + 75, y + h / 2 - 34), day["date"], 34, fill=NAVY, bold=True, anchor="ma")
        _t(d, (PAD + 75, y + h / 2 + 8), f"週{day['wd']}", 26, fill=MUTED, anchor="ma")
        yy = y + 8
        for e, r in zip(evs, rows_h):
            rh = max(1, len(r)) * 44 + 28
            if len(evs) == 1:
                rh = h - 16
            if e.get("key"):
                d.rectangle([PAD + 152, yy + 2, W - PAD - 4, yy + rh - 2], fill=KEY_BG)
            _t(d, (PAD + 172, yy + (rh - 44) / 2 if len(evs) == 1 else yy + 14), e.get("time") or "—", 28, fill=ACCENT if e.get("time") else MUTED, bold=True)
            ty = yy + ((rh - len(r) * 44) / 2 - 2 if len(evs) == 1 else 12)
            for ln in r:
                _t(d, (PAD + 280, ty), ln, 30, fill=INK)
                ty += 44
            if e.get("key"):
                _t(d, (W - PAD - 24, yy + 14), "★ 本週重點", 24, fill=GOLD, bold=True, anchor="ra")
            yy += rh
        y += h + 18

    # 頁尾
    y += 14
    d.line([PAD, y, W - PAD, y], fill=LINE_C, width=2)
    y += 24
    _t(d, (W / 2, y), "數據時間與預期值以官方公布為準｜內部參考，非投資建議，請勿外傳",
       22, fill=MUTED, anchor="ma")
    y += 60
    img.crop((0, 0, W, y)).save(out_path, "JPEG", quality=92)
    return out_path
