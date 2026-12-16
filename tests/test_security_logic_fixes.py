# -*- coding: utf-8 -*-
"""安全、隐私与边界修复回归；全部使用 mock 和临时目录，不访问真实网络。"""

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ci_accounts  # noqa: E402
import ICR  # noqa: E402
import notify  # noqa: E402
import rainyun  # noqa: E402

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CookieSecurityTests(unittest.TestCase):
    def test_actions_persistence_disabled_writes_nothing(self):
        driver = MagicMock()
        driver.get_cookies.return_value = [{"name": "sid", "value": "placeholder"}]
        with tempfile.TemporaryDirectory() as tmp:
            cookie_dir = os.path.join(tmp, "cookies")
            with patch.object(rainyun, "COOKIE_DIR", cookie_dir), \
                 patch.object(rainyun, "COOKIE_KEY_PATH", os.path.join(tmp, "cookie.key")), \
                 patch.dict(os.environ, {"COOKIE_PERSISTENCE": "false", "COOKIE_ENCRYPTION_KEY": ""}):
                rainyun.save_cookies(driver, "user")
                self.assertFalse(os.path.exists(cookie_dir))
                self.assertFalse(rainyun.load_cookies(driver, "user"))
                driver.get.assert_not_called()

    def test_legacy_plaintext_cookie_migrates_to_authenticated_cipher(self):
        driver = MagicMock()
        driver.get.return_value = None
        with tempfile.TemporaryDirectory() as tmp:
            cookie_dir = os.path.join(tmp, "cookies")
            key_path = os.path.join(tmp, "cookie.key")
            with patch.object(rainyun, "COOKIE_DIR", cookie_dir), \
                 patch.object(rainyun, "COOKIE_KEY_PATH", key_path), \
                 patch.object(rainyun.time, "sleep"), \
                 patch.dict(os.environ, {"COOKIE_PERSISTENCE": "true", "COOKIE_ENCRYPTION_KEY": ""}):
                os.makedirs(cookie_dir)
                path = rainyun._cookie_path_for("user")
                Path(path).write_text(json.dumps([{"name": "sid", "value": "legacy-secret"}]), encoding="utf-8")
                self.assertTrue(rainyun.load_cookies(driver, "user"))
                raw = Path(path).read_bytes()
                self.assertNotIn(b"legacy-secret", raw)
                self.assertEqual(driver.add_cookie.call_count, 1)
                self.assertEqual(json.loads(rainyun._cookie_cipher().decrypt(raw)), [{"name": "sid", "value": "legacy-secret"}])

    def test_legacy_hash_filename_migrates_to_hmac_and_removes_old_file(self):
        driver = MagicMock()
        with tempfile.TemporaryDirectory() as tmp:
            cookie_dir = os.path.join(tmp, "cookies")
            os.makedirs(cookie_dir)
            old_path = os.path.join(
                cookie_dir,
                __import__("hashlib").sha256(b"user").hexdigest()[:16] + ".json")
            Path(old_path).write_text(
                json.dumps([{"name": "sid", "value": "legacy-secret"}]),
                encoding="utf-8")
            with patch.object(rainyun, "COOKIE_DIR", cookie_dir), \
                 patch.object(rainyun, "COOKIE_KEY_PATH", os.path.join(tmp, "cookie.key")), \
                 patch.object(rainyun.time, "sleep"), \
                 patch.dict(os.environ, {"COOKIE_PERSISTENCE": "true", "COOKIE_ENCRYPTION_KEY": ""}):
                self.assertTrue(rainyun.load_cookies(driver, "user"))
                new_path = rainyun._cookie_path_for("user")
                self.assertFalse(os.path.exists(old_path))
                self.assertTrue(os.path.exists(new_path))
                self.assertNotIn(b"legacy-secret", Path(new_path).read_bytes())


