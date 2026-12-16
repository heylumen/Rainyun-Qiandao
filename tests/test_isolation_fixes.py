# -*- coding: utf-8 -*-
"""账号隔离、真正干净浏览器、拒签诊断与部分失败状态的回归测试。

不启动浏览器、不访问真实网络；浏览器与网络均通过 mock 验证。
"""

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
logging.disable(logging.CRITICAL)

import rainyun  # noqa: E402


def perf_response(url, status, request_id="req-1"):
    payload = {
        "message": {
            "method": "Network.responseReceived",
            "params": {
                "requestId": request_id,
                "response": {"url": url, "status": status},
            },
        }
    }
    return {"message": json.dumps(payload)}


def perf_request(url, method="POST", request_id="req-1"):
    payload = {
        "message": {
            "method": "Network.requestWillBeSent",
            "params": {
                "requestId": request_id,
                "request": {"url": url, "method": method},
            },
        }
    }
    return {"message": json.dumps(payload)}


class ChromeDriverResolutionTests(unittest.TestCase):
    def test_absolute_configured_path_is_preferred(self):
        result = rainyun.resolve_chromedriver_path(
            "/usr/local/bin/chromedriver",
            exists=lambda path: path == "/usr/local/bin/chromedriver",
            which=lambda name: "/unexpected/path",
        )
        self.assertEqual(result, "/usr/local/bin/chromedriver")

    def test_configured_command_name_resolves_via_path(self):
        result = rainyun.resolve_chromedriver_path(
            "chromedriver",
            exists=lambda path: False,
            which=lambda name: "/custom/bin/chromedriver" if name == "chromedriver" else None,
        )
        self.assertEqual(result, "/custom/bin/chromedriver")

    def test_falls_back_in_preference_order_then_empty(self):
        result = rainyun.resolve_chromedriver_path(
            "", exists=lambda path: path == "/usr/bin/chromedriver", which=lambda name: None)
        self.assertEqual(result, "/usr/bin/chromedriver")
        result = rainyun.resolve_chromedriver_path(
            "", exists=lambda path: False, which=lambda name: None)
        self.assertEqual(result, "")

    @patch.object(rainyun, "import_selenium_modules")
    @patch.object(rainyun, "resolve_chromedriver_path", return_value="/custom/chromedriver")
    def test_non_linux_honours_configured_driver(self, resolve_driver, import_modules):
        options = MagicMock()
        service_cls = MagicMock()
        webdriver = MagicMock()
        modules = {
            "webdriver": webdriver,
            "Options": MagicMock(return_value=options),
            "Service": service_cls,
        }
        import_modules.return_value = modules
        with patch.object(rainyun, "linux", False), patch.object(rainyun, "debug", False), \
             patch.dict(os.environ, {"CHROMEDRIVER_PATH": "/custom/chromedriver", "HEADLESS": "false"}):
            driver = rainyun.init_selenium()
        self.assertIs(driver, webdriver.Chrome.return_value)
        resolve_driver.assert_called_once_with("/custom/chromedriver")
        service_cls.assert_called_once_with("/custom/chromedriver")


