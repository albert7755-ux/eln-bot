"""
固收科動態表（team-leave Streamlit）→ 龍蝦 LINE 通知

1. 即時通知：動態表有人「新增／刪除」登記時，Streamlit 會 POST 到
     /team-leave/notify   (JSON: key, action=add|delete, rows=[...])
   龍蝦把內容整理好推給 Albert（LINE_USER_ID）。
2. 每日提醒：平日 07:05 推「今天誰不在」到科群組（國定假日、沒人登記不發）。
2b. 週日提醒：每週日 21:00 由 main.py 的排程呼叫 job_team_leave_weekly()，
   讀 team_leave 資料表，推「下週誰休假／外訓／公出」給 Albert。
3. 下週動態網頁：GET /team-leave/week?k=xxx（手機版，放在官方帳號選單；不推播）。
   查看密碼 TEAM_LEAVE_VIEW_KEY（沒設就用 TEAM_LEAVE_KEY）。
4. 群組指令（main.py）：/leave settarget → 週日推到這個群組；/leave 或「下週動態」→ 立刻回下週動態。

密碼：環境變數 TEAM_LEAVE_KEY（Render 與 Streamlit Secrets 要填同一組）。
資料表 team_leave 跟龍蝦在同一個 Supabase（DATABASE_URL），直接用龍蝦的 engine 查。
"""
import os
from datetime import date, datetime, timedelta, timezone

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from linebot.models import TextSendMessage
from sqlalchemy import text

TZ_TAIPEI = timezone(timedelta(hours=8))
WD = "一二三四五六日"
WARN_LIMIT = 3  # 同一天全天不在達幾人就加註
CAP_EXEMPT = {"Jack"}  # 不列入人力警示計算（與預排休假表的每日上限規則一致）

_engine = None
_bot = None
_eln_bot = None
_load_targets = None


def _key() -> str:
    return os.getenv("TEAM_LEAVE_KEY", "").strip()


def _push(msg: str) -> None:
    uid = os.getenv("LINE_USER_ID", "")
    if uid and _bot is not None:
        _bot.push_message(uid, TextSendMessage(text=msg[:4900]))


def _d(s) -> date:
    return s if isinstance(s, date) else datetime.strptime(str(s)[:10], "%Y-%m-%d").date()


def _fmt_day(d: date) -> str:
    return f"{d.month}/{d.day}（{WD[d.weekday()]}）"


def _hours(a: str, b: str) -> float:
    try:
        h1, m1 = map(int, a.split(":")); h2, m2 = map(int, b.split(":"))
        return max(0.0, (h2 * 60 + m2 - h1 * 60 - m1) / 60)
    except Exception:
        return 0.0


def _w(period: str, a: str = "", b: str = "") -> float:
    """天數：全天=1、上午/下午=0.5、其他=時數÷8"""
    if period == "全天":
        return 1.0
    if period in ("上午", "下午"):
        return 0.5
    return round(_hours(a, b) / 8, 2) if a and b else 0.0


def _label(period: str, kind: str, note: str = "", a: str = "", b: str = "") -> str:
    """例：全天休假、下午新人訓（北投教室新人訓）"""
    if kind in ("國定假日", "其他"):
        base = note or kind
        return base if period == "全天" else f"{period} {base}"
    if period == "其他":
        t = f"{a}–{b} {kind}" if a and b else kind  # 例：14:00–16:30 公出；沒填時間就只寫類型
    else:
        t = f"{period}{kind}"
    if note and note != kind:
        t += f"（{note}）"
    return t


def _ranges(days: list[date]) -> str:
    """把日期串成「12/15（二）～12/17（四）、12/21（一）」"""
    days = sorted(set(days))
    out, start, prev = [], None, None
    for d in days:
        if start is None:
            start = prev = d
            continue
        # 連續工作日（中間只隔週末也算連續）
        gap = (d - prev).days
        if gap == 1 or (prev.weekday() == 4 and gap == 3):
            prev = d
            continue
        out.append((start, prev))
        start = prev = d
    if start is not None:
        out.append((start, prev))
    return "、".join(_fmt_day(a) if a == b else f"{_fmt_day(a)}～{_fmt_day(b)}" for a, b in out)


