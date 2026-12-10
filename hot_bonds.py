# -*- coding: utf-8 -*-
"""
hot_bonds.py — 昨日海外債熱銷 TOP3~5:截圖 → 讀出前幾名 → 用報價檔校正 → 畫圖
==========================================================================
流程(2026/12/10 阿堡):
  1. 阿堡在私訊打 /熱銷,再傳一張截圖(報價檔格式,由上往下就是第1、2、3名)
  2. AI 讀截圖,抓出三檔的 ISIN 與條件
  3. 用最新的 Bond Pricing 報價檔,依 ISIN 把數字換成報價檔上的正確值
     (AI 讀圖偶爾會看錯數字;報價檔才是準的。報價檔找不到才用 AI 讀到的)
  4. sales_rank_image 畫成一張圖,由 main.py 推到大群

只秀前三名的債券本身,不放理專姓名、分行、銷售金額。
"""
import base64
import json
import os
import re
from datetime import date, datetime, timedelta

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")
WEEK = "一二三四五六日"


def _media_type(b: bytes) -> str:
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def extract_from_screenshot(image_bytes: bytes) -> list:
    """AI 讀截圖,回傳依名次排好的 list(最多5檔)。讀不到回空 list。"""
    import anthropic
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
    prompt = (
        "這是一張台灣銀行海外債報價表的截圖。由上往下每一列依序就是昨日熱銷第1、2、3…名(最多5列)。\n"
        "請逐列讀出,只回傳 JSON 陣列(不要任何說明文字、不要 markdown),每個元素格式:\n"
        '{"isin":"", "code":"", "name":"", "coupon":"", "freq":"", "price":"", "ytm":"", '
        '"maturity":"YYYY/MM/DD", "rating":"S&P / Moody / Fitch", "tag":""}\n'
        "規則:\n"
        "- 數字照圖上抄,看不清楚就留空字串,不可猜。\n"
        "- isin 是 12 碼(例如 US025816EM76);code 是 WMBB 開頭的產品代碼。\n"
        "- rating 用『 / 』隔開三家,沒有的寫 -(例如 A- / A3 / -)。\n"
        "- tag:根據該列『備註』與票面利率,寫一句 20 字以內的結構說明,"
        "例如「前10年固定 4.804%，2035/10 起轉浮動」「固定利率・約 6 年到期」「票息 5.0%，發行機構每季可提前買回」;"
        "備註只寫 W-8BEN 或 Make Whole Call 這類行政事項時,就寫固定利率加剩餘年期。\n"
        "- 最多 5 檔,依截圖由上往下的順序,截圖有幾列就回幾檔。"
    )
    resp = client.messages.create(
        model="claude-sonnet-4-6", max_tokens=1500, temperature=0,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": _media_type(image_bytes),
                                         "data": base64.b64encode(image_bytes).decode()}},
            {"type": "text", "text": prompt},
        ]}],
    )
    raw = "".join(b.text for b in resp.content if hasattr(b, "text")).strip()
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group())
    except Exception:
        return []
    out = []
    for it in items[:5]:
        if not isinstance(it, dict):
            continue
        it = {k: str(v or "").strip() for k, v in it.items()}
        it["isin"] = it.get("isin", "").upper().replace(" ", "")
        out.append(it)
    return out


def _num(v, nd=None):
    """報價檔數字 → 字串;去掉多餘的 0。"""
    try:
        f = float(v)
    except Exception:
        return str(v or "").strip()
    if nd is not None:
        return f"{f:.{nd}f}"
    return f"{f:.4f}".rstrip("0").rstrip(".")


def enrich_with_pricing(bonds: list, pricing_path) -> list:
    """依 ISIN 用報價檔的數字覆蓋 AI 讀到的;回傳同一份 list,每檔加 matched=True/False。"""
    table = {}
    try:
        if pricing_path and os.path.exists(str(pricing_path)):
            from bond_coupon_alert import read_bonds
            table = {b["isin"]: b for b in read_bonds(str(pricing_path))}
    except Exception as e:
        print(f"[HotBonds] 讀報價檔失敗(改用截圖數字): {e}")
    for b in bonds:
        p = table.get(b.get("isin", ""))
        b["matched"] = bool(p)
        if not p:
            continue
        b["name"] = p.get("name") or b.get("name", "")
        b["code"] = str(p.get("code") or b.get("code", "")).strip()
        if p.get("coupon") not in (None, ""):
            b["coupon"] = _num(p["coupon"])
        if p.get("freq"):
            b["freq"] = p["freq"]
        if p.get("offer") not in (None, ""):
            b["price"] = _num(p["offer"], 2)
        if p.get("ytm") not in (None, ""):
            b["ytm"] = _num(p["ytm"]) if isinstance(p["ytm"], (int, float)) else str(p["ytm"]).strip()
        if isinstance(p.get("maturity"), date):
            b["maturity"] = p["maturity"].strftime("%Y/%m/%d")
        if p.get("ratings"):
            b["rating"] = p["ratings"]
    return bonds


def problems(bonds: list) -> list:
    """自動推到 500 人大群前的防呆;有問題就不推,改私訊通知阿堡。"""
    probs = []
    if not bonds:
        return ["截圖讀不到任何債券"]
    for i, b in enumerate(bonds, 1):
        if not ISIN_RE.match(b.get("isin", "")):
            probs.append(f"第{i}名的 ISIN 讀不清楚({b.get('isin') or '空白'})")
        for k, lab in (("name", "名稱"), ("coupon", "票面利率"), ("price", "Offer Price"),
                       ("ytm", "YTM"), ("maturity", "到期日")):
            if not b.get(k):
                probs.append(f"第{i}名缺少{lab}")
    isins = [b.get("isin") for b in bonds]
    if len(set(isins)) != len(isins):
        probs.append("名單裡有重複的 ISIN")
    return probs


def prev_session_label(today=None) -> str:
    """昨天(前一個台灣營業日)的標籤,例:2026/12/09（週三）成交"""
    from datetime import timezone
    d = today or datetime.now(timezone(timedelta(hours=8))).date()
    d -= timedelta(days=1)
    try:
        from market_calendar import holiday_name
        while d.weekday() >= 5 or holiday_name(d, "TW"):
            d -= timedelta(days=1)
    except Exception:
        while d.weekday() >= 5:
            d -= timedelta(days=1)
    return f"{d:%Y/%m/%d}（週{WEEK[d.weekday()]}）成交"


def build(image_bytes: bytes, pricing_path, out_path):
    """完整流程。回傳 (bonds, 問題清單);沒問題時 out_path 已畫好圖。"""
    from sales_rank_image import render_top3
    bonds = enrich_with_pricing(extract_from_screenshot(image_bytes), pricing_path)
    probs = problems(bonds)
    if not probs:
        render_top3(bonds, prev_session_label(), out_path)
    return bonds, probs
