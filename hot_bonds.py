# -*- coding: utf-8 -*-
"""
hot_bonds.py — 昨日海外債熱銷 TOP3~5:截圖 → 讀出前幾名 → 用報價檔校正 → 畫圖
==========================================================================
流程(2026/12/10 阿堡):
  1. 阿堡在私訊打 /熱銷,再傳一張截圖/翻拍(欄位:銷量排名、ISIN、債券代碼、債券名稱、銷量)
  2. AI 讀圖,只抓名次、ISIN、代碼、名稱(不讀銷量)
  3. 票面利率、價格、YTM、到期日、評等、幣別全部從最新的 Bond Pricing 報價檔依 ISIN 帶入
     (ISIN 對不到時改用 WMBB 代碼對);報價檔找不到的那一檔就不推,私訊告訴阿堡
  4. AI 依報價檔『備註』寫一句結構說明,sales_rank_image 畫成一張圖,由 main.py 推到大群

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
        "這是一張海外債『昨日熱銷排行』的截圖或手機翻拍照(常見欄位:銷量排名、ISIN、債券代碼、債券名稱、銷量;"
        "也可能是報價表格式)。請依名次讀出前幾名(最多5名)。\n"
        "只回傳 JSON 陣列(不要任何說明文字、不要 markdown),依名次由第1名開始,每個元素:\n"
        '{"rank":1, "isin":"", "code":"", "name":"", "amount":""}\n'
        "規則:\n"
        "- 有『排名』欄就照排名欄;沒有就照由上往下的順序。\n"
        "- isin 是 12 碼英數(例如 US912810UE63、AU0000300535、XS0461626250),逐字照抄,"
        "特別注意 0/O、1/I、5/S、8/B 不要看錯;看不清楚就留空字串,不可猜。\n"
        "- code 是 WMBB 開頭的產品代碼;name 是債券中文名稱(例如 美國公債42)。\n"
        "- amount 是『銷量』欄的數字,照抄成純數字(去掉逗號與單位,例如 1,250,000 → 1250000;"
        "寫 125萬 → 1250000);沒有銷量欄或看不清楚就留空字串。"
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
    try:
        items.sort(key=lambda x: int(x.get("rank") or 99) if isinstance(x, dict) else 99)
    except Exception:
        pass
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
    table, by_code = {}, {}
    try:
        if pricing_path and os.path.exists(str(pricing_path)):
            from bond_coupon_alert import read_bonds
            for r in read_bonds(str(pricing_path)):
                table[r["isin"]] = r
                if r.get("code"):
                    by_code[str(r["code"]).strip().upper()] = r
    except Exception as e:
        print(f"[HotBonds] 讀報價檔失敗: {e}")
    for b in bonds:
        p = table.get(b.get("isin", ""))
        if not p and b.get("code"):
            # ISIN 讀錯一兩個字時,改用 WMBB 代碼對;對到就以報價檔的 ISIN 為準
            p = by_code.get(b["code"].upper().replace(" ", ""))
            if p:
                b["isin"] = p["isin"]
        b["matched"] = bool(p)
        if not p:
            continue
        try:
            from bond_coupon_alert import pi_tag
            _pt = pi_tag(p)
            b["pi"] = "專投" if "專投" in _pt else ("非專投" if "一般" in _pt else "")
        except Exception:
            b["pi"] = ""
        b["remark"] = p.get("remark", "")
        b["years"] = p.get("years")
        if p.get("ccy"):
            b["ccy"] = str(p["ccy"]).strip()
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


def add_tags(bonds: list) -> list:
    """依報價檔的備註,替每檔寫一句 20 字內的結構說明;AI 失敗就用簡單規則。"""
    todo = [b for b in bonds if b.get("matched") and not b.get("tag")]
    if not todo:
        return bonds
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
        lines = "\n".join(
            f"{i}. {b['name']}|幣別{b.get('ccy','')}|票面{b.get('coupon','')}%|{b.get('freq','')}配息|"
            f"到期{b.get('maturity','')}|剩餘{b.get('years','')}年|備註:{(b.get('remark') or '')[:400]}"
            for i, b in enumerate(todo, 1))
        prompt = (
            "以下是幾檔海外債的條件。請替每一檔寫一句 18 個中文字以內的『結構說明』(最多兩段,用・或，分隔),給理財同仁一眼看懂。\n"
            "例:「前10年固定 4.804%，2035/10 起轉浮動」「固定利率・約 6 年到期」"
            "「票息 5.0%，發行機構每季可提前買回」「美國公債・約 30 年到期」。\n"
            "只根據提供的資料寫,不可加任何推薦或評價;備註只有 W-8BEN、Make Whole Call、"
            "不銷售予某國人這類行政事項時,就寫『固定利率・約 N 年到期』。\n"
            "只回傳 JSON 字串陣列,順序與編號相同,不要其他文字。\n\n" + lines
        )
        resp = client.messages.create(model="claude-sonnet-4-6", max_tokens=600, temperature=0,
                                      messages=[{"role": "user", "content": prompt}])
        raw = "".join(x.text for x in resp.content if hasattr(x, "text"))
        tags = json.loads(re.search(r"\[.*\]", raw, re.S).group())
        for b, t in zip(todo, tags):
            b["tag"] = str(t).strip()   # 太長由畫圖時依段落自動縮短
    except Exception as e:
        print(f"[HotBonds] 結構說明產生失敗,改用規則: {e}")
    for b in todo:
        if not b.get("tag"):
            try:
                b["tag"] = f"固定利率・約 {round(float(b.get('years')))} 年到期"
            except Exception:
                b["tag"] = ""
    return bonds


def problems(bonds: list) -> list:
    """自動推到 500 人大群前的防呆;有問題就不推,改私訊通知阿堡。"""
    probs = []
    if not bonds:
        return ["截圖讀不到任何債券"]
    for i, b in enumerate(bonds, 1):
        if not ISIN_RE.match(b.get("isin", "")):
            probs.append(f"第{i}名的 ISIN 讀不清楚({b.get('isin') or '空白'})")
        if not b.get("matched"):
            # 熱銷榜常有剛上架、還沒進報價檔的新券:有名稱+合法 ISIN 就照樣上榜,卡片註明條件請洽總行
            if not b.get("name"):
                probs.append(f"第{i}名在報價檔找不到,截圖也讀不到名稱")
            b["tag"] = "報價檔未列（可能為新券），條件請洽總行"
            continue
        for k, lab in (("name", "名稱"), ("coupon", "票面利率"), ("price", "Offer Price"),
                       ("ytm", "YTM"), ("maturity", "到期日")):
            if not b.get(k):
                probs.append(f"第{i}名缺少{lab}")
    isins = [b.get("isin") for b in bonds]
    if len(set(isins)) != len(isins):
        probs.append("名單裡有重複的 ISIN")
    return probs


def _prev_session(today=None):
    from datetime import timezone
    today = today or datetime.now(timezone(timedelta(hours=8))).date()
    d = today - timedelta(days=1)
    try:
        from market_calendar import holiday_name
        while d.weekday() >= 5 or holiday_name(d, "TW"):
            d -= timedelta(days=1)
    except Exception:
        while d.weekday() >= 5:
            d -= timedelta(days=1)
    return today, d


def prev_session_word(today=None) -> str:
    """標題用:前一營業日就是昨天→『昨日』;週一/連假後→『上週五』『週三』(2026/12/21 阿堡)"""
    today, d = _prev_session(today)
    if d == today - timedelta(days=1):
        return "昨日"
    same_week = today.isocalendar()[1] == d.isocalendar()[1]
    return ("" if same_week else "上") + f"週{WEEK[d.weekday()]}"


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


def amount_of(it):
    """AI 讀到的銷量 → float;讀不到回 None(只存資料庫做排行,不顯示)"""
    try:
        v = float(str(it.get("amount") or "").replace(",", "").strip())
        return v if v > 0 else None
    except ValueError:
        return None


def build(image_bytes: bytes, pricing_path, out_path):
    """完整流程。回傳 (bonds, 問題清單);沒問題時 out_path 已畫好圖。"""
    from sales_rank_image import render_top3
    bonds = enrich_with_pricing(extract_from_screenshot(image_bytes), pricing_path)
    probs = problems(bonds)
    if not probs:
        add_tags(bonds)
    if not probs:
        render_top3(bonds, prev_session_label(), out_path,
                    title=f"{prev_session_word()}海外債熱銷 TOP {min(len(bonds), 5)}")
    return bonds, probs
