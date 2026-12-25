# -*- coding: utf-8 -*-
"""
econ_watch.py — 重要經濟數據 / 央行會議公布監控
=================================================
追蹤清單:
  美國: CPI, PCE, 非農(NFP), FOMC利率決議, ISM製造業PMI, ISM非製造業PMI
  央行: ECB, 澳洲央行(RBA), 日本央行(BOJ), 台灣央行

運作方式:
  高頻排程(每 5~10 分鐘)呼叫 check_econ_events(),
  對每個追蹤項目用 Claude + web_search 工具檢查「是否近24小時內剛正式公布」,
  已推播過的當日事件記錄在資料庫,不會重複推。
  找不到 ANTHROPIC_API_KEY 或 engine 時,呼叫端應自行略過。
"""
import os
import re
import json
from datetime import datetime, timezone, timedelta

TZ_TAIPEI = timezone(timedelta(hours=8))

ECON_ITEMS = [
    {"key": "us_cpi", "label": "美國CPI", "query": "US CPI inflation report release"},
    {"key": "us_pce", "label": "美國PCE", "query": "US PCE inflation report release"},
    {"key": "us_nfp", "label": "美國非農就業", "query": "US nonfarm payrolls jobs report release"},
    {"key": "fomc", "label": "FOMC利率決議", "query": "FOMC Federal Reserve interest rate decision"},
    {"key": "ism_mfg", "label": "美國ISM製造業PMI", "query": "ISM manufacturing PMI release"},
    {"key": "ism_svc", "label": "美國ISM非製造業PMI", "query": "ISM services PMI release"},
    {"key": "ecb", "label": "ECB利率決議", "query": "ECB European Central Bank interest rate decision"},
    {"key": "rba", "label": "澳洲央行RBA利率決議", "query": "RBA Reserve Bank Australia interest rate decision"},
    {"key": "boj", "label": "日本央行BOJ利率決議", "query": "BOJ Bank of Japan interest rate decision"},
    {"key": "cbc", "label": "台灣央行利率決議", "query": "台灣央行 中央銀行 理監事會議 利率決議"},
]


# 各項目公布後換算成台北時間的查詢窗:(起始時, 結束時);
# 結束時 < 起始時 代表跨夜到隔天(例如 FOMC 美東下午,換算台北是凌晨)
ITEM_WINDOWS = {
    "us_cpi":  (19, 24),   # 美東8:30/10am,冬夏令約台北19:30~22:00,窗口放寬
    "us_pce":  (19, 24),
    "us_nfp":  (19, 24),
    "ism_mfg": (19, 24),
    "ism_svc": (19, 24),
    "fomc":    (23, 5),    # 美東下午2點決議,換算台北凌晨,跨夜
    "ecb":     (18, 22),   # 中歐13:15~13:45,冬夏令約台北19:15~20:45
    "rba":     (10, 14),   # 雪梨下午2:30,約台北11:30~12:30
    "boj":     (9, 16),    # 日本上午至下午,時間不固定,窗口放寬
    "cbc":     (14, 18),   # 台北本地下午3:30~4:30左右
}


def _in_time_window(key, now):
    """判斷現在的台北時間是否落在該項目理論上會公布結果的時段內"""
    win = ITEM_WINDOWS.get(key)
    if not win:
        return True
    start, end = win
    h = now.hour
    if start <= end:
        return start <= h < end
    return h >= start or h < end     # 跨夜窗口


def _today_key(now=None):
    now = now or datetime.now(TZ_TAIPEI)
    return now.strftime("%Y-%m-%d")


# 各項目若日曆查不到時間時的預設公布時間(台北)
DEFAULT_TIME = {
    "us_cpi": "20:30", "us_pce": "20:30", "us_nfp": "20:30",
    "ism_mfg": "22:00", "ism_svc": "22:00", "fomc": "02:00",
    "ecb": "20:15", "rba": "12:30", "boj": "11:00", "cbc": "16:00",
}

