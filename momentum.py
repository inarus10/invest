import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import requests
from dateutil.relativedelta import relativedelta

KIWOOM_HOST = "https://api.kiwoom.com"


def _to_float(val: Any, default: float = 0.0) -> float:
    s = str(val if val is not None else "").replace(",", "").strip()
    if not s or s.lower() == "nan":
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _parse_date(val: Any) -> Optional[date]:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val or "").strip()
    if not s:
        return None
    try:
        if "-" in s:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        return datetime.strptime(s[:8], "%Y%m%d").date()
    except ValueError:
        return None


def get_daily_price(token: str, code: str, today_str: str) -> List[Dict[str, Any]]:
    """
    키움 API(/api/dostk/mrkcond, ka10086)를 호출하여
    최대 300영업일의 일별 종가를 수집합니다.
    """
    all_data: List[Dict[str, Any]] = []
    next_key = ""
    headers = {
        "Authorization": f"Bearer {token}",
        "api-id": "ka10086",
        "cont-yn": "Y",
        "next-key": next_key,
        "Content-Type": "application/json;charset=UTF-8",
    }

    url = f"{KIWOOM_HOST}/api/dostk/mrkcond"

    for _ in range(25):  # 20개씩 반환되므로 최대 25회(500영업일치) 반복
        headers["next-key"] = next_key
        payload = {
            "stk_cd": str(code),
            "qry_dt": str(today_str).replace("-", ""),
            "indc_tp": "0",
        }

        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=10)
            if resp.status_code != 200:
                print(f"   ⚠️ API 응답 에러 ({code}): {resp.status_code} {resp.text}")
                break

            headers_resp = resp.headers
            next_key = headers_resp.get("next-key", "")
            cont_yn = headers_resp.get("cont-yn", "N")

            data = resp.json()
            daily_list = data.get("daly_stkpc", [])
            if not daily_list:
                break

            all_data.extend(daily_list)
            if len(all_data) >= 300 or cont_yn != "Y" or not next_key:
                break

            time.sleep(0.15)
        except Exception as e:
            print(f"   ❌ 통신 실패 ({code}): {e}")
            break

    if not all_data:
        return []

    parsed_rows: List[Dict[str, Any]] = []
    for item in all_data:
        d = _parse_date(item.get("date"))
        if d is None:
            continue
        close_raw = str(item.get("close_pric", "0")).replace(",", "").strip()
        try:
            close_val = abs(float(close_raw))
        except ValueError:
            continue
        parsed_rows.append({"date": d, "close": close_val})

    parsed_rows.sort(key=lambda r: r["date"], reverse=True)
    return parsed_rows


def get_near_price(rows: List[Dict[str, Any]], target_dt: date) -> Optional[float]:
    """target_dt 이하의 가장 최근 거래일 종가를 가져옵니다."""
    for r in rows:
        if r["date"] <= target_dt:
            return float(r["close"])
    return None


def calc_return_row(token: str, code: str, today_str: str) -> Optional[Dict[str, Any]]:
    """1종목에 대한 1M/3M/6M/1Y 수익률 및 M-Score 계산"""
    rows = get_daily_price(token, code, today_str)
    if not rows:
        return None

    target_dt = _parse_date(today_str)
    if target_dt is None:
        raise ValueError(f"올바르지 않은 날짜 형식입니다: {today_str}")

    p0 = get_near_price(rows, target_dt)
    p1 = get_near_price(rows, target_dt - relativedelta(months=1))
    p3 = get_near_price(rows, target_dt - relativedelta(months=3))
    p6 = get_near_price(rows, target_dt - relativedelta(months=6))
    p12 = get_near_price(rows, target_dt - relativedelta(months=12))

    if any(v is None or v == 0 for v in (p0, p1, p3, p6, p12)):
        print(f"   ⚠️ {code}: 1년치 데이터가 부족합니다 (수집된 행: {len(rows)})")
        return None

    today_price = p0

    r1 = round(((today_price / p1) - 1) * 100, 2)
    r3 = round(((today_price / p3) - 1) * 100, 2)
    r6 = round(((today_price / p6) - 1) * 100, 2)
    r12 = round(((today_price / p12) - 1) * 100, 2)

    m_score = round((12 * r1 + 4 * r3 + 2 * r6 + 1 * r12) / 4, 2)

    print(f"   ✅ {code}: 종가 {int(round(p0)):,}원 | M_score {m_score:.2f}")

    return {
        "close": int(round(p0)),
        "1M": r1,
        "3M": r3,
        "6M": r6,
        "1Y": r12,
        "M_score": m_score,
    }


