"""
그림자 매매 (모의 실험실) · 존박

실제로 사는 3종목만으로는 데이터가 너무 느리게 쌓인다. 그래서 플래너가 볼 때마다
  - 조건을 통과한 후보 전부 (실제로 안 산 것 포함)
  - 각 필터에 걸려 떨어진 후보 일부 (필터가 수익 종목을 잘못 거르는지 확인용)
를 '샀다고 치고' 기록해 두고, 매 실행(약 10분)마다 가격을 확인해 매도 규칙 4가지를 동시에 시뮬레이션한다.

  A_현재 : 지금 쓰는 빠른 익절 (+3% 절반, +4.5% 추적 1.5, +2.5% 찍으면 +0.5% 지킴, 손절 -4)
  B_넓게 : 더 길게 먹기 (+5% 절반, +7% 추적 2.5, +4% 찍으면 +1% 지킴, 손절 -5)
  C_짧게 : 더 빨리 빠지기 (+2% 절반, +3% 추적 1, +1.5% 찍으면 +0.3% 지킴, 손절 -3)
  D_추적만: 절반 익절 없이 (+4% 추적 2, +3% 찍으면 +1% 지킴, 손절 -4)

결과는 shadow.json 의 summary 에 쌓이고, auto_tune 이 켜져 있으면 매주 금요일 장 마감 뒤
표본이 충분할 때(규칙별 30건 이상) 비용 차감 후 성적이 가장 좋은 규칙으로 실제 매매 규칙을 바꾼다.
주문은 전혀 하지 않는다 (가격 조회만).
"""
import json
import sys
import time
from datetime import datetime, timedelta

import bot

FILE = "shadow.json"
COST = 0.23  # 실전 한 번 사고팔 때 비용(세금+수수료) %
MAX_OPEN = 60
VARIANTS = {
    "A_현재": {"sl": -4, "half": 3, "tp": 4.5, "trail": 1.5, "lock": 2.5, "floor": 0.5},
    "B_넓게": {"sl": -5, "half": 5, "tp": 7, "trail": 2.5, "lock": 4, "floor": 1},
    "C_짧게": {"sl": -3, "half": 2, "tp": 3, "trail": 1, "lock": 1.5, "floor": 0.3},
    "D_추적만": {"sl": -4, "half": None, "tp": 4, "trail": 2, "lock": 3, "floor": 1},
    "E_테마보유": {"sl": -4, "half": None, "tp": 5, "trail": 3, "lock": 5, "floor": 1.5},
}


def load():
    d = bot.load(FILE, {})
    d.setdefault("open", [])
    d.setdefault("closed", [])
    return d


def add(cands, rejected, minfo):
    """플래너가 부른다. cands: 통과 후보(dict: code,name,close,tier,day,vr,...), rejected: [(code,name,price,reason)]"""
    d = load()
    today = bot.now().date().isoformat()
    have = {(e["code"], e["date"]) for e in d["open"]} | {(e["code"], e["date"]) for e in d["closed"][-300:]}
    t = bot.now().isoformat(timespec="minutes")
    new = []
    for c in cands[:10]:
        if (c["code"], today) not in have:
            new.append({"code": c["code"], "name": c["name"], "entry": float(c["close"]), "at": t, "date": today,
                        "group": "통과", "features": {k: c.get(k) for k in ("tier", "day", "vr", "dd", "above60", "score", "theme")},
                        "market": {k: minfo.get(k) for k in ("vs20", "wk5", "m20")} if minfo else None})
    per = {}
    for code, name, price, reason in rejected:
        if not price or (code, today) in have or per.get(reason, 0) >= 2:
            continue
        per[reason] = per.get(reason, 0) + 1
        new.append({"code": code, "name": name, "entry": float(price), "at": t, "date": today,
                    "group": "탈락:" + reason, "features": None, "market": None})
    room = MAX_OPEN - sum(1 for e in d["open"] if not str(e.get("group", "")).startswith(("실험", "탐색")))
    d["open"] += new[:max(0, room)]
    bot.save(FILE, d)
    print("그림자 매매 추가", len(new[:max(0, room)]), "· 열린 기록", len(d["open"]))


def tdays_between(d0, d1):
    return sum(1 for i in range(1, (d1 - d0).days + 1) if (d0 + timedelta(days=i)).weekday() < 5)


