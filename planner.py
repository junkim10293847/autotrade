"""
주간 매수 계획 자동 작성 — 우량주 눌림목 (존박)

매주 일요일 저녁 실행. 우량주 목록에서 아래 조건을 모두 통과한 종목 중 점수 상위 3개를
plan.json 의 proposal 로 올리고 휴대폰으로 알림을 보낸다. 실제 매수는 앱에서 컨펌해야 시작된다.

조건 (최근 100거래일 기준) — 아래 score() 설명 참고
- 장기 상승 추세: 종가가 60일 평균 위
- 눌림: 60일 최고가 대비 -8% ~ -25%
- 단기 조정 중: 종가가 20일 평균 아래
- 급락 중 아님: 최근 5일 하락이 -12% 이내
점수 = 눌림 폭 + 60일선 위 여유 (깊게 빠졌지만 추세는 살아 있는 종목 우선)
"""
import json
import os
import sys
import time
from datetime import timedelta

import requests

import bot
import market

# 코스피 대형 우량주 약 100개 (plan.json 의 "universe" 로 바꿀 수 있음)
UNIVERSE = {
    "005930": "삼성전자", "000660": "SK하이닉스", "005380": "현대차", "000270": "기아",
    "012330": "현대모비스", "035420": "NAVER", "051910": "LG화학", "006400": "삼성SDI",
    "207940": "삼성바이오로직스", "068270": "셀트리온", "105560": "KB금융", "055550": "신한지주",
    "086790": "하나금융지주", "316140": "우리금융지주", "138040": "메리츠금융지주", "032830": "삼성생명",
    "000810": "삼성화재", "028260": "삼성물산", "066570": "LG전자", "003550": "LG",
    "017670": "SK텔레콤", "030200": "KT", "033780": "KT&G", "018260": "삼성에스디에스",
    "012450": "한화에어로스페이스", "009540": "HD한국조선해양", "034020": "두산에너빌리티",
    "010130": "고려아연", "005490": "POSCO홀딩스", "096770": "SK이노베이션",
    "373220": "LG에너지솔루션", "035720": "카카오", "323410": "카카오뱅크", "259960": "크래프톤",
    "036570": "엔씨소프트", "352820": "하이브", "009150": "삼성전기", "011070": "LG이노텍",
    "034730": "SK", "003670": "포스코퓨처엠", "086280": "현대글로비스", "000720": "현대건설",
    "028050": "삼성E&A", "010140": "삼성중공업", "042660": "한화오션", "329180": "HD현대중공업",
    "267260": "HD현대일렉트릭", "064350": "현대로템", "047810": "한국항공우주", "079550": "LIG넥스원",
    "024110": "기업은행", "006800": "미래에셋증권", "071050": "한국금융지주", "015760": "한국전력",
    "090430": "아모레퍼시픽", "097950": "CJ제일제당", "271560": "오리온", "021240": "코웨이",
    "161390": "한국타이어앤테크놀로지", "128940": "한미약품", "000100": "유한양행", "010950": "S-Oil",
    # v7: 코스피 시가총액 상위 약 100위까지
    "003490": "대한항공", "078930": "GS", "004020": "현대제철", "011780": "금호석유",
    "001040": "CJ", "005830": "DB손해보험", "000150": "두산", "241560": "두산밥캣",
    "010620": "HD현대미포", "267250": "HD현대", "042700": "한미반도체", "000880": "한화",
    "009830": "한화솔루션", "272210": "한화시스템", "029780": "삼성카드", "016360": "삼성증권",
    "039490": "키움증권", "005940": "NH투자증권", "088350": "한화생명", "001450": "현대해상",
    "282330": "BGF리테일", "139480": "이마트", "023530": "롯데쇼핑", "004990": "롯데지주",
    "011170": "롯데케미칼", "051900": "LG생활건강", "032640": "LG유플러스", "034220": "LG디스플레이",
    "006260": "LS", "010120": "LS ELECTRIC", "047050": "포스코인터내셔널", "002380": "KCC",
    "004370": "농심", "007310": "오뚜기", "036460": "한국가스공사", "180640": "한진칼",
    "012750": "에스원", "302440": "SK바이오사이언스", "326030": "SK바이오팜", "011790": "SKC",
    "402340": "SK스퀘어", "035250": "강원랜드", "008770": "호텔신라", "069960": "현대백화점",
}
PICKS = 3

# 같은 업종 중복을 피하기 위한 대략적인 업종 묶음 (없으면 종목 자체가 하나의 업종)
SECTORS = {
    "반도체": ["005930", "000660", "042700", "009150", "011070", "402340"],
    "2차전지": ["373220", "006400", "003670", "051910", "096770", "011790", "010130"],
    "자동차": ["005380", "000270", "012330", "161390", "086280"],
    "금융": ["105560", "055550", "086790", "316140", "138040", "024110", "071050", "029780"],
    "보험": ["032830", "000810", "005830", "088350", "001450"],
    "증권": ["006800", "016360", "039490", "005940"],
    "조선": ["009540", "010140", "042660", "329180", "010620", "267250"],
    "방산·항공": ["012450", "064350", "047810", "079550", "272210", "003490"],
    "전력기기": ["267260", "010120", "006260", "034020"],
    "바이오": ["207940", "068270", "128940", "000100", "302440", "326030"],
    "인터넷·게임": ["035420", "035720", "323410", "259960", "036570", "352820"],
    "통신": ["017670", "030200", "032640"],
    "음식료": ["097950", "271560", "004370", "007310", "033780", "001040"],
    "유통·소비": ["090430", "051900", "021240", "282330", "139480", "023530", "069960", "008770", "035250", "004990"],
    "건설": ["000720", "028050", "002380"],
    "화학·정유": ["011170", "009830", "010950", "078930", "011780"],
    "철강·소재": ["005490", "004020", "047050"],
}
SECTOR_OF = {c: k for k, v in SECTORS.items() for c in v}
INDEX_PROXY = "069500"  # KODEX 200 (코스피200 추종 ETF)로 시장 흐름 판단


def regime(kis):
    """시장 상태: up(상승장) / down(하락·조정장). KODEX 200 종가 기준
    상승장 = 20일선 위 + 최근 5일 상승 + 20일선이 60일선 위"""
    try:
        c = daily(kis, INDEX_PROXY)
    except Exception as e:
        print("시장 흐름 조회 실패", e)
        return "down", {}
    if len(c) < 60:
        return "down", {}
    ma20, ma60 = sum(c[:20]) / 20, sum(c[:60]) / 60
    wk = (c[0] / c[5] - 1) * 100
    m20 = (c[0] / c[20] - 1) * 100
    info = {"vs20": round((c[0] / ma20 - 1) * 100, 1), "wk5": round(wk, 1), "m20": round(m20, 1),
            "ma20_over_60": ma20 > ma60}
    up = c[0] > ma20 and wk > 0 and ma20 > ma60
    return ("up" if up else "down"), info


def lead_score(closes, mkt_m20, mkt_wk5=None):
    """주도주 점수 (상승장용): 고점 근처에서 시장보다 강하게 오르는 우량주
    조건: 60일 고점 대비 -7% 이내, 종가 > 20일선 > 60일선, 20일 수익률 +5~+35%,
          20일선 대비 +12% 이하(너무 과열된 것 제외), 최근 5일 -5% 이상(꺾이는 중 아님), 하루 ±10% 급변 없음"""
    if len(closes) < 60:
        return None
    c = closes[0]
    ma20, ma60 = sum(closes[:20]) / 20, sum(closes[:60]) / 60
    high = max(closes[:60])
    dd = (c / high - 1) * 100
    m20 = (c / closes[20] - 1) * 100
    wk = (c / closes[5] - 1) * 100
    vs20 = (c / ma20 - 1) * 100
    moves = [abs(closes[i] / closes[i + 1] - 1) * 100 for i in range(20)]
    if not (dd >= -7 and c > ma20 > ma60 and 5 <= m20 <= 35 and vs20 <= 12 and wk >= -5 and max(moves) < 10):
        return None
    rel = m20 - mkt_m20
    if rel <= 0:
        return None
    if mkt_wk5 is not None and mkt_wk5 >= 3 and wk < mkt_wk5 * 0.7:
        return None  # 반등장인데 최근 5일 시장 상승을 못 따라감 = 떨어질 때 덜 빠진 방어주일 뿐, 주도주가 아님
    return {"dd": round(dd, 1), "above60": round((c / ma60 - 1) * 100, 1), "close": c, "tier": "lead",
            "score": rel + 0.5 * wk - abs(vs20 - 5) * 0.3,
            "detail": {"close": round(c), "high60": round(high), "ma20": round(ma20), "ma60": round(ma60),
                       "dd": round(dd, 1), "vs20": round(vs20, 1), "vs60": round((c / ma60 - 1) * 100, 1),
                       "wk5": round(wk, 1), "m20": round(m20, 1), "rel": round(rel, 1),
                       "max_move": round(max(moves), 1), "run_up": 0}}


RANK_RATE = {}  # 순위 조회 때 받은 오늘 등락률(%)


def ranked(kis, n=30, blng="3"):
    """거래대금 상위 종목 (코스피·코스닥 각각). ETF·ETN·스팩·우선주·리츠 제외. 실패하면 빈 목록"""
    out = {}
    bad = ("KODEX", "TIGER", "KBSTAR", "RISE", "ACE", "SOL", "HANARO", "KOSEF", "ARIRANG", "PLUS", "ETN", "스팩", "리츠")
    for iscd in ("0001", "1001"):
        try:
            r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/volume-rank", timeout=15,
                             headers=kis._h("FHPST01710000"),
                             params={"FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "20171",
                                     "FID_INPUT_ISCD": iscd, "FID_DIV_CLS_CODE": "1", "FID_BLNG_CLS_CODE": blng,
                                     "FID_TRGT_CLS_CODE": "111111111", "FID_TRGT_EXLS_CLS_CODE": "0000000000",
                                     "FID_INPUT_PRICE_1": "2000", "FID_INPUT_PRICE_2": "", "FID_VOL_CNT": "",
                                     "FID_INPUT_DATE_1": ""})
            rows = r.json().get("output") or []
        except Exception as e:
            print("거래대금 순위 조회 실패", iscd, e)
            continue
        k = 0
        for x in rows:
            code, name = str(x.get("mksc_shrn_iscd", "")).strip(), str(x.get("hts_kor_isnm", "")).strip()
            if len(code) != 6 or not code.isdigit() or not code.endswith("0") or not name:
                continue  # 끝자리가 0이 아니면 우선주 등
            if any(b in name.upper() for b in bad) or name.endswith("우") or "호" in name[-2:]:
                continue
            out[code] = name
            try:
                RANK_RATE[code] = float(x.get("prdy_ctrt") or 0)
            except ValueError:
                pass
            k += 1
            if k >= n:
                break
        time.sleep(0.2)
    return out


def daily(kis, code):
    end = bot.now().date()
    start = end - timedelta(days=160)
    r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", timeout=20,
                     headers=kis._h("FHKST03010100"),
                     params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
                             "FID_INPUT_DATE_1": start.strftime("%Y%m%d"), "FID_INPUT_DATE_2": end.strftime("%Y%m%d"),
                             "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0"})
    rows = [x for x in r.json().get("output2", []) or [] if x.get("stck_clpr")]
    VALUES[code] = [float(x.get("acml_tr_pbmn") or 0) for x in rows]  # 하루 거래대금(원), 최신이 앞
    if rows and str(rows[0].get("stck_bsop_date")) == end.strftime("%Y%m%d"):
        TODAY[code] = {"open": float(rows[0].get("stck_oprc") or 0), "high": float(rows[0].get("stck_hgpr") or 0)}
    else:
        TODAY.pop(code, None)
    return [float(x["stck_clpr"]) for x in rows]  # 최신이 앞


