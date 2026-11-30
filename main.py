import argparse
import base64
import calendar
import csv
import os
import sys
import webbrowser
from datetime import date, datetime, timedelta

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
os.chdir(os.path.dirname(os.path.abspath(__file__)))

import auth
import momentum
import report_generator
import sms_notifier
import telegram_notifier

ACCUM_FILE = "accum_final_df.csv"
INPUT_FILE = "input_df.csv"
ACCUM_COLUMNS = ["분류", "자산군", "유형", "명칭", "Code", "close", "1M", "3M", "6M", "1Y", "M_score", "Date"]


def read_csv_rows(filepath: str) -> list:
    if not os.path.exists(filepath):
        return []
    with open(filepath, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def get_rebalance_business_days(year: int, month: int):
    # 1) 15일 이하 가장 마지막 평일(월~금)
    mid_dt = date(year, month, 15)
    while mid_dt.weekday() >= 5:
        mid_dt -= timedelta(days=1)
    # 2) 말일 이하 가장 마지막 평일(월~금)
    last_day = calendar.monthrange(year, month)[1]
    end_dt = date(year, month, last_day)
    while end_dt.weekday() >= 5:
        end_dt -= timedelta(days=1)
    return mid_dt, end_dt


def is_rebalance_day(target_date: date) -> bool:
    """
    매달 15일 또는 마지막 날인지 검사
    """
    if target_date.day == 15:
        return True

    # 내일이 1일이면 오늘이 마지막 날
    tomorrow = target_date + timedelta(days=1)
    if tomorrow.day == 1:
        return True

    return False


def update_database(accum_rows: list, new_rows: list, target_date_str: str) -> list:
    """
    누적 데이터베이스에 신규 수집된 데이터를 병합하고 중복 제거 후 저장
    """
    tagged_new = []
    for row in new_rows:
        item = dict(row)
        item["Date"] = target_date_str
        tagged_new.append(item)

    # 기존 데이터에서 해당 날짜 데이터가 이미 있으면 갱신을 위해 제거
    cleaned_rows = [r for r in accum_rows if str(r.get("Date", "")).strip() != target_date_str]
    updated_rows = tagged_new + cleaned_rows

    # 날짜 최신순, M_score 내림차순 정렬
    updated_rows.sort(
        key=lambda r: (str(r.get("Date", "")).strip(), momentum._to_float(r.get("M_score"), 0.0)),
        reverse=True,
    )

    # CSV 저장 (utf-8-sig로 한글 및 엑셀 호환 보장)
    with open(ACCUM_FILE, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=ACCUM_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(updated_rows)

    print(f"💾 누적 데이터 저장 완료 ({ACCUM_FILE}, 총 {len(updated_rows)}행)")
    return updated_rows


def run_rebalance_pipeline(
    target_date_str: str,
    total_amount: int = 100_000_000,
    force: bool = False,
    auto: bool = False,
    report_only: bool = False,
    open_browser: bool = False,
    push: bool = False,
    sms: bool = False,
    telegram: bool = False,
):
    """
    지정된 날짜 기준 키움 API 주가 수집 -> M-score 계산 -> 누적 DB 갱신 -> 리포트 생성
    """
    target_dt = datetime.strptime(target_date_str, "%Y-%m-%d").date()

    if auto and not force:
        mid_biz, end_biz = get_rebalance_business_days(target_dt.year, target_dt.month)
        if target_dt not in (mid_biz, end_biz):
            print(f"ℹ️ {target_date_str}은 이번 달 리밸런싱 기준 영업일({mid_biz}, {end_biz})이 아니므로 건너뜁니다.")
            return
    elif not force and not is_rebalance_day(target_dt):
        print(f"ℹ️ {target_date_str}은 15일이나 말일이 아닙니다. (강제 실행하려면 --force 사용)")
        return

    print("==================================================")
    print(f"🚀 모멘텀 포트폴리오 파이프라인 시작 (기준일: {target_date_str})")
    print("==================================================")

    accum_rows = read_csv_rows(ACCUM_FILE)

    if not report_only:
        # 1. 키움 API 토큰 획득
        token = auth.get_token()

        # 2. 관심 자산 목록 로드
        if not os.path.exists(INPUT_FILE):
            raise FileNotFoundError(f"{INPUT_FILE} 파일을 찾을 수 없습니다.")
        input_rows = read_csv_rows(INPUT_FILE)

        # 3. 주가 수집 및 모멘텀 지표 계산
        print("\n📡 키움 API 주가 데이터 수집 및 M-score 계산 중...")
        today_api_str = target_date_str.replace("-", "")
        return_rows = momentum.build_return_table(token, input_rows, today_api_str)

        if not return_rows:
            print("❌ 데이터 수집 실패: 수집된 종목이 없습니다.")
            return

        # 4. 누적 DB 업데이트
        accum_rows = update_database(accum_rows, return_rows, target_date_str)
    else:
        print(f"⚡ 로컬 누적 데이터({ACCUM_FILE})를 기반으로 리포트를 즉시 생성합니다.")

    # 5. 사용자 맞춤형 포트폴리오 추천 산출
    print("\n🎯 포트폴리오 추천 및 자산 배분 비중 계산...")
    rec_rows = momentum.recommend_portfolio(accum_rows, target_date_str, total_amount=total_amount)

    print("\n--- [추천 포트폴리오 요약] ---")
    for r in rec_rows:
        print(
            f"{r['배분구분']:<18} | {r['명칭']:<22} ({r['Code']}) | "
            f"종가 {int(r['close']):>8,}원 | M {float(r['M_score']):>6.2f} (Δ{float(r['delta_M']):>+6.2f}) | "
            f"비중 {int(r['비중']):>2}% | {int(r['금액']):>11,}원 | {int(r['예상수량']):>4,}주"
        )

    # 6. 인터랙티브 HTML 대시보드 리포트 생성
    print("\n📑 인터랙티브 HTML 대시보드 리포트 생성 중...")
    report_file = report_generator.generate_html_report(
        accum_rows=accum_rows,
        portfolio_rows=rec_rows,
        target_date=target_date_str,
        total_amount=total_amount,
    )

    print(f"\n✨ 모든 작업 완료! 리포트 파일: {report_file}")

    # 7. GitHub 원격 저장소 자동 푸시 (옵션)
    if push:
        push_to_github(target_date_str)

    # 8. 솔라피(Solapi) 리포트 알림 문자 발송 (옵션)
    if sms:
        print("\n📱 솔라피(Solapi) 리포트 알림 문자 발송 중...")
        try:
            sms_notifier.send_rebalance_report_sms(target_date_str, rec_rows)
        except Exception as e:
            print(f"⚠️ 문자 발송 중 오류: {e}")
            raise

    # 9. 텔레그램(Telegram) 리포트 알림 발송 (옵션)
    if telegram:
        print("\n🤖 텔레그램 리포트 알림 발송 중...")
        try:
            telegram_notifier.send_rebalance_report_telegram(target_date_str, rec_rows)
        except Exception as e:
            print(f"⚠️ 텔레그램 발송 중 오류: {e}")
            raise

    if open_browser and os.path.exists(report_file):
        try:
            webbrowser.open(f"file:///{os.path.abspath(report_file)}")
        except Exception:
            pass
    return report_file


def _save_github_token_to_shared_env(token: str) -> None:
    """GitHub 인증 토큰을 상위 공용 .env 파일에 저장합니다."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    env_path = os.path.join(os.path.dirname(base_dir), ".env")
    try:
        lines = []
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()

        updated_lines = []
        found = False
        for line in lines:
            if line.strip().startswith("GITHUB_TOKEN="):
                updated_lines.append(f"GITHUB_TOKEN={token}")
                found = True
            else:
                updated_lines.append(line)

        if not found:
            updated_lines.append(f"GITHUB_TOKEN={token}")

        with open(env_path, "w", encoding="utf-8") as f:
            f.write("\n".join(updated_lines) + "\n")
    except OSError:
        pass


def load_github_token() -> str:
    """환경변수, 로컬/공용 .env, GitHub CLI 순으로 GitHub 토큰을 조회합니다."""
    import subprocess

    base_dir = os.path.dirname(os.path.abspath(__file__))
    shared_env = auth._parse_env_file(os.path.join(os.path.dirname(base_dir), ".env"))
    local_env = auth._parse_env_file(os.path.join(base_dir, ".env"))

    gh_token = (
        os.environ.get("GITHUB_TOKEN")
        or local_env.get("GITHUB_TOKEN")
        or shared_env.get("GITHUB_TOKEN")
        or ""
    ).strip()
    if gh_token:
        return gh_token

    gh_bin = os.path.expandvars(
        r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe\bin\gh.exe"
    )
    if not os.path.exists(gh_bin):
        gh_bin = "gh"

    token_res = subprocess.run(
        [gh_bin, "auth", "token"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    gh_token = token_res.stdout.strip()
    if not gh_token:
        raise RuntimeError("GitHub CLI(gh) 인증 토큰을 가져올 수 없습니다.")

    _save_github_token_to_shared_env(gh_token)
    return gh_token


def push_via_github_api(target_date_str: str, repo: str = "inarus10/invest") -> bool:
    gh_token = load_github_token()

    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    ref_resp = requests.get(
        f"https://api.github.com/repos/{repo}/git/ref/heads/main",
        headers=headers,
        timeout=15,
    )
    ref_resp.raise_for_status()
    latest_commit_sha = ref_resp.json()["object"]["sha"]

    commit_resp = requests.get(
        f"https://api.github.com/repos/{repo}/git/commits/{latest_commit_sha}",
        headers=headers,
        timeout=15,
    )
    commit_resp.raise_for_status()
    base_tree_sha = commit_resp.json()["tree"]["sha"]

    report_name = f"report_{target_date_str.replace('-', '')}.html"
    safe_files = [
        report_name,
        "index.html",
        "accum_final_df.csv",
        "input_df.csv",
        ".gitignore",
        "auth.py",
        "main.py",
        "momentum.py",
        "report_generator.py",
        "telegram_notifier.py",
        "sms_notifier.py",
        "run_rebalance.bat",
    ]

    tree_items = []
    for fname in safe_files:
        if not os.path.exists(fname):
            continue
        with open(fname, "rb") as f:
            raw = f.read()
        blob_resp = requests.post(
            f"https://api.github.com/repos/{repo}/git/blobs",
            headers=headers,
            json={"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"},
            timeout=15,
        )
        blob_resp.raise_for_status()
        blob_sha = blob_resp.json()["sha"]
        tree_items.append({"path": fname, "mode": "100644", "type": "blob", "sha": blob_sha})

    tree_resp = requests.post(
        f"https://api.github.com/repos/{repo}/git/trees",
        headers=headers,
        json={"base_tree": base_tree_sha, "tree": tree_items},
        timeout=15,
    )
    tree_resp.raise_for_status()
    new_tree_sha = tree_resp.json()["sha"]

    if new_tree_sha == base_tree_sha:
        print("✅ GitHub(inarus10/invest) 이미 최신 상태입니다. (https://inarus10.github.io/invest/)")
        return True

    new_commit_resp = requests.post(
        f"https://api.github.com/repos/{repo}/git/commits",
        headers=headers,
        json={
            "message": f"Update rebalancing report: {target_date_str}",
            "tree": new_tree_sha,
            "parents": [latest_commit_sha],
        },
        timeout=15,
    )
    new_commit_resp.raise_for_status()
    new_commit_sha = new_commit_resp.json()["sha"]

    patch_resp = requests.patch(
        f"https://api.github.com/repos/{repo}/git/refs/heads/main",
        headers=headers,
        json={"sha": new_commit_sha},
        timeout=15,
    )
    patch_resp.raise_for_status()
    print("✅ GitHub(inarus10/invest) API 푸시 완료! (https://inarus10.github.io/invest/)")
    return True


def push_to_github(target_date_str: str):
    import subprocess

    git_bin = os.path.expandvars(
        r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Git.MinGit_Microsoft.Winget.Source_8wekyb3d8bbwe\cmd\git.exe"
    )
    if not os.path.exists(git_bin):
        git_bin = "git"

    print("\n🚀 GitHub(inarus10/invest) 최신 리포트 자동 업로드 중...")
    try:
        load_github_token()
    except Exception:
        pass

    try:
        subprocess.run([git_bin, "add", "."], check=True, capture_output=True, encoding="utf-8", errors="replace")
        commit_msg = f"Update rebalancing report: {target_date_str}"
        commit_res = subprocess.run([git_bin, "commit", "-m", commit_msg], capture_output=True, encoding="utf-8", errors="replace")
        res = subprocess.run([git_bin, "push", "origin", "main"], capture_output=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            print("✅ GitHub(inarus10/invest) 푸시 완료! (https://inarus10.github.io/invest/)")
            return
        if commit_res.returncode == 0:
            subprocess.run([git_bin, "reset", "--mixed", "HEAD~1"], capture_output=True, encoding="utf-8", errors="replace")
        print(f"ℹ️ git push 실패로 GitHub API 업로드를 시도합니다: {(res.stderr or '').strip()}")
    except Exception as e:
        print(f"ℹ️ git 실행 실패로 GitHub API 업로드를 시도합니다: {e}")

    try:
        push_via_github_api(target_date_str)
    except Exception as e:
        print(f"⚠️ GitHub API 푸시 중 오류: {e}")
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="키움 API 기반 모멘텀 포트폴리오 자동화")
    parser.add_argument("--date", type=str, help="분석 기준일 (YYYY-MM-DD), 미입력시 오늘 날짜")
    parser.add_argument("--amount", type=int, default=100_000_000, help="총 투자금액 (원, 기본 1억)")
    parser.add_argument("--force", action="store_true", help="15일/말일이 아니어도 강제 실행")
    parser.add_argument("--auto", action="store_true", help="주말을 보정한 월 2회(15일·말일 직전 영업일)에만 자동 실행")
    parser.add_argument("--fill-september", action="store_true", help="9월 15일 및 9월 30일 데이터 연속 수집")
    parser.add_argument("--report-only", action="store_true", help="API 호출 없이 로컬 DB 기반으로 리포트만 재생성")
    parser.add_argument("--open", action="store_true", help="완료 후 기본 웹브라우저로 리포트 자동 열기")
    parser.add_argument("--push", action="store_true", help="생성 후 GitHub에 자동 커밋 & 푸시")
    parser.add_argument("--sms", action="store_true", help="완료 후 솔라피(Solapi)로 리포트 요약 및 링크 문자 발송")
    parser.add_argument("--telegram", action="store_true", help="완료 후 텔레그램 봇으로 리포트 요약 및 링크 발송")

    args = parser.parse_args()

    if args.fill_september:
        print("📥 9월 누락 데이터(2026-09-15, 2026-09-30) 연속 수집을 시작합니다...")
        run_rebalance_pipeline("2026-09-15", total_amount=args.amount, force=True)
        run_rebalance_pipeline(
            "2026-09-30",
            total_amount=args.amount,
            force=True,
            open_browser=args.open,
            push=args.push,
            sms=args.sms,
            telegram=args.telegram,
        )
    else:
        target = args.date if args.date else datetime.now().strftime("%Y-%m-%d")
        run_rebalance_pipeline(
            target,
            total_amount=args.amount,
            force=args.force,
            auto=args.auto,
            report_only=args.report_only,
            open_browser=args.open,
            push=args.push,
            sms=args.sms,
            telegram=args.telegram,
        )
