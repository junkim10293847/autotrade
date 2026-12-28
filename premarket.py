"""
장 시작 전 준비 목록 (존박 12/11 승인 · 그림자 기록 전용, 실제 주문 없음)

평일 08:45에 실행:
1. 전 거래일 15:30 이후 뉴스·공시 제목을 모은다
   - 종목 미지정 전체 뉴스(제목에 붙은 종목 코드)
   - 전날 거래대금 상위 종목 각각의 뉴스
2. 호재 단어가 들어간 소식이 있는 종목을 업종별로 묶고, 밤사이 미국 같은 업종 ETF 등락을 붙여 점수를 매긴다
3. 악재 단어·사고 이력·거래대금 100억 미만은 뺀다
4. 상위 업종의 종목 5~10개를 premarket.json 에 저장
→ 9:05~9:40에 shadow.py 가 목록 종목 중 실제로 오르기 시작한 것(+1~6%, 시가 위, 거래 속도 3배 이상)을
  '실험D:장전 준비' 로 그림자 기록한다 (하루 3건)
"""
import json
import os
import time
from datetime import timedelta

import bot
import planner
from weekend import GOOD_WORDS

FILE = "premarket.json"
EXTRA_GOOD = ("정책", "지원", "육성", "수주", "특허", "양자", "AI", "인공지능", "로봇", "원전", "방산", "수출", "계약",
              "신약", "임상", "허가", "상향", "호실적", "최대", "급증", "독점", "공급", "국책", "선점")
GOOD = tuple(dict.fromkeys(GOOD_WORDS + EXTRA_GOOD))
NEG = ("무혐의", "해소", "해제", "철회", "기각")


def prev_close_stamp(n):
    """직전 거래일 15:30 (주말이면 금요일)"""
    d = n - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d") + "1530"


def news(kis, code=""):
    try:
        r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/news-title", timeout=15,
                         headers=kis._h("FHKST01011800"),
                         params={"FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": code,
                                 "FID_TITL_CNTT": "", "FID_INPUT_DATE_1": "", "FID_INPUT_HOUR_1": "",
                                 "FID_RANK_SORT_CLS_CODE": "", "FID_INPUT_SRNO": ""})
        return r.json().get("output") or []
    except Exception as e:
        print("뉴스 조회 실패", code or "전체", e)
        return []


def tag(title):
    bad = any(w in title for w in bot.RISK_WORDS) and not any(w in title for w in NEG)
    good = (not bad) and any(w in title for w in GOOD)
    return "악재" if bad else "호재" if good else ""


def collect(kis, since):
    """종목코드 → {name, good:[제목], bad:[제목]}"""
    found = {}

    def add(code, name, title, when):
        if not code or len(code) != 6 or when < since:
            return
        t = tag(title)
        if not t:
            return
        f = found.setdefault(code, {"name": name, "good": [], "bad": []})
        key = "good" if t == "호재" else "bad"
        if title not in f[key]:
            f[key].append(title)

    # 1) 전체 뉴스: 제목에 붙은 종목 코드(iscd1~10)
    for x in news(kis):
        title = "".join(ch if ch.isprintable() else " " for ch in (x.get("hts_pbnt_titl_cntt") or "")).strip()
        when = str(x.get("data_dt", "")) + str(x.get("data_tm", ""))[:4]
        for i in range(1, 11):
            add(str(x.get(f"iscd{i}") or "").strip(), (x.get(f"kor_isnm{i}") or "").strip(), title, when)
    time.sleep(0.2)
    # 2) 전날 거래대금 상위 종목 각각
    try:
        top = planner.ranked(kis, 40, "3")
    except Exception as e:
        print("거래대금 상위 조회 실패", e)
        top = {}
    for code, name in list(top.items())[:40]:
        for x in news(kis, code)[:15]:
            title = "".join(ch if ch.isprintable() else " " for ch in (x.get("hts_pbnt_titl_cntt") or "")).strip()
            when = str(x.get("data_dt", "")) + str(x.get("data_tm", ""))[:4]
            add(code, name, title, when)
        time.sleep(0.12)
    return found