# ──────────────────────────────────────────────────────────────
# 公布時刻(當地時間) —— 用來擋「還沒公布就先推」
#
# 2026/10/05 事故:ISM 非製造業 PMI 台北時間 22:00 才公布,
# 但 ITEM_WINDOWS 的 ism_svc 是 (19, 24),20:16 就開始問 AI
# 「公布了嗎」,AI 把前值 55.4 查對了、實際值 55.1 卻是編的,直接推進群組。
# 提示詞裡雖然寫了「不確定就回 false」,但那是請求,不是保證;
# 時間閘門是確定性的,先擋住再說。
#
# 美國數據綁美東時間,夏令冬令差一小時,所以存美東時間當場換算,
# 不要寫死台北時間(寫死的話冬令會晚一小時才開窗)。
# ──────────────────────────────────────────────────────────────
RELEASE_ET = {
    "us_cpi": "08:30", "us_pce": "08:30", "us_nfp": "08:30",
    "ism_mfg": "10:00", "ism_svc": "10:00", "fomc": "14:00",
}
RELEASE_LOCAL = {
    "ecb": ("Europe/Berlin",      "14:15"),
    "rba": ("Australia/Sydney",   "14:30"),
    "boj": ("Asia/Tokyo",         "12:00"),
    "cbc": ("Asia/Taipei",        "16:00"),
}


def expected_release_taipei(key, day):
    """
    該項目在 day 當天、換算成台北時間的預定公布時刻(自動處理日光節約)。
    查不到就回 None(代表不擋)。
    """
    try:
        from zoneinfo import ZoneInfo
    except Exception:
        return None
    if key in RELEASE_ET:
        tzname, hhmm = "America/New_York", RELEASE_ET[key]
    elif key in RELEASE_LOCAL:
        tzname, hhmm = RELEASE_LOCAL[key]
    else:
        return None
    try:
        hh, mm = map(int, hhmm.split(":"))
        local = datetime(day.year, day.month, day.day, hh, mm, tzinfo=ZoneInfo(tzname))
        return local.astimezone(TZ_TAIPEI)
    except Exception:
        return None


def released_yet(key, now, grace_min=0):
    """
    現在是否已經過了預定公布時刻。還沒到就不該去問 AI、更不該推播。
    grace_min 可讓它提早幾分鐘開始查(預設 0,寧可晚一分鐘也不要早一小時)。
    """
    rel = expected_release_taipei(key, now.date())
    if rel is None:
        return True
    # FOMC 等跨夜項目:若現在是凌晨,公布時刻其實屬於前一天的場次
    if rel > now and (rel - now).total_seconds() > 12 * 3600:
        from datetime import timedelta as _td
        rel = expected_release_taipei(key, now.date() - _td(days=1)) or rel
    return now >= rel - timedelta(minutes=grace_min)


def in_hot_window(key, now, calendar_full=None, minutes=60):
    """
    是否處於「公布後 minutes 分鐘內」的加密檢查窗。
    calendar_full: {key: (date, 'HH:MM'|None)};查不到時間用 DEFAULT_TIME。
    """
    from datetime import datetime as _dt, timedelta as _td
    ent = (calendar_full or {}).get(key)
    if not ent:
        return False
    d, t_ = ent
    if d != now.date():
        return False
    t_ = t_ or DEFAULT_TIME.get(key)
    if not t_:
        return False
    try:
        hh, mm = map(int, t_.split(":"))
    except Exception:
        return False
    release = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return release <= now <= release + _td(minutes=minutes)


def _is_plausible_day(key, now, calendar=None):
    """
    判斷今天是否為該項目理論上可能公布的日子。
    優先使用當月日曆(fetch_month_calendar 查到的確切日期)精準比對;
    日曆查不到該項目時,才退回粗略的日期規律當備援,避免漏掉。
    """
    if calendar and key in calendar:
        return calendar[key] == now.date()
    # ---- 以下為備援規律(日曆缺該項目時使用) ----
    d, wd = now.day, now.weekday()  # wd: 0=一 ... 4=五 5=六 6=日
    if key == "us_cpi":
        return 8 <= d <= 16                          # 次月第二週前後
    if key == "us_pce":
        return d >= 24                                # 當月最後一週
    if key == "us_nfp":
        return d <= 8 and wd == 4                     # 第一個週五
    if key == "ism_mfg":
        return d <= 4                                 # 每月第1個營業日附近
    if key == "ism_svc":
        return 2 <= d <= 7                            # 每月第3個營業日附近
    if key == "fomc":
        return now.month in (1, 3, 5, 6, 7, 9, 11, 12) and wd in (2, 3) and 15 <= d <= 31
    if key == "ecb":
        return wd == 3                                # ECB 通常週四公布,每6週一次
    if key == "rba":
        return wd == 1 and d <= 8                     # 每月第一個週二(1月除外,寧可多查)
    if key == "boj":
        return 15 <= d <= 31                          # 每次會議多在月中後段,粗估
    if key == "cbc":
        return now.month in (3, 6, 9, 12) and wd == 3 and 15 <= d <= 25   # 季會,約третьей週四
    return True


