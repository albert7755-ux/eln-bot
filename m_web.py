"""
m_web.py — 「愛債每一天」圖文選單用的手機網頁（2026/12/31 阿堡：理專看不懂指令，要點了就能用）

/m/hot      熱銷 TOP5（最新確認的那張圖）
/m/new      新券上架（產品代碼 WMBB+YYMM 判斷上架月份）
/m/coupon   配息前申購截止
/m/issuer   發行機構（搜尋＋清單 → 簡介＋架上債券）
"""
from html import escape as _e

C1, C2 = "#0054A6", "#00A69C"      # 富邦藍、富邦綠（近似色）

CSS = f"""
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC","Microsoft JhengHei",sans-serif;
 background:#F2F5F8;color:#1E2530;-webkit-text-size-adjust:100%}}
.hd{{background:linear-gradient(120deg,{C1},{C2});color:#fff;padding:22px 18px 18px}}
.hd h1{{font-size:22px;font-weight:700}} .hd p{{font-size:13px;opacity:.85;margin-top:4px}}
.wrap{{padding:12px 12px 40px;max-width:720px;margin:0 auto}}
.tabs{{display:flex;gap:8px;margin:4px 0 12px;overflow-x:auto}}
.tab{{flex:0 0 auto;padding:8px 14px;border-radius:20px;background:#fff;color:#44505F;font-size:14px;
 text-decoration:none;border:1px solid #DDE3EA}}
.tab.on{{background:{C1};color:#fff;border-color:{C1}}}
.card{{background:#fff;border-radius:14px;padding:14px 14px 12px;margin-bottom:10px;
 box-shadow:0 1px 3px rgba(0,30,60,.06);display:block;color:inherit;text-decoration:none}}
.nm{{font-size:17px;font-weight:700;line-height:1.35}}
.sub{{font-size:12px;color:#7A8594;margin-top:3px}}
.badge{{display:inline-block;font-size:12px;padding:2px 8px;border-radius:10px;margin-left:6px;vertical-align:2px}}
.pi{{background:#FCE4E4;color:#C0392B}} .npi{{background:#DEF4E8;color:#147846}}
.grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:8px 6px;margin-top:10px}}
.k{{font-size:11px;color:#8A94A3}} .v{{font-size:16px;font-weight:600;margin-top:1px}}
.hl{{color:{C1}}}
.due{{display:flex;align-items:center;gap:10px;margin-bottom:8px}}
.dd{{background:linear-gradient(120deg,{C1},{C2});color:#fff;border-radius:10px;padding:6px 10px;text-align:center;min-width:64px}}
.dd b{{display:block;font-size:18px}} .dd span{{font-size:11px;opacity:.9}}
.urgent{{background:#D64834}}
.sec{{font-size:15px;font-weight:700;color:#44505F;margin:18px 4px 8px}}
.flt{{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin:0 0 12px}}
.flt select{{font-size:15px;padding:9px 8px;border-radius:10px;border:1px solid #CFD8E2;background:#fff;color:#1E2530}}
.more{{background:#fff;border:1px solid #DDE3EA;border-radius:12px;margin:0 0 10px}}
.more summary{{padding:11px 14px;font-size:15px;font-weight:600;color:{C1};cursor:pointer;list-style:none}}
.more summary::-webkit-details-marker{{display:none}} .more summary::after{{content:' ▾'}} .more[open] summary::after{{content:' ▴'}}
.more summary b{{background:{C1};color:#fff;border-radius:10px;font-size:12px;padding:1px 7px;margin-left:6px}}
.mg{{display:grid;grid-template-columns:1fr 1fr;gap:10px 8px;padding:0 12px 12px}}
.mf{{display:flex;flex-direction:column;gap:4px;font-size:12px;color:#7A8594}}
.mf select{{font-size:15px;padding:9px 6px;border-radius:10px;border:1px solid #CFD8E2;background:#fff;color:#1E2530;width:100%}}
.bar{{display:flex;align-items:flex-end;gap:10px;margin:0 0 6px}} .sortf{{flex:1}}
.clr{{font-size:14px;color:#7A8594;padding:10px 4px;white-space:nowrap}}
.rk{{display:flex;gap:12px;align-items:flex-start;margin-bottom:10px}}
.rn{{min-width:40px;height:40px;border-radius:50%;background:#E6ECF2;color:#44505F;font-size:19px;font-weight:700;
 display:flex;align-items:center;justify-content:center}}
.rn.r1{{background:linear-gradient(120deg,{C1},{C2});color:#fff}}
.dchips{{display:flex;flex-wrap:wrap;gap:5px;margin-top:5px}}
.dchip{{font-size:12px;background:#F0F3F7;color:#5A6676;border-radius:8px;padding:2px 7px}}
.dchip.d1{{background:#FFF1D6;color:#A86A00;font-weight:600}}
.chips2{{display:flex;flex-wrap:wrap;gap:6px;margin-top:9px}}
.c2{{font-size:12px;border-radius:8px;padding:3px 8px;font-weight:600}}
.c-b{{background:#E3EEFB;color:#0054A6}} .c-g{{background:#EEF1F4;color:#4A5563}}
.c-o{{background:#FFF1D6;color:#A86A00}} .c-r{{background:#FCE4E4;color:#C0392B}}
.rmk{{margin-top:9px;border-top:1px dashed #E1E6EC;padding-top:7px}}
.rmk summary{{font-size:13px;color:#0054A6;cursor:pointer}}
.rmk div{{font-size:13px;line-height:1.65;color:#44505F;margin-top:6px}}
.srch{{display:flex;gap:8px;margin:4px 0 12px}}
.srch input{{flex:1;font-size:16px;padding:11px 14px;border-radius:12px;border:1px solid #CFD8E2;outline:none}}
.srch button{{font-size:16px;padding:0 18px;border-radius:12px;border:0;background:{C1};color:#fff}}
.chips{{display:flex;flex-wrap:wrap;gap:8px}}
.chip{{background:#fff;border:1px solid #DDE3EA;border-radius:18px;padding:7px 12px;font-size:14px;
 color:#1E2530;text-decoration:none}} .chip i{{font-style:normal;color:#8A94A3;font-size:12px;margin-left:4px}}
.intro{{background:#fff;border-radius:14px;padding:14px;font-size:15px;line-height:1.7;margin-bottom:12px;
 border-left:4px solid {C2}}}
.empty{{text-align:center;color:#8A94A3;padding:50px 10px;font-size:15px;line-height:1.8}}
.hot img{{width:100%;border-radius:14px;display:block;box-shadow:0 2px 8px rgba(0,30,60,.12)}}
.ft{{text-align:center;color:#9AA4B2;font-size:12px;margin-top:20px;line-height:1.6}}
.wm{{position:fixed;left:0;top:0;right:0;bottom:0;pointer-events:none;z-index:50;background-repeat:repeat;background-image:url("data:image/svg+xml;charset=utf-8,%3Csvg%20xmlns%3D%22http%3A//www.w3.org/2000/svg%22%20width%3D%22220%22%20height%3D%22140%22%3E%3Ctext%20x%3D%22110%22%20y%3D%2278%22%20text-anchor%3D%22middle%22%20transform%3D%22rotate%28-28%20110%2070%29%22%20font-family%3D%22Noto%20Sans%20TC%2CPingFang%20TC%2CMicrosoft%20JhengHei%2Csans-serif%22%20font-size%3D%2213%22%20font-weight%3D%22700%22%20fill%3D%22rgba%28110%2C120%2C140%2C0.16%29%22%3E%E5%83%85%E4%BE%9B%E5%85%A7%E9%83%A8%E6%95%99%E8%82%B2%E8%A8%93%E7%B7%B4%E4%BD%BF%E7%94%A8%3C/text%3E%3C/svg%3E")}}
.back{{color:#fff;text-decoration:none;font-size:14px;opacity:.9;display:inline-block;margin-bottom:6px}}
"""