def build_change_text(action: str, rows: list[dict]) -> str:
    head = "📅 動態表｜新增登記" if action == "add" else "🗑️ 動態表｜刪除登記"
    groups: dict[tuple, list[date]] = {}
    for r in rows:
        k = (r.get("person", ""), r.get("period", "全天"), r.get("kind", ""), (r.get("note") or "").strip(),
             r.get("start_time") or "", r.get("end_time") or "")
        groups.setdefault(k, []).append(_d(r.get("leave_date")))
    lines = []
    for (person, period, kind, note, a, b), days in groups.items():
        who = person if person != "全科" else "全科"
        n = len(set(days))
        lines.append(f"・{who}｜{_label(period, kind, note, a, b)}\n　{_ranges(days)}" + (f"　共{n}天" if n > 1 else ""))
    return head + "\n\n" + "\n".join(lines)


def build_week_text(today: date | None = None) -> str:
    today = today or datetime.now(TZ_TAIPEI).date()
    mon = today + timedelta(days=(7 - today.weekday()) % 7 or 7)  # 下週一
    fri = mon + timedelta(days=4)
    with _engine.connect() as c:
        rows = c.execute(text(
            "select person, leave_date, period, kind, coalesce(note,'') as note, "
            "coalesce(start_time,'') as st, coalesce(end_time,'') as et "
            "from public.team_leave where leave_date between :a and :b "
            "order by leave_date, case when person='全科' then 0 else 1 end, person"
        ), {"a": mon, "b": fri}).mappings().all()

    by_day: dict[date, list] = {}
    for r in rows:
        by_day.setdefault(_d(r["leave_date"]), []).append(r)

    out = [f"🗓️ 下週固收科動態（{mon.month}/{mon.day}～{fri.month}/{fri.day}）", ""]
    people = set()
    for i in range(5):
        d = mon + timedelta(days=i)
        items = by_day.get(d, [])
        out.append(f"【{_fmt_day(d)}】")
        if not items:
            out.append("　全員到齊 💪")
        full = set()
        for r in items:
            if r["person"] == "全科":
                out.append(f"　📌 {r['note'] or r['kind']}")
            else:
                people.add(r["person"])
                out.append(f"　・{r['person']} {_label(r['period'], r['kind'], r['note'], r['st'], r['et'])}")
                if r["period"] == "全天" and r["person"] not in CAP_EXEMPT:
                    full.add(r["person"])
        if len(full) >= WARN_LIMIT:
            out.append(f"　⚠️ 全天不在 {len(full)} 人，留意人力")
        out.append("")
    if not rows:
        return f"🗓️ 下週固收科動態（{mon.month}/{mon.day}～{fri.month}/{fri.day}）\n\n下週沒有人登記休假／外訓／公出，全員到齊 💪"
    # 每人小計：全天=1 天、上午/下午=半天
    tally: dict[str, dict[str, float]] = {}
    for r in rows:
        if r["person"] == "全科":
            continue
        w = _w(r["period"], r["st"], r["et"])
        tally.setdefault(r["person"], {}).setdefault(r["kind"], 0.0)
        tally[r["person"]][r["kind"]] += w
    if tally:
        def _days(x: float) -> str:
            if x == 0:
                return "數小時"
            if x == 0.5:
                return "半天"
            return f"{round(x, 1):g} 天"
        out.append("【下週小計】")
        for p_ in sorted(tally, key=lambda k: -sum(tally[k].values())):
            parts = "、".join(f"{k} {_days(v)}" for k, v in sorted(tally[p_].items(), key=lambda kv: -kv[1]))
            out.append(f"　・{p_}：{parts}")
        out.append("")
    out.append(f"下週共 {len(people)} 位同仁有排休假或外出行程" if people else "下週沒有同仁請假或外出，全員到齊 💪")
    return "\n".join(out).strip()


def build_today_text(today: date | None = None) -> str | None:
    """今天誰不在。國定假日、週末、或今天沒有任何登記 → 回 None（不發）"""
    today = today or datetime.now(TZ_TAIPEI).date()
    if today.weekday() >= 5:
        return None
    with _engine.connect() as c:
        rows = c.execute(text(
            "select person, period, kind, coalesce(note,'') as note, coalesce(start_time,'') as st, "
            "coalesce(end_time,'') as et from public.team_leave "
            "where leave_date = :d order by case when person='全科' then 0 else 1 end, "
            "case period when '全天' then 0 when '上午' then 1 when '下午' then 2 else 3 end, person"
        ), {"d": today}).mappings().all()
    if not rows or any(r["kind"] == "國定假日" for r in rows):
        return None
    out = [f"☀️ 今日人員休假狀態｜{_fmt_day(today)}", ""]
    full = set()
    for r in rows:
        if r["person"] == "全科":
            out.append(f"📌 {r['note'] or r['kind']}")
        else:
            out.append(f"・{r['person']} {_label(r['period'], r['kind'], r['note'], r['st'], r['et'])}")
            if r["period"] == "全天" and r["person"] not in CAP_EXEMPT:
                full.add(r["person"])
    if len(full) >= WARN_LIMIT:
        out.append(f"\n⚠️ 今天全天不在 {len(full)} 人，留意人力")
    return "\n".join(out)