def step(v, s, rate, n, entry_date):
    """규칙 하나를 한 시점 가격(rate %)으로 한 걸음 진행. 끝나면 s['result'] 에 수익률(%)"""
    if "result" in s:
        return
    s["max"] = max(s.get("max", rate), rate)
    if v["half"] and not s.get("half") and rate >= v["half"]:
        s["half"] = v["half"]  # 실제 봇은 1분마다 보므로 기준선 근처에서 판다고 보수적으로 계산
    sl = v["sl"]
    if s["max"] >= v["lock"]:
        sl = max(sl, v["floor"])
    if s.get("half"):
        sl = max(sl, -1)
    out = None
    if rate <= sl:
        out = "손절" if sl < 0 else "지킴"
    elif s["max"] >= v["tp"] and rate <= s["max"] - v["trail"]:
        out = "추적"
    elif tdays_between(entry_date, n.date()) >= 1 and n.hour >= 13 and s["max"] < 2:
        out = "횡보"
    elif tdays_between(entry_date, n.date()) >= 5:
        out = "기간"
    if out:
        s["result"] = round((s["half"] + rate) / 2 if s.get("half") else rate, 2)
        s["exit"] = out


def update(kis):
    d = load()
    if not d["open"]:
        return d
    n = bot.now()
    keep = []
    for e in d["open"]:
        try:
            p = kis.price(e["code"])
        except Exception as ex:
            print(e["name"], "가격 실패", ex)
            p = None
        time.sleep(0.06)
        if not p:
            keep.append(e)
            continue
        rate = (p / e["entry"] - 1) * 100
        e["last"] = round(rate, 2)
        sims = e.setdefault("sim", {k: {} for k in VARIANTS})
        ed = datetime.fromisoformat(e["date"]).date()
        for k, v in VARIANTS.items():
            step(v, sims.setdefault(k, {}), rate, n, ed)
        if all("result" in s for s in sims.values()):
            e["closed_at"] = n.isoformat(timespec="minutes")
            d["closed"].append(e)
        else:
            keep.append(e)
    d["open"] = keep
    d["closed"] = d["closed"][-2000:]
    d["summary"] = summarize(d["closed"])
    d["updated"] = n.isoformat(timespec="minutes")
    bot.save(FILE, d)
    return d


def _stat(xs):
    if not xs:
        return None
    w = sum(1 for x in xs if x > 0)
    avg = sum(xs) / len(xs)
    return {"n": len(xs), "win": round(w / len(xs) * 100), "avg": round(avg, 2), "avg_after_cost": round(avg - COST, 2)}


def bucket(f, key, edges):
    v = (f or {}).get(key)
    if v is None:
        return None
    for lo, hi in edges:
        if lo <= v < hi:
            return f"{lo}~{hi}"
    return None


def summarize(closed):
    s = {"by_rule": {}, "by_group": {}, "by_day_change": {}, "by_volume_speed": {}, "by_hour": {}, "by_theme": {}}
    passed = [e for e in closed if e["group"] == "통과"]
    for k in VARIANTS:
        s["by_rule"][k] = _stat([e["sim"][k]["result"] for e in passed if "result" in e["sim"].get(k, {})])
    groups = {}
    for e in closed:
        groups.setdefault(e["group"], []).append(e["sim"]["A_현재"].get("result"))
    s["by_group"] = {g: _stat([x for x in xs if x is not None]) for g, xs in groups.items()}
    for name, key, edges in (("by_day_change", "day", [(1.5, 3), (3, 5), (5, 7.6)]),
                             ("by_volume_speed", "vr", [(1.5, 2), (2, 3), (3, 99)])):
        g = {}
        for e in passed:
            b = bucket(e.get("features"), key, edges)
            if b:
                g.setdefault(b, []).append(e["sim"]["A_현재"].get("result"))
        s[name] = {b: _stat([x for x in xs if x is not None]) for b, xs in g.items()}
    g = {}
    for e in passed:
        g.setdefault(e["at"][11:13] + "시", []).append(e["sim"]["A_현재"].get("result"))
    s["by_hour"] = {b: _stat([x for x in xs if x is not None]) for b, xs in sorted(g.items())}
    g = {}
    for e in passed:
        g.setdefault("테마" if (e.get("features") or {}).get("theme") else "일반", []).append(e["sim"]["A_현재"].get("result"))
    s["by_theme"] = {b: _stat([x for x in xs if x is not None]) for b, xs in g.items()}
    # 실험 B·C: 같은 종목을 여러 매도 규칙으로 (테마는 E_테마보유가 본 규칙)
    s["experiments"] = {}
    for gname in sorted({e["group"] for e in closed if str(e["group"]).startswith(("실험", "탐색"))}):  # B~F·탐색
        es = [e for e in closed if e["group"] == gname]
        s["experiments"][gname] = {k: _stat([e["sim"][k]["result"] for e in es if "result" in e["sim"].get(k, {})])
                                   for k in ("A_현재", "D_추적만", "E_테마보유")}
    return s