class NotifySecurityContractTests(unittest.TestCase):
    def setUp(self):
        self.saved = notify.push_config
        self.addCleanup(setattr, notify, "push_config", self.saved)

    def test_business_failure_is_not_reported_as_success(self):
        notify.push_config = {"BARK_PUSH": "placeholder", "HITOKOTO": "false"}
        response = MagicMock()
        response.json.return_value = {"code": 400}
        with patch.object(notify.requests, "post", return_value=response):
            self.assertEqual(notify.send("title", "content"), "failed")

    def test_http_bark_and_custom_webhook_are_rejected(self):
        notify.push_config = {"BARK_PUSH": "http://example.invalid/device", "HITOKOTO": "false"}
        with patch.object(notify.requests, "post") as post:
            self.assertEqual(notify.send("title", "content"), "failed")
            post.assert_not_called()
        notify.push_config = {
            "WEBHOOK_URL": "http://example.invalid/hook", "WEBHOOK_METHOD": "POST",
            "WEBHOOK_BODY": '{"text":"$title $content"}', "WEBHOOK_CONTENT_TYPE": "application/json",
            "HITOKOTO": "false",
        }
        with patch.object(notify.requests, "request") as request:
            self.assertEqual(notify.send("title", "content"), "failed")
            request.assert_not_called()

    def test_pushplus_uses_https_only_even_on_business_failure(self):
        notify.push_config = {"PUSH_PLUS_TOKEN": "placeholder", "HITOKOTO": "false"}
        response = MagicMock()
        response.json.return_value = {"code": 500}
        with patch.object(notify.requests, "post", return_value=response) as post:
            self.assertEqual(notify.send("title", "content"), "failed")
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertTrue(call.kwargs["url"].startswith("https://"))

    def test_smtp_requires_verified_tls_for_all_boolean_forms(self):
        base = {
            "SMTP_SERVER": "smtp.example.invalid", "SMTP_EMAIL": "placeholder@example.com",
            "SMTP_PASSWORD": "placeholder-value", "SMTP_NAME": "name", "HITOKOTO": "false",
        }
        for raw in (True, "true", "True", "1", "yes"):
            with self.subTest(raw=raw):
                notify.push_config = dict(base, SMTP_SSL=raw)
                server = MagicMock()
                with patch.object(notify.smtplib, "SMTP_SSL", return_value=server) as ssl_ctor, \
                     patch.object(notify.smtplib, "SMTP", side_effect=AssertionError("must not plain")):
                    self.assertTrue(notify.smtp("标题", "内容"))
                context = ssl_ctor.call_args.kwargs["context"]
                self.assertTrue(context.check_hostname)
                self.assertGreater(context.verify_mode, 0)
        notify.push_config = dict(base, SMTP_SSL="false")
        server = MagicMock()
        server.has_extn.return_value = True
        with patch.object(notify.smtplib, "SMTP", return_value=server) as plain_ctor, \
             patch.object(notify.smtplib, "SMTP_SSL", side_effect=AssertionError("must not implicit ssl")):
            self.assertTrue(notify.smtp("标题", "内容"))
        context = server.starttls.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertGreater(context.verify_mode, 0)

    def test_custom_json_body_and_placeholder_validation(self):
        notify.push_config = {
            "WEBHOOK_URL": "https://example.invalid/hook", "WEBHOOK_METHOD": "POST",
            "WEBHOOK_BODY": '{"text":"$title | $content"}', "WEBHOOK_CONTENT_TYPE": "application/json",
            "HITOKOTO": "false",
        }
        response = MagicMock(status_code=200)
        with patch.object(notify.requests, "request", return_value=response) as request:
            self.assertTrue(notify.custom_notify("标题", "内容"))
            body = json.loads(request.call_args.kwargs["data"])
            self.assertIn("标题", body["text"])
            self.assertIn("内容", body["text"])
        notify.push_config["WEBHOOK_BODY"] = '{"text":"$title"}'
        with patch.object(notify.requests, "request") as request:
            self.assertFalse(notify.custom_notify("标题", "内容"))
            request.assert_not_called()

    def test_wecom_app_rejects_invalid_length_without_index_error(self):
        notify.push_config = {"QYWX_AM": "a,b,c", "HITOKOTO": "false"}
        with patch.object(notify, "WeCom", side_effect=AssertionError("should not construct")):
            self.assertFalse(notify.wecom_app("标题", "内容"))