def _push_team(msg: str) -> None:
    """推到科群組（/leave settarget 設定的地方）；沒設定就推給 Albert"""
    t = _load_targets() if _load_targets else {}
    tgt = (t or {}).get("team_leave")
    if tgt:
        api = _eln_bot if ((t or {}).get("team_leave_bot") == "eln" and _eln_bot is not None) else _bot
        api.push_message(tgt, TextSendMessage(text=msg[:4900]))
    else:
        _push(msg)


def job_team_leave_daily():
    """平日 07:05：今天有人不在才推到科群組；國定假日、沒人登記就不發"""
    try:
        msg = build_today_text()
        if msg:
            _push_team(msg)
    except Exception as e:
        print(f"[TeamLeave daily] {e}")


def job_team_leave_weekly():
    """每週日 21:00：推下週動態到科群組（/leave settarget 設定的地方）；沒設定就推給 Albert"""
    try:
        _push_team(build_week_text())
    except Exception as e:
        print(f"[TeamLeave weekly] {e}")


def _view_key() -> str:
    return os.getenv("TEAM_LEAVE_VIEW_KEY", "").strip() or _key()


def week_html() -> str:
    import html as _h
    body = _h.escape(build_week_text())
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>下週動態｜Fixed Income 辦公室</title>
<style>body{{margin:0;background:#F4F6FA;font-family:-apple-system,"PingFang TC","Noto Sans TC",sans-serif;color:#0B2545}}
.wrap{{max-width:560px;margin:0 auto;padding:22px 16px}}
.card{{background:#fff;border-radius:16px;padding:20px 18px;box-shadow:0 2px 10px rgba(11,37,69,.08);border-top:6px solid #C9A227}}
pre{{white-space:pre-wrap;font:inherit;font-size:17px;line-height:1.7;margin:0}}
.foot{{color:#8A93A3;font-size:13px;text-align:center;margin-top:14px}}</style></head>
<body><div class="wrap"><div class="card"><pre>{body}</pre></div>
<div class="foot">Fixed Income 辦公室｜要登記請到預排休假表</div></div></body></html>"""


def register(app, line_bot_api, engine, load_targets=None, eln_bot=None):
    global _engine, _bot, _load_targets, _eln_bot
    _engine, _bot, _load_targets, _eln_bot = engine, line_bot_api, load_targets, eln_bot

    @app.post("/team-leave/notify")
    async def team_leave_notify(req: Request):
        try:
            data = await req.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
        if not _key() or data.get("key") != _key():
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=403)
        rows = data.get("rows") or []
        action = data.get("action", "add")
        if rows:
            try:
                _push(build_change_text(action, rows))
            except Exception as e:
                print(f"[TeamLeave notify] {e}")
                return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=500)
        return {"ok": True}

    @app.get("/team-leave/push")
    def team_leave_push(key: str = "", which: str = "week"):
        """手動補發（例如推播額度用完那次沒發出去）：which=week 下週動態、which=today 今日狀態。只收 TEAM_LEAVE_KEY"""
        if not _key() or key != _key():
            return PlainTextResponse("unauthorized", status_code=403)
        try:
            msg = build_today_text() if which == "today" else build_week_text()
            if not msg:
                return PlainTextResponse("今天沒有人登記，不用發")
            _push_team(msg)
            return PlainTextResponse("✅ 已發送到科群組")
        except Exception as e:
            return PlainTextResponse(f"❌ 發送失敗：{str(e)[:300]}", status_code=500)

    @app.get("/team-leave/week")
    def team_leave_week(key: str = "", k: str = ""):
        """預覽下週動態。?k=查看用密碼（TEAM_LEAVE_VIEW_KEY）→ 手機版網頁，給官方帳號選單用"""
        given = k or key
        if not _view_key() or given not in (_view_key(), _key()):
            return PlainTextResponse("unauthorized", status_code=403)
        return HTMLResponse(week_html())