# 建表只需做一次：每 2 分鐘重送 CREATE/ALTER 會觸發 Supabase 重讀整個資料庫結構，耗光磁碟 IO（2026/12/25）
_TABLE_READY = False


def ensure_table(engine, text):
    global _TABLE_READY
    if _TABLE_READY:
        return
    with engine.begin() as conn:
        conn.execute(text("""
        CREATE TABLE IF NOT EXISTS econ_event_seen (
            event_key TEXT NOT NULL, day_key TEXT NOT NULL,
            seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (event_key, day_key)
        );"""))
        conn.execute(text("""
        CREATE TABLE IF NOT EXISTS econ_calendar (
            month_key TEXT NOT NULL, event_key TEXT NOT NULL,
            event_date DATE NOT NULL, note TEXT,
            fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (month_key, event_key)
        );"""))
        conn.execute(text("""
        ALTER TABLE econ_calendar ADD COLUMN IF NOT EXISTS event_time TEXT;"""))
    _TABLE_READY = True


def already_pushed(engine, text, key, day_key):
    with engine.begin() as conn:
        row = conn.execute(text("SELECT 1 FROM econ_event_seen WHERE event_key=:k AND day_key=:d"),
                           {"k": key, "d": day_key}).fetchone()
    return bool(row)


def mark_pushed(engine, text, key, day_key):
    with engine.begin() as conn:
        conn.execute(text("""INSERT INTO econ_event_seen(event_key, day_key) VALUES (:k,:d)
                             ON CONFLICT (event_key, day_key) DO NOTHING"""), {"k": key, "d": day_key})


def _month_key(now=None):
    now = now or datetime.now(TZ_TAIPEI)
    return now.strftime("%Y-%m")


def has_month_calendar(engine, text, month_key):
    with engine.begin() as conn:
        row = conn.execute(text("SELECT COUNT(*) FROM econ_calendar WHERE month_key=:m"),
                           {"m": month_key}).fetchone()
    return bool(row and row[0])


def get_month_calendar(engine, text, month_key):
    """回傳 {event_key: date}(相容舊呼叫)"""
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT event_key, event_date FROM econ_calendar WHERE month_key=:m"),
                            {"m": month_key}).fetchall()
    return {r[0]: r[1] for r in rows}


