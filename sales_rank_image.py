# -*- coding: utf-8 -*-
"""
sales_rank_image.py — 昨日海外債熱銷前三名排行圖(給 LINE 大群)
=================================================================
輸入:三檔債券的條件(由銷量截圖辨識出來,或手動給)
輸出:一張直式 JPG,手機上一眼看完

只秀前三名的債券本身,不放理專姓名、分行、銷售金額(2026/12/9 阿堡指定)。
"""
from pathlib import Path
import re
from PIL import Image, ImageDraw, ImageFont

_FONT_DIR = Path(__file__).parent / "fonts"
# repo 裡真正的字型檔叫 NotoSansTC-Regular.tff.ttf(NotoSansTC-Regular.ttf 只是2位元組的空檔)
FONT_PATH = next((p for p in (_FONT_DIR / "NotoSansTC-Regular.tff.ttf", _FONT_DIR / "NotoSansTC-Regular.ttf")
                  if p.exists() and p.stat().st_size > 100_000), _FONT_DIR / "NotoSansTC-Regular.tff.ttf")

W = 1080
PAD = 56
BG = (244, 246, 250)
NAVY = (18, 42, 84)
INK = (30, 34, 44)
MUTED = (110, 118, 132)
CARD = (255, 255, 255)
LINE_C = (226, 230, 238)
ACCENT = (31, 138, 192)
MEDAL = [(212, 160, 23), (150, 160, 172), (184, 115, 51), (31, 138, 192), (31, 138, 192)]   # 金、銀、銅、4~5名藍


def _font(size):
    return ImageFont.truetype(str(FONT_PATH), size)


def _text(d, xy, s, size, fill=INK, bold=False, anchor="la"):
    d.text(xy, str(s), font=_font(size), fill=fill, anchor=anchor,
           stroke_width=1 if bold else 0, stroke_fill=fill)


def _fit(d, s, size, max_w, bold=False):
    """字太長就縮字級,最小 22。"""
    while size > 22 and d.textlength(str(s), font=_font(size)) + (2 if bold else 0) > max_w:
        size -= 2
    return size


def _shorten(d, s, size, max_w):
    """說明太長(最小字級也放不下)→ 從後面整段拿掉(以・，、；為段落),
    還放不下就截字加「…」。不會出現切一半的字句。"""
    s = str(s).strip().rstrip("・，,、；;")
    fits = lambda t: d.textlength(t, font=_font(size)) <= max_w
    if fits(s):
        return s
    parts = [p for p in re.split(r"[・，,、；;]", s) if p.strip()]
    while len(parts) > 1:
        parts.pop()
        t = "・".join(p.strip() for p in parts)
        if fits(t):
            return t
    t = parts[0].strip() if parts else s
    while t and not fits(t + "…"):
        t = t[:-1]
    return t + "…"