def _page(title, sub, body, back=""):
    bk = f'<a class="back" href="{_e(back)}">‹ 返回</a>' if back else ""
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">'
            f'<title>{_e(title)}</title><style>{CSS}</style></head><body>'
            f'<div class="hd">{bk}<h1>{_e(title)}</h1><p>{_e(sub)}</p></div>'
            f'<div class="wrap">{body}<div class="ft">※ 僅供內部教育訓練使用・請勿外流・非投資建議<br>價格與殖利率以總行當日報價檔為準</div></div>'
            f'<div class="wm"></div></body></html>')


def login_page(msg=""):
    body = (f'<form class="srch" method="get"><input name="token" type="password" placeholder="請輸入密碼">'
            f'<button>進入</button></form>'
            + (f'<div class="empty">{_e(msg)}</div>' if msg else ""))
    return _page("愛債每一天", "第一次使用請輸入密碼，之後會自動記住", body)


def _v(x, suf=""):
    s = "" if x is None else str(x).strip()
    if s in ("", "None", "#N/A", "#VALUE!", "0", "nan"):
        return "—"
    return s + suf


def _num(x, nd=2, suf=""):
    try:
        return f"{float(x):.{nd}f}{suf}"
    except (TypeError, ValueError):
        return _v(x, suf)


