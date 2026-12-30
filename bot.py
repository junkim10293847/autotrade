"""
국내주식 자동매매 봇 (한국투자증권 Open API) — 존박

규칙 (단순하게)
1. 매도 감시는 계좌의 모든 보유 종목에 적용한다. 신규 매수는 plan.json 에 컨펌된 종목만 한다.
2. 매수: 현재가가 '최대매수가' 이하이면 종목별 예산만큼 지정가로 한 번만 산다.
3. 매도(시장가, 전량): 익절 +10% 이상 / 손절 -7% 이하 / 산 지 14일 지나면 정리.
4. "paused": true 이면 아무것도 하지 않는다. (비상 정지)
5. 모든 행동은 log.md, 주문·성적은 state.json, 휴대폰 화면용 요약은 status.json 에 남긴다.
"""
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
PLAN, STATE, STATUS, LOG = (os.path.join(ROOT, f) for f in ("plan.json", "state.json", "status.json", "log.md"))
ARCHIVE = os.path.join(ROOT, "state_archive.json")
JOURNAL = os.path.join(ROOT, "journal.json")  # 매매 일지: 살 때의 근거·시장 상태 + 팔 때의 결과 (교훈 데이터)

URLS = {
    "demo": "https://openapivts.koreainvestment.com:29443",
    "real": "https://openapi.koreainvestment.com:9443",
}
KST = ZoneInfo("Asia/Seoul")


def now():
    return datetime.now(KST)


_MASK = __import__("re").compile(r"(CANO=|ACNT_PRDT_CD=)[0-9]+")


def log(msg):
    msg = _MASK.sub(lambda m: m.group(1) + "****", str(msg))  # 오류 주소에 들어간 계좌번호 가리기
    line = f"- {now():%Y-%m-%d %H:%M} KST · {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def notify(title, body):
    """ntfy 주제 URL로 휴대폰 알림 전송"""
    try:
        topic = open(os.path.join(ROOT, "notify.txt"), encoding="utf-8").read().strip()
        if topic:
            # 한글 제목은 HTTP 머리글로 못 보내서 JSON 방식으로 보낸다
            r = requests.post("https://ntfy.sh/", timeout=10,
                              json={"topic": topic, "title": str(title), "message": str(body), "tags": ["chart_with_upwards_trend"]})
            if r.status_code >= 300:
                print("알림 실패", r.status_code, r.text[:200])
    except Exception as e:
        print("알림 실패", e)


def api_error_detail(response):
    """HTTP 오류 응답에 포함된 KIS 메시지를 로그에 남긴다."""
    try:
        data = response.json()
        detail = data.get("msg1") or data.get("message") or data.get("error_description") or str(data)
    except Exception:
        detail = (response.text or "").strip()[:500]
    return f"HTTP {response.status_code}: {detail or response.reason}"


def write_api_health(ok, message, mode=None):
    """API 연결 결과를 status.json에 남기되 기존 손익/주문 데이터는 보존한다."""
    status = load(STATUS, {})
    status["api"] = {"ok": bool(ok), "message": str(message)[:600],
                     "checked": now().isoformat(timespec="seconds"), "mode": mode}
    save(STATUS, status)


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# v147: 늦게 여는 날 (새해 첫 거래일 10시 개장) · 휴장일
LATE_OPEN = {"2027-01-04": 10 * 60}
CLOSED_DAYS = {"2026-12-31", "2027-01-01"}


def market_open(t=None):
    t = t or now()
    if t.weekday() >= 5 or t.date().isoformat() in CLOSED_DAYS:
        return False
    m = t.hour * 60 + t.minute
    start = LATE_OPEN.get(t.date().isoformat(), 9 * 60)
    return start <= m <= 15 * 60 + 15  # 장 시작 ~ 마감 15분 전 (9시 첫 실행에 미리 주문을 건다)


def tick(price):
    """국내 주식 호가 단위"""
    for limit, unit in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if price < limit:
            return unit
    return 1000


def round_down_tick(price):
    u = tick(price)
    return int(math.floor(price / u) * u)


def today_orders(state, code=None, side=None, active=True):
    """오늘 낸 주문만 (지정가 주문은 장 마감 때 소멸하므로 지난날 주문은 제외)"""
    t = now().date().isoformat()
    out = []
    for key, o in state.get("orders", {}).items():
        if str(o.get("created", ""))[:10] != t:
            continue
        if code and o.get("code") != code or side and o.get("side") != side:
            continue
        if active and o.get("status") not in ("accepted", "partial", "unmatched"):
            continue
        out.append((key, o))
    return out


def find_order(state, order_no):
    for o in state.get("orders", {}).values():
        if str(o.get("order_no")) == str(order_no):
            return o
    return {}


def round_up_tick(price):
    u = tick(price)
    return int(math.ceil(price / u) * u)


