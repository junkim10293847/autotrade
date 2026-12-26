"""
학습 데이터를 Firebase(Firestore)에 쌓는다 (12/18 존박 '어플에서 데이터가 축적되게')

- 키: GitHub Secrets 의 FIREBASE_SA (서비스 계정 JSON 전체). 없으면 아무것도 하지 않고 끝난다.
- 쓰기는 이 봇(서비스 계정)만, 읽기는 어플에서 존박 구글 계정으로 로그인했을 때만 (firestore.rules)
- 같은 기록은 같은 문서 ID로 덮어써서 몇 번 돌려도 중복되지 않는다

컬렉션
  trades    : 매도된 매매 한 건씩 (살 때 근거·특징 + 결과)   ← journal.json trades
  samples   : 그림자 기록 한 건씩 (실험 B~F·탐색·탈락 종목, 특징 + 매도 규칙별 결과) ← shadow.json
  daily     : 날짜별 요약 (실현 손익, 투자 비율, 코스피·코스닥)
  lessons   : 교훈 (journal.json lessons)
  meta/summary : 실험·탐색 집계 (어플 첫 화면용, 문서 1개만 읽으면 되게)
"""
import hashlib
import json
import os
import statistics as st
from collections import defaultdict

import bot


def client():
    raw = os.environ.get("FIREBASE_SA")
    if not raw:
        print("FIREBASE_SA 없음 → 동기화 건너뜀 (GitHub Secrets 에 서비스 계정 키를 넣으면 시작)")
        return None
    import firebase_admin
    from firebase_admin import credentials, firestore
    if not firebase_admin._apps:
        txt = raw.strip().lstrip("\ufeff")  # 앞뒤 빈칸·BOM 제거
        if not txt.startswith("{"):
            # 키 내용은 찍지 않고 모양만 알려 준다
            kind = "파일 경로처럼 보임" if txt.lower().endswith(".json") else "예시 코드처럼 보임" if "require" in txt or "admin" in txt[:40] else "JSON이 아님"
            print(f"FIREBASE_SA 형식 오류: 첫 글자가 '{{' 가 아님 ({kind}, 길이 {len(txt)}자). "
                  "서비스 계정 json 파일을 메모장으로 열어 전체를 복사해 다시 넣어 주세요.")
            raise SystemExit(1)
        try:
            info = json.loads(txt)
        except json.JSONDecodeError as e:
            print(f"FIREBASE_SA 형식 오류: JSON 일부가 잘렸거나 깨짐 (위치 {e.pos}, 길이 {len(txt)}자). 파일 전체를 다시 복사해 넣어 주세요.")
            raise SystemExit(1)
        if info.get("type") != "service_account" or info.get("project_id") != "johnpark-trade":
            print(f"FIREBASE_SA 내용 확인 필요: type={info.get('type')}, project_id={info.get('project_id')} (service_account / johnpark-trade 여야 함)")
            raise SystemExit(1)
        firebase_admin.initialize_app(credentials.Certificate(info))
    return firestore.client()


def sid(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:20]


def clean(x):
    """Firestore 에 넣을 수 있게 (NaN·너무 깊은 구조 정리)"""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items() if v is not None}
    if isinstance(x, list):
        return [clean(v) for v in x][:50]
    if isinstance(x, float) and x != x:
        return None
    return x


def result_of(e, rule="D_추적만"):
    r = ((e.get("sim") or {}).get(rule) or {}).get("result")
    return r if r is not None else e.get("last")


def summarize(samples):
    """그룹별·조건별 평균 (매도 규칙 D 추적만 기준, 마감된 것만)"""
    out = {"groups": {}, "by_day": {}, "by_vr": {}, "by_hour": {}, "by_sector": {}}
    g = defaultdict(list)
    buckets = {k: defaultdict(list) for k in ("by_day", "by_vr", "by_hour", "by_sector")}
    for e in samples:
        if not e.get("closed_at"):
            continue
        r = result_of(e)
        if r is None:
            continue
        grp = str(e.get("group", "")).split(":")[0] if str(e.get("group", "")).startswith(("실험", "탈락")) else e.get("group", "")
        g[e.get("group", "")].append(r)
        f = e.get("features") or {}
        day = f.get("day")
        if isinstance(day, (int, float)):
            b = "~0%" if day < 0 else "0~3%" if day < 3 else "3~5%" if day < 5 else "5~8%" if day < 8 else "8~15%" if day < 15 else "15%~"
            buckets["by_day"][b].append(r)
        vr = f.get("vr")
        if isinstance(vr, (int, float)):
            b = "~2배" if vr < 2 else "2~3배" if vr < 3 else "3~5배" if vr < 5 else "5~10배" if vr < 10 else "10배~"
            buckets["by_vr"][b].append(r)
        at = str(e.get("at", ""))
        if len(at) >= 13:
            buckets["by_hour"][at[11:13] + "시"].append(r)
        sec = f.get("sector") or f.get("theme")
        if isinstance(sec, str) and sec:
            buckets["by_sector"][sec].append(r)

    def stat(xs):
        return {"n": len(xs), "avg": round(st.mean(xs), 2), "win": round(100 * sum(1 for x in xs if x > 0) / len(xs))}
    out["groups"] = {k: stat(v) for k, v in g.items() if v}
    for k, b in buckets.items():
        out[k] = {kk: stat(v) for kk, v in b.items() if v}
    return out


def main():
    db = client()
    if db is None:
        return
    journal = bot.load("journal.json", {})
    shadow = bot.load("shadow.json", {})
    state = bot.load(bot.STATE, {})
    market = bot.load("market.json", {})
    status = bot.load(bot.STATUS, {})
    batch, count = db.batch(), 0

    def put(col, doc_id, data):
        nonlocal batch, count
        batch.set(db.collection(col).document(doc_id), clean(data), merge=True)
        count += 1
        if count % 400 == 0:
            batch.commit()
            batch = db.batch()

    for t in journal.get("trades", []):
        put("trades", sid(t.get("id") or (t.get("code"), t.get("sold_at"))), t)
    samples = (shadow.get("closed") or []) + (shadow.get("open") or [])
    for e in samples:
        put("samples", sid(e.get("code"), e.get("date"), e.get("group"), e.get("at")), dict(e, result_d=result_of(e)))
    for l in journal.get("lessons", []):
        put("lessons", str(l.get("id")), l)
    # 날짜별 요약
    days = defaultdict(lambda: {"realized": 0, "sells": 0, "wins": 0})
    for t in state.get("trades", []):
        if t.get("side") == "sell":
            d = str(t.get("date", ""))[:10]
            days[d]["realized"] += t.get("pnl") or 0
            days[d]["sells"] += 1
            days[d]["wins"] += 1 if (t.get("pnl") or 0) > 0 else 0
    today = bot.now().date().isoformat()
    tot = status.get("total") or {}
    days[today].update({"kospi": (market.get("kospi") or {}).get("rate"), "kosdaq": (market.get("kosdaq") or {}).get("rate"),
                        "invested": tot.get("invested"), "limit": tot.get("limit"), "eval_pnl": tot.get("pnl")})
    for d, v in days.items():
        if d >= "2026-12-01":
            put("daily", d, dict(v, date=d))
    summ = summarize(samples)
    summ.update({"updated": bot.now().isoformat(timespec="minutes"), "samples": len(samples),
                 "trades": len(journal.get("trades", [])), "version": open("version.txt").read().strip()})
    put("meta", "summary", summ)
    batch.commit()
    print(f"Firestore 동기화 {count}건 · 표본 {len(samples)} · 매매 {len(journal.get('trades', []))}")


if __name__ == "__main__":
    main()