def _badge(tag):
    if "專投" in (tag or ""):
        return '<span class="badge pi">專投券</span>'
    if tag in ("一般", "非專投"):
        return '<span class="badge npi">非專投券</span>'
    return ""


import re as _re

_CALL_RE = _re.compile(r"(\d{4}/\d{1,2}/\d{1,2})\s*[\(（]?含?[\)）]?\s*起[^\n。]{0,30}?(買回|贖回)")


def remark_chips(b):
    """從報價檔『備註』『順位』『風險等級』整理成小標籤:[(文字, 樣式)]"""
    rm = str(b.get("remark") or "")
    up = rm.upper().replace("－", "-").replace(" ", "")
    out = []
    rk = str(b.get("risk") or "").strip().upper()
    if _re.fullmatch(r"P\d", rk):
        out.append((f"風險等級 {rk}", "c-g"))
    sn = str(b.get("seniority") or "").strip()
    if sn and sn not in ("None", "nan"):
        out.append((sn, "c-r" if "次" in sn else "c-g"))
    if "W-8" in up or "W8BEN" in up:
        out.append(("需 W-8BEN", "c-b"))
    if "MAKEWHOLE" in up:
        out.append(("Make Whole Call", "c-g"))
    m = _CALL_RE.search(rm)
    if m:
        out.append((f"{m.group(1)} 起可提前買回", "c-o"))
    elif "提前買回" in rm or "提前贖回" in rm:
        out.append(("可提前買回", "c-o"))
    if "浮動" in rm or "SOFR" in up or "LIBOR" in up:
        out.append(("含浮動利率", "c-o"))
    if "步階" in rm or len(_re.findall(r"為固定利率|票息為|利率為", rm)) >= 2:
        out.append(("步階利率", "c-o"))
    for k, lab, st in (("TLAC", "TLAC", "c-r"), ("永續", "永續債", "c-r"), ("高資產", "限高資產客戶", "c-r"),
                       ("日本人", "不售日本人", "c-g")):
        if k in rm:
            out.append((lab, st))
    return out


def bond_card(b, tag="", extra_top=""):
    """b 是 read_bonds 的一筆"""
    mat = f"{b['maturity']:%Y/%m/%d}" if b.get("maturity") else "—"
    cpn = b.get("coupon")
    try:
        cpn_s = "零息" if float(cpn) == 0 else f"{float(cpn):g}%"
    except (TypeError, ValueError):
        cpn_s = _v(cpn)
    rt = " / ".join(x for x in str(b.get("ratings") or "").split(" / ")
                    if x and x.upper() not in ("N/A", "NA", "NONE", "NR"))
    pxd = f'（{b["px_date"]:%m/%d}）' if b.get("px_date") else ""
    chips = remark_chips(b)
    rmk = str(b.get("remark") or "").strip()
    return (f'<div class="card">{extra_top}'
            f'<div class="nm">{_e(str(b.get("name") or ""))}{_badge(tag)}</div>'
            f'<div class="sub">{_e(str(b.get("ccy") or ""))}　{_e(str(b.get("code") or ""))}　{_e(str(b.get("isin") or ""))}</div>'
            f'<div class="grid">'
            f'<div><div class="k">票面</div><div class="v">{_e(cpn_s)}</div></div>'
            f'<div><div class="k">配息</div><div class="v">{_e(_v(b.get("freq")))}</div></div>'
            f'<div><div class="k">到期日</div><div class="v">{mat}</div></div>'
            f'<div><div class="k">Offer{pxd}</div>'
            f'<div class="v">{_e(_num(b.get("offer")))}</div></div>'
            f'<div><div class="k">YTM</div><div class="v hl">{_e(_v(b.get("ytm_disp") or b.get("ytm")))}</div></div>'
            f'<div><div class="k">最低申購</div><div class="v">{_e(_v(b.get("min_amt")))}</div></div>'
            f'</div>'
            + (f'<div class="sub" style="margin-top:8px">評等 {_e(rt)}</div>' if rt else "")
            + (f'<div class="chips2">' + "".join(f'<span class="c2 {st}">{_e(t)}</span>' for t, st in chips) + '</div>'
               if chips else "")
            + (f'<div class="sub" style="margin-top:4px;color:#B26B00">⚠️ 今日總行未報價，Offer／YTM 為 {b["px_date"]:%m/%d} 報價</div>'
               if b.get("px_date") else "")
            + (f'<details class="rmk"><summary>看備註全文</summary><div>{_e(rmk).replace(chr(10), "<br>")}</div></details>'
               if rmk else "")
            + '</div>')