def get_month_calendar_full(engine, text, month_key):
    """回傳 {event_key: (date, 'HH:MM' or None)},時間為台北時間"""
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT event_key, event_date, event_time FROM econ_calendar WHERE month_key=:m"),
                            {"m": month_key}).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def fetch_month_calendar(anthropic_client, month_key):
    fetch_month_calendar.last_error = ""
    """
    一次 API 呼叫,查詢當月所有追蹤項目的確切公布/會議日期(台北時區當地日期)。
    回傳 {event_key: date} 或 {}(失敗時)。
    """
    items_desc = "\n".join(f"- {it['key']}: {it['label']}" for it in ECON_ITEMS)
    prompt = (
        f"請搜尋 {month_key} 這個月份,以下每一項經濟數據公布或央行會議的確切公布時間:\n\n"
        f"{items_desc}\n\n"
        "請將每個事件的公布時間換算成台北時區(UTC+8),並給出『換算後落在台北的哪一個日曆日期』"
        "(例如:美國數據若為美東時間早上公布,換算到台北通常是同一個晚上;"
        "但美東時間下午公布的(如FOMC決議約美東下午2點),換算到台北會是隔天凌晨,"
        "此時應填隔天的日期,而不是美國當地的日期)。\n\n"
        "【輸出規則】搜尋完成後,直接輸出 JSON,回覆的第一個字元必須是 {。"
        "不要寫任何前言、推導過程、時區換算說明或條列整理,那些內容會佔用額度導致 JSON 被截斷。\n"
        "回傳格式(只回傳這個 JSON,不要有其他文字、不要用 markdown code block):\n"
        '{"us_cpi": {"date": "2026-09-11", "time": "20:30"}, '
        '"fomc": {"date": "2026-09-17", "time": "02:00"}}\n'
        "說明:key 用上面的英文代碼;date 與 time 為換算成台北時區後的日期與時間(24小時制);"
        "本月沒有的事件就不要出現;查不到時間時 time 填 null,但 date 一定要有。"
    )
    try:
        message = anthropic_client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=3000,
            temperature=0.1,
            tools=[{"type": "web_search_20250305", "name": "web_search"}],
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:
        fetch_month_calendar.last_error = f"{type(e).__name__}: {str(e)[:150]}"
        print(f"[EconWatch] 月曆查詢失敗: {e}")
        return {}
    full_text = "".join(getattr(b, "text", "") for b in message.content)
    got = _extract_json(full_text)
    if not isinstance(got, dict):
        stop = getattr(message, "stop_reason", "?")
        print(f"[EconWatch] 月曆首次解析失敗(stop={stop}),改用精簡模式重試")
        try:
            retry = anthropic_client.messages.create(
                model="claude-sonnet-4-6", max_tokens=2000, temperature=0,
                tools=[{"type": "web_search_20250305", "name": "web_search"}],
                messages=[
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": full_text[:1500]},
                    {"role": "user", "content": "請直接輸出那個 JSON 就好,第一個字元是 {,"
                                               "不要任何說明文字或推導過程。"},
                ],
            )
            full_text = "".join(getattr(b, "text", "") for b in retry.content)
            got = _extract_json(full_text)
        except Exception as e:
            print(f"[EconWatch] 月曆重試失敗: {e}")
    if not isinstance(got, dict):
        fetch_month_calendar.last_error = (
            f"無法解析JSON(stop={getattr(message, 'stop_reason', '?')},"
            f"長度{len(full_text)}):{full_text[:200]}")
        print(f"[EconWatch] 月曆解析失敗:{full_text[:300]}")
        return {}
    # 若模型把結果包在 {"events":{...}} 或 {"calendar":{...}} 之類,自動往下找
    if not any(k in got for k in (it["key"] for it in ECON_ITEMS)):
        for v in got.values():
            if isinstance(v, dict) and any(k in v for k in (it["key"] for it in ECON_ITEMS)):
                got = v
                break
    out = {}
    valid_keys = {it["key"] for it in ECON_ITEMS}
    for k, v in got.items():
        if k not in valid_keys:
            continue
        d_raw = v.get("date") if isinstance(v, dict) else v
        t_raw = v.get("time") if isinstance(v, dict) else None
        d = None
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y"):
            try:
                d = datetime.strptime(str(d_raw).strip(), fmt).date(); break
            except Exception:
                continue
        if d is None:
            continue
        t_ = None
        if t_raw:
            m = re.match(r"^(\d{1,2}):(\d{2})$", str(t_raw).strip())
            if m and 0 <= int(m.group(1)) <= 23:
                t_ = f"{int(m.group(1)):02d}:{m.group(2)}"
        out[k] = (d, t_)
    return out


def save_month_calendar(engine, text, month_key, calendar):
    """calendar: {key: date} 或 {key: (date, 'HH:MM')}"""
    with engine.begin() as conn:
        for key, v in calendar.items():
            d, t_ = (v if isinstance(v, (tuple, list)) else (v, None))
            conn.execute(text("""INSERT INTO econ_calendar(month_key, event_key, event_date, event_time)
                                 VALUES (:m,:k,:d,:t)
                                 ON CONFLICT (month_key, event_key)
                                 DO UPDATE SET event_date=EXCLUDED.event_date, event_time=EXCLUDED.event_time"""),
                        {"m": month_key, "k": key, "d": d, "t": t_})


