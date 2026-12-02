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


AI_TP = {"tr": (15, 30), "hp": (5, 10)}


def fq(v):
    return f"{v:.4f}".rstrip("0").rstrip(".")
AI_MAXH = {("tr", "us"): 252, ("tr", "kr"): 126, ("hp", "us"): 126, ("hp", "kr"): 126}
STRETCH_A = 5


def sessions_since(day, today):
    import numpy as np
    try:
        return int(np.busday_count(day, today))
    except Exception:
        return 0


def ai_alerts(pf, scr, mk, items, fund, prev, state, gates):
    """AI account (portfolio.json 'ai'): sell instructions for its holdings, buy instructions once per market close.

    Exits per entry type (pickscale_tptrend.json, research_2026-12b.json):
      trend: 3-step stop -5/-8/-12% (1/3 each), 1/3 at +15%, 1/3 at +30%, the rest 20% below the high since buying
      high-prob: same stop, 1/3 at +5%, 1/3 at +10%, the rest 25% (US) / 20% (KR) below the high,
                 and sell what is left if it is not up 3% after 30 sessions
    """
    cfg = pf.get("ai")
    if not cfg:
        return []
    quotes = mk.get("quotes", {})
    today = (datetime.now(timezone.utc) + timedelta(hours=9)).date().isoformat()
    old = (prev or {}).get("ai") or {}
    ost, new, msgs, brief = old.get("pos") or {}, {}, [], []
    fx = float(pf.get("fx") or 0) or float((mk.get("fx") or {}).get("last") or 0) or 1350.0
    held = {}
    for h in cfg.get("positions") or []:  # kept apart from the regular holdings
        if float(h.get("qty") or 0) > 0:
            held[h["tk"]] = h
    for tk, h in held.items():
        a, meta = h["ai"], h
        avg, qty = float(h["avg"]), float(h["qty"])
        q0 = float(a.get("q0") or qty)
        kind = a.get("kind", "tr")
        m = "kr" if (len(tk) == 6 and tk[0].isdigit()) else "us"
        krw = m == "kr"
        cur = (quotes.get(tk) or {}).get("last") or (items.get(tk) or {}).get("px")
        key = f"{a.get('buy')}|{avg}"
        o = ost.get(tk) if (ost.get(tk) or {}).get("key") == key else {}
        if not cur:
            if o:
                new[tk] = o
            continue
        pk = max(o.get("pk") or avg, cur, avg)
        g = 0.20 if kind == "tr" or m == "kr" else 0.25
        whole = q0 < 2.999  # 1-2 shares cannot be split in thirds: one stop at -8%, no partial take-profit
        L = {"s0": avg * 0.92, "tr": pk * (1 - g)} if whole else {"s1": avg * 0.95, "s2": avg * 0.92, "s0": avg * 0.88, "tr": pk * (1 - g)}
        dn = ("s0" if cur < L["s0"] else "tr" if cur < L["tr"] else "s2" if cur < L.get("s2", 0) else "s1" if cur < L.get("s1", 0) else "ok")
        t1, t2 = AI_TP[kind]
        up = 0 if whole else 2 if cur >= avg * (1 + t2 / 100) else 1 if cur >= avg * (1 + t1 / 100) else 0
        ses = sessions_since(a.get("buy") or today, today)
        rec = {"key": key, "pk": pk, "dn": max(o.get("dn", 0), RANK[dn]), "up": max(o.get("up", 0), up),
               "ts": o.get("ts", False), "mx": o.get("mx", False)}
        fm = lambda v: money(v, krw)
        tag = "\n\n⏳ 계획가 기준이에요. 체결가를 알려 주세요." if a.get("pending") else ""
        nm = f"<b>{h.get('name', tk)}</b> ({tk})"
        if prev is not None and RANK[dn] > o.get("dn", 0):
            share = {"s1": q0 / 3, "s2": q0 / 3}.get(dn, qty)
            what = {"s1": "1/3", "s2": "1/3 더", "s0": "남은 물량 전부", "tr": "남은 물량 전부"}[dn]
            lab = {"s1": "1차 손절선(−5%)", "s2": "2차 손절선(−8%)", "s0": "손절선(−8%)" if whole else "3차 손절선(−12%)", "tr": f"이익 보호선(고점 −{int(g * 100)}%)"}[dn]
            msgs.append(f"🤖 <b>AI 계좌 · 매도</b>\n{nm}\n\n{lab} {fm(L[dn])} 이탈\n→ <b>{fq(min(share, qty))}주 ({what})</b> 매도\n\n"
                        f"현재 {fm(cur)}\n평균 {fm(avg)}{tag}")
        if prev is not None and up > o.get("up", 0):
            pct = t2 if up == 2 else t1
            msgs.append(f"🤖 <b>AI 계좌 · 익절</b>\n{nm}\n\n{up}차 익절가 +{pct}% {fm(avg * (1 + pct / 100))} 도달\n→ <b>{fq(min(q0 / 3, qty))}주 (1/3)</b> 매도\n\n"
                        f"현재 {fm(cur)}\n나머지는 고점 −{int(g * 100)}% 또는 손절선까지 보유{tag}")
        if kind == "hp" and not rec["ts"] and ses >= 30 and cur < avg * 1.03:
            rec["ts"] = True
            if prev is not None:
                msgs.append(f"🤖 <b>AI 계좌 · 시간 손절</b>\n{nm}\n\n30거래일이 지나도 +3% 미만\n→ <b>남은 {fq(qty)}주 전부</b> 매도\n\n현재 {fm(cur)}\n평균 {fm(avg)}")
        if not rec["mx"] and ses >= AI_MAXH[(kind, m)]:
            rec["mx"] = True
            if prev is not None:
                msgs.append(f"🤖 <b>AI 계좌 · 보유 기간 만료</b>\n{nm}\n\n최대 보유 기간이 끝났어요\n→ <b>남은 {fq(qty)}주 전부</b> 매도\n\n현재 {fm(cur)}\n평균 {fm(avg)}")
        new[tk] = rec
        downs = [v for k_, v in L.items() if v < cur]
        nxt_up = None if whole else avg * (1 + (t1 if up == 0 else t2) / 100) if up < 2 else None
        brief.append({"n": h.get("name", tk), "tk": tk, "ret": (cur / avg - 1) * 100, "pl": (cur - avg) * qty,
                      "dn": (max(downs) / cur - 1) * 100 if downs else None, "up": (nxt_up / cur - 1) * 100 if nxt_up else None,
                      "warn": dn != "ok" or (kind == "hp" and ses >= 30 and cur < avg * 1.03), "tp": up > 0, "pend": a.get("pending"), "ses": ses})
    # buy instructions: once per market close, for markets the account trades and whose switch is on
    done = dict(old.get("closed") or {})
    cand_new = dict(old.get("cand") or {})
    # position size: estimated account value / max positions, recomputed at every buy (compounds gains, shrinks after losses)
    real, book = 0.0, {}
    for t in sorted(cfg.get("trades") or [], key=lambda t: t.get("d", "")):
        b_ = book.setdefault(t["tk"], [0.0, 0.0])
        q_, x_, fee_ = float(t.get("qty") or 0), float(t.get("px") or 0), float(t.get("fee") or 0)
        if t.get("side") == "buy":
            b_[0] += q_; b_[1] += q_ * x_ + fee_
        else:
            avg_ = b_[1] / b_[0] if b_[0] else x_
            real += (x_ - avg_) * q_ - fee_
            b_[1] -= avg_ * q_; b_[0] = max(0.0, b_[0] - q_)
    unreal = 0.0
    for tk, h in held.items():
        cur_ = (quotes.get(tk) or {}).get("last") or (items.get(tk) or {}).get("px") or float(h["avg"])
        unreal += (cur_ - float(h["avg"])) * float(h["qty"])
    equity = float(cfg.get("capitalUsd") or 0) + sum(float(f.get("usd") or 0) for f in cfg.get("flows") or []) + real + unreal
    slot = equity / int(cfg.get("maxPos") or 6) if equity > 0 else 500000 / fx
    for m in cfg.get("markets") or ["us"]:
        sm = scr.get("m", {}).get(m) or {}
        day, pk = sm.get("closed"), sm.get("pick") or {}
        if not day or done.get(m) == day:
            continue
        first = m not in done  # first sighting: remember the close only (no instruction from an old close)
        done[m] = day
        if first:
            continue
        if prev is None or (gates.get(m) or {}).get("on") is False:
            continue
        free = int(cfg.get("maxPos") or 6) - len(held)  # cash is the user's to manage: size by open slots only
        q = (fund.get("qual") or {}).get(m) or {}
        fi = fund.get("items") or {}
        C = []
        for x in pk.get("hp", []):
            if (x.get("lv") or {}).get("atr"):
                C.append({"x": x, "kind": "hp"})
        for x in pk.get("buy", []):
            if x.get("tier") == 3 and (x.get("lv") or {}).get("atr") and not any(c["x"]["t"] == x["t"] for c in C):
                C.append({"x": x, "kind": "tr"})
        for c in C:
            x, lv = c["x"], c["x"]["lv"]
            fs = (fi.get(x["t"]) or {}).get("score")
            c["st"] = c["kind"] == "tr" and lv.get("ma50") and (x["px"] - lv["ma50"]) / lv["atr"] >= STRETCH_A
            c["rank"] = ((3 + (fs or 50) / 50) if x["t"] in q else 0) + (2 if c["kind"] == "hp" else 0) \
                + min(x.get("score") or 0, 10) / 10 + (-1.5 if c["st"] else 0.5)
            amt = slot / 2 if c["st"] else slot
            c["amt"] = amt
            # whole shares (Meritz fractional orders are KRW-only): cheap stocks get 3+ shares so the staged rule works
            # (allowing up to 30% over the slot), expensive ones 1-2 shares with the simple rule
            n_ = int(amt // x["px"])
            if n_ < 3 and 3 * x["px"] <= amt * 1.3:
                n_ = 3
            c["n"] = n_ or (1 if x["px"] <= amt * 1.5 else 0)
        C = [c for c in C if c["x"]["t"] not in held]
        C.sort(key=lambda c: -c["rank"])

        def tags(c):
            return " · ".join(t_ for t_ in ("고확률" if c["kind"] == "hp" else "진입 신호", "많이 올라 절반만" if c["st"] else "",
                                            "좋은 기업" if c["x"]["t"] in q else "") if t_)

        def plan(c, head):
            x, px, n_sh = c["x"], c["x"]["px"], c["n"]
            t1, t2 = AI_TP[c["kind"]]
            g = 20 if c["kind"] == "tr" or m == "kr" else 25
            tail = "고점 −20%에서 정리" if c["kind"] == "tr" else f"고점 −{g}%에서 정리\n   30거래일 뒤 +3% 미만이면 정리"
            return (f"\n<b>{head}{x['n']} ({x['t']})</b>\n{tags(c)}\n"
                    f"• 수량: <b>{n_sh}주</b> (약 ${n_sh * px:,.0f}, 종가 ${px:,.2f})\n"
                    + (f"• 손절: ${px * .92:,.2f} (−8%)에서 전부\n• 익절: 나눠 팔지 않고 {tail.split(chr(10))[0]}" + ("\n   30거래일 뒤 +3% 미만이면 정리" if c["kind"] == "hp" else "")
                       if n_sh < 3 else
                       f"• 손절: ${px * .95:,.2f} / ${px * .92:,.2f} / ${px * .88:,.2f} ({fq(n_sh / 3)}주씩)\n"
                       f"• 익절: ${px * (1 + t1 / 100):,.2f} / ${px * (1 + t2 / 100):,.2f} ({fq(n_sh / 3)}주씩)\n"
                       f"• 나머지: {tail}\n"
                       f"• 감시주문: 손절 3개를 {fq(n_sh / 3)}주씩 시장가로 걸어 주세요 (익절은 알림으로 알려드려요)"))
        day_lab = f"{'미국' if m == 'us' else '한국'} {day[5:].replace('-', '/')} 종가 기준"
        if free > 0:
            if not C:
                continue
            lines = [f"🤖 <b>AI 계좌 · 매수</b>\n{day_lab} · 빈자리 {free}\n"
                     f"종목당 ${slot:,.0f} (추정 총액 ${equity:,.0f} ÷ {int(cfg.get('maxPos') or 6)})"]
            for i, c in enumerate(C[:free]):
                if not c["n"]:
                    lines.append(f"\n<b>{i + 1}. {c['x']['n']} ({c['x']['t']})</b>\n1주 ${c['x']['px']:,.2f}가 종목당 금액보다 너무 커서 건너뛰어요.")
                    continue
                lines.append(plan(c, f"{i + 1}. "))
            lines.append("\n📌 오늘 밤 장 시작 30분 뒤(00:00 무렵) 순서대로 지정가 주문\n현금이 모자라면 아래 순위부터 건너뛰세요.\n"
                         "주문 후 메리츠 감시주문으로 손절을 걸고, 체결 캡처를 보내 주세요.")
            msgs.append("\n".join(lines))
            continue
        # all slots full: rotation B (research_tune.json) - at most one swap a day: the holding that is down the most
        # after 10+ sessions is replaced by the best new candidate
        buyable = [c for c in C if c["n"]]
        stale = sorted([b for b in brief if b["ses"] >= 10 and b["ret"] < 0], key=lambda b: b["ret"])
        if stale and buyable:
            o_, c = stale[0], buyable[0]
            h_ = held[o_["tk"]]
            msgs.append(f"🔄 <b>AI 계좌 · 교체</b>\n{day_lab}\n\n"
                        f"<b>매도: {o_['n']} ({o_['tk']})</b>\n{o_['ses']}거래일 보유 · {o_['ret']:+.1f}% 손실 중\n"
                        f"• {fq(float(h_['qty']))}주 전부 시장가 매도\n• 메리츠 손절 감시주문 취소\n"
                        + plan(c, "매수: ")
                        + "\n\n📌 오늘 밤 00:00 무렵 먼저 매도하고, 체결되면 매수하세요.\n"
                        "매수 후 손절 감시주문을 걸고, 매도·매수 캡처를 보내 주세요.")
            cand_new[m] = [c_["x"]["t"] for c_ in buyable[:3]]
            continue
        # nothing to do: tell only when the top candidates changed since the last close
        top = [c_["x"]["t"] for c_ in buyable[:3]]
        cand_new[m] = top
        if top and top != (old.get("cand") or {}).get(m):
            lines = [f"🔔 <b>AI 계좌 · 신호 변화</b>\n{day_lab} · 빈자리 없음\n\n오늘 후보 순위"]
            for i, c_ in enumerate(buyable[:3]):
                lines.append(f"{i + 1}. <b>{c_['x']['n']}</b> ({c_['x']['t']}) · {tags(c_)}")
            near = [b for b in brief if b["ret"] < 0]
            why = ("10거래일 이상 들고 있으면서 손실 중인 종목이 없어서" if not stale else "")
            lines.append(f"\n✅ 오늘은 할 일이 없어요.\n{why} 교체하지 않아요."
                         + (f"\n손실 중: {', '.join(b['tk'] + ' ' + format(b['ret'], '+.1f') + '% (' + str(b['ses']) + '일)' for b in near)}" if near else ""))
            msgs.append("\n".join(lines))
    # morning brief: once a day after 07:00 KST on mornings that follow a US session (Tue-Sat)
    kst = datetime.now(timezone.utc) + timedelta(hours=9)
    sent = old.get("brief")
    if prev is not None and kst.hour >= 7 and kst.weekday() in (1, 2, 3, 4, 5) and sent != today:
        sent = today
        g = (gates.get("us") or {}).get("on")
        L_ = [f"☀️ <b>AI 계좌 아침 요약</b> · {kst.month}/{kst.day}", ""]
        if brief:
            pl_ = sum(b["pl"] for b in brief)
            cost_ = sum(b["pl"] / (b["ret"] / 100) for b in brief if b["ret"])
            L_.append(f"📈 보유 {len(brief)}종목 · 평가 손익 {'+' if pl_ >= 0 else '−'}${abs(pl_):,.2f}"
                      + (f" ({pl_ / cost_ * 100:+.1f}%)" if cost_ else ""))
            L_.append("")
            for b in sorted(brief, key=lambda b: -b["ret"]):
                mark = "⚠️" if b["warn"] else "🔴" if b["tp"] else "·"
                far = []
                if b["warn"]:
                    far.append("손절선 아래 — 매도 지시 확인")
                elif b["dn"] is not None:
                    far.append(f"손절선까지 {b['dn']:.1f}%".replace('-', '−'))
                if b["up"] is not None:
                    far.append(f"익절까지 +{b['up']:.1f}%")
                L_.append(f"{mark} <b>{b['n']}</b> ({b['tk']}) {b['ret']:+.1f}%" + (" · 계획가" if b["pend"] else "") + (" · 🔄 교체 대상" if b["ses"] >= 10 and b["ret"] < 0 else "") + f"\n    └ {' · '.join(far)}")
        else:
            L_.append("보유 종목 없음")
        todo = [b for b in brief if b["warn"] or b["tp"]]
        soon = [h["tk"] for h in held.values() if ((h.get("ai") or {}).get("stopOrder") or {}).get("until", "9999") <= (kst + timedelta(days=7)).date().isoformat()]
        if soon:
            L_.append("")
            L_.append("🔁 메리츠 손절 감시주문 만료 임박: " + ", ".join(soon) + " — 다시 걸어 주세요")
        L_.append("")
        L_.append(("⚠️ " if todo else "✅ ") + "오늘 할 일: " + ("매도 지시 확인 — " + ", ".join(b["tk"] for b in todo) if todo else "없음 · 규칙대로 보유"))
        L_.append(f"🇺🇸 신규 매수: {'허용' if g else '중단' if g is False else '확인 중'} · 다음 종목 ${slot:,.0f}"
                  + (f" · 빈자리 {int(cfg.get('maxPos') or 6) - len(held)}" if len(held) < int(cfg.get('maxPos') or 6) else " · 자리 없음"))
        msgs.append("\n".join(L_))
    state["ai"] = {"pos": new, "closed": done, "brief": sent, "cand": cand_new}
    return msgs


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
        if h.get("ai"):
            continue  # the AI account has its own rules and messages (ai_alerts)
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
            ln_msgs.append(f"{'🔺' if side > 0 else '🔻'} <b>{x.get('name') or x['tk']}</b>\n{lab} {'돌파' if side > 0 else '이탈'}\n\n"
                           f"선 {fm(lvl)}\n현재 {fm(px)} ({gap:+.1f}%)")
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
                        + f"\n\n기준: {g.get('rule')} {'충족' if now else '미충족'}\n보유 종목은 손절선을 계속 지켜 주세요.")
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
            msgs.append(f"🔵 <b>{LINE[h['st']]} 이탈</b>\n<b>{h['n']}</b> ({t})\n\n→ {ACT[h['st']]}\n\n현재 {money(h['cur'], h['krw'])}\n기준 {money(ln, h['krw'])}")
        if h["up"] > (old.get("up") or 0) and "up" in old:  # first time over +15% / +30% since it last dipped below
            pct = 30 if h["up"] == 2 else 15
            msgs.append(f"🔴 <b>{h['up']}차 익절 구간 (+{pct}%)</b>\n<b>{h['n']}</b> ({t})\n\n→ 1/3 정리\n\n현재 {money(h['cur'], h['krw'])}\n평균단가 {money(h['avg'], h['krw'])}")
        if old.get("v") and h["v"] != old.get("v") and h["v"] in ("buy", "weak", "sell"):
            icon = "🟢" if h["v"] == "buy" else "🔵"
            msgs.append(f"{icon} <b>판정 변경</b>\n<b>{h['n']}</b> ({t})\n\n{VERD.get(old['v'], old['v'])} → {VERD.get(h['v'], h['v'])}")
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
        lines = [f"📊 <b>{title} Claude 종합 선정</b>\n{day[5:].replace('-', '/')} 종가 기준" + (" · ⛔ 신규 매수 중단 중" if g.get("on") is False else "")]
        if m == "kr" and scr.get("ver") and old.get("ver") != scr.get("ver"):
            lines.append("\n🔧 기준 변경: 거래량 확인(5일 평균 1.3배) 추가, 종목 목록을 시가총액 상위로 바로잡음\n오늘 변화는 기준 변경 영향일 수 있어요.")
        for key, lab in (("both", "좋은 기업×타이밍"), ("hp", "고확률"), ("tr", "추세 후보")):
            if key not in cur:
                continue
            if key not in old:
                continue  # first day with this list: no baseline yet
            a_, o_ = cur[key], old.get(key) or {}
            add = [f"{a_[t]} ({t})" for t in a_ if t not in o_]
            out = [f"{o_[t]} ({t})" for t in o_ if t not in a_]
            if add:
                lines.append(f"\n🟢 <b>{lab} 편입 {len(add)}</b>\n" + "\n".join("• " + z for z in add[:10]) + (f"\n• … 외 {len(add) - 10}" if len(add) > 10 else ""))
            if out:
                lines.append(f"\n🔵 <b>{lab} 제외 {len(out)}</b>\n" + "\n".join("• " + z for z in out[:10]) + (f"\n• … 외 {len(out) - 10}" if len(out) > 10 else ""))
        summary = (f"좋은 기업×타이밍 {len(cur['both'])} · " if "both" in cur else "") + f"고확률 {len(cur['hp'])} · 추세 후보 {len(cur['tr'])}"
        if len(lines) == 1:
            lines.append("\n변경 없음\n" + summary)
        else:
            lines.append("\n현재: " + summary)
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
                        lines.append(f"\n🟢 <b>새로 편입 {len(add)}</b>\n" + "\n".join("• " + z for z in add[:15]) + (f"\n• … 외 {len(add) - 15}" if len(add) > 15 else ""))
                    if out:
                        lines.append(f"\n🔵 <b>기준 미달로 제외 {len(out)}</b>\n" + "\n".join("• " + z for z in out[:15]) + (f"\n• … 외 {len(out) - 15}" if len(out) > 15 else ""))
                    msgs.append("\n".join(lines))
            if not any(m.startswith("📘") for m in msgs):
                msgs.append(f"📘 <b>장기 보유 추천 월간 점검</b>\n\n변경 없음\n미국 {len(qual.get('us', {}))}종목 · 한국 {len(qual.get('kr', {}))}종목")
        state["lt"], state["ltMonth"] = qual, month
        with open(f"{d}/alert_state.json", "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
    try:
        msgs += ai_alerts(pf, scr, mk, items, fund, prev, state, gates)
    except Exception as e:  # never let the AI account block the other alerts
        print("ai alerts failed:", e)
    with open(f"{d}/alert_state.json", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    # Telegram caps one message at 4,096 characters: pack alerts into chunks under that, ~1 s apart
    chunk = ""
    for m_ in msgs:
        if chunk and len(chunk) + len(m_) + 16 > 3900:
            send(chunk)
            time.sleep(1.1)
            chunk = ""
        chunk = (chunk + "\n\n━━━━━━━━━━\n\n" + m_) if chunk else m_[:3900]
    if chunk:
        send(chunk)
    print("alerts", len(msgs))


if __name__ == "__main__":
    main()