# ── 熱銷排行（2027/01/01:改成多日累積排行,銷量只用來排序、不顯示）──
def rank_page(items, n, use_amount, dates):
    tabs = "".join(f'<a class="tab{" on" if d == n else ""}" href="?n={d}">{lab}</a>'
                   for d, lab in ((5, "近 5 個交易日"), (10, "近 10 個交易日")))
    if not items:
        return _page("熱銷排行", "本行海外債銷售排行", f'<div class="tabs">{tabs}</div>'
                     '<div class="empty">還沒有熱銷資料</div>')
    rng = f"{dates[-1]:%m/%d}～{dates[0]:%m/%d} 成交" if dates else ""
    how = ("依這段期間的銷量加總排序" if use_amount
           else "依每天名次計分排序（第 1 名 5 分、第 2 名 4 分…第 5 名 1 分）")
    cards = []
    for k, it in enumerate(items, 1):
        chips = "".join(f'<span class="dchip{" d1" if r == 1 else ""}">{d:%m/%d} 第{r}</span>'
                        for d, r in it["days"])
        top = (f'<div class="rk"><div class="rn{" r1" if k <= 3 else ""}">{k}</div>'
               f'<div><div style="font-weight:700">上榜 {len(it["days"])} 天</div>'
               f'<div class="dchips">{chips}</div></div></div>')
        if it.get("bond"):
            cards.append(bond_card(it["bond"], it.get("tag", ""), top))
        else:
            cards.append(f'<div class="card">{top}<div class="nm">{_e(it["name"])}</div>'
                         f'<div class="sub">目前報價檔找不到這檔，條件請洽總行</div></div>')
    body = (f'<div class="tabs">{tabs}</div><div class="sub" style="margin:0 4px 10px">{_e(rng)}・{_e(how)}</div>'
            + "".join(cards))
    return _page("熱銷排行", "哪幾檔一直有人買？看這段期間的累積排行", body)


# ── 新券上架 ──
def new_page(groups):
    """groups: [(label, [(bond, tag), ...]), ...]"""
    if not any(bl for _, bl in groups):
        return _page("新券上架", "近兩個月本行新上架海外債", '<div class="empty">最近沒有新上架的債券</div>')
    body = ""
    for label, bl in groups:
        if not bl:
            continue
        body += f'<div class="sec">{_e(label)}（{len(bl)} 檔）</div>'
        body += "".join(bond_card(b, t) for b, t in bl)
    return _page("新券上架", "依上架月份排列，新的在上面", body)


# ── 配息截止 ──
def coupon_page(alerts, days, total_by_days):
    tabs = "".join(
        f'<a class="tab{" on" if d == days else ""}" href="?days={d}">{lab}'
        f'{"" if total_by_days.get(d) is None else f"（{total_by_days[d]}）"}</a>'
        for d, lab in ((3, "3天內"), (7, "7天內"), (14, "14天內")))
    if not alerts:
        body = f'<div class="tabs">{tabs}</div><div class="empty">這段期間沒有配息前要截止的債券</div>'
    else:
        cards = []
        for a in alerts:
            dl = a["days_left"]
            urgent = " urgent" if dl <= 1 else ""
            when = "今天截止" if dl == 0 else ("明天截止" if dl == 1 else f"{dl} 天後截止")
            top = (f'<div class="due"><div class="dd{urgent}"><b>{a["last_trade"]:%m/%d}</b><span>最晚下單</span></div>'
                   f'<div><div style="font-weight:700">{when}</div>'
                   f'<div class="sub">配息日 {a["coupon_date"]:%m/%d}　T+{a["lag"]} 交割'
                   f'{"　⚠️遇假日提前" if a.get("holiday_shift") else ""}</div></div></div>')
            cards.append(bond_card(a, a.get("_tag", ""), top))
        body = f'<div class="tabs">{tabs}</div>' + "".join(cards)
    return _page("配息截止", "在最晚下單日前申購，就能領到這一期配息", body)


# ── 發行機構 ──
def issuer_index(kw, hits, popular):
    form = (f'<form class="srch" method="get"><input name="q" value="{_e(kw)}" '
            f'placeholder="輸入機構或債券名稱，例：蘋果、高盛"><button>搜尋</button></form>')
    if kw:
        if not hits:
            body = form + f'<div class="empty">找不到「{_e(kw)}」<br>換個關鍵字試試，例如只打「摩根」</div>'
        else:
            body = form + '<div class="chips">' + "".join(
                f'<a class="chip" href="?name={_e(i)}">{_e(i)}<i>{n} 檔</i></a>' for i, n in hits) + '</div>'
    else:
        body = form + '<div class="sec">架上機構（依檔數排序）</div><div class="chips">' + "".join(
            f'<a class="chip" href="?name={_e(i)}">{_e(i)}<i>{n}</i></a>' for i, n in popular) + '</div>'
    return _page("發行機構", "點機構名稱，看簡介和本行架上的債券", body)