def build_return_table(
    token: str, input_rows: List[Dict[str, Any]], today_str: str
) -> List[Dict[str, Any]]:
    """전체 대상 종목에 대해 모멘텀 지표를 계산하여 리스트로 반환"""
    results: List[Dict[str, Any]] = []
    for meta in input_rows:
        code = str(meta.get("Code", "")).strip().zfill(6)
        print(f"▶ 종목 분석: {meta.get('명칭')} ({code})")
        ret = calc_return_row(token, code, today_str)
        if ret is not None:
            combined = {**meta, "Code": code, **ret}
            results.append(combined)
        time.sleep(0.1)

    return results


def recommend_portfolio(
    accum_rows: List[Dict[str, Any]],
    today_str: str,
    total_amount: int = 100_000_000,
) -> List[Dict[str, Any]]:
    """
    사용자 맞춤형 자산 배분 알고리즘:
    1. 총 투자금액: 기본 100,000,000원
    2. 수비자산 1위: 30% 배분
    3. 전체자산 M-score 순위 산출:
       - Top 4 안에 '200'(KIWOOM 200TR)과 '모멘텀주'(KODEX 모멘텀주)가 둘 다 들어가는 경우:
         -> 둘을 합쳐서 30% (각 15%씩 반반 분할)
         -> 나머지 순위들을 각각 20%씩 배분
       - 일반 케이스:
         -> 1순위: 30%, 2순위: 20%, 3순위: 20%
    """
    norm_rows: List[Dict[str, Any]] = []
    for r in accum_rows:
        dt = _parse_date(r.get("Date"))
        if dt is None:
            continue
        norm_rows.append(
            {
                "분류": str(r.get("분류", "")).strip(),
                "자산군": str(r.get("자산군", "")).strip(),
                "유형": str(r.get("유형", "")).strip(),
                "명칭": str(r.get("명칭", "")).strip(),
                "Code": str(r.get("Code", "")).strip().zfill(6),
                "close": int(round(_to_float(r.get("close"), 0.0))),
                "1M": _to_float(r.get("1M"), 0.0),
                "3M": _to_float(r.get("3M"), 0.0),
                "6M": _to_float(r.get("6M"), 0.0),
                "1Y": _to_float(r.get("1Y"), 0.0),
                "M_score": _to_float(r.get("M_score"), 0.0),
                "Date": dt.strftime("%Y-%m-%d"),
                "_dt": dt,
            }
        )

    if not norm_rows:
        raise ValueError("누적 데이터가 비어 있습니다.")

    today_dt = _parse_date(today_str)
    curr_rows = [dict(r) for r in norm_rows if r["_dt"] == today_dt]
    if not curr_rows:
        latest_date = max(r["_dt"] for r in norm_rows)
        curr_rows = [dict(r) for r in norm_rows if r["_dt"] == latest_date]
        today_dt = latest_date

    # 약 30일 전 기준 M-score 가져와서 delta_M 계산
    target_prev_dt = today_dt - timedelta(days=30)
    prev_records = [r for r in norm_rows if r["_dt"] <= target_prev_dt]
    prev_records.sort(key=lambda r: r["_dt"], reverse=True)

    prev_m_map: Dict[str, float] = {}
    for row in prev_records:
        code_str = row["Code"]
        if code_str not in prev_m_map:
            prev_m_map[code_str] = row["M_score"]

    for row in curr_rows:
        prev_m = prev_m_map.get(row["Code"])
        row["prev_M"] = prev_m
        row["delta_M"] = round(row["M_score"] - prev_m, 2) if prev_m is not None else 0.0

    # 1. 수비자산 1위 선발 (비중 30%)
    defensive_rows = sorted(
        [r for r in curr_rows if r["분류"] == "수비자산"],
        key=lambda r: r["M_score"],
        reverse=True,
    )
    if not defensive_rows:
        raise ValueError("수비자산 데이터가 없습니다.")
    top_defensive = dict(defensive_rows[0])

    portfolio_items: List[Dict[str, Any]] = []
    selected_codes = set()

    # [분석 조건] 수비자산인데 모멘텀지수가 마이너스면 현금보유 권고
    if top_defensive["M_score"] < 0:
        cash_item = {
            "분류": "수비자산",
            "자산군": "현금성자산",
            "명칭": "현금 (예수금/CMA)",
            "Code": "-",
            "close": 1,
            "M_score": 0.0,
            "prev_M": 0.0,
            "delta_M": 0.0,
            "비중": 30,
            "배분구분": "수비자산 (현금보유 30%)",
        }
        portfolio_items.append(cash_item)
    else:
        top_defensive["비중"] = 30
        top_defensive["배분구분"] = "수비자산 1위 (30%)"
        portfolio_items.append(top_defensive)
        selected_codes.add(str(top_defensive["Code"]))

    # 2. 전체 자산 M-score 순위 정렬
    all_sorted = sorted(curr_rows, key=lambda r: r["M_score"], reverse=True)
    top4 = all_sorted[:4]

    def is_200(row: Dict[str, Any]) -> bool:
        name = str(row["명칭"])
        code = str(row["Code"])
        return "200" in name or code == "294400"

    def is_momentum(row: Dict[str, Any]) -> bool:
        name = str(row["명칭"])
        code = str(row["Code"])
        return "모멘텀" in name or code == "275280"

    has_200_in_top4 = any(is_200(row) for row in top4)
    has_mom_in_top4 = any(is_momentum(row) for row in top4)

    if has_200_in_top4 and has_mom_in_top4:
        item_200 = dict(next(r for r in all_sorted if is_200(r)))
        item_mom = dict(next(r for r in all_sorted if is_momentum(r)))

        item_200["비중"] = 15
        item_200["배분구분"] = "한국대형주 묶음 (15%)"
        portfolio_items.append(item_200)
        selected_codes.add(str(item_200["Code"]))

        item_mom["비중"] = 15
        item_mom["배분구분"] = "한국대형주 묶음 (15%)"
        portfolio_items.append(item_mom)
        selected_codes.add(str(item_mom["Code"]))

        remaining_candidates = [r for r in all_sorted if r["Code"] not in selected_codes]
        for row in remaining_candidates[:2]:
            item = dict(row)
            item["비중"] = 20
            item["배분구분"] = "상위 모멘텀 (20%)"
            portfolio_items.append(item)
            selected_codes.add(str(item["Code"]))
    else:
        remaining_candidates = [r for r in all_sorted if r["Code"] not in selected_codes]
        weights = [30, 20, 20]
        for i, row in enumerate(remaining_candidates[:3]):
            w = weights[i]
            item = dict(row)
            item["비중"] = w
            item["배분구분"] = f"상위 모멘텀 {i + 1}위 ({w}%)"
            portfolio_items.append(item)
            selected_codes.add(str(item["Code"]))

    columns_order = [
        "분류",
        "자산군",
        "명칭",
        "Code",
        "close",
        "M_score",
        "delta_M",
        "비중",
        "금액",
        "예상수량",
        "배분구분",
    ]

    result_rows: List[Dict[str, Any]] = []
    for item in portfolio_items:
        amount = int(round(total_amount * (item["비중"] / 100.0)))
        close_price = int(item["close"])
        qty = int(amount // close_price) if close_price > 0 else 0
        item["금액"] = amount
        item["예상수량"] = qty
        result_rows.append({c: item[c] for c in columns_order if c in item})

    return result_rows