def ensure_month_calendar(engine, text, anthropic_client, month_key=None):
    """若本月日曆尚未查過,查一次並存起來(供每日排程呼叫,已存在時直接跳過不耗 API)"""
    month_key = month_key or _month_key()
    ensure_table(engine, text)
    if has_month_calendar(engine, text, month_key):
        return get_month_calendar(engine, text, month_key)
    cal = fetch_month_calendar(anthropic_client, month_key)
    if cal:
        save_month_calendar(engine, text, month_key, cal)
        print(f"[EconWatch] {month_key} 日曆已建立,共 {len(cal)} 項")
    else:
        print(f"[EconWatch] {month_key} 日曆查詢無結果,將於下次排程重試")
    # 統一回傳 {key: date}(fetch 的值是 (date, time) tuple,這裡攤平)
    return {k: (v[0] if isinstance(v, (tuple, list)) else v) for k, v in (cal or {}).items()}


def _extract_json(raw):
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _ask(anthropic_client, prompt, max_tokens=700):
    msg = anthropic_client.messages.create(
        model="claude-sonnet-4-6", max_tokens=max_tokens, temperature=0.0,
        tools=[{"type": "web_search_20250305", "name": "web_search"}],
        messages=[{"role": "user", "content": prompt}],
    )
    return _extract_json("".join(getattr(b, "text", "") for b in msg.content))


def _num_in(s):
    """抓出字串裡第一個數字,用來比對兩次查詢講的是不是同一個值"""
    m = re.search(r"-?\d+(?:\.\d+)?", str(s or "").replace(",", ""))
    return float(m.group(0)) if m else None


def check_one_item(item, anthropic_client, today_str, now=None):
    """
    用 Claude + web_search 工具檢查單一項目是否『近24小時內剛正式公布』。
    是的話回傳整理好的推播文字;否則回傳 None。

    這則訊息會直接進幾百人的群組,所以寧可漏推也不能推錯:
    說有公布,必須附得出原文連結,而且要通過第二次獨立查證。
    """
    prompt = (
        f"今天是台北時間 {today_str}。請搜尋「{item['label']}」({item['query']}) 的最新消息,"
        "判斷這項數據或央行會議結果,是否已經在最近24小時內正式公布/公告。\n\n"
        "嚴格規則:\n"
        "- 只有搜尋結果明確顯示『已公布的實際數字或決議結果』才算已公布;"
        "如果只是『即將公布』『市場預期』『分析師預測』這類前瞻內容,視為未公布。\n"
        "- 【最重要】如果你找不到載明實際值的新聞原文,就是還沒公布,published 一律回 false。"
        "不可以用市場預期值、前值、或你印象中的數字去推測實際值。"
        "推一則錯的數據進群組,比晚一小時推嚴重得多。\n"
        "- actual 欄位只填『實際公布值』本身(例如 55.1 或 0.3%),"
        "source_url 必須是你真的在搜尋結果中看到、載有這個實際值的那篇原文網址;"
        "填不出 source_url 就代表沒有來源,published 要回 false。\n"
        "- summary 只寫確定的事實數字(實際值、市場預期值、前值,或利率決議結果與是否符合預期),"
        "不要加入你自己的推測。\n"
        "- comment 是 1~2 句對市場/利率/債市影響的中性觀察,不做投資建議,不用果決斷言。\n\n"
        "分析完成後,只用下面這個 JSON 格式回覆(不要有其他文字、不要用 markdown code block):\n"
        '{"published": true 或 false, '
        '"actual": "實際公布值", '
        '"source_url": "載有實際值的原文網址", '
        '"headline": "15字內標題", '
        '"summary": "2~4行,含具體數字", '
        '"comment": "1~2句市場影響觀察"}'
    )
    try:
        got = _ask(anthropic_client, prompt)
    except Exception as e:
        print(f"[EconWatch] {item['key']} API 呼叫失敗: {e}")
        return None

    if not got or not got.get("published"):
        return None

    # ── 關卡1:沒有來源連結就不算數 ──
    src = str(got.get("source_url") or "").strip()
    if not src.startswith("http"):
        print(f"[EconWatch] {item['key']} 宣稱已公布但給不出來源,不推播")
        return None

    # ── 關卡2:二次獨立查證,兩次講的實際值要一致 ──
    actual1 = _num_in(got.get("actual"))
    try:
        chk = _ask(anthropic_client,
                   f"今天是台北時間 {today_str}。請搜尋並只回答一件事:"
                   f"「{item['label']}」({item['query']}) 最新一期『已經正式公布』的實際值是多少?\n"
                   "如果搜尋結果裡找不到載明實際值的原文,或只查到預期值/預測,"
                   'published 一律回 false。只回 JSON:'
                   '{"published": true 或 false, "actual": "實際值"}',
                   max_tokens=300)
    except Exception as e:
        print(f"[EconWatch] {item['key']} 複查失敗,保守不推: {e}")
        return None
    if not chk or not chk.get("published"):
        print(f"[EconWatch] {item['key']} 複查說尚未公布,不推播(避免誤報)")
        return None
    actual2 = _num_in(chk.get("actual"))
    if actual1 is not None and actual2 is not None and abs(actual1 - actual2) > 1e-9:
        print(f"[EconWatch] {item['key']} 兩次查到的實際值不一致({actual1} vs {actual2}),不推播")
        return None

    headline = str(got.get("headline") or item["label"]).strip()
    summary = str(got.get("summary") or "").strip()
    comment = str(got.get("comment") or "").strip()
    if not summary:
        return None

    lines = [f"📊 {headline}", "", summary]
    if comment:
        lines += ["", comment]
    lines += ["", f"來源：{src}", "（公開新聞彙整，僅供參考，非投資建議）"]
    return "\n".join(lines)