class LogicBoundaryTests(unittest.TestCase):
    def test_malformed_nan_points_fails_single_result_without_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "result-1.json").write_text(
                '{"account_index":1,"results":[{"status":true,"username":"u",'
                '"msg":"ok","points":NaN,"already_done":false}]}', encoding="utf-8")
            summary = ci_accounts.aggregate_results(tmp, expected_count=1)
        self.assertEqual(summary["failed_count"], 1)
        self.assertEqual(summary["failed_indexes"], [1])

    def test_zero_retry_reports_zero_and_single_attempt(self):
        failure = {"status": False, "msg": "fail", "points": 0, "username": "u***",
                   "retries": 0, "already_done": False}
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {
                 "RAINYUN_USER": "u", "RAINYUN_PASS": "p", "MAX_RETRIES": "0",
                 "MAX_WORKERS": "1", "MAX_DELAY": "0", "NOTIFY_ENABLED": "false",
                 "ACCOUNT_RESULT_PATH": os.path.join(tmp, "result-1.json"),
             }), patch.object(rainyun, "parse_accounts", return_value=[("u", "p")]), \
             patch.object(rainyun, "_staggered_checkin", return_value=failure) as task, \
             patch.object(rainyun, "cleanup_zombie_processes"):
            self.assertFalse(rainyun.run_all_accounts())
            payload = json.loads(Path(tmp, "result-1.json").read_text(encoding="utf-8"))
        self.assertEqual(task.call_count, 1)
        self.assertEqual(payload["results"][0]["retries"], 0)

    def _run_claimed_checkin(self):
        driver = MagicMock()
        driver.current_url = "https://app.rainyun.com/account/reward/earn"
        driver.get_log.side_effect = lambda name: []
        elements = {
            rainyun.NEW_STATUS_CSS: SimpleNamespace(text="已领取 500 积分"),
            rainyun.NEW_TITLE_CSS: SimpleNamespace(text="今日已签到"),
            rainyun.NEW_TASK_CSS: SimpleNamespace(text="每日签到 已完成"),
        }
        driver.find_element.side_effect = lambda by, selector: elements.get(selector, SimpleNamespace(text=""))
        earn = MagicMock()
        earn.text = "每日签到 去签到"
        reward = MagicMock()
        modules = {
            "webdriver": MagicMock(), "ActionChains": MagicMock(), "Options": MagicMock(),
            "Service": MagicMock(), "WebDriver": MagicMock(), "By": MagicMock(), "EC": MagicMock(),
            "WebDriverWait": MagicMock(), "TimeoutException": RuntimeError,
        }
        with patch.object(rainyun, "import_selenium_modules", return_value=modules), \
             patch.object(rainyun, "init_selenium", return_value=driver), \
             patch.object(rainyun, "check_rainyun_blocked", return_value=False), \
             patch.object(rainyun, "load_cookies", return_value=False), \
             patch.object(rainyun, "locate_checkin_task", return_value=(earn, True)), \
             patch.object(rainyun, "pick_reward_button", return_value=(reward, True)), \
             patch.object(rainyun, "click_cap_trigger", return_value=True), \
             patch.object(rainyun, "wait_captcha_or_modal", return_value="none"), \
             patch.object(rainyun, "read_points", side_effect=[1000, 1500]), \
             patch.object(rainyun, "dump_page_hints"), \
             patch.object(rainyun.time, "sleep"):
            return rainyun.run_checkin("user", "password")

    def test_new_claim_with_done_title_is_not_marked_already_done(self):
        result = self._run_claimed_checkin()
        self.assertTrue(result["status"])
        self.assertFalse(result["already_done"])

    def test_http_400_rechecks_points_before_failing(self):
        driver = MagicMock()
        driver.current_url = "https://app.rainyun.com/account/reward/earn"
        elements = {
            rainyun.NEW_STATUS_CSS: SimpleNamespace(text="每天可任选一种奖励"),
            rainyun.NEW_TITLE_CSS: SimpleNamespace(text="每日签到"),
            rainyun.NEW_TASK_CSS: SimpleNamespace(text="每日签到 去签到"),
        }
        driver.find_element.side_effect = lambda by, selector: elements.get(selector, SimpleNamespace(text=""))
        driver.find_elements.return_value = []
        request_event = {"message": {"method": "Network.requestWillBeSent", "params": {
            "requestId": "placeholder-request", "request": {
                "method": "POST", "url": "https://api.example.invalid/user/reward/tasks"}}}}
        response_event = {"message": {"method": "Network.responseReceived", "params": {
            "requestId": "placeholder-request", "response": {
                "status": 400, "url": "https://api.example.invalid/user/reward/tasks"}}}}
        logs = [{"message": json.dumps(event)} for event in (request_event, response_event)]
        driver.get_log.side_effect = lambda name: logs if name == "performance" else []
        driver.execute_cdp_cmd.return_value = {"body": json.dumps({"error": "验证码校验失败"})}
        earn = MagicMock()
        earn.text = "每日签到 去签到"
        modules = {
            "webdriver": MagicMock(), "ActionChains": MagicMock(), "Options": MagicMock(),
            "Service": MagicMock(), "WebDriver": MagicMock(), "By": MagicMock(), "EC": MagicMock(),
            "WebDriverWait": MagicMock(), "TimeoutException": RuntimeError,
        }
        with patch.object(rainyun, "import_selenium_modules", return_value=modules), \
             patch.object(rainyun, "init_selenium", return_value=driver), \
             patch.object(rainyun, "check_rainyun_blocked", return_value=False), \
             patch.object(rainyun, "load_cookies", return_value=False), \
             patch.object(rainyun, "locate_checkin_task", return_value=(earn, True)), \
             patch.object(rainyun, "pick_reward_button", return_value=(MagicMock(), True)), \
             patch.object(rainyun, "click_cap_trigger", return_value=True), \
             patch.object(rainyun, "wait_captcha_or_modal", return_value="none"), \
             patch.object(rainyun, "read_points", side_effect=[1000, 1500, 1500]), \
             patch.object(rainyun, "dump_page_hints"), \
             patch.object(rainyun.time, "sleep"):
            result = rainyun.run_checkin("user", "password")
        self.assertTrue(result["status"])
        self.assertFalse(result["already_done"])

    def test_log_helpers_strip_sensitive_url_and_text(self):
        safe_url = rainyun._safe_url_for_log("https://user:secret@example.com/path?token=secret#frag")
        self.assertEqual(safe_url, "https://example.com/...")
        self.assertNotIn("secret", safe_url)
        self.assertNotIn("/path", safe_url)
        text = rainyun._sanitize_log_text("mail a@example.com phone 13800138000 token AbCdEfGhIjKlMnOpQrStUvWx")
        self.assertNotIn("13800138000", text)
        self.assertNotIn("AbCdEfGhIjKlMnOpQrStUvWx", text)
        self.assertNotIn("a@example.com", text)

    def test_degenerate_contours_are_ignored(self):
        with patch.object(ICR.cv2, "findContours", return_value=([object()], None)), \
             patch.object(ICR.cv2, "boundingRect", return_value=(0, 0, 0, 10)):
            self.assertEqual(ICR.extract_black_regions(MagicMock(), min_area=0), [])

    def test_all_workflow_actions_are_pinned_to_commit_sha(self):
        for name in ("rainyun-sign.yml", "keepalive.yml"):
            text = Path(PROJECT_ROOT, ".github/workflows", name).read_text(encoding="utf-8")
            refs = re.findall(r"uses:\s*([^@\s]+)@([^\s#]+)", text)
            self.assertTrue(refs)
            for action, ref in refs:
                self.assertRegex(ref, r"^[0-9a-f]{40}$", f"{name}: {action}")