def auto_tune(d):
    """금요일 15:20 이후 주 1회: 표본이 충분하면 비용 차감 후 가장 좋은 매도 규칙을 실제 규칙으로 채택"""
    plan = bot.load(bot.PLAN, {})
    n = bot.now()
    wk = n.strftime("%G-W%V")
    if not plan.get("auto_tune") or n.weekday() != 4 or n.strftime("%H:%M") < "15:20" or d.get("tuned_week") == wk:
        return
    d["tuned_week"] = wk
    rules = (d.get("summary") or {}).get("by_rule") or {}
    ok = {k: v for k, v in rules.items() if v and v["n"] >= int(plan.get("tune_min_n", 30))}
    if not ok:
        bot.log(f"자동 조정 · 표본 부족(규칙별 {plan.get('tune_min_n', 30)}건 미만)이라 이번 주는 규칙 유지")
        bot.save(FILE, d)
        return
    best = max(ok, key=lambda k: ok[k]["avg_after_cost"])
    cur = ok.get("A_현재")
    if best == "A_현재" or (cur and ok[best]["avg_after_cost"] - cur["avg_after_cost"] < 0.3):
        bot.log(f"자동 조정 · 지금 규칙 유지 (최고 {best} {ok[best]['avg_after_cost']:+.2f}%)")
        bot.save(FILE, d)
        return
    v = VARIANTS[best]
    new = {"stop_loss_pct": v["sl"], "take_profit_pct": v["tp"], "trail_pct": v["trail"], "tp_mode": "trail",
           "lock_at": v["lock"], "lock_floor": v["floor"]}
    if v["half"]:
        new["half_at"] = v["half"]
    plan["attack_rules"] = dict(new)
    plan["lead_rules"] = dict(new)
    plan.setdefault("tune_history", []).append({"week": wk, "from": "A_현재", "to": best, "stats": ok})
    bot.save(bot.PLAN, plan)
    msg = (f"그림자 매매 {ok[best]['n']}건 기준 {best} 규칙이 비용 차감 후 {ok[best]['avg_after_cost']:+.2f}%로 "
           f"지금 규칙({cur['avg_after_cost']:+.2f}%)보다 좋아 다음 주부터 적용" if cur else f"{best} 규칙 채택")
    bot.log("**자동 조정** " + msg)
    bot.notify("매매 규칙 자동 조정", msg)
    bot.save(FILE, d)


def after_sell(kis, d):
    """매도 타이밍 채점: 판 뒤 그날 종가·다음 날 종가가 매도가보다 얼마나 갔는지 (판 뒤 더 올랐으면 너무 일찍 판 것)
    + 종목 선정 채점: 산 뒤 최고 수익률(max_rate) 대비 실제로 챙긴 수익률(포착률)"""
    j = bot.load(bot.JOURNAL, {"trades": []})
    a = d.setdefault("after_sell", {})
    today = bot.now().date().isoformat()
    for t in j.get("trades", [])[-60:]:
        sold = str(t.get("sold_at") or "")[:10]
        if not sold or not t.get("sell_price") or (bot.now().date() - __import__("datetime").date.fromisoformat(sold)).days > 4:
            continue
        rec = a.setdefault(t["id"], {"name": t.get("name"), "code": t.get("code"), "sold": sold, "sell": t["sell_price"],
                                      "rate": t.get("rate"), "max_rate": t.get("max_rate"), "reason": t.get("reason")})
        if "d1" in rec:
            continue
        try:
            p = kis.price(t["code"])
        except Exception:
            p = None
        time.sleep(0.06)
        if not p:
            continue
        after = round((p / float(t["sell_price"]) - 1) * 100, 2)
        if sold == today:
            rec["d0"] = after   # 판 날 마지막 확인 가격 기준
        elif bot.now().strftime("%H:%M") >= "15:15":
            rec["d1"] = after   # 다음 거래일 마감 무렵 기준
    vals = [v for v in a.values() if "d0" in v or "d1" in v]
    early = [v for v in vals if (v.get("d1", v.get("d0")) or 0) >= 2]
    # 포착률: 한 번이라도 +2% 이상 갔던 매매만, 최고 수익 중 실제로 챙긴 비율 (-100%~100%로 자름)
    cap = [max(-1.0, min(1.0, v["rate"] / v["max_rate"])) for v in vals
           if v.get("rate") is not None and (v.get("max_rate") or 0) >= 2]
    recent = [t for t in j.get("trades", []) if str(t.get("sold_at") or "")[:10] >= "2026-12-07" and t.get("max_rate") is not None]
    d["pick_score"] = {"n": len(recent),
                       "hit3": round(sum(1 for t in recent if t["max_rate"] >= 3) / len(recent) * 100) if recent else None,
                       "hit_minus4_first": None}
    d["timing_score"] = {"n": len(vals), "too_early": len(early),
                         "avg_after": round(sum(v.get("d1", v.get("d0")) for v in vals) / len(vals), 2) if vals else None,
                         "capture": round(sum(cap) / len(cap) * 100) if cap else None}


