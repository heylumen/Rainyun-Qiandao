# -*- coding: utf-8 -*-
"""多账号签到的 CI 编排辅助。

职责：
1. 从 Secrets 生成不含明文凭据的单账号矩阵；
2. 汇总每个独立 runner 的账号结果并找出失败索引；
3. 发送合并后的单条通知，避免矩阵拆分为多个账号后重复推送。

仅依赖标准库；通知渠道在 report 时延迟导入 notify。
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MARKER = os.path.join(PROJECT_ROOT, ".notify_sent")
RESULT_NAME_RE = re.compile(r"^result-(\d+)\.json$")
SCHEMA_VERSION = 1


def _nonempty_lines(raw):
    normalized = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    return [line.strip() for line in normalized.split("\n") if line.strip()]


def parse_index_list(raw):
    """解析逗号分隔的 1 起账号序号，返回升序去重列表。"""
    if isinstance(raw, (list, tuple, set)):
        parts = [str(item) for item in raw]
    else:
        parts = str(raw or "").replace(" ", ",").split(",")
    indexes = set()
    for part in parts:
        text = part.strip()
        if not text:
            continue
        value = int(text)
        if value <= 0:
            raise ValueError("账号序号必须为正整数")
        indexes.add(value)
    return sorted(indexes)


def build_account_matrix(users_raw, passwords_raw, only_index=0, only_indexes=None,
                         key_secret=None):
    """生成账号隔离矩阵，使用密钥化 HMAC 标识账号，不输出账号或密码。

    公开日志中的缓存键不能使用无盐用户名哈希，否则可被离线枚举；
    key_secret 默认读取 ACCOUNT_KEY_SECRET，缺失或过短直接失败。
    only_indexes 用于失败补跑，仅选原始序号对应的账号；账号键仍包含原序号。
    """
    secret = (key_secret if key_secret is not None
              else os.getenv("ACCOUNT_KEY_SECRET", ""))
    secret_bytes = str(secret).encode("utf-8")
    if len(secret_bytes) < 16:
        raise ValueError("ACCOUNT_KEY_SECRET 缺失或过短，拒绝生成可枚举的账号缓存键")
    usernames = _nonempty_lines(users_raw)
    # 密码只过滤纯空白行，不修改首尾字符；数量不一致必须失败，不能静默漏签。
    normalized = (passwords_raw or "").replace("\r\n", "\n").replace("\r", "\n")
    passwords = [line for line in normalized.split("\n") if line.strip()]
    if len(usernames) != len(passwords):
        raise ValueError(
            f"用户名({len(usernames)})与密码({len(passwords)})数量不匹配，"
            "请检查 RAINYUN_USER / RAINYUN_PASS")
    count = len(usernames)
    if count <= 0:
        raise ValueError("未检测到有效账号，请检查 RAINYUN_USER / RAINYUN_PASS")

    rows = []
    for index in range(1, count + 1):
        digest = hmac.new(
            secret_bytes,
            f"{index}\0{usernames[index - 1]}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:16]
        # HMAC 需要仓库密钥才能验证猜测；序号参与消息和键后缀，重排不会误用状态。
        rows.append({
            "index": index,
            "account_key": f"{digest}-{index}",
        })

    requested = parse_index_list(only_indexes) if only_indexes else []
    if not requested and only_index:
        requested = [int(only_index)]
    if requested:
        invalid = [index for index in requested if index < 1 or index > count]
        if invalid:
            raise ValueError(f"请求的账号序号 {invalid} 超出账号数量 {count}")
        wanted = set(requested)
        rows = [row for row in rows if row["index"] in wanted]
    return {"include": rows}


def _write_json_atomic(path, payload):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    temp_path = f"{path}.{os.getpid()}.tmp"
    try:
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def _append_outputs(path, values):
    if not path:
        raise RuntimeError("缺少 GITHUB_OUTPUT 路径")
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            text = str(value).replace("\r", " ").replace("\n", " ")
            handle.write(f"{key}={text}\n")


def make_skipped_account_payload(index):
    return {
        "schema": SCHEMA_VERSION,
        "account_index": index,
        "success_count": 1,
        "failed_count": 0,
        "failed_indexes": [],
        "results": [{
            "status": True,
            "already_done": True,
            "username": f"账号 #{index}",
            "msg": "账号状态缓存显示今日已签到，跳过重复执行",
            "points": 0,
            "retries": 0,
        }],
    }


def _placeholder(index, msg):
    return {
        "account_index": index,
        "status": False,
        "already_done": False,
        "username": f"账号 #{index}",
        "msg": msg,
        "points": 0,
    }


def _normalize_account_result(index, payload):
    if not isinstance(payload, dict):
        return _placeholder(index, "结果文件格式无效")
    if payload.get("account_index") != index:
        return _placeholder(index, "结果文件账号序号不匹配")
    rows = payload.get("results")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return _placeholder(index, "单账号结果文件必须且只能包含一条结果")
    row = rows[0]
    points = row.get("points", 0)
    if (isinstance(points, bool) or not isinstance(points, (int, float))
            or not math.isfinite(points) or points < 0):
        return _placeholder(index, "结果积分字段无效")
    return {
        "account_index": index,
        "status": row.get("status") is True,
        "already_done": row.get("already_done") is True,
        "username": str(row.get("username") or f"账号 #{index}")[:80],
        "msg": str(row.get("msg") or "")[:200],
        "points": int(points),
    }


def aggregate_results(result_dir, expected_count=None, expected_indexes=None):
    """合并独立 runner 产物；缺失或损坏都按失败处理，绝不默认为成功。"""
    if expected_indexes is not None:
        expected = parse_index_list(expected_indexes)
    else:
        if expected_count is None or int(expected_count) <= 0:
            raise ValueError("expected_count 必须大于 0")
        expected = list(range(1, int(expected_count) + 1))
    if not expected:
        raise ValueError("至少需要一个预期账号序号")
    expected_set = set(expected)

    files = {}
    if os.path.isdir(result_dir):
        for name in sorted(os.listdir(result_dir)):
            match = RESULT_NAME_RE.match(name)
            if not match:
                continue
            index = int(match.group(1))
            if index in expected_set:
                files.setdefault(index, []).append(os.path.join(result_dir, name))

    normalized = []
    for index in expected:
        candidates = files.get(index, [])
        if not candidates:
            normalized.append(_placeholder(index, "未生成执行结果（作业未启动或提前失败）"))
            continue
        if len(candidates) > 1:
            normalized.append(_placeholder(index, "检测到重复结果文件，拒绝判定成功"))
            continue
        try:
            with open(candidates[0], encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            normalized.append(_placeholder(index, "结果文件无法解析"))
            continue
        try:
            normalized.append(_normalize_account_result(index, payload))
        except Exception as normalize_error:
            normalized.append(_placeholder(
                index, f"结果文件处理异常: {type(normalize_error).__name__}"))

    failed_indexes = [row["account_index"] for row in normalized if not row["status"]]
    success_count = len(normalized) - len(failed_indexes)
    generated_at = datetime.now(timezone.utc) + timedelta(hours=8)
    return {
        "schema": SCHEMA_VERSION,
        "account_count": len(normalized),
        "success_count": success_count,
        "failed_count": len(failed_indexes),
        "failed_indexes": failed_indexes,
        "generated_at": generated_at.strftime("%Y-%m-%d %H:%M"),
        "results": normalized,
    }


def notify_summary(summary, *, notify_enabled=True, notify_only_failure=False,
                   trigger_event="", run_url="", send_func=None, marker_path=None,
                   now=None):
    """发送单条汇总通知；返回进程退出码，0 表示送达、主动跳过或未启用。"""
    failed_count = int(summary.get("failed_count", 0))
    total_count = int(summary.get("account_count", 0))
    success_count = int(summary.get("success_count", 0))
    results = summary.get("results") or []
    already_done_count = sum(1 for row in results if row.get("already_done"))

    if not notify_enabled:
        print("通知未启用，跳过推送")
        return 0
    if notify_only_failure and failed_count == 0:
        print("所有账号签到成功，按 NOTIFY_ONLY_FAILURE 跳过推送")
        return 0
    if failed_count == 0 and total_count > 0 and already_done_count == total_count:
        print("全部账号均为此前已签到，跳过重复推送")
        return 0

    if failed_count == 0:
        status_mark = "✅"
    elif success_count == 0:
        status_mark = "❌"
    else:
        status_mark = "⚠️"
    suffix = f"（{already_done_count} 个已完成）" if already_done_count else ""
    title = f"{status_mark} 雨云签到 {success_count}/{total_count} 成功{suffix}"

    trigger_desc = {
        "schedule": "定时任务",
        "workflow_dispatch": "手动触发",
    }.get(trigger_event, trigger_event or "未知")
    display_time = now or summary.get("generated_at") or (
        (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    )
    lines = [
        f"运行时间: {display_time}",
        f"触发方式: {trigger_desc}",
        f"总账户数: {total_count} | 成功: {success_count} | 失败: {failed_count}",
    ]
    if run_url:
        lines.append(f"运行日志: {run_url}")
    lines.append("")
    lines.append("详细结果：")
    for position, row in enumerate(results, 1):
        index = row.get("account_index", position)
        username = row.get("username") or f"账号 #{index}"
        if row.get("already_done"):
            mark = "已签到（跳过重复执行）"
        elif row.get("status"):
            mark = f"✅ 成功 - 积分 {row.get('points', 0)}"
        else:
            mark = f"❌ 失败 - {row.get('msg', '未知错误')}"
        lines.append(f"{position}. 账号 #{index} {username}: {mark}")
    content = "\n".join(lines)

    if send_func is None:
        from notify import send as send_func  # 延迟导入，matrix/aggregate 不需要 requests
    try:
        result = send_func(title, content)
    except Exception as error:
        print(f"发送汇总通知异常: {type(error).__name__}")
        return 1
    if result not in ("ok", "skipped"):
        print("所有通知渠道均推送失败，将由工作流兜底步骤补发")
        return 1

    target = marker_path or DEFAULT_MARKER
    try:
        parent = os.path.dirname(os.path.abspath(target))
        os.makedirs(parent, exist_ok=True)
        with open(target, "w", encoding="utf-8") as marker:
            marker.write(title)
    except OSError as error:
        print(f"写入通知标记失败: {type(error).__name__}")
    return 0


def _parse_bool_env(name, default):
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _command_matrix(args):
    users_raw = os.getenv("RAINYUN_USER", "")
    matrix = build_account_matrix(
        users_raw, os.getenv("RAINYUN_PASS", ""),
        only_index=args.only_index, only_indexes=args.only_indexes,
    )
    output = args.github_output or os.getenv("GITHUB_OUTPUT")
    include = matrix["include"]
    indexes_csv = ",".join(str(row["index"]) for row in include)
    _append_outputs(output, {
        "account_count": len(include),
        "account_indexes": indexes_csv,
        "matrix": json.dumps(matrix, ensure_ascii=False, separators=(",", ":")),
    })
    print(f"已生成 {len(include)} 个账号的隔离执行矩阵，序号: {indexes_csv}")
    return 0


def _command_aggregate(args):
    summary = aggregate_results(
        args.results_dir,
        expected_count=args.expected_count,
        expected_indexes=args.expected_indexes or None,
    )
    _write_json_atomic(args.summary_path, summary)
    failed_csv = ",".join(str(index) for index in summary["failed_indexes"])
    output = args.github_output or os.getenv("GITHUB_OUTPUT")
    if output:
        _append_outputs(output, {
            "failed_count": summary["failed_count"],
            "success_count": summary["success_count"],
            "failed_indexes": failed_csv,
        })
    print(
        f"账号执行汇总: 成功 {summary['success_count']}/{summary['account_count']}，"
        f"失败 {summary['failed_count']}，失败序号: {failed_csv or '无'}"
    )
    for row in summary["results"]:
        state = "成功" if row["status"] else f"失败（{row['msg']}）"
        print(f"账号 #{row['account_index']} {row['username']}: {state}")
    return 1 if summary["failed_count"] else 0


def _command_skipped(args):
    _write_json_atomic(args.result_path, make_skipped_account_payload(args.index))
    print(f"账号 #{args.index} 今日已签到，已生成跳过结果")
    return 0


def _command_report(args):
    with open(args.summary_path, encoding="utf-8") as handle:
        summary = json.load(handle)
    return notify_summary(
        summary,
        notify_enabled=_parse_bool_env("NOTIFY_ENABLED", True),
        notify_only_failure=_parse_bool_env("NOTIFY_ONLY_FAILURE", False),
        trigger_event=os.getenv("TRIGGER_EVENT", ""),
        run_url=os.getenv("GITHUB_RUN_URL", ""),
        marker_path=args.marker_path or os.getenv("NOTIFY_MARKER", ""),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="雨云签到 CI 账号编排辅助")
    subparsers = parser.add_subparsers(dest="command", required=True)

    matrix_parser = subparsers.add_parser("matrix", help="从 Secrets 生成账号矩阵")
    matrix_parser.add_argument("--github-output", default="")
    matrix_parser.add_argument("--only-index", type=int, default=0,
                               help="手动单账号调试：仅选择指定原始序号")
    matrix_parser.add_argument("--only-indexes", default="",
                               help="失败补跑：逗号分隔的原始账号序号")
    matrix_parser.set_defaults(func=_command_matrix)

    aggregate_parser = subparsers.add_parser("aggregate", help="汇总各账号结果")
    aggregate_parser.add_argument("--results-dir", required=True)
    expected_group = aggregate_parser.add_mutually_exclusive_group(required=True)
    expected_group.add_argument("--expected-count", type=int)
    expected_group.add_argument("--expected-indexes", default="")
    aggregate_parser.add_argument("--summary-path", required=True)
    aggregate_parser.add_argument("--github-output", default="")
    aggregate_parser.set_defaults(func=_command_aggregate)

    skipped_parser = subparsers.add_parser("skipped", help="写入已签到跳过结果")
    skipped_parser.add_argument("--index", type=int, required=True)
    skipped_parser.add_argument("--result-path", required=True)
    skipped_parser.set_defaults(func=_command_skipped)

    report_parser = subparsers.add_parser("report", help="发送合并通知")
    report_parser.add_argument("--summary-path", required=True)
    report_parser.add_argument("--marker-path", default="")
    report_parser.set_defaults(func=_command_report)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