class DocumentationConsistencyTests(unittest.TestCase):
    def test_reward_help_and_logs_do_not_describe_removed_fallback(self):
        source = Path(rainyun.__file__).read_text(encoding="utf-8")
        for stale in ("回退到第一个按钮", "回退首个按钮"):
            self.assertNotIn(stale, source)

    def test_workflow_comments_and_notify_switch_match_actual_behavior(self):
        workflow = (Path(PROJECT_ROOT) / ".github/workflows/rainyun-sign.yml").read_text(
            encoding="utf-8")
        self.assertNotIn("干净模式不再注入任何页面脚本", workflow)
        self.assertIn(
            "if: failure() && (github.event_name == 'schedule' || inputs.notify == true)",
            workflow)
        self.assertIn("NOTIFY_ONLY_FAILURE: ${{ vars.NOTIFY_ONLY_FAILURE || 'false' }}", workflow)
        self.assertIn("HITOKOTO: ${{ vars.HITOKOTO || 'true' }}", workflow)

    def test_readme_counts_platform_scope_and_cache_claims_match_code(self):
        readme = (Path(PROJECT_ROOT) / "README.md").read_text(encoding="utf-8")
        self.assertIn("脚本内置 22 种渠道", readme)
        self.assertNotIn("21 种渠道", readme)
        self.assertNotIn("真实无页面注入约束", readme)
        self.assertNotIn("- Chrome 浏览器\n- Cookie 缓存", readme)
        self.assertIn("功能", readme)
        self.assertIn("安装", readme)
        self.assertIn("本地运行", readme)
        self.assertIn("GitHub Actions", readme)
        self.assertIn("环境变量", readme)
        self.assertIn("不缓存任何 Cookie 或会话凭据", readme)
        self.assertIn("仅缓存 pip 依赖与账号级签到日期", readme)
        self.assertIn("不缓存任何 Cookie 或会话凭据", readme)
        self.assertIn("Windows 本地使用 Selenium Manager", readme)
        self.assertIn("共 162 项", readme)
        for upstream_section in ("## Star 历史", "## 版本历史", "### v2.8", "## 鸣谢"):
            self.assertIn(upstream_section, readme)
        for obsolete in ("CLEAN_BROWSER", "CHECKIN_MAX_RETRIES", "通过 .env 文件配置"):
            self.assertNotIn(obsolete, readme)

    def test_unreferenced_legacy_assets_and_help_are_removed(self):
        self.assertFalse((Path(PROJECT_ROOT) / "stealth.min.js").exists())
        keepalive = (Path(PROJECT_ROOT) / ".github/workflows/keepalive.yml").read_text(
            encoding="utf-8")
        self.assertRegex(keepalive, r"actions/checkout@[0-9a-f]{40}")
        source = Path(rainyun.__file__).read_text(encoding="utf-8")
        self.assertNotIn("初始化 Selenium（账号专属配置）", source)
        self.assertNotIn("统一改由 run_all_accounts()", source)


class CleanBrowserCompatibilityTests(unittest.TestCase):
    def test_source_has_only_minimal_cdc_cleanup_and_no_token_hooks(self):
        src = Path(rainyun.__file__).read_text(encoding="utf-8")
        for forbidden in (
            "_REDEEM_HOOK_JS",
            "_FALLBACK_SUBMIT_JS",
            "window.fetch",
            "__redeemResponse",
            "__redeemHookInstalled",
            "__capEvents",
            "__capDiagInstalled",
            "redeem 响应原文",
        ):
            self.assertNotIn(forbidden, src, f"不得恢复令牌或事件钩子: {forbidden}")
        # Selenium ChromeDriver 注入的 cdc_ 标记会被 Cap 拒绝，只允许这一项兼容清理。
        self.assertIn("_CDC_CLEANUP_JS", src)
        self.assertEqual(src.count("Page.addScriptToEvaluateOnNewDocument"), 1)
        cleanup = rainyun._CDC_CLEANUP_JS
        self.assertIn("cdc_", cleanup)
        for forbidden in ("fetch", "cookie", "navigator", "canvas", "audio"):
            self.assertNotIn(forbidden, cleanup.lower())


class CheckinRejectionExtractionTests(unittest.TestCase):
    def test_extracts_post_reward_tasks_4xx_but_ignores_get_and_other_urls(self):
        entries = [
            perf_request("https://api.v2.rainyun.com/user/reward/tasks", "POST", "post-bad"),
            perf_response("https://api.v2.rainyun.com/user/reward/tasks", 400, "post-bad"),
            perf_request("https://api.v2.rainyun.com/user/reward/tasks", "GET", "get-bad"),
            perf_response("https://api.v2.rainyun.com/user/reward/tasks", 403, "get-bad"),
            perf_response("https://api.v2.rainyun.com/user/vip/list", 400, "other"),
            perf_response("https://api.v2.rainyun.com/user/reward/tasks", 200, "ok"),
            {"message": "not-json"},
        ]
        rejected = rainyun.extract_checkin_api_rejections(entries)
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["request_id"], "post-bad")
        self.assertEqual(rejected[0]["status"], 400)

    def test_accepts_response_without_seen_request_but_not_options(self):
        entries = [
            perf_response("https://api.v2.rainyun.com/user/reward/tasks", 400, "unknown-method"),
            perf_request("https://api.v2.rainyun.com/user/reward/tasks", "OPTIONS", "opts"),
            perf_response("https://api.v2.rainyun.com/user/reward/tasks", 400, "opts"),
        ]
        rejected = rainyun.extract_checkin_api_rejections(entries)
        self.assertEqual([r["request_id"] for r in rejected], ["unknown-method"])


