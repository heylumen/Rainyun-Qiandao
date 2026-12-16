# -*- coding: utf-8 -*-
"""账号隔离矩阵、结果汇总与统一通知的回归测试。

这些测试只操作临时目录和内存数据，不访问真实网络，也不读取 Secrets。
"""

import contextlib
import hashlib
import hmac
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

import ci_accounts  # noqa: E402

TEST_KEY_SECRET = "unit-test-account-key-secret-32bytes"
os.environ.setdefault("ACCOUNT_KEY_SECRET", TEST_KEY_SECRET)


def make_success_payload(index=1, *, already_done=False, username="u***", points=500):
    return {
        "schema": 1,
        "account_index": index,
        "success_count": 1,
        "failed_count": 0,
        "failed_indexes": [],
        "results": [{
            "status": True,
            "already_done": already_done,
            "username": username,
            "msg": "签到成功",
            "points": points,
            "retries": 0,
        }],
    }


def make_failure_payload(index=2, *, msg="签到接口拒绝"):
    return {
        "schema": 1,
        "account_index": index,
        "success_count": 0,
        "failed_count": 1,
        "failed_indexes": [index],
        "results": [{
            "status": False,
            "already_done": False,
            "username": "u***",
            "msg": msg,
            "points": 0,
            "retries": 2,
        }],
    }


class BuildAccountMatrixTests(unittest.TestCase):
    def test_builds_indexed_isolation_keys_without_exposing_credentials(self):
        users = "alpha@example.com\r\n\r\n beta@example.com \n"
        passwords = "pass-one\r\n\r\npass-two"

        matrix = ci_accounts.build_account_matrix(users, passwords)
        rows = matrix["include"]

        self.assertEqual([row["index"] for row in rows], [1, 2])
        self.assertEqual(len({row["account_key"] for row in rows}), 2)
        for index, (row, username) in enumerate(
                zip(rows, ("alpha@example.com", "beta@example.com")), 1):
            expected_hash = hmac.new(
                TEST_KEY_SECRET.encode("utf-8"),
                f"{index}\0{username}".encode("utf-8"), hashlib.sha256,
            ).hexdigest()[:16]
            self.assertEqual(row["account_key"], f"{expected_hash}-{index}")
            self.assertNotEqual(
                row["account_key"].split("-")[0],
                hashlib.sha256(username.encode("utf-8")).hexdigest()[:16])
        serialized = json.dumps(matrix, ensure_ascii=False)
        self.assertNotIn("alpha@example.com", serialized)
        self.assertNotIn("pass-one", serialized)

    def test_mismatched_counts_fail_loudly(self):
        with self.assertRaises(ValueError):
            ci_accounts.build_account_matrix("u1\nu2\nu3", "p1\np2")

    def test_password_edge_spaces_and_keyed_identifier(self):
        matrix = ci_accounts.build_account_matrix("u1", " pass ")
        row = matrix["include"][0]
        self.assertNotIn("cookie_file", row)
        self.assertNotIn(
            hashlib.sha256(b"u1").hexdigest()[:16], row["account_key"])
        self.assertNotIn(" pass ", json.dumps(matrix))

    def test_missing_or_short_key_secret_fails_loudly(self):
        for secret in ("", "too-short"):
            with self.assertRaises(ValueError):
                ci_accounts.build_account_matrix("u1", "p1", key_secret=secret)

    def test_empty_accounts_fail_loudly(self):
        with self.assertRaises(ValueError):
            ci_accounts.build_account_matrix(" \n\t", "p1")

    def test_retry_subset_preserves_original_index_order_and_keys(self):
        matrix = ci_accounts.build_account_matrix(
            "u1\nu2\nu3\nu4", "p1\np2\np3\np4", only_indexes=[4, 2])
        rows = matrix["include"]
        self.assertEqual([row["index"] for row in rows], [2, 4])
        for row in rows:
            self.assertTrue(row["account_key"].endswith(f"-{row['index']}"))

    def test_out_of_range_only_index_is_rejected(self):
        with self.assertRaises(ValueError):
            ci_accounts.build_account_matrix("u1", "p1", only_index=2)