class SecondOrderScanFixTests(unittest.TestCase):
    def setUp(self):
        self.saved = notify.push_config
        self.addCleanup(setattr, notify, "push_config", self.saved)

    def test_custom_json_placeholders_cannot_break_out_of_string_values(self):
        notify.push_config = {
            "WEBHOOK_URL": "https://example.invalid/hook", "WEBHOOK_METHOD": "POST",
            "WEBHOOK_BODY": '{"text":"$title | $content","to":"fixed"}',
            "WEBHOOK_CONTENT_TYPE": "application/json", "HITOKOTO": "false",
        }
        title = 't","to":"attacker","injected":"$content'
        content = 'line1\nline2 "quoted" $title'
        response = MagicMock(status_code=200)
        with patch.object(notify.requests, "request", return_value=response) as request:
            self.assertTrue(notify.custom_notify(title, content))
            body = json.loads(request.call_args.kwargs["data"])
        self.assertEqual(body["to"], "fixed")
        self.assertIn(title, body["text"])
        self.assertIn(content, body["text"])
        self.assertNotIn("attacker", body.get("to", ""))
        self.assertNotIn("injected", body)

    def test_custom_json_placeholder_only_in_key_is_rejected(self):
        notify.push_config = {
            "WEBHOOK_URL": "https://example.invalid/hook", "WEBHOOK_METHOD": "POST",
            "WEBHOOK_BODY": '{"$title":"$content"}', "WEBHOOK_CONTENT_TYPE": "application/json",
        }
        with patch.object(notify.requests, "request") as request:
            self.assertFalse(notify.custom_notify("标题", "内容"))
            request.assert_not_called()

    def test_configurable_notification_endpoints_reject_http(self):
        cases = [
            (notify.gotify, {"GOTIFY_URL": "http://example.invalid", "GOTIFY_TOKEN": "x"}),
            (notify.go_cqhttp, {"GOBOT_URL": "http://example.invalid", "GOBOT_QQ": "x"}),
            (notify.pushdeer, {"DEER_KEY": "x", "DEER_URL": "http://example.invalid"}),
            (notify.wecom_app, {"QYWX_AM": "a,b,c,d", "QYWX_ORIGIN": "http://example.invalid"}),
            (notify.wecom_bot, {"QYWX_KEY": "x", "QYWX_ORIGIN": "http://example.invalid"}),
            (notify.pushme, {"PUSHME_KEY": "x", "PUSHME_URL": "http://example.invalid"}),
            (notify.chronocat, {"CHRONOCAT_URL": "http://example.invalid", "CHRONOCAT_QQ": "user_id=1",
                                "CHRONOCAT_TOKEN": "x"}),
            (notify.ntfy, {"NTFY_TOPIC": "topic", "NTFY_URL": "http://example.invalid"}),
        ]
        for mode, config in cases:
            with self.subTest(mode=mode.__name__):
                notify.push_config = dict(config, HITOKOTO="false")
                with patch.object(notify.requests, "post") as post, \
                     patch.object(notify.requests, "get") as get:
                    self.assertFalse(mode("标题", "内容"))
                    post.assert_not_called()
                    get.assert_not_called()

    def test_telegram_proxy_uses_tls_and_encodes_credentials(self):
        self.assertIn("TG_PROXY_SCHEME", notify.push_config)
        notify.push_config = {
            "TG_BOT_TOKEN": "placeholder", "TG_USER_ID": "placeholder",
            "TG_PROXY_HOST": "proxy.example.invalid", "TG_PROXY_PORT": "8443",
            "TG_PROXY_AUTH": "user:p@ss", "HITOKOTO": "false",
        }
        response = MagicMock()
        response.json.return_value = {"ok": True}
        with patch.object(notify.requests, "post", return_value=response) as post:
            self.assertTrue(notify.telegram_bot("标题", "内容"))
        proxy = post.call_args.kwargs["proxies"]["https"]
        self.assertTrue(proxy.startswith("https://user:p%40ss@proxy.example.invalid:8443"))
        notify.push_config = {
            "TG_BOT_TOKEN": "placeholder", "TG_USER_ID": "placeholder",
            "TG_PROXY_HOST": "proxy.example.invalid", "TG_PROXY_PORT": "8443",
            "TG_PROXY_SCHEME": "http", "HITOKOTO": "false",
        }
        with patch.object(notify.requests, "post") as post:
            self.assertFalse(notify.telegram_bot("标题", "内容"))
            post.assert_not_called()

    def test_embedded_credentials_are_redacted_in_json_string_values(self):
        body = json.dumps({"message": "failed cap_token=secretTokenValue123; Authorization: Bearer abc.def-456"})
        sanitized = rainyun.sanitize_response_snippet(body)
        self.assertNotIn("secretTokenValue123", sanitized)
        self.assertNotIn("abc.def-456", sanitized)
        self.assertIn("已脱敏", sanitized)

    def test_captcha_url_validation_blocks_private_and_untrusted_targets(self):
        public_ip = "93.184.216.34"
        infos = [(rainyun.socket.AF_INET, rainyun.socket.SOCK_STREAM, 6, "", (public_ip, 443))]
        with patch.object(rainyun.socket, "getaddrinfo", return_value=infos):
            host, pinned, _parts = rainyun._validate_public_image_url(
                "https://img.rainyun.com/captcha?token=placeholder")
        self.assertEqual((host, pinned), ("img.rainyun.com", public_ip))
        private_infos = [(rainyun.socket.AF_INET, rainyun.socket.SOCK_STREAM,
                          6, "", ("127.0.0.1", 443))]
        with patch.object(rainyun.socket, "getaddrinfo", return_value=private_infos):
            with self.assertRaises(ValueError):
                rainyun._validate_public_image_url("https://img.rainyun.com/captcha")
        for bad in ("http://img.rainyun.com/x", "https://evil.example/x",
                    "https://user:pass@img.rainyun.com/x", "https://img.rainyun.com:8443/x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rainyun._validate_public_image_url(bad)

    def test_captcha_redirect_to_http_is_blocked_before_second_connection(self):
        redirect_response = MagicMock(status=302)
        redirect_response.getheader.return_value = "http://img.rainyun.com/next"
        connection = MagicMock()
        connection.getresponse.return_value = redirect_response
        infos = [(rainyun.socket.AF_INET, rainyun.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch.object(rainyun.socket, "getaddrinfo", return_value=infos), \
             patch.object(rainyun, "_PinnedHTTPSConnection", return_value=connection) as connection_cls:
            with self.assertRaises(ValueError):
                rainyun._download_public_image("https://img.rainyun.com/first")
        self.assertEqual(connection_cls.call_count, 1)

    def test_keepalive_bark_rejects_http_and_public_cache_key_uses_secret(self):
        keepalive = Path(PROJECT_ROOT, ".github/workflows/keepalive.yml").read_text(encoding="utf-8")
        self.assertIn('http://*) echo "Bark 仅允许 HTTPS，跳过"', keepalive)
        workflow = Path(PROJECT_ROOT, ".github/workflows/rainyun-sign.yml").read_text(encoding="utf-8")
        self.assertIn("ACCOUNT_KEY_SECRET: ${{ secrets.ACCOUNT_KEY_SECRET }}", workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