class RejectionBodyTests(unittest.TestCase):
    def test_sanitize_body_keeps_error_but_removes_credentials(self):
        raw = json.dumps({
            "code": 10004,
            "message": "验证码校验失败",
            "token": "cap-secret",
            "data": {"cap_token": "nested-secret", "detail": "ok"},
        }, ensure_ascii=False)
        clean = rainyun.sanitize_response_snippet(raw, max_chars=220)
        self.assertIn("10004", clean)
        self.assertIn("验证码校验失败", clean)
        self.assertNotIn("cap-secret", clean)
        self.assertNotIn("nested-secret", clean)
        self.assertLessEqual(len(clean), 220)

    def test_non_json_body_is_single_line_and_bounded(self):
        clean = rainyun.sanitize_response_snippet("error\nline\x00 token=abcdef " + "x" * 500, max_chars=80)
        self.assertNotIn("\n", clean)
        self.assertNotIn("\x00", clean)
        self.assertNotIn("abcdef", clean)
        self.assertLessEqual(len(clean), 80)

    def test_read_body_uses_cdp_and_sanitizes(self):
        driver = MagicMock()
        driver.execute_cdp_cmd.return_value = {
            "body": '{"code":10004,"message":"验证码校验失败","token":"secret-value"}',
            "base64Encoded": False,
        }
        body = rainyun.read_checkin_rejection_body(driver, "request-42")
        driver.execute_cdp_cmd.assert_called_once_with(
            "Network.getResponseBody", {"requestId": "request-42"})
        self.assertIn("10004", body)
        self.assertNotIn("secret-value", body)

    def test_read_body_failure_returns_empty_instead_of_raising(self):
        driver = MagicMock()
        driver.execute_cdp_cmd.side_effect = RuntimeError("CDP unavailable")
        self.assertEqual(rainyun.read_checkin_rejection_body(driver, "missing"), "")