def render_top3(bonds, date_label, out_path, title=None):
    """
    bonds: 依名次排好的清單(最多5檔,標題自動寫 TOP N),每檔是 dict:
      name, isin, code, coupon, freq, price, ytm, maturity,
      rating, min_buy, sector, tag(一句話結構說明,可空)
    """
    bonds = list(bonds)[:5]
    title = title or f"昨日海外債熱銷 TOP {len(bonds)}"
    card_h = 420
    H = 280 + len(bonds) * (card_h + 32) + 70
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # ── 標題列 ──
    d.rectangle([0, 0, W, 230], fill=NAVY)
    _text(d, (PAD, 62), title, 64, fill=(255, 255, 255), bold=True)
    _text(d, (PAD, 160), date_label, 34, fill=(190, 205, 228))
    d.rectangle([0, 230, W, 238], fill=ACCENT)

    y = 280
    for i, b in enumerate(bonds):
        x0, x1 = PAD, W - PAD
        d.rounded_rectangle([x0, y, x1, y + card_h], radius=28, fill=CARD, outline=LINE_C, width=2)
        d.rounded_rectangle([x0, y, x0 + 14, y + card_h], radius=7, fill=MEDAL[i])

        # 名次圓章
        cx, cy, r = x0 + 86, y + 84, 50
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=MEDAL[i])
        _text(d, (cx, cy + 2), str(i + 1), 56, fill=(255, 255, 255), bold=True, anchor="mm")

        # 名稱 + 代號
        nx = x0 + 160
        # 右上角:專投 / 非專投 標籤
        badge_w = 0
        if b.get("pi") in ("專投", "非專投"):
            _bt = "專投券" if b["pi"] == "專投" else "非專投券"
            _bf, _bg = ((176, 32, 40), (252, 228, 228)) if b["pi"] == "專投" else ((20, 120, 70), (222, 244, 232))
            _bw = d.textlength(_bt, font=_font(30)) + 36
            d.rounded_rectangle([x1 - 30 - _bw, y + 34, x1 - 30, y + 84], radius=25, fill=_bg)
            _text(d, (x1 - 30 - _bw / 2, y + 59), _bt, 30, fill=_bf, bold=True, anchor="mm")
            badge_w = _bw + 20
        nsize = _fit(d, b["name"], 48, x1 - nx - 30 - badge_w, bold=True)
        _text(d, (nx, y + 40), b["name"], nsize, bold=True)
        _ccy = f"　{b['ccy']}" if b.get("ccy") else ""
        _text(d, (nx, y + 104), f"{b.get('isin', '')}　{b.get('code', '')}{_ccy}", 28, fill=MUTED)
        if b.get("tag"):
            tsize = max(_fit(d, b["tag"], 28, x1 - nx - 70), 25)   # 字不要小於 25,放不下就縮短句子
            b["tag"] = _shorten(d, b["tag"], tsize, x1 - nx - 70)
            tw = d.textlength(b["tag"], font=_font(tsize))
            d.rounded_rectangle([nx, y + 150, nx + tw + 32, y + 196], radius=23, fill=(230, 243, 250))
            _text(d, (nx + 16, y + 173), b["tag"], tsize, fill=ACCENT, anchor="lm")

        # 條件格(3 欄 × 2 列)
        def _v(k, suffix=""):
            v = str(b.get(k) or "").strip()
            return f"{v}{suffix}" if v else "—"
        cells = [
            ("票面利率", _v("coupon", "%")), ("配息", _v("freq")), ("Offer Price", _v("price")),
            ("YTM/YTC", _v("ytm", "%")), ("到期日", _v("maturity")), ("評等 S&P/穆迪/惠譽", _v("rating")),
        ]
        gx, gy = x0 + 40, y + 222
        cw = (x1 - x0 - 80) / 3
        for k, (lab, val) in enumerate(cells):
            cxk = gx + (k % 3) * cw
            cyk = gy + (k // 3) * 100
            _text(d, (cxk, cyk), lab, 24, fill=MUTED)
            vsize = _fit(d, val, 36, cw - 20, bold=True)
            _text(d, (cxk, cyk + 32), val, vsize, fill=NAVY, bold=True)
        y += card_h + 32

    # ── 頁尾 ──
    foot = "最低申購面額與完整條件請以總行報價檔為準｜內部參考，請勿外傳"
    _text(d, (W // 2, y + 30), foot, _fit(d, foot, 26, W - 2 * PAD), fill=MUTED, anchor="mm")

    img.save(out_path, "JPEG", quality=92)
    return out_path


if __name__ == "__main__":
    # 2026/12/9 阿堡給的三檔試做
    demo = [
        dict(name="美國運通公司債5", isin="US025816EM76", code="WMBB26040014",
             coupon="4.804", freq="每半年", price="94.81", ytm="5.59/5.55",
             maturity="2036/10/24", rating="A- / A2 / A", min_buy="2,000", sector="金融",
             tag="前10年固定 4.804%，2035/10 起轉浮動"),
        dict(name="洲際交易所公司債2", isin="US45866FAW41", code="WMBB22090008",
             coupon="4.6", freq="每半年", price="97.03", ytm="5.16",
             maturity="2033/03/15", rating="A- / A3 / -", min_buy="10,000", sector="金融",
             tag="固定利率・約 6 年到期"),
        dict(name="法國興業銀行債18", isin="XS2781320051", code="WMBB24040005",
             coupon="5", freq="每季", price="95.40", ytm="5.61/6.13",
             maturity="2036/04/23", rating="A / N/A / N/A", min_buy="10,000", sector="金融",
             tag="票息 5.0%，發行機構每季可提前買回"),
    ]
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "sales_rank_demo.jpg"
    render_top3(demo, "2026/12/08（週二）成交", out)
    print(out)