VALUES = {}
REJ = {}
DEFENSIVE = [False]  # 지수 밀림 중 → 역행 강세 종목만
LOOSE = []  # 차선 모멘텀 후보 (엄격 후보가 모자라면 채움)
RECLAIMED = set()  # 고가를 다시 넘은 종목 (이번 계획에서 장중 밀림 검사 면제)
REBREAK = {}  # 재돌파 감시 목록 (장중 밀림으로 뺀 종목 중 오늘 오른 상태인 것)
REJ_LIST = []  # 그림자 매매용: (코드, 이름, 가격, 탈락 사유)
TODAY = {}  # 장중이면 오늘 시가·고가


def fading(code, close):
    """장중 밀리는 중인가: 지금 값이 오늘 시가 아래이거나 오늘 고가보다 3% 넘게 밀렸으면 True
    (아침에 반짝 오르고 밀리는 종목을 사지 않기 위해)"""
    t = TODAY.get(code)
    if not t or not t["open"] or not t["high"]:
        return False
    return close < t["open"] or close < t["high"] * 0.97


def avg_value(code, n=20):
    v = [x for x in VALUES.get(code, [])[:n] if x > 0]
    return sum(v) / len(v) if v else 0


def score(closes):
    """1순위(strict): 60일선 위 + 고점 대비 -8~-25% + 20일선 아래
       2순위(relaxed): 60일선 -5% 이내 + 고점 대비 -5~-25% — 1순위가 3개 안 되면 채움"""
    if len(closes) < 60:
        return None
    c = closes[0]
    ma20 = sum(closes[:20]) / 20
    ma60 = sum(closes[:60]) / 60
    dd = (c / max(closes[:60]) - 1) * 100
    wk = (c / closes[5] - 1) * 100
    above = (c / ma60 - 1) * 100
    # 변동성 큰 종목(최근 20일 하루 ±10% 이상 또는 +40% 이상 급등 이력)은 '공격' 후보로 따로 본다
    moves = [abs(closes[i] / closes[i + 1] - 1) * 100 for i in range(20)]
    run_up = (max(closes[:20]) / min(closes[:40]) - 1) * 100
    volatile = max(moves) >= 10 or run_up >= 40
    high = max(closes[:60])
    vs20 = (c / ma20 - 1) * 100
    detail = {"close": round(c), "high60": round(high), "ma20": round(ma20), "ma60": round(ma60),
              "dd": round(dd, 1), "vs20": round(vs20, 1), "vs60": round(above, 1), "wk5": round(wk, 1),
              "max_move": round(max(moves), 1), "run_up": round(run_up, 1)}
    if volatile:
        # 공격: 큰 흐름(60일선 위)은 살아 있고 급등 뒤 -5~-35% 쉬어가는 중, 최근 5일 -20% 넘는 붕괴는 제외
        if wk <= -20 or not (-35 <= dd <= -5) or c <= ma60:
            return None
        return {"dd": round(dd, 1), "above60": round(above, 1), "close": c, "tier": "attack",
                "score": -dd + min(above, 60), "detail": detail}
    if wk <= -12 or not (-25 <= dd <= -5):
        return None
    if c > ma60 and dd <= -8 and c < ma20:
        tier = 1
    elif above >= -5:
        tier = 2
    else:
        return None
    high = max(closes[:60])
    vs20 = (c / ma20 - 1) * 100
    return {"dd": round(dd, 1), "above60": round(above, 1), "close": c, "tier": tier,
            "score": (100 if tier == 1 else 0) - dd + above, "detail": detail}


SECTOR = {}   # 종목 → 업종명 (증권사 현재가 조회의 업종)
THEMES = "themes.json"  # v116: 날짜별 뜨거운 테마 기록 (첫날 판단용)
STALE_HOT = {}  # v116: 최근 3거래일 안에 이미 뜨거웠던 테마
HOT = {}      # 지금 뜨거운 업종 → {"n": 3% 이상 오른 종목 수, "avg": 평균 상승률, "names": [...]}


def sector_heat(kis, pool):
    """테마 감지: 지금 거래가 몰리는 종목 중 +3% 이상 오른 것들의 업종을 모아,
    같은 업종에서 3종목 이상 함께 오르면 '뜨거운 테마'로 본다 (예: 전력망 법안 → 전선·전기장비 동반 급등)"""
    groups = {}
    for code, name in pool.items():
        if RANK_RATE.get(code, 0) < 3:
            continue
        try:
            r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/inquire-price", timeout=10,
                             headers=kis._h("FHKST01010100"), params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
            sec = (r.json().get("output") or {}).get("bstp_kor_isnm") or ""
        except Exception:
            sec = ""
        time.sleep(0.06)
        if sec:
            SECTOR[code] = sec
            groups.setdefault(sec, []).append((name, RANK_RATE.get(code, 0)))
    HOT.clear()
    for sec, xs in groups.items():
        if len(xs) >= 3:
            HOT[sec] = {"n": len(xs), "avg": round(sum(r for _, r in xs) / len(xs), 1),
                        "names": [n for n, _ in sorted(xs, key=lambda x: -x[1])][:5]}
    # v116 (12/11 존박 · 자동 보완): 테마 첫날만 탄다. 최근 3거래일 안에 이미 뜨거웠던 업종은 '이미 오른 테마'로 보고 테마 대접을 하지 않는다
    #   근거: 첫날 테마(12/3 전력망, 12/8 철강)는 수익, 반복 테마(12/10 보안 4번째·전기전자)는 다음 날 갭하락 손절
    STALE_HOT.clear()
    try:
        today = bot.now().date().isoformat()
        hist = bot.load(THEMES, {})
        day = hist.setdefault(today, {})
        for sec, h in HOT.items():
            day[sec] = max(day.get(sec, 0), h["avg"])
        fresh = int((bot.load(bot.PLAN, {}) or {}).get("theme_fresh_days", 1))  # v131: 3 → 1거래일 (12/18 존박 '여러 테마주 모의로 사보기')
        past = sorted(d for d in hist if d < today)[-fresh:] if fresh > 0 else []
        for sec in list(HOT):
            seen = [d for d in past if sec in hist[d]]
            if seen:
                STALE_HOT[sec] = dict(HOT.pop(sec), seen=seen)
        keep = sorted(hist)[-10:]
        bot.save(THEMES, {d: hist[d] for d in keep})
        if STALE_HOT:
            print("이미 오른 테마(최근 3거래일 안에 뜨거웠음) → 테마 대접 안 함", {k: v["seen"] for k, v in STALE_HOT.items()})
    except Exception as e:
        print("테마 기록 실패", e)
    if HOT:
        print("뜨거운 테마(첫날)", HOT)
    return HOT


def hot(code):
    return SECTOR.get(code) in HOT


US_BENCH = [  # 국내 업종 → 미국 동종 ETF (밤사이 해외 흐름 확인용)
    (("반도체", "전기·전자", "전기전자"), ("SOXX", "NAS", "미국 반도체")),
    (("IT", "소프트웨어", "통신", "서비스"), ("CIBR", "NAS", "미국 사이버보안")),
    (("의약", "제약", "바이오", "의료"), ("XBI", "AMS", "미국 바이오")),
    (("화학",), ("LIT", "AMS", "미국 2차전지")),
    (("전기장비", "기계", "전기가스", "전력"), ("GRID", "NAS", "미국 전력망")),
]
US_CACHE = {}


def us_change(kis, sector):
    """그 업종과 비슷한 미국 ETF의 전날 밤 등락률(%). 못 구하면 None"""
    bench = next((b for keys, b in US_BENCH if any(k in (sector or "") for k in keys)), None)
    if not bench:
        return None, None
    sym, excd, label = bench
    if sym not in US_CACHE:
        try:
            # 가장 최근에 끝난 미국 정규장 하루 등락률 (일별 시세 첫 줄)
            r = kis.get_read(f"{kis.base}/uapi/overseas-price/v1/quotations/dailyprice", timeout=10,
                             headers=kis._h("HHDFS76240000"),
                             params={"AUTH": "", "EXCD": excd, "SYMB": sym, "GUBN": "0", "BYMD": "", "MODP": "1"})
            rows = r.json().get("output2") or []
            rows = [x for x in rows if x.get("clos")]
            from zoneinfo import ZoneInfo
            et = bot.now().astimezone(ZoneInfo("America/New_York"))
            if rows and str(rows[0].get("xymd")) == et.strftime("%Y%m%d") and et.hour < 16:
                rows = rows[1:]  # 아직 안 끝난 오늘 미국장 줄은 빼고, 마지막으로 끝난 장 기준
            if len(rows) >= 2:
                c0, c1 = float(rows[0]["clos"]), float(rows[1]["clos"])
                US_CACHE[sym] = round((c0 / c1 - 1) * 100, 2) if c1 else None
                print("해외", sym, rows[0].get("xymd"), c0, US_CACHE[sym])
            else:
                US_CACHE[sym] = None
        except Exception as e:
            print("해외 시세 실패", sym, e)
            US_CACHE[sym] = None
    return US_CACHE[sym], f"{label}({sym})"


def peers_of(code, sector, n=5):
    """같은 업종으로 확인된 다른 종목들 (지금 돈이 몰리는 후보군 안에서)"""
    return [c for c, s in SECTOR.items() if s == sector and c != code][:n]


def mom_score(code, closes):
    """모멘텀(당일 강세 지속형): 지금 돈이 몰리며 오르고, 고가 근처에서 버티는 종목.
    장중에만: 오늘 +2~+7%, 시가 위, 고가 대비 -1.5% 이내, 오늘 거래대금이 이미 20일 평균 이상, 종가 > 20일선"""
    t = TODAY.get(code)
    v = VALUES.get(code, [])
    if not t or len(closes) < 21 or len(v) < 21 or not t["high"]:
        return None
    c = closes[0]
    day = (c / closes[1] - 1) * 100
    avg = sum(x for x in v[1:21]) / 20
    # 장중이면 지금까지 흐른 시간 비율로 환산 (예: 12시면 하루의 약 46%) → 하루 기준 몇 배 속도로 거래되는지
    n = bot.now()
    frac = min(1.0, max(0.1, ((n.hour - 9) * 60 + n.minute) / 390))
    vr = v[0] / (avg * frac) if avg else 0
    ma20 = sum(closes[:20]) / 20
    top = 12 if (hot(code) or code in RECLAIMED) else 7  # 뜨거운 테마는 +12%까지 따라간다 (상한가 근처는 제외)
    strict = 2 <= day <= top and c > t["open"] and c >= t["high"] * 0.98 and vr >= 1.5 and c > ma20
    if DEFENSIVE[0]:
        # 지수가 밀리는 날: +3% 이상, 고가 -1% 안쪽, 거래 속도 2배 이상인 종목만 (차선 후보 없음)
        if not (3 <= day <= top and c > t["open"] and c >= t["high"] * 0.99 and vr >= 2 and c > ma20):
            return None
        strict = True
    # 차선: 엄격한 조건엔 조금 못 미치지만 여전히 오르는 중인 종목 (돈을 놀리지 않기 위한 예비 후보)
    loose = not DEFENSIVE[0] and 1.5 <= day <= top and c > t["open"] and c >= t["high"] * 0.97 and vr >= 1.2 and c > ma20
    if not (strict or loose):
        return None
    high = max(closes[:60]) if len(closes) >= 60 else max(closes)
    ma60 = sum(closes[:60]) / min(60, len(closes))
    return {"tier": "mom", "close": c, "dd": round((c / high - 1) * 100, 1), "above60": round((c / ma60 - 1) * 100, 1),
            "score": day * min(vr, 5) * (2 if (hot(code) or code in RECLAIMED) else 1), "day": round(day, 1), "vr": round(vr, 1),
            "rebreak": code in RECLAIMED, "loose": not strict, "defensive": DEFENSIVE[0],
            "theme": SECTOR.get(code) if hot(code) else None,
            "detail": {"close": round(c), "open": round(t["open"]), "high": round(t["high"]), "day": round(day, 1),
                       "vr": round(vr, 1), "ma20": round(ma20)}}