EXP_MAX = 20  # 실험 기록은 일반 그림자 기록(MAX_OPEN)과 따로 센다


def experiments(kis, d):
    """실험 B·C (12/7 존박 결정 · 그림자로만 기록, 실제 주문 없음 · 12/18 평가 때 채택 여부 결정)
    B 테마 대장 눌림: 뜨거운 테마에서 오늘 +12% 넘게 오른 대장주가 고점 대비 3~8% 눌렸지만 시가 위에서 버틸 때
    C 테마 2등주: 같은 뜨거운 테마에서 아직 +3~8%만 오른 종목이 고가 근처(고점 대비 -3% 이내)·시가 위일 때"""
    n = bot.now()
    hm = n.strftime("%H:%M")
    if n.weekday() >= 5 or not ("09:05" <= hm <= "14:30"):
        return
    import planner
    pool = {**planner.ranked(kis, 40, "3"), **planner.ranked(kis, 40, "1")}
    planner.sector_heat(kis, pool)
    if not planner.HOT:
        print("실험 B·C · 뜨거운 테마 없음")
        return
    today = n.date().isoformat()
    have = {(e["code"], e["date"]) for e in d["open"]} | {(e["code"], e["date"]) for e in d["closed"][-300:]}
    nexp = sum(1 for e in d["open"] if str(e.get("group", "")).startswith("실험"))
    # v113: 하루 B·C 각각 3건까지 (12/8 실행마다 3건씩 쌓여 29건이 된 문제)
    cnt = {k: sum(1 for e in d["open"] + d["closed"][-300:]
                  if e.get("date") == today and str(e.get("group", "")).startswith("실험" + k)) for k in ("B", "C")}
    min_value = float((bot.load(bot.PLAN, {}) or {}).get("min_value_krw", 10_000_000_000))
    t = n.isoformat(timespec="minutes")
    for code, name in sorted(pool.items(), key=lambda x: -planner.RANK_RATE.get(x[0], 0)):
        if nexp >= EXP_MAX:
            break
        if not planner.hot(code) or (code, today) in have:
            continue
        r = planner.RANK_RATE.get(code, 0)
        kind = "B" if 12 < r < 27 else "C" if 3 <= r <= 8 else None
        if kind == "B":
            kind = None  # v137: 실험 B(테마 대장 눌림) 종료 — 17건 모든 매도 규칙에서 마이너스(비용 후 -1.75%)
        if not kind or cnt[kind] >= 3:
            continue
        try:
            closes = planner.daily(kis, code)
        except Exception as ex:
            print(name, "일봉 실패", ex)
            continue
        time.sleep(0.1)
        td = planner.TODAY.get(code) or {}
        if not closes or not td.get("high") or not td.get("open"):
            continue
        now = closes[0]
        pb = (td["high"] - now) / td["high"] * 100
        if kind == "B" and not (3 <= pb <= 8 and now >= td["open"]):
            continue
        if kind == "C" and not (pb <= 3 and now >= td["open"]):
            continue
        if planner.avg_value(code) < min_value:
            continue  # v113: 봇이 실제로 살 수 있는 종목만 (20일 평균 거래대금 100억 이상) — 결과를 실제 규칙에 옮길 수 있게
        cnt[kind] += 1
        nexp += 1
        sec = planner.SECTOR.get(code)
        d["open"].append({"code": code, "name": name, "entry": float(now), "at": t, "date": today,
                          "group": "실험B:테마 대장 눌림" if kind == "B" else "실험C:테마 2등주",
                          "features": {"day": round(r, 1), "pullback": round(pb, 1), "theme": sec,
                                       "theme_avg": (planner.HOT.get(sec) or {}).get("avg"),
                                       "value_avg20_eok": round(planner.avg_value(code) / 1e8)},
                          "market": None})
        print("실험", kind, name, f"오늘 {r:+.1f}% · 고점 대비 -{pb:.1f}%")
    bot.save(FILE, d)