def main():
    n = bot.now()
    plan = bot.load(bot.PLAN, {})
    try:
        kis = bot.KIS("real", plan.get("accounts"))
    except Exception:
        kis = bot.KIS(plan.get("mode", "demo"), plan.get("accounts"))
    since = prev_close_stamp(n)
    found = collect(kis, since)
    print("호재·악재 소식 종목", len(found))
    min_value = float(plan.get("min_value_krw", 10_000_000_000))
    rows = []
    for code, f in found.items():
        if f["bad"] or not f["good"]:
            continue  # 악재가 하나라도 있으면 뺀다
        try:
            closes = planner.daily(kis, code)
        except Exception as e:
            print(f["name"], "일봉 실패", e)
            continue
        time.sleep(0.12)
        if len(closes) < 21:
            continue
        if min(closes[i] / closes[i + 1] - 1 for i in range(len(closes) - 1)) <= -0.15:
            continue  # 사고 이력
        if planner.avg_value(code) < min_value:
            continue
        sector = ""
        try:
            r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/inquire-price", timeout=10,
                             headers=kis._h("FHKST01010100"),
                             params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
            sector = (r.json().get("output") or {}).get("bstp_kor_isnm") or ""
        except Exception as e:
            print(f["name"], "업종 조회 실패", e)
        time.sleep(0.12)
        us, label = planner.us_change(kis, sector)
        rows.append({"code": code, "name": f["name"], "sector": sector, "news": f["good"][:3], "n_good": len(f["good"]),
                     "us": us, "us_label": label, "value_avg20_eok": round(planner.avg_value(code) / 1e8)})
    # 업종 점수: 호재 종목 수 + 호재 건수/2 + 미국 동종 등락(±3% 상한)
    sec = {}
    for r in rows:
        s = sec.setdefault(r["sector"] or "기타", {"stocks": 0, "good": 0, "us": r["us"]})
        s["stocks"] += 1
        s["good"] += r["n_good"]
    for k, s in sec.items():
        us = s["us"] if s["us"] is not None else 0
        s["score"] = round(s["stocks"] + s["good"] / 2 + max(-3, min(3, us)), 2)
    for r in rows:
        us = r["us"] if r["us"] is not None else 0
        r["score"] = round(sec[r["sector"] or "기타"]["score"] + r["n_good"] + max(-3, min(3, us)) / 2, 2)
    rows.sort(key=lambda r: -r["score"])
    picks = rows[:10]
    data = {"date": n.date().isoformat(), "created": n.isoformat(timespec="minutes"), "since": since,
            "sectors": dict(sorted(sec.items(), key=lambda kv: -kv[1]["score"])[:5]),
            "picks": picks,
            "note": "장 시작 전 준비 목록 · 그림자 기록 전용(실제 주문 없음) · 9:05~9:40에 오르기 시작하면 '실험D:장전 준비'로 기록"}
    bot.save(FILE, data)
    # v142: 아침 브리핑 알림 (쓰론의 '매일 아침 브리핑' 같은 기능) — 밤사이 소식으로 오늘 볼 업종·종목 + 보유 종목
    try:
        st = json.load(open(bot.STATUS, encoding="utf-8")) if os.path.exists(bot.STATUS) else {}
        held = [f"{p_['name']} {p_['rate']:+.1f}%" for p_ in (st.get("positions") or [])]
        secs = [f"{k}({'+' if (v.get('us') or 0) >= 0 else ''}{v.get('us') if v.get('us') is not None else '-'}%)" for k, v in list(data["sectors"].items())[:3]]
        body = (f"오늘 볼 업종: {', '.join(secs) or '-'}\n"
                f"준비 종목: {', '.join(p_['name'] for p_ in picks[:5]) or '-'}\n"
                f"보유: {', '.join(held) or '없음'}\n"
                f"(괄호는 밤사이 미국 같은 업종 ETF 등락)")
        if bot.load(bot.PLAN, {}).get("morning_brief_push"):
            bot.notify("아침 브리핑", body)
    except Exception as e:
        print("아침 브리핑 알림 실패", e)
    print(json.dumps({"업종": {k: v["score"] for k, v in data["sectors"].items()},
                      "종목": [(p["name"], p["sector"], p["score"]) for p in picks]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
