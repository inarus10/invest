import argparse
import hashlib
import hmac
import os
import re
import secrets
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

SOLAPI_BASE_URL = "https://api.solapi.com"
SOLAPI_KEY_FILE = "solarpi API.txt"
DEFAULT_REPORT_BASE_URL = "https://inarus10.github.io/invest"


def _mask_phone(phone: str) -> str:
    digits = re.sub(r"[^0-9]", "", str(phone))
    if len(digits) >= 7:
        return f"{digits[:3]}-****-{digits[-4:]}"
    return "****"


def _parse_env_file(env_path: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not os.path.exists(env_path):
        return values
    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def _parse_solapi_text_file(file_path: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not os.path.exists(file_path):
        return values
    with open(file_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or ":" not in line:
                continue
            key, val = line.split(":", 1)
            key_lower = key.strip().lower()
            val_clean = val.strip()
            if key_lower in ("key", "api_key", "apikey"):
                values["api_key"] = val_clean
            elif key_lower in ("secret", "api_secret", "apisecret"):
                values["api_secret"] = val_clean
            elif key_lower in ("phone", "sender", "from"):
                values["sender"] = re.sub(r"[^0-9]", "", val_clean)
            elif key_lower in ("to", "receiver"):
                values["receiver"] = re.sub(r"[^0-9]", "", val_clean)
    return values


def load_solapi_config() -> Dict[str, str]:
    """환경변수, 하위 폴더 .env, 공통 상위 폴더(.env), solarpi API.txt 순으로 솔라피 인증 정보를 로드합니다."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    shared_vals = _parse_env_file(os.path.join(os.path.dirname(base_dir), ".env"))
    local_vals = _parse_env_file(os.path.join(base_dir, ".env"))
    txt_vals = _parse_solapi_text_file(os.path.join(base_dir, SOLAPI_KEY_FILE))

    api_key = (
        os.environ.get("SOLAPI_API_KEY")
        or local_vals.get("SOLAPI_API_KEY")
        or shared_vals.get("SOLAPI_API_KEY")
        or txt_vals.get("api_key", "")
    )
    api_secret = (
        os.environ.get("SOLAPI_API_SECRET")
        or local_vals.get("SOLAPI_API_SECRET")
        or shared_vals.get("SOLAPI_API_SECRET")
        or txt_vals.get("api_secret", "")
    )
    sender = (
        os.environ.get("SOLAPI_SENDER")
        or local_vals.get("SOLAPI_SENDER")
        or shared_vals.get("SOLAPI_SENDER")
        or txt_vals.get("sender", "")
    )
    receiver = (
        os.environ.get("SOLAPI_RECEIVER")
        or local_vals.get("SOLAPI_RECEIVER")
        or shared_vals.get("SOLAPI_RECEIVER")
        or txt_vals.get("receiver", "")
    )

    if not api_key or not api_secret:
        raise FileNotFoundError(
            "솔라피 API Key/Secret을 찾을 수 없습니다. .env 또는 'solarpi API.txt'를 확인하세요."
        )

    return {
        "api_key": api_key,
        "api_secret": api_secret,
        "sender": re.sub(r"[^0-9]", "", sender),
        "receiver": re.sub(r"[^0-9]", "", receiver),
    }


def create_auth_header(api_key: str, api_secret: str) -> str:
    """Solapi v4 HMAC-SHA256 Authorization 헤더를 생성합니다."""
    date_time = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    salt = secrets.token_hex(16)
    signature = hmac.new(
        api_secret.encode("utf-8"),
        (date_time + salt).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"HMAC-SHA256 apiKey={api_key}, date={date_time}, salt={salt}, signature={signature}"


def get_active_sender_number(api_key: str, api_secret: str) -> str:
    """솔라피 계정에 등록된 활성 발신번호를 조회합니다."""
    active_url = f"{SOLAPI_BASE_URL}/senderid/v1/numbers/active"
    active_headers = {
        "Authorization": create_auth_header(api_key, api_secret),
        "Content-Type": "application/json; charset=utf-8",
    }
    active_resp = requests.get(active_url, headers=active_headers, timeout=10)
    if active_resp.status_code == 200:
        active_data = active_resp.json()
        if isinstance(active_data, list) and len(active_data) > 0:
            first = active_data[0]
            if isinstance(first, str):
                phone = re.sub(r"[^0-9]", "", first)
                if phone:
                    return phone
            elif isinstance(first, dict) and first.get("phoneNumber"):
                phone = re.sub(r"[^0-9]", "", str(first["phoneNumber"]))
                if phone:
                    return phone

    url = f"{SOLAPI_BASE_URL}/senderid/v1/numbers"
    headers = {
        "Authorization": create_auth_header(api_key, api_secret),
        "Content-Type": "application/json; charset=utf-8",
    }
    resp = requests.get(url, headers=headers, timeout=10)
    if resp.status_code != 200:
        raise RuntimeError(f"솔라피 발신번호 조회 실패 ({resp.status_code}): {resp.text}")

    data = resp.json()
    items = data if isinstance(data, list) else (data.get("senderIds") or data.get("list") or [])
    if not items:
        raise ValueError("솔라피에 등록된 발신번호가 없습니다. 콘솔에서 발신번호를 먼저 등록하세요.")

    selected_item = None
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "")).upper()
        handle_status = str(item.get("handleStatus", "")).upper()
        if status == "ACTIVE" or handle_status == "ACTIVE" or item.get("active") is True:
            if item.get("phoneNumber"):
                selected_item = item
                break

    if selected_item is None:
        for item in items:
            if isinstance(item, dict) and item.get("phoneNumber"):
                selected_item = item
                break

    phone = re.sub(r"[^0-9]", "", str((selected_item or {}).get("phoneNumber", "")))
    if not phone:
        raise ValueError(f"솔라피 발신번호 응답에서 전화번호를 찾을 수 없습니다: {data}")
    return phone


def send_sms(
    text: str,
    subject: Optional[str] = None,
    to_number: Optional[str] = None,
    from_number: Optional[str] = None,
) -> Dict[str, Any]:
    """솔라피 v4 API를 통해 SMS 또는 LMS(장문) 문자를 발송합니다."""
    cfg = load_solapi_config()
    api_key = cfg["api_key"]
    api_secret = cfg["api_secret"]

    resolved_from = re.sub(r"[^0-9]", "", from_number or cfg["sender"] or "")
    if not resolved_from:
        resolved_from = get_active_sender_number(api_key, api_secret)

    resolved_to = re.sub(r"[^0-9]", "", to_number or cfg["receiver"] or "") or resolved_from

    message: Dict[str, Any] = {
        "to": resolved_to,
        "from": resolved_from,
        "text": text,
    }
    if subject and len(text.encode("euc-kr", errors="replace")) > 90:
        message["subject"] = subject

    url = f"{SOLAPI_BASE_URL}/messages/v4/send-many/detail"
    headers = {
        "Authorization": create_auth_header(api_key, api_secret),
        "Content-Type": "application/json; charset=utf-8",
    }
    resp = requests.post(url, json={"messages": [message]}, headers=headers, timeout=15)
    if resp.status_code != 200:
        raise RuntimeError(f"솔라피 문자 발송 실패 ({resp.status_code}): {resp.text}")

    res_json = resp.json()
    group_info = res_json.get("groupInfo", {})
    count_info = group_info.get("count", {})
    registered_success = count_info.get("registeredSuccess", 0)
    register_failed = count_info.get("registerFailed", 0)

    if registered_success < 1 or register_failed > 0:
        raise RuntimeError(f"솔라피 문자 접수 실패: {res_json}")

    msg_type = group_info.get("type", "SMS")
    group_id = res_json.get("groupId") or group_info.get("groupId") or group_info.get("_id")
    print(
        f"✅ 솔라피 {msg_type} 발송 접수 완료! "
        f"(수신: {_mask_phone(resolved_to)}, groupId: {group_id})"
    )

    if group_id:
        time.sleep(3)
        list_url = f"{SOLAPI_BASE_URL}/messages/v4/list?groupId={group_id}"
        list_headers = {
            "Authorization": create_auth_header(api_key, api_secret),
            "Content-Type": "application/json; charset=utf-8",
        }
        list_resp = requests.get(list_url, headers=list_headers, timeout=10)
        if list_resp.status_code == 200:
            msg_map = list_resp.json().get("messageList", {})
            for msg in msg_map.values():
                sc = str(msg.get("statusCode", ""))
                if sc == "4000":
                    print("✅ 휴대폰 전달 완료 확인! (statusCode: 4000)")
                elif sc and (sc.startswith("1") or (sc.startswith("3") and sc != "3000")):
                    reason = msg.get("reason") or msg.get("statusMessage") or "알 수 없는 오류"
                    raise RuntimeError(f"통신사 전송 실패 (코드 {sc}): {reason}")

    return res_json


def send_rebalance_report_sms(
    target_date_str: str,
    portfolio_rows: List[Dict[str, Any]],
    base_url: str = DEFAULT_REPORT_BASE_URL,
) -> Dict[str, Any]:
    """리밸런싱 추천 포트폴리오 요약과 GitHub Pages 리포트 링크를 문자로 발송합니다."""
    report_url = f"{base_url.rstrip('/')}/report_{target_date_str.replace('-', '')}.html"
    lines = [f"[모멘텀 리밸런싱 완료 ({target_date_str})]", "", "▶ 추천 포트폴리오"]

    for row in portfolio_rows:
        m_val = float(row.get("M_score", 0.0))
        code = str(row.get("Code", ""))
        m_txt = "" if code == "-" else f" (M:{m_val:.1f})"
        lines.append(f"- {row['명칭']}: {int(row['비중'])}%{m_txt}")

    lines.extend(["", "▶ 대시보드 리포트:", report_url])
    body = "\n".join(lines)
    return send_sms(body, subject=f"[리밸런싱] {target_date_str} 리포트")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="솔라피(Solapi) 문자 발송 테스트")
    parser.add_argument("--to", type=str, help="수신 전화번호 (미입력 시 등록된 발신번호로 발송)")
    parser.add_argument("--text", type=str, default="테스트 완료됨", help="전송할 메시지 본문")
    args = parser.parse_args()

    send_sms(text=args.text, to_number=args.to)
