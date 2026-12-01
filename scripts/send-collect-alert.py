#!/usr/bin/env python3
"""Send a maintainer email when the Zhaopin collection run fails.

The collector now runs in anonymous mode, so there is no login cookie to
refresh. The remaining failure mode is a hard stop: risk control code 2024,
HTTP 403/429, a non-JSON security page, or a config error. Those leave the
daily post missing, so the collect workflow calls this script on `failure()`.

Required environment:
  SMTP_USERNAME        SMTP account, e.g. a QQ Mail address
  SMTP_PASSWORD        SMTP authorization code (never commit this)
  ALERT_EMAIL_TO       Recipient; defaults to SMTP_USERNAME

Optional environment:
  SMTP_HOST            Default: smtp.qq.com
  SMTP_PORT            Default: 465
  TODAYJOB_STATUS_FILE Path to the collect status JSON (may be missing)
  ALERT_STATE_FILE     Default: .todayjob/collect-alert.json
  ALERT_COOLDOWN_DAYS  Default: 1
  RUN_URL              Link to the workflow run, included in the email
  JOB_URL              Default: https://todayjob.vercel.app/
  REPO                 Default: auulb/todayJob
"""

from __future__ import annotations

import json
import os
import smtplib
import ssl
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo


SHANGHAI = ZoneInfo("Asia/Shanghai")
DEFAULT_STATE_FILE = Path(".todayjob/collect-alert.json")
DEFAULT_STATUS_FILE = Path(".todayjob/last-run.json")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def read_status() -> dict:
    path = Path(env("TODAYJOB_STATUS_FILE", str(DEFAULT_STATUS_FILE)))
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[alert] ignoring unreadable status file: {exc}")
        return {}


def should_skip_for_cooldown(state_file: Path, cooldown_days: int) -> bool:
    if cooldown_days <= 0 or not state_file.exists():
        return False
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        last = datetime.fromisoformat(state["lastAlertAt"])
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
    except (KeyError, ValueError, json.JSONDecodeError, OSError) as exc:
        print(f"[alert] ignoring unreadable state file: {exc}")
        return False

    elapsed = datetime.now(timezone.utc) - last
    if elapsed < timedelta(days=cooldown_days):
        remaining = timedelta(days=cooldown_days) - elapsed
        print(
            "[alert] cooldown active; "
            f"last alert {last.isoformat()}, next in {remaining.total_seconds() / 3600:.1f}h"
        )
        return True
    return False


def build_message(status: dict, test: bool) -> tuple[str, str]:
    repo = env("REPO", "auulb/todayJob")
    job_url = env("JOB_URL", "https://todayjob.vercel.app/")
    run_url = env("RUN_URL")
    now = datetime.now(SHANGHAI)
    date = status.get("date") or now.strftime("%Y-%m-%d")

    if test:
        subject = "[TodayJob] 邮件提醒测试"
        body = f"""这是一封 TodayJob 邮件提醒测试。

如果你收到这封邮件，说明 SMTP 配置正常。以后智联采集失败（风控 2024 /
403 / 429 / 配置错误）时会向这个邮箱发送提醒，最多每天一次。

模式：匿名采集（不需要 Cookie，也不需要定期扫码）
测试时间：{now.strftime('%Y-%m-%d %H:%M:%S %Z')}
站点：{job_url}
"""
        return subject, body

    mode = status.get("mode") or "unknown"
    subject = f"[TodayJob] 智联采集失败（{date}）"
    body = f"""TodayJob 今天没有成功生成智联日报。

日期：{date}
采集模式：{mode}（匿名公开接口，不需要 Cookie）

常见原因：
1. 风控码 2024 / HTTP 403 / HTTP 429：出口 IP 被临时限流。
   Actions runner 是机房 IP，判定可能比家宽更严。
2. 接口返回了验证页而不是 JSON。
3. collect.env 配置写错（城市、岗位、limits 超出硬上限）。

怎么处理：
- 先看本次运行日志：{run_url or '（手动运行，无链接）'}
- 如果是限流：隔几小时再手动运行 collect 工作流；
  也可以降低 collect.env 里的 maxRequestsPerRun 或关键词数量。
- 如果长期在 runner 上被拦：改为本地定时执行
  `node scripts/collect.mjs`，把 content/post/<日期>/ 提交到仓库。

今日日报可能在 {job_url} 缺失。
本次运行：{run_url or '（手动运行，无链接）'}
仓库：https://github.com/{repo}

此提醒最多每 24 小时发送一次。
"""
    return subject, body


def send_email(subject: str, body: str) -> None:
    host = env("SMTP_HOST", "smtp.qq.com")
    port = int(env("SMTP_PORT", "465"))
    username = env("SMTP_USERNAME")
    password = env("SMTP_PASSWORD")
    recipient = env("ALERT_EMAIL_TO") or username

    if not username or not password:
        raise SystemExit("SMTP_USERNAME and SMTP_PASSWORD are required")
    if not recipient:
        raise SystemExit("ALERT_EMAIL_TO or SMTP_USERNAME is required")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = username
    msg["To"] = recipient
    msg.set_content(body, charset="utf-8")

    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=30) as smtp:
            smtp.login(username, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.ehlo()
            smtp.starttls(context=context)
            smtp.ehlo()
            smtp.login(username, password)
            smtp.send_message(msg)

    print(f"[alert] sent to {recipient}")


def main() -> int:
    test = "--test" in sys.argv
    dry_run = "--dry-run" in sys.argv
    status = read_status()

    state_file = Path(env("ALERT_STATE_FILE", str(DEFAULT_STATE_FILE)))
    cooldown_days = int(env("ALERT_COOLDOWN_DAYS", "1"))
    if not test and should_skip_for_cooldown(state_file, cooldown_days):
        return 0

    subject, body = build_message(status, test)
    if dry_run:
        print(f"Subject: {subject}\n")
        print(body)
        return 0

    send_email(subject, body)

    if not test:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state = {
            "lastAlertAt": datetime.now(timezone.utc).isoformat(),
            "lastAlertDate": datetime.now(SHANGHAI).strftime("%Y-%m-%d"),
            "mode": status.get("mode"),
            "runUrl": env("RUN_URL"),
        }
        state_file.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"[alert] state written to {state_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