def size_mult(day=None, pb=None, dd=None, theme_avg=None, vr=None, loose=False, defensive=False, good_news=None, top_sector=False):
    """v141 (존박 12/27 '똑같이 나누지 말고 많이 오를 것 같으면 많이 사라'): 확신 점수로 한 종목에 넣을 돈을 정한다.
    근거(12/7~12/24 실제·그림자): 당일 +5~8%, 고점에서 0.5~1.5% 눌림, 60일 고점에서 8% 넘게 내려와 있음이 성적이 가장 좋았음.
    기본 몫(한도의 1/3) × 0.5~1.6배. 반환: (배수, 이유 목록)"""
    m, why = 1.0, []
    if day is not None and 5 <= day < 8: m += 0.25; why.append("상승폭 +5~8%")
    if pb is not None and 0.5 <= pb <= 1.5: m += 0.25; why.append("고점에서 살짝 눌림")
    if dd is not None and dd <= -8: m += 0.25; why.append("60일 고점과 거리 있음")
    if theme_avg is not None and theme_avg >= 2: m += 0.2; why.append("테마 관련주 강함")
    if vr is not None and vr >= 3: m += 0.15; why.append("거래 속도 3배 이상")
    if good_news: m += 0.2; why.append(f"오늘 호재 소식({good_news})")
    if top_sector: m += 0.15; why.append("아침 브리핑 상위 업종")
    if loose: m -= 0.3; why.append("차선 후보")
    if defensive: m -= 0.2; why.append("역행 강세(시장 약함)")
    return max(0.5, min(1.6, round(m, 2))), why

def today_good_news(items):
    """v143: 오늘 날짜 뉴스·공시 제목에서 호재 단어(수주·공급계약·실적 개선 등) 찾기 → 단어 또는 None"""
    from weekend import GOOD_WORDS
    td = bot.now().strftime("%m/%d")
    for x in items or []:
        if x.get("date") == td:
            for w in GOOD_WORDS:
                if w in x.get("title", ""):
                    return w
    return None


def top_sectors(n=3):
    """v143: 오늘 아침 브리핑(premarket.json) 점수 상위 업종 이름"""
    try:
        d = json.load(open("premarket.json", encoding="utf-8"))
        if d.get("date") != bot.now().date().isoformat():
            return set()
        return set(list((d.get("sectors") or {}).keys())[:n])
    except Exception:
        return set()


def reasons(p):
    """앱에서 종목을 눌렀을 때 보여줄 추천 사유 (쉬운 말로)"""
    d = p["detail"]
    won = lambda v: f"{v:,}원"
    r = []
    if p["tier"] == "mom":
        r.append(f"모멘텀: 오늘 {d['day']:+.1f}% 오르는 중이고, 거래 속도가 20일 평균의 {d['vr']}배입니다 (지금 돈이 몰리는 종목).")
        r.append(f"시가 {won(d['open'])}보다 위, 오늘 고가 {won(d['high'])} 근처에서 버티는 중이라 힘이 유지되고 있습니다.")
        r.append("주의: 오르는 종목을 따라 사는 방식이라, 2% 안팎에서 빨리 반응이 없으면 다음 날 교체합니다.")
        return r
    if p["tier"] == "lead":
        r.append(f"주도주(상승장): 최근 20일 {d['m20']:+.1f}%로 코스피200보다 {d['rel']:.1f}%p 강하게 오르고, "
                 f"60일 고점({d['high60']:,}원) 대비 {d['dd']}%로 고점 근처입니다.")
        r.append(f"종가가 20일 평균({d['ma20']:,}원)보다 {d['vs20']:+.1f}%, 60일 평균보다 {d['vs60']:+.1f}% 위 — 상승 추세가 이어지는 중입니다.")
        r.append(f"최근 5거래일 {d['wk5']:+.1f}% · 하루 최대 변동 {d['max_move']}%로 과열·급변은 아닌 것으로 봤습니다.")
        r.append("주의: 이미 오른 종목을 사는 방식이라 꺾일 때 손절이 빨리 나올 수 있습니다.")
        return r
    if p["tier"] == "attack":
        r.append(f"공격 슬롯: 최근 20일 하루 최대 {d['max_move']}% 움직이거나 {d['run_up']}% 급등한 변동성 큰 종목입니다. "
                 "크게 오를 수 있지만 크게 빠질 수도 있어 손절·익절 폭을 넓게 따로 적용합니다.")
    elif p["tier"] == 1:
        r.append("눌림목: 큰 흐름은 오르는 중인데 최근 일시적으로 빠진 상태라, 반등을 노리기 좋은 자리로 판단했습니다.")
    else:
        r.append("조정 초입: 최근 고점에서 내려오기 시작했지만 아직 큰 흐름이 꺾이지 않은 상태입니다. 눌림목 후보가 부족해 채운 종목이라 확신도는 한 단계 낮습니다.")
    r.append(f"최근 60거래일 최고가 {won(d['high60'])} → 현재 {won(d['close'])}, 고점 대비 {d['dd']}% 내려와 있습니다.")
    r.append(f"60일 평균가 {won(d['ma60'])} 대비 {d['vs60']:+}% — " + ("평균 위에 있어 중기 상승 흐름이 유지되고 있습니다." if d["vs60"] > 0 else "평균 근처라 추세가 아직 무너지지 않았습니다."))
    r.append(f"20일 평균가 {won(d['ma20'])} 대비 {d['vs20']:+}% — " + ("단기적으로는 쉬어가는 중이라 싸게 살 기회입니다." if d["vs20"] < 0 else "단기 평균 위로 다시 올라서는 중입니다."))
    r.append(f"최근 5거래일 {d['wk5']:+}% — 급락(-12% 이상)이 아니어서 악재로 무너지는 중은 아닌 것으로 봤습니다.")
    r.append("주의: 주가 흐름만 본 규칙 추천이라 실적 발표·뉴스는 반영되지 않았습니다.")
    return r


def news(kis, code, n=5):
    """종목 최근 뉴스 제목 (한국투자 뉴스 API · 실전 서버만 지원)"""
    try:
        r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/news-title", timeout=15,
                         headers=kis._h("FHKST01011800"),
                         params={"FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": code,
                                 "FID_TITL_CNTT": "", "FID_INPUT_DATE_1": "", "FID_INPUT_HOUR_1": "",
                                 "FID_RANK_SORT_CLS_CODE": "", "FID_INPUT_SRNO": ""})
        j = r.json()
        rows = j.get("output") or j.get("output1") or []
        out, seen = [], set()
        for x in rows:
            t = (x.get("hts_pbnt_titl_cntt") or "").strip()
            if not t or t in seen:
                continue
            seen.add(t)
            d = x.get("data_dt", "")
            out.append({"date": f"{d[4:6]}/{d[6:8]}" if len(d) == 8 else "", "title": t, "src": x.get("dorg", "")})
            if len(out) >= n:
                break
        return out
    except Exception as e:
        print(code, "뉴스 조회 실패", e)
        return None