class KIS:
    def __init__(self, mode, accounts=None):
        self.mode = mode
        self.base = URLS[mode]
        sfx = mode.upper()
        self.key = os.environ[f"KIS_APP_KEY_{sfx}"]
        self.secret = os.environ[f"KIS_APP_SECRET_{sfx}"]
        acct = (os.environ.get(f"KIS_ACCOUNT_{sfx}") or (accounts or {}).get(mode, "")).replace("-", "").strip()
        if len(acct) < 8:
            raise ValueError(f"{mode} 계좌번호가 없습니다 (Secrets: KIS_ACCOUNT_DEMO / KIS_ACCOUNT_REAL)")
        self.acct, self.prod = acct[:8], (acct[8:10] or "01")
        self.token = self._token()

    def _token(self):
        """토큰은 하루 유효 — 캐시해 두고 20시간마다만 새로 받는다 (발급 횟수 제한·알림 방지)"""
        cache = os.path.join(ROOT, f".kis_token_{self.mode}.json")
        c = load(cache, {})
        if c.get("key") == self.key[:6] and now().timestamp() - c.get("at", 0) < 20 * 3600:
            return c["token"]
        r = requests.post(f"{self.base}/oauth2/tokenP", timeout=15,
                          json={"grant_type": "client_credentials", "appkey": self.key, "appsecret": self.secret})
        r.raise_for_status()
        tok = r.json()["access_token"]
        save(cache, {"key": self.key[:6], "at": now().timestamp(), "token": tok})
        return tok

    def _h(self, tr_id):
        return {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {self.token}",
                "appkey": self.key, "appsecret": self.secret, "tr_id": tr_id, "custtype": "P"}

    def tr(self, real_id):
        return ("V" + real_id[1:]) if self.mode == "demo" else real_id

    def get_read(self, url, *, timeout=20, **kwargs):
        """잔고·시세 등 조회 GET만 재시도. 주문 POST는 절대 자동 재전송하지 않는다."""
        last = None
        for attempt in range(4):
            try:
                r = requests.get(url, timeout=timeout, **kwargs)
                if r.status_code == 429 or r.status_code >= 500:
                    last = RuntimeError(api_error_detail(r))
                    if attempt < 3:
                        time.sleep((2, 4, 8)[attempt])
                        continue
                    raise last
                if not r.ok:
                    raise RuntimeError(api_error_detail(r))
                return r
            except (requests.Timeout, requests.ConnectionError) as e:
                last = e
                if attempt < 3:
                    time.sleep((2, 4, 8)[attempt])
                    continue
                raise RuntimeError(f"조회 재시도 4회 실패: {type(e).__name__}: {e}") from e
        raise RuntimeError(f"조회 재시도 실패: {last}")

    def price(self, code):
        r = self.get_read(f"{self.base}/uapi/domestic-stock/v1/quotations/inquire-price", timeout=15,
                          headers=self._h("FHKST01010100"),
                          params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
        p = r.json().get("output", {}).get("stck_prpr")
        return int(p) if p else None

    def orderable_cash(self):
        """미수 없이 살 수 있는 금액 (매수가능조회 nrcvb_buy_amt), 실패하면 D+2 예수금"""
        try:
            r = self.get_read(f"{self.base}/uapi/domestic-stock/v1/trading/inquire-psbl-order", timeout=15,
                              headers=self._h(self.tr("TTTC8908R")),
                              params={"CANO": self.acct, "ACNT_PRDT_CD": self.prod, "PDNO": "005930", "ORD_UNPR": "",
                                      "ORD_DVSN": "01", "CMA_EVLU_AMT_ICLD_YN": "N", "OVRS_ICLD_YN": "N"})
            o = r.json().get("output") or {}
            v = o.get("nrcvb_buy_amt") or o.get("ord_psbl_cash")
            if v not in (None, ""):
                return float(v)
        except Exception:
            pass
        r = self.get_read(f"{self.base}/uapi/domestic-stock/v1/trading/inquire-balance", timeout=20,
                          headers=self._h(self.tr("TTTC8434R")),
                          params={"CANO": self.acct, "ACNT_PRDT_CD": self.prod, "AFHR_FLPR_YN": "N", "OFL_YN": "",
                                  "INQR_DVSN": "02", "UNPR_DVSN": "01", "FUND_STTL_ICLD_YN": "N",
                                  "FNCG_AMT_AUTO_RDPT_YN": "N", "PRCS_DVSN": "00",
                                  "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""})
        s = (r.json().get("output2") or [{}])[0]
        return float(s.get("prvs_rcdl_excc_amt") or 0)

    def holdings(self):
        r = self.get_read(f"{self.base}/uapi/domestic-stock/v1/trading/inquire-balance", timeout=20,
                          headers=self._h(self.tr("TTTC8434R")),
                          params={"CANO": self.acct, "ACNT_PRDT_CD": self.prod, "AFHR_FLPR_YN": "N", "OFL_YN": "",
                                  "INQR_DVSN": "02", "UNPR_DVSN": "01", "FUND_STTL_ICLD_YN": "N",
                                  "FNCG_AMT_AUTO_RDPT_YN": "N", "PRCS_DVSN": "00",
                                  "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""})
        payload = r.json()
        if payload.get("rt_cd") != "0":
            raise RuntimeError(f"잔고 조회 실패(KIS {payload.get('msg_cd', '')}): {payload.get('msg1', '응답 코드 오류')}")
        summary_rows = payload.get("output2", []) or []
        summary = summary_rows[0] if summary_rows else {}
        self.account_summary = {
            "cash": float(summary.get("ord_psbl_cash") or summary.get("dnca_tot_amt") or 0),
            "deposit": float(summary.get("dnca_tot_amt") or 0),
            "account_value": float(summary.get("tot_evlu_amt") or 0),
        }
        out = {}
        for row in payload.get("output1", []) or []:
            qty = int(float(row.get("hldg_qty") or 0))
            if qty > 0:
                out[row["pdno"]] = {"name": row.get("prdt_name", ""), "qty": qty,
                                    "sellable": int(float(row.get("ord_psbl_qty") or 0)),
                                    "avg": float(row.get("pchs_avg_pric") or 0), "now": float(row.get("prpr") or 0),
                                    "rate": float(row.get("evlu_pfls_rt") or 0)}
        return out

    _last_order = 0.0

    def _pace(self):
        """주문 API 사이 간격 확보 (모의 서버는 초당 처리 한도가 낮아 연속 주문 시 500 오류)"""
        gap = 1.2 if self.mode == "demo" else 0.3
        wait = KIS._last_order + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        KIS._last_order = time.time()

    def order(self, side, code, qty, price=None):
        """주문 접수 결과와 주문번호를 반환한다. 접수는 체결을 의미하지 않는다."""
        self._pace()
        tr_id = self.tr("TTTC0012U" if side == "buy" else "TTTC0011U")
        body = {"CANO": self.acct, "ACNT_PRDT_CD": self.prod, "PDNO": code,
                "ORD_DVSN": "01" if price is None else "00", "ORD_QTY": str(qty),
                "ORD_UNPR": "0" if price is None else str(price), "EXCG_ID_DVSN_CD": "KRX",
                "SLL_TYPE": "01" if side == "sell" else "", "CNDT_PRIC": ""}
        r = requests.post(f"{self.base}/uapi/domestic-stock/v1/trading/order-cash", timeout=15,
                          headers=self._h(tr_id), json=body)
        if r.status_code >= 500:
            # 접수 여부가 불확실하므로 재전송하지 않는다 (중복 주문 방지). 다음 실행 때 체결내역으로 확인 후 다시 판단.
            return {"ok": False, "msg": f"증권사 서버 일시 오류({r.status_code}) · 다음 실행 때 다시 시도", "order_no": "", "branch": "", "raw": {}}
        r.raise_for_status()
        data = r.json()
        out = data.get("output") or {}
        return {"ok": data.get("rt_cd") == "0", "msg": data.get("msg1", ""),
                "order_no": str(out.get("ODNO") or out.get("odno") or ""),
                "branch": str(out.get("KRX_FWDG_ORD_ORGNO") or out.get("ord_gno_brno") or ""),
                "raw": data}

    def cancel(self, order_no, branch):
        """미체결 주문 전량 취소 (정정취소 API)"""
        self._pace()
        body = {"CANO": self.acct, "ACNT_PRDT_CD": self.prod, "KRX_FWDG_ORD_ORGNO": branch or "",
                "ORGN_ODNO": order_no, "ORD_DVSN": "00", "RVSE_CNCL_DVSN_CD": "02",
                "ORD_QTY": "0", "ORD_UNPR": "0", "QTY_ALL_ORD_YN": "Y", "EXCG_ID_DVSN_CD": "KRX"}
        r = requests.post(f"{self.base}/uapi/domestic-stock/v1/trading/order-rvsecncl", timeout=15,
                          headers=self._h(self.tr("TTTC0013U")), json=body)
        r.raise_for_status()
        data = r.json()
        return data.get("rt_cd") == "0", data.get("msg1", "")

    def daily_fills(self, start_date=None, end_date=None):
        """당일 포함 3개월 이내 주문/체결 조회. output1은 주문별 누적 체결정보."""
        today = now().date()
        start_date = start_date or today.strftime("%Y%m%d")
        end_date = end_date or today.strftime("%Y%m%d")
        tr_id = self.tr("TTTC0081R")
        params = {"CANO": self.acct, "ACNT_PRDT_CD": self.prod,
                  "INQR_STRT_DT": start_date, "INQR_END_DT": end_date,
                  "SLL_BUY_DVSN_CD": "00", "CCLD_DVSN": "00", "INQR_DVSN": "00",
                  "INQR_DVSN_3": "00", "PDNO": "", "ORD_GNO_BRNO": "", "ODNO": "",
                  "INQR_DVSN_1": "", "CTX_AREA_FK100": "", "CTX_AREA_NK100": "",
                  "EXCG_ID_DVSN_CD": "KRX"}
        rows, fk, nk, cont = [], "", "", ""
        for _ in range(10):
            q = dict(params, CTX_AREA_FK100=fk, CTX_AREA_NK100=nk)
            r = self.get_read(f"{self.base}/uapi/domestic-stock/v1/trading/inquire-daily-ccld",
                              timeout=20, headers=self._h(tr_id), params=q)
            data = r.json()
            if data.get("rt_cd") != "0":
                raise RuntimeError(f"체결 조회 실패: {data.get('msg1', 'KIS API 오류')}")
            rows.extend(data.get("output1") or [])
            fk = (data.get("ctx_area_fk100") or "").strip()
            nk = (data.get("ctx_area_nk100") or "").strip()
            cont = r.headers.get("tr_cont", "")
            if cont not in ("M", "F") or not (fk or nk):
                break
        return rows


def recover_missing_sells(kis, state, days=10):
    """v130 버그 수정: 증권사 체결 내역에는 있는데 봇 기록(trades)에 없는 매도를 찾아 채운다.
    (12/18 9:55 KODEX 인버스 손절 매도가 주문 기록 유실로 실현 손익에서 빠짐)
    매입 단가는 같은 종목의 그 이전 매수 체결 평균으로 계산한다."""
    start = (now() - timedelta(days=days)).strftime("%Y%m%d")
    rows = kis.daily_fills(start_date=start)
    known = {str(t.get("order_no")) for t in state.get("trades", []) if t.get("order_no")}
    fills = []
    for r in rows:
        q = int(_num(r, "tot_ccld_qty", "TOT_CCLD_QTY"))
        if q <= 0:
            continue
        price = _num(r, "avg_prvs", "AVG_PRVS") or (_num(r, "tot_ccld_amt", "TOT_CCLD_AMT") / q)
        fills.append({"no": str(r.get("odno") or r.get("ODNO") or ""), "code": r.get("pdno") or r.get("PDNO"),
                      "name": r.get("prdt_name") or r.get("PRDT_NAME") or "", "side": "sell" if str(r.get("sll_buy_dvsn_cd")) == "01" else "buy",
                      "when": str(r.get("ord_dt", "")) + str(r.get("ord_tmd", "")), "qty": q, "price": float(price)})
    fills.sort(key=lambda f: f["when"])
    added = 0
    for i, f in enumerate(fills):
        if f["side"] != "sell" or not f["no"] or f["no"] in known:
            continue
        buys = [b for b in fills[:i] if b["side"] == "buy" and b["code"] == f["code"]]
        if not buys:
            continue  # 매입 단가를 알 수 없으면 채우지 않는다 (잘못된 손익 방지)
        bq = sum(b["qty"] for b in buys[-3:])
        cost = sum(b["qty"] * b["price"] for b in buys[-3:]) / bq
        pnl = (f["price"] - cost) * f["qty"]
        w = f["when"]
        date = f"{w[0:4]}-{w[4:6]}-{w[6:8]}T{w[8:10] or '15'}:{w[10:12] or '30'}+09:00"
        state.setdefault("trades", []).append({"code": f["code"], "name": f["name"], "date": date, "side": "sell",
                                               "qty": f["qty"], "price": round(f["price"], 4), "pnl": round(pnl),
                                               "reason": "기록 누락 복구", "estimated": False, "recovered": True,
                                               "order_no": f["no"]})
        known.add(f["no"])
        added += 1
        log(f"기록 누락 매도 복구 · {f['name']} {f['qty']}주 @ {won(f['price'])} · 실현손익 {won(pnl)}")
    return added


def sync_open_orders(kis, state, plan, held):
    """증권사에 실제로 걸려 있는 오늘 주문과 봇 기록을 맞춘다.
    - 기록에서 빠진 미체결 주문(동시 실행 등으로 유실)은 다시 기록 → 중복 주문·손절 막힘 방지
    - 계획에서 빠진 종목(앱에서 넘김 등)의 미체결 매수 주문은 취소
    - 같은 종목에 미체결 매수 주문이 2개 이상이면 마지막 것만 남기고 취소"""
    rows = kis.daily_fills()
    refs = {str(r.get("orgn_odno") or "").strip() for r in rows} - {""}
    open_rows = [r for r in rows if int(_num(r, "rmn_qty")) > 0 and r.get("cncl_yn") != "Y"
                 and not str(r.get("orgn_odno") or "").strip() and str(r.get("odno")) not in refs]
    orders = state.setdefault("orders", {})
    known = {str(o.get("order_no")): o for o in orders.values()}
    tday = now().strftime("%Y%m%d")
    related = ({s["code"] for s in plan.get("stocks", [])} | set(state.get("watch", {})) | set(state.get("buys", {}))
               | {o.get("code") for o in orders.values()})
    for r in open_rows:
        no = str(r.get("odno"))
        if no in known or str(r.get("pdno")) not in related:
            continue  # 봇과 관계없는 종목 주문(직접 낸 주문)은 기록하지 않는다
        side = "sell" if str(r.get("sll_buy_dvsn_cd")) == "01" else "buy"
        code = str(r.get("pdno"))
        h = held.get(code, {})
        o = {"order_no": no, "branch": str(r.get("ord_gno_brno") or ""), "side": side, "code": code,
             "name": r.get("prdt_name") or h.get("name") or code, "ordered_qty": int(_num(r, "ord_qty")),
             "limit_price": _num(r, "ord_unpr"), "filled_qty": int(_num(r, "tot_ccld_qty")),
             "filled_amount": _num(r, "tot_ccld_amt"), "remaining_qty": int(_num(r, "rmn_qty")),
             "created": now().isoformat(timespec="minutes"), "unit_cost": float(h.get("avg", 0)),
             "reason": "익절 예약 (복구)" if side == "sell" else "증권사 주문 복구",
             "status": "partial" if _num(r, "tot_ccld_qty") else "accepted", "last_seen": None}
        orders[f"{tday}:{no}"] = known[no] = o
        log(f"기록에 없던 미체결 주문 복구 · {o['name']} {'매도' if side == 'sell' else '매수'} {o['remaining_qty']}주 @ {won(o['limit_price'])}")
    plan_codes = {s["code"] for s in plan.get("stocks", [])}
    bot_codes = {o.get("code") for o in orders.values() if o.get("reason") != "증권사 주문 복구"} | set(state.get("watch", {}))
    by_code = {}
    for r in open_rows:
        if str(r.get("sll_buy_dvsn_cd")) != "01":
            by_code.setdefault(str(r.get("pdno")), []).append(r)
    for code, rs in by_code.items():
        rs.sort(key=lambda r: str(r.get("ord_tmd") or "") + str(r.get("odno")))
        if code not in plan_codes and code not in bot_codes:
            continue  # 봇이 다룬 적 없는 종목(직접 낸 주문)은 건드리지 않는다
        drop = rs if code not in plan_codes else rs[:-1]
        for r in drop:
            o = known.get(str(r.get("odno")), {})
            ok, msg = kis.cancel(str(r.get("odno")), str(r.get("ord_gno_brno") or o.get("branch") or ""))
            if ok:
                o["status"] = "canceled"
            why = "계획에서 빠진 종목" if code not in plan_codes else "중복 매수 주문"
            log(f"{o.get('name', code)} 미체결 매수 {int(_num(r, 'rmn_qty'))}주 취소 ({why}) → {'완료' if ok else '실패: ' + msg}")


def _num(row, *keys):
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            try:
                return float(str(value).replace(",", ""))
            except (TypeError, ValueError):
                pass
    return 0.0


def journal_add(state, order, qty, price, pnl):
    """매도 체결마다 일지 한 줄: 살 때 근거 + 결과(손익·이유·보유시간·최고 수익률). 나중에 어떤 조건이 돈을 벌었는지 분석용"""
    code = order.get("code")
    ent = state.get("entry", {}).get(code, {})
    buy = state.get("buys", {}).get(code, {})
    bought = ent.get("at") or buy.get("date")
    mins = None
    if bought:
        try:
            dt = datetime.fromisoformat(bought)
            dt = dt if dt.tzinfo else dt.replace(tzinfo=KST)
            mins = int((now() - dt).total_seconds() // 60)
        except Exception:
            mins = None
    cost = float(order.get("unit_cost") or 0)
    rec = {"id": f"{order.get('order_no')}:{qty}:{round(price)}", "code": code, "name": order.get("name"),
           "bought_at": bought, "sold_at": now().isoformat(timespec="minutes"), "held_min": mins,
           "buy_price": cost, "sell_price": round(price), "qty": qty, "pnl": round(pnl),
           "rate": round((price / cost - 1) * 100, 2) if cost else None,
           "max_rate": (state.get("maxrate") or {}).get(code), "reason": order.get("reason"),
           "style": ent.get("style"), "why": ent.get("why"), "features": ent.get("features"),
           "rules": ent.get("rules"),
           # 미끄러짐: 고를 때 가격 대비 실제 매수가 (실전 전환 때 모의와의 차이를 가늠)
           "slippage_pct": round((cost / float((ent.get("features") or {}).get("signal_price")) - 1) * 100, 2)
           if cost and (ent.get("features") or {}).get("signal_price") else None}
    j = load(JOURNAL, {"trades": [], "lessons": []})
    if rec["id"] not in {t.get("id") for t in j["trades"]}:
        j["trades"].append(rec)
        save(JOURNAL, j)


def track_order(state, result, side, code, name, qty, price, reason=None, unit_cost=0, days=None, rate=None):
    if not result.get("ok"):
        return False
    order_no = result.get("order_no")
    orders = state.setdefault("orders", {})
    if not order_no:
        # 주문번호 누락은 자동 재주문을 막고 수동 확인이 필요한 상태로 보존한다.
        key = f"{now():%Y%m%d%H%M%S}:{side}:{code}"
        orders[key] = {"order_no": "", "branch": "", "side": side, "code": code, "name": name,
                       "ordered_qty": int(qty), "limit_price": float(price or 0), "filled_qty": 0,
                       "filled_amount": 0, "remaining_qty": int(qty), "created": now().isoformat(timespec="minutes"),
                       "reason": reason, "unit_cost": float(unit_cost or 0), "days": days, "order_rate": rate,
                       "status": "unmatched", "last_seen": None}
        log(f"{name} 주문번호 누락 · 중복 주문 방지를 위해 확인 대기 상태로 저장")
        return True
    key = f"{now():%Y%m%d}:{order_no}"
    orders[key] = {"order_no": order_no, "branch": result.get("branch", ""), "side": side,
                   "code": code, "name": name, "ordered_qty": int(qty), "limit_price": float(price or 0),
                   "filled_qty": 0, "filled_amount": 0, "remaining_qty": int(qty),
                   "created": now().isoformat(timespec="minutes"), "reason": reason,
                   "unit_cost": float(unit_cost or 0), "days": days, "order_rate": rate,
                   "status": "accepted", "last_seen": None}
    log(f"{name} 주문번호 {order_no} 저장 · 체결 확인 대기")
    return True


def reconcile_fills(kis, state):
    """주문별 누적 체결량의 증가분만 반영하여 중복 집계를 방지한다."""
    orders = state.setdefault("orders", {})
    if not orders:
        return
    created_dates = [str(o.get("created", ""))[:10].replace("-", "") for o in orders.values() if o.get("created")]
    start_date = min(created_dates) if created_dates else now().strftime("%Y%m%d")
    rows = kis.daily_fills(start_date=start_date)
    by_no = {}
    for row in rows:
        no = str(row.get("odno") or row.get("ODNO") or "")
        if no:
            by_no[no] = row
    trades = state.setdefault("trades", [])
    for key, order in orders.items():
        row = by_no.get(str(order.get("order_no", "")))
        if not row:
            continue
        total_filled = int(_num(row, "tot_ccld_qty", "ccld_qty", "TOT_CCLD_QTY"))
        total_amount = _num(row, "tot_ccld_amt", "TOT_CCLD_AMT")
        avg_price = _num(row, "avg_prvs", "ccld_unpr", "AVG_PRVS")
        if total_filled <= 0:
            continue
        if avg_price <= 0 and total_amount > 0:
            avg_price = total_amount / total_filled
        if avg_price <= 0:
            continue
        # 응답에 누적 체결금액이 없을 때는 누적 평균가로 재구성
        if total_amount <= 0:
            total_amount = avg_price * total_filled
        old_qty = int(order.get("filled_qty", 0))
        old_amount = float(order.get("filled_amount", 0))
        if total_filled < old_qty:
            # 증권사 응답이 역행한 경우 기존 기록을 덮지 않는다.
            continue
        delta_qty = total_filled - old_qty
        delta_amount = total_amount - old_amount
        if delta_qty > 0:
            delta_price = delta_amount / delta_qty if delta_amount > 0 else avg_price
            side = order.get("side")
            if side == "sell":
                pnl = (delta_price - float(order.get("unit_cost", 0))) * delta_qty
                trades.append({"code": order.get("code"), "name": order.get("name"),
                               "date": now().isoformat(timespec="minutes"), "side": "sell",
                               "qty": delta_qty, "price": round(delta_price, 4),
                               "pnl": round(pnl), "days": order.get("days"),
                               "reason": order.get("reason"), "estimated": False,
                               "order_no": order.get("order_no")})
                log(f"실제 매도 체결 {order.get('name')} {delta_qty}주 @ {won(delta_price)} · 실현손익 {won(pnl)}")
                try:
                    journal_add(state, order, delta_qty, delta_price, pnl)
                except Exception as e:
                    print("매매 일지 기록 실패", e)
                notify(f"매도 체결 {order.get('name')}", f"{delta_qty}주 · 실현손익 {won(pnl)}")
                # 교체 매도가 아니면(익절·손절·기간 정리) 한도가 생겼으므로 같은 실행 끝에 새 계획을 자동으로 만든다
                momentum = load(PLAN, {}).get("selection") == "momentum"
                skip = ("청산",) if momentum else ("청산", "절반")  # 회전 운용: 절반 익절로 생긴 돈도 바로 다시 굴린다
                if order.get("reason") != "교체" and not str(order.get("reason", "")).startswith(skip):
                    need = state.setdefault("need_plan", {"since": now().isoformat(timespec="minutes"), "sold": []})
                    need["sold"].append(order.get("name"))
            else:
                buys = state.setdefault("buys", {})
                meta = buys.setdefault(order.get("code"), {"date": order.get("created"), "qty": 0, "krw": 0, "pending": True})
                meta["qty"] = int(meta.get("qty", 0)) + delta_qty
                meta["krw"] = float(meta.get("krw", 0)) + delta_amount
                meta["pending"] = int(row.get("rmn_qty") or 0) > 0
                log(f"실제 매수 체결 {order.get('name')} {delta_qty}주 @ {won(delta_price)}")
                notify(f"매수 체결 {order.get('name')}", f"{delta_qty}주 @ {won(delta_price)}")
            order["filled_qty"] = total_filled
            order["filled_amount"] = total_amount
        remaining = int(_num(row, "rmn_qty", "RMN_QTY"))
        order["remaining_qty"] = remaining
        order["status"] = "filled" if remaining == 0 and total_filled >= int(order.get("ordered_qty", 0)) else ("partial" if total_filled else "accepted")
        order["last_seen"] = now().isoformat(timespec="minutes")


def won(v):
    return f"{int(round(v)):,}원"


def run(plan, state, kis):
    tp = float(plan.get("take_profit_pct", 10))
    sl = float(plan.get("stop_loss_pct", -7))
    hold_days = int(plan.get("hold_days", 14))
    cap = float(plan.get("max_total_krw", 2000000))
    buys = state.setdefault("buys", {})
    trades = state.setdefault("trades", [])
    held = kis.holdings()
    try:
        reconcile_fills(kis, state)
    except Exception as e:
        log(f"체결내역 조회 지연 · 기존 주문 추적 유지: {type(e).__name__}: {e}")
    if now().strftime("%H:%M") >= "15:20" and state.get("recover_day") != now().date().isoformat():
        try:
            recover_missing_sells(kis, state)
            state["recover_day"] = now().date().isoformat()
        except Exception as e:
            log(f"누락 매도 복구 확인 실패: {type(e).__name__}: {e}")
    try:
        sync_open_orders(kis, state, plan, held)
    except Exception as e:
        log(f"미체결 주문 대조 실패 · 다음 실행 때 재시도: {type(e).__name__}: {e}")

    # 청산 시각이 지났으면 다른 일은 하지 않고 전량 매도만
    if exit_due(plan) and now().date().isoformat() > str(plan["exit_by"]) and not held:
        # 청산이 끝난 다음 날부터는 청산일을 자동 해제 (평소 운용으로 복귀)
        plan.pop("exit_by", None)
        plan.pop("exit_time", None)
        plan["stocks"] = []
        plan["proposal"] = None
        if plan.get("exit_keep_auto", True):  # v147: 청산 뒤에도 모의는 계속 (월말 청산 = 기록 정리용)
            log("청산일 정리 완료 · 청산일 해제 → 평소 운용으로 계속")
        else:
            log("청산일 정리 완료 · 기간 종료 → 자동 운용 끔 (다시 시작하려면 앱에서 켜기)")
            notify("운용 기간 종료", "모두 매도 완료 · 자동 운용을 껐습니다 · 2영업일 뒤 출금 가능")
            plan["auto_confirm"] = False
        save(PLAN, plan)
    if exit_due(plan):
        liquidate(plan, state, kis)
        write_status(plan, state, kis.holdings(), kis)
        return

    # 손실 한도: 넘으면 새 매수를 멈추고 손절·익절 관리만 계속
    if loss_guard(plan, state, kis):
        write_status(plan, state, kis.holdings(), kis)
        return

    # 아직 보유하지 않은 계획 종목은 (교체 대기·주문 걸림과 상관없이) 매번 현재가를 기록한다 → 앱에서 지정가까지 남은 차이 표시
    watch0 = state.setdefault("watch", {})
    for item in plan.get("stocks", []):
        c = item["code"]
        if c in held:
            continue
        try:
            px_now = kis.price(c)
        except Exception:
            px_now = None
        if px_now:
            watch0[c] = {**watch0.get(c, {}), "price": px_now, "checked": now().isoformat(timespec="minutes")}
        time.sleep(0.3)

    # 교체 선택 시 기존 보유분 매도가 끝날 때까지 신규 매수는 보류
    replacement = plan.get("replacement") or {}
    replace_codes = set(replacement.get("sell_codes", [])) if replacement.get("pending") else set()
    # B 방식: 새 계획에도 들어 있는 보유 종목은 교체 매도하지 않고 그대로 보유 (부족분만 추가 매수)
    replace_codes -= {s_["code"] for s_ in plan.get("stocks", [])}
    replacement_waiting = False
    for code in list(replace_codes):
        h = held.get(code)
        if not h:
            continue
        replacement_waiting = True
        pending = state.setdefault("replacement_sell_orders", {})
        last = pending.get(code, {})
        # 걸어 둔 익절 예약 주문이 주식을 묶고 있으면 먼저 취소한다 (교체 매도가 막히지 않게)
        tp_orders = [(k, o) for k, o in today_orders(state, code, "sell") if str(o.get("reason", "")).startswith("익절 예약")]
        other_sell = [o for k, o in today_orders(state, code, "sell") if not str(o.get("reason", "")).startswith("익절 예약")]
        if last.get("date") == now().date().isoformat() or other_sell:
            continue
        for k, o in tp_orders:
            ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
            if ok:
                o["status"] = "canceled"
            log(f"{h['name']} 교체 매도를 위해 익절 예약 취소 → {'완료' if ok else '실패: ' + msg}")
        qty = h["qty"] if tp_orders else h["sellable"]
        if qty > 0:
            h = {**h, "sellable": qty}
            result = kis.order("sell", code, h["sellable"])
            ok, msg = result["ok"], result["msg"]
            log(f"**교체 매도** {h['name']} {h['sellable']}주 시장가 → {'접수' if ok else '실패: ' + msg}")
            if ok:
                pending[code] = {"date": now().date().isoformat(), "qty": h["sellable"], "order_no": result.get("order_no")}
                track_order(state, result, "sell", code, h["name"], h["sellable"], None,
                            reason="교체", unit_cost=h["avg"], rate=h["rate"])
                state.setdefault("sell_orders", {})[code] = {"date": now().date().isoformat(), "qty": h["sellable"], "recorded": False}
                notify(f"교체 매도 {h['name']}", f"{h['sellable']}주 매도 주문 접수")
    if replacement.get("pending") and not any(c in held for c in replace_codes):
        replacement["pending"] = False
        plan["replacement"] = replacement
        save(PLAN, plan)
        log("기존 종목 교체 매도 완료 · 신규 매수 재개")
        notify("종목 교체 완료", "기존 보유 종목 정리가 확인되어 신규 매수를 재개합니다")

    trail_mode = plan.get("tp_mode") == "trail"
    trail = float(plan.get("trail_pct", 2))
    rules_by_code = {s["code"]: s.get("rules") for s in plan.get("stocks", []) if s.get("rules")}
    peaks = state.setdefault("peaks", {})
    for c in list(peaks):  # 팔린 종목의 추적 기록 정리
        if c not in held:
            peaks.pop(c, None)
    for c in list(state.get("half_done", {})):
        if c not in held:
            state["half_done"].pop(c, None)
    for c in list(state.get("maxrate", {})):
        if c not in held:
            state["maxrate"].pop(c, None)
    for c in list(state.get("theme_peak", {})):
        if c not in held:
            state["theme_peak"].pop(c, None)
    # 모든 계좌 보유 종목을 감시한다. 과거 매수일이 저장되지 않은 종목은 14일 조건만 적용하지 않는다.
    #  - 익절: 증권사에 +익절가 지정가 매도 주문을 미리 걸어 둔다 (닿는 순간 체결)
    #  - 손절·기간 정리: 봇이 확인할 때 걸어 둔 익절 주문을 취소하고 시장가로 판다
    try:
        holding_watch(kis, plan, state, held)
    except Exception as e:
        log(f"보유 종목 알림 건너뜀: {e}")
    for code, h in held.items():
        rule = rules_by_code.get(code) or {}  # 공격 슬롯 종목은 따로 정한 손절·익절 폭
        feats = ((state.get("entry") or {}).get(code) or {}).get("features") or {}
        is_theme = bool(feats.get("theme")) and plan.get("theme_hold", True)
        if is_theme:
            # 테마 보유 모드: 테마주는 작게 팔지 않고 테마가 살아 있는 동안 크게 따라간다
            #  - +3% 절반 익절 없음, +5% 찍은 뒤에야 +1.5% 아래로 안 내줌, 추적은 +5%부터 최고가 대비 -3%
            #  - 매도 시점은 '테마 건강'(관련주 흐름)으로 판단 (아래 테마 점검)
            rule = {**rule, "half_at": None, "lock_at": 5, "lock_floor": 1.5, "take_profit_pct": 5, "trail_pct": 3,
                    "tp_mode": "trail", **(plan.get("theme_hold_rules") or {})}
        sl_c = float(rule.get("stop_loss_pct", sl))
        half_done = state.setdefault("half_done", {})
        if code in half_done:
            sl_c = max(sl_c, -1.0)  # 절반 익절 뒤 남은 절반은 본전 근처(-1%)에서 지킨다
        tp_c = float(rule.get("take_profit_pct", tp))
        trail_c = float(rule.get("trail_pct", trail))
        trail_mode_c = rule.get("tp_mode", plan.get("tp_mode")) == "trail"
        if code in replace_codes:
            continue
        meta = buys.get(code, {})
        d = meta.get("date")
        ent_at = str((state.get("entry") or {}).get(code, {}).get("at") or "")
        if ent_at and (not d or ent_at[:10] > str(d)[:10]):
            d = ent_at[:10]  # 팔았다가 다시 산 종목은 다시 산 날을 기준으로 (예전 매수일로 바로 횡보 정리되는 일 방지)
        days = (now().date() - datetime.fromisoformat(d).date()).days if d else None
        cut = None
        # 수익 지키기: 한 번이라도 +lock_at% 까지 올랐으면 손절선을 +lock_floor% 로 끌어올려 이익을 손실로 바꾸지 않는다
        mx = state.setdefault("maxrate", {})
        mx[code] = max(float(mx.get(code, h["rate"])), h["rate"])
        lock_at = float(rule.get("lock_at", plan.get("lock_at", 0)) or 0)
        if lock_at and mx[code] >= lock_at:
            sl_c = max(sl_c, float(rule.get("lock_floor", plan.get("lock_floor", 0.5))))
        if plan.get("lock2_at") and mx[code] >= float(plan["lock2_at"]):
            # v135: +1.5% 넘게 갔던 종목은 -1%에서 정리 (+1~3%까지 갔다가 손실로 끝난 11건 합계 -15.8만 원)
            sl_c = max(sl_c, float(plan.get("lock2_floor", -1.0)))
        if h["rate"] <= sl_c and sl_c < 0 and h["rate"] > float(plan.get("peer_grace_floor", -6)) and plan.get("peer_grace", True):
            # 흔들기인지 추세가 꺾인 건지: 같은 업종 관련주가 오늘 +1% 이상 버티면 하루 한 번 손절을 -6%까지 미룬다
            g = state.setdefault("peer_grace", {})
            if g.get(code) != now().date().isoformat():
                pa = peer_avg_now(kis, state, code)
                if pa is not None and pa >= 1.0:
                    g[code] = now().date().isoformat()
                    log(f"{h['name']} 손절선({sl_c:+.1f}%) 도달 · 관련주 평균 {pa:+.1f}%로 업종은 살아 있어 흔들기로 보고 -6%까지 유예")
                    sl_c = float(plan.get("peer_grace_floor", -6))
            elif g.get(code) == now().date().isoformat():
                sl_c = float(plan.get("peer_grace_floor", -6))
        if h["rate"] <= sl_c:
            cut = (f"수익 지키기 {h['rate']:+.1f}% (최고 {mx[code]:+.1f}%)" if sl_c > 0 else f"손절 {h['rate']:+.1f}%")
        elif is_theme and (now().minute % 3 == 0 or now().strftime("%H:%M") >= "15:10"):
            # 테마 점검 (3분마다): 매도 시점은 테마가 꺾이는 신호로 판단
            pa = peer_avg_now(kis, state, code)
            th = state.setdefault("theme_peak", {})
            if pa is not None:
                th[code] = max(float(th.get(code, pa)), pa)
                drop = th[code] - pa
                if pa <= -2:
                    cut = f"테마 붕괴 {h['rate']:+.1f}% (관련주 평균 {pa:+.1f}%)"
                elif drop >= 4 and h["rate"] > 0:
                    cut = f"테마 꺾임 {h['rate']:+.1f}% (관련주 평균 최고 {th[code]:+.1f}% → {pa:+.1f}%)"
                elif now().strftime("%H:%M") >= "15:10" and pa < 0 and state.get("theme_eod", {}).get(code) != now().date().isoformat():
                    state.setdefault("theme_eod", {})[code] = now().date().isoformat()
                    cut = f"테마 약화 마감 정리 {h['rate']:+.1f}% (관련주 평균 {pa:+.1f}%, 하룻밤 넘기지 않음)"
        elif plan.get("theme_fade_exit", True) and h["rate"] < 1 and now().minute % 5 == 0:
            # 테마 이탈: 관련주들이 평균 -2% 이하로 함께 무너지는데 이 종목도 수익이 없으면 미리 정리
            pa = peer_avg_now(kis, state, code)
            if pa is not None and pa <= -2:
                cut = f"테마 이탈 {h['rate']:+.1f}% (관련주 평균 {pa:+.1f}%)"
        elif days is not None and days >= hold_days:
            cut = f"{hold_days}일 경과 정리 {h['rate']:+.1f}%"
        elif d and plan.get("stall_days") and now().hour >= int(plan.get("stall_hour", 14)) and code not in peaks \
                and code not in state.get("half_done", {}):
            # 횡보 정리: 산 뒤 N거래일이 지나도 +stall_pct% 미만이면 움직이지 않는 종목으로 보고 팔아 돈을 돌린다
            bd = datetime.fromisoformat(d).date()
            tdays = sum(1 for i in range(1, (now().date() - bd).days + 1)
                        if (bd + timedelta(days=i)).weekday() < 5)
            if tdays >= int(plan["stall_days"]) and h["rate"] < float(plan.get("stall_pct", 2)):
                pa = peer_avg_now(kis, state, code) if is_theme else None
                if is_theme and pa is not None and pa >= 0 and tdays < 3:
                    pass  # 테마가 살아 있으면(관련주 평균 플러스) 3거래일까지는 횡보로 정리하지 않는다
                else:
                    cut = f"횡보 정리 {tdays}거래일 {h['rate']:+.1f}%"
        _w = (state.get("why") or {}).get(code) or {}
        if not cut and plan.get("early_cut_at") is not None and h["rate"] <= float(plan["early_cut_at"]) \
                and _w.get("peer") is not None and _w["peer"] <= float(plan.get("early_cut_peer", -1)):
            # v143: 산 값 -2% 아래 + 같은 업종 관련주도 -1% 아래로 함께 밀리면 업종째 약해지는 중 → -4% 손절까지 기다리지 않고 정리
            cut = f"관련주와 함께 약세 조기 정리 {h['rate']:+.1f}% (관련주 평균 {_w['peer']:+.1f}%)"
        eod_target = is_theme or (plan.get("eod_close_all") and code != ((plan.get("inverse") or {}).get("code") or "114800"))
        if not cut and eod_target and plan.get("theme_eod_close") and now().strftime("%H:%M") >= "15:10" \
                and h["rate"] < float(plan.get("theme_eod_keep", 3)):
            # v134 (존박 결정 12/27): 테마주·급등주는 +3% 미만이면 그날 정리 — 밤사이 갭하락 손절이 2주 손실의 대부분이었음
            cut = f"당일 정리 {h['rate']:+.1f}% (+{float(plan.get('theme_eod_keep', 3)):.0f}% 미만은 하룻밤 넘기지 않음)"
        _core = plan.get("core_index") or {}
        if _core.get("enabled") and code == _core.get("code", "069500"):
            # v146 기본 몫(지수 ETF): 종목 규칙(당일 정리·횡보·이익 지키기)은 적용하지 않는다
            cut = None
            _ct = state.get("core_trend") or {}
            if h["rate"] <= float(_core.get("stop_pct", -6)):
                cut = f"기본(지수) 손절 {h['rate']:+.1f}%"
            elif now().strftime("%H:%M") >= "15:10" and _ct.get("date") == now().date().isoformat() and not _ct.get("on", True):
                cut = f"기본(지수) 추세 꺾임 정리 {h['rate']:+.1f}% (코스피 20일선 대비 {_ct.get('vs20')}%)"
        if cut and cut.startswith("손절") and str(plan.get("stop_hold_until", "")) >= now().date().isoformat():
            # 급락장 손절 보류: 앱에서 정한 날까지 손절 매도를 하지 않고 지켜본다 (익절은 그대로)
            held_log = state.setdefault("stop_hold_logged", {})
            if held_log.get(code) != now().date().isoformat():
                held_log[code] = now().date().isoformat()
                log(f"{h['name']} {cut} 이지만 손절 보류 중 ({plan.get('stop_hold_until')}까지) · 매도하지 않고 지켜봄")
            cut = None
        open_sells = today_orders(state, code, "sell")
        tp_open = [(k, o) for k, o in open_sells if str(o.get("reason", "")).startswith("익절 예약")]
        if cut:
            if any(o.get("reason") and not str(o.get("reason")).startswith("익절 예약") for _, o in open_sells):
                continue  # 이미 손절/정리 시장가 주문이 나가 있음
            for key, o in open_sells:  # 걸어 둔 익절 주문 취소
                ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
                if ok:
                    o["status"] = "canceled"
                log(f"{h['name']} 익절 예약 취소 ({cut}) → {'완료' if ok else '실패: ' + msg}")
                time.sleep(0.5)
            qty = h["qty"] if open_sells else h["sellable"]
            if qty <= 0:
                continue
            result = kis.order("sell", code, qty)
            ok, msg = result["ok"], result["msg"]
            log(f"**매도** {h['name']} {qty}주 시장가 ({cut}) → {'접수' if ok else '실패: ' + msg}")
            notify(f"매도 {h['name']}", f"{qty}주 · {cut}" + ("" if ok else " · 실패: " + msg))
            if ok:
                track_order(state, result, "sell", code, h["name"], qty, None,
                            reason=cut, unit_cost=h["avg"], days=days, rate=h["rate"])
            continue
        if plan.get("tp_mode") == "off" and not rule.get("tp_mode"):
            # 익절 없음: 손절·청산일로만 판다. 예전에 걸어 둔 익절 예약이 있으면 취소
            for k, o in tp_open:
                ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
                if ok:
                    o["status"] = "canceled"
                log(f"{h['name']} 익절 없음 설정 · 익절 예약 취소 → {'완료' if ok else '실패: ' + msg}")
            continue
        half_at = rule.get("half_at", plan.get("half_at"))
        if half_at is not None and code not in half_done and h["rate"] >= float(half_at) and h["qty"] >= 2 \
                and not open_sells:
            # 절반 익절: +half_at% 에 절반을 먼저 팔아 수익을 확정, 나머지는 추적 익절로 끝까지 따라간다
            q2 = min(h["qty"] // 2, h["sellable"])
            if q2 > 0:
                why = f"절반 익절 {h['rate']:+.1f}%"
                result = kis.order("sell", code, q2)
                ok, msg = result["ok"], result["msg"]
                log(f"**매도** {h['name']} {q2}주 시장가 ({why}) → {'접수' if ok else '실패: ' + msg} · 나머지는 본전 지키며 추적")
                notify(f"매도 {h['name']}", f"{q2}주 · {why}" + ("" if ok else " · 실패: " + msg))
                if ok:
                    half_done[code] = now().date().isoformat()
                    track_order(state, result, "sell", code, h["name"], q2, None,
                                reason=why, unit_cost=h["avg"], days=days, rate=h["rate"])
                continue
        if trail_mode_c:
            # 추적 익절(C): 증권사 익절 예약 대신 봇이 최고가를 기억했다가, 최고가에서 trail_c% 빠지면 시장가 매도
            for k, o in tp_open:  # 예약 방식에서 바꿨다면 남아 있는 익절 예약 주문 취소
                ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
                if ok:
                    o["status"] = "canceled"
                log(f"{h['name']} 추적 익절로 전환 · 익절 예약 취소 → {'완료' if ok else '실패: ' + msg}")
            pk = peaks.get(code)
            if pk is None and h["rate"] >= tp_c:
                pk = peaks[code] = {"start": now().isoformat(timespec="minutes"), "peak": h["now"]}
                log(f"{h['name']} 익절선 +{tp_c:g}% 도달 ({h['rate']:+.1f}%) → 추적 시작 · 최고가에서 {trail_c:g}% 빠지면 매도")
                notify(f"추적 익절 시작 {h['name']}", f"{h['rate']:+.1f}% · 최고가에서 {trail_c:g}% 빠지면 매도")
            if pk is not None:
                pk["peak"] = max(pk["peak"], h["now"])
                line = pk["peak"] * (1 - trail_c / 100)
                pk["line"] = round(line)
                sell_qty = h["qty"] if tp_open else h["sellable"]
                if h["now"] <= line and sell_qty > 0 and not today_orders(state, code, "sell"):
                    peak_rate = (pk["peak"] / h["avg"] - 1) * 100 if h["avg"] else 0
                    why = f"추적 익절 (최고 {peak_rate:+.1f}% → {h['rate']:+.1f}%)"
                    result = kis.order("sell", code, sell_qty)
                    ok, msg = result["ok"], result["msg"]
                    log(f"**매도** {h['name']} {sell_qty}주 시장가 ({why}) → {'접수' if ok else '실패: ' + msg}")
                    notify(f"매도 {h['name']}", f"{sell_qty}주 · {why}" + ("" if ok else " · 실패: " + msg))
                    if ok:
                        track_order(state, result, "sell", code, h["name"], sell_qty, None,
                                    reason=why, unit_cost=h["avg"], days=days, rate=h["rate"])
            continue
        # 익절 예약(A): 아직 주문이 안 걸린 수량(sellable)만큼 익절가 지정가 매도를 건다
        if h["sellable"] > 0 and h["avg"] > 0:
            px = round_up_tick(h["avg"] * (1 + tp_c / 100))
            if h["now"] >= px:  # 이미 익절가 위면 바로 시장가로
                px, why = None, f"익절 {h['rate']:+.1f}%"
            else:
                why = f"익절 예약 +{tp_c:g}% ({won(px)})"
            result = kis.order("sell", code, h["sellable"], px)
            ok, msg = result["ok"], result["msg"]
            log(f"{'**매도**' if px is None else '익절 예약'} {h['name']} {h['sellable']}주 {'시장가' if px is None else '@ ' + won(px)} → {'접수' if ok else '실패: ' + msg}")
            if px is None:
                notify(f"매도 {h['name']}", f"{h['sellable']}주 · {why}")
            if ok:
                track_order(state, result, "sell", code, h["name"], h["sellable"], px,
                            reason=why, unit_cost=h["avg"], days=days, rate=h["rate"])
            time.sleep(0.3)

    manual_buys(plan, state, kis, cap)
    if plan.get("mode") == "demo" and plan.get("reset_demo"):
        # 모의 새 출발: 예전에 남아 있던 모의 보유 종목을 모두 정리 (모의 계좌에서만)
        held0 = kis.holdings()
        plan["trim_sells"] = [{"id": f"reset-{now():%Y%m%d}-{c}", "code": c, "name": h["name"],
                               "qty": int(h.get("sellable", h["qty"]) or h["qty"]), "why": "모의 새 출발 정리"}
                              for c, h in held0.items()]
        plan.pop("reset_demo")
        save(PLAN, plan)
        log(f"모의 새 출발 · 예전 모의 보유 {len(held0)}종목 정리 매도")
    trim_sells(plan, state, kis)
    try:
        weekend_hedge_exit(plan, state, kis)
    except Exception as e:
        log(f"주말 전 인버스 정리 실패: {type(e).__name__}: {e}")
    try:
        news_exit(plan, state, kis)
    except Exception as e:
        log(f"악재 뉴스 확인 실패: {type(e).__name__}: {e}")
    auto_pilot(plan, state, kis, cap)
    weekly_summary(plan, state, kis)

    # 청산일: 정한 날 정한 시각 이후에는 봇이 산 종목을 모두 시장가로 팔고, 그날은 새로 사지 않는다
    if exit_day(plan):
        if not state.get("exit_logged") == now().date().isoformat():
            state["exit_logged"] = now().date().isoformat()
            log(f"청산일({plan['exit_by']}) · 오늘은 새로 사지 않고 {plan.get('exit_time', '14:30')}에 전부 매도 예정")
        write_status(plan, state, kis.holdings(), kis)
        return

    # 교체 매도가 남아 있으면 신규 매수 금지
    if replacement.get("pending") or replacement_waiting:
        write_status(plan, state, kis.holdings(), kis)
        return

    # 투자한도는 계획 예산이 아니라 실제 보유원가 + 당일 미체결 예약금액 기준
    held_now = kis.holdings()
    invested = sum(h["avg"] * h["qty"] for h in held_now.values())
    # 미체결 매수 주문은 보유 여부와 무관하게 투자한도에서 예약액으로 차감한다.
    active_buy_orders = [o for o in state.get("orders", {}).values()
                         if o.get("side") == "buy" and o.get("status") in ("accepted", "partial", "unmatched")
                         and str(o.get("created", ""))[:10] == now().date().isoformat()]  # 지난날 주문은 소멸
    pending_cost = sum(max(0, int(o.get("remaining_qty", 0) or 0)) * float(o.get("limit_price", 0) or 0)
                       for o in active_buy_orders)
    # 구버전 state에 주문 상세가 없을 때만 buys의 예약액을 보완 사용한다.
    if not active_buy_orders:
        pending_cost = sum(float(v.get("requested_krw", v.get("krw", 0)) or 0)
                           for v in buys.values() if v.get("pending", False)
                           and str(v.get("date", ""))[:10] == now().date().isoformat())
    available = max(0, cap - invested - pending_cost)
    eligible = []
    plan_key = str(plan.get("confirmed_at") or plan.get("created") or "legacy")
    plan_attempts = state.setdefault("plan_buy_attempts", {})
    today = now().date().isoformat()
    watch = state.setdefault("watch", {})

    orders_all = state.get("orders", {})
    unfilled_limit = int(plan.get("unfilled_days", 2))
    dropped = []
    for item in plan.get("stocks", []):
        code = item["code"]
        # 오늘 낸 매수 주문이 살아 있으면 체결을 기다린다 (지정가 주문은 장 마감 때 자동 소멸)
        active_list = today_orders(state, code, "buy")
        # 앱에서 지정가를 올렸으면 오늘 걸어 둔 미체결 주문을 취소하고 새 지정가로 다시 건다
        new_lim = round_down_tick(float(item["max_buy_price"]))
        for key, o in active_list:
            if int(o.get("filled_qty", 0) or 0) == 0 and o.get("order_no") and float(o.get("limit_price", 0)) < new_lim:
                ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
                log(f"{item.get('name', code)} 지정가 변경 → 기존 주문 취소 {'완료' if ok else '실패: ' + msg}")
                if ok:
                    o["status"] = "canceled"
                    plan_attempts.pop(f"{plan_key}:{code}", None)
        active_buy = bool(today_orders(state, code, "buy"))
        attempt_key = f"{plan_key}:{code}"
        att = plan_attempts.get(attempt_key)
        if att and not active_buy:
            # 지난날 주문이 한 주도 체결되지 않고 소멸했으면 같은 계획으로 다시 감시·주문한다.
            o = find_order(state, att.get("order_no"))
            if str(att.get("date", ""))[:10] < today and int(o.get("filled_qty", 0) or 0) == 0:
                plan_attempts.pop(attempt_key, None)
                att = None
                # 방법 2: 지정가 주문이 여러 날 계속 안 사지면 계획에서 빼고, 묶였던 돈으로 새 계획을 만든다
                misses = unfilled_days(state, code, plan)
                if code not in held_now and misses >= unfilled_limit:
                    nm = item.get("name", code)
                    dropped.append(code)
                    state.setdefault("dropped", {})[code] = {"date": today, "name": nm, "days": misses}
                    watch[code] = {**watch.get(code, {}), "state": "dropped", "checked": now().isoformat(timespec="minutes")}
                    need = state.setdefault("need_plan", {"since": now().isoformat(timespec="minutes"), "sold": []})
                    need["sold"].append(f"{nm}(미체결)")
                    log(f"{nm} 지정가 {won(round_down_tick(float(item['max_buy_price'])))} 매수가 {misses}일 연속 미체결 → 계획에서 정리 · 묶였던 돈은 새 계획에 사용")
                    notify(f"미체결 정리 {nm}", f"{misses}일 동안 지정가에 안 사져서 계획에서 뺐습니다 · 새 계획을 만듭니다")
                    continue
                log(f"{item.get('name', code)} 지난 주문 미체결({misses}일째) → 오늘 다시 감시")
        if active_buy:
            watch[code] = {**watch.get(code, {}), "state": "ordered", "checked": now().isoformat(timespec="minutes")}
            continue
        if att:
            watch[code] = {**watch.get(code, {}), "state": "done", "checked": now().isoformat(timespec="minutes")}
            continue
        if plan.get("selection") == "momentum" and code in held_now:
            continue  # 이미 들고 있는 종목은 더 사지 않는다 (지난 계획이 새 계획에 남아 추가 매수되는 일 방지)
        if plan.get("selection") == "momentum":
            # v113: 오늘 판 종목은 같은 날 다시 사지 않는다 (12/8 삼성물산 횡보 정리 직후 재매수)
            if any(t.get("code") == code and t.get("side") == "sell" and str(t.get("date", ""))[:10] == today
                   for t in state.get("trades", [])):
                continue
            # v113: 예전 날 고른 종목이 새 계획에 남아 있으면 사지 않는다 (12/8 포스코인터 금요일 가격으로 재주문)
            picked = str((item.get("features") or {}).get("picked_at") or "")[:10]
            if picked and picked < today:
                continue
        # 같은 계획 안에서의 재매수는 위 attempt 기록이 막는다. 예전에 사고판 종목도 새 계획이면 다시 살 수 있다.
        eligible.append(item)
    if dropped:
        plan["stocks"] = [s_ for s_ in plan.get("stocks", []) if s_["code"] not in dropped]
        save(PLAN, plan)
    # v114 (12/9 존박): 투자금이 크지 않으니 동시에 들고 있는 종목 수를 제한한다. 가득이면 새 종목은 사지 않고 기존 종목이 팔릴 때까지 기다린다.
    max_pos = int(plan.get("max_positions", 99))
    pending_new = {o.get("code") for _, o in today_orders(state, side="buy") if o.get("code") not in held_now}
    slots = max(0, max_pos - len(held_now) - len(pending_new))
    if len(eligible) > slots:
        if slots == 0 and state.get("full_log_day") != today:
            state["full_log_day"] = today
            log(f"보유 {len(held_now)}종목으로 가득 (최대 {max_pos}) → 새 종목은 사지 않고 기존 종목이 팔릴 때까지 대기")
        inv_code = (plan.get("inverse") or {}).get("code") or "114800"
        eligible = [x for x in eligible if x["code"] == inv_code] + [x for x in eligible if x["code"] != inv_code][:slots]  # 인버스(하락장 방어)는 예외
    # 남은 한도를 미매수 후보 수로 나눠 특정 종목 하나가 현금을 독점하지 않도록 한다.
    per_stock_room = (min(cap * float(plan.get("max_single_ratio", 0.5)), available) if plan.get("conviction_sizing")
                      else min(cap / 3, available / max(1, len(eligible)))) if eligible else 0  # v141: 확신 비중이면 계획 예산대로(한 종목 최대 한도의 50%)

    if plan.get("selection") == "momentum" and eligible:
        ca = str(plan.get("confirmed_at") or "")
        try:
            cd = datetime.fromisoformat(ca.replace("Z", "+00:00")).astimezone(KST).date() if ca else None
        except ValueError:
            cd = None
        if cd and cd != now().date():
            # 모멘텀 계획은 그날 장중 흐름으로 고른 것이라 다음 날로 넘기지 않는다 (어제 가격으로 아침에 사는 일 방지)
            if state.get("stale_plan_day") != now().date().isoformat():
                state["stale_plan_day"] = now().date().isoformat()
                log(f"어제({cd}) 고른 계획은 오늘 사지 않음 · 오늘 장중 흐름으로 새로 고름")
            eligible = []
            if state.get("stale_need_day") != now().date().isoformat():  # 새 계획 요청은 하루 한 번만 (반복 요청·기록 방지)
                state["stale_need_day"] = now().date().isoformat()
                state["need_plan"] = state.get("need_plan") or {"since": now().isoformat(timespec="minutes"), "sold": [], "note": "새 날"}
    for item in eligible:
        code, name = item["code"], item.get("name", item["code"])
        if code in state.get("half_done", {}):
            continue  # 절반 익절한 종목은 다시 채워 사지 않는다
        price = kis.price(code)
        if not price:
            log(f"{name} 시세 조회 실패, 다음 회차에 재시도")
            continue
        prev_state = watch.get(code, {}).get("state")
        watch[code] = {**watch.get(code, {}), "price": price, "checked": now().isoformat(timespec="minutes"), "state": "above"}
        # 미리 주문: 현재가와 상관없이 지정가 매수 주문을 증권사에 걸어 둔다.
        # 현재가가 이미 지정가 이하면 즉시 체결, 아니면 가격이 닿는 순간 증권사가 체결한다.
        px = round_down_tick(float(item["max_buy_price"]))
        if plan.get("selection") == "momentum" and px < price <= px * 1.03:
            # 모멘텀은 오르는 종목이라 계획가 아래 지정가로는 안 사진다 → 계획가 +3% 이내면 지금 값(+0.3%)으로 바로 산다
            px = round_up_tick(price * 1.003)
        budget = min(float(item.get("budget_krw", 0)), per_stock_room, available)
        if code in held_now:
            # 이미 보유한 종목은 새 계획 예산에서 보유 금액을 뺀 부족분만 산다
            have_krw = held_now[code]["avg"] * held_now[code]["qty"]
            budget = min(budget, float(item.get("budget_krw", 0)) - have_krw)
            if budget < px:
                watch[code] = {**watch.get(code, {}), "state": "enough"}
                plan_attempts[f"{plan_key}:{code}"] = {"date": now().isoformat(timespec="minutes"), "order_no": None, "qty": 0, "enough": True}
                log(f"{name} 이미 {won(have_krw)} 보유 · 새 계획 예산 {won(float(item.get('budget_krw', 0)))} 대비 부족분이 1주 미만이라 추가 매수 없음")
                continue
        qty = int(budget // px)
        plan_budget = float(item.get("budget_krw", 0))
        slot = min(plan_budget, cap / 3) if plan_budget else cap / 3  # 한 종목 기본 몫(한도의 1/3)을 넘는 예산은 기준으로 쓰지 않는다
        if code not in held_now and plan_budget and budget < slot * 0.4:
            # 남은 한도가 계획 예산의 절반도 안 되면 자투리 매수를 하지 않고, 보유 종목이 팔려 한도가 생길 때까지 기다린다
            if prev_state != "no_budget":
                log(f"{name} 매수 보류 · 남은 투자 가능액 {won(available)} (한 종목 몫 {won(slot)}의 40% 미만) · 한도가 생기면 매수")
            watch[code] = {**watch.get(code, {}), "state": "no_budget", "room": round(available)}
            continue
        if qty < 1:
            if prev_state != "no_budget":
                log(f"{name} 매수 보류 · 남은 투자 가능액 {won(available)}, 현재가 {won(price)}")
            watch[code] = {**watch.get(code, {}), "state": "no_budget", "room": round(available)}
            continue
        cost = qty * px
        # 중복 주문 방지: 동시에 돈 다른 실행이 이미 오늘 이 종목 매수 주문을 냈으면 (봇 기록에 없어도) 증권사 기준으로 확인해 건너뛴다
        if broker_bought_today(kis, state, code):
            if state.setdefault("dup_logged", {}).get(code) != now().date().isoformat():
                state["dup_logged"][code] = now().date().isoformat()
                log(f"{name} 오늘 이미 증권사에 매수 주문이 있음 · 중복 매수 방지로 건너뜀 (같은 날 반복 기록 생략)")
            watch[code] = {**watch.get(code, {}), "state": "ordered"}
            continue
        # 실제 주문 가능 현금을 넘는 매수는 하지 않는다 (미수 방지)
        cash_ok = kis_cash(kis)
        if cash_ok is None and plan.get("mode") == "real":
            log(f"{name} 매수 보류 · 주문 가능 현금을 확인하지 못해 실전 매수를 하지 않음 (미수 방지)")
            continue
        if cash_ok is not None and cost > cash_ok:
            qty = int(cash_ok // px)
            if qty < 1:
                log(f"{name} 매수 보류 · 주문 가능 현금 {won(cash_ok)} 부족 (미수 방지)")
                watch[code] = {**watch.get(code, {}), "state": "no_budget", "room": round(cash_ok)}
                continue
            cost = qty * px
        result = safe_buy(kis, plan, code, qty, px, name)
        if result.get("blocked"):
            continue
        ok, msg = result["ok"], result["msg"]
        log(f"**매수 주문 걸기** {name} {qty}주 @ {won(px)} 지정가 (현재가 {won(price)}, 예산 {won(budget)}) → {'접수' if ok else '실패: ' + msg}")
        if not ok:
            notify(f"매수 주문 실패 {name}", msg)
        watch[code]["state"] = "ordered" if ok else "failed"
        if ok:
            state.setdefault("sell_orders", {}).pop(code, None)
            # 기존 보유 종목의 추가 매수에서도 누적 매수수량·금액과 최초 매수일을 보존한다.
            meta = buys.setdefault(code, {"date": now().isoformat(timespec="minutes"), "qty": 0, "krw": 0})
            meta["pending"] = True
            meta["requested_qty"] = int(qty)
            meta["requested_krw"] = float(cost)
            meta["last_order_date"] = now().isoformat(timespec="minutes")
            track_order(state, result, "buy", code, name, qty, px)
            # 매매 일지용: 왜 샀는지(선정 근거 수치), 그때 시장 상태, 시각을 남겨 둔다
            state.setdefault("entry", {})[code] = {
                "at": now().isoformat(timespec="minutes"), "price": px, "style": item.get("style"),
                "why": item.get("why"), "features": item.get("features"), "rules": item.get("rules")}
            plan_attempts[f"{plan_key}:{code}"] = {"date": now().isoformat(timespec="minutes"),
                                                     "order_no": result.get("order_no"), "qty": int(qty)}
            available -= cost

    if plan.get("topup", True) and not eligible_waiting(watch, eligible):
        top_up(plan, state, kis, held_now, available, cap, plan_key)
    write_status(plan, state, kis.holdings(), kis)


def eligible_waiting(watch, eligible):
    """아직 주문이 안 나간 계획 종목이 있으면(가격·시세 문제 등) 잔돈 채우기를 미룬다. 한도 부족 대기는 제외."""
    return any(watch.get(i["code"], {}).get("state") not in ("ordered", "no_budget", "done", "enough", "dropped")
               for i in eligible)


def unfilled_days(state, code, plan):
    """이 계획에서 이 종목 지정가 매수가 한 주도 안 사지고 지나간 날 수"""
    since = str(plan.get("confirmed_at") or "")
    try:
        since = datetime.fromisoformat(since.replace("Z", "+00:00")).astimezone(KST).isoformat(timespec="minutes")
    except ValueError:
        since = ""
    today = now().date().isoformat()
    days = {str(o.get("created", ""))[:10] for o in state.get("orders", {}).values()
            if o.get("side") == "buy" and o.get("code") == code and str(o.get("created", "")) >= since
            and str(o.get("created", ""))[:10] < today and int(o.get("filled_qty", 0) or 0) == 0}
    return len(days)


def top_up(plan, state, kis, held_now, available, cap, plan_key):
    """방법 1 · 잔돈 채우기: 새 계획을 만들기엔 작은 남은 돈을 보유 중인 계획 종목에 1주 단위로 더 산다.
    - 남은 돈이 한도의 1/6(새 계획 기준) 이상이면 새 계획 몫이므로 건드리지 않는다
    - 매수가(최대매수가) 이하이고, 손실이 손절선의 절반보다 얕고, 추적 익절 중이 아닌 종목만
    - 한 종목 합계는 한도의 1/3을 넘지 않는다 · 1주 가격이 싼 종목부터 · 종목당 하루 한 번"""
    sl = float(plan.get("stop_loss_pct", -7))
    if available < 10000 or available >= cap / 3 * 0.5:
        return
    today = now().date().isoformat()
    done = state.setdefault("topups", {})
    peaks = state.get("peaks", {})
    cands = []
    for item in plan.get("stocks", []):
        code = item["code"]
        h = held_now.get(code)
        if not h or code in peaks or code in state.get("half_done", {}) or done.get(code) == today or today_orders(state, code, "buy"):
            continue
        lim = round_down_tick(float(item["max_buy_price"]))
        if h["now"] > lim or h["rate"] <= sl / 2:
            continue
        if h["rate"] < float(plan.get("topup_min_rate", -99)):
            continue  # v137: 잔돈 채우기는 수익 중인 종목에만 (손실 중 추가 매수가 손실을 키움, L27)
        room = cap / 3 - h["avg"] * h["qty"]
        if room >= lim:
            cands.append((lim, code, item.get("name", code), room, h))
    for lim, code, name, room, h in sorted(cands):
        qty = int(min(available, room) // lim)
        if qty < 1:
            continue
        result = safe_buy(kis, plan, code, qty, lim, name)
        if result.get("blocked"):
            done[code] = today
            continue
        ok, msg = result["ok"], result["msg"]
        log(f"**잔돈 채우기** {name} {qty}주 @ {won(lim)} 지정가 (남은 돈 {won(available)}) → {'접수' if ok else '실패: ' + msg}")
        done[code] = today
        if ok:
            track_order(state, result, "buy", code, name, qty, lim, reason="잔돈 채우기")
            meta = state.setdefault("buys", {}).setdefault(code, {"date": now().isoformat(timespec="minutes"), "qty": 0, "krw": 0})
            meta["pending"] = True
            meta["requested_qty"] = int(qty)
            meta["requested_krw"] = float(qty * lim)
            meta["last_order_date"] = now().isoformat(timespec="minutes")
            available -= qty * lim


def loss_guard(plan, state, kis):
    """이 모드 시작 후 실현손익 + 평가손익이 -손실 한도 이하면 새 매수 중지 (한 번 걸리면 앱에서 한도를 바꿀 때까지 유지)"""
    lim = float(plan.get("max_loss_krw") or 0)
    if lim <= 0:
        state.pop("loss_stop", None)
        return False
    if state.get("loss_stop") and float(state["loss_stop"].get("limit", 0)) == lim:
        return True
    held = kis.holdings()
    realized = sum(float(t.get("pnl", 0)) for t in state.get("trades", []) if t.get("side") == "sell")
    unreal = sum((h["now"] - h["avg"]) * h["qty"] for h in held.values())
    total = realized + unreal
    if total > -lim:
        state.pop("loss_stop", None)
        return False
    state["loss_stop"] = {"at": now().isoformat(timespec="minutes"), "limit": lim, "pnl": round(total)}
    log(f"**손실 한도 도달** 실현+평가 {won(total)} (한도 -{won(lim)}) → 새 매수 중지 · 보유 종목 손절·익절 관리는 계속")
    notify("손실 한도 도달 · 새 매수 중지", f"누적 {won(total)} · 보유 종목은 규칙대로 관리합니다")
    return True


_BROKER_BUYS = set()
_BROKER_LOADED = [False]
_CASH = [None]


_BROKER_OK = [False]
_BROKER_AMT = [0.0]


def _load_broker(kis):
    if _BROKER_LOADED[0]:
        return
    _BROKER_LOADED[0] = True
    try:
        for r in kis.daily_fills():
            if str(r.get("sll_buy_dvsn_cd")) == "02" and r.get("cncl_yn") != "Y" and int(_num(r, "ord_qty")) > 0 \
                    and not str(r.get("orgn_odno") or "").strip("0 "):
                _BROKER_BUYS.add(str(r.get("pdno")))
                _BROKER_AMT[0] += max(_num(r, "tot_ccld_amt"), _num(r, "ord_qty") * _num(r, "ord_unpr"))
            elif str(r.get("sll_buy_dvsn_cd")) == "01" and r.get("cncl_yn") != "Y":
                # 오늘 판 금액은 빼고 본다 (팔고 다시 사는 회전 매수를 한도 초과로 막지 않도록)
                _BROKER_AMT[0] -= _num(r, "tot_ccld_amt")
        _BROKER_OK[0] = True
    except Exception as e:
        log(f"당일 주문 조회 실패: {type(e).__name__}: {e}")


def broker_bought_today(kis, state, code):
    """증권사 당일 주문 내역 기준, 이 종목에 오늘 낸 매수 주문(취소 제외)이 있는지.
    실전에서 증권사 내역을 못 읽으면 '있다'로 보고 사지 않는다 (모르면 안 산다)"""
    _load_broker(kis)
    if not _BROKER_OK[0]:
        return getattr(kis, "mode", "") == "real"
    return code in _BROKER_BUYS


def apply_compound(plan, state):
    """수익 누적(복리): 투자 한도 = 시작 원금 + compound_from 이후 실현손익 합계 (주문번호로 중복 제거).
    매 실행 새로 계산하므로 같은 체결이 두 번 기록돼도 한도가 두 번 늘지 않는다. 원금의 50% 아래로는 줄이지 않는다"""
    c = plan.get("compound")
    if not c:
        return
    base, since = float(c.get("base", 2000000)), str(c.get("from", ""))
    seen, pnl = set(), 0.0
    for t in state.get("trades", []):
        key = t.get("order_no") or (t.get("name"), t.get("date"), t.get("qty"))
        if t.get("side") == "sell" and str(t.get("date", "")) >= since and key not in seen:
            seen.add(key)
            pnl += float(t.get("pnl") or 0)
    plan["max_total_krw"] = int(max(base * 0.5, base + pnl))


RISK_WORDS = ("압수수색", "수사", "검찰", "기소", "구속", "횡령", "배임", "부당이득", "불공정거래", "주가조작", "시세조종",
              "미공개", "상장폐지", "상폐", "관리종목", "거래정지", "매매정지", "불성실공시", "감사의견", "의견거절", "한정의견",
              "반대매매", "주식담보", "유상증자", "감자", "투자경고", "투자위험", "투자주의", "소송", "분식", "제재", "영업정지",
              "특허 침해", "특허침해", "사임", "퇴사", "대표이사 변경", "최대주주 변경", "경영권 분쟁", "CB 발행", "전환사채")


def risk_news(kis, code, today_only=False, n=20):
    """종목 뉴스 제목에서 악재 단어 찾기 (실전 키 조회 전용). 찾으면 (제목, 날짜) 아니면 None. 조회 실패도 None"""
    try:
        r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/news-title", timeout=15,
                         headers=kis._h("FHKST01011800"),
                         params={"FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": code,
                                 "FID_TITL_CNTT": "", "FID_INPUT_DATE_1": "", "FID_INPUT_HOUR_1": "",
                                 "FID_RANK_SORT_CLS_CODE": "", "FID_INPUT_SRNO": ""})
        j = r.json()
        rows = (j.get("output") or j.get("output1") or [])[:n]
    except Exception as e:
        print(code, "뉴스 조회 실패", e)
        return None
    today = now().strftime("%Y%m%d")
    for x in rows:
        t = (x.get("hts_pbnt_titl_cntt") or "").strip()
        d = str(x.get("data_dt", ""))
        if today_only and d != today:
            continue
        if any(w in t for w in RISK_WORDS) and not any(w in t for w in ("무혐의", "해소", "해제", "철회", "기각")):
            return t, d
    return None


def latest_news(kis, code, n=5):
    """종목 뉴스·공시 제목 중 오늘 것 가장 최근 1건 (없으면 None)"""
    try:
        r = kis.get_read(f"{kis.base}/uapi/domestic-stock/v1/quotations/news-title", timeout=15,
                         headers=kis._h("FHKST01011800"),
                         params={"FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": code,
                                 "FID_TITL_CNTT": "", "FID_INPUT_DATE_1": "", "FID_INPUT_HOUR_1": "",
                                 "FID_RANK_SORT_CLS_CODE": "", "FID_INPUT_SRNO": ""})
        rows = (r.json().get("output") or [])[:n]
    except Exception:
        return None
    today = now().strftime("%Y%m%d")
    for x in rows:
        if str(x.get("data_dt", "")) == today:
            return (x.get("hts_pbnt_titl_cntt") or "").strip()[:60] or None
    return None


def holding_watch(kis, plan, state, held):
    """v142 (쓰론 같은 '보유 종목 비서' 기능): 보유 종목이 크게 움직이면 휴대폰 알림, 오늘 소식·관련주 흐름을 화면용 메모로.
    알림 기준(산 값 대비): +3%·+5%·+8% / -2%·-3.5% — 기준마다 하루 한 번"""
    if not plan.get("holding_alerts", True) or not held:
        return
    today = now().date().isoformat()
    ma = state.get("move_alert") or {}
    if ma.get("date") != today:
        ma = {"date": today, "sent": {}}
    why = state.get("why") or {}
    for code, h in held.items():
        sent = ma["sent"].setdefault(code, [])
        w = why.get(code) or {}
        if w.get("date") != today or now().minute % 15 == 0:  # 소식·관련주는 15분마다 새로
            pa = peer_avg_now(kis, state, code)
            w = {"date": today, "news": latest_news(kis, code), "peer": round(pa, 1) if pa is not None else None,
                 "at": now().strftime("%H:%M")}
            why[code] = w
        for lv in (8, 5, 3, -2, -3.5):
            hit = h["rate"] >= lv if lv > 0 else h["rate"] <= lv
            if hit and lv not in sent and plan.get("holding_alerts_push"):  # v143: 알림은 끄고(존박), 정보는 매매 판단에 씀
                sent.append(lv)
                bits = [f"산 값 대비 {h['rate']:+.1f}%"]
                if w.get("peer") is not None:
                    bits.append(f"관련주 평균 {w['peer']:+.1f}%")
                if w.get("news"):
                    bits.append(f"오늘 소식: {w['news']}")
                notify(f"{h['name']} {'오름' if lv > 0 else '내림'} {lv:+g}%", " · ".join(bits))
                break
    state["move_alert"], state["why"] = ma, {c: v for c, v in why.items() if c in held}


def peer_avg_now(kis, state, code):
    """산 종목의 관련주(살 때 기록) 오늘 평균 등락률. 관련주가 2개 미만이거나 못 구하면 None"""
    feats = ((state.get("entry") or {}).get(code) or {}).get("features") or {}
    peers = feats.get("peers") or []
    if len(peers) < 2:
        return None
    import market
    rs = []
    for p in peers[:5]:
        try:
            q = market.quote(kis, p)
            if q and q.get("rate") is not None:
                rs.append(q["rate"])
        except Exception:
            pass
        time.sleep(0.1)
    return round(sum(rs) / len(rs), 1) if len(rs) >= 2 else None


def weekend_hedge_exit(plan, state, kis):
    """금요일 15:10 이후: 인버스(하락장 대응)는 주말을 넘기지 않는다 (월요일 반등 갭 위험)"""
    if not plan.get("weekend_hedge_exit", True) or now().weekday() != 4 or not ("15:10" <= now().strftime("%H:%M") <= "15:20"):
        return
    inv = (plan.get("inverse") or {}).get("code") or "114800"
    h = kis.holdings().get(inv)
    if not h or today_orders(state, inv, "sell"):
        return
    q = int(h.get("sellable", h["qty"]) or 0)
    if q <= 0:
        return
    why = f"주말 전 인버스 정리 {h['rate']:+.1f}%"
    result = kis.order("sell", inv, q)
    log(f"**매도** {h['name']} {q}주 시장가 ({why}) → {'접수' if result['ok'] else '실패: ' + result['msg']}")
    if result["ok"]:
        track_order(state, result, "sell", inv, h["name"], q, None, reason="청산 " + why, unit_cost=h["avg"], rate=h["rate"])


def news_exit(plan, state, kis):
    """보유 종목에 오늘 악재 뉴스(수사·압수수색·횡령·거래정지 등)가 뜨면 손절선과 상관없이 바로 시장가로 판다"""
    if not plan.get("news_exit", True) or not (now().weekday() < 5 and "09:00" <= now().strftime("%H:%M") <= "15:20"):
        return
    try:
        nk = KIS("real", plan.get("accounts")) if getattr(kis, "mode", "") != "real" else kis
    except Exception:
        return
    seen = state.setdefault("news_exit", {})
    for code, h in kis.holdings().items():
        if today_orders(state, code, "sell") or seen.get(code) == now().date().isoformat():
            continue
        hit = risk_news(nk, code, today_only=True)
        if not hit:
            continue
        q = int(h.get("sellable", h["qty"]) or 0)
        if q <= 0:
            continue
        why = f"악재 뉴스 즉시 매도 {h['rate']:+.1f}% · {hit[0][:40]}"
        result = kis.order("sell", code, q)
        log(f"**매도** {h['name']} {q}주 시장가 ({why}) → {'접수' if result['ok'] else '실패: ' + result['msg']}")
        notify(f"악재 뉴스 매도 {h['name']}", hit[0][:80])
        seen[code] = now().date().isoformat()
        if result["ok"]:
            track_order(state, result, "sell", code, h["name"], q, None, reason=why, unit_cost=h["avg"], rate=h["rate"])


def safe_buy(kis, plan, code, qty, px, name="", manual=False):
    """모든 매수의 마지막 관문 (실전 중복·초과 매수 방지).
    1) 실전: 증권사 당일 주문 내역을 못 읽으면 사지 않는다
    2) 같은 종목에 오늘 이미 매수 주문이 있으면 사지 않는다 (직접 추가 매수는 예외)
    3) 오늘 증권사에 낸 매수 총액 + 이번 주문이 투자 한도를 넘으면 사지 않는다
    4) 미수 없이 살 수 있는 현금을 넘으면 사지 않는다 (실전에서 현금을 못 읽으면 사지 않는다)"""
    real = plan.get("mode") == "real"
    cost = qty * float(px or 0)
    cap = float(plan.get("max_total_krw") or 0)
    _load_broker(kis)
    why = None
    if real and not _BROKER_OK[0]:
        why = "증권사 주문 내역 확인 실패"
    elif not manual and code in _BROKER_BUYS:
        why = "오늘 이미 같은 종목 매수 주문 있음"
    elif cap and _BROKER_AMT[0] + cost > cap * 1.02:
        why = f"오늘 순매수(산 금액-판 금액) {won(_BROKER_AMT[0] + cost)}가 한도 {won(cap)} 초과"
    else:
        cash = kis_cash(kis)
        if cash is None and real:
            why = "주문 가능 현금 확인 실패"
        elif cash is not None and cost > cash:
            why = f"주문 가능 현금 {won(cash)} 부족"
    if why:
        log(f"**매수 차단** {name or code} {qty}주 · {why}")
        if real:
            notify(f"매수 차단 {name or code}", why)
        return {"ok": False, "msg": "매수 차단: " + why, "blocked": True}
    result = kis.order("buy", code, qty, px)
    if result.get("ok"):
        _BROKER_BUYS.add(code)
        _BROKER_AMT[0] += cost
        if _CASH[0] is not None:
            _CASH[0] -= cost
    return result


def kis_cash(kis):
    """주문 가능 현금 (한 실행에서 한 번 조회하고, 낸 주문만큼 차감)"""
    if _CASH[0] is None:
        try:
            _CASH[0] = float(kis.orderable_cash())
        except Exception:
            return None
    return _CASH[0]


def by_tier(plan, state, actual_trades):
    """종목 선택 방식별 성적 (주도주·눌림목·조정 초입·공격). 매도 기록에 산 당시 방식을 붙여 둔다"""
    so = state.setdefault("style_of", {})
    for s in plan.get("stocks", []):
        lab = str(s.get("why", "")).split(" · ")[0].strip()
        if lab:
            so[s["code"]] = lab
    out = {}
    for t in actual_trades:
        if "style" not in t:
            t["style"] = so.get(t.get("code"), "기타")
        o = out.setdefault(t["style"], {"trades": 0, "wins": 0, "pnl": 0})
        o["trades"] += 1
        o["wins"] += 1 if float(t.get("pnl", 0)) > 0 else 0
        o["pnl"] += round(float(t.get("pnl", 0)))
    for o in out.values():
        o["win_rate"] = round(o["wins"] / o["trades"] * 100) if o["trades"] else None
    return out


def auto_pilot(plan, state, kis, cap):
    """자동 운용: 추천 계획을 자동으로 컨펌하고, 놀고 있는 돈이 있으면 하루 한 번 새 추천을 요청한다.
    모의는 기본 켜짐, 실전은 앱에서 '자동 운용'을 켠 경우만."""
    if not plan.get("auto_confirm", plan.get("mode", "demo") == "demo") or plan.get("paused") or exit_day(plan) \
            or state.get("loss_stop"):
        return
    today = now().date().isoformat()
    held = kis.holdings()
    pr = plan.get("proposal")
    if pr and pr.get("stocks"):
        # 보유 중인 종목만 남기고, 아직 못 산 예전 계획 종목은 정리한 뒤 새 추천으로 교체
        keep = [s for s in plan.get("stocks", []) if s["code"] in held]
        dropped = [s.get("name", s["code"]) for s in plan.get("stocks", []) if s["code"] not in held]
        have = {s["code"] for s in keep}
        new = [s for s in pr["stocks"] if s["code"] not in have]
        plan["stocks"] = keep + new
        plan["replacement"] = {"pending": False, "sell_codes": [], "mode": "keep"}
        plan["confirmed_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        plan["proposal"] = None
        save(PLAN, plan)
        names = ", ".join(s["name"] for s in new) or "추가 종목 없음"
        log(f"**자동 컨펌** {names}" + (f" · 못 산 예전 계획 정리: {', '.join(dropped)}" if dropped else ""))
        notify("자동 컨펌 · 매수 시작", names)
        return
    invested = sum(h["avg"] * h["qty"] for h in held.values())
    pk = str(plan.get("confirmed_at") or plan.get("created") or "legacy")
    tried = state.get("plan_buy_attempts", {})
    # 아직 한 번도 안 산 계획 종목만 '대기'로 본다 (이미 사고 판 종목은 대기가 아님)
    waiting = [s for s in plan.get("stocks", []) if s["code"] not in held and f"{pk}:{s['code']}" not in tried]
    if plan.get("selection") == "momentum":
        # v124 버그 수정: 예전 날 고른 종목은 어차피 사지 않으므로(v113) '대기'로 세지 않는다
        #   (12/16 하루 종일 12/14 계획 종목이 '대기'로 남아 새 추천 요청이 막혀 매수 0건)
        waiting = [s for s in waiting if not (str((s.get("features") or {}).get("picked_at") or "")[:10]
                                              and str((s.get("features") or {}).get("picked_at"))[:10] < today)]
        try:
            conf = datetime.fromisoformat(str(plan.get("confirmed_at") or "").replace("Z", "+00:00")).astimezone(KST).date().isoformat()
        except Exception:
            conf = today
        if conf < today:
            waiting = []  # 예전 날 확정된 계획(인버스 등)도 오늘의 '대기'로 보지 않는다
        # 모멘텀: 움직이는 종목은 그때그때 나오므로 하루 한 번이 아니라 30분마다 다시 찾는다
        last = str(state.get("auto_plan_at", ""))
        due = not last or (now() - datetime.fromisoformat(last)).total_seconds() >= (600 if now().strftime("%H:%M") < "09:35" else 1800)  # v115: 장 초반엔 10분마다 (테마 조기 진입)
    else:
        due = state.get("auto_plan_day") != today
    full = len(held) >= int(plan.get("max_positions", 99))  # v114: 보유 종목 수가 가득이면 새 계획 요청 안 함 (팔릴 때까지 대기)
    if cap - invested >= cap * float(plan.get("auto_idle_ratio", 0.15)) and not waiting and due and not full \
            and now().strftime("%H:%M") < "14:30" and not state.get("need_plan"):
        state["auto_plan_day"] = today
        state["auto_plan_at"] = now().isoformat(timespec="minutes")
        state["need_plan"] = {"since": now().isoformat(timespec="minutes"), "sold": [], "note": "자동 운용 · 놀고 있는 돈"}
        log(f"자동 운용 · 투자 가능액 {won(cap - invested)} → 새 추천 요청")


def weekly_summary(plan, state, kis):
    """매주 금요일 15:00 이후 한 번: 이번 주 실현손익·매매 수·현재 평가손익을 알림으로 보낸다"""
    n = now()
    if n.weekday() != 4 or n.strftime("%H:%M") < "15:00":
        return
    wk = n.strftime("%G-W%V")
    if state.get("weekly_sent") == wk:
        return
    state["weekly_sent"] = wk
    monday = (n.date() - timedelta(days=n.weekday())).isoformat()
    sells = [t for t in state.get("trades", []) if t.get("side") == "sell" and str(t.get("date", ""))[:10] >= monday]
    realized = sum(float(t.get("pnl", 0)) for t in sells)
    wins = sum(1 for t in sells if float(t.get("pnl", 0)) > 0)
    held = kis.holdings()
    cost = sum(h["avg"] * h["qty"] for h in held.values())
    unreal = sum((h["now"] - h["avg"]) * h["qty"] for h in held.values())
    mode = "실전" if plan.get("mode") == "real" else "모의"
    body = (f"실현 {won(realized)} ({len(sells)}건, 수익 {wins}건) · 보유 {len(held)}종목 평가 {won(unreal)}"
            + (f" ({unreal / cost * 100:+.1f}%)" if cost else ""))
    log(f"주간 요약({mode}) · {body}")
    notify(f"이번 주 자동 운용 ({mode})", body)


def trim_sells(plan, state, kis):
    """앱·존박 요청으로 정한 수량만 시장가 매도 (예: 미수 정리). plan.trim_sells = [{id, code, name, qty}]"""
    done = state.setdefault("trim_done", {})
    reqs = [r for r in plan.get("trim_sells", []) if r.get("id") and r["id"] not in done]
    if not reqs:
        return
    held = kis.holdings()
    for r in reqs:
        code, name = r["code"], r.get("name", r["code"])
        h = held.get(code)
        qty = min(int(r.get("qty", 0)), int((h or {}).get("sellable", (h or {}).get("qty", 0)) or 0))
        if not h or qty < 1:
            done[r["id"]] = "보유 없음"
            log(f"{name} 정리 매도 요청 · 매도 가능 수량이 없어 생략")
            continue
        for _, o in today_orders(state, code, "sell"):  # 익절 예약 등 걸린 매도 주문은 먼저 취소
            ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
            if ok:
                o["status"] = "canceled"
        result = kis.order("sell", code, qty)
        ok = result["ok"]
        log(f"**정리 매도** {name} {qty}주 시장가 ({r.get('why', '요청')}) → {'접수' if ok else '실패: ' + result['msg']}")
        if ok:
            done[r["id"]] = "접수"
            track_order(state, result, "sell", code, name, qty, None, reason=r.get("why", "정리 매도"),
                        unit_cost=h["avg"], rate=h["rate"])
            notify(f"정리 매도 {name}", f"{qty}주 시장가 · {r.get('why', '')}")


def manual_buys(plan, state, kis, cap):
    """앱의 '추가 매수' 버튼으로 존박이 직접 요청한 주문 (봇이 관리하는 보유 종목만, 투자한도 안에서)"""
    done = state.setdefault("manual_done", {})
    reqs = [r for r in plan.get("manual_buys", []) if r.get("id") and r["id"] not in done]
    if not reqs:
        return
    held = kis.holdings()
    for r in reqs:
        code, qty, name = r["code"], int(r.get("qty", 0)), r.get("name", r["code"])
        if exit_day(plan):
            done[r["id"]] = "청산일이라 취소"
            log(f"{name} 추가 매수 요청 취소 · 청산일({plan['exit_by']})에는 새로 사지 않음")
            continue
        if code not in held or qty < 1:
            done[r["id"]] = "보유 종목 아님"
            log(f"{name} 추가 매수 요청 취소 · 봇이 관리하는 보유 종목이 아님")
            continue
        try:
            px = round_up_tick(kis.price(code))
        except Exception as e:
            log(f"{name} 추가 매수 시세 조회 실패 · 다음 실행에 재시도: {e}")
            continue
        invested = sum(h["avg"] * h["qty"] for h in held.values())
        pending = sum(max(0, int(o.get("remaining_qty", 0) or 0)) * float(o.get("limit_price", 0) or 0)
                      for _, o in today_orders(state, side="buy"))
        room = cap - invested - pending
        if qty * px > room:
            done[r["id"]] = "한도 부족"
            log(f"{name} 추가 매수 {qty}주 × {won(px)} = {won(qty * px)} · 남은 한도 {won(room)}보다 커서 취소")
            notify(f"추가 매수 취소 {name}", f"남은 한도 {won(room)} 부족")
            continue
        result = safe_buy(kis, plan, code, qty, px, name, manual=True)
        if result.get("blocked"):
            continue
        ok = result["ok"]
        log(f"**추가 매수** {name} {qty}주 @ {won(px)} 지정가 (앱에서 직접 요청) → {'접수' if ok else '실패: ' + result['msg']}")
        done[r["id"]] = "접수" if ok else "실패"
        if ok:
            track_order(state, result, "buy", code, name, qty, px, reason="직접 추가 매수")
            notify(f"추가 매수 접수 {name}", f"{qty}주 @ {won(px)}")


def exit_day(plan):
    d = str(plan.get("exit_by") or "")
    return bool(d) and now().date().isoformat() >= d


def exit_due(plan):
    d = str(plan.get("exit_by") or "")
    if not d:
        return False
    today = now().date().isoformat()
    return today > d or (today == d and now().strftime("%H:%M") >= str(plan.get("exit_time", "14:30")))


def liquidate(plan, state, kis):
    """청산: 미체결 매수 취소 → 익절 예약 등 매도 주문 취소 → 보유 전량 시장가 매도 (종목당 하루 한 번)"""
    today = now().date().isoformat()
    done = state.setdefault("exit_sells", {})
    for code, o in [(o.get("code"), o) for _, o in today_orders(state, side="buy")]:
        ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
        if ok:
            o["status"] = "canceled"
        log(f"청산 · {o.get('name', code)} 미체결 매수 취소 → {'완료' if ok else '실패: ' + msg}")
    held = kis.holdings()
    for code, h in held.items():
        if done.get(code) == today:
            continue
        for _, o in today_orders(state, code, "sell"):
            if str(o.get("reason", "")).startswith("청산"):
                continue
            ok, msg = kis.cancel(o.get("order_no"), o.get("branch"))
            if ok:
                o["status"] = "canceled"
        time.sleep(0.5)
        qty = int(h["qty"])
        if qty <= 0:
            continue
        result = kis.order("sell", code, qty)
        ok = result["ok"]
        log(f"**청산 매도** {h['name']} {qty}주 시장가 ({plan['exit_by']} 출금 일정) → {'접수' if ok else '실패: ' + result['msg']}")
        if ok:
            done[code] = today
            track_order(state, result, "sell", code, h["name"], qty, None, reason="청산 (출금 일정)",
                        unit_cost=h["avg"], rate=h["rate"])
            notify(f"청산 매도 {h['name']}", f"{qty}주 시장가 · 수익률 {h['rate']:+.2f}%")
    if held and all(done.get(c) == today for c in held):
        if state.get("exit_notified") != today:
            state["exit_notified"] = today
            notify("청산 주문 완료", "봇이 산 종목을 모두 매도 주문했습니다 · 2영업일 뒤 출금 가능")


def own_holdings(raw, state):
    """실전 계좌에는 존박이 직접 산 종목이 있을 수 있으므로 봇이 산 종목만 관리한다"""
    mine = set(state.get("buys", {})) | {o.get("code") for o in state.get("orders", {}).values()
                                          if o.get("side") == "buy" and int(o.get("filled_qty", 0) or 0) > 0}
    return {c: h for c, h in raw.items() if c in mine}


def recover_missing(state, held):
    """기록 저장이 실패해 매수 기록이 빠진 보유 종목을 찾아 복구 (매수일은 처음 발견한 날로)"""
    buys = state.setdefault("buys", {})
    orders = state.setdefault("orders", {})
    for code, h in held.items():
        if code in buys:
            continue
        stamp = now().isoformat(timespec="minutes")
        buys[code] = {"date": stamp, "qty": h["qty"], "krw": round(h["avg"] * h["qty"]), "inferred": True}
        orders[f"{now():%Y%m%d}:recovered-{code}"] = {
            "order_no": f"recovered-{code}", "branch": "", "side": "buy", "code": code, "name": h["name"],
            "ordered_qty": h["qty"], "limit_price": h["avg"], "filled_qty": h["qty"],
            "filled_amount": round(h["avg"] * h["qty"]), "remaining_qty": 0, "created": stamp,
            "reason": "기록 복구 (체결 기록이 저장되지 않았던 매수)", "status": "filled", "last_seen": stamp}
        log(f"{h['name']} 보유 중인데 매수 기록이 없어 복구 · {h['qty']}주 평균 {won(h['avg'])} · 14일 계산은 오늘부터")


def write_status(plan, state, held, kis):
    """계좌 전체 보유 현황과 실제 계좌 잔액을 휴대폰 화면용으로 저장"""
    recover_missing(state, held)
    buys = state.get("buys", {})
    pos, cost, value = [], 0.0, 0.0
    for code, h in held.items():
        meta = buys.get(code, {})
        d = meta.get("date")
        days = (now().date() - datetime.fromisoformat(d).date()).days if d else None
        buy_amount = h["avg"] * h["qty"]
        eval_amount = h["now"] * h["qty"]
        pos.append({"code": code, "name": h["name"], "qty": h["qty"], "avg": h["avg"], "now": h["now"],
                    "rate": h["rate"], "days": days, "cost": round(buy_amount), "value": round(eval_amount),
                    "pnl": round(eval_amount - buy_amount), "tracked": bool(d),
                    "buy_date": str(d)[:10] if d else None, "why": (state.get("why") or {}).get(code)})
        cost += buy_amount
        value += eval_amount
    trades = state.get("trades", [])
    year = str(now().year)
    actual_trades = [t for t in trades if t.get("side") == "sell" and not t.get("estimated", False)]
    wins = sum(1 for t in actual_trades if t.get("pnl", 0) > 0)
    account = getattr(kis, "account_summary", {})
    cash = float(account.get("cash", 0))  # 증권사 주문가능 현금
    cap = float(plan.get("max_total_krw", 2000000))
    held_codes = set(held.keys())
    today = now().date().isoformat()
    # 미체결 매수 주문에 묶인 돈: 오늘 낸 주문(재주문 포함)의 요청 금액
    reserved = sum(max(0, int(o.get("remaining_qty", 0) or 0)) * float(o.get("limit_price", 0) or 0)
                   for _, o in today_orders(state, side="buy"))
    remaining = max(0, cap - cost - reserved)
    realized = sum(t.get("pnl", 0) for t in actual_trades)
    save(STATUS, {
        "updated": now().isoformat(timespec="minutes"), "mode": plan.get("mode", "demo"),
        "manual_done": state.get("manual_done", {}),
        "api": {"ok": True, "message": "계좌 잔고 조회 정상", "checked": now().isoformat(timespec="seconds"),
                "mode": plan.get("mode", "demo")},
        "positions": pos,
        "total": {"cost": round(cost), "value": round(value), "pnl": round(value - cost),
                  "rate": round((value / cost - 1) * 100, 2) if cost else 0,
                  "cash": round(cash), "assets": round(float(account.get("account_value") or (value + cash))),
                  "limit": round(cap), "invested": round(cost), "reserved": round(reserved),
                  "remaining": round(remaining)},
        # 매매 내역 (최근 매도 20건): 매수일·매도일·보유일·손익
        "history": [{"code": t.get("code"), "name": t.get("name"),
                     "sell_date": str(t.get("date", ""))[:10],
                     "buy_date": ((datetime.fromisoformat(t["date"]) - timedelta(days=int(t["days"]))).date().isoformat()
                                  if t.get("days") is not None and t.get("date") else None),
                     "days": t.get("days"), "qty": t.get("qty"), "price": t.get("price"),
                     "pnl": t.get("pnl", 0), "reason": t.get("reason")}
                    for t in reversed(actual_trades[-20:])],
        # 매수 대기 종목 감시 상태 (현재가·마지막 확인 시각·상태)
        "watch": {c: w for c, w in state.get("watch", {}).items()
                  if c in {st["code"] for st in plan.get("stocks", [])}},
        "trail": {"mode": plan.get("tp_mode", "limit"), "pct": float(plan.get("trail_pct", 2)),
                  "peaks": {c: v for c, v in state.get("peaks", {}).items() if c in held}},
        "record": {"by_tier": by_tier(plan, state, actual_trades), "trades": len(actual_trades), "wins": wins,
                   "win_rate": round(wins / len(actual_trades) * 100, 1) if actual_trades else None,
                   "realized_year": sum(t.get("pnl", 0) for t in actual_trades if str(t.get("date", "")).startswith(year)),
                   "realized_total": round(realized), "estimated_legacy_count": sum(1 for t in trades if t.get("estimated"))},
        # 주문 접수와 실제 체결을 구분해 화면에 전달한다. 체결가는 누적 체결금액/수량 기준.
        "orders": sorted([
            {"order_no": str(o.get("order_no", "")), "side": o.get("side"),
             "code": o.get("code"), "name": o.get("name"),
             "ordered_qty": int(o.get("ordered_qty", 0) or 0),
             "filled_qty": int(o.get("filled_qty", 0) or 0),
             "filled_amount": round(float(o.get("filled_amount", 0) or 0)),
             "avg_fill_price": round(float(o.get("filled_amount", 0) or 0) / int(o.get("filled_qty", 0)), 2) if int(o.get("filled_qty", 0) or 0) else 0,
             "remaining_qty": int(o.get("remaining_qty", o.get("ordered_qty", 0)) or 0),
             "status": o.get("status", "accepted"), "reason": o.get("reason"),
             "balance_qty": int(held.get(o.get("code"), {}).get("qty", 0)),
             "balance_avg": float(held.get(o.get("code"), {}).get("avg", 0)),
             "limit_price": float(o.get("limit_price", 0) or 0),
             "created": o.get("created"), "last_seen": o.get("last_seen")}
            for o in state.get("orders", {}).values()
        ], key=lambda x: str(x.get("created") or ""), reverse=True)[:100],
    })


def main():
    plan = load(PLAN, {})
    if plan.get("paused"):
        print("일시정지 상태 — 종료")
        return
    state = load(STATE, {})
    try:  # 봇 버전이 예전으로 돌아갔는지 감시 (앱의 오래된 화면이 예전 봇을 설치하는 경우)
        ver = int(open("version.txt").read().strip())
        top = int(state.get("max_version", 0))
        if ver < top:
            if state.get("downgrade_alert") != f"{ver}<{top}":
                state["downgrade_alert"] = f"{ver}<{top}"
                log(f"**경고** 봇이 예전 버전(v{ver})으로 바뀌었습니다 · 최신 v{top} · 앱을 새로고침해 주세요")
                notify("봇 버전 경고", f"v{ver}로 되돌아감 (최신 v{top}) · 앱 새로고침 필요")
        else:
            state["max_version"] = ver
            state.pop("downgrade_alert", None)
    except Exception:
        pass
    apply_compound(plan, state)
    mode = plan.get("mode", "demo")
    if state and state.get("mode", "demo") != mode:
        # 모의 ↔ 실전 전환: 이전 기록은 보관하고 새로 시작 (기록이 섞이지 않게)
        old = state.get("mode", "demo")
        arch = load(ARCHIVE, {})
        arch[f"{old}_{now():%Y%m%d_%H%M}"] = state
        save(ARCHIVE, arch)
        log(f"{'실전' if mode == 'real' else '모의'} 전환 · 이전 {'실전' if old == 'real' else '모의'} 기록은 보관하고 새로 시작")
        state = {}
        # 이전 모드의 매수 계획으로 실제 돈이 나가지 않도록 계획 종목을 비운다 → 새 계획을 컨펌해야 매수 시작
        if plan.get("stocks"):
            log("전환 전 매수 계획(" + ", ".join(s.get("name", s["code"]) for s in plan["stocks"]) + ")은 비움 · 새 계획 컨펌 후 매수")
        plan["stocks"] = []
        plan.pop("proposal", None)
        if mode == "real" and plan.get("real_start"):
            # 실전 시작용으로 미리 정해 둔 설정 적용 (한도·손실 한도·청산일 등), 한 번만
            rs = plan.pop("real_start")
            plan.update(rs)
            log("실전 시작 설정 적용 · " + ", ".join(f"{k}={v}" for k, v in rs.items()))
        if str(plan.get("exit_by") or "") < now().date().isoformat():  # 지난 청산일만 해제 (앞으로의 청산일은 유지)
            plan.pop("exit_by", None)
            plan.pop("exit_time", None)
        plan["replacement"] = {"pending": False, "sell_codes": [], "mode": "keep"}
        save(PLAN, plan)
    state["mode"] = mode
    try:
        kis = KIS(mode, plan.get("accounts"))
        if mode == "real" and not plan.get("manage_all_real"):
            raw_holdings = kis.holdings
            kis.holdings = lambda: own_holdings(raw_holdings(), state)
        if not market_open() and "--force" not in sys.argv:
            if "--check" in sys.argv:
                # 기존 코드의 중복 잔고 조회를 제거: 한 번 조회한 결과를 그대로 사용
                held = kis.holdings()
                if now().strftime("%H:%M") >= "15:20" or now().weekday() >= 5:
                    try:
                        if recover_missing_sells(kis, state):  # v130: 장 마감 뒤 점검 때도 누락 매도 복구
                            save(STATE, state)
                    except Exception as e:
                        log(f"누락 매도 복구 확인 실패: {type(e).__name__}: {e}")
                write_status(plan, state, held, kis)
                log(f"API 연결 정상 ({'실전' if mode == 'real' else '모의'}) · 잔고 {len(held)}종목 확인 · 장외 주문 없음")
                notify("자동매매 API 연결 정상", f"{'실전' if mode == 'real' else '모의'} 계좌 잔고 조회 성공 · 보유 {len(held)}종목")
            else:
                print("국내 정규장 시간이 아님 — 종료")
            return
        run(plan, state, kis)
        if "--watch" in sys.argv:
            state = watch(plan, state, kis, mode)
    except Exception as e:
        detail = f"{type(e).__name__}: {e}"
        log(f"API/매매 오류: {detail}")
        write_api_health(False, detail, mode)
        notify("자동매매 API 오류", detail[:350] + " · 앱의 최근 기록 확인")
    save(STATE, state)


def rebreak_check(state, kis):
    """재돌파 감시: 장중 밀림으로 뺐던 종목이 오늘 고가를 다시 넘으면(힘이 다시 붙음) 바로 새 계획을 만들게 한다"""
    rb = state.get("rebreak") or {}
    today = now().date().isoformat()
    if not rb or now().strftime("%H:%M") >= "14:20":
        return
    hits = []
    for code, v in list(rb.items()):
        if str(v.get("at", ""))[:10] != today:
            rb.pop(code, None)
            continue
        p = kis.price(code)
        if p and p >= float(v["high"]) * 0.998:
            hits.append(code)
            log(f"재돌파 감지 · {v['name']} 오늘 고가 {won(v['high'])} 다시 돌파 ({won(p)}) → 바로 다시 평가")
            rb.pop(code, None)
            # v111: 한 종목은 하루 한 번만 재돌파로 다시 평가 (다시 탈락하면 감시 목록에 또 들어가 반복되던 문제)
            state.setdefault("rebreak_done", {})[code] = today
    state["rebreak_done"] = {c: d for c, d in (state.get("rebreak_done") or {}).items() if d == today}
    if hits:
        need = state.setdefault("need_plan", {"since": now().isoformat(timespec="minutes"), "sold": []})
        if isinstance(need, dict):
            need.setdefault("reclaimed", []).extend(hits)
            need["note"] = "고가 재돌파 감지로"
    state["rebreak"] = rb


def watch(plan, state, kis, mode):
    """신속 감시: 한 번 실행으로 끝내지 않고 약 1분마다 다시 확인한다 (익절·손절·수익 지키기·악재 뉴스·새 매수).
    팔려서 새 종목이 필요하면 그 자리에서 종목을 다시 골라 바로 산다. 기본 6분 30초 동안."""
    import subprocess
    secs = int(sys.argv[sys.argv.index("--watch") + 1]) if len(sys.argv) > sys.argv.index("--watch") + 1 else 390
    end = time.time() + secs
    fails = 0
    while time.time() + 60 < end and market_open():
        time.sleep(55)
        save(STATE, state)
        try:
            rebreak_check(state, kis)
        except Exception as e:
            print("재돌파 확인 실패", e)
        if state.get("need_plan") and now().strftime("%H:%M") < "14:30":
            save(STATE, state)  # v111: 재돌파 감지 결과를 저장한 뒤 플래너 실행 (안 하면 플래너가 재돌파를 모르고 또 탈락시킴)
            subprocess.run([sys.executable, "planner.py", "--auto"], timeout=240)
        plan = load(PLAN, {})
        state = load(STATE, {})
        if plan.get("mode", "demo") != mode:
            return state
        _BROKER_LOADED[0], _BROKER_OK[0], _BROKER_AMT[0], _CASH[0] = False, False, 0.0, None
        _BROKER_BUYS.clear()
        try:
            run(plan, state, kis)
            fails = 0
        except Exception as e:
            # 증권사 서버 일시 끊김 등은 다음 1분에 다시 시도 (3번 연속 실패할 때만 멈춤)
            fails += 1
            print("신속 감시 일시 오류", fails, type(e).__name__, e)
            if fails >= 3:
                log(f"신속 감시 중단 (3회 연속 오류): {type(e).__name__}: {e}")
                break
    save(STATE, state)
    return state


if __name__ == "__main__":
    main()