class AggregateResultsTests(unittest.TestCase):
    def _write(self, directory, index, payload, filename=None):
        os.makedirs(directory, exist_ok=True)
        name = filename or f"result-{index}.json"
        with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
            if isinstance(payload, str):
                handle.write(payload)
            else:
                json.dump(payload, handle, ensure_ascii=False)

    def test_all_success_sorted_by_account_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write(tmp, 2, make_success_payload(2, username="b***"))
            self._write(tmp, 1, make_success_payload(1, username="a***"))

            summary = ci_accounts.aggregate_results(tmp, expected_count=2)

            self.assertEqual(summary["failed_count"], 0)
            self.assertEqual(summary["success_count"], 2)
            self.assertEqual(summary["failed_indexes"], [])
            self.assertEqual([r["account_index"] for r in summary["results"]], [1, 2])
            self.assertTrue(all(r["status"] for r in summary["results"]))

    def test_missing_invalid_and_misindexed_results_are_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write(tmp, 1, make_success_payload(1))
            self._write(tmp, 2, "{broken-json")
            self._write(tmp, 4, make_success_payload(1))
            # 3 未生成，4 的载荷自称账号 1，均不得算成功；越界文件不得扩大总数。
            summary = ci_accounts.aggregate_results(tmp, expected_count=3)

            self.assertEqual(summary["account_count"], 3)
            self.assertEqual(summary["success_count"], 1)
            self.assertEqual(summary["failed_indexes"], [2, 3])
            by_index = {r["account_index"]: r for r in summary["results"]}
            self.assertFalse(by_index[2]["status"])
            self.assertIn("无法解析", by_index[2]["msg"])
            self.assertFalse(by_index[3]["status"])
            self.assertIn("未生成", by_index[3]["msg"])

    def test_sparse_expected_indexes_aggregate_only_requested_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write(tmp, 2, make_success_payload(2, username="b***"))
            self._write(tmp, 3, make_failure_payload(3))
            self._write(tmp, 4, make_success_payload(4, username="d***"))
            summary = ci_accounts.aggregate_results(tmp, expected_indexes=[4, 2])
            self.assertEqual(summary["account_count"], 2)
            self.assertEqual(summary["success_count"], 2)
            self.assertEqual(summary["failed_count"], 0)
            self.assertEqual([r["account_index"] for r in summary["results"]], [2, 4])

    def test_single_result_wrapper_requires_exact_one_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = make_success_payload(1)
            payload["results"] = []
            self._write(tmp, 1, payload)
            summary = ci_accounts.aggregate_results(tmp, expected_count=1)
            self.assertEqual(summary["failed_count"], 1)
            self.assertFalse(summary["results"][0]["status"])

    def test_cli_writes_outputs_before_returning_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            self._write(results, 1, make_success_payload(1))
            self._write(results, 2, make_failure_payload(2))
            output_file = os.path.join(tmp, "github-output.txt")
            summary_path = os.path.join(tmp, "summary.json")
            with contextlib.redirect_stdout(io.StringIO()):
                code = ci_accounts.main([
                    "aggregate",
                    "--results-dir", results,
                    "--expected-count", "2",
                    "--summary-path", summary_path,
                    "--github-output", output_file,
                ])

            self.assertEqual(code, 1)
            with open(output_file, encoding="utf-8") as handle:
                outputs = dict(
                    line.split("=", 1) for line in handle.read().splitlines() if "=" in line
                )
            self.assertEqual(outputs["failed_count"], "1")
            self.assertEqual(outputs["success_count"], "1")
            self.assertEqual(outputs["failed_indexes"], "2")
            with open(summary_path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["failed_indexes"], [2])


class SkippedPayloadTests(unittest.TestCase):
    def test_skipped_account_is_success_already_done(self):
        payload = ci_accounts.make_skipped_account_payload(3)
        self.assertEqual(payload["account_index"], 3)
        result = payload["results"][0]
        self.assertTrue(result["status"])
        self.assertTrue(result["already_done"])
        self.assertIn("跳过", result["msg"])