def premarket_exp(kis, d):
    """실험D 장전 준비 (12/11 존박 승인 · 그림자 전용): 장 시작 전 목록(premarket.json) 종목 중
    9:05~9:40에 실제로 오르기 시작한 것(오늘 +1~6%, 시가 위, 거래 속도 3배 이상)을 하루 3건까지 기록"""
    n = bot.now()
    hm = n.strftime("%H:%M")
    if n.weekday() >= 5 or not ("09:05" <= hm <= "09:40"):
        return
    pm = bot.load("premarket.json", {})
    today = n.date().isoformat()
    if pm.get("date") != today and hm <= "09:25":
        # v120: 08:45 예약 실행이 빠진 날(GitHub 예약 지연·누락)은 여기서 한 번 만든다
        try:
            import premarket
            premarket.main()
            pm = bot.load("premarket.json", {})
        except Exception as ex:
            print("준비 목록 대체 실행 실패", ex)
    if pm.get("date") != today or not pm.get("picks"):
        return
    import planner
    have = {(e["code"], e["date"]) for e in d["open"]} | {(e["code"], e["date"]) for e in d["closed"][-300:]}
    cnt = sum(1 for e in d["open"] + d["closed"][-300:] if e.get("date") == today and str(e.get("group", "")).startswith("실험D"))
    t = n.isoformat(timespec="minutes")
    frac = min(1.0, max(0.1, ((n.hour - 9) * 60 + n.minute) / 390))
    for p in pm["picks"]:
        if cnt >= 3:
            break
        code = p["code"]
        if (code, today) in have:
            continue
        try:
            closes = planner.daily(kis, code)
        except Exception as ex:
            print(p["name"], "일봉 실패", ex)
            continue
        time.sleep(0.1)
        td = planner.TODAY.get(code) or {}
        v = planner.VALUES.get(code, [])
        if len(closes) < 2 or not td.get("open") or len(v) < 21:
            continue
        now = closes[0]
        r = (now / closes[1] - 1) * 100
        avgv = sum(v[1:21]) / 20
        vr = v[0] / (avgv * frac) if avgv else 0
        if not (1 <= r <= 6 and now >= td["open"] and vr >= 3):
            continue
        cnt += 1
        d["open"].append({"code": code, "name": p["name"], "entry": float(now), "at": t, "date": today,
                          "group": "실험D:장전 준비",
                          "features": {"day": round(r, 1), "vr": round(vr, 1), "theme": p.get("sector"), "pm_score": p.get("score"),
                                       "news": (p.get("news") or [])[:1], "us": p.get("us")},
                          "market": None})
        print("실험 D", p["name"], f"오늘 {r:+.1f}% · 거래 속도 {vr:.1f}배")
    bot.save(FILE, d)


