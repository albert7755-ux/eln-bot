"""知識島每週換密碼（2026/12/14）

流程：
- 週日 20:00：龍蝦私訊阿堡「明天要換成 ○○○○」（先挑好一組好記的密碼存成待換）
- 阿堡可以回：/island pw 1234（改成自己指定的）、/island pw skip（這週不換）、/island pw（看待換的是哪組）
- 週一 07:30：把島的密碼換成待換的那組，發到 /island setgroup 設定的群組，並私訊阿堡確認

需要 Render 環境變數：
- ISLAND_SB_URL：群島 Supabase 網址（留言通知已在用）
- ISLAND_SB_SERVICE_KEY：群島 Supabase 的 service_role key（只有它能改 island_settings；不碰龍蝦自己的資料庫）
"""
import hashlib
import json
import os
import random
from datetime import datetime, timezone

import requests

PW_SALT = "bond-islands-pw:"
ISLAND_URL = os.getenv("ISLAND_APP_URL", "https://bond-islands-app-o5w4gswyhgsjuuyj8yj5kc.streamlit.app/")

# 好記好打的密碼：先用第一組，用完（近 12 週都用過）才用第二組
EASY_1 = [d * 4 for d in "0123456789"] + ["1234", "2345", "3456", "4567", "5678", "6789",
                                          "4321", "8765", "9876", "2468", "1357"]
EASY_2 = ["1122", "3344", "5566", "7788", "9900", "1212", "3434", "5656", "7878", "9090",
          "1100", "2200", "3300", "1010", "2020", "6688", "8899"]
KEEP_WEEKS = 12


def _h(pw: str) -> str:
    return hashlib.sha256((PW_SALT + pw).encode()).hexdigest()


def _sb():
    url = os.getenv("ISLAND_SB_URL", "").strip().rstrip("/")
    key = os.getenv("ISLAND_SB_SERVICE_KEY", "").strip()
    if not url or not key:
        return None, None
    return url, {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _get(key: str) -> str:
    url, head = _sb()
    if not url:
        raise RuntimeError("Render 還沒設定 ISLAND_SB_SERVICE_KEY")
    r = requests.get(f"{url}/rest/v1/island_settings", params={"select": "value", "key": f"eq.{key}"},
                     headers=head, timeout=15)
    r.raise_for_status()
    rows = r.json()
    return rows[0]["value"] if rows else ""


def _set(key: str, value: str):
    url, head = _sb()
    if not url:
        raise RuntimeError("Render 還沒設定 ISLAND_SB_SERVICE_KEY")
    r = requests.post(f"{url}/rest/v1/island_settings?on_conflict=key",
                      headers={**head, "Prefer": "resolution=merge-duplicates,return=minimal"},
                      json={"key": key, "value": value, "updated_at": datetime.now(timezone.utc).isoformat()}, timeout=15)
    r.raise_for_status()


def _history() -> list:
    try:
        return json.loads(_get("pw_history") or "[]")
    except Exception:
        return []


def pick_easy() -> str:
    used = set(_history()[-KEEP_WEEKS:])
    for pool in (EASY_1, EASY_2):
        free = [p for p in pool if _h(p) not in used]
        if free:
            return random.choice(free)
    return random.choice(EASY_1)


def get_pending() -> str:
    return (_get("pw_pending") or "").strip()


def set_pending(pw: str):
    _set("pw_pending", pw)


def valid_pw(pw: str) -> bool:
    return pw.isdigit() and 4 <= len(pw) <= 8


def rotate() -> str:
    """把島的密碼換成待換的那組，回傳新密碼；待換是 skip 就回傳空字串。"""
    pw = get_pending() or pick_easy()
    if pw == "skip":
        set_pending("")
        return ""
    _set("portal_pw_sha256", _h(pw))
    set_pending("")
    hist = _history() + [_h(pw)]
    _set("pw_history", json.dumps(hist[-KEEP_WEEKS * 2:]))
    return pw


def preview_text(pw: str, has_group: bool) -> str:
    where = "發到你設定的群組" if has_group else "私訊給你（還沒設定群組：到群裡打 /island setgroup）"
    return (f"📅 明天（週一）07:30 知識島要換密碼囉！\n\n🔑 新密碼：{pw}\n\n"
            f"換好後我會{where}。\n\n"
            "想改別組 → 回 /island pw 1234\n這週不換 → 回 /island pw skip")


def group_text(pw: str) -> str:
    return (f"🔑 本週知識島密碼：{pw}\n\n"
            f"👉 {ISLAND_URL}\n\n"
            "密碼每週一更新，請勿轉傳給行外人士🙏\n※ 僅供內部教育訓練使用")