class MatrixAndSkipCliTests(unittest.TestCase):
    def test_matrix_cli_writes_machine_readable_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, "github-output.txt")
            env = {
                "RAINYUN_USER": "u1\nu2",
                "RAINYUN_PASS": "p1\np2",
                "GITHUB_OUTPUT": output_file,
            }
            with patch.dict(os.environ, env, clear=False), contextlib.redirect_stdout(io.StringIO()):
                code = ci_accounts.main(["matrix"])
            self.assertEqual(code, 0)
            with open(output_file, encoding="utf-8") as handle:
                outputs = dict(line.split("=", 1) for line in handle.read().splitlines())
            self.assertEqual(outputs["account_count"], "2")
            self.assertEqual([r["index"] for r in json.loads(outputs["matrix"])["include"]], [1, 2])

    def test_matrix_cli_with_retry_indexes_emits_original_indices(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, "github-output.txt")
            env = {
                "RAINYUN_USER": "u1\nu2\nu3\nu4",
                "RAINYUN_PASS": "p1\np2\np3\np4",
                "GITHUB_OUTPUT": output_file,
            }
            with patch.dict(os.environ, env, clear=False), contextlib.redirect_stdout(io.StringIO()):
                code = ci_accounts.main(["matrix", "--only-indexes", "4,2"])
            self.assertEqual(code, 0)
            with open(output_file, encoding="utf-8") as handle:
                outputs = dict(line.split("=", 1) for line in handle.read().splitlines())
            self.assertEqual(outputs["account_count"], "2")
            self.assertEqual(outputs["account_indexes"], "2,4")
            self.assertEqual([r["index"] for r in json.loads(outputs["matrix"])["include"]], [2, 4])

    def test_aggregate_cli_accepts_sparse_expected_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            os.makedirs(results)
            for index, payload in ((2, make_success_payload(2)), (4, make_failure_payload(4))):
                with open(os.path.join(results, f"result-{index}.json"), "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False)
            output_file = os.path.join(tmp, "github-output.txt")
            summary_path = os.path.join(tmp, "summary.json")
            with contextlib.redirect_stdout(io.StringIO()):
                code = ci_accounts.main([
                    "aggregate", "--results-dir", results,
                    "--expected-indexes", "2,4",
                    "--summary-path", summary_path,
                    "--github-output", output_file,
                ])
            self.assertEqual(code, 1)
            with open(summary_path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["failed_indexes"], [4])

    def test_skipped_cli_writes_expected_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "result-4.json")
            with contextlib.redirect_stdout(io.StringIO()):
                code = ci_accounts.main(["skipped", "--index", "4", "--result-path", target])
            self.assertEqual(code, 0)
            with open(target, encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["account_index"], 4)
            self.assertTrue(payload["results"][0]["already_done"])


class NotifySummaryTests(unittest.TestCase):
    def _summary(self, failed_count=0, already_done=False):
        return {
            "schema": 1,
            "account_count": 2,
            "success_count": 2 - failed_count,
            "failed_count": failed_count,
            "failed_indexes": [2] if failed_count else [],
            "generated_at": "2026-12-16 10:00",
            "results": [
                {
                    "account_index": 1, "status": True,
                    "already_done": already_done, "username": "a***",
                    "msg": "签到成功", "points": 500,
                },
                {
                    "account_index": 2, "status": failed_count == 0,
                    "already_done": already_done, "username": "b***",
                    "msg": "验证码校验失败" if failed_count else "签到成功",
                    "points": 0 if failed_count else 500,
                },
            ],
        }

    def test_partial_failure_sends_single_consolidated_message(self):
        calls = []

        def fake_send(title, content):
            calls.append((title, content))
            return "ok"

        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "notify-marker")
            code = ci_accounts.notify_summary(
                self._summary(failed_count=1), notify_enabled=True,
                notify_only_failure=False, trigger_event="schedule",
                run_url="https://example.invalid/run/1", send_func=fake_send,
                marker_path=marker, now="2026-12-16 10:00",
            )
            self.assertEqual(code, 0)
            self.assertTrue(os.path.isfile(marker))
        self.assertEqual(len(calls), 1)
        title, content = calls[0]
        self.assertIn("1/2", title)
        self.assertIn("a***", content)
        self.assertIn("b***", content)
        self.assertIn("验证码校验失败", content)
        self.assertNotIn("token", content.lower())

    def test_disabled_notification_skips_without_marker(self):
        def should_not_send(title, content):
            raise AssertionError("禁用时不应调用通知")

        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "notify-marker")
            code = ci_accounts.notify_summary(
                self._summary(), notify_enabled=False, notify_only_failure=False,
                trigger_event="workflow_dispatch", run_url="", send_func=should_not_send,
                marker_path=marker, now="2026-12-16 10:00",
            )
            self.assertEqual(code, 0)
            self.assertFalse(os.path.exists(marker))

    def test_all_already_done_skips_duplicate_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "notify-marker")
            code = ci_accounts.notify_summary(
                self._summary(already_done=True), notify_enabled=True,
                notify_only_failure=False, trigger_event="schedule", run_url="",
                send_func=lambda *_: (_ for _ in ()).throw(AssertionError("不应重复推送")),
                marker_path=marker, now="2026-12-16 10:00",
            )
            self.assertEqual(code, 0)
            self.assertFalse(os.path.exists(marker))

    def test_delivery_failure_returns_nonzero_without_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "notify-marker")
            code = ci_accounts.notify_summary(
                self._summary(failed_count=1), notify_enabled=True,
                notify_only_failure=False, trigger_event="schedule", run_url="",
                send_func=lambda *_: "failed", marker_path=marker,
                now="2026-12-16 10:00",
            )
            self.assertEqual(code, 1)
            self.assertFalse(os.path.exists(marker))


if __name__ == "__main__":
    unittest.main(verbosity=2)
