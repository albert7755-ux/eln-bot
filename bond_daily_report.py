# bond_daily_report.py
# 債券市場日報 —— 獨立於 daily_report.py,專注固定收益
# 架構跟 daily_report.py 一樣:抓數據 → 組版型 → Claude 搜新聞寫評論 → 推播
# 使用的環境變數與 daily_report.py 完全相同,不需要新增任何設定

import os
import csv
import io
import re
import requests
import yfinance as yf
from datetime import datetime
import anthropic
import pytz

LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
LINE_USER_ID = os.environ.get("LINE_USER_ID")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
DATABASE_URL = os.environ.get("DATABASE_URL")


# ==============================
# 一、數據抓取
# ==============================

def _hist_closes(symbol: str, days: int = 12):
    """回傳 [(日期, 收盤), ...],由舊到新。"""
    hist = yf.Ticker(symbol).history(period=f"{days}d", auto_adjust=False)
    if hist is None or hist.empty:
        return []
    out = []
    for ts, row in hist.iterrows():
        c = row.get("Close")
        try:
            if c is None or c != c:      # NaN
                continue
            d = ts.date() if hasattr(ts, "date") else None
            out.append((d, float(c)))
        except Exception:
            continue
    return out


def _safe_close_pair(symbol: str, target_date=None):
    """
    抓收盤價與前一交易日收盤,回傳最新值、變化、變化%。

    ★ 為什麼要有 target_date ★
    原本這裡直接取最後兩根 K 棒,對 ETF 沒問題(16:00 ET 收盤後就不再有新棒),
    但對原油期貨是錯的:CL=F 每天 14:30 ET 結算,18:00 ET 就開下一盤,
    Yahoo 會馬上建一根「明天日期」的未完成 K 棒。
    龍蝦 06:30(台北)跑 = 夏令 18:30 ET,剛好撈到那根未完成的棒,
    於是變成「明天的盤中價 減 昨天的結算價」——2026/9/23 那份 WTI -6.41% 就是這樣來的。
    (冬令 17:30 ET 落在 17:00~18:00 的休息時段,反而會對;
     也就是說這是個「夏天才發作」的 bug,最難查。)

    解法不是去追時鐘(夏令冬令會漂),而是鎖定日期:
    給定 target_date(用美國財政部殖利率曲線那天,報告本來就以它為準),
    只採用「日期 <= target_date」的最後一根棒,永遠不會撈到未來的未完成棒。
    """
    rows = _hist_closes(symbol)
    if len(rows) < 2:
        return None

    if target_date:
        usable = [i for i, (d, _) in enumerate(rows) if d and d <= target_date]
        idx = usable[-1] if usable else len(rows) - 1
    else:
        idx = len(rows) - 1
    if idx < 1:
        return None

    d_last, last_close = rows[idx]
    d_prev, prev_close = rows[idx - 1]
    change = last_close - prev_close
    pct = (change / prev_close) * 100 if prev_close else 0.0

    return {
        "price": round(last_close, 3),
        "change": round(change, 3),
        "pct": round(pct, 2),
        "date": d_last,
        "prev_date": d_prev,
        # 有指定基準日卻對不上 → 顯示時要標註,不要假裝同一天
        "aligned": (target_date is None) or (d_last == target_date),
    }


TREASURY_COLS = {
    "US3M": ["3 Mo"], "US2Y": ["2 Yr"], "US5Y": ["5 Yr"],
    "US10Y": ["10 Yr"], "US20Y": ["20 Yr"], "US30Y": ["30 Yr"],
}

MARKET_SYMBOLS = {"US3M": "US3M", "US2Y": "US2Y", "US5Y": "US5Y",
                  "US10Y": "US10Y", "US20Y": "US20Y", "US30Y": "US30Y"}


def get_market_curve(expected_date):
    """
    市場收盤殖利率(CNBC 報價,與一般看盤 App 同口徑),各天期同一時間點。
    2026/12/11:財政部曲線是美東下午 3:30 的報價,尾盤大波動(12/10 CPI 後股市尾盤重挫)拍不到,
    日報寫「10年升1bp」,看盤 App 卻是降約 4bp → 改以市場收盤為主,財政部當備援。
    嚴格檢查:六個天期都要有、報價日期(美東)必須是應有交易日、數值合理,否則回 None 改走財政部。
    """
    url = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols="
           + "%7C".join(MARKET_SYMBOLS.values())
           + "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json&events=1")
    try:
        resp = requests.get(url, headers=JGB_HEADERS, timeout=15)
        resp.raise_for_status()
        js = resp.json()
        quotes = (js.get("FormattedQuoteResult") or {}).get("FormattedQuote") or []
        if isinstance(quotes, dict):
            quotes = [quotes]
        by_sym = {str(q.get("symbol", "")).upper(): q for q in quotes}

        def num(v):
            try:
                return float(str(v).replace("%", "").replace(",", "").strip())
            except Exception:
                return None

        exp_str = expected_date.strftime("%Y-%m-%d")
        out = {"date": expected_date.strftime("%m/%d/%Y"), "source": "市場收盤"}
        for key, sym in MARKET_SYMBOLS.items():
            q = by_sym.get(sym)
            if not q:
                print(f"[BondDaily] 市場收盤缺 {sym},改用財政部")
                return None
            last, prev = num(q.get("last")), num(q.get("previous_day_closing"))
            qdate = str(q.get("last_time") or "")[:10]
            if last is None or not (0 < last < 20):
                print(f"[BondDaily] 市場收盤 {sym} 數值異常 {q.get('last')},改用財政部")
                return None
            if qdate != exp_str:
                print(f"[BondDaily] 市場收盤 {sym} 報價日 {qdate} ≠ 應有交易日 {exp_str},改用財政部")
                return None
            chg = (last - prev) if prev is not None else num(q.get("change"))
            if chg is None or abs(chg) > 1:
                print(f"[BondDaily] 市場收盤 {sym} 漲跌異常 {chg},改用財政部")
                return None
            out[key] = {"price": round(last, 3), "change": round(chg, 3), "pct": 0.0, "date": out["date"]}
        return out
    except Exception as e:
        print(f"[BondDaily] 市場收盤報價抓取失敗,改用財政部: {e}")
        return None


def get_treasury_curve():
    """
    美國財政部官方每日公債殖利率曲線(Par Yield Curve)。
    一次取得所有天期、同一個交易日,徹底解決混用 yfinance/FRED 造成的日期錯位。
    回傳 {"date":..., "prev_date":..., "US3M":{price,change,...}, ...} 或 None。
    """
    from datetime import datetime as _dt
    year = _dt.now().year
    urls = [
        ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
         f"daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&"
         f"field_tdr_date_value={year}&page&_format=csv"),
        ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
         f"daily-treasury-rates.csv/{year-1}/all?type=daily_treasury_yield_curve&"
         f"field_tdr_date_value={year-1}&page&_format=csv"),
    ]
    for url in urls:
        try:
            resp = requests.get(url, headers=JGB_HEADERS, timeout=20)
            resp.raise_for_status()
            rows = list(csv.reader(io.StringIO(resp.text)))
            if len(rows) < 3:
                continue
            header = [c.strip() for c in rows[0]]
            data_rows = [r for r in rows[1:] if r and r[0].strip()]
            if len(data_rows) < 2:
                continue
            # 財政部 CSV 為新到舊排列;第一列是最新交易日
            latest, prev = data_rows[0], data_rows[1]
            def pick(row, names):
                for nm in names:
                    if nm in header:
                        idx = header.index(nm)
                        try:
                            v = row[idx].strip()
                            if v not in ("", "N/A"):
                                return float(v)
                        except Exception:
                            pass
                return None
            out = {"date": latest[0].strip(), "prev_date": prev[0].strip()}
            got = 0
            for key, names in TREASURY_COLS.items():
                cur, pre = pick(latest, names), pick(prev, names)
                if cur is None:
                    out[key] = None
                    continue
                out[key] = {"price": round(cur, 3),
                            "change": round(cur - pre, 3) if pre is not None else 0.0,
                            "pct": 0.0, "date": out["date"]}
                got += 1
            if got >= 5:
                print(f"[BondDaily] Treasury curve {out['date']} (vs {out['prev_date']}) 取得 {got} 個天期")
                return out
        except Exception as e:
            print(f"[BondDaily] Treasury curve 抓取失敗: {e}")
    return None


def get_fred_yield(series_id: str):
    """
    從 FRED 公開 CSV 抓殖利率(不用 API key)。
    yfinance 沒有 2年期(DGS2)與 20年期(DGS20)的指數代號,所以走 FRED。
    注意:FRED 數據會比市場晚一個交易日左右,僅供參考。
    """
    try:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        rows = list(csv.reader(io.StringIO(resp.text)))
        # 取最後兩個有數值的日期(FRED 假日會填 ".")
        values = [(r[0], float(r[1])) for r in rows[1:] if len(r) >= 2 and r[1] not in (".", "")]
        if len(values) < 2:
            return None
        prev, last = values[-2][1], values[-1][1]
        return {
            "price": round(last, 3),
            "change": round(last - prev, 3),
            "pct": 0.0,
            "date": values[-1][0],
        }
    except Exception as e:
        print(f"[BondDaily] FRED {series_id} 抓取失敗: {e}")
        return None


def get_credit_spreads():
    """
    信用利差(OAS)走 FRED 的 ICE BofA 指數。原始單位是百分點,乘100換成bp。
      BAMLC0A0CM   = 投資等級(IG)美元公司債 OAS
      BAMLH0A0HYM2 = 非投資等級(HY)美元公司債 OAS
    這是同仁每天最想知道、但數據區以前沒有的一塊(過去只能靠 AI 上網搜,常常搜不到數字)。
    FRED 比市場慢約一個交易日,所以務必把日期印出來,不可讓 AI 寫成「昨晚利差怎樣」。
    """
    out = {}
    for key, sid, label in (("IG", "BAMLC0A0CM", "投資等級"),
                            ("HY", "BAMLH0A0HYM2", "非投資等級")):
        r = get_fred_yield(sid)          # 回傳 price/change/date,單位是 %
        if not r:
            continue
        try:
            d = datetime.strptime(r["date"], "%Y-%m-%d").date()
        except Exception:
            d = None
        out[key] = {
            "label": label,
            "bp": round(r["price"] * 100),
            "chg_bp": round(r["change"] * 100),
            "date": d,
        }
    return out or None


