"""Telegram alerts on changes since the previous run.

- a new 'entry signal' (tier 3) name in the Claude composite pick (US / KR)
- a held name that falls below its first stop, trailing stop (50-day / 20-day low) or 200-day line
- a held name whose composite verdict turns to buy-side or to downtrend

State lives in <site>/data/alert_state.json and is read back from the deployed site next run.
Needs repo secrets TELEGRAM_TOKEN and TELEGRAM_CHAT_ID; without them only the state is written.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

OUT = sys.argv[1] if len(sys.argv) > 1 else "site"
PREV = os.environ.get("PREV_URL", "").rstrip("/")
TOKEN, CHAT = os.environ.get("TELEGRAM_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
RANK = {"ok": 0, "s1": 1, "s2": 2, "tr": 3, "s0": 4, "ex": 5}
LINE = {"s1": "1차 손절선(−5%)", "s2": "2차 손절선(−8%)", "s0": "3차 손절선(−12%)", "tr": "이익 보호선(고점 −20%)", "ex": "200일선"}
ACT = {"s1": "1/3 정리", "s2": "1/3 더 정리", "s0": "남은 물량 전부 정리", "tr": "남은 물량 정리"}
VERD = {"buy": "매수 조건 충족", "hold": "추세 양호", "weak": "하락 추세", "sell": "회피 조건", "mixed": "방향 혼조"}


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def prev_state():
    if not PREV:
        return None
    try:
        with urllib.request.urlopen(f"{PREV}/alert_state.json?t={int(time.time())}", timeout=20) as r:
            return json.load(r)
    except Exception as e:
        print("no previous alert state:", e)
        return None


def send(text):
    if not (TOKEN and CHAT):
        print("telegram not configured; message:\n" + text)
        return
    body = urllib.parse.urlencode({"chat_id": CHAT, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/sendMessage", body, timeout=20).read()
        return True
    except Exception as e:
        print("telegram send failed:", str(e).replace(TOKEN, "***"))
        return False


def money(v, krw):
    return f"₩{round(v):,}" if krw else f"${v:,.2f}"


def main():
    d = os.path.join(OUT, "data")
    sig, scr, mk, pf = load(f"{d}/signals.json"), load(f"{d}/screen.json"), load(f"{d}/market.json"), load("app/data/portfolio.json")
    fund = load(f"{d}/fund.json")
    items, quotes = sig.get("items", {}), mk.get("quotes", {})

    picks = {}
    for m in ("us", "kr"):
        for x in ((scr.get("m", {}).get(m) or {}).get("pick") or {}).get("buy", []):
            if x.get("tier") == 3:
                picks[x["t"]] = {"n": x["n"], "m": m, "px": x["px"], "lv": x.get("lv")}

    hps = {}
    for m in ("us", "kr"):
        for x in ((scr.get("m", {}).get(m) or {}).get("pick") or {}).get("hp", []):
            hps[x["t"]] = {"n": x["n"], "m": m, "px": x["px"], "tp": x["tp"], "sl": x["sl"]}

    lots = {}
    for h in pf.get("holdings", []):
        q, a = float(h.get("qty") or 0), float(h.get("avg") or 0)
        x = lots.setdefault(h["tk"], {"n": h.get("name", h["tk"]), "q": 0.0, "v": 0.0})
        x["q"] += q
        x["v"] += q * a
    hold = {}
    for tk, x in lots.items():
        ev = items.get(tk)
        if not ev or not ev.get("lv") or not x["q"]:
            continue
        lv, avg = ev["lv"], x["v"] / x["q"]
        cur = (quotes.get(tk) or {}).get("last") or ev["px"]
        krw = (quotes.get(tk) or {}).get("cur") == "KRW" or (len(tk) == 6 and tk[0].isdigit())
        # 3-step stop from the average cost (−5/−8/−12%, 1/3 each) + profit guard 20% below the high (pickscale.json);
        # the buy date is unknown, so the high is the 52-week high (never below the average cost)
        peak = max(avg, cur, ev["px"] / (1 + ev["dd52"] / 100) if ev.get("dd52") is not None else 0)
        lines = {"s1": avg * 0.95, "s2": avg * 0.92, "s0": avg * 0.88, "tr": peak * 0.8}
        st = ("s0" if cur < lines["s0"] else "tr" if cur < lines["tr"] else "s2" if cur < lines["s2"]
              else "s1" if cur < lines["s1"] else "ok")
        up = 2 if cur >= avg * 1.30 else 1 if cur >= avg * 1.15 else 0  # take-profit steps (+15% / +30%, 1/3 each)
        hold[tk] = {"n": x["n"], "st": st, "up": up, "avg": avg, "v": (ev.get("cp") or {}).get("v"), "cur": cur, "lines": lines, "krw": krw}

    prev = prev_state()
    today = (datetime.now(timezone.utc) + timedelta(hours=9)).date().isoformat()
    ph = (prev or {}).get("hold", {})
    # a line alert fires once per day per level, so prices hovering around a line don't repeat it
    mx = {k: (o.get("mx", 0) if o.get("day") == today else 0) for k, o in ph.items()}
    regs = {m: ((scr.get("m", {}).get(m) or {}).get("regime") or {}) for m in ("us", "kr")}
    gates = {m: ((scr.get("m", {}).get(m) or {}).get("gate") or {}) for m in ("us", "kr")}
    off = {m for m, g in gates.items() if g.get("on") is False}
    picks = {t: p for t, p in picks.items() if p["m"] not in off}
    hps = {t: p for t, p in hps.items() if p["m"] not in off}
    # price lines drawn in the app (app/data/lines.json): alert when the price crosses a line
    plines = load("app/data/sync.json").get("lines", [])
    pln, ln_msgs, now_iso = (prev or {}).get("ln") or {}, [], datetime.now(timezone.utc).isoformat(timespec="seconds")
    new_ln = {}
    for x in plines:
        try:
            lvl = float(x["p"])
        except (KeyError, TypeError, ValueError):
            continue
        src = (quotes.get(x["tk"]) or {}) if x.get("kind") == "q" else ((mk.get("items") or {}).get(x["tk"]) or {})
        px = src.get("last")
        if not px or not lvl:
            if x["id"] in pln:
                new_ln[x["id"]] = pln[x["id"]]
            continue
        side = 1 if px >= lvl else -1
        o = pln.get(x["id"])
        rec = {"s": side, "p": lvl, "at": (o or {}).get("at")}
        # first sighting (or the line was moved) only records the side; a later flip is a cross
        recent = o and o.get("at") and (datetime.now(timezone.utc) - datetime.fromisoformat(o["at"])).total_seconds() < 3 * 3600
        if o and o.get("p") == lvl and o.get("s") != side and not recent:
            krw = src.get("cur") == "KRW" or (len(x["tk"]) == 6 and x["tk"][0].isdigit())
            gap = (px / lvl - 1) * 100
            lab = x.get("lab") or "가격선"
            if not x.get("name") or x.get("name") == x["tk"]:  # older lines carry only the code
                x["name"] = (lots.get(x["tk"]) or {}).get("n") or (items.get(x["tk"]) or {}).get("n") or x["tk"]
            fm = (lambda v: money(v, krw)) if x.get("kind") == "q" else (lambda v: f"{v:,.2f}")
            ln_msgs.append(f"{'🔺' if side > 0 else '🔻'} <b>{x.get('name') or x['tk']}</b> {lab} {fm(lvl)} "
                           f"{'돌파' if side > 0 else '이탈'}\n현재 {fm(px)} ({gap:+.1f}%)")
            rec["at"] = now_iso
        new_ln[x["id"]] = rec
    state = {"ln": new_ln, "lt": (prev or {}).get("lt"), "ltMonth": (prev or {}).get("ltMonth"), "cp": (prev or {}).get("cp") or {},
             "picks": sorted(picks), "hp": sorted(hps), "gate": {m: g.get("on") for m, g in gates.items()}, "regime": {m: r.get("label") for m, r in regs.items()},
             "tg_ok": bool((prev or {}).get("tg_ok")),
             "hold": {k: {"st": v["st"], "v": v["v"], "day": today, "mx": max(mx.get(k, 0), RANK[v["st"]]),
                          "up": max(v["up"], (ph.get(k) or {}).get("up", 0)) if v["up"] else 0} for k, v in hold.items()}}
    os.makedirs(d, exist_ok=True)
    with open(f"{d}/alert_state.json", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)

    if prev is None or (TOKEN and CHAT and not prev.get("tg_ok")):
        if TOKEN and CHAT and send(f"✅ 포트폴리오 알림이 연결됐어요.\n지금 진입 신호 {len(picks)}종목 · 보유 {len(hold)}종목을 지켜보고 있어요."):
            state["tg_ok"] = True
            with open(f"{d}/alert_state.json", "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False)
        return

    msgs = list(ln_msgs)
    for m, g in gates.items():
        old, now = (prev.get("gate") or {}).get(m), g.get("on")
        if old is not None and now is not None and old != now:
            mk_ = "미국" if m == "us" else "한국"
            msgs.append(("🟢 <b>" + mk_ + " 신규 매수 허용</b>" if now else "⛔ <b>" + mk_ + " 신규 매수 중단</b>")
                        + f"\n{g.get('rule')} {'충족' if now else '미충족'} · 보유 종목은 손절선을 지켜 주세요")
    RG = {"strong": "강세", "neutral": "중립", "weak": "약세"}
    for m, r in regs.items():
        old, now = (prev.get("regime") or {}).get(m), r.get("label")
        if False and old and now and old != now:
            mk_ = "미국" if m == "us" else "한국"
            tip = {"strong": "신규 매수 정상 진행", "neutral": "선별 매수 · 비중 줄이기", "weak": "신규 매수 보류 · 손절선 엄수"}[now]
            msgs.append(f"{'🟢' if now == 'strong' else '🔵' if now == 'weak' else '⚪'} <b>{mk_} 시장 국면 {RG[old]} → {RG[now]}</b>\n200일선 위 종목 {r.get('b200')}% · {tip}")
    for t, h in hold.items():
        old = ph.get(t, {})
        if RANK[h["st"]] > mx.get(t, 0) and RANK[h["st"]] > RANK.get(old.get("st", "ok"), 0):
            ln = h["lines"][h["st"]]
            msgs.append(f"🔵 <b>{LINE[h['st']]} 이탈</b> {h['n']} ({t}) — {ACT[h['st']]}\n현재 {money(h['cur'], h['krw'])} · 기준 {money(ln, h['krw'])}")
        if h["up"] > (old.get("up") or 0) and "up" in old:  # first time over +15% / +30% since it last dipped below
            pct = 30 if h["up"] == 2 else 15
            msgs.append(f"🔴 <b>{h['up']}차 익절 구간 (+{pct}%)</b> {h['n']} ({t}) — 1/3 정리\n현재 {money(h['cur'], h['krw'])} · 평균단가 {money(h['avg'], h['krw'])}")
        if old.get("v") and h["v"] != old.get("v") and h["v"] in ("buy", "weak", "sell"):
            icon = "🟢" if h["v"] == "buy" else "🔵"
            msgs.append(f"{icon} <b>판정 변경</b> {h['n']} ({t})\n{VERD.get(old['v'], old['v'])} → {VERD.get(h['v'], h['v'])}")
    # Claude composite: once per market close, list names that entered or left (high-prob + trend candidates)
    for m, title in (("us", "미국"), ("kr", "한국")):
        sm = scr.get("m", {}).get(m) or {}
        day, pk = sm.get("closed"), sm.get("pick") or {}
        if not day or "allBuy" not in pk:
            continue
        old = state["cp"].get(m) or {}
        if old.get("closed") == day:
            continue
        cur = {"closed": day, "hp": {x["t"]: x["n"] for x in pk.get("hp", [])}, "tr": pk.get("allBuy", {}), "ver": scr.get("ver")}
        q = (fund.get("qual") or {}).get(m) or {}
        if q:  # good company x good timing: in the composite and also on the long-term quality list
            cur["both"] = {t: n for t, n in {**cur["tr"], **cur["hp"]}.items() if t in q}
        state["cp"][m] = cur
        if not old.get("closed"):
            continue  # first snapshot: store only
        g = gates.get(m) or {}
        lines = [f"📊 <b>{title} Claude 종합 선정</b> · {day[5:].replace('-', '/')} 종가" + (" · ⛔ 신규 매수 중단 중" if g.get("on") is False else "")]
        if m == "kr" and scr.get("ver") and old.get("ver") != scr.get("ver"):
            lines.append("🔧 기준 변경: 거래량 확인(5일 평균 1.3배) 추가 · 종목 목록을 시가총액 상위로 바로잡음 — 오늘 변화는 기준 변경 영향일 수 있어요")
        for key, lab in (("both", "좋은 기업×타이밍"), ("hp", "고확률"), ("tr", "추세 후보")):
            if key not in cur:
                continue
            if key not in old:
                continue  # first day with this list: no baseline yet
            a_, o_ = cur[key], old.get(key) or {}
            add = [f"{a_[t]}({t})" for t in a_ if t not in o_]
            out = [f"{o_[t]}({t})" for t in o_ if t not in a_]
            if add:
                lines.append(f"🟢 {lab} 편입 {len(add)}: " + ", ".join(add[:10]) + (" …" if len(add) > 10 else ""))
            if out:
                lines.append(f"🔵 {lab} 제외 {len(out)}: " + ", ".join(out[:10]) + (" …" if len(out) > 10 else ""))
        summary = (f"좋은 기업×타이밍 {len(cur['both'])} · " if "both" in cur else "") + f"고확률 {len(cur['hp'])} · 추세 후보 {len(cur['tr'])}"
        if len(lines) == 1:
            lines.append("변경 없음 · " + summary)
        else:
            lines.append("현재 " + summary)
        msgs.append("\n".join(lines))
    with open(f"{d}/alert_state.json", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)

    # long-term list: compare once a month, after the first full data collection
    month = today[:7]
    lt_prev, lt_month = prev.get("lt"), prev.get("ltMonth")
    cov, uv, qual = fund.get("coverage") or {}, fund.get("universe") or {}, fund.get("qual") or {}
    ready = qual and all(uv.get(m) and cov.get(m, 0) >= uv[m] * 0.9 for m in ("us", "kr"))
    if ready and (lt_prev is None or lt_month != month):
        if lt_prev is not None:
            for m, title in (("us", "미국"), ("kr", "한국")):
                now, old = qual.get(m, {}), lt_prev.get(m, {})
                add = [f"{now[t]} ({t})" for t in now if t not in old]
                out = [f"{old[t]} ({t})" for t in old if t not in now]
                if add or out:
                    lines = [f"📘 <b>장기 보유 추천 · {title} 월간 변경</b>"]
                    if add:
                        lines.append("새로 편입: " + ", ".join(add[:15]) + (f" 외 {len(add) - 15}" if len(add) > 15 else ""))
                    if out:
                        lines.append("기준 미달로 제외: " + ", ".join(out[:15]) + (f" 외 {len(out) - 15}" if len(out) > 15 else ""))
                    msgs.append("\n".join(lines))
            if not any(m.startswith("📘") for m in msgs):
                msgs.append(f"📘 <b>장기 보유 추천 월간 점검</b>\n변경 없음 · 미국 {len(qual.get('us', {}))}종목 · 한국 {len(qual.get('kr', {}))}종목")
        state["lt"], state["ltMonth"] = qual, month
        with open(f"{d}/alert_state.json", "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
    # Telegram caps one message at 4,096 characters: pack alerts into chunks under that, ~1 s apart
    chunk = ""
    for m_ in msgs:
        if chunk and len(chunk) + len(m_) + 2 > 3900:
            send(chunk)
            time.sleep(1.1)
            chunk = ""
        chunk = (chunk + "\n\n" + m_) if chunk else m_[:3900]
    if chunk:
        send(chunk)
    print("alerts", len(msgs))


if __name__ == "__main__":
    main()
