"""Railgun daily check-in. Never print cookies, account details or response bodies."""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGIN = "https://railgun.info"
BEIJING = timezone(timedelta(hours=8))
PLANS = {"plan100": 100, "plan200": 200, "plan500": 500}
LOGIN_ERROR = "登录已失效或无权限，请更新 RAILGUN_COOKIES"


class CheckError(Exception):
    """Only safe, locally constructed messages may be reported to Actions."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send(request):
    """Retry transient reads only. A timed-out POST may already have succeeded."""
    opener = build_opener(NoRedirect)
    attempts = 3 if request.get_method() == "GET" else 1
    for attempt in range(attempts):
        try:
            with opener.open(request, timeout=15) as response:
                data = json.load(response)
            if not isinstance(data, dict) or type(data.get("code")) is not int:
                raise CheckError("接口响应格式异常")
            return data
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise CheckError(f"HTTP {exc.code}，请检查登录状态和访问权限") from None
            error = f"HTTP {exc.code}"
            if exc.code not in (408, 500, 502, 503, 504):
                raise CheckError(error) from None
        except (OSError, HTTPException):
            error = "网络连接失败或超时"
        except (ValueError, RecursionError):
            raise CheckError("响应不是有效的 JSON，请检查站点是否可用") from None
        if attempt + 1 < attempts:
            time.sleep(2 ** attempt)
    raise CheckError(error)


def api(cookie, endpoint, payload=None):
    headers = {
        "Cookie": cookie,
        "Origin": ORIGIN,
        "Referer": ORIGIN + "/console",
        "Accept": "application/json",
        "User-Agent": "Railgun-Checkin/1.0",
    }
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    data = send(Request(f"{ORIGIN}/api/user/{endpoint}", data=body, headers=headers))
    if data["code"] == -2:
        raise CheckError(LOGIN_ERROR)
    if data["code"] != 0:
        raise CheckError(f"{endpoint} 接口返回错误码 {data['code']}")
    return data


def cookies(raw):
    # Prefer one account per line. Also accept the former &koa:sess= separator.
    for item in re.split(r"\r?\n|&(?=\s*koa:sess=)", raw):
        if item.strip():
            yield re.sub(r"(?i)^cookie:\s*", "", item.strip()).strip()


def number(value):
    try:
        return int(float(value))
    except (ValueError, TypeError, OverflowError):
        return None


def checked(data):
    """Use the same calendar and history format as the Railgun console."""
    if isinstance(data.get("checkedIn"), bool):
        return data["checkedIn"]
    today = data.get("today") or datetime.now(BEIJING).date().isoformat()
    if not isinstance(today, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", today):
        raise CheckError("无法识别站点日期")
    dates = data.get("checkedDates")
    if isinstance(dates, list):
        return today in dates
    history = data.get("history", data.get("list"))
    if not isinstance(history, list):
        raise CheckError("积分接口缺少签到状态")
    for row in history:
        if not isinstance(row, dict) or (number(row.get("change")) or 0) <= 0:
            continue
        business = str(row.get("business", ""))
        if "checkin" in business and (
            row.get("detail") == today or f"checkin:{today}" in business
        ):
            return True
    return False


def checkin(cookie):
    if not re.fullmatch(r"[\x20-\x7e]+", cookie) or "=" not in cookie:
        raise CheckError("Cookie 格式无效，请复制请求头中的 Cookie 值")
    before = api(cookie, "points")
    if checked(before):
        return False, before

    # A duplicate response or lost connection alone proves nothing. Read back
    # the server's state before reporting success or trying again on schedule.
    problem = None
    try:
        api(cookie, "checkin", {"token": "railgun.info"})
    except CheckError as exc:
        problem = exc
    for delay in (0, 2, 4):
        if delay:
            time.sleep(delay)
        after = api(cookie, "points")
        if checked(after):
            return problem is None, after
    raise problem or CheckError("签到后未查到今日记录")


def exchange(cookie, state, plan):
    """Spend points only when explicitly enabled and the offered price matches."""
    cost = PLANS[plan]
    balance = number(state.get("points"))
    if balance is None:
        raise CheckError("无法确认积分余额")
    if balance < cost:
        return "积分未达兑换门槛"
    plans = state.get("plans")
    offer = plans.get(plan) if isinstance(plans, dict) else None
    if not isinstance(offer, dict) or number(offer.get("points")) != cost:
        raise CheckError("站点未列出相同价格的兑换方案")
    result = api(cookie, "exchange", {"planType": plan})
    state["points"] = result.get("points")
    return "积分已兑换"


def private_details(cookie, state):
    """Only send account metrics to the configured PushDeer recipient."""
    details = []
    balance = number(state.get("points"))
    if balance is not None:
        details.append(f"积分 {balance}")
    try:
        status = api(cookie, "status").get("data")
        days = number(status.get("leftDays")) if isinstance(status, dict) else None
        if days is not None:
            details.append(f"剩余 {days} 天")
    except CheckError:
        details.append("未查到剩余天数")
    return "，".join(details)


def notify(key, lines):
    body = urlencode({"pushkey": key, "text": "Railgun 每日签到",
                      "desp": "\n".join(lines), "type": "text"}).encode()
    try:
        result = send(Request("https://api2.pushdeer.com/message/push", data=body))
        if result["code"] != 0:
            raise CheckError("推送未被接受")
    except CheckError:
        print("PushDeer 通知失败，请检查推送配置。")
        return False
    print("PushDeer 接口已接受 Railgun 报告。")
    return True


def main():
    accounts = list(dict.fromkeys(cookies(os.getenv("RAILGUN_COOKIES", ""))))
    plan = os.getenv("RAILGUN_EXCHANGE_PLAN", "").strip()
    push_key = os.getenv("PUSHDEER_SENDKEY", "").strip()
    summary = []
    messages = []
    failed = False
    if not accounts:
        summary.append("缺少 RAILGUN_COOKIES，请在仓库的 Actions Secrets 中设置。")
        failed = True
    if plan and plan not in PLANS:
        summary.append("兑换方案无效，本次仅签到，请检查 RAILGUN_EXCHANGE_PLAN。")
        failed = True
    for index, cookie in enumerate(accounts, 1):
        line = f"账号 {index} · "
        details = ""
        try:
            fresh, state = checkin(cookie)
            line += "签到成功，已复核" if fresh else "今日已签到"
            if plan in PLANS and fresh:
                line += "，" + exchange(cookie, state, plan)
            if push_key:
                details = private_details(cookie, state)
        except CheckError as exc:
            line += f"任务失败（{exc}）"
            failed = True
        summary.append(line)
        messages.append(line + ("，" + details if details else ""))

    print("\n".join(summary))
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8") as output:
            output.write("## Railgun 每日签到\n\n")
            for line in summary:
                output.write(f"- {line}\n")
    if push_key and not notify(push_key, messages or summary):
        failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