def issuer_detail(iss, cards, intro):
    body = (f'<div class="intro">{_e(intro)}</div>' if intro else "") + \
           f'<div class="sec">本行架上 {len(cards)} 檔</div>' + "".join(bond_card(b, t) for b, t in cards)
    return _page(iss, "發行機構簡介與架上債券", body, back="/m/issuer")


# ── 查報價 ──
QUOTE_MORE = [
    ("pi", "客戶類型", [("", "全部"), ("npi", "非專投"), ("pi", "專投券")]),
    ("freq", "配息頻率", [("", "全部"), ("月", "月配"), ("季", "季配"), ("半年", "半年配"), ("年", "年配"), ("zero", "零息")]),
    ("rt", "信用評等", [("", "不限"), ("10", "投資等級（BBB- 以上）"), ("7", "A- 以上"), ("4", "AA- 以上")]),
    ("snr", "債券順位", [("", "全部"), ("senior", "優先順位"), ("sub", "次順位"), ("gov", "主權債（政府公債）")]),
    ("px", "價格", [("", "不限"), ("disc", "折價（低於 100）"), ("prem", "溢價（100 以上）")]),
    ("w8", "W-8BEN", [("", "不限"), ("no", "不需 W-8BEN"), ("yes", "需 W-8BEN")]),
    ("call", "提前買回", [("", "不限"), ("no", "不可提前買回"), ("yes", "可提前買回")]),
    ("amt", "最低申購", [("", "不限"), ("10000", "1 萬以下"), ("50000", "5 萬以下")]),
]
QUOTE_SORT = [("", "殖利率 高→低"), ("mat", "到期日 近→遠"), ("px", "價格 低→高"), ("cpn", "票面 高→低")]


def quote_page(rows, total, p, mtime):
    def opt(name, choices, auto=True):
        oc = ' onchange="this.form.submit()"' if auto else ""
        return (f'<select name="{name}"{oc}>' + "".join(
            f'<option value="{_e(v)}"{" selected" if p.get(name, "") == v else ""}>{_e(t)}</option>'
            for v, t in choices) + '</select>')
    n_more = sum(1 for k, _, _ in QUOTE_MORE if p.get(k))
    more = "".join(f'<label class="mf"><span>{_e(lab)}</span>{opt(k, ch)}</label>' for k, lab, ch in QUOTE_MORE)
    form = (f'<form method="get"><div class="srch"><input name="kw" value="{_e(p.get("kw", ""))}" '
            f'placeholder="機構、債券名稱、ISIN 或代碼"><button>查詢</button></div><div class="flt">'
            + opt("ccy", [("", "全部幣別"), ("USD", "美元"), ("AUD", "澳幣"), ("EUR", "歐元"), ("CNH", "人民幣")])
            + opt("yr", [("", "全部年期"), ("0-3", "3年內"), ("3-7", "3～7年"), ("7-15", "7～15年"), ("15-99", "15年以上")])
            + opt("ytm", [("", "殖利率不限"), ("4", "4% 以上"), ("5", "5% 以上"), ("6", "6% 以上")])
            + f'</div><details class="more"{" open" if n_more else ""}><summary>更多篩選'
            + (f'<b>{n_more}</b>' if n_more else "") + f'</summary><div class="mg">{more}</div></details>'
            + f'<div class="bar"><label class="mf sortf"><span>排序</span>{opt("sort", QUOTE_SORT)}</label>'
            + '<a class="clr" href="?">清除條件</a></div></form>')
    sort_lab = dict(QUOTE_SORT).get(p.get("sort", ""), "")
    if not rows:
        body = form + '<div class="empty">找不到符合條件的債券<br>試試放寬條件，或按「清除條件」</div>'
    else:
        extra = f'<div class="empty" style="padding:10px">只顯示前 {len(rows)} 檔，請加條件縮小範圍</div>' if total > len(rows) else ""
        body = form + f'<div class="sec">共 {total} 檔（{_e(sort_lab)}）</div>' + "".join(bond_card(b, t) for b, t in rows) + extra
    return _page("查報價", f"報價更新：{mtime}", body)