def check_econ_events(engine, text, anthropic_client, push_fn, hot_only=False):
    """
    主檢查函式:掃描 ECON_ITEMS,對每項判斷是否剛公布且今天尚未推播過,
    是的話呼叫 push_fn(message) 推播,並記錄已推播。
    回傳本次觸發的項目數。
    """
    ensure_table(engine, text)
    now = datetime.now(TZ_TAIPEI)
    today_str = _today_key(now)
    hit = 0

    # ── 官方數列優先:CPI/PCE/非農 直接讀官方統計,不等新聞索引 ──
    try:
        from econ_official import check_official, format_official
        for okey, olabel, oref, olines in check_official(engine, text):
            if already_pushed(engine, text, okey, today_str):
                continue
            try:
                push_fn(format_official(olabel, oref, olines))
                mark_pushed(engine, text, okey, today_str)
                hit += 1
                print(f"[EconWatch] 官方數列推播: {olabel}")
            except Exception as e:
                print(f"[EconWatch] 官方數列推播失敗 {okey}: {e}")
    except Exception as e:
        print(f"[EconWatch] 官方數列檢查失敗: {e}")
    # 先確保本月日曆已建立(已存在時不耗 API,直接讀取,幾乎零成本)
    calendar = ensure_month_calendar(engine, text, anthropic_client, _month_key(now))
    cal_full = get_month_calendar_full(engine, text, _month_key(now))
    for item in ECON_ITEMS:
        key = item["key"]
        if already_pushed(engine, text, key, today_str):
            continue
        # ★ 時間閘門:還沒到公布時刻就連問都不問。
        #   這是唯一確定性的防線——提示詞擋不住模型編數字,時鐘可以。
        if not released_yet(key, now):
            continue
        hot = in_hot_window(key, now, cal_full, minutes=60)
        if hot_only and not hot:
            continue            # 加密模式:只查公布後1小時內的項目
        if not hot:
            # 一般模式:用時段窗 + 日期規律篩選
            if not _in_time_window(key, now):
                continue
            if not _is_plausible_day(key, now, calendar):
                continue
        msg = check_one_item(item, anthropic_client, today_str, now=now)
        if msg:
            try:
                push_fn(msg)
                hit += 1
                print(f"[EconWatch] 推播: {item['label']}{'(加密檢查)' if hot else ''}")
            except Exception as e:
                print(f"[EconWatch] 推播失敗 {key}: {e}")
                continue   # 推播失敗不標記已推,下次重試
            mark_pushed(engine, text, key, today_str)
    return hit