def rebound_exp(kis, d):
    """실험E 급락 다음 날 반등 (12/16 존박 '장이 안 좋을 때 좋은 주식 발굴' · 그림자 전용)
    전날 코스피200이 -2% 이하로 급락했고 오늘 지수가 플러스면, 9:05~10:00에 거래대금 상위 중
    오늘 +2~6%, 시가 위, 고점 대비 -2% 이내, 거래 속도 3배 이상인 종목을 하루 3건까지 기록
    근거: 12/7(12/4 급락 다음 날) 통과 종목 +2.1%, 12/14(12/11 급락 다음 날) 테마 2등주 +2.0%·실제 하루 +6.9만 원"""
    n = bot.now()
    hm = n.strftime("%H:%M")
    if n.weekday() >= 5 or not ("09:05" <= hm <= "10:00"):
        return
    import planner
    try:
        ic = planner.daily(kis, planner.INDEX_PROXY)
    except Exception as ex:
        print("지수 조회 실패", ex)
        return
    if len(ic) < 3:
        return
    prev = (ic[1] / ic[2] - 1) * 100
    today_idx = (ic[0] / ic[1] - 1) * 100
    if prev > -2.0 or today_idx <= 0:
        return
    today = n.date().isoformat()
    have = {(e["code"], e["date"]) for e in d["open"]} | {(e["code"], e["date"]) for e in d["closed"][-300:]}
    cnt = sum(1 for e in d["open"] + d["closed"][-300:] if e.get("date") == today and str(e.get("group", "")).startswith("실험E"))
    if cnt >= 3:
        return
    t = n.isoformat(timespec="minutes")
    frac = min(1.0, max(0.1, ((n.hour - 9) * 60 + n.minute) / 390))
    pool = planner.ranked(kis, 40, "3")
    for code, name in sorted(pool.items(), key=lambda x: -planner.RANK_RATE.get(x[0], 0)):
        if cnt >= 3:
            break
        r = planner.RANK_RATE.get(code, 0)
        if (code, today) in have or not (2 <= r <= 6):
            continue
        try:
            closes = planner.daily(kis, code)
        except Exception:
            continue
        time.sleep(0.1)
        td = planner.TODAY.get(code) or {}
        v = planner.VALUES.get(code, [])
        if len(closes) < 21 or not td.get("open") or not td.get("high") or len(v) < 21:
            continue
        now = closes[0]
        avgv = sum(v[1:21]) / 20
        vr = v[0] / (avgv * frac) if avgv else 0
        pb = (td["high"] - now) / td["high"] * 100
        if now < td["open"] or pb > 2 or vr < 3 or avgv < 1e10:
            continue
        cnt += 1
        d["open"].append({"code": code, "name": name, "entry": float(now), "at": t, "date": today,
                          "group": "실험E:급락 다음 날",
                          "features": {"day": round(r, 1), "vr": round(vr, 1), "pullback": round(pb, 1),
                                       "prev_idx": round(prev, 1), "today_idx": round(today_idx, 1)},
                          "market": None})
        print("실험 E", name, f"전날 지수 {prev:+.1f}% · 오늘 {r:+.1f}%")
    bot.save(FILE, d)


def newlist_exp(kis, d):
    """실험F 새내기주 (12/18 존박 '다비오·엠비디 같은 주식 발굴' · 그림자 전용)
    상장 30거래일 이내 종목 중 9:05~11:00에 오늘 +3~15%, 시가 위, 고점 대비 -3% 이내,
    오늘 거래대금 100억 이상인 종목을 하루 3건까지 기록 (상장 첫날은 제외 — 시초가가 이미 2배 이상 뛰어 위험)"""
    n = bot.now()
    hm = n.strftime("%H:%M")
    if n.weekday() >= 5 or not ("09:05" <= hm <= "11:00"):
        return
    import planner
    today = n.date().isoformat()
    have = {(e["code"], e["date"]) for e in d["open"]} | {(e["code"], e["date"]) for e in d["closed"][-300:]}
    cnt = sum(1 for e in d["open"] + d["closed"][-300:] if e.get("date") == today and str(e.get("group", "")).startswith("실험F"))
    if cnt >= 3:
        return
    t = n.isoformat(timespec="minutes")
    pool = {}
    for b in ("3", "1"):
        try:
            pool.update(planner.ranked(kis, 40, b))
        except Exception as ex:
            print("상위 조회 실패", ex)
    for code, name in sorted(pool.items(), key=lambda x: -planner.RANK_RATE.get(x[0], 0)):
        if cnt >= 3:
            break
        r = planner.RANK_RATE.get(code, 0)
        if (code, today) in have or not (3 <= r <= 15):
            continue
        try:
            closes = planner.daily(kis, code)
        except Exception:
            continue
        time.sleep(0.1)
        if not (3 <= len(closes) <= 30):
            continue  # 상장 2~29거래일째만 (첫날·오래된 종목 제외)
        td = planner.TODAY.get(code) or {}
        v = planner.VALUES.get(code, [])
        if not td.get("open") or not td.get("high") or not v:
            continue
        now = closes[0]
        pb = (td["high"] - now) / td["high"] * 100
        if now < td["open"] or pb > 3 or v[0] < 1e10:
            continue
        cnt += 1
        d["open"].append({"code": code, "name": name, "entry": float(now), "at": t, "date": today,
                          "group": "실험F:새내기주",
                          "features": {"day": round(r, 1), "listed_days": len(closes), "pullback": round(pb, 1),
                                       "value_today_eok": round(v[0] / 1e8)},
                          "market": None})
        print("실험 F", name, f"상장 {len(closes)}일째 · 오늘 {r:+.1f}%")
    bot.save(FILE, d)