JGB_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def _parse_jgb_date(raw: str):
    """MOF 日期格式:2026/9/8、2026-09-08、R8.9.8(令和)"""
    from datetime import datetime as _dt, date as _date
    t = raw.strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y.%m.%d"):
        try:
            return _dt.strptime(t, fmt).date()
        except ValueError:
            pass
    m = re.match(r"^[RＲ](\d+)[.．/](\d+)[.．/](\d+)$", t)
    if m:
        try:
            return _date(2018 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return None


def _parse_jgb_10y_series(text: str):
    """從 MOF CSV 解析 (日期, 10年期殖利率) 序列,依日期排序;日期解析失敗的列跳過"""
    rows = [r for r in csv.reader(io.StringIO(text)) if len(r) >= 11]
    col = 10
    for r in rows:
        cells = [c.strip() for c in r]
        if "10Y" in cells:
            col = cells.index("10Y"); break
        if "10年" in cells:
            col = cells.index("10年"); break
    series = []
    for r in rows:
        if len(r) <= col:
            continue
        d = _parse_jgb_date(r[0])
        if d is None:
            continue
        try:
            series.append((d, float(r[col].strip())))
        except ValueError:
            continue
    series.sort(key=lambda x: x[0])
    return series


def _parse_jgb_10y_csv(text: str):
    """相容舊呼叫:只回傳數值序列(已依日期排序)"""
    return [v for _, v in _parse_jgb_10y_series(text)]


def get_jgb_10y_month():
    """
    近一個月日本10年期殖利率走勢:抓 MOF 當月 CSV 的全部日資料,
    不足 15 筆時(月初)再併上完整歷史檔補足。回傳最近約 22 筆 float。
    """
    urls = [
        ("https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv", "utf-8"),
        ("https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv", "shift_jis"),
        ("https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv", "utf-8"),
    ]
    series = []
    for url, enc in urls:
        try:
            resp = requests.get(url, headers=JGB_HEADERS, timeout=20)
            if resp.status_code != 200:
                continue
            vals = _parse_jgb_10y_csv(resp.content.decode(enc, errors="ignore"))
            if not vals:
                continue
            if not series:
                series = vals
            else:
                series = vals[-(30):] + series  # 歷史檔在前
            if len(series) >= 15:
                break
        except Exception as e:
            print(f"[BondDaily] JGB month {url} 失敗: {e}")
    return series[-22:] if series else []

def jgb_month_line(series):
    """把近一月序列壓成一行:月初/兩週前/一週前/最新 四個點＋總變化"""
    if len(series) < 6:
        return ""
    pts = [series[0], series[max(0, len(series)//2 - 1)], series[-6], series[-1]]
    chg_bp = (series[-1] - series[0]) * 100
    trail = " → ".join(f"{v:.2f}" for v in pts)
    return f"近一月走勢:{trail}%(約{chg_bp:+.0f}bp,財務省基準)"

def get_jgb_10y():
    """
    日本10年期公債殖利率(財務省官方資料),依序嘗試三個來源:
    1. 英文版當月 CSV(jgbcme.csv,注意檔名有個 e)
    2. 日文版當月 CSV(jgbcm.csv,Shift-JIS 編碼)
    3. 英文版完整歷史 CSV(每月1號當月檔只有一筆資料時的備援)
    """
    sources = [
        ("https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv", "utf-8"),
        ("https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv", "shift_jis"),
        ("https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv", "utf-8"),
    ]
    for url, enc in sources:
        fname = url.rsplit("/", 1)[-1]
        try:
            resp = requests.get(url, headers=JGB_HEADERS, timeout=20)
            if resp.status_code != 200:
                print(f"[BondDaily] MOF {fname} HTTP {resp.status_code},換下一個來源")
                continue
            series = _parse_jgb_10y_series(resp.content.decode(enc, errors="ignore"))
            if len(series) >= 2:
                (d_prev, prev), (d_last, last) = series[-2], series[-1]
                print(f"[BondDaily] JGB 來源 {fname}: {d_prev} {prev} → {d_last} {last}")
                return {"price": round(last, 3), "change": round(last - prev, 3), "pct": 0.0,
                        "date": d_last, "source": "MOF"}
            print(f"[BondDaily] MOF {fname} 有效數值不足({len(series)}筆),換下一個來源")
        except Exception as e:
            print(f"[BondDaily] MOF {fname} 抓取失敗: {e}")
    return None


def get_jgb_10y_investing():
    """
    Investing.com 日本10年期公債殖利率(市場報價口徑)。
    頁面含『現值、漲跌、Prev. Close』,以現值與前收計算變動。
    """
    url = "https://www.investing.com/rates-bonds/japan-10-year-bond-yield"
    try:
        resp = requests.get(url, headers={
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
            "Accept-Language": "en-US,en;q=0.9",
        }, timeout=20)
        if resp.status_code != 200:
            print(f"[BondDaily] JGB Investing HTTP {resp.status_code}")
            return None
        html = resp.text
        # 現值:出現在 instrument-price 區塊
        m = re.search(r'data-test="instrument-price-last"[^>]*>([\d.]+)<', html)
        # 前收
        m_prev = re.search(r'Prev\.\s*Close[^0-9]{0,80}?([\d.]+)', html)
        if not m:
            m = re.search(r'"last"\s*:\s*"?([\d.]{4,6})"?', html)
        if not m:
            print("[BondDaily] JGB Investing 解析不到報價")
            return None
        last = float(m.group(1))
        prev = float(m_prev.group(1)) if m_prev else None
        chg = round(last - prev, 3) if prev else 0.0
        from datetime import timedelta as _td
        tw = pytz.timezone("Asia/Taipei")
        d = datetime.now(tw).date() - _td(days=1)
        while d.weekday() >= 5:
            d -= _td(days=1)
        print(f"[BondDaily] JGB Investing: {last} (前收 {prev}, 變動 {chg:+.3f})")
        return {"price": round(last, 3), "change": chg, "pct": 0.0,
                "date": d, "source": "Investing"}
    except Exception as e:
        print(f"[BondDaily] JGB Investing 失敗: {e}")
    return None


def get_jgb_10y_te():
    """備援/交叉比對:Trading Economics 頁面上的最新值與日變化"""
    try:
        resp = requests.get("https://tradingeconomics.com/japan/government-bond-yield",
                            headers=JGB_HEADERS, timeout=20)
        if resp.status_code != 200:
            return None
        html = resp.text
        # 動詞要涵蓋「沒有變動」的講法,否則殖利率持平那天會整個抓不到
        # (實例:2026/9/22「held steady at 2.99% on September 22, 2026」)
        _verbs = (r"eased|fell|dropped|declined|slid|rose|climbed|gained|increased|decreased|"
                  r"edged (?:up|down)|held steady at|was unchanged at|remained (?:at|unchanged at)|"
                  r"steadied at|stood at|was little changed at|hovered (?:at|around)")
        m = re.search(r"(?:" + _verbs + r")\s*(?:to\s*)?([\d.]+)%\s*on\s*([A-Z][a-z]+ \d{1,2}, \d{4})", html)
        if not m:   # 最後手段:直接找「X% on <日期>」
            m = re.search(r"([\d.]+)%\s*on\s*([A-Z][a-z]+ \d{1,2}, \d{4})", html)
        m2 = re.search(r"marking a ([\d.]+) percentage points (increase|decrease)", html)
        if not m:
            return None
        val = float(m.group(1))
        d = datetime.strptime(m.group(2), "%B %d, %Y").date()
        chg = float(m2.group(1)) * (1 if m2.group(2) == "increase" else -1) if m2 else 0.0
        print(f"[BondDaily] JGB TE: {d} {val} ({chg:+.3f})")
        return {"price": round(val, 3), "change": round(chg, 3), "pct": 0.0,
                "date": d, "source": "TradingEconomics"}
    except Exception as e:
        print(f"[BondDaily] JGB TE 失敗: {e}")
    return None


def get_jgb_10y_yf():
    """
    Yahoo Finance 沒有可用的日本10年期公債殖利率商品代號
    (JP10Y-JP / ^TNX.JP / JP10YT=RR 實測皆 404 或無資料),
    保留函式介面但直接回 None,主要來源改用 TradingEconomics。
    """
    return None


def _jgb_override_path():
    """與 targets.json 同一個持久磁碟目錄"""
    import os as _os
    from pathlib import Path as _P
    for d in (_os.getenv("PERSIST_DIR", ""), "/var/data", "/data", "/tmp"):
        if d and _P(d).is_dir():
            return _P(d) / "jgb_override.json"
    return _P("/tmp/jgb_override.json")


def get_jgb_override(max_age_days=4):
    """
    讀取以 /jgb 指令手動輸入的日債殖利率(來源:富途牛牛等行情軟體)。
    超過 max_age_days 未更新則不採用,避免用到過期數字。
    """
    import json as _json
    from datetime import datetime as _dt, timedelta as _td
    try:
        fp = _jgb_override_path()
        if not fp.exists():
            return None
        d = _json.loads(fp.read_text(encoding="utf-8"))
        q_date = _dt.strptime(str(d["date"]), "%Y-%m-%d").date()
        tw_today = datetime.now(pytz.timezone("Asia/Taipei")).date()
        if (tw_today - q_date).days > max_age_days:
            print(f"[BondDaily] JGB 手動值已過期({q_date}),改用自動來源")
            return None
        print(f"[BondDaily] JGB 採用手動輸入值:{q_date} {d['price']}")
        return {"price": float(d["price"]), "change": float(d.get("change") or 0.0),
                "pct": 0.0, "date": q_date, "source": d.get("source") or "行情軟體"}
    except Exception as e:
        print(f"[BondDaily] JGB 手動值讀取失敗: {e}")
        return None


try:
    import market_calendar as _mcal
except Exception:      # pragma: no cover
    _mcal = None


def _jp_closed(d):
    """d 是不是日本休市日(週末或國定假日)"""
    if d.weekday() >= 5:
        return True
    if _mcal is not None:
        return bool(_mcal.holiday_name(d, "JPY"))
    return False


def _last_jp_trading_day(ref):
    """ref 之前最近一個日本交易日(不含 ref 當天)"""
    from datetime import timedelta as _td
    d = ref - _td(days=1)
    for _ in range(20):
        if not _jp_closed(d):
            return d
        d -= _td(days=1)
    return d


def jp_holiday_note(today_tw, back=7):
    """
    近幾天日本有沒有休市,有的話回一段人看得懂的說明,
    讓「日期沒動」不會被誤會成程式壞掉。
    """
    from datetime import timedelta as _td
    if _mcal is None:
        return ""
    hits = []
    for i in range(back):
        d = today_tw - _td(days=i)
        if d.weekday() < 5:
            nm = _mcal.holiday_name(d, "JPY")
            if nm:
                hits.append((d, nm))
    if not hits:
        return ""
    hits.sort()
    return "、".join(f"{d:%m/%d}{nm}" for d, nm in hits)


def get_jgb_10y_checked():
    """
    優先序:市場收盤(yfinance) → TradingEconomics(市場口徑) → 財務省基準利回り。
    財務省是自編基準,與行情軟體收盤約差 2~4bp,理專對不起來,故降為最後備援並標註口徑。
    預期交易日 = 台北今天的前一個日本營業日(週末往前推)。
    """
    from datetime import timedelta as _td
    tw = pytz.timezone("Asia/Taipei")
    today_tw = datetime.now(tw).date()
    # 預期交易日 = 前一個「日本」營業日。日本連假很多(如 2026/9/21~23 敬老の日連假),
    # 只跳週末會誤判成「資料未更新」。
    exp = _last_jp_trading_day(today_tw)

    # 0) 手動輸入值優先(與理專看的行情軟體一致)
    _ov = get_jgb_override()
    if _ov:
        return _ov
    # 1) Investing.com(市場報價口徑,最接近行情軟體)
    inv = get_jgb_10y_investing()
    if inv:
        return inv
    yfd = get_jgb_10y_yf()
    if yfd and yfd.get("date") == exp:
        return yfd
    te = get_jgb_10y_te()
    # TE 顯示的是最新市場值,日期可能是「今天(交易中)」或「昨日收盤」,兩者都採用
    if te and te.get("date") and exp <= te["date"] <= today_tw:
        return te
    mof = get_jgb_10y()
    if mof and mof.get("date") == exp:
        print(f"[BondDaily] JGB 市場來源不可用,改用財務省基準 {mof['price']}")
        return dict(mof, source="財務省基準")
    for cand in (yfd, te, mof):
        if cand:
            # 分辨「日本休市所以沒新數字」與「我們真的沒抓到」——理專看到的說法不一樣
            note = jp_holiday_note(today_tw)
            return dict(cand, stale=True, stale_reason=("jp_holiday" if note else "no_data"),
                        jp_holiday=note, expected_date=exp,
                        source=cand.get("source") or "財務省基準")
    return None


def get_bond_market_data():
    tickers = {
        "US3M": "^IRX",       # 美國3個月期
        "US5Y": "^FVX",       # 美國5年期
        "US10Y": "^TNX",      # 美國10年期
        "US30Y": "^TYX",      # 美國30年期
        "USDJPY": "JPY=X",    # 美元兌日圓
        "USDTWD": "TWD=X",    # 美元兌新台幣(2026/12/21 阿堡要求加入)
        "LQD": "LQD",         # 投資等級公司債 ETF(信用市場溫度計)
        "HYG": "HYG",         # 非投資等級債 ETF
        "TLT": "TLT",         # 20年期以上美債 ETF(長債價格方向)
        "WTI": "CL=F",        # WTI 原油期貨(通膨預期的即時代理指標)
        "BRENT": "BZ=F",      # Brent 原油期貨
    }

    # ── 先拿財政部曲線,它的日期就是「這份報告在講哪一個交易日」的基準 ──
    # 2026/12/5:財政部常在美東傍晚才更新,06:30 抓到的可能還是前一天的。
    # 以前把「曲線日期比預期舊」當成美國休市,結果把正常交易的 12/4(非農日)寫成休市、
    # 整份用 12/3 的舊數字。現在:休市只看假日表;曲線過時就等一下重抓,還是舊的就丟掉改走備援。
    # 不等待(2026/12/7 阿堡:等財政部會讓手動 /bonddaily 卡好幾分鐘);過時就直接走備援
    expected = _expected_us_session(datetime.now(pytz.timezone("Asia/Taipei")))
    curve = get_market_curve(expected)        # 主:市場收盤(2026/12/11 起)
    if curve:
        print(f"[BondDaily] 殖利率曲線採市場收盤 {curve['date']}")
    else:
        curve = get_treasury_curve()          # 備援 1:財政部官方曲線(美東 15:30 報價)
        cd = _parse_curve_date(curve)
        if cd is None or cd < expected:
            print(f"[BondDaily] 財政部曲線日期 {cd} 早於應有交易日 {expected},改走 yfinance + FRED 備援")
            curve = None                      # 備援 2:yfinance + FRED
    anchor = None
    if curve and curve.get("date"):
        try:
            anchor = datetime.strptime(curve["date"].strip(), "%m/%d/%Y").date()
        except Exception:
            try:
                anchor = datetime.strptime(curve["date"].strip(), "%Y-%m-%d").date()
            except Exception:
                anchor = None
    if anchor is None:
        anchor = expected
    print(f"[BondDaily] 行情基準日 = {anchor}")

    results = {"ANCHOR_DATE": anchor}
    for name, symbol in tickers.items():
        try:
            results[name] = _safe_close_pair(symbol, target_date=anchor)
            _r = results[name]
            if _r and not _r.get("aligned"):
                print(f"[BondDaily] ⚠ {name}({symbol}) 最後可用 K 棒 {_r['date']} ≠ 基準日 {anchor}")
        except Exception as e:
            results[name] = None
            print(f"[BondDaily] Error fetching {name} ({symbol}): {e}")

    results["CURVE_SOURCE"] = None
    if curve:
        for key in TREASURY_COLS:
            if curve.get(key):
                results[key] = curve[key]          # 覆蓋 yfinance 的同名天期
        results["CURVE_SOURCE"] = {"name": curve.get("source") or "美國財政部", "date": curve["date"]}
    else:
        # 備援:維持原本混用來源(2Y/20Y 走 FRED),並標示資料來源不一致
        print("[BondDaily] 財政部曲線不可用,改用 yfinance + FRED 備援")
        results["US2Y"] = get_fred_yield("DGS2")
        results["US20Y"] = get_fred_yield("DGS20")
        results["FRED10Y"] = get_fred_yield("DGS10")
        results["FRED30Y"] = get_fred_yield("DGS30")
    results["JGB10Y"] = get_jgb_10y_checked()
    try:
        results["JGB10Y_MONTH"] = get_jgb_10y_month()
    except Exception as e:
        print(f"[BondDaily] JGB month fail: {e}")
        results["JGB10Y_MONTH"] = []
    try:
        results["CREDIT_OAS"] = get_credit_spreads()
    except Exception as e:
        print(f"[BondDaily] 信用利差抓取失敗: {e}")
        results["CREDIT_OAS"] = None
    return results


# ==============================
# 二、組版型
# ==============================

def updown_mark(value: float):
    return "🔺" if value >= 0 else "▼"


def _yield_line(label: str, d: dict) -> str:
    """
    殖利率格式:絕對變化用 bp,另附相對變化率(%),
    讓「降6bp」有比較基準——同樣 6bp 對 3個月期與 30年期的意義差很多。
    """
    if not d:
        return f"{label}:數據抓取失敗"
    arrow = updown_mark(d["change"])
    bp = abs(d["change"]) * 100  # 0.05% = 5 bp
    prev = d["price"] - d["change"]
    pct = (d["change"] / prev * 100) if prev else 0.0
    return f"{label}:{d['price']:.2f}% {arrow}{bp:.0f}bp ({pct:+.2f}%)"


def _etf_line(label: str, d: dict) -> str:
    if not d:
        return f"{label}:數據抓取失敗"
    arrow = updown_mark(d["change"])
    return f"{label}:{d['price']:.2f} {arrow}{abs(d['change']):.2f} ({d['pct']:+.2f}%)"


def _last_us_trading_day(today_tw):
    """台北的今天,對應『昨晚應該有的美國交易日』= 台北日期減一天;週日/週一往前回推到週五"""
    from datetime import timedelta as _td
    # 呼叫端有的傳 datetime、有的傳 date(財政部曲線抓不到時走備用路線傳的是 date,
    # 2026/12/2 因此整份日報失敗),兩種都要能吃
    base = today_tw.date() if hasattr(today_tw, "hour") else today_tw
    d = base - _td(days=1)
    while d.weekday() >= 5:        # 週六/週日
        d -= _td(days=1)
    return d


def _jgb_rule(snapshot_text):
    """2026/12/30 阿堡:日債連日走高(當天 +7bp 到 2.80%),同事的 AI 有寫、我們的完全沒提。
    原因是提示詞只叫 AI 找『美國』的觸發事件,日債數字放在表格裡卻沒要求解讀。
    日債單日變動 >=3bp 就必須寫一段;並先算好美日10年利差,不讓 AI 自己算。"""
    m = re.search(r"日本10年期公債[:：]\s*([\d.]+)%\s*(🔺|▼)?\s*(\d+)bp", snapshot_text or "")
    u = re.search(r"^10年期[:：]\s*([\d.]+)%", snapshot_text or "", re.M)
    if not m:
        return ""
    jgb, sign, bp = float(m.group(1)), m.group(2), int(m.group(3))
    bp = -bp if sign == "▼" else bp
    spread = f"美日10年期利差約 {round((float(u.group(1)) - jgb) * 100):.0f}bp(已算好,直接引用)。" if u else ""
    mt = re.search(r"近一月走勢:.*?約([+-]\d+)bp", snapshot_text or "")
    month = int(mt.group(1)) if mt else 0
    if abs(bp) >= 3:
        return (f"【必寫-日債】日本10年期公債殖利率單日{'上升' if bp > 0 else '下降'}{abs(bp)}bp 至 {jgb:.2f}%,"
                "這是今天必須解讀的事件:【殖利率動向解讀】要有一個獨立的 📝 段落講日債,"
                "請上網查:日債變動的原因(日銀升息預期、日債標售結果、日本財政/政治、日股走勢等),"
                "德國、英國公債同一天是否同步上行(全球公債同步走高就要寫出來);"
                f"{spread}再說明這對美債的意義:日本是美債最大海外持有國,日債利率走高、美日利差縮小,"
                "日本機構把錢留在國內的誘因提高,美債的海外買盤可能減弱。\n\n")
    if abs(month) >= 10:
        return (f"【留意-日債】日本10年期公債近一個月變動約{month:+d}bp,趨勢明顯;"
                f"若和美債走勢有關,可在【殖利率動向解讀】順帶一句。{spread}\n\n")
    return ""


def _last_night_word(today_tw):
    """台北今天對應的美國交易日若不是『前一天』(週一、連假後),就不能說『昨晚』。
    2026/12/21(週一)日報把週五的事寫成『昨晚』,同事版本寫『上週五』才對。"""
    from datetime import timedelta as _td
    try:
        base = today_tw.date() if hasattr(today_tw, "hour") else today_tw
        d = _expected_us_session(today_tw)
    except Exception:
        return "昨晚"
    if d == base - _td(days=1):
        return "昨晚"
    wk = ["一", "二", "三", "四", "五", "六", "日"]
    same_week = base.isocalendar()[1] == d.isocalendar()[1]
    return ("週" if same_week else "上週") + wk[d.weekday()]


def _session_date_rule(today_tw):
    """2026/12/21 日報把週四 Nvidia 大漲 12% 寫成『昨晚(週五)』:
    明確告訴 AI 昨晚是哪一天,新聞要核對日期,更早的事不可說成昨晚。"""
    from datetime import timedelta as _td
    wk = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]
    try:
        d = _expected_us_session(today_tw)
        prev = d - _td(days=1)
        while prev.weekday() >= 5 or _us_bond_holiday(prev):
            prev -= _td(days=1)
    except Exception:
        return ""
    f = lambda x: f"{x.month}/{x.day}({wk[x.weekday()]})"
    return (
        f"【極重要-日期】本報告所說的『昨晚』只指美東 {f(d)} 這一個交易日。"
        f"搜尋到的每則新聞都要先核對發生日期:發生在 {f(prev)} 或更早的事件"
        "(例如前一天的財報、個股大漲大跌、數據公布、官員談話),不可寫成『昨晚』,"
        "也不可當成昨晚殖利率變動的原因;若要提,必須寫明是哪一天"
        f"(例如『{wk[prev.weekday()]}』)並當作背景。"
        "股市漲跌幅只能引用昨晚那個交易日的收盤數字。\n"
        + (f"【用詞】今天不是緊接在交易日之後,全文請一律寫『{_last_night_word(today_tw)}』,"
           "不要寫『昨晚』。\n" if _last_night_word(today_tw) != "昨晚" else "")
        + "【搜尋方法】請用英文、帶上確切日期去搜,例如"
        f"「Treasury yields {d:%B} {d.day} {d.year}」「Fed speakers {d:%B} {d.day} {d.year}」"
        f"「economic data {d:%B} {d.day} {d.year}」「rate futures pricing Reuters {d:%B} {d.year}」。"
        "必查:(1)當天公布的經濟數據實際值 vs 預期(含細項,如密大信心的通膨預期)"
        "(2)當天發言的 Fed 官員與重點(3)利率期貨定價的升息/降息幅度(bp)"
        "(4)本週接下來的重要數據與日期。優先採用 Reuters、Bloomberg、CNBC、WSJ 的報導。\n\n"
    )


def _us_bond_holiday(d):
    """美國債市休市日(market_calendar 的 USD 表,SIFMA 建議休市日);讀不到表就當沒休市。"""
    try:
        from market_calendar import holiday_name
        return holiday_name(d, "USD")
    except Exception as e:
        print(f"[BondDaily] 讀美國假日表失敗(當作沒休市): {e}")
        return None


def _expected_us_session(today_tw):
    """昨晚真正有開盤的美債交易日:先退到前一個平日,再跳過美國債市假日。"""
    from datetime import timedelta as _td
    d = _last_us_trading_day(today_tw)
    while d.weekday() >= 5 or _us_bond_holiday(d):
        d -= _td(days=1)
    return d


def _parse_curve_date(curve):
    """財政部曲線的日期字串 → date;沒有或格式不明回 None。"""
    from datetime import datetime as _dt
    raw = (curve or {}).get("date")
    if not raw:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return _dt.strptime(str(raw).strip(), fmt).date()
        except Exception:
            continue
    return None


def detect_us_closed(data, today_tw):
    """
    美債昨晚有沒有休市。只看美國債市假日表——資料源晚更新不等於休市
    (2026/12/5 把正常交易的 12/4 誤判成休市)。
    回傳 (is_closed, expected_date, actual_date):
      expected = 昨晚原本該開盤的平日;actual = 數據實際對應的交易日
    """
    expected = _last_us_trading_day(today_tw)
    if not _us_bond_holiday(expected):
        return False, expected, None
    actual = data.get("ANCHOR_DATE") or _parse_curve_date(data.get("CURVE_SOURCE")) \
        or _expected_us_session(today_tw)
    return True, expected, actual


def build_bond_snapshot(data):
    tw_tz = pytz.timezone("Asia/Taipei")
    today = datetime.now(tw_tz)
    weekday_map = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]

    lines = []
    lines.append(f"【{today.strftime('%Y年%m月%d日')}({weekday_map[today.weekday()]})債券市場日報】")
    lines.append("")
    lines.append("__INTRO__")
    lines.append("")
    closed, exp_d, act_d = detect_us_closed(data, today)
    if closed and act_d:
        wdm = ["一", "二", "三", "四", "五", "六", "日"]
        # 2026/12/28(週一)寫成「美債昨日(12/25)休市」——隔了週末就不是昨日
        _ago = (today.date() - exp_d).days
        if _ago == 1:
            _when = "昨日"
        else:
            _same = today.date().isocalendar()[1] == exp_d.isocalendar()[1]
            _when = ("" if _same else "上") + f"週{wdm[exp_d.weekday()]}"
        lines.append(f"⚠️ 美債{_when}（{exp_d:%m/%d}）休市，"
                     f"以下為 {act_d:%m/%d}（週{wdm[act_d.weekday()]}）收盤數據，變動為該日對前一交易日。")
        lines.append("")
    src = data.get("CURVE_SOURCE")
    star = "" if src else "*"          # 資料源統一時不需要星號註記
    lines.append("一、美債殖利率曲線")
    lines.append(_yield_line("3個月期", data.get("US3M")))
    lines.append(_yield_line(f"2年期{star}", data.get("US2Y")))
    lines.append(_yield_line("5年期", data.get("US5Y")))
    lines.append(_yield_line("10年期", data.get("US10Y")))
    lines.append(_yield_line(f"20年期{star}", data.get("US20Y")))
    lines.append(_yield_line("30年期", data.get("US30Y")))

    # 利差計算:直接用上方顯示的同一組數字,確保與表格一致
    d2, d10, d20, d30 = (data.get("US2Y"), data.get("US10Y"),
                         data.get("US20Y"), data.get("US30Y"))
    if src:
        # 資料源統一(財政部官方曲線,所有天期同一交易日)
        if d2 and d10:
            lines.append(f"2年/10年利差:{(d10['price'] - d2['price']) * 100:+.0f}bp")
        if d20 and d30:
            sp = (d30["price"] - d20["price"]) * 100
            shape = "正斜率" if sp > 0 else "倒掛(20Y高於30Y)"
            lines.append(f"20年/30年利差:{sp:+.0f}bp({shape})")
        if src["name"] == "市場收盤":
            lines.append(f"(全部天期同為 {src['date']} 美東市場收盤報價)")
        else:
            lines.append(f"(全部天期同為{src['name']} {src['date']} 收盤)")
    else:
        # 備援模式:2Y/20Y 走 FRED(較慢一日),僅在日期相同時才計算利差
        f10, f30 = data.get("FRED10Y"), data.get("FRED30Y")
        spread_date = ""
        if d2 and f10 and d2.get("date") == f10.get("date"):
            lines.append(f"2年/10年利差:{(f10['price'] - d2['price']) * 100:+.0f}bp")
            spread_date = d2.get("date", "")
        if d20 and f30 and d20.get("date") == f30.get("date"):
            sp = (f30["price"] - d20["price"]) * 100
            shape = "正斜率" if sp > 0 else "倒掛(20Y高於30Y)"
            lines.append(f"20年/30年利差:{sp:+.0f}bp({shape})")
            spread_date = d20.get("date", spread_date)
        note = "(*2年期與20年期為FRED資料,更新較慢一日"
        if spread_date:
            note += f";利差以FRED {spread_date} 同日收盤計算"
        lines.append(note + ")")

    lines.append("")
    lines.append("二、日債與匯率")
    _j = data.get("JGB10Y")
    _jl = _yield_line("日本10年期公債", _j)
    if _j and _j.get("date"):
        _jl += f"（{_j['date']:%m/%d}"
        _src = _j.get("source") or ""
        if _src == "行情軟體":
            pass                      # 手動輸入值:與行情軟體一致,不另標註
        elif _src == "Investing":
            _jl += "·Investing"
        elif _src == "財務省基準":
            _jl += "·財務省基準"          # 與市場收盤約差2~4bp
        elif _src == "TradingEconomics":
            _jl += "·TE"
        if _j.get("stale"):
            _jl += "·最新可得" if _j.get("stale_reason") == "jp_holiday" else "·資料未更新"
        _jl += "）"
    lines.append(_jl)
    # 日本休市就講清楚,不要讓「日期沒動」看起來像程式壞掉
    if _j and _j.get("jp_holiday"):
        lines.append(f"　（日本 {_j['jp_holiday']} 休市，JGB 無新報價；"
                     f"財務省基準利回り為次一營業日才公布，故最新為 {_j['date']:%m/%d}）")
    _jm = jgb_month_line(data.get("JGB10Y_MONTH") or [])
    if _jm:
        lines.append(_jm)
    d_jpy = data.get("USDJPY")
    if d_jpy:
        arrow = updown_mark(d_jpy["change"])
        lines.append(f"美元兌日圓:{d_jpy['price']:.2f} {arrow}{abs(d_jpy['change']):.2f}")
    else:
        lines.append("美元兌日圓:數據抓取失敗")
    d_twd = data.get("USDTWD")
    if d_twd:
        arrow = updown_mark(d_twd["change"])
        lines.append(f"美元兌新台幣:{d_twd['price']:.3f} {arrow}{abs(d_twd['change']):.3f}")

    lines.append("")
    lines.append("三、債券ETF與信用市場")
    lines.append(_etf_line("TLT 長天期美債", data.get("TLT")))
    lines.append(_etf_line("LQD 投資等級債", data.get("LQD")))
    lines.append(_etf_line("HYG 非投資等級債", data.get("HYG")))

    # 信用利差:同仁每天在看的東西,以前只在 AI 的搜尋結果裡,現在固定進數據區
    _oas = data.get("CREDIT_OAS")
    if _oas:
        lines.append("")
        lines.append("〔信用利差·OAS〕")
        _oas_dates = set()
        for _k in ("IG", "HY"):
            _s = _oas.get(_k)
            if not _s:
                continue
            _c = _s["chg_bp"]
            if _c > 0:
                _mv = f"🔺擴大{_c}bp"
            elif _c < 0:
                _mv = f"▼收斂{abs(_c)}bp"
            else:
                _mv = "持平"
            lines.append(f"{_k} {_s['label']} {_s['bp']}bp {_mv}")
            if _s.get("date"):
                _oas_dates.add(_s["date"])
        _anchor_d = data.get("ANCHOR_DATE")
        if _oas_dates:
            _od = max(_oas_dates)
            if _anchor_d and _od != _anchor_d:
                lines.append(f"　（FRED {_od:%m/%d} 收盤，比美債基準日 {_anchor_d:%m/%d} 慢，"
                             "不可寫成「昨晚利差如何」，只能當作最近的利差水位）")
            else:
                lines.append(f"　（FRED {_od:%m/%d} 收盤）")

    _w, _b = data.get("WTI"), data.get("BRENT")
    if _w or _b:
        lines.append("")
        lines.append("〔原油·通膨預期觀察〕")
        if _w:
            lines.append(_etf_line("WTI 原油", _w))
        if _b:
            lines.append(_etf_line("Brent 原油", _b))
        # 日期對不上基準日就直說,不要讓 AI 拿去寫成「昨天油價大跌」
        _anchor = data.get("ANCHOR_DATE")
        _off = [f"{lbl} {d['date']:%m/%d}" for lbl, d in (("WTI", _w), ("Brent", _b))
                if d and not d.get("aligned")]
        if _off:
            lines.append(f"　（⚠️ {'、'.join(_off)} 與基準日 {_anchor:%m/%d} 不同，"
                         "為該商品最後可得結算價，請勿與美債當日變動連動解讀）")
        # 價差防呆:WTI 與 Brent 正常價差約 3~6 美元,拉開太多幾乎必是資料錯位
        if _w and _b:
            _sp = _b["price"] - _w["price"]
            if not (-2 <= _sp <= 12):
                lines.append(f"　（⚠️ Brent−WTI 價差 {_sp:+.2f} 美元偏離常態，數據可能有誤，請人工複核）")
            # 2026/11/25 的教訓:價差 6.81 美元在正常範圍內,但 Brent 寫成 -0.97%、
            # WTI 卻是 +1.90%——同一天這兩個油種不可能背道而馳。
            # 絕對價差過不了這種錯,所以改加驗「漲跌幅」是否同向、幅度是否接近。
            _pw, _pb = _w.get("pct"), _b.get("pct")
            if _pw is not None and _pb is not None:
                _div = abs(_pb - _pw)
                if _div > 1.5 and _pw * _pb > 0:
                    # 同方向只是幅度不同(常見於合約換月):方向可用,個別百分比不要引用
                    lines.append(
                        f"　（⚠️ WTI 與 Brent 同向{'下跌' if _pw < 0 else '上漲'}但幅度相差 {_div:.2f} 個百分點，"
                        f"可以寫「油價大{'跌' if _pw < 0 else '漲'}」的方向，但不可引用個別漲跌百分比）")
                elif _div > 1.5:
                    lines.append(
                        f"　（⚠️ WTI {_pw:+.2f}% 與 Brent {_pb:+.2f}% 方向相反，"
                        "同一交易日兩個油種不應如此,其中一筆幾乎確定有誤——"
                        "本段油價一律不可引用，也不可拿來解釋殖利率變動）")

    return "\n".join(lines)


# ==============================
# 四、Claude 評論 + 每日輪替專題
# ==============================

def get_weekday_topic() -> str:
    """星期幾決定專題主題,一週輪一圈"""
    tw_tz = pytz.timezone("Asia/Taipei")
    weekday = datetime.now(tw_tz).weekday()
    topics = {
        0: "本週債市展望:本週有哪些重要經濟數據、央行事件、國債標售,對殖利率可能有什麼影響",
        1: "美債專題:美債供需、財政部發債、Fed 縮表或官員談話等結構性議題",
        2: "通膨專題:最新 CPI/PCE/薪資數據與通膨預期,對利率路徑的意義",
        3: "投資等級公司債專題:投資等級(IG)利差變化、指標性大型企業新發行與需求狀況、重要評等動態;我們的客戶持有的是投資等級債,非投資等級(高收益)市場只在影響IG時順帶一提即可",
        4: "各國央行貨幣政策專題:本週 Fed、ECB、日銀、英國央行等主要央行的決策、官員談話與市場定價變化,挑當週最有戲的央行來談",
        5: "本週債市回顧:這一週殖利率與債市發生了什麼,一段話總結",
        6: "本週債市回顧:這一週殖利率與債市發生了什麼,一段話總結",
    }
    return topics[weekday]


def _extract_action_from_report(report_text: str) -> str:
    """從存檔的成品日報抓出【今日操作思維】那段(到下一個段落或結尾為止)"""
    t = report_text or ""
    i = t.find("🧭 今日操作思維")
    if i < 0:
        return ""
    body = t[i + len("🧭 今日操作思維"):]
    j = body.find("🔄 另一種看法")
    if j >= 0:
        body = body[:j]
    return body.strip()


def get_recent_actions(days: int = 5) -> list:
    """
    從 bond_daily_report_cache 抓前幾天(不含今天)的【今日操作思維】,
    同一天若跑過多次(手動 /bonddaily)只取當天最後一份。
    讀不到資料庫就回空清單,不影響日報產生。
    """
    if not DATABASE_URL:
        return []
    try:
        from sqlalchemy import create_engine, text
        db_url = DATABASE_URL
        if db_url.startswith("postgres://"):
            db_url = db_url.replace("postgres://", "postgresql+psycopg://", 1)
        elif db_url.startswith("postgresql://"):
            db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)
        engine = create_engine(db_url, pool_pre_ping=True, pool_size=1, max_overflow=0)
        with engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT DISTINCT ON ((created_at AT TIME ZONE 'Asia/Taipei')::date)
                       (created_at AT TIME ZONE 'Asia/Taipei')::date AS d, report_text
                FROM bond_daily_report_cache
                WHERE (created_at AT TIME ZONE 'Asia/Taipei')::date
                      < (NOW() AT TIME ZONE 'Asia/Taipei')::date
                ORDER BY (created_at AT TIME ZONE 'Asia/Taipei')::date DESC, created_at DESC
                LIMIT :n
            """), {"n": days}).fetchall()
        engine.dispose()
        out = []
        for d, rep in rows:
            a = _extract_action_from_report(rep)
            if a:
                out.append((d.strftime("%m/%d"), a))
        return out
    except Exception as e:
        print(f"[BondDaily] 讀取前幾天操作思維失敗(略過): {e}")
        return []


def _looks_truncated(text: str) -> bool:
    """
    收尾沒有句點/驚嘆號/問號,又不是短句,就當作寫到一半被砍。
    (2026/9/23 那份結尾是「Warsh在9月16日記者會上提」,正是這種情況)
    """
    t = (text or "").rstrip()
    if not t:
        return True
    if t[-1] in "。！？!?」）)…":
        return False          # 有正常收尾就算短也不算截斷
    return True


# ── 每日主推新券(2026/11/30 阿堡指定) ─────────────────────────────
# 【今日操作思維】第一段每天輪流主推一檔,依「工作日」順序輪替。
# 條件全部抄自總行 DM,AI 只能用這裡寫的數字,不可自己補。
# 換新券時:改這份清單即可;清單清空就回到舊的寫法(不提具體商品)。
FEATURED_BONDS = [
    {
        "name": "德意志銀行 10年 步步升美元債",
        "isin": "XS3556701129",
        "short": "德意志10年步步升",
        "terms": (
            "結構:票息步階調升(Step-Up),Y1~Y2 5.25%、Y3~Y4 5.45%、Y5~Y10 5.65%;"
            "每季配息;2036/11/23到期;自2028/11/23起發行機構可依面額100提前買回;"
            "受償順位 Senior Preferred(非TLAC資本,非專業投資人也可申購);"
            "發行人評等 Moody's A1 / S&P A / Fitch A+;"
            "最小申購 10,000 美元、累加 5,000 美元"
        ),
        "angle": "想要季配、能放10年的客戶;票息照約定逐年往上",
        "risk": ("步階票息是發行時就約定好的,不會跟著市場利率變動;"
                 "若之後利率下降,發行機構可能在2028/11/23之後提前買回,"
                 "收益要用前兩年5.25%票息試算,並先想好款項收回後怎麼配置"),
    },
    {
        "name": "高盛 10年 浮動利率美元債(無提前買回)",
        "isin": "XS3033852404",
        "short": "高盛10年浮動",
        "terms": (
            "結構:浮動利率,票息=一年期USD SOFR交換利率+0.8%,每季重設、每季配息;"
            "本期(2026/10/6~2027/1/5)年化票息5.272%,下一期利率於2027/1/4決定;"
            "無提前買回,2036/04/06到期;發行機構 高盛金融國際,由高盛集團保證;"
            "受償順位 非TLAC優先無擔保;保證人評等 Moody's A2 / S&P BBB+ / Fitch A;"
            "最小申購 5,000 美元、累加 5,000 美元"
        ),
        "angle": "擔心升息、不想賭利率方向的客戶;票息跟著利率每季調整,價格波動相對小",
        "risk": ("利率下降時票息也會跟著調降,不是保證收益;"
                 "價格仍受信用利差、流動性與市場情緒影響"),
    },
    {
        "name": "法國興業銀行 15年 步階式遞增美元債",
        "isin": "XS3534185726",
        "short": "法興15年步階",
        "terms": (
            "結構:票息步階調升,Y1 5.70%、Y2 5.80%、Y3 5.90%、第4年起 6.00%;"
            "每月配息;2041/11/16到期;前3年不可提前買回,"
            "自2029/11/16起發行機構可在每月配息日依面額100提前買回;"
            "受償順位 非TLAC優先無擔保;發行人評等 Moody's A1 / S&P A / Fitch A-,"
            "法國第三大銀行、全球系統重要銀行之一;最小申購 5,000 美元、累加 5,000 美元"
        ),
        "angle": "重視每月美元現金流、能承受較長天期價格波動的客戶",
        "risk": ("15年期價格對利率較敏感,提前賣出可能有價差;"
                 "步階票息是約定好的、不跟市場利率連動;"
                 "若利率下降,發行機構可能在2029/11/16之後提前買回,現金流要按前三年票息試算"),
    },
    {
        "name": "高盛 10年 固定利率5.40%美元債",
        "isin": "XS2482671356",
        "short": "高盛固定5.40%",
        "terms": (
            "結構:固定票息5.40%,每季配息(每1萬美元面額每季135美元);2036/11/17到期;"
            "首次提前買回日2028/11/17,其後每年11/17可買回,"
            "所以前兩年保證領取共10.8%的票息;由高盛集團(母公司)擔保;"
            "評等 Moody's A2 / S&P BBB+ / Fitch A(債券惠譽預估A);"
            "最小申購 1,000 美元、累加 1,000 美元"
        ),
        "angle": "想要票息簡單好說明、固定領息的客戶;申購門檻低",
        "risk": ("固定票息不會隨升息調高,利率上升時價格會下跌;"
                 "若利率下降,發行機構可能在2028/11/17或之後每年11/17提前買回,"
                 "要先想好款項收回後怎麼配置"),
    },
    # 2026/12/24 平安夜上架,阿堡 12/28 加入推介
    {
        "name": "Meta平台 20年 固定利率7.35%美元債(Meta 15)",
        "isin": "US30303MAQ50",
        "short": "Meta 15(7.35%)",
        "terms": (
            "結構:固定票息7.35%;2046/11/15到期;債券代碼 WMBB26120018;"
            "發行機構 Meta Platforms(Facebook、Instagram 母公司);受償順位 優先無擔保(Senior Unsecured);"
            "評等 S&P AA- / Moody's Aa3 / Fitch 無;商品風險等級 P1;最低申購面額 2,000 美元"
        ),
        "angle": "想要7%以上票息、又重視信用品質(AA級科技龍頭)的客戶;不用靠槓桿就能有7%以上票息",
        "risk": ("20年期價格對利率很敏感,利率上升時價格會下跌,提前賣出可能有價差;"
                 "票息不等於實際報酬率,實際殖利率要看買進價格,以當日報價為準"),
    },
    {
        "name": "Meta平台 30年 固定利率7.50%美元債(Meta 16)",
        "isin": "US30303MAR34",
        "short": "Meta 16(7.50%)",
        "terms": (
            "結構:固定票息7.50%;2056/11/15到期;債券代碼 WMBB26120019;"
            "發行機構 Meta Platforms(Facebook、Instagram 母公司);受償順位 優先無擔保(Senior Unsecured);"
            "評等 S&P AA- / Moody's Aa3 / Fitch 無;商品風險等級 P2;最低申購面額 2,000 美元"
        ),
        "angle": "能長期持有、想把高票息鎖住30年的客戶;AA級信評,票息7.5%",
        "risk": ("30年期是長天期債,利率每變動1個百分點,價格波動可能超過10%;"
                 "商品風險等級P2,要確認客戶屬性適合;"
                 "票息不等於實際報酬率,實際殖利率要看買進價格,以當日報價為準"),
    },
]
FEATURED_ANCHOR = datetime(2026, 12, 1).date()   # 這天主推清單第一檔


def get_featured_bond(today=None):
    """依日報發送日(週一~週六)輪流挑一檔主推,每份日報都不同;清單空的就回 None。"""
    if not FEATURED_BONDS:
        return None
    from datetime import timedelta
    if today is None:
        today = datetime.now(pytz.timezone("Asia/Taipei")).date()
    step = 1 if today >= FEATURED_ANCHOR else -1
    n, d = 0, FEATURED_ANCHOR
    while d != today:
        d += timedelta(days=step)
        if d.weekday() < 6:          # 日報週一~週六都發,週六也要換一檔
            n += step
    return FEATURED_BONDS[n % len(FEATURED_BONDS)]


def _featured_action_spec(b: dict) -> str:
    """【今日操作思維】改成:第1段主推一檔新券、第2段一個10~20年的市場策略。"""
    return (
        "4.【今日操作思維】這段是『策略』,不是市場評論。固定寫 2 段,合計上限350字。\n"
        "   ★格式:段與段之間空一行,每段開頭加 ✅,格式為「✅小標：內容」"
        "(✅後面不空格,小標後用全形冒號)。\n"
        "   ★小標必須是『今天的主張』,6~14字,有立場、只看小標就知道結論;"
        "嚴禁用「今日重點」「今日主推」「天期與類型」「今天可以做」「市場觀察」「操作建議」"
        "「客戶溝通」這類分類名當小標。\n"
        "   ★第1段=今日主推新券。今天輪到的是下面這一檔,只能使用這裡寫的條件,"
        "不可自己補任何數字(價格、殖利率、評等、日期一律以此為準,這裡沒有的就不要寫):\n"
        f"     名稱:{b['name']}(ISIN {b['isin']})\n"
        f"     條件:{b['terms']}\n"
        f"     適合的客戶:{b['angle']}\n"
        f"     必講風險:{b['risk']}\n"
        "     小標直接用券的簡稱「" + b.get("short", b["name"]) + "」(例:✅" + b.get("short", b["name"]) + "：…),"
        "冒號後第一句就講今天的市況(殖利率變動、升息定價、本週事件擇一),"
        "不要寫「今天談的切入點是」「邏輯反而清楚」這類繞口的開場。\n"
        "     寫法:市況一兩句→名稱與1~2個最關鍵的條件(票息/到期或買回日)→適合哪一類客戶→"
        "最後用一句自然的話帶出必講風險,不可省略。不要把條件全部抄一遍,詳細條件看附件就好;"
        "不要自己換算『每1萬美元配多少』,也不要寫最低申購金額;"
        "不要用括號把條件整串列出來,也不要寫「…的邏輯在於」這種句型,直接講重點。"
        "如果前幾天已經主推過同一檔,今天要換一個市況切入點,不要重複前幾天的說法。\n"
        "   ★第2段=今天的市場投資策略(不是產品介紹,不要再提第1段那檔),120字以內:"
        "根據今天的市況,給一個有立場的配置方向,天期必須是10年左右或10~20年"
        "(例如10~15年期金融債、10~20年期投資等級公用事業或電信債、分批拉長存續期間),"
        "理專實際上不賣短天期,所以嚴禁建議短天期、2~5年期或貨幣型的做法。"
        "要寫出『偏好哪一類、為什麼是今天』,再加一個具體動作(哪一類客戶+做什麼,例如分2~3批進場),"
        "並帶出一個可能反向的條件(例如「非農若明顯偏強,可以等殖利率再高一點再加碼」)。"
        "情境最多一個,不要寫一連串「若…則…;若…則…」,讀起來會很繞。"
        "語氣保留餘地(用「目前偏好」「可以考慮」),不可提具體債券名稱或代碼。\n"
        "   ★嚴禁輸出佔位字或提示詞原文(「具體動作」「哪一類客戶」「待補」「(內容)」「xx」「○○」),"
        "每一段都要是寫完的完整句子。\n"
    )


def generate_bond_commentary(snapshot_text: str) -> str:
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    tw_tz = pytz.timezone("Asia/Taipei")
    today_str = datetime.now(tw_tz).strftime("%Y年%m月%d日")
    topic = get_weekday_topic()
    focus, focus_risk = get_daily_focus_full()
    if focus:
        print(f"[BondDaily] 當期主打方向: {focus}｜必講風險: {focus_risk or '(未設定)'}")
    featured = get_featured_bond()
    if featured:
        print(f"[BondDaily] 今日主推新券: {featured['name']}")
    recent_actions = get_recent_actions(5)
    print(f"[BondDaily] 取得前 {len(recent_actions)} 天操作思維")
    if recent_actions:
        recent_block = (
            "【前幾天已經寫過的『今日操作思維』——今天嚴禁重複】\n"
            + "\n\n".join(f"〔{d}〕\n{a}" for d, a in recent_actions)
            + "\n\n以上是前幾天的內容。今天的【今日操作思維】必須和它們明顯不同:"
            "不可重複同樣的觀點或結論(例如又寫一次『殖利率在高位、進場收益率有吸引力』)、"
            "不可沿用同樣的句型或開頭、不可換句話說把同一件事再講一次。"
            "若當期主打方向的連結句前幾天已經用過某個角度,今天換另一個角度。"
            "動筆前先在心裡想:這段話放在前幾天的任何一份裡也說得通嗎?說得通就換角度。"
            "這個比對只在心裡做,絕對不要把比對過程、草稿或「前幾天寫了…今天改寫…」寫進輸出。\n"
        )
    else:
        recent_block = ""

    prompt = (
        "你是銀行固定收益科的債券晨報編輯,讀者是分行的理財同仁,"
        "他們服務的高資產客戶持有海外債券(以投資等級債為主)、債券基金與結構型商品。\n\n"
        f"今天台北時間是 {today_str}。以下是最新一個美國交易日收盤的債券市場數據:\n\n"
        f"{snapshot_text}\n\n"
        + ("【極重要-休市】上方數據標示美債昨日休市(美國假日)。昨晚『沒有交易』,"
           "所以不可以寫『昨晚殖利率走升/回落』『假期後首個交易日』這類描述,"
           "也不要把數據的變動說成昨晚發生的事。前言與殖利率解讀請改寫成:"
           "說明昨日休市、上一交易日的收盤水位、以及今晚開盤市場將面對的事件(數據/會議)。\n\n"
           if "⚠️ 美債" in snapshot_text and "休市" in snapshot_text else "") +
        "【極重要-油價】上方數據區已提供 WTI 與 Brent 的『昨晚收盤價與漲跌幅』(與美債同一交易日)。\n"
        "  (1) 文中出現的油價漲跌幅,必須與數據區一致。嚴禁寫出與數據區不同的百分比——"
        "例如數據區顯示 Brent -1.58%,就不可以寫『跌逾3%』。若兩者矛盾,一律以數據區為準。\n"
        "  (2) 新聞常報導的是『前一個交易日』或『盤中最大跌幅』,那是不同時點的數字,"
        "不可直接搬來當作昨晚的變動。若確實要提到前一日或盤中的波動,"
        "必須明確標註日期或寫明『盤中』『前一交易日』,不可與昨晚收盤混為一談。\n"
        "  (3) 寫完後自我檢查:文中每一個油價數字,是否都能在數據區找到對應?"
        "找不到就刪掉或改寫。\n"
        "  (4) 若數據區的原油欄位帶有 ⚠️ 標記(日期與基準日不同、或價差偏離常態),"
        "代表該筆油價與美債不是同一個交易日、或資料可能有誤:"
        "此時不可把油價寫成昨晚殖利率變動的原因,也不要引用其漲跌幅,"
        "僅能中性敘述『原油資料待確認』或整段略過油價。\n\n"
        "【極重要-利差方向】上方數據中的『2年/10年利差』與『20年/30年利差』已由系統計算完成,"
        "括號內若標示『正斜率』代表 30年殖利率高於 20年(曲線扭曲已修復);"
        "若標示『倒掛(20Y高於30Y)』代表 20年高於 30年(扭曲尚未修復)。"
        "你在文字中描述這兩組利差時,必須完全依照上方括號內的標示,"
        "嚴禁自行推算或寫出與其相反的方向,也不要重新計算數值。\n\n"
        + _session_date_rule(datetime.now(tw_tz)) + _jgb_rule(snapshot_text) +
        f"請上網搜尋 {today_str} 前後最新的債券與利率相關新聞。\n"
        "【搜尋重點順序】\n"
        "1. 最優先:昨晚(美股交易時段)殖利率變動的『直接觸發事件』。務必逐一確認下列各類,不要只找到一個就停:\n"
        "   (a) 財政部操作:回購(buyback)的實際規模/結果、標售(auction)得標利率與投標倍數、再融資計畫變動\n"
        "   (b) 當日公布的經濟數據(CPI/PPI/就業/PCE 等)實際值 vs 預期\n"
        "   (c) Fed 官員談話、FOMC 相關消息\n"
        "   (d) 油價與地緣政治\n"
        "   (e) 大型公司債發行、外國央行動向\n"
        "   (f) 重大股市或產業事件(例如大型財報、科技股重挫、單一產業信用事件)——"
        "股債常常連動,股市大跌引發的避險買盤是最常見的殖利率下行原因之一,不要只看債市自己的新聞\n"
        "   【重要】若某個題材(例如財政部回購)『當天有新進展』——公布了具體金額、操作結果、"
        "或市場反應與預期不同(如加碼但不如預期而引發賣壓)——那就是當日觸發事件,必須寫出來,"
        "不可因為前幾天提過這個題材就略過。被禁止的只有『沒有新進展的舊結論』。\n"
        "   【重要】當殖利率變動方向與某項利多/利空直覺相反時(例如財政部加碼買債、長端殖利率卻上升),"
        "要特別說明這個背離,通常正是當天最值得講的重點。\n"
        "2. 其次:結構性與政策面因素(財政赤字、回購操作、供需、通膨趨勢),作為背景補充。\n"
        "3. 也留意:各國央行動向。\n"
        "【必查三項·一定要有數字】下面三項是我們每天在看的東西,不是「也留意」而已。"
        "每天都要去查,查到就必須把數字寫進報告(可以放在【殖利率動向解讀】或【今日專題】"
        "或【今日操作思維】,看哪裡自然);真的查不到,就在該處明確寫「今日無標售」"
        "或「今日未取得利差報價」,不可以安靜地略過,也不可以用模糊的形容詞代替數字。\n"
        "   (甲) 降息/升息機率:下一次 FOMC 會議的市場定價,要寫出百分比,"
        "來源名稱自然帶進句子裡,例如「FedWatch 顯示1月升息機率約80%」;"
        "不要用括號註明網站、網址或資料日期(例如「(來源:xxx.com,12/13數據)」一律不寫)。"
        "若與前一日相比有明顯變化(10個百分點以上),那本身就是當天的重要新聞。\n"
        "   (乙) 公債標售:當天若有標售,要寫出天期、規模、得標利率、投標倍數(bid-to-cover)、"
        "間接投標比重(indirect,代表外國央行與海外法人的需求)、以及 tail(得標利率與發行前交易利率的差)。"
        "投標倍數低於近六次平均、或間接投標比重明顯偏低,是長率上行的直接理由,必須寫出來。\n"
        "   (丙) 新發行:當天投資等級公司債的發行檔數與總規模,以及新券的發行利差"
        "(相對同天期公債,bp)。供給放量會壓到次級市場的價格,這是同仁最直接感受到的事。\n"
        "   【注意】信用利差(IG/HY 的 OAS)已經由系統放進上方數據區了,不用再上網找水準數字;"
        "你要補的是數據區沒有的東西:這個水準在歷史上算高還是低、最近是擴大還是收斂的趨勢、"
        "是什麼原因造成的。\n\n"
        "請完成以下段落:\n"
        "1.【前言】1句,40字以內,只講昨晚最重要的一個主因,不要用「加上…」「反而…」再串第二件事。"
        "例:「昨晚美債殖利率全線下行，10年期收4.89%，主要來自油價大跌壓低通膨預期。」\n"
        "2.【殖利率動向解讀】★版型硬性規定,務必照抄這個骨架:\n"
        "   直接從第一個 📝 開始,不要寫「昨晚有兩件事推動殖利率走低」這種開場總述。\n"
        "   每一件事各自獨立成一段,一段只講一件事,不要把兩件事寫在同一段。\n"
        "   每段格式固定為 ——\n"
        "     📝 事件短標(12字以內)：具體內容(40~80字,要有數字、機構名或人名,"
        "並在這段裡順帶交代受影響的天期怎麼動,例如「10年期收4.89%,為近兩週低點」)\n"
        "   事件最多3個、最少1個;沒有第3件就只寫2段,不要硬湊。\n"
        "   不要在最後另外加一段『各天期怎麼反應』的總結,天期的反應寫進各事件段裡就好。\n"
        "   【常見錯誤】不要先用一段話把三件事講完、再用另一段話把三件事的細節重講一次——"
        "那樣讀者要來回對照。一件事就從頭到尾講完,再講下一件。\n"
        "   整段(含所有小段)合計不超過350字。\n"
        "   內容要求:第一件事必須是『昨晚殖利率變動最直接的觸發事件』"
        "(引用具體新聞與數字,例如油價跌幅、數據結果、官員談話內容);若確實找不到明確觸發事件,"
        "就誠實說明市場在等待什麼,不要拿結構性題材硬湊。說明美債各天期為什麼這樣動,"
        "務必區分短天期(反映Fed政策預期)與長天期(反映通膨與期限溢酬)的不同邏輯,"
        "不可把單一天期的變化泛化成整條曲線。"
        "關於20年/30年利差:只有在『當日利差方向發生翻轉』(由倒掛轉正斜率或反之)、"
        "或『單日變動達3bp以上』時才需要提及並說明意義;"
        "若只是延續前一日的既有狀態(例如已維持正斜率多日),一律不要提,"
        "更不要重複「曲線扭曲已修復、長端結構趨於正常」這類每天都成立的敘述——"
        "日報只寫當天的新資訊,不寫已成為背景的舊結論。"
        "【極重要】描述漲跌與比較時,必須逐項核對上方表格的實際數字與箭頭(🔺=升、▼=降),"
        "先確認方向再下筆;與其寫「長端比短端如何」這種容易寫反的比較句,"
        "寧可直接引用數字,例如「10年升6bp、2年降5bp」。寫錯方向是嚴重錯誤。\n"
        f"3.【今日專題】用80-120字寫一則小專題,今天的主題是:{topic}。"
        "只挑1個最重要的事件講,寧短勿長。\n"
        "   【嚴禁複述數據區】上方數據區已經列出的數字——各天期殖利率與bp變動、"
        "TLT/LQD/HYG 的漲跌幅、油價漲跌幅、IG/HY 的利差水準與bp變動——"
        "一律不要在專題裡原封不動再講一次。"
        "專題要提供數據區沒有的新資訊(例如發行量與發行利差、標售結果、政策進度、供需結構、"
        "或『這個利差水準放在過去一年算高還是低、最近是擴大還是收斂的趨勢、為什麼』),"
        "否則整段沒有存在價值。\n"
        + (_featured_action_spec(featured) if featured else (
        "4.【今日操作思維】這段是『策略』,不是市場評論。上限250字。\n"
        "   ★格式:寫 2~3 段(自己判斷今天有幾件事值得講,只有一個重點就寫2段,不要硬湊),"
        "段與段之間空一行,每段開頭加 ✅,格式為「✅小標：內容」"
        "(✅後面不空格,小標後用全形冒號)。\n"
        "   ★小標必須是『今天的主張』,不是分類名稱——這一點是整份日報最重要的要求。\n"
        "   小標要寫成一句有立場、看得出今天跟昨天不一樣的話,字數6~14字,"
        "讓人只看小標就知道今天的結論是什麼。\n"
        "   好的小標(是主張,別人可以不同意):\n"
        "     ✅短率這一段已經升到位了\n"
        "     ✅這週先不要急著拉長\n"
        "     ✅標售冷場才是真正的警訊\n"
        "     ✅利差擴大擴到該留意了\n"
        "     ✅帳面變動是利率造成的,不是信用\n"
        "     ✅想進場的客戶今天別一次到位\n"
        "   不合格的小標(是分類名,每天都能套):\n"
        "     ✅今日重點　✅天期與類型　✅今天可以做　✅市場觀察　✅操作方向　✅客戶溝通\n"
        "   【嚴禁】直接拿「今日重點」「天期與類型」「今天可以做」「市場觀察」「操作建議」"
        "「客戶溝通」這類分類名當小標。這些是過去的欄位標籤,不是論點,"
        "每天長一樣就是日報最被嫌棄的地方。\n"
        "   ★內容必須涵蓋下面三件事,但『不必各自一段』,"
        "可以兩件寫在同一段、也可以依今天的重要性決定先後順序:\n"
        "     (i) 一個『今天才有』的具體數字或事件,來自上面【殖利率動向解讀】或數據區今天的變動;\n"
        "     (ii) 天期(短/中/長天期)與債券類型(投資等級各產業、主權、金融等)的『偏好方向』加一句理由,"
        "例如「長率回到相對高點,目前偏好10~15年期金融債,分批進場」;理專實際在賣的是10~20年的債,天期建議一律落在10~20年,不要建議短天期或2~5年期;"
        "要有立場、不可只描述不表態,但語氣保留餘地"
        "(用「目前偏好」「可以考慮」「先保留彈性」),並帶出可能反向的條件"
        "(例如「CPI若降溫再考慮拉長」);\n"
        "     (iii) 1~2個具體動作,寫清楚『哪一類客戶』+『做什麼』,例如"
        "「手上有短期資金到期的客戶,可以主動聯絡談2~3年期的配置」"
        "「持有長天期債、帳面變動較大的客戶,先打電話說明利率變動原因」"
        "「想拉長存續期間的客戶,建議分2~3批進場,不要一次到位」;"
        "動作必須跟今天的市況直接相關,不可寫「盤點客戶配置」「持續關注」「專業陪伴」"
        "這種每天都成立的空話。\n"
        "   ★切入角度每天輪替:今天從哪裡切入,要跟前幾天不同。可用的切角例如——"
        "從標售或供給切入、從信用利差切入、從降息機率的變化切入、"
        "從客戶的帳面損益感受切入、從資金到期後要放哪裡切入、從股債連動切入。"
        "前幾天用過的切角,今天換一個。\n"
        "   ★嚴禁輸出『表格骨架』:不可以寫出「具體動作」「哪一類客戶」「待補」「(內容)」"
        "「xx」「○○」這類佔位字或提示詞原文,也不可以只寫小標而內容留白。"
        "每一段都要是寫完的完整句子。\n"
        "  【嚴禁】只寫市場觀察而沒有方向或動作、把本週回顧或專題內容再寫一次、"
        "引用OAS/發行量等長篇數據分析——那些屬於其他段落,這段只寫『所以我們怎麼做』。\n"
        )) +
        "  語氣要求:口語、短句、像晨會上主管跟同事交代今天的重點,不要教科書腔。"
        "不要用問句、不要代替客戶提問(「客戶可能會問」「如果客戶問」一律不寫)。"
        "不要使用「厚實」這類翻譯腔;不要浮誇、不要驚嘆號。\n"
        "  【必須和前幾天不同】每天都成立的敘述(殖利率處於相對高位、票息有吸引力、進場收益率少見)"
        "不能當作任何一格的主要內容;只有當天殖利率真的創下新高或新低時,才可以提水準本身。\n"
        + recent_block +
        "  【合規界線】這是給內部同事的配置方向參考:可以有偏好方向,但禁止「正是時機」「一定」「必然」"
        "「趨勢已確立」「穩賺」「保本」這類斷言或報酬保證;"
        + ("除了第1段的今日主推新券(只能用系統提供的條件)以外,不可提其他具體債券名稱、代碼、票息數字或價格;" if featured else "不可提具體債券名稱、代碼、票息數字或價格;") +
        ""
        "不可用「推薦」「搶進」「最佳時機」等勸誘字眼;不可說客戶可以隨時贖回或賣出;不可拿殖利率跟定存利率比較。\n"
        + ("【當期主打方向】總行目前主推的產品方向是:" + focus + "。"
           "請在【今日操作思維】談到天期類型偏好、或談到具體動作的那一段裡,"
           "用1句話把當天市場狀況自然連結到這個方向,"
           "說明它在目前環境下的意義(不要另外多開第四段)。"
           "寫法:直接陳述這個結構在當下市況的邏輯(例如票息怎麼變、時間怎麼發揮作用),"
           "不要用「客戶會問…」「對於擔心…的客戶」這種假設客戶提問的句式。\n"
           "【產品結構的正確描述-非常重要】\n"
           "1. 純浮動利率債(FRN):票息跟著指標利率(如SOFR)每期重設,"
           "利率升、票息跟著升;利率降、票息跟著降。價格波動相對小。\n"
           "2. 浮動轉固定(浮轉固):前段(例如前2年)為浮動票息,"
           "『依債券條款於約定時點自動轉為固定票息』,之後固定到期或到買回日。\n"
           "【嚴禁的錯誤說法】絕對不可以寫「提前轉換固定」「提前鎖定固定票息」"
           "「現在轉成固定」這類字眼——轉換時點是發行條款寫死的,投資人沒有選擇權,"
           "也不是買進當下就變成固定票息。描述時必須明確寫出「前X年浮動、第X年起依條款轉為固定」,"
           "讓人一看就知道轉換是自動且有時間差的。\n"
           "【鋪陳順序】若要談浮動類產品,先講純浮動FRN的邏輯(票息跟著利率走、價格相對平穩),"
           "再延伸到浮轉固結構(前段浮動、約定時點後才轉固定),不要一開頭就跳到浮轉固。\n"
           "【浮動利率債的正確賣點】重點是『票息定期重設』與『價格波動相對小』,"
           "不是保證收益;利率下降時票息也會跟著調降,這點要一併提到才完整。"
           "價格仍受信用利差、流動性、匯率與市場情緒影響。\n"
           "【切入角度可輪流使用】(a)利率方向不明時,讓票息自己去跟,不用賭方向;"
           "(b)價格相對平穩,股市回檔時較容易變現轉去承接,是配置上的機動部位;"
           "(c)相對於固定利率債在升息預期下的價格壓力,浮動債的表現邏輯不同。\n"
           "【零息債的正確描述】若主打方向是零息債,可用的切入角度:"
           "(a)適合想要『到期金額確定、有明確到期日』的客戶——折價買進、到期還本,"
           "期間不配息,用現值對應未來一筆確定的支出(保費、教育金、退休金);"
           "(b)作為質借擔保品時,因無配息、價格隨時間往面額靠近,擔保品價值相對不易大幅波動;"
           "(c)當年度海外所得有虧損時,零息債的資本利得可用於稅務上的對應。\n"
           "【零息債嚴禁的說法】(1)絕對不可寫成『補回虧損』『本金修復』『把賠掉的賺回來』"
           "——零息債的報酬是它自身的投資報酬,與客戶既有虧損無關,既有虧損並未因此消失;"
           "(2)不可把折價說成『打折』『折扣』——81買100是時間價值(貨幣的時間成本),不是優惠;"
           "(3)不可只說『穩定』而不說明——要講清楚是『到期金額確定』,"
           "不是期間價格平穩;零息債無配息、存續期間等於到期年限,"
           "期間價格對利率變動的敏感度其實高於同年期的附息債券,提前賣出可能有價差損失。"
           "務必遵守:只講產品『類型與結構』的邏輯,絕對不要提到具體債券名稱、代碼、票息數字或價格;"
           "不要用『推薦』『建議買進』『最佳時機』等勸誘字眼,語氣是提供一個討論角度。\n"
           + ("【必講風險】提到上述產品方向時,必須在同一段內一併點出下列風險,不可省略、不可淡化,"
              "用自然的句子帶出而非條列:" + focus_risk + "\n\n" if focus_risk else "\n")
           if focus else ("" if featured else "不要提及任何具體債券商品。\n\n")) +
        "要求:\n"
        "- 一定要具體,引用真實新聞事件,沒有事件就誠實說市場在等什麼。\n"
        "- 不要亂編新聞或數字。\n"
        "- 禁用詞:「厚實」「護城河」「加持」「賦能」等翻譯腔或中國用語,改用台灣金融圈的日常說法。\n"
        "- 禁止套語:不要每天重複同樣的『結論句』(例如「曲線扭曲已修復」這種每天都成立的敘述)。"
        "但這條規則只針對『沒有新變化的舊結論』;若該題材當天有新的金額、結果、數據或市場反應,"
        "那就是新資訊,必須寫,不受此限。\n"
        "- 語氣專業但口語化,像晨會上自己人之間的分享;句子短一點,少用文言與冗長的形容。\n"
        "- 稱呼一律用「我們」(第一人稱複數,把作者和讀者放在同一邊),"
        "絕對不要出現「理專」「同仁們」「各位」這類把讀者隔開的稱呼。\n"
        "- 禁止空泛的呼籲句和集體喊話,例如「大家來想想」「不妨思考」「讓我們一起」「值得我們深思」;"
        "要嘛給具體的觀察或做法,要嘛不寫。\n"
        "- 純文字輸出,禁用任何markdown符號(**粗體**、#標題、-條列),LINE不支援會變亂碼。\n"
        "5.【另一種看法】80~120字,一段文字,不加任何符號。\n"
        "   先用半句話點出今天市場的主流解讀,接著寫『市場上持相反或不同看法的人怎麼想』:"
        "他們的理由是什麼、看的是哪個數據或哪個風險。"
        "要有具體依據(某個數據、某家機構或官員的說法、某個歷史經驗),不可空泛地說「也有人看法不同」。"
        "立場中立,只呈現另一種觀點,不判斷誰對誰錯,不寫成投資建議,不提具體商品;"
        "也不要跟【今日操作思維】唱反調變成自打嘴巴,而是補上『主流以外的可能性』。\n\n"
        "- 總長度精簡,適合手機閱讀:五段文字合計約430~600字,寧可少寫也不要湊字數,但每段不可空白。\n\n"
        + (_week_calendar_prompt() if _is_week_start() else "") +
        "輸出格式必須完全如下:\n\n"
        "【前言】\n(內容)\n\n"
        "【殖利率動向解讀】\n(內容)\n\n"
        "【今日專題】\n(內容)\n\n"
        "【今日操作思維】\n(內容)\n\n"
        "【另一種看法】\n(內容)\n"
        + ("\n【本週焦點】\n(內容)\n" if _is_week_start() else "") +
        "格式硬性規定:五個標籤各自獨立成一行、標籤後換行再寫內容、每段都要有內容;"
        "不要粗體、不要 markdown、不要分隔線、不要把兩個標籤寫在同一行、不要改標籤名稱。\n"
        "【用語‧全篇適用】讀者是台灣的銀行理財同仁,一律用台灣金融業的講法,"
        "下列左邊的寫法一律改成右邊:\n"
        "  長端 / 長端利率 → 長率　　短端 / 短端利率 → 短率\n"
        "  加息 → 升息　　降息維持原樣(台灣也說降息)\n"
        "  聯儲 / 聯儲局 → 聯準會；『舊金山聯儲』→『舊金山聯準銀行』\n"
        "  收益率(指公債時) → 殖利率　　久期 → 存續期間\n"
        "  紋絲不動 → 幾乎沒動 / 持平　　體量 → 規模　　調降/調升維持原樣\n"
        "  地產 → 房地產　　美聯儲 → 聯準會　　國債 → 公債(美國公債)\n"
        "  數據亮眼→可用,但不要用『超預期』當動詞,寫『高於預期』\n"
        "另外,『長率』『短率』只在有對應數字時使用,不要拿來泛稱整條曲線。\n"
        "【金額單位】英文 billion=十億:13 billion 美元要寫「130億美元」,22 billion 寫「220億美元」,"
        "1 trillion=1兆;寫之前自己換算一次,不可寫成「13億美元」。\n"
        "【只輸出成品】不要輸出任何寫作過程的自言自語或檢查說明,例如「現在我需要確認字數」"
        "「字數:約100字,符合要求」「讓我重新整理」;也不要在正文寫「資料待確認」「數據可能有誤」。"
        "數據區標註不可引用的數字,就直接不提,不要解釋為什麼不提。\n"
        "【符號用量】全篇只允許兩個符號:【殖利率動向解讀】每個觸發事件開頭的 📝,"
        "以及【今日操作思維】每一段開頭的 ✅。兩者都只能出現在段落最前面,不可用在句中。"
        "除此之外,所有段落的內文一律不得出現任何 emoji、圖示、• ・ ▸ ◆ ※ 等符號,"
        "也不要用數字編號(1. 2. 3.)或破折號當條列。"
        "符號少才有辨識度,滿篇符號跟只貼新聞標題的群組沒有差別。\n"
    )

    # max_tokens 原本 1600,但「四段內文 + web_search 的查詢往返」會一起吃這個額度,
    # 專題寫長一點就會在【今日操作思維】中途被截斷(2026/9/23 實際發生)。
    MAX_TOKENS = 4000

    def _call(msgs, use_search=True):
        kw = dict(model="claude-sonnet-4-6", max_tokens=MAX_TOKENS,
                  temperature=0.3, messages=msgs)
        if use_search:
            kw["tools"] = [{"type": "web_search_20250305", "name": "web_search"}]
        return client.messages.create(**kw)

    def _text_of(msg):
        # 2026/12/7:開 web_search 時,AI 常在搜尋「之前」先打一份大綱草稿(也帶【標籤】),
        # 搜完才寫正式版。以前把全部文字接起來、解析又只取第一個標籤 → 送出的是草稿。
        # 現在只取最後一次搜尋之後的文字;那段沒有完整標籤才退回全部文字。
        blocks = list(getattr(msg, "content", []) or [])
        tool_idx = [i for i, b in enumerate(blocks)
                    if getattr(b, "type", "") in ("server_tool_use", "web_search_tool_result", "tool_use")]
        all_txt = "".join(b.text for b in blocks if hasattr(b, "text"))
        if tool_idx:
            final = "".join(b.text for b in blocks[tool_idx[-1] + 1:] if hasattr(b, "text"))
            if "操作思維" in final and "殖利率動向" in final:
                return final
        return all_txt

    try:
        message = _call([{"role": "user", "content": prompt}])
    except Exception:
        # 萬一 web search 出問題,退回純文字模式,至少報告不會開天窗
        message = _call([{"role": "user", "content": prompt}], use_search=False)

    full_text = _text_of(message)

    # 真的被截斷就續寫,而不是把半句話送出去
    if getattr(message, "stop_reason", None) == "max_tokens" or _looks_truncated(full_text):
        print(f"[BondDaily] 內文疑似被截斷(stop_reason={getattr(message,'stop_reason',None)}),嘗試續寫")
        try:
            cont = _call([
                {"role": "user", "content": prompt},
                {"role": "assistant", "content": full_text},
                {"role": "user", "content": "接續上面未寫完的地方繼續寫完,不要重複已經寫過的內容、"
                                            "不要重寫標籤,直接從斷掉的那句話接下去,並把剩下的段落補齊。"},
            ], use_search=False)
            tail = _text_of(cont)
            if tail:
                full_text = full_text.rstrip() + tail.lstrip()
        except Exception as e:
            print(f"[BondDaily] 續寫失敗: {e}")

    return full_text.strip()


def _is_week_start():
    """這份日報是不是本週第一份(週一;週一美國放假時也算,因為台北週一照常出刊)。"""
    try:
        return datetime.now(pytz.timezone("Asia/Taipei")).weekday() == 0
    except Exception:
        return False


def _week_calendar_prompt():
    """週一日報開頭的『📌 本週焦點』(2026/12/21 阿堡:參考同事版本,週一一開始就寫)。
    2026/12/28:AI 自己換算台北時間錯了好幾項(美東週一的標售寫成週一、跨日沒進位),
    改成 AI 只寫『美東日期+美東時間』,由程式換算成台北時間(自動處理夏令/冬令與跨日)。"""
    from datetime import timedelta as _td
    today = datetime.now(pytz.timezone("Asia/Taipei")).date()
    end = today + _td(days=4)
    return (
        f"6.【本週焦點】(只有週一要寫)列出本週 {today.month}/{today.day}~{end.month}/{end.day} "
        "最重要的 5~8 個事件,依時間排序,每行一個。\n"
        "   ★時間一律寫『美東當地日期與時間』,不要自己換算台北時間(系統會自動換算);"
        "台灣、中國的事件寫當地時間並在時間後標 TW 或 CN。格式固定為:\n"
        "   12/29 08:30 ET 美國11月耐久財訂單（預期+0.5%）\n"
        "   12/29 13:00 ET 美國5年期公債標售（700億美元）\n"
        "   12/31 09:30 CN 中國12月官方製造業PMI\n"
        "   1/1 全天 元旦,美國、台灣股債市休市\n"
        "   有市場預期值就放在括號裡。範圍:美國 FOMC/會議紀錄、CPI/PCE/非農/GDP/消費者信心等數據、"
        "公債標售(寫規模)、休市與提前收盤;台灣央行、台灣景氣對策信號;中國官方PMI。"
        "每一項的日期與時間都要上網查證(以官方行事曆、Reuters、Investing.com 為準),"
        "查不到確切時間就寫『全天』。美國債市提前收盤依 SIFMA 建議,一般是美東下午2點,全文說法要一致。"
        "不要加 - 或 • 等符號,不要寫評論。\n"
        "   【內文提到這些事件時】只寫『週三公布的PCE』這種說法,不要在內文自己寫台北時間的鐘點,"
        "以免和行事曆對不上。\n"
    )


_CAL_RE = re.compile(r"^\s*[-•・]?\s*(\d{1,2})/(\d{1,2})\s*(?:[（(][^）)]*[）)])?\s*"
                     r"(?:(\d{1,2}):(\d{2})\s*(ET|TW|CN|台北|美東)?|全天)?\s*(.+)$")


def _calendar_lines(raw, today=None):
    """把 AI 的『美東時間』行事曆換成台北時間,依時間排序。
    回傳 ['12/29（二）21:30 美國11月耐久財訂單（預期+0.5%）', ...]"""
    tw = pytz.timezone("Asia/Taipei")
    tzmap = {"ET": pytz.timezone("America/New_York"), "美東": pytz.timezone("America/New_York"),
             "CN": pytz.timezone("Asia/Shanghai"), "TW": tw, "台北": tw}
    today = today or datetime.now(tw).date()
    wk = "一二三四五六日"
    out = []
    for line in (raw or "").splitlines():
        m = _CAL_RE.match(line)
        if not m:
            continue
        mo, dd, hh, mi, zone, text = m.groups()
        yr = today.year + (1 if int(mo) < today.month - 6 else 0)   # 12 月底寫到 1/1
        try:
            if hh is not None:
                src = tzmap.get(zone or "ET", tzmap["ET"])
                t = src.localize(datetime(yr, int(mo), int(dd), int(hh), int(mi))).astimezone(tw)
                key, label = t.replace(tzinfo=None), f"{t.month}/{t.day}（{wk[t.weekday()]}）{t:%H:%M} "
            else:
                d0 = datetime(yr, int(mo), int(dd))
                key, label = d0, f"{d0.month}/{d0.day}（{wk[d0.weekday()]}）"
        except Exception:
            continue
        text = re.sub(r"(?<!\d),|,(?!\d)", "，", text.strip().lstrip(",，"))
        out.append((key, label + text))
    out.sort(key=lambda x: x[0])
    return [l for _, l in out]


SECTION_ALIASES = {
    "前言": ["前言", "開場", "摘要"],
    "殖利率動向解讀": ["殖利率動向解讀", "殖利率解讀", "動向解讀", "殖利率動向"],
    "今日專題": ["今日專題", "專題", "主題"],
    "今日操作思維": ["今日操作思維", "操作思維", "操作建議", "今日思維"],
    "另一種看法": ["另一種看法", "不同觀點", "反方觀點", "另一種觀點"],
    "本週焦點": ["本週焦點", "本週行事曆", "本週重要事件"],
}


def _normalize_commentary(text: str) -> str:
    """去掉 markdown 裝飾與分隔線,讓標籤解析不受格式漂移影響"""
    import re
    t = text.replace("\r", "")
    t = re.sub(r"\*\*|__|`", "", t)                       # 粗體/底線/程式碼記號
    t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)           # markdown 標題
    t = re.sub(r"^\s*[-=─—]{3,}\s*$", "", t, flags=re.M)  # 分隔線
    t = re.sub(r"[［\[]", "【", t); t = re.sub(r"[］\]]", "】", t)  # 全形/半形方括號視為同一種
    return t


def parse_sections(text: str) -> dict:
    """
    容錯解析:標籤不必在行首、可帶冒號、可用別名。
    回傳 {canonical_title: content}
    """
    import re
    t = _normalize_commentary(text or "")
    alias_to_canon = {a: c for c, al in SECTION_ALIASES.items() for a in al}
    pat = re.compile(r"【\s*(" + "|".join(map(re.escape, alias_to_canon.keys())) + r")\s*】\s*[:：]?\s*")
    hits = list(pat.finditer(t))
    out = {}
    for i, m in enumerate(hits):
        canon = alias_to_canon[m.group(1)]
        end = hits[i + 1].start() if i + 1 < len(hits) else len(t)
        body = t[m.end():end].strip()
        # 同名標籤出現多次(草稿+正式版)時取內容最長的那份,草稿大綱通常很短
        if body and len(body) > len(out.get(canon, "")):
            out[canon] = body
    return out


def extract_section(text: str, title: str) -> str:
    return parse_sections(text).get(title, "")


# 這些是「分類名」,不是當天的主張。2026/11 之前的版本把它們定成固定小標,
# 結果每天長得一模一樣,就是日報被嫌「太制式」的直接原因。現在一律禁用。
BANNED_ACTION_HEADS = {
    "今日重點", "天期與類型", "今天可以做", "市場觀察", "操作方向", "操作建議",
    "客戶溝通", "今日策略", "策略方向", "重點提醒", "注意事項", "今日觀察",
}

# AI 把提示詞的欄位說明當成版型抄出來時會留下的痕跡(2026/11/25 實際發生:
# 報告裡直接出現「✅今天可以做：具體動作」)。出現任一個就判定沒寫完。
PLACEHOLDER_MARKS = (
    "具體動作", "哪一類客戶", "待補", "（內容）", "(內容)", "xx", "XX",
    "○○", "某某", "待確認內容", "請填", "TBD",
)


def _placeholder_problems(secs: dict):
    """
    偵測「交出大綱而不是文章」。兩種抓法:
      1. 文中出現提示詞的欄位說明原文(佔位字)
      2. 整段幾乎都是 - 或 ・ 開頭的條列(日報本來就禁止條列)
    """
    probs = []
    for name, body in secs.items():
        b = (body or "").strip()
        if not b:
            continue
        for mark in PLACEHOLDER_MARKS:
            if mark in b:
                probs.append(f"【{name}】出現佔位字「{mark}」,代表交出的是表格骨架不是文章")
                break
        rows = [ln.strip() for ln in b.splitlines() if ln.strip()]
        if len(rows) >= 3:
            bullets = sum(1 for ln in rows if ln[0] in "-－・•*◆▸")
            if bullets >= len(rows) * 0.6:
                probs.append(f"【{name}】寫成條列大綱({bullets}/{len(rows)}行),日報要寫成文章")
    return probs


def _shape_problems(secs: dict):
    """
    檢查版型有沒有跑掉。AI 常見的漂移是:
    「殖利率動向解讀」寫回一大塊、「操作思維」寫成一長段、或整段爆字數。
    回傳問題清單(空的代表版型OK),用來決定要不要重生一次。
    """
    probs = _placeholder_problems(secs)
    y = (secs.get("殖利率動向解讀") or "").strip()
    if y:
        if "📝" not in y and len(y) > 180:
            probs.append("殖利率動向解讀沒有分事件條列,寫成一大塊")
        if len(y) > 420:
            probs.append(f"殖利率動向解讀過長({len(y)}字,上限350)")
    a = (secs.get("今日操作思維") or "").strip()
    if a:
        cap = 420 if get_featured_bond() else 300     # 有主推新券時放寬(上限350+緩衝)
        if len(a) > cap:
            probs.append(f"今日操作思維過長({len(a)}字,上限{cap - 70})")
        if "✅" not in a:
            probs.append("今日操作思維各段開頭沒有加 ✅")
        else:
            # 小標不再是固定三格,改檢查「有2~3段」且「小標是論點不是分類名」
            blocks = [b.strip() for b in a.split("✅") if b.strip()]
            if not 2 <= len(blocks) <= 3:
                probs.append(f"今日操作思維有 {len(blocks)} 段,應為2~3段")
            for b in blocks:
                m = re.match(r"\s*([^：:\n]{1,30})[：:]\s*(.*)", b, re.S)
                if not m:
                    probs.append(f"今日操作思維有一段沒有「小標：內容」的格式({b[:14]}…)")
                    continue
                head, body = m.group(1).strip(), m.group(2).strip()
                if head in BANNED_ACTION_HEADS:
                    probs.append(f"今日操作思維的小標「{head}」是分類名,不是今天的主張")
                elif len(head) < 4:
                    probs.append(f"今日操作思維的小標「{head}」太短,看不出主張")
                if len(body) < 12:
                    probs.append(f"今日操作思維「{head}」那一段內容太少或留白")
            if get_featured_bond() and len(blocks) >= 2 and len(blocks[1]) > 180:
                probs.append(f"今日操作思維第2段過長({len(blocks[1])}字,上限120)")
        if len(a) > 160 and "\n" not in a:
            probs.append("今日操作思維沒有分段")
    t = (secs.get("今日專題") or "").strip()
    if t and len(t) > 190:
        probs.append(f"今日專題過長({len(t)}字,上限120)")
    return probs


def build_final_bond_report(data: dict) -> str:
    snapshot = build_bond_snapshot(data)
    commentary = generate_bond_commentary(snapshot)

    secs = parse_sections(commentary)
    need = ("前言", "殖利率動向解讀", "今日專題", "今日操作思維")
    missing = [k for k in need if not secs.get(k)]
    shape = _shape_problems(secs)
    if missing or shape:
        print(f"[BondDaily] 段落缺少 {missing}、版型問題 {shape},重試一次。"
              f"原始輸出前400字:\n{(commentary or '')[:400]}")
        try:
            hint = ("\n\n【格式再次提醒】五個段落標題必須各自獨立成一行、只用這五個標籤:"
                    "【前言】【殖利率動向解讀】【今日專題】【今日操作思維】【另一種看法】,"
                    "標籤後換行再寫內容,不要粗體、不要分隔線、不要把兩個標籤寫在同一行。")
            if shape:
                hint += ("\n【上一次的版型錯誤】" + "；".join(shape) +
                         "。【殖利率動向解讀】務必照這個骨架:直接從第一個📝開始(不要開場總述),"
                         "每件事一段、以『📝 事件短標：內容』開頭、一段只講一件事,"
                         "天期反應寫進各事件段裡、結尾不另寫總結段;全段不超過350字。" +
                         ("【今日操作思維】寫2段:第1段主推今日新券、第2段10~20年天期的市場策略,"
                          "每段『✅小標：內容』、段間空一行、合計不超過350字。"
                          if get_featured_bond() else
                          "【今日操作思維】寫2~3段、每段『✅小標：內容』、段間空一行、"
                          "合計不超過250字,只寫方向與動作,不寫市場分析。") +
                         "小標必須是今天的主張(例如『✅短率這一段已經升到位了』"
                         "『✅標售冷場才是真正的警訊』),"
                         "絕對不可以用「今日重點」「天期與類型」「今天可以做」"
                         "這類分類名當小標,也不可以出現「具體動作」「哪一類客戶」"
                         "這種提示詞原文或任何佔位字——每一段都要是寫完的完整句子。")
            commentary2 = generate_bond_commentary(snapshot + hint)
            secs2 = parse_sections(commentary2)
            better = (sum(1 for k in need if secs2.get(k)) > sum(1 for k in need if secs.get(k))
                      or len(_shape_problems(secs2)) < len(shape))
            if better:
                secs = secs2
        except Exception as e:
            print(f"[BondDaily] 重試失敗: {e}")
    secs = {k: _strip_meta(v) for k, v in secs.items()}
    for _k in ("另一種看法", "今日專題", "前言"):   # 規定一段文字:多出來的段落多半是 AI 的備註
        if secs.get(_k):
            secs[_k] = re.split(r"\n\s*\n", secs[_k].strip())[0].strip()
    # 2026/12/31:AI 把草稿(「現在寫今日專題：」…)夾在殖利率解讀後面。
    # 這兩段有固定開頭符號,只留以 📝 / ✅ 開頭的段落,其他一律不要
    for _k, _mark in (("殖利率動向解讀", "📝"), ("今日操作思維", "✅")):
        if secs.get(_k):
            _paras = [p_.strip() for p_ in re.split(r"\n\s*\n", secs[_k].strip())]
            _keep = [p_ for p_ in _paras if p_.startswith(_mark)]
            if _keep:
                secs[_k] = "\n\n".join(_keep)
    # 阿堡 12/14 改稿:不要「昨晚有兩件事推動殖利率走低。」這種開場總述
    if secs.get("殖利率動向解讀"):
        _ls = secs["殖利率動向解讀"].split("\n")
        if _ls and "📝" not in _ls[0] and re.match(r"^昨晚.{0,8}(件事|個消息|個因素|股力量)", _ls[0].strip()):
            secs["殖利率動向解讀"] = "\n".join(_ls[1:]).strip()
    intro = secs.get("前言", "")
    yields = secs.get("殖利率動向解讀", "")
    topic = secs.get("今日專題", "")
    action = secs.get("今日操作思維", "")
    other_view = secs.get("另一種看法", "")

    tw_tz = pytz.timezone("Asia/Taipei")
    weekday = datetime.now(tw_tz).weekday()
    topic_titles = {
        0: "本週債市展望", 1: "美債專題", 2: "通膨專題",
        3: "投資等級債專題", 4: "央行政策專題", 5: "本週債市回顧", 6: "本週債市回顧",
    }

    _intro = intro if intro else "昨晚債市持續消化利率與通膨訊號,殖利率變化詳見下表。"
    _cal = secs.get("本週焦點", "") if _is_week_start() else ""
    if _cal:
        _cal_lines = _calendar_lines(_cal)
        if _cal_lines:
            _intro += "\n\n📌 本週焦點（以下皆為台北時間）\n" + "\n".join(_cal_lines)
    final_text = _public_snapshot(snapshot).replace("__INTRO__", _intro)

    final_text += "\n\n四、殖利率動向解讀\n"
    final_text += yields if yields else "美債殖利率變化反映市場對利率路徑的最新定價,建議留意後續數據。"

    final_text += f"\n\n五、{topic_titles[weekday]}\n"
    final_text += topic if topic else "(今日專題生成失敗,明日再會)"

    if action:
        final_text += "\n\n🧭 今日操作思維\n"
        final_text += _trim_dangling(action)

    if other_view:
        final_text += "\n\n🔄 另一種看法\n"
        final_text += _trim_dangling(other_view)

    _w = _last_night_word(datetime.now(tw_tz))
    if _w != "昨晚":
        final_text = final_text.replace("昨晚", _w)
    return final_text.strip()


_META_LINE = re.compile(
    r"^(現在|接下來|首先|最後)?\s*(我需要|我要|我將|我會|我先|讓我)"
    r"|^字數\s*[:：]|字數.{0,12}符合|符合.{0,12}字.{0,4}要求|最終版本|確保格式|重新整理.{0,6}(格式|內容)"
    r"|^(好的|以下是)[,，:：]")


# 一出現就代表後面是 AI 的自我檢查/重寫草稿 → 從這行起整段砍掉(2026/12/21 實際發生)
_META_CUT = re.compile(
    r"字數檢查|檢查字數|字數[:：]|✓|✔|[（(]重寫[)）]|重寫[:：]|不需要特別提|需要縮減|需要在\d|"
    r"^[-•・]\s*(前言|殖利率動向|今日專題|今日操作思維|另一種看法)\s*[:：]|"
    r"^(前言|殖利率動向解讀|今日專題|今日操作思維|另一種看法)\s*[（(]"
    r"|^20年/30年利差[:：]"
    # 2026/12/31:「現在寫今日專題：」「好，現在輸出完整成品：」「- 12/26：…」「今天的角度：…」
    r"|^現在(寫|輸出|開始|來寫)|^好[，,。]?\s*現在|輸出完整成品|完整成品[:：]"
    r"|^[-•・]\s*\d{1,2}/\d{1,2}\s*[:：]|^[-•・]\s*(今天|前幾天|前天)|^今天的(角度|切入點)[:：]")


def _strip_meta(text: str) -> str:
    """砍掉 AI 夾在內文裡的自言自語(「現在我需要確認字數」「字數:約100字,符合要求」等);
    遇到自我檢查/重寫草稿的開頭,從那行起後面全部不要。"""
    out = []
    for l in (text or "").split("\n"):
        t = l.strip()
        if _META_CUT.search(t):
            break
        if _META_LINE.search(t):
            continue
        out.append(l)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _public_snapshot(snapshot: str) -> str:
    """數據區裡寫給 AI 看的註記(不可引用、請勿…)不能出現在發出去的日報上"""
    out = []
    for l in snapshot.split("\n"):
        s_ = l.strip()
        if s_.startswith("（") and any(w in s_ for w in ("不可", "請勿", "人工複核", "⚠️")):
            m = re.match(r"（(FRED \d{2}/\d{2} 收盤)", s_)
            if m:
                out.append(f"　（{m.group(1)}）")
            continue
        out.append(l)
    return "\n".join(out)


def _trim_dangling(text: str) -> str:
    """
    續寫都救不回來時的最後防線:砍掉結尾那句寫到一半的話,
    寧可少一句,也不要送出「…記者會上提」這種斷頭句給理專。
    """
    t = (text or "").rstrip()
    if not t or t[-1] in "。！？!?」）)…":
        return t
    cut = max(t.rfind(ch) for ch in "。！？!?")
    if cut >= 30:                     # 砍掉後還留得下一段像樣的內容才砍
        return t[:cut + 1]
    return t


# ==============================
# 四、存檔與推播(跟 daily_report.py 同款)
# ==============================

def save_report_to_db(report_text):
    if not DATABASE_URL:
        return
    try:
        from sqlalchemy import create_engine, text
        db_url = DATABASE_URL
        if db_url.startswith("postgres://"):
            db_url = db_url.replace("postgres://", "postgresql+psycopg://", 1)
        elif db_url.startswith("postgresql://"):
            db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)

        engine = create_engine(db_url, pool_pre_ping=True)
        with engine.begin() as conn:
            conn.execute(text("""
            CREATE TABLE IF NOT EXISTS bond_daily_report_cache (
                id SERIAL PRIMARY KEY,
                report_text TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """))
            conn.execute(text("""
            INSERT INTO bond_daily_report_cache (report_text, created_at)
            VALUES (:r, NOW())
            """), {"r": report_text})
        print("[BondDaily] Report saved to DB")
    except Exception as e:
        print(f"[BondDaily] DB save failed: {e}")


def clean_line_text(text: str) -> str:
    import unicodedata
    cleaned = ""
    for ch in text:
        if ch == "\n" or ch == "\t":
            cleaned += ch
        elif len(ch) == 1 and unicodedata.category(ch).startswith("C"):
            continue
        else:
            cleaned += ch
    return cleaned


FOCUS_PATHS = ["/data/bond_focus.json", "/tmp/bond_focus.json"]

def get_daily_focus():
    """讀取當期主打方向(由 /bonddaily focus 設定);沒設定回空字串"""
    return get_daily_focus_full()[0]


def get_daily_focus_full():
    """回傳 (主打方向, 必講風險);皆為字串,未設定回 ('', '')"""
    import json as _json
    for path in FOCUS_PATHS:
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    d = _json.load(f)
                return (str(d.get("focus") or "").strip(),
                        str(d.get("risk") or "").strip())
        except Exception as e:
            print(f"[BondDaily] read focus {path}: {e}")
    return "", ""


def get_push_targets():
    """
    推播對象:Albert 個人 + 海外債主群(/coupon settarget 設定的那個群)。
    群組設定存在 targets.json,與配息雷達共用同一份名單。
    """
    targets = []
    if LINE_USER_ID:
        targets.append(LINE_USER_ID)
    # 找 targets.json(優先持久磁碟 /data,再退回 /tmp)
    import json as _json
    for path in ("/data/targets.json", "/tmp/targets.json"):
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = _json.load(f)
                gid = data.get("bond", "")
                if gid and gid not in targets:
                    targets.append(gid)
                break
        except Exception as e:
            print(f"[BondDaily] read targets {path}: {e}")
    return targets


def send_line_message(text):
    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}"
    }
    safe_text = clean_line_text(text[:4900])
    targets = get_push_targets()
    if not targets:
        print("[BondDaily] 無推播對象")
        return
    from line_fallback import push_raw
    for to in targets:
        response = push_raw(to, [{"type": "text", "text": safe_text}])
        if response.status_code == 200:
            print(f"[BondDaily] LINE push success -> {to[:8]}...")
        else:
            print(f"[BondDaily] LINE push failed -> {to[:8]}...: {response.status_code} {response.text}")


# ==============================
# 主流程
# ==============================

def generate_report() -> str:
    market_data = get_bond_market_data()
    return build_final_bond_report(market_data)


def main():
    report = generate_report()
    save_report_to_db(report)
    print("[BondDaily] Sending bond daily report to LINE...")
    send_line_message(report)
    print("[BondDaily] Bond daily report done!")


if __name__ == "__main__":
    main()