class AccountResultOutputTests(unittest.TestCase):
    def test_writes_valid_json_and_replaces_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "nested", "result-2.json")
            payload = {"account_index": 2, "results": [{"status": True}]}
            self.assertTrue(rainyun.write_account_result(target, payload))
            self.assertTrue(rainyun.write_account_result(target, payload))
            with open(target, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), payload)
            leftovers = [name for name in os.listdir(os.path.dirname(target))
                         if name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_invalid_path_returns_false_without_raising(self):
        with tempfile.NamedTemporaryFile() as handle:
            target = os.path.join(handle.name, "cannot", "write.json")
            self.assertFalse(rainyun.write_account_result(target, {"a": 1}))


class IsolatedRunAllTests(unittest.TestCase):
    ENV_KEYS = (
        "MAX_RETRIES", "CHECKIN_MAX_RETRIES", "MAX_WORKERS", "MAX_DELAY",
        "NOTIFY_ENABLED", "CHECKIN_ACCOUNT_INDEX", "CHECKIN_RETRY_WAIT",
        "ACCOUNT_RESULT_PATH", "GITHUB_OUTPUT",
    )

    def setUp(self):
        self.saved_env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        self.saved_notify = rainyun.notification_failed
        for key in self.ENV_KEYS:
            os.environ.pop(key, None)
        os.environ.update({
            "MAX_RETRIES": "0",
            "MAX_WORKERS": "1",
            "MAX_DELAY": "0",
            "NOTIFY_ENABLED": "false",
        })
        rainyun.notification_failed = False

    def tearDown(self):
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        rainyun.notification_failed = self.saved_notify

    @patch.object(rainyun, "cleanup_zombie_processes")
    @patch.object(rainyun, "write_checkin_state", return_value=True)
    def test_partial_success_returns_false_records_failed_index_and_result(self, state, _cleanup):
        rainyun.write_checkin_state = state
        with tempfile.TemporaryDirectory() as tmp:
            result_path = os.path.join(tmp, "result-batch.json")
            output_path = os.path.join(tmp, "github-output.txt")
            os.environ["ACCOUNT_RESULT_PATH"] = result_path
            os.environ["GITHUB_OUTPUT"] = output_path
            results = [
                {"status": True, "msg": "签到成功", "points": 500,
                 "username": "a***", "retries": 0, "already_done": False},
                {"status": False, "msg": "验证码校验失败", "points": 0,
                 "username": "b***", "retries": 0, "already_done": False},
            ]
            with patch.object(rainyun, "parse_accounts",
                              return_value=[("user-a", "p1"), ("user-b", "p2")]), \
                 patch.object(rainyun, "_staggered_checkin", side_effect=results):
                overall = rainyun.run_all_accounts()

            self.assertFalse(overall)
            state.assert_not_called()
            with open(result_path, encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["failed_indexes"], [2])
            self.assertEqual(payload["success_count"], 1)
            self.assertFalse(payload["results"][1]["status"])
            with open(output_path, encoding="utf-8") as handle:
                outputs = dict(
                    line.split("=", 1) for line in handle.read().splitlines() if "=" in line
                )
            self.assertEqual(outputs["failed_indexes"], "2")

    @patch.object(rainyun, "cleanup_zombie_processes")
    @patch.object(rainyun, "write_checkin_state", return_value=True)
    def test_single_account_keeps_original_index_and_writes_own_cache_state(self, state, _cleanup):
        with tempfile.TemporaryDirectory() as tmp:
            result_path = os.path.join(tmp, "result-2.json")
            os.environ["ACCOUNT_RESULT_PATH"] = result_path
            os.environ["CHECKIN_ACCOUNT_INDEX"] = "2"
            success = {
                "status": True, "msg": "签到成功", "points": 500,
                "username": "b***", "retries": 0, "already_done": False,
            }
            with patch.object(rainyun, "parse_accounts",
                              return_value=[("user-a", "p1"), ("user-b", "p2")]), \
                 patch.object(rainyun, "_staggered_checkin", return_value=success) as task:
                overall = rainyun.run_all_accounts()

            self.assertTrue(overall)
            self.assertEqual(task.call_args.args[:2], ("user-b", "p2"))
            state.assert_called_once()
            self.assertTrue(state.call_args.args[0])
            with open(result_path, encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["account_index"], 2)
            self.assertEqual(payload["results"][0]["username"], "b***")


class WorkflowIsolationStaticTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (Path(PROJECT_ROOT) / ".github/workflows/rainyun-sign.yml").read_text(
            encoding="utf-8")

    def test_each_account_uses_fresh_matrix_job_and_account_scoped_cache(self):
        self.assertIn("matrix: ${{ fromJSON(needs.prepare.outputs.matrix) }}", self.workflow)
        self.assertIn("fail-fast: false", self.workflow)
        self.assertIn("CHECKIN_ACCOUNT_INDEX: ${{ matrix.index }}", self.workflow)
        self.assertIn("matrix.account_key", self.workflow)
        self.assertIn("xvfb-run -a -s \"-screen 0 1280x1024x24\" python rainyun.py", self.workflow)
        self.assertNotIn("CHECKIN_ACCOUNT_INDEX: ${{ inputs.account_index }}", self.workflow)

    def test_retry_triggers_new_workflow_with_repository_context(self):
        self.assertIn('--repo "${{ github.repository }}" --ref main', self.workflow)
        self.assertIn('-f retry_indexes="${RETRY_INDEXES}"', self.workflow)
        self.assertIn("-f notify=true -f is_retry=true", self.workflow)
        self.assertIn("needs.collect.outputs.failed_count", self.workflow)
        self.assertIn("retry_indexes:", self.workflow)
        # 手动调试默认 notify=false 时不得自动启动会开启通知的补跑。
        self.assertIn("github.event.inputs.notify == 'true'", self.workflow)
        self.assertIn("github.event_name == 'schedule'", self.workflow)

    def test_partial_results_are_aggregated_and_notifications_are_consolidated(self):
        self.assertRegex(self.workflow, r"actions/upload-artifact@[0-9a-f]{40}")
        self.assertRegex(self.workflow, r"actions/download-artifact@[0-9a-f]{40}")
        self.assertIn("ci_accounts.py aggregate", self.workflow)
        self.assertIn("ci_accounts.py report", self.workflow)
        self.assertGreaterEqual(self.workflow.count('NOTIFY_ENABLED: "false"'), 1)

    def test_actionable_config_paths_and_no_cookie_cache(self):
        self.assertIn('CHROMEDRIVER_PATH: "/usr/bin/chromedriver"', self.workflow)
        self.assertIn('COOKIE_PERSISTENCE: "false"', self.workflow)
        self.assertNotIn("rainyun-cookie", self.workflow)
        self.assertNotIn("temp/cookies", self.workflow)
        self.assertNotIn("actions: write  # 允许清理本账号旧缓存", self.workflow)
        self.assertNotIn("liskin/gh-workflow-keepalive", self.workflow)
        self.assertIn("early-failure-notify", self.workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
