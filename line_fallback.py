"""
line_fallback.py — 主帳號（Albert Claw Bot）推播額度用完時，自動改用另一支帳號發

做法：
1. install()：把 linebot 的 LineBotApi.push_message 包一層。
   用「主帳號」推播時，如果 LINE 回 429（額度用完 / 太頻繁），
   就自動改用另一支帳號（AGENT_LINE_CHANNEL_ACCESS_TOKEN）再送一次。
   整個程式（含其他模組自己 new 的 LineBotApi）都適用，因為改的是同一個類別。
2. push_raw()：給直接用 requests 打 LINE API 的地方用（債券日報、財經日報），一樣有備援。

環境變數：
  PUSH_VIA_AGENT=1        → 一律先用另一支帳號發（主帳號額度見底時，省掉每次先失敗一次）
  ALBERT_AGENT_USER_ID    → 阿堡在另一支帳號的 LINE ID。兩支帳號不在同一個 Provider 時
                            ID 會不同，要在另一支帳號私訊打 /myid 取得後填進 Render。
"""
import os
import requests

PUSH_URL = "https://api.line.me/v2/bot/message/push"


def _main_token():
    return os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")


def _agent_token():
    return os.getenv("AGENT_LINE_CHANNEL_ACCESS_TOKEN", "")


def _prefer_agent():
    return os.getenv("PUSH_VIA_AGENT", "").strip().lower() in ("1", "true", "yes", "on")


def map_to(to: str) -> str:
    """發給阿堡時，換成阿堡在另一支帳號的 ID（有設定才換）"""
    albert = os.getenv("LINE_USER_ID", "")
    alt = os.getenv("ALBERT_AGENT_USER_ID", "").strip()
    if alt and albert and to == albert:
        return alt
    return to


_agent_api = None


def _get_agent_api():
    global _agent_api
    if _agent_api is None and _agent_token():
        from linebot import LineBotApi
        _agent_api = LineBotApi(_agent_token())
    return _agent_api


def install():
    from linebot import LineBotApi
    from linebot.exceptions import LineBotApiError
    if getattr(LineBotApi.push_message, "_fallback_installed", False):
        return
    orig = LineBotApi.push_message

    def push_message(self, to, messages, *args, **kwargs):
        is_main = bool(_main_token()) and (self.headers or {}).get("Authorization") == f"Bearer {_main_token()}"
        agent = _get_agent_api() if is_main else None
        if is_main and agent is not None and _prefer_agent():
            try:
                return orig(agent, map_to(to), messages, *args, **kwargs)
            except LineBotApiError as e:
                print(f"[LineFallback] 另一支帳號發送失敗,改回主帳號: {e.status_code}")
                return orig(self, to, messages, *args, **kwargs)
        try:
            return orig(self, to, messages, *args, **kwargs)
        except LineBotApiError as e:
            if is_main and agent is not None and e.status_code == 429:
                print(f"[LineFallback] 主帳號 429(額度用完),改用另一支帳號發給 {str(to)[:8]}…")
                return orig(agent, map_to(to), messages, *args, **kwargs)
            raise

    push_message._fallback_installed = True
    LineBotApi.push_message = push_message


def push_raw(to: str, messages: list, token: str = "") -> requests.Response:
    """直接打 LINE push API(給用 requests 的舊程式用),主帳號 429 時改用另一支帳號"""
    token = token or _main_token()
    is_main = token == _main_token()

    def _post(tok, target):
        return requests.post(PUSH_URL, json={"to": target, "messages": messages}, timeout=20,
                             headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})

    if is_main and _agent_token() and _prefer_agent():
        r = _post(_agent_token(), map_to(to))
        if r.status_code == 200:
            return r
        print(f"[LineFallback] 另一支帳號發送失敗({r.status_code}),改回主帳號")
        return _post(token, to)
    r = _post(token, to)
    if r.status_code == 429 and is_main and _agent_token():
        print(f"[LineFallback] 主帳號 429(額度用完),改用另一支帳號發給 {str(to)[:8]}…")
        r = _post(_agent_token(), map_to(to))
    return r