def explore_exp(kis, d):
    """탐색 표본 (12/18 존박 '끊임없이 다양한 종목 시도해 경험 쌓기' · 그림자 전용)
    9:05~14:30 매 실행마다 거래대금·급증 상위 종목 중 아직 기록 안 한 업종의 종목 1개를 골라 기록 (하루 최대 15건).
    오늘 상승률·거래 속도·고점 대비 위치·시각·업종을 남겨, 어떤 조건의 종목이 이후 올랐는지 데이터를 빨리 쌓는다."""
    n = bot.now()
    hm = n.strftime("%H:%M")
    if n.weekday() >= 5 or not ("09:05" <= hm <= "14:30"):
        return
    import planner
    today = n.date().isoformat()
    todays = [e for e in d["open"] + d["closed"][-500:] if e.get("date") == today and str(e.get("group", "")).startswith("탐색")]
    if len(todays) >= 15:
        return
    used = {(e.get("features") or {}).get("sector") for e in todays}
    have = {(e["code"], e["date"]) for e in d["open"]} | {(e["code"], e["date"]) for e in d["closed"][-500:]}
    pool = {}
    for b in ("3", "1"):
        try:
            pool.update(planner.ranked(kis, 40, b))
        except Exception:
            pass
    import random
    items = list(pool.items())
    random.shuffle(items)
    frac = min(1.0, max(0.1, ((n.hour - 9) * 60 + n.minute) / 390))
    for code, name in items[:12]:
        if (code, today) in have:
            continue
        r = planner.RANK_RATE.get(code, 0)
        if not (-5 <= r <= 25):
            continue
        sector = ""
        try:
            x = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/inquire-price", timeout=10,
                             headers=kis._h("FHKST01010100"), params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
            sector = (x.json().get("output") or {}).get("bstp_kor_isnm") or ""
        except Exception:
            continue
        time.sleep(0.1)
        if sector in used:
            continue
        try:
            closes = planner.daily(kis, code)
        except Exception:
            continue
        td = planner.TODAY.get(code) or {}
        v = planner.VALUES.get(code, [])
        if len(closes) < 2 or not td.get("high") or not td.get("open") or not v:
            continue
        now = closes[0]
        avgv = sum(v[1:21]) / max(1, len(v[1:21]))
        d["open"].append({"code": code, "name": name, "entry": float(now), "at": n.isoformat(timespec="minutes"), "date": today,
                          "group": "탐색",
                          "features": {"day": round(r, 1), "sector": sector, "hour": n.hour,
                                       "vr": round(v[0] / (avgv * frac), 1) if avgv else None,
                                       "pullback": round((td["high"] - now) / td["high"] * 100, 1),
                                       "above_open": now >= td["open"], "listed_days": len(closes),
                                       "value_avg20_eok": round(avgv / 1e8)},
                          "market": None})
        print("탐색", name, sector, f"{r:+.1f}%")
        break
    bot.save(FILE, d)


def main():
    if not bot.market_open() and "--force" not in sys.argv:
        n = bot.now()
        if not (n.weekday() == 4 and "15:20" <= n.strftime("%H:%M") <= "16:30"):
            print("장 시간이 아님 — 그림자 매매 갱신 생략")
            return
    plan = bot.load(bot.PLAN, {})
    try:
        kis = bot.KIS("real", plan.get("accounts"))
    except Exception:
        kis = bot.KIS(plan.get("mode", "demo"), plan.get("accounts"))
    d = update(kis)
    try:
        experiments(kis, d or load())
        d = load()
        premarket_exp(kis, d)
        d = load()
        rebound_exp(kis, d)
        d = load()
        newlist_exp(kis, d)
        d = load()
        explore_exp(kis, d)
        d = load()
    except Exception as e:
        print("실험 B·C 기록 실패", e)
    try:
        after_sell(kis, d)
        bot.save(FILE, d)
    except Exception as e:
        print("매도 타이밍 채점 실패", e)
    auto_tune(d)


if __name__ == "__main__":
    main()