def make(plan, state, kis):
    universe = dict(plan.get("universe") or UNIVERSE)
    if plan.get("selection") == "momentum" and bot.market_open():
        # 신속 발굴: 지금 이 순간 돈이 몰리는 곳만 본다 (거래대금 상위 + 거래 급증 상위, 코스피·코스닥 각각)
        # 오늘 +1.5~+7.5% 인 종목만 일봉을 확인하므로 몇십 초 안에 끝난다
        try:
            rk = bot.KIS("real", plan.get("accounts"))
        except Exception:
            rk = kis
        pool = {**ranked(rk, 40, "3"), **ranked(rk, 40, "1")}
        sector_heat(rk, pool)
        universe = {c: n for c, n in pool.items() if 1.5 <= RANK_RATE.get(c, 0) <= (12 if hot(c) else 7.5)}
        for c in RECLAIMED:  # 고가를 다시 넘은 재돌파 종목은 순위와 상관없이 다시 본다
            universe.setdefault(c, (state.get("rebreak") or {}).get(c, {}).get("name", c))
        print("신속 발굴 후보", len(pool), "→ 오늘 +1.5~7.5%", len(universe), list(universe.values())[:20])
    elif plan.get("universe_mode") == "wide":
        # 넓게 보기: 우량주 목록 + 오늘 코스피·코스닥 거래대금 상위 종목 (조회는 실전 키, 주문 없음)
        try:
            rk = bot.KIS("real", plan.get("accounts"))
        except Exception:
            rk = kis
        extra = {c: n for c, n in ranked(rk).items() if c not in universe}
        universe.update(extra)
        print("넓게 보기 · 추가 후보", len(extra), list(extra.values())[:15])
    # 기존 보유 종목도 조건을 충족하면 추가 매수 후보로 제안한다.
    # 이미 확정 대기 목록에 들어 있는 종목만 중복 제안에서 제외한다.
    busy = {s["code"] for s in plan.get("stocks", [])}
    # 최근 7일 안에 미체결로 정리한 종목은 다시 제안하지 않는다
    week_ago = (bot.now().date() - timedelta(days=7)).isoformat()
    busy |= {c for c, d in (state.get("dropped") or {}).items() if str(d.get("date", "")) >= week_ago}
    mode, minfo = regime(kis)
    if plan.get("regime", "auto") != "auto":
        mode = plan["regime"]  # 방식 고정 (예: 'up' = 주도주로만)
    if mode == "down" and minfo and minfo.get("vs20", 0) > 0 and minfo.get("wk5", 0) >= 3 \
            and plan.get("regime", "auto") == "auto":
        mode = "up"  # 반등장: 조정장이어도 20일선 위 + 5일 +3% 이상이면 주도주 방식으로 고른다
        print("반등장 인식 · 주도주 방식", minfo)
    try:
        r0 = core_index_plan(plan, state, kis, minfo, busy)
        if r0:
            return r0
    except Exception as e:
        print("기본 몫(지수) 확인 실패", e)
    if plan.get("selection") == "momentum":
        n = bot.now()
        # v117 자동 보완: 지수가 오늘 -2% 이하로 급락한 날은 인버스 말고는 새로 사지 않는다
        #   근거: 12/4(코스피 -5.1%) 한미반도체 -23,500원, 12/11(-5.3%) 한라캐스트·달바글로벌·로보티즈 3건 모두 손실
        crash = False
        # v118 자동 보완: 오늘 손실(실현 + 보유 평가)이 한도의 -2%를 넘으면 그날은 인버스 외 새로 사지 않는다 (하루 손실 -3% 이내 지키기)
        #   근거: 12/11 9:38까지 -4.8% 손실 뒤에도 3종목을 더 사서 모두 손실, 12/2 성호전자 손절 뒤 추가 매수도 손실
        try:
            today_s = n.date().isoformat()
            realized = sum(t.get("pnl") or 0 for t in state.get("trades", [])
                           if t.get("side") == "sell" and str(t.get("date", ""))[:10] == today_s)
            unreal = float((bot.load(bot.STATUS, {}).get("total") or {}).get("pnl") or 0)
            cap_ = float(plan.get("max_total_krw", 2000000))
            if (realized + unreal) <= cap_ * float(plan.get("day_stop_pct", -2.0)) / 100:
                crash = True
                print(f"오늘 손실 {realized + unreal:,.0f}원 (한도의 {plan.get('day_stop_pct', -2.0)}% 넘음) → 새 종목 안 삼")
        except Exception as e:
            print("오늘 손실 확인 실패", e)
        try:
            ic0 = daily(kis, INDEX_PROXY)
            idx0 = (ic0[0] / ic0[1] - 1) * 100 if len(ic0) > 1 else 0
            crash = crash or idx0 <= float(plan.get("crash_idx_pct", -2.0))
        except Exception as e:
            print("지수 확인 실패", e)
        if not crash:
            r = event_pick(plan, state, kis, busy, minfo)  # v144: 이벤트 테마 실험 (계획에 적힌 날만)
            if r:
                return r
            r = rocket_pick(plan, state, kis, busy, minfo)  # v125: 급등주 시험 (하루 1번, 9:05~10:30)
            if r:
                return r
        start = "09:30" if HOT else "10:00"  # 뜨거운 테마가 있으면 9시 30분부터 (테마는 아침에 움직임)
        if n.weekday() < 5 and n.strftime("%H:%M") < start:
            if HOT and not crash and n.strftime("%H:%M") >= "09:05":
                r = theme_early(plan, kis, universe, busy, minfo, "장 초반")  # v115: 테마 2등주는 9:05부터
                if r:
                    return r
            print(f"{start} 전에는 새로 사지 않음 (장 초반 출렁임 회피)")
            return None
        try:
            ic = daily(kis, INDEX_PROXY)
            today_idx = (ic[0] / ic[1] - 1) * 100 if len(ic) > 1 else 0
            down_trend = minfo.get("vs20", 0) < 0 and minfo.get("wk5", 0) <= -3      # 하락 추세: 20일선 아래 + 5일 -3% 이하
            # v126 자동 보완: 오늘 지수가 플러스면 하락 추세라도 인버스를 사지 않는다
            #   (12/17 코스피 +2.2% 날 12:45에 '하락 추세'로 인버스 61만 원 매수 → 반등장에 역방향)
            down_trend = down_trend and today_idx <= 0
            down_today = today_idx <= -1.0 and fading(INDEX_PROXY, ic[0])           # 오늘 급락: -1% 이하 + 시가 아래로 밀림
            if plan.get("use_inverse", True) and (down_trend or down_today):
                r = inverse_plan(plan, kis, minfo, "하락 추세" if down_trend else f"오늘 지수 {today_idx:+.1f}% 밀림")
                if r:
                    return r
                # v110: 인버스를 오늘 이미 했으면 현금으로 쉬지 말고 역행 강세 종목을 찾는다
                DEFENSIVE[0] = True
                print("인버스는 오늘 이미 진행 → 역행 강세 종목 찾기로 넘어감")
            if crash:
                print(f"지수 급락일(코스피200 {today_idx:+.1f}%) 또는 오늘 손실 한도 → 인버스 외 새 종목 안 삼")
                return None
            # v131: 지수가 아직 +0.5% 이상이면 장중 고점에서 조금 밀려도 '시장 밀림'으로 보지 않는다 (12/17 +2.2% 날 하루 종일 매수 중단)
            if ic and fading(INDEX_PROXY, ic[0]) and today_idx < float(plan.get("fade_max_idx", 0.5)):
                t = TODAY.get(INDEX_PROXY, {})
                drop = (t.get("high", ic[0]) - ic[0]) / ic[1] * 100 if len(ic) > 1 else 0  # 장중 고점에서 밀린 폭(%p)
                if plan.get("use_inverse", True) and drop >= 1.5 and today_idx <= 0.5:
                    # 지수가 장중 고점에서 크게 밀리며 보합 아래로 → 밀리는 흐름을 인버스로 (한도의 30%, 짧게)
                    r = inverse_plan(dict(plan, inverse_ratio=plan.get("fade_inverse_ratio", 0.3)), kis, minfo,
                                     f"지수 장중 고점 대비 -{drop:.1f}%p 밀림")
                    if r:
                        return r  # v110: 인버스를 이미 했으면 아래 역행 강세 종목 찾기로 계속
                # 역행 강세: 지수가 밀려도 혼자 고점에서 버티는 종목만 산다 (더 엄격한 조건)
                DEFENSIVE[0] = True
                bot.log(f"시장 밀림 · 코스피200 장중 고점 대비 -{drop:.1f}%p → 지수와 반대로 버티는 역행 강세 종목만 찾음")
        except Exception as e:
            print("지수 장중 확인 실패", e)
        # v116: 지수가 밀릴 때는 테마 진입 안 함 (v115 방어 모드 허용 철회 — 그렇게 산 엑스게이트·LG전자 모두 다음 날 큰 손절)
    if plan.get("market_filter") and minfo and minfo.get("vs20", 0) < 0:
        # 시장 필터: 코스피(KODEX 200)가 20일 평균선 아래면 새로 사지 않고 현금으로 쉰다
        bot.log(f"시장 필터 · 코스피가 20일선 아래({minfo['vs20']:+.1f}%)라 새 매수 쉬어감")
        return None
    if plan.get("selection") == "momentum" and bot.now().strftime("%H:%M") >= plan.get("new_buy_until", "23:59"):
        # v135: 11시 이후 새 종목 매수 안 함 (12/7~12/24 11~12시에 산 8건 합계 -11.9만 원)
        bot.log(f"{plan.get('new_buy_until')} 이후라 새 종목은 사지 않음 (오후 매수 성적이 나빠 쉼)")
        return None
    cands = []
    late = bot.now().strftime("%H:%M") >= plan.get("theme_entry_until", "11:30")
    for code, name in universe.items():
        if code in busy:
            continue
        if hot(code) and (DEFENSIVE[0] or late) and plan.get("selection") == "momentum":
            REJ["테마 늦은·밀림 진입"] = REJ.get("테마 늦은·밀림 진입", 0) + 1
            REJ_LIST.append((code, name, None, "테마 늦은·밀림 진입"))
            continue  # v116: 지수가 밀리는 중이거나 11:30 이후에는 테마주를 새로 사지 않는다
        try:
            closes = daily(kis, code)
        except Exception as e:
            print(name, "조회 실패", e)
            continue
        if len(closes) < 21:
            REJ['상장한 지 얼마 안 됐'] = REJ.get('상장한 지 얼마 안 됐', 0) + 1
            REJ_LIST.append((code, name, closes[0] if closes else None, "상장한 지 얼마 안 됐"))
            continue  # 상장한 지 얼마 안 됐거나 시세가 비어 있으면 판단 불가
        if min(closes[i] / closes[i + 1] - 1 for i in range(len(closes) - 1)) <= -0.15:
            REJ["사고 이력"] = REJ.get("사고 이력", 0) + 1
            REJ_LIST.append((code, name, closes[0] if closes else None, "사고 이력"))
            continue  # 사고 이력: 최근 약 100거래일 안에 하루 -15% 이상 폭락한 적이 있으면 제외 (악재·반대매매·수사 등 돌발 위험)
        if max(closes) / min(closes) >= (5 if hot(code) else 3):
            REJ["과열 이력"] = REJ.get("과열 이력", 0) + 1
            REJ_LIST.append((code, name, closes[0] if closes else None, "과열 이력"))
            continue  # 과열 이력: 같은 기간 저점 대비 3배 넘게 오른 적이 있으면 제외 (작전·테마 급등주 위험)
        tdy = TODAY.get(code) or {}
        if plan.get("min_pullback") and tdy.get("high") and plan.get("selection") == "momentum" and code not in RECLAIMED \
                and (tdy["high"] - closes[0]) / tdy["high"] * 100 < float(plan["min_pullback"]):
            REJ['고점 바로 그 자리'] = REJ.get('고점 바로 그 자리', 0) + 1
            REJ_LIST.append((code, name, closes[0], "고점 바로 그 자리"))
            continue  # v136: 오늘 고점에서 0.5% 안쪽이면 사지 않는다 (그림자 22건 평균 -1.0%, 승 41% · 윈스테크넷·비에이치아이 고점 매수 손실)
        if plan.get("skip_day_band") and len(closes) > 1 and plan.get("selection") == "momentum":
            lo, hi = plan["skip_day_band"]
            if lo <= (closes[0] / closes[1] - 1) * 100 < hi:
                REJ['애매한 상승폭'] = REJ.get('애매한 상승폭', 0) + 1
                REJ_LIST.append((code, name, closes[0], "애매한 상승폭"))
                continue  # v135: 오늘 +3~5%에 산 6건 중 5건 손실(-7.8만 원) — 힘이 덜 붙은 구간
        if plan.get("no_chase", True) and len(closes) > 1 and closes[0] / closes[1] - 1 > (float(plan.get("chase_hot_max", 12)) / 100 if (hot(code) or code in RECLAIMED) else 0.07):
            REJ['추격 금지'] = REJ.get('추격 금지', 0) + 1
            REJ_LIST.append((code, name, closes[0] if closes else None, "추격 금지"))
            continue  # 추격 금지: 오늘 +7% 넘게 오른 종목은 고점에 살 위험이 커서 제외
        if len(closes) > 1 and closes[0] / closes[1] - 1 <= -0.05:
            REJ['급락일 제외'] = REJ.get('급락일 제외', 0) + 1
            REJ_LIST.append((code, name, closes[0] if closes else None, "급락일 제외"))
            continue  # 급락일 제외: 오늘 -5% 이하로 떨어진 종목은 떨어지는 칼날이라 제외
        if plan.get("no_fade", True) and fading(code, closes[0]) and code not in RECLAIMED:
            REJ['장중 밀림 제외'] = REJ.get('장중 밀림 제외', 0) + 1
            REJ_LIST.append((code, name, closes[0] if closes else None, "장중 밀림 제외"))
            t = TODAY.get(code) or {}
            if plan.get("selection") == "momentum" and t.get("high") and len(REBREAK) < 15 \
                    and (state.get("rebreak_done") or {}).get(code) != bot.now().date().isoformat() \
                    and closes[0] > closes[1] and avg_value(code) >= float(plan.get("min_value_krw", 10_000_000_000)):
                # 재돌파 감시: 오늘 오르다 밀린 종목은 바로 사지 않되, 오늘 고가를 다시 넘으면 그때 산다
                REBREAK[code] = {"name": name, "high": t["high"], "open": t["open"], "at": bot.now().isoformat(timespec="minutes")}
            continue  # 장중 밀림 제외: 시가 아래거나 고가 대비 -3% 넘게 밀린 종목은 그날 힘이 빠진 것이라 제외
        if avg_value(code) < float(plan.get("min_value_krw", 10_000_000_000)):
            REJ['거래대금 하한'] = REJ.get('거래대금 하한', 0) + 1
            REJ_LIST.append((code, name, closes[0] if closes else None, "거래대금 하한"))
            continue  # 거래대금 하한: 최근 20일 하루 평균 100억 원 미만은 힘이 약해 제외
        if plan.get("need_move", True) and len(closes) > 21:
            moves = [abs(closes[i] / closes[i + 1] - 1) for i in range(20)]
            if sum(moves) / 20 < float(plan.get("min_move_pct", 1.8)) / 100:
                REJ['움직임 조건'] = REJ.get('움직임 조건', 0) + 1
                REJ_LIST.append((code, name, closes[0] if closes else None, "움직임 조건"))
                continue  # 움직임 조건: 최근 20일 하루 평균 변동폭이 1.8% 미만이면 3~4일 안에 움직이기 어려워 제외
            pv = [x for x in VALUES.get(code, [])[1:21] if x > 0]  # 오늘(장중 일부)은 빼고 비교
            if pv and sum(pv[:5]) / len(pv[:5]) < sum(pv) / len(pv):
                REJ['돈이 들어오는 중'] = REJ.get('돈이 들어오는 중', 0) + 1
                REJ_LIST.append((code, name, closes[0] if closes else None, "돈이 들어오는 중"))
                continue  # 돈이 들어오는 중: 최근 5일 거래대금이 20일 평균보다 적으면 관심이 식는 중이라 제외
        s = score(closes)
        if plan.get("selection") == "momentum":
            # 공격 슬롯은 '지금 움직이는 종목'(모멘텀)으로만 채운다. 눌림목 반등형 공격 후보는 쓰지 않음
            m = mom_score(code, closes)
            if not m:
                REJ["모멘텀 미달"] = REJ.get("모멘텀 미달", 0) + 1
                REJ_LIST.append((code, name, closes[0] if closes else None, "모멘텀 미달"))
            if m and plan.get("near_high_pct") and isinstance(m.get("dd"), (int, float)) and m["dd"] > -float(plan["near_high_pct"]):
                REJ['60일 고점 근처'] = REJ.get('60일 고점 근처', 0) + 1
                REJ_LIST.append((code, name, closes[0], "60일 고점 근처"))
                time.sleep(0.12)
                continue  # v137: 60일 고점 5% 안쪽은 사지 않는다 (실제 8건 -6.2만 원·2승 vs 8% 넘게 내려와 있던 10건 +4.1만 원·7승) — 걸러진 종목은 그림자로 계속 확인
            if m and m.get("loose"):
                LOOSE.append({"code": code, "name": name, **m, "score": m["score"] * 0.5})
                time.sleep(0.12)
                continue
            if m:
                cands.append({"code": code, "name": name, **m})
                time.sleep(0.12)
                continue
            if s and s["tier"] == "attack":
                s = None
        if mode == "up":
            # 상승장: 안정 후보는 주도주에서, 공격 후보(변동성 큰 종목)는 그대로
            ld = lead_score(closes, minfo.get("m20", 0), minfo.get("wk5"))
            if s and s["tier"] == "attack":
                cands.append({"code": code, "name": name, **s})
            elif ld:
                cands.append({"code": code, "name": name, **ld})
        elif s:
            cands.append({"code": code, "name": name, **s})
        time.sleep(0.12)  # 조회 속도 제한
    if plan.get("selection") == "momentum" and len([c for c in cands if c["tier"] == "mom"]) < 3 and LOOSE:
        # 돈을 놀리지 않기: 엄격한 모멘텀 후보가 3개 미만이면 차선 후보로 채운다
        cands += sorted(LOOSE, key=lambda x: -x["score"])[:3]
        print("차선 모멘텀 후보로 채움", [c["name"] for c in LOOSE[:3]])
    cands.sort(key=lambda x: -x["score"])
    if plan.get("shadow", True) and bot.market_open():
        try:
            import shadow
            shadow.add(cands, REJ_LIST, minfo)
        except Exception as e:
            print("그림자 매매 기록 실패", e)
    ratio = max(0.0, min(1.0, float(plan.get("attack_ratio", 0.5))))
    cap0 = float(plan.get("max_total_krw", 2000000))
    small = cap0 <= 1500000  # 소액(150만 원 이하)은 안정 1 + 공격 1, 2종목만
    n_core = int(plan.get("core_picks", 1 if small else 2))
    n_att = int(plan.get("attack_picks", 1 if small else 2))
    # 1주 가격이 종목당 예산의 절반을 넘으면 몇 주 못 사서 빼기 (소액일수록 중요)
    per = cap0 / max(1, n_core + n_att)
    cands = [c for c in cands if c["close"] <= per / 2]
    core = [c for c in cands if c["tier"] not in ("attack", "mom")]
    att = [c for c in cands if c["tier"] in ("attack", "mom")] if ratio > 0 else []
    if not att:  # 공격 후보가 없으면 안정 종목으로 채움
        core, att, ratio = core, [], 0.0
    elif not core:
        core, att, ratio = [], att, 1.0
    else:
        core, att = core, att
    # 같은 업종은 한 종목만 (공격·안정 합쳐서)
    used = set()
    # 뉴스는 모의 서버가 지원하지 않아 실전 키로 조회 (조회만, 주문 없음)
    try:
        nk = bot.KIS("real", plan.get("accounts"))
    except Exception:
        nk = kis

    def pick(lst, n):
        out = []
        for c in lst:
            sec = SECTOR_OF.get(c["code"], c["code"])
            if sec in used:
                continue
            hit = bot.risk_news(nk, c["code"])
            time.sleep(0.12)
            if hit:
                REJ["악재 뉴스"] = REJ.get("악재 뉴스", 0) + 1
                REJ_LIST.append((c["code"], c["name"], c.get("close"), "악재 뉴스"))
                print("악재 뉴스로 제외", c["name"], hit)
                continue  # 최근 뉴스에 수사·횡령·반대매매·거래정지 같은 악재가 있으면 사지 않는다
            # 2단계 확인: 52주 위치 · 국내 관련주 · 해외 동종 흐름
            try:
                q = market.quote(nk, c["code"]) or {}
            except Exception:
                q = {}
            time.sleep(0.08)
            sector = q.get("sector") or SECTOR.get(c["code"], "")
            if sector:
                SECTOR.setdefault(c["code"], sector)
            if q.get("w52_high") and c.get("close") and c["close"] < q["w52_high"] * 0.4:
                REJ["죽은 주식"] = REJ.get("죽은 주식", 0) + 1
                REJ_LIST.append((c["code"], c["name"], c.get("close"), "죽은 주식"))
                continue  # 52주 고점 대비 -60% 넘게 빠진 종목: 위에 물린 매물이 많아 오르기 어렵다
            peers = peers_of(c["code"], sector)
            prs = [RANK_RATE[p] for p in peers if p in RANK_RATE]
            peer_avg = round(sum(prs) / len(prs), 1) if prs else None
            if peer_avg is not None and len(prs) >= 2 and peer_avg < 0 and not hot(c["code"]):
                REJ["관련주 약세"] = REJ.get("관련주 약세", 0) + 1
                REJ_LIST.append((c["code"], c["name"], c.get("close"), "관련주 약세"))
                continue  # 같은 업종이 다 빠지는데 혼자 오름 → 개별 수급·흔들기일 가능성
            us, us_label = us_change(nk, sector)
            if us is not None and us <= -2 and not hot(c["code"]):
                REJ["해외 동종 약세"] = REJ.get("해외 동종 약세", 0) + 1
                REJ_LIST.append((c["code"], c["name"], c.get("close"), "해외 동종 약세"))
                continue  # 밤사이 미국 동종 업종이 -2% 이하로 빠졌으면 국내도 이어서 밀리기 쉽다
            c["ctx"] = {"sector": sector, "peers": peers, "peer_avg": peer_avg, "us": us, "us_label": us_label,
                        "w52_pos": round(c["close"] / q["w52_high"] * 100) if q.get("w52_high") and c.get("close") else None}
            used.add(sec)
            out.append(c)
            if len(out) >= n:
                break
        return out
    att = pick(att, n_att if core else n_core + n_att)
    core = pick(core, n_core if att else n_core + n_att)
    picks = att + core
    if not picks:
        return None

    for p in picks:
        p["news"] = news(nk, p["code"])
        time.sleep(0.12)

    cap = float(plan.get("max_total_krw", 2000000))
    # 제안 예산은 전체 한도의 1/3로 제시한다. 실제 주문 시 봇이 계좌 보유원가와
    # 당일 미체결 예약액을 다시 계산해 남은 한도 안에서만 매수한다.
    each_att = int((cap * ratio / max(1, len(att))) // 10000 * 10000) if att else 0
    each_core = int((cap * (1 - ratio) / max(1, len(core))) // 10000 * 10000) if core else 0
    if max(each_att, each_core) < 50000:
        return None
    ar = {"stop_loss_pct": -8, "take_profit_pct": 8, "trail_pct": 4, "tp_mode": "trail", **(plan.get("attack_rules") or {})}
    label = {1: "눌림목", 2: "조정 초입", "attack": "공격", "lead": "주도주", "mom": "모멘텀"}
    stocks = []
    for p in picks:
        a = p["tier"] in ("attack", "mom")
        _bud = each_att if a else each_core
        if a and plan.get("conviction_sizing"):
            _td = TODAY.get(p["code"]) or {}
            _pb = round((_td["high"] - p["close"]) / _td["high"] * 100, 2) if _td.get("high") else None
            _m, _mw = size_mult(p.get("day"), _pb, p.get("dd"), (p.get("ctx") or {}).get("peer_avg") if p.get("theme") else None,
                                p.get("vr"), bool(p.get("loose")), bool(p.get("defensive")),
                                today_good_news(p.get("news")), ((p.get("ctx") or {}).get("sector") in top_sectors()))
            _bud = int(min(cap / 3 * _m, cap * float(plan.get("max_single_ratio", 0.5))) // 10000 * 10000)
            p["size_mult"] = _m
            bot.log(f"비중 · {p['name']} 기본 몫의 {_m}배 ({', '.join(_mw) or '기본'}) → {bot.won(_bud)}")
        item = {"code": p["code"], "name": p["name"], "budget_krw": _bud,
                "max_buy_price": bot.round_up_tick(p["close"] * 1.01), "style": "attack" if a else "core",
                "why": (f"{'테마 ' + p['theme'] + ' 동반 급등 · ' if p.get('theme') else ''}{'고가 재돌파 · ' if p.get('rebreak') else ''}{'차선 ' if p.get('loose') else ''}{'역행 강세 ' if p.get('defensive') else ''}모멘텀 · 오늘 {p['day']:+.1f}%, 거래 속도 평소의 {p['vr']}배, 고가 근처"
                        if p["tier"] == "mom" else f"{label[p['tier']]} · 60일 고점 대비 {p['dd']}%, 60일선 {p['above60']:+}%"),
                "reasons": reasons(p) + ([f"관련주·해외 확인: 같은 업종({p['ctx'].get('sector')}) 관련주 평균 "
                                          f"{p['ctx']['peer_avg']:+.1f}%" if p['ctx'].get('peer_avg') is not None else
                                          f"관련주·해외 확인: 업종 {p['ctx'].get('sector') or '미상'}"]
                                         + ([f"밤사이 {p['ctx']['us_label']} {p['ctx']['us']:+.1f}%"] if p['ctx'].get('us') is not None else [])
                                         if p.get("ctx") else []),
                "news": p.get("news"),
                # 매매 일지용 선정 근거 수치 (나중에 어떤 조건이 수익을 냈는지 분석)
                "features": {k: p.get(k) for k in ("tier", "score", "day", "vr", "dd", "above60", "theme", "rebreak", "loose", "size_mult") if p.get(k) is not None}
                            | {"value_avg20_eok": round(avg_value(p["code"]) / 1e8), "market": minfo,
                               "signal_price": p.get("close"), **(p.get("ctx") or {}),  # 고를 때 가격 → 실제 체결가와 비교해 미끄러짐(슬리피지) 측정
                               "picked_at": bot.now().isoformat(timespec="minutes")}}
        if a:
            item["rules"] = ar
        elif p["tier"] == "lead":
            # 주도주: 이미 오른 종목이라 꺾이면 빨리 나오고(손절 -4%), 오를 땐 일찍부터 따라감(+4%부터 최고가 대비 -2.5%)
            item["rules"] = {"stop_loss_pct": -4, "take_profit_pct": 4, "trail_pct": 2.5, "tp_mode": "trail",
                             **(plan.get("lead_rules") or {})}
        stocks.append(item)
    return {
        "created": bot.now().isoformat(timespec="minutes"),
        "note": f"{'상승장 · 주도주 위주' if mode == 'up' else '조정장 · 눌림목 위주'} · {'우량주+거래대금 상위' if plan.get('universe_mode') == 'wide' else '우량주'} {len(universe)}개 중 안정 {len(core)} · 공격 {len(att)}종목 (공격 비중 {round(ratio * 100)}%)",
        "regime": mode, "regime_info": minfo,
        "stocks": stocks,
    }


def rocket_pick(plan, state, kis, busy, minfo):
    """v125 급등주 시험 (12/17 존박 '가장 급격한 주식을 사봐' · 모의 전용)
    9:05~10:30에 거래대금·거래 급증 상위에서 오늘 가장 가파르게 오르는 종목 1개를 한 종목 몫으로 산다 (하루 1번)
    조건: 오늘 +8~25%(상한가 근처 제외), 거래 속도 5배 이상, 시가 위, 고점 대비 -3% 이내, 20일 평균 거래대금 100억 이상,
    사고 이력·악재 뉴스 없음. 매도는 테마 보유 방식(작게 팔지 않고 추적), 손절 -4%. 급락일·하루 손실 한도 규칙은 그대로."""
    n = bot.now()
    hm = n.strftime("%H:%M")
    today = n.date().isoformat()
    # v128 (12/18 존박 '다양한 종목 시도해서 경험 쌓기'): 하루 2종목까지, 9:05~13:00, 같은 업종은 한 번만
    rk = state.get("rocket") or {}
    if rk.get("day") != today:
        rk = {"day": today, "n": 0, "sectors": []}
    if not plan.get("rocket_test") or n.weekday() >= 5 or not ("09:05" <= hm <= plan.get("rocket_until", "13:00")) \
            or rk["n"] >= int(plan.get("rocket_per_day", 2)):
        return None
    pool = {}
    for blng in ("3", "1"):
        try:
            pool.update(ranked(kis, 40, blng))
        except Exception as e:
            print("상위 조회 실패", e)
    min_value = float(plan.get("min_value_krw", 10_000_000_000))
    frac = min(1.0, max(0.1, ((n.hour - 9) * 60 + n.minute) / 390))
    cands = []
    for code, name in pool.items():
        r = RANK_RATE.get(code, 0)
        if code in busy or not (8 <= r <= float(plan.get("rocket_max_day", 15))):  # v131: +15% 넘으면 안 삼 (그림자 +15%↑ 8건 평균 -2.7%)
            continue
        try:
            closes = daily(kis, code)
        except Exception:
            continue
        time.sleep(0.1)
        td = TODAY.get(code) or {}
        v = VALUES.get(code, [])
        if len(closes) < 21 or not td.get("high") or not td.get("open") or len(v) < 21:
            continue
        now = closes[0]
        if min(closes[i] / closes[i + 1] - 1 for i in range(1, len(closes) - 1)) <= -0.15:
            continue  # 사고 이력 (오늘 제외)
        avgv = sum(v[1:21]) / 20
        if avgv < min_value:
            continue
        vr = v[0] / (avgv * frac) if avgv else 0
        pb = (td["high"] - now) / td["high"] * 100
        if vr < 5 or now < td["open"] or pb > 3:
            continue
        if pb < float(plan.get("rocket_min_pull", 1)):
            continue  # v133: 고점 바로 그 자리에서는 사지 않는다 (윈스테크넷·비에이치아이 고점 -0.0%에서 사서 손실)
        cands.append({"code": code, "name": name, "close": now, "day": round(r, 1), "vr": round(vr, 1), "pb": round(pb, 1)})
    cands.sort(key=lambda c: (-c["day"] * min(c["vr"], 20)))
    for c in cands[:5]:
        hit = bot.risk_news(kis, c["code"])
        time.sleep(0.12)
        if hit:
            print("급등주 제외 · 악재 뉴스", c["name"], hit)
            continue
        sector = ""
        try:
            r_ = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/inquire-price", timeout=10,
                              headers=kis._h("FHKST01010100"), params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": c["code"]})
            sector = (r_.json().get("output") or {}).get("bstp_kor_isnm") or ""
        except Exception:
            pass
        if sector and sector in rk["sectors"]:
            continue  # 같은 업종 급등주는 하루 한 번만 (다양하게 시도)
        cap = float(plan.get("max_total_krw", 2000000))
        budget = int((cap / 3) // 10000 * 10000)
        rk["n"] += 1
        rk["sectors"].append(sector)
        state["rocket"] = rk
        bot.save(bot.STATE, state)
        bot.log(f"급등주 시험 · {c['name']} 오늘 {c['day']:+.1f}%, 거래 속도 {c['vr']}배, 고점 대비 -{c['pb']}%")
        return {
            "created": n.isoformat(timespec="minutes"), "note": "급등주 시험 (모의)", "regime": "rocket", "regime_info": minfo,
            "stocks": [{"code": c["code"], "name": c["name"], "budget_krw": budget,
                        "max_buy_price": bot.round_up_tick(c["close"] * 1.01), "style": "attack",
                        "why": f"오늘 가장 가파르게 오르는 종목 · {c['day']:+.1f}%, 거래 속도 {c['vr']}배",
                        "reasons": ["존박 요청으로 시험하는 급등주 매수 (모의 전용, 하루 1종목).",
                                    "고점 근처·시가 위에서 거래가 평소의 5배 이상 몰리는 중.",
                                    "매도는 작게 팔지 않고 추적, 손절 -4%."],
                        "features": {"tier": "mom", "rocket": True, "day": c["day"], "vr": c["vr"], "pullback": c["pb"],
                                     "theme": sector or None, "market": minfo, "signal_price": c["close"],
                                     "picked_at": n.isoformat(timespec="minutes")}}],
        }
    print("급등주 시험 · 조건 맞는 종목 없음")
    return None


INDEX_ETF = {"kospi": ("069500", "KODEX 200", "122630", "KODEX 레버리지"),
             "kosdaq": ("229200", "KODEX 코스닥150", "233740", "KODEX 코스닥150레버리지")}


def core_index_plan(plan, state, kis, minfo, busy):
    """v146 (존박 12/29 '1/3로 해봐'): 기본 몫 — 한도의 1/3을 코스피 지수 ETF(KODEX 200)로 늘 깔아 둔다.
    지수가 20일선 위이고 오늘 -2% 급락이 아닐 때만. 추세가 꺾이면(20일선 아래 마감) 봇이 15:10에 판다.
    상태는 state['core_trend']에 매일 적어 두고, 보유 중이면 새로 사지 않는다."""
    cfg = plan.get("core_index") or {}
    if not cfg.get("enabled"):
        return None
    code, name = cfg.get("code", "069500"), cfg.get("name", "KODEX 200")
    n = bot.now()
    try:
        c = daily(kis, code)
    except Exception as e:
        print("기본(지수) 조회 실패", e)
        return None
    if len(c) < 21:
        return None
    ma20 = sum(c[:20]) / 20
    day = (c[0] / c[1] - 1) * 100
    on = c[0] >= ma20 and day > float(plan.get("crash_idx_pct", -2.0))
    state["core_trend"] = {"date": n.date().isoformat(), "on": on, "vs20": round((c[0] / ma20 - 1) * 100, 2),
                           "day": round(day, 2), "at": n.strftime("%H:%M")}
    bot.save(bot.STATE, state)
    if code in busy or code in (state.get("buys") or {}) or not on:
        return None
    if n.strftime("%H:%M") < cfg.get("from", "10:05") or n.strftime("%H:%M") > cfg.get("until", "14:30"):
        return None
    cap = float(plan.get("max_total_krw", 2000000))
    budget = int(cap * float(cfg.get("ratio", 1 / 3)) // 10000 * 10000)
    bot.log(f"기본 몫(지수) · 코스피가 20일선 위({state['core_trend']['vs20']:+.1f}%) → {name} {bot.won(budget)} 깔아 둠")
    return {
        "created": n.isoformat(timespec="minutes"),
        "note": f"기본 몫 · {name}",
        "regime": "core", "regime_info": minfo,
        "stocks": [{"code": code, "name": name, "budget_krw": budget, "max_buy_price": bot.round_up_tick(c[0] * 1.005),
                    "style": "core", "rules": {"stop_loss_pct": float(cfg.get("stop_pct", -6)), "half_at": None,
                                               "take_profit_pct": 100, "tp_mode": "off"},
                    "why": "기본 몫 · 지수를 늘 깔아 두고 그 위에 종목 매매로 더 번다",
                    "reasons": ["한도의 1/3은 코스피 지수 ETF로 들고 있어 오르는 장에서 최소한 지수만큼은 따라갑니다.",
                                "코스피가 20일선 아래로 마감하거나 -6%가 되면 팝니다. 나머지 2/3로 종목 매매를 합니다."],
                    "features": {"tier": "core", "market": minfo, "signal_price": c[0], "picked_at": n.isoformat(timespec="minutes")}}],
    }


def index_plan(plan, state, kis, minfo):
    """v145 (존박 12/29 '지수가 강하게 올랐는데 지수에 못 탔다'): 고를 종목이 없을 때 오르는 지수를 ETF로 탄다.
    코스피·코스닥 중 오늘 더 강한 쪽, 오늘 +min_idx% 이상·시가 위·장중 고점에서 1% 안쪽(밀리는 중 아님)일 때만.
    하루 1번, from~until. 레버리지(2배) 선택 가능. 파는 법: 손절 -1.5%, +1% 찍으면 +0.2% 지킴, +2%부터 추적, 15:10 당일 정리."""
    cfg = plan.get("index_follow") or {}
    if not cfg.get("enabled"):
        return None
    n = bot.now()
    if not (cfg.get("from", "09:30") <= n.strftime("%H:%M") <= cfg.get("until", "13:00")):
        return None
    if (state.get("index_follow") or {}).get("day") == n.date().isoformat():
        return None
    best = None
    for key, (code, name, lcode, lname) in INDEX_ETF.items():
        try:
            c = daily(kis, code)
        except Exception as e:
            print("지수 ETF 조회 실패", name, e)
            continue
        td = TODAY.get(code) or {}
        if len(c) < 2 or not td.get("open") or not td.get("high"):
            continue
        day = (c[0] / c[1] - 1) * 100
        off_high = (td["high"] - c[0]) / td["high"] * 100
        info = {"key": key, "day": round(day, 2), "off_high": round(off_high, 2)}
        if day >= float(cfg.get("min_idx", 0.7)) and c[0] >= td["open"] and off_high <= 1.0:
            if not best or day > best["day"]:
                best = {**info, "code": code, "name": name, "lcode": lcode, "lname": lname}
        print("지수 따라가기 확인", name, info)
        time.sleep(0.12)
    if not best:
        return None
    lev = bool(cfg.get("leverage"))
    code, name = (best["lcode"], best["lname"]) if lev else (best["code"], best["name"])
    try:
        px = daily(kis, code)[0]
    except Exception:
        return None
    cap = float(plan.get("max_total_krw", 2000000))
    budget = int(cap * float(cfg.get("ratio", 0.4)) // 10000 * 10000)
    state["index_follow"] = {"day": n.date().isoformat(), "code": code}
    bot.save(bot.STATE, state)
    rules = {"stop_loss_pct": -1.5, "half_at": None, "lock_at": 1, "lock_floor": 0.2, "take_profit_pct": 2,
             "trail_pct": 0.8, "tp_mode": "trail", **(cfg.get("rules") or {})}
    bot.log(f"지수 따라가기 · 고를 종목이 없어 오르는 {'코스닥' if best['key'] == 'kosdaq' else '코스피'}({best['day']:+.1f}%)를 "
            f"{name}로 → {bot.won(budget)}")
    return {
        "created": n.isoformat(timespec="minutes"),
        "note": f"지수 따라가기 · {name}",
        "regime": "index", "regime_info": minfo,
        "stocks": [{"code": code, "name": name, "budget_krw": budget, "max_buy_price": bot.round_up_tick(px * 1.005),
                    "style": "attack", "rules": rules,
                    "why": f"지수 따라가기 · 오늘 {best['day']:+.1f}%, 고점에서 {best['off_high']}% 안쪽",
                    "reasons": ["개별 종목 조건에 맞는 게 없지만 지수는 오르는 중이라, 지수 ETF로 시장 상승을 탑니다.",
                                ("2배 레버리지 ETF라 지수의 약 2배로 움직입니다. " if lev else "") +
                                "손절 -1.5%, +1%를 찍으면 +0.2%를 지키고, 15:10에 +3% 미만이면 당일 정리합니다."],
                    "features": {"tier": "index", "index": best["key"], "day": best["day"], "leverage": lev,
                                 "market": minfo, "signal_price": px, "picked_at": n.isoformat(timespec="minutes")}}],
    }


def event_pick(plan, state, kis, busy, minfo):
    """v144 이벤트 테마 실험 (존박 12/29: 미국 쿠바 공습 → 방산주): plan.event_theme 날짜에만, 9:05~until.
    추격 금지 규칙은 그대로 — 오늘 +3~15%, 시가 위, 오늘 고점에서 0.5~3% 눌림, 20일 평균 거래대금 50억 이상.
    +7%에 가까운 종목 1개씩, 하루 최대 max_buys번, 한도의 budget_ratio. 시장 필터(20일선)는 이 실험에만 면제."""
    ev = plan.get("event_theme") or {}
    n = bot.now()
    if ev.get("date") != n.date().isoformat() or not ("09:05" <= n.strftime("%H:%M") <= ev.get("until", "10:30")):
        return None
    es = state.get("event") or {}
    if es.get("day") != n.date().isoformat():
        es = {"day": n.date().isoformat(), "n": 0, "codes": [], "seen": {}}
    if es["n"] >= int(ev.get("max_buys", 2)):
        return None
    cands = []
    for code, name in (ev.get("codes") or {}).items():
        if code in busy or code in es["codes"]:
            continue
        try:
            closes = daily(kis, code)
        except Exception as e:
            print("이벤트 종목 조회 실패", name, e)
            continue
        td = TODAY.get(code) or {}
        if len(closes) < 2 or not td.get("high") or not td.get("open"):
            continue
        now = closes[0]
        day = round((now / closes[1] - 1) * 100, 2)
        pb = round((td["high"] - now) / td["high"] * 100, 2)
        es["seen"][name] = day
        ok = (float(ev.get("min_day", 3)) <= day <= float(ev.get("max_day", 15)) and now >= td["open"]
              and 0.5 <= pb <= 3 and avg_value(code) >= 50e8)
        if ok:
            cands.append({"code": code, "name": name, "close": now, "day": day, "pb": pb})
        time.sleep(0.12)
    state["event"] = es
    bot.save(bot.STATE, state)
    if not cands:
        print("이벤트 테마 · 조건 맞는 종목 없음", es["seen"])
        return None
    c = min(cands, key=lambda c: abs(c["day"] - 7))
    cap = float(plan.get("max_total_krw", 2000000))
    budget = int(cap * float(ev.get("budget_ratio", 0.25)) // 10000 * 10000)
    es["n"] += 1
    es["codes"].append(c["code"])
    state["event"] = es
    bot.save(bot.STATE, state)
    bot.log(f"이벤트 테마 실험 · {ev.get('name')} · {c['name']} 오늘 {c['day']:+.1f}%, 고점 대비 -{c['pb']}% → {bot.won(budget)}")
    return {
        "created": n.isoformat(timespec="minutes"),
        "note": f"이벤트 테마 실험 · {ev.get('name')}",
        "regime": "theme", "regime_info": minfo,
        "stocks": [{"code": c["code"], "name": c["name"], "budget_krw": budget,
                    "max_buy_price": bot.round_up_tick(c["close"] * 1.01), "style": "attack",
                    "why": f"이벤트 테마({ev.get('name')}) · 오늘 {c['day']:+.1f}%, 고점에서 {c['pb']}% 눌림",
                    "reasons": [f"{ev.get('name')} 소식으로 관련주가 움직이는 날. 상한가 추격 대신 +15% 안쪽에서 숨 고를 때 삽니다.",
                                "매도는 테마 규칙: 관련주 흐름이 꺾이면 정리, 손절 -4%, 15:10에 +3% 미만이면 당일 정리."],
                    "features": {"tier": "mom", "day": c["day"], "theme": ev.get("theme", "이벤트"), "event": ev.get("name"),
                                 "pullback": c["pb"], "peers": [k for k in (ev.get("codes") or {}) if k != c["code"]][:8],
                                 "value_avg20_eok": round(avg_value(c["code"]) / 1e8), "market": minfo,
                                 "signal_price": c["close"], "picked_at": n.isoformat(timespec="minutes")}}],
    }


def theme_early(plan, kis, universe, busy, minfo, why):
    """v115 테마 조기 진입 (12/9 존박 결정 · 실험 C를 실제 모의에 적용)
    뜨거운 테마(같은 업종 3종목 이상 동반 상승)의 '2등주'를 일찍 산다: 오늘 +3~8%, 고점 대비 -3% 이내, 시가 위,
    20일 평균 거래대금 100억 이상, 사고·과열 이력·악재 뉴스 없음. 한 번에 1종목, 한 종목 몫(한도의 1/3).
    매도는 테마 보유 모드(관련주 흐름으로 판단)."""
    if not HOT or not plan.get("theme_early", True):
        return None
    if bot.now().strftime("%H:%M") >= plan.get("theme_entry_until", "11:30"):
        return None  # v116: 테마는 아침에 힘을 쓴다 — 11:30 이후 새 테마 진입 안 함 (오후 매수 → 다음 날 갭하락 손절 반복)
    min_value = float(plan.get("min_value_krw", 10_000_000_000))
    min_vr = float(plan.get("theme_min_vr", 3))
    cands = []
    for code, name in universe.items():
        if code in busy or not hot(code):
            continue
        r = RANK_RATE.get(code, 0)
        # v121 자동 보완: 오늘 +5% 이상만 (실험 C 36건 — +5% 미만 11건 평균 -1.1%·승 3, +5% 이상 25건 평균 +0.8%)
        if not (float(plan.get("theme_min_day", 5)) <= r <= 8):
            continue
        try:
            closes = daily(kis, code)
        except Exception as e:
            print(name, "조회 실패", e)
            continue
        time.sleep(0.1)
        td = TODAY.get(code) or {}
        if len(closes) < 21 or not td.get("high") or not td.get("open"):
            continue
        now = closes[0]
        if min(closes[i] / closes[i + 1] - 1 for i in range(len(closes) - 1)) <= -0.15:
            print("조기 진입 제외 · 사고 이력", name); continue
        if max(closes) / min(closes) >= 5:
            print("조기 진입 제외 · 과열 이력", name); continue
        if avg_value(code) < min_value:
            continue
        pb = (td["high"] - now) / td["high"] * 100
        if pb > 3 or now < td["open"]:
            continue
        if pb < float(plan.get("min_pullback", 0)):
            continue  # v136: 오늘 고점 바로 그 자리(0.5% 안쪽)에서는 사지 않는다
        v = VALUES.get(code, [])
        n_ = bot.now()
        frac = min(1.0, max(0.1, ((n_.hour - 9) * 60 + n_.minute) / 390))
        avgv = sum(v[1:21]) / 20 if len(v) >= 21 else 0
        vr = v[0] / (avgv * frac) if avgv else 0
        if vr < min_vr:
            print("조기 진입 제외 · 거래 속도 부족", name, round(vr, 1)); continue  # v116: 수익 난 테마 매수는 모두 3배 이상
        sec = SECTOR.get(code)
        cands.append({"code": code, "name": name, "close": now, "day": round(r, 1), "pb": round(pb, 1), "theme": sec, "vr": round(vr, 1),
                      "theme_avg": (HOT.get(sec) or {}).get("avg", 0)})
    cands.sort(key=lambda c: (-c["theme_avg"], -c["day"]))
    for c in cands[:5]:
        hit = bot.risk_news(kis, c["code"])
        time.sleep(0.12)
        if hit:
            print("조기 진입 제외 · 악재 뉴스", c["name"], hit)
            continue
        cap = float(plan.get("max_total_krw", 2000000))
        budget = int((cap / 3) // 10000 * 10000)
        if plan.get("conviction_sizing"):
            _m, _mw = size_mult(c["day"], c["pb"], None, c.get("theme_avg"), c.get("vr"),
                                top_sector=(c.get("theme") in top_sectors()))
            budget = int(min(cap / 3 * _m, cap * float(plan.get("max_single_ratio", 0.5))) // 10000 * 10000)
            bot.log(f"비중 · {c['name']} 기본 몫의 {_m}배 ({', '.join(_mw) or '기본'})")
        bot.log(f"테마 조기 진입 · {why} · {c['theme']} 테마(관련주 평균 {c['theme_avg']:+.1f}%) 2등주 {c['name']} "
                f"오늘 {c['day']:+.1f}%, 고점 대비 -{c['pb']}%")
        return {
            "created": bot.now().isoformat(timespec="minutes"),
            "note": f"테마 조기 진입 · {c['theme']} 테마 2등주",
            "regime": "theme", "regime_info": minfo,
            "stocks": [{"code": c["code"], "name": c["name"], "budget_krw": budget,
                        "max_buy_price": bot.round_up_tick(c["close"] * 1.01), "style": "attack",
                        "why": f"테마 {c['theme']} 동반 급등 · 2등주 조기 진입 · 오늘 {c['day']:+.1f}%, 고점 근처",
                        "reasons": [f"{c['theme']} 업종이 함께 오르는 중(관련주 평균 {c['theme_avg']:+.1f}%). 대장주 추격 대신 아직 덜 오른 종목을 일찍 삽니다.",
                                    "고점 대비 3% 안쪽, 시가 위에서 버티는 중이고 20일 평균 거래대금 100억 이상입니다.",
                                    "매도는 테마 보유 모드: 관련주 흐름이 꺾이면 정리, 손절 -4%."],
                        "features": {"tier": "mom", "day": c["day"], "vr": c["vr"], "theme": c["theme"], "early": True, "pullback": c["pb"],
                                     "theme_avg": c["theme_avg"], "value_avg20_eok": round(avg_value(c["code"]) / 1e8),
                                     "market": minfo, "signal_price": c["close"],
                                     "picked_at": bot.now().isoformat(timespec="minutes")}}],
        }
    return None


INVERSE = {"code": "114800", "name": "KODEX 인버스"}  # 코스피200이 1% 빠지면 약 1% 오르는 ETF (레버리지 없음)


def inverse_plan(plan, kis, minfo, why):
    """하락장 대응: 지수가 빠지는 장에서는 종목 대신 인버스 ETF를 사서 하락에서도 수익을 노린다.
    한도의 절반만 쓰고(기본), 같은 빠른 익절·손절·수익 지키기 규칙을 적용한다"""
    inv = plan.get("inverse") or INVERSE
    if any(x.get("code") == inv["code"] for x in plan.get("stocks", [])) and \
            str(plan.get("confirmed_at") or "")[:10] >= (bot.now() - __import__("datetime").timedelta(days=1)).date().isoformat():
        print("인버스 계획이 이미 진행 중 → 다시 만들지 않음")
        return None
    # v133: 오늘 판 인버스는 다시 사지 않으므로(v113) 계획도 만들지 않는다 (12/23 계획만 만들고 주문 없이 자리 차지)
    try:
        _st = json.load(open(bot.STATE, encoding="utf-8"))
        _td = bot.now().date().isoformat()
        if any(t.get("code") == inv["code"] and t.get("side") == "sell" and str(t.get("date", ""))[:10] == _td
               for t in _st.get("trades", [])):
            print("인버스를 오늘 이미 팔았음 → 같은 날 다시 사지 않으므로 계획 안 만듦")
            return None
    except Exception:
        pass
    c = daily(kis, inv["code"])
    if not c:
        return None
    if len(c) > 1 and (c[0] / c[1] - 1) * 100 >= 3:
        print("인버스가 이미 오늘 +3% 넘게 올라 추격하지 않음")
        return None
    cap = float(plan.get("max_total_krw", 2000000))
    budget = int(cap * float(plan.get("inverse_ratio", 0.5)) // 10000 * 10000)
    rules = {"stop_loss_pct": -2.5, "half_at": 2, "take_profit_pct": 3, "trail_pct": 1, "tp_mode": "trail",
             "lock_at": 1.5, "lock_floor": 0.3, **(plan.get("inverse_rules") or {})}
    bot.log(f"하락장 대응 · {why} → {inv['name']} 매수 계획 (한도의 {round(budget / cap * 100)}%)")
    return {
        "created": bot.now().isoformat(timespec="minutes"),
        "note": f"하락장 대응 · {why} · 종목 대신 {inv['name']}",
        "regime": "down", "regime_info": minfo,
        "stocks": [{"code": inv["code"], "name": inv["name"], "budget_krw": budget,
                    "max_buy_price": bot.round_up_tick(c[0] * 1.005), "style": "hedge",
                    "why": f"하락장 대응 · {why} · 지수가 빠지면 오르는 ETF", "rules": rules,
                    "reasons": [f"하락장 대응: {why}. 지수가 빠지는 장에서는 개별 종목을 사도 같이 빠지기 쉬워, "
                                "코스피200과 반대로 움직이는 ETF로 하락에서 수익을 노립니다.",
                                "레버리지 없는 1배 상품이고, 한도의 절반만 씁니다. 손절 -2.5%, +2%에서 절반 익절, "
                                "+1.5%를 찍으면 +0.3% 아래로는 내주지 않습니다.",
                                "주의: 지수가 반등하면 손실이 나므로 빠르게 손절합니다."]}],
    }


def evaluate():
    """점검용: 보유 종목이 지금 기준에 맞는지 + 지금 새로 고르면 무엇인지 (주문 없음)"""
    plan = bot.load(bot.PLAN, {})
    k = bot.KIS("real", plan.get("accounts"))
    mode, minfo = regime(k)
    print("시장", mode, minfo)
    for keys, b in US_BENCH:
        print("해외 동종", keys[0], us_change(k, keys[0]))
    try:
        q = market.quote(k, "005930")
        print("업종 확인 삼성전자", q.get("sector"), "52주 고가", q.get("w52_high"))
    except Exception as e:
        print("업종 확인 실패", e)
    for st in plan.get("stocks", []):
        c = daily(k, st["code"])
        print("보유", st["name"], st.get("style"), f"오늘 {(c[0] / c[1] - 1) * 100:+.1f}%", f"이틀 {(c[0] / c[2] - 1) * 100:+.1f}%",
              "종가", c[0], "| 주도주", (lead_score(c, minfo.get("m20", 0), minfo.get("wk5")) or {}).get("detail"),
              "| 기본", {x: y for x, y in (score(c) or {}).items() if x in ("tier", "score", "dd", "above60")})
        time.sleep(0.2)
    p = make(dict(plan, stocks=[], proposal=None), {}, k)
    for x in (p or {}).get("stocks", []):
        c = daily(k, x["code"])
        print("후보", x["name"], x["style"], x["why"], f"오늘 {(c[0] / c[1] - 1) * 100:+.1f}%", f"이틀 {(c[0] / c[2] - 1) * 100:+.1f}%")
    print("노트", p and p.get("note"))
    print("탈락 사유", REJ, "오늘봉", len(TODAY))


def main():
    if "--eval" in sys.argv:
        return evaluate()
    if "--scan" in sys.argv:  # 점검용: 넓게 보기 후보만 출력 (계획·주문 없음)
        k = bot.KIS("real", bot.load(bot.PLAN, {}).get("accounts"))
        r = ranked(k)
        print("거래대금 상위", len(r), r)
        return
    plan = bot.load(bot.PLAN, {})
    state = bot.load(bot.STATE, {})
    bot.apply_compound(plan, state)
    mode = plan.get("mode", "demo")
    auto = "--auto" in sys.argv
    if auto:
        # 매매 실행 직후 단계: 매도 체결로 한도가 생겼을 때만 새 계획을 만든다
        need = state.get("need_plan")
        if not need or plan.get("paused"):
            return
        if isinstance(need, dict):
            RECLAIMED.update(need.get("reclaimed", []))
        if plan.get("exit_by") and bot.now().date().isoformat() >= str(plan["exit_by"]):
            state.pop("need_plan", None)
            bot.save(bot.STATE, state)
            return  # 청산일 이후에는 새 계획을 만들지 않는다
        state.pop("need_plan", None)
        bot.save(bot.STATE, state)
        status = bot.load(bot.STATUS, {})
        cap = float(plan.get("max_total_krw", 2000000))
        room = float((status.get("total") or {}).get("remaining", cap))
        sold = ", ".join(dict.fromkeys(need.get("sold", [])))
        if room < cap / PICKS * 0.4:
            bot.log(f"{sold} 정리 후 남은 투자 가능액 {bot.won(room)} · 한도가 부족해 새 계획은 만들지 않음")
            return
        npos = len(status.get("positions") or [])
        if npos >= int(plan.get("max_positions", 99)):
            bot.log(f"{sold} 정리 후에도 보유 {npos}종목 (최대 {plan.get('max_positions')}) → 새 종목 안 삼, 기존 종목이 팔릴 때까지 대기")
            return
        bot.log((need.get("note") or f"{sold} 정리로") + f" 투자 가능액 {bot.won(room)} → 새 매수 계획 자동 작성")
    try:
        # 종목 중복 확인은 실제 주문이 이루어지는 계좌와 동일한 계좌 기준으로 한다.
        # 모의투자 중에는 모의 계좌, 실전 중에는 실전 계좌의 보유 종목을 조회한다.
        kis = bot.KIS(mode, plan.get("accounts"))
        prop = make(plan, state, kis)
        if REBREAK:
            today = bot.now().date().isoformat()
            rb = {c: v for c, v in (state.get("rebreak") or {}).items() if str(v.get("at", ""))[:10] == today}
            rb.update(REBREAK)
            state["rebreak"] = rb
            bot.save(bot.STATE, state)
            print("재돌파 감시 목록", {c: v["name"] for c, v in rb.items()})
    except Exception as e:
        detail = f"{type(e).__name__}: {e}"
        bot.log(f"계획 작성 실패: {detail}")
        bot.write_api_health(False, f"매수 계획 생성 실패 · {detail}", mode)
        bot.notify("계획 작성 실패", detail[:350] + " · 앱의 최근 기록 확인")
        return
    if not prop and plan.get("selection") == "momentum":
        try:
            prop = index_plan(plan, state, kis, (plan.get("regime_info") or {}))
        except Exception as e:
            print("지수 따라가기 실패", e)
    if not prop:
        if plan.get("selection") == "momentum":
            bot.log("지금은 조건에 맞는 움직이는 종목이 없어 현금으로 쉼 · 30분 뒤 다시 확인")
            return
        bot.log("이번 주는 조건에 맞는 종목이 없어 계획을 올리지 않음")
        bot.notify("이번 주 매수 계획 없음", "조건에 맞는 종목이 없어 쉬어갑니다")
        return
    old = plan.get("proposal") or {}
    key = lambda p: [(s["code"], s["budget_krw"], s["max_buy_price"], bool(s.get("reasons"))) for s in p.get("stocks", [])]
    if key(old) == key(prop):
        bot.log("계획 다시 확인 · 기존 제안과 같음")
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            bot.notify("계획 변동 없음", "올라와 있는 계획이 지금도 유효합니다")
        return
    plan["proposal"] = prop
    bot.save(bot.PLAN, plan)
    names = ", ".join(s["name"] for s in prop["stocks"])
    bot.log(f"새 매수 계획 제안: {names}")
    if auto:
        if plan.get("auto_confirm", plan.get("mode", "demo") == "demo"):
            bot.notify("새 추천 · 자동 매수 예정", f"{names} · 10분 안에 자동 컨펌 후 매수합니다")
        else:
            bot.notify(("실전 시작 · " if need.get("note") else "매도 완료 · ") + "새 매수 계획이 올라왔습니다", f"{names} · 앱의 매수 예정·검토에서 컨펌해 주세요")
    else:
        bot.notify("새 매수 계획 — 컨펌해 주세요", f"{names} · 앱에서 확인")


if __name__ == "__main__":
    main()
