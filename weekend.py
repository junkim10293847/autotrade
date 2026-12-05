"""
주말 점검 (존박)

토·일 오전 9시, 오후 8시에 보유 종목의 뉴스·공시 제목을 모아
월요일 주가에 영향을 줄 만한 것(악재·호재)을 골라 weekend.json 에 정리하고 휴대폰으로 알린다.
- 악재: 수사·횡령·소송·유상증자·사임·최대주주 변경·거래정지 등 (봇의 악재 단어와 같음)
- 호재: 수주·공급 계약·흑자 전환·실적 개선·인수·승인·자사주 등
- 같은 업종 미국 ETF의 금요일 밤 등락도 함께 (월요일 아침 분위기 참고)
- ANTHROPIC_API_KEY 가 있으면 Claude 가 종목별로 2~3문장 요약
주문은 하지 않는다 (보기·알림 전용). 새로 찾은 악재·호재가 있을 때만 알림을 보낸다.
"""
import json
import os
from datetime import timedelta

import bot

FILE = "weekend.json"
GOOD_WORDS = ("수주", "공급 계약", "공급계약", "단일판매", "흑자 전환", "흑자전환", "실적 개선", "사상 최대", "최대 실적",
              "인수", "승인", "허가", "자사주", "배당", "목표가 상향", "투자 유치", "특허 취득", "선정", "협약", "MOU")


def collect(nk, code, since):
    """since(YYYYMMDDHHMM) 이후 뉴스·공시 제목"""
    try:
        r = nk.get_read(f"{nk.base}/uapi/domestic-stock/v1/quotations/news-title", timeout=15,
                        headers=nk._h("FHKST01011800"),
                        params={"FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": code,
                                "FID_TITL_CNTT": "", "FID_INPUT_DATE_1": "", "FID_INPUT_HOUR_1": "",
                                "FID_RANK_SORT_CLS_CODE": "", "FID_INPUT_SRNO": ""})
        rows = r.json().get("output") or []
    except Exception as e:
        print(code, "뉴스 조회 실패", e)
        return []
    out, seen = [], set()
    for x in rows:
        t = "".join(ch if ch.isprintable() else " " for ch in (x.get("hts_pbnt_titl_cntt") or "")).strip()
        d, tm = str(x.get("data_dt", "")), str(x.get("data_tm", ""))[:4]
        if not t or t in seen or (d + tm) < since:
            continue
        seen.add(t)
        bad = any(w in t for w in bot.RISK_WORDS) and not any(w in t for w in ("무혐의", "해소", "해제", "철회", "기각"))
        good = not bad and any(w in t for w in GOOD_WORDS)
        out.append({"when": f"{d[4:6]}/{d[6:8]} {tm[:2]}:{tm[2:]}", "title": t, "src": x.get("dorg", ""),
                    "tag": "악재" if bad else "호재" if good else ""})
    return out[:15]


def summarize(name, news, us):
    if not os.environ.get("ANTHROPIC_API_KEY") or not news:
        return None
    try:
        import ask
        facts = "\n".join(f"- {n['when']} {n['title']} ({n['src']})" for n in news)
        if us:
            facts += f"\n[미국 동종 업종 금요일] {us}"
        text, _ = ask.ask_claude(f"주말 동안 나온 {name} 관련 뉴스·공시가 월요일 주가에 줄 영향을 2~3문장으로 정리해줘. "
                                 f"악재·호재가 있으면 분명히, 없으면 '큰 영향 없음'이라고.", facts)
        return text
    except Exception as e:
        print("요약 실패", e)
        return None


def main():
    n = bot.now()
    # 지난 금요일 장 마감(15:30) 이후 소식만
    fri = n - timedelta(days=(n.weekday() - 4) % 7 or (7 if n.weekday() == 4 and n.hour < 16 else 0))
    since = fri.strftime("%Y%m%d") + "1530"
    status = bot.load(bot.STATUS, {})
    held = [(p["code"], p["name"], p.get("rate")) for p in (status.get("positions") or [])]
    plan = bot.load(bot.PLAN, {})
    try:
        nk = bot.KIS("real", plan.get("accounts"))
    except Exception:
        nk = bot.KIS(plan.get("mode", "demo"), plan.get("accounts"))
    import market
    import planner
    prev = bot.load(FILE, {})
    old = {(i["code"], x["title"]) for i in prev.get("items", []) for x in i.get("news", [])} if prev.get("since") == since else set()
    items, alerts = [], []
    for code, name, rate in held:
        news = collect(nk, code, since)
        sector, us_txt = "", None
        try:
            sector = (market.quote(nk, code) or {}).get("sector") or ""
            us, label = planner.us_change(nk, sector)
            if us is not None:
                us_txt = f"{label} {us:+.1f}%"
        except Exception as e:
            print(name, "업종·해외 확인 실패", e)
        bad = [x for x in news if x["tag"] == "악재"]
        good = [x for x in news if x["tag"] == "호재"]
        verdict = "악재 주의" if bad else "호재" if good else ("소식 있음" if news else "특이 없음")
        items.append({"code": code, "name": name, "rate": rate, "verdict": verdict, "sector": sector, "us": us_txt,
                      "news": news, "summary": summarize(name, news, us_txt)})
        for x in bad + good:
            if (code, x["title"]) not in old:
                alerts.append(f"[{x['tag']}] {name}: {x['title'][:50]}")
    data = {"updated": n.isoformat(timespec="minutes"), "since": since, "items": items,
            "note": "월요일 장 시작 전 참고용 · 봇 규칙은 그대로 (악재 뉴스는 월요일 장중에 봇이 즉시 매도 판단)"}
    bot.save(FILE, data)
    if alerts:
        bot.notify("주말 점검 · 보유 종목 소식", "\n".join(alerts[:6]))
    elif not prev or prev.get("since") != since:
        bot.notify("주말 점검", "보유 " + ", ".join(i["name"] for i in items) + " · 주가에 영향 줄 큰 소식 없음" if items else "보유 종목 없음")
    print(json.dumps({i["name"]: (i["verdict"], len(i["news"]), i["us"]) for i in items}, ensure_ascii=False))


if __name__ == "__main__":
    main()
