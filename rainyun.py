import logging
import os
import random
import time
import sys
import threading
import json
import hashlib
import hmac
import http.client
import ipaddress
import re
import shutil
import socket
import ssl
import subprocess
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

# 模块级 logger：原先仅在 __main__ 中赋值，模块级函数引用会导致 NameError，
# 也使本模块无法被导入复用或测试（实测 parse_accounts() 即触发 NameError）
logger = logging.getLogger(__name__)

# 路径常量：统一以脚本所在目录为基准，避免依赖当前工作目录。
# 从其他目录启动脚本时，Cookie/状态文件仍落在项目内，与工作流缓存路径一致。
# 必须定义在使用它们的函数之前，避免出现「运行时才解析名字」的隐式依赖。
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMP_DIR = os.path.join(BASE_DIR, "temp")
COOKIE_DIR = os.path.join(TEMP_DIR, "cookies")
COOKIE_KEY_PATH = os.path.join(TEMP_DIR, "cookie.key")
NOTIFY_MARKER = os.path.join(BASE_DIR, ".notify_sent")

def _safe_int_value(value, default, name="", min_value=None):
    """整数解析失败或低于下界时回退默认值，避免误配置导致整轮签到崩溃。

    min_value 用于拦截「能解析但语义非法」的值，例如 MAX_WORKERS=0 会让
    ThreadPoolExecutor 抛错、MAX_RETRIES=-1 会让重试循环一次都不执行。
    """
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        if value not in (None, ""):
            logger.warning(f"配置 {name}={value!r} 无效，使用默认值 {default}")
        return default
    if min_value is not None and parsed < min_value:
        logger.warning(f"配置 {name}={parsed} 小于允许下限 {min_value}，使用默认值 {default}")
        return default
    return parsed

def _safe_int_env(env_name, default, min_value=None):
    return _safe_int_value(os.getenv(env_name), default, env_name, min_value)


def beijing_today():
    """返回北京时间的今日日期字符串（YYYY-MM-DD）。

    cron 以 UTC 计算，而签到归属按北京时间，缓存判定必须用同一时区口径。
    """
    return (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")


def write_checkin_state(date_str, path=None):
    """写入签到成功日期，供 workflow 跨运行去重读取。返回是否写入成功。

    失败只告警不抛错：状态缺失只会让下一时段重复跑一次，不应影响签到结论。
    """
    target = path or os.path.join(TEMP_DIR, "checkin-state.txt")
    try:
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, "w", encoding="utf-8") as state_file:
            state_file.write(date_str)
        return True
    except Exception as state_error:
        logger.warning(f"写入签到状态失败: {state_error}")
        return False


def write_account_result(path, payload):
    """原子写入本账号执行结果供 CI 汇总；失败只告警，不改变签到结论。"""
    if not path:
        return False
    temp_path = f"{path}.{os.getpid()}.tmp"
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(temp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)
        return True
    except Exception as result_error:
        logger.warning(f"写入账号结果文件失败: {type(result_error).__name__}")
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        return False


def should_skip_notify(final_results, failed_count, total, notify_enabled=True,
                       notify_only_failure=False):
    """判断本轮是否跳过通知，返回 (skip, reason)。

    抽成纯函数便于单测。重复触发（手动重跑或定时补触发）时，若全部账号
    此前已签到（未真正领取），应跳过重复推送，避免一天收到多条内容相同的通知。
    """
    if not notify_enabled:
        return True, "已按输入关闭通知（NOTIFY_ENABLED=false）"
    if notify_only_failure and failed_count == 0:
        return True, "所有账号签到成功，跳过推送通知（NOTIFY_ONLY_FAILURE=true）"
    already_done_count = len([r for r in final_results if r and r.get('already_done')])
    if failed_count == 0 and already_done_count == total:
        return True, "本次全部账号均为「今日已签到」，跳过重复推送"
    return False, ""

# 模块级配置（供导入复用与测试；语义与原 __main__ 定义保持一致）
timeout = _safe_int_env("TIMEOUT", 15000, min_value=1000) // 1000   # 等待超时（TIMEOUT 原以毫秒配置）
debug = os.getenv("DEBUG", "false").lower() == "true"
# 平台判定：显式 LINUX_MODE 优先；未设置时按实际平台判断。
# 此前默认 true，导致 Windows 本地运行也会被强制加 --headless，
# 与 README 宣称的「支持本地运行」不符。
_linux_env = os.getenv("LINUX_MODE")
if _linux_env is not None:
    # 显式设置优先，不再被 /.dockerenv 覆盖（原先容器内设 false 也会被判为 Linux）
    linux = _linux_env.strip().lower() == "true"
else:
    linux = sys.platform.startswith("linux") or os.path.exists("/.dockerenv")
user = os.getenv("RAINYUN_USER", "").split("|")[0]
pwd = os.getenv("RAINYUN_PASS", "").split("|")[0]

selenium_modules = None
# 并发账号会同时调用 import_selenium_modules，需串行化避免重复导入
_selenium_lock = threading.Lock()

# 通知发送是否失败：供 __main__ 判断是否以非零退出，触发工作流兜底通知
notification_failed = False


def import_selenium_modules():
    global selenium_modules
    # 双重检查加锁：并发账号同时首次调用时只导入一次
    if selenium_modules is None:
        with _selenium_lock:
            if selenium_modules is None:
                from selenium import webdriver
                from selenium.webdriver import ActionChains
                from selenium.webdriver.chrome.options import Options
                from selenium.webdriver.chrome.service import Service
                from selenium.webdriver.chrome.webdriver import WebDriver
                from selenium.webdriver.common.by import By
                from selenium.webdriver.support import expected_conditions as EC
                from selenium.webdriver.support.wait import WebDriverWait
                from selenium.common import TimeoutException

                selenium_modules = {
                    'webdriver': webdriver,
                    'ActionChains': ActionChains,
                    'Options': Options,
                    'Service': Service,
                    'WebDriver': WebDriver,
                    'By': By,
                    'EC': EC,
                    'WebDriverWait': WebDriverWait,
                    'TimeoutException': TimeoutException
                }
    return selenium_modules

def unload_selenium_modules():
    global selenium_modules
    if selenium_modules is not None:
        modules_to_remove = [
            'selenium',
            'selenium.webdriver',
            'selenium.webdriver.chrome',
            'selenium.webdriver.chrome.options',
            'selenium.webdriver.chrome.service',
            'selenium.webdriver.chrome.webdriver',
            'selenium.webdriver.common',
            'selenium.webdriver.common.by',
            'selenium.webdriver.support',
            'selenium.webdriver.support.expected_conditions',
            'selenium.webdriver.support.wait',
            'selenium.common'
        ]
        
        for module in modules_to_remove:
            if module in sys.modules:
                del sys.modules[module]
        
        selenium_modules = None

def setup_sigchld_handler():
    import signal
    
    def sigchld_handler(signum, frame):
        while True:
            try:
                pid, _status = os.waitpid(-1, os.WNOHANG)
                if pid == 0:
                    break
            except ChildProcessError:
                break
            except Exception:
                break
    
    if os.name == 'posix':
        signal.signal(signal.SIGCHLD, sigchld_handler)
        logger.info("已设置子进程自动回收机制")

def cleanup_zombie_processes():
    """历史函数名；仅扫描并告警 chrome/chromedriver 僵尸进程，不强制终止。"""
    try:
        if os.name == 'posix':
            try:
                result = subprocess.run(['pgrep', '-f', 'chrome|chromedriver'], 
                                      capture_output=True, text=True, timeout=5)
                if result.stdout:
                    pids = result.stdout.strip().split('\n')
                    zombie_pids = []

                    for pid in pids:
                        if pid:
                            try:
                                stat_result = subprocess.run(['ps', '-p', pid, '-o', 'stat='],
                                                           capture_output=True, text=True, timeout=2)
                                if 'Z' in stat_result.stdout:
                                    zombie_pids.append(pid)
                            except Exception as stat_error:
                                logger.debug(f"读取进程状态失败: {stat_error}")
                    zombie_count = len(zombie_pids)

                    if zombie_count > 0:
                        # 僵尸进程只能由其父进程 waitpid 回收，脚本无法安全代为处理：
                        # 仅凭 cmdline 含 chrome 无法判断该进程是否属于本项目，
                        # 本地运行时可能误杀用户自己打开的 Chrome。
                        # CI 每次使用全新 runner，本就不需要清理，故只检测不终止。
                        logger.warning(
                            f"检测到 {zombie_count} 个 chrome/chromedriver 僵尸进程；"
                            f"僵尸由父进程回收，脚本不做强制终止以避免误杀其他 Chrome 实例")
            except Exception as cleanup_error:
                logger.debug(f"僵尸进程扫描失败: {cleanup_error}")
    except Exception as e:
        logger.debug(f"僵尸进程清理失败: {e}")

def mask_username(username: str) -> str:
    """日志脱敏：短用户名不再完整暴露（原实现对 ≤6 字符的用户名直接回显全文）。"""
    if not username:
        return "***"
    if len(username) <= 6:
        return f"{username[0]}***"
    return f"{username[:3]}***{username[-3:]}"

def resolve_chromedriver_path(configured="", exists=None, which=None):
    """按显式路径/命令名、优先系统目录的顺序解析 ChromeDriver。

    配置绝对路径时直接验证；配置命令名时经 PATH 解析，不能仅用 os.path.exists
    把命令名误判为不存在。都不可用时返回空串，交由 Selenium Manager。
    """
    exists = exists or os.path.isfile
    which = which or shutil.which
    configured = (configured or "").strip()
    if configured:
        if exists(configured):
            return configured
        resolved = which(configured)
        if resolved:
            return resolved
    for candidate in ("/usr/local/bin/chromedriver", "/usr/bin/chromedriver"):
        if exists(candidate):
            return candidate
    return ""


def init_selenium():
    modules = import_selenium_modules()
    webdriver = modules['webdriver']
    Options = modules['Options']
    Service = modules['Service']
    
    ops = Options()
    ops.add_argument("--no-sandbox")
    ops.add_argument("--disable-dev-shm-usage")
    ops.add_argument("--disable-extensions")
    ops.add_argument("--disable-plugins")
    # 告知 Chrome 不暴露自动化特征（navigator.webdriver 等），
    # 干净模式下不再靠 JS 篡改 webdriver，需要该启动参数
    ops.add_argument("--disable-blink-features=AutomationControlled")
    ops.add_argument("--no-first-run")
    ops.add_argument("--no-default-browser-check")
    # 中文环境与真实浏览器一致，避免语言指纹与 Cap 采集的环境特征冲突
    ops.add_argument("--lang=zh-CN")
    ops.add_argument("--accept-lang=zh-CN,zh")
    # 禁用后台节流：Cap 人机验证的 instrumentation 脚本运行在隐藏 iframe 中，
    # Chrome 会对隐藏页面/iframe 的定时器节流，导致脚本无法在 20 秒内应答，
    # 组件报 Instrumentation timed out。表现为「能点到验证按钮但 PoW 永不完成」，
    # 与是否无头无关，故这四项必须常开。
    ops.add_argument("--disable-background-timer-throttling")
    ops.add_argument("--disable-backgrounding-occluded-windows")
    ops.add_argument("--disable-renderer-backgrounding")
    ops.add_argument("--disable-features=CalculateNativeWinOcclusion")
    
    # 不伪造 UA，也不注入 stealth/指纹脚本。旧 CLEAN_BROWSER=false 的伪装分支
    # 已移除；仅保留 run_checkin 中清理 Selenium cdc_ 标记的最小兼容脚本。
    if os.getenv("CLEAN_BROWSER", "true").strip().lower() in ("0", "false", "no"):
        logger.warning("CLEAN_BROWSER=false 已废弃：仍使用原生 UA 且不注入指纹/令牌钩子")
    logger.info("浏览器环境：使用 Chrome 原生 User-Agent，不伪装指纹或改写网络方法")

    if debug:
        ops.add_experimental_option("detach", True)
    
    # 窗口必须严格小于 Xvfb 屏幕（工作流为 1280x1024）：
    # Cap 会校验 window_exceeds_screen，窗口超出虚拟屏幕时 redeem 会失败。
    _window_size = "1260,900"
    ops.add_argument(f"--window-size={_window_size}")
    logger.info(f"窗口尺寸: {_window_size.replace(',', 'x')}（需小于 Xvfb 屏幕 1280x1024）")

    # 采集浏览器 console 日志：Cap 的 PoW 失败会以 error 事件/console 错误暴露，
    # 此前只能看到「等不到已领取」，无法判断是选择器失配还是 PoW 真正失败
    try:
        # browser：页面 console 报错；performance：网络事件，用于记录 Cap redeem
        # 与签到接口的响应状态——这两处是「solve 已成功但领取没生效」的判定关键，
        # 只看 console 会漏掉（请求成功时不产生 console 输出）
        ops.set_capability("goog:loggingPrefs", {"browser": "ALL", "performance": "ALL"})
    except Exception:
        pass
    
    driver = None
    if linux:
        # 2026-12 起签到需完成 Cap 的 PoW 计算，无头模式下该环节无法完成，
        # 表现为点击 Cap 后一直等不到「已领取」，积分不变。
        # 因此优先用 Xvfb 虚拟显示 + 有头模式（workflow 用 xvfb-run 提供 DISPLAY）；
        # 没有 DISPLAY 时回退无头，避免 Chrome 直接起不来。
        want_headless = os.getenv("HEADLESS", "false").strip().lower() in ("1", "true", "yes")
        has_display = bool(os.environ.get("DISPLAY"))
        if want_headless or not has_display:
            ops.add_argument("--headless")
            if not has_display and not want_headless:
                logger.error(
                    "未检测到 DISPLAY，回退无头模式：Cap PoW 无法完成，签到极可能失败。"
                    "Linux 环境请安装 xvfb 并用 xvfb-run 运行")
        else:
            logger.info(f"使用有头模式运行（DISPLAY={os.environ.get('DISPLAY')}）")
        ops.add_argument("--disable-gpu")
        # 优先使用工作流配置的绝对路径；若配置的是命令名则解析 PATH。
        # 最后才回退系统路径与 Selenium Manager，避免忽略已安装的匹配驱动。
        resolved_driver = resolve_chromedriver_path(
            os.getenv("CHROMEDRIVER_PATH", ""))
        if resolved_driver:
            logger.info(f"使用 ChromeDriver: {resolved_driver}")
            service = Service(resolved_driver)
        else:
            logger.info("使用 Selenium Manager 自动管理 ChromeDriver")
            service = Service()
        driver = webdriver.Chrome(service=service, options=ops)
    else:
        # 非 Linux 平台原先忽略 HEADLESS：显式配置无头时也不生效。
        # 此处与 Linux 分支保持一致，由调用方决定是否无头（无头下 Cap 会失败）。
        if os.getenv("HEADLESS", "false").strip().lower() in ("1", "true", "yes"):
            ops.add_argument("--headless")
            logger.info("按 HEADLESS 配置启用无头模式")
        # 非 Linux 同样尊重显式配置的驱动路径或命令名；未配置时交给 Manager。
        resolved_driver = resolve_chromedriver_path(
            os.getenv("CHROMEDRIVER_PATH", ""))
        if resolved_driver:
            logger.info(f"使用 ChromeDriver: {resolved_driver}")
            service = Service(resolved_driver)
        else:
            logger.info("使用 Selenium Manager 自动管理 ChromeDriver")
            service = Service()
        driver = webdriver.Chrome(service=service, options=ops)

    # 页面加载超时：避免 driver.get 在页面挂起时长时间阻塞（Chromium 默认可达 300 秒）
    try:
        driver.set_page_load_timeout(60)
    except Exception as timeout_error:
        logger.warning(f"设置页面加载超时失败: {timeout_error}")
    return driver

def dismiss_modal_confirm(driver, timeout):
    modules = import_selenium_modules()
    WebDriverWait = modules['WebDriverWait']
    EC = modules['EC']
    By = modules['By']
    TimeoutException = modules['TimeoutException']

    wait = WebDriverWait(driver, min(timeout, 5))
    try:
        confirm = wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, "//footer[contains(@id,'modal') and contains(@id,'footer')]//button[contains(normalize-space(.), '确认')]")
            )
        )
        try:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", confirm)
        except Exception:
            pass
        time.sleep(0.2)
        confirm.click()
        logger.info("已关闭弹窗：确认")
        time.sleep(0.5)
        return True
    except TimeoutException:
        return False
    except Exception:
        try:
            confirm = driver.find_element(By.XPATH, "//button[contains(normalize-space(.), '确认') and contains(@class,'btn')]")
            driver.execute_script("arguments[0].click();", confirm)
            logger.info("已关闭弹窗：确认")
            time.sleep(0.5)
            return True
        except Exception:
            return False

def wait_captcha_or_modal(driver, timeout):
    modules = import_selenium_modules()
    By = modules['By']

    def find_visible_tcaptcha_iframe():
        try:
            iframes = driver.find_elements(By.CSS_SELECTOR, "iframe[id^='tcaptcha_iframe']")
        except Exception:
            return None
        for fr in iframes:
            try:
                if fr.is_displayed() and fr.size.get("width", 0) > 0 and fr.size.get("height", 0) > 0:
                    return fr
            except Exception:
                continue
        return None

    end_time = time.time() + min(timeout, 8)
    while time.time() < end_time:
        if dismiss_modal_confirm(driver, timeout):
            return "modal"
        try:
            iframe = find_visible_tcaptcha_iframe()
            if iframe:
                return "captcha"
        except Exception:
            pass
        time.sleep(0.3)
    return "none"

# 「可点击领取」与「已完成」文案。判定顺序必须是 done 优先：
# 「已签到」包含「签到」，若先判 claim 会导致重复点击。
CLAIM_KEYWORDS = ("领取奖励", "签到")
# 2026-11 改版后签到入口文案变为「去签到 / 已完成」，此处一并纳入，
# 使 classify_checkin_button 同时适配新旧两版结构。
DONE_KEYWORDS = ("已领取", "已签到", "已完成")
# 「需绑定 / 需实名」等不可签到状态：文案里同样含「签到」，若按 claim 处理会
# 点开一个完全不同的弹窗（没有奖励按钮），随后等待超时，日志只剩空异常。
BLOCKED_KEYWORDS = ("需绑定", "未绑定", "需实名", "去实名", "待实名", "需认证")

# ---- 雨云 2026-11 改版后的签到结构 ----
# 每日签到从「领取奖励」<a> 变成独立按钮 button.daily-check-in-task；
# 点击后弹出签到弹窗，需再点「500 积分」才触发 Cap 验证与 PoW 计算。
NEW_TASK_CSS = "button.daily-check-in-task"
NEW_REWARD_CSS = "button.daily-check-in__reward"
NEW_STATUS_CSS = ".daily-check-in__status"
# 弹窗标题：绑定缺失等前置条件只在这里体现（如「签到前需完成绑定」），
# 而 __status 往往仍显示副标题「每天可任选一种奖励」，仅看状态无法区分
NEW_TITLE_CSS = ".daily-check-in__title"

# 2026-12 实测：同一 runner 后续账号的 redeem 可能返回成功，但前端签到请求
# 仍拿到 HTTP 400（兜底响应 code=10004 验证码校验失败）。因此不再向页面注入
# fetch 钩子或重放同一个 token：独立账号由全新 runner 执行，失败后交由 CI 补跑。
# 这里只通过 CDP 读取失败响应体，既不增加页面全局属性，也不记录 token 原文。
_SENSITIVE_FIELD_RE = re.compile(
    r"token|session|cookie|pass(?:word)?|secret|authorization", re.IGNORECASE)
_SENSITIVE_TEXT_RE = re.compile(
    r"(?i)((?:cap_)?token|session|cookie|password|secret|authorization)"
    r"(\s*[=:]\s*)(\"[^\"]*\"|[^\s,;&\"'}]+)")
_BEARER_TEXT_RE = re.compile(
    r"(?i)(authorization\s*[:=]\s*bearer\s+)([A-Za-z0-9._~+/=-]+)")


def _redact_sensitive_string(value):
    # 先处理 "Authorization: Bearer <token>"，避免只脱敏 Bearer 一词而漏掉令牌。
    text = _BEARER_TEXT_RE.sub(r"\1[已脱敏]", str(value))
    return _SENSITIVE_TEXT_RE.sub(r"\1\2[已脱敏]", text)


# Selenium ChromeDriver 会向页面注入 cdc_ / $cdc_ 标记，Cap 会据此判定自动化。
# 只保留这一项最小的兼容清理：不伪装 UA/指纹，不改写 fetch、Canvas、Audio，
# 不采集或重放 token。网络响应统一通过 CDP/performance 读取。
_CDC_CLEANUP_JS = """
(function () {
  function clean() {
    try {
      Object.keys(window).forEach(function (k) {
        if (k.indexOf('cdc_') === 0 || k.indexOf('$cdc_') === 0) {
          try { delete window[k]; } catch (e) {}
        }
      });
    } catch (e) {}
    try {
      Object.keys(document).forEach(function (k) {
        if (k.indexOf('cdc_') === 0 || k.indexOf('$cdc_') === 0) {
          try { delete document[k]; } catch (e) {}
        }
      });
    } catch (e) {}
  }
  clean();
  setTimeout(clean, 0);
  setTimeout(clean, 100);
  setInterval(clean, 500);
  document.addEventListener('DOMContentLoaded', clean);
})();
"""


def extract_checkin_api_rejections(performance_entries):
    """从 performance 日志提取 POST /user/reward/tasks 的 4xx/5xx 响应。

    不依赖页面脚本或 window 属性；GET/OPTIONS 以及其它接口一律忽略。
    """
    request_methods = {}
    rejections = []
    for entry in performance_entries or []:
        try:
            message = entry.get("message") or ""
            payload = json.loads(message)
            event = payload.get("message") or {}
            method = event.get("method")
            params = event.get("params") or {}
            request_id = params.get("requestId") or ""
            if not request_id:
                continue
            if method == "Network.requestWillBeSent":
                request = (params.get("request") or {})
                request_methods[request_id] = str(request.get("method") or "").upper()
                continue
            if method != "Network.responseReceived":
                continue
            response = params.get("response") or {}
            url = str(response.get("url") or "")
            try:
                status = int(response.get("status") or 0)
            except (TypeError, ValueError):
                continue
            if status < 400 or "/user/reward/tasks" not in url:
                continue
            request_method = request_methods.get(request_id)
            if request_method and request_method != "POST":
                continue
            rejections.append({
                "request_id": request_id,
                "status": status,
                "url": url[:160],
            })
        except Exception:
            continue
    return rejections


def _redact_sensitive_json(value):
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            if _SENSITIVE_FIELD_RE.search(str(key)):
                redacted[key] = "[已脱敏]"
            else:
                redacted[key] = _redact_sensitive_json(item)
        return redacted
    if isinstance(value, list):
        return [_redact_sensitive_json(item) for item in value]
    if isinstance(value, str):
        # 错误消息字段常嵌入 "cap_token=..." 或 Bearer 凭据，必须按内容脱敏，
        # 不能只依赖字段名包含 token/session。
        return _redact_sensitive_string(value)
    return value


def sanitize_response_snippet(body, max_chars=220):
    """把响应体压缩为单行诊断文本，并脱敏任何 token/session/cookie 字段。"""
    if body is None:
        return ""
    text = str(body)
    try:
        parsed = json.loads(text)
        text = json.dumps(_redact_sensitive_json(parsed), ensure_ascii=False,
                          separators=(",", ":"))
    except (TypeError, ValueError):
        text = _redact_sensitive_string(text)
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()
    return text[:max_chars]


def read_checkin_rejection_body(driver, request_id):
    """通过 CDP 读取拒绝响应体；失败只返回空字符串，不影响主流程。"""
    try:
        response = driver.execute_cdp_cmd(
            "Network.getResponseBody", {"requestId": request_id}) or {}
        body = response.get("body") or ""
        if response.get("base64Encoded"):
            import base64
            body = base64.b64decode(body).decode("utf-8", errors="replace")
        return sanitize_response_snippet(body)
    except Exception as error:
        logger.debug(f"读取签到拒绝响应体失败: {type(error).__name__}")
        return ""

# 匹配「500 积分 / 500分」；负向后顾同时排除数字、逗号与小数点，
# 避免把「1,500 积分」「1.500 积分」这类其它档位误判为目标奖励
REWARD_PATTERN = re.compile(r"(?<![\d.,])500\s*(?:积分|分)")

def classify_checkin_button(text):
    """把按钮文案归类为 claim / done / blocked / empty / unknown。

    原实现只在文案精确等于「领取奖励」时点击，其余（含空字符串）一律当作
    「今日已签到」并返回成功，造成假成功：按钮改成「签到」「立即领取奖励」
    或文本为空时，账号被报告为已签到但实际没签，也不会重试。

    返回值：
      claim   —— 尚未签到，需要点击
      done    —— 已签到，不点击
      blocked —— 需绑定/认证，不可签到，不应点击
      empty   —— 文本为空，无法判断（不得判为成功）
      unknown —— 无法识别的文案（不得判为成功）
    """
    normalized = (text or "").strip()
    if not normalized:
        return "empty"
    if any(keyword in normalized for keyword in DONE_KEYWORDS):
        return "done"
    # 必须早于 claim：这类文案含「签到」，否则会被误判为可点击
    if any(keyword in normalized for keyword in BLOCKED_KEYWORDS):
        return "blocked"
    if any(keyword in normalized for keyword in CLAIM_KEYWORDS):
        return "claim"
    return "unknown"

def find_earn_element(driver):
    """多策略定位签到按钮。

    原先使用绝对路径 XPath（//*[@id="app"]/div[1]/.../span[2]/a），页面结构一变更即失效
    （雨云改版后报 no such element）。此处改为按可见文本匹配，不依赖层级结构，
    最后才回退旧绝对路径，以便兼容新旧页面。

    选择器按「精确文本 → 包含匹配 → 旧路径」排序，并排除导航/页眉/页脚，
    避免命中页面上其他含「签到」字样的无关链接（例如导航栏的「签到中心」）。
    """
    from selenium.webdriver.common.by import By
    log = logging.getLogger(__name__)
    not_nav = ("not(ancestor::nav) and not(ancestor::header) and "
               "not(ancestor::footer) and not(ancestor::aside)")
    candidates = []
    for keyword in ("领取奖励", "已领取", "已签到", "签到"):
        for tag in ("a", "button"):
            candidates.append((By.XPATH, f"//{tag}[normalize-space(.)='{keyword}' and {not_nav}]"))
    for keyword in ("领取奖励", "已领取", "已签到", "签到"):
        for tag in ("a", "button"):
            candidates.append((By.XPATH, f"//{tag}[contains(normalize-space(.), '{keyword}') and {not_nav}]"))
    candidates.append((By.XPATH,
                       '//*[@id="app"]/div[1]/div[3]/div[2]/div/div/div[2]/div[2]/div/div/div/div[1]/div/div[1]/div/div[1]/div/span[2]/a'))
    for by, selector in candidates:
        try:
            for element in driver.find_elements(by, selector):
                if element.is_displayed():
                    log.info(f"签到按钮定位成功，使用选择器: {selector}")
                    return element
        except Exception:
            continue
    return None

# 雨云对海外 IP 的拦截是动态的（可能间歇性放开或收紧），启动浏览器前先探测一次：
# 被拦截时给出准确结论，而不是等到页面加载失败再报含糊的「未找到签到入口」。
_BLOCKED_CACHE = {'blocked': None, 'expire_at': 0}
_BLOCKED_CACHE_TTL = 60
# 并发账号会同时探测：缓存读写必须串行化，否则一个线程的瞬时连接错误
# 可能覆盖另一个线程已确认的可达结果，使后续账号被误判为拦截
_BLOCKED_LOCK = threading.Lock()


def check_rainyun_blocked(timeout=8):
    """检测当前网络是否被雨云拦截（海外 IP 无法访问 app.rainyun.com）。

    返回 True 表示被拦截。仅连接类异常与 403/451 视为拦截；5xx、429 属于
    服务端临时错误，按可达处理，避免误判导致整轮跳过。

    两条缓存都取 60 秒：被拦截是「整轮跳过」级别的结论，误判代价远大于重复探测。
    若首个账号探测时恰逢网络抖动而被判拦截，长缓存会让其余账号在这段时间内
    全部直接失败且不重试，故不采用长 TTL。
    """
    import time as _time
    with _BLOCKED_LOCK:
        if (_BLOCKED_CACHE['blocked'] is not None
                and _time.time() < _BLOCKED_CACHE['expire_at']):
            return _BLOCKED_CACHE['blocked']

    blocked = False
    try:
        import requests
        resp = requests.get("https://app.rainyun.com/", timeout=timeout, allow_redirects=False)
        if resp.status_code in (200, 301, 302):
            blocked = False
        elif resp.status_code in (403, 451):
            logger.warning(f"直连 app.rainyun.com 返回 {resp.status_code}，判定为访问受限")
            blocked = True
        else:
            # 5xx / 429 等服务端临时错误不能作为 IP 被拦截的依据
            logger.warning(f"直连 app.rainyun.com 返回 {resp.status_code}，按可达处理")
            blocked = False
    except ImportError:
        return False
    except Exception as probe_error:
        # requests 的超时（ConnectTimeout/ReadTimeout）均为 Timeout 子类，
        # 只比对类名会漏判，必须用 isinstance
        try:
            import requests as _rq
            if isinstance(probe_error, (_rq.ConnectionError, _rq.Timeout)):
                logger.warning(f"直连 app.rainyun.com 连接失败，疑似海外 IP 被拦截: {probe_error}")
                blocked = True
            else:
                logger.warning(f"雨云可达性探测异常，按未拦截处理: {probe_error}")
                blocked = False
        except ImportError:
            return False

    with _BLOCKED_LOCK:
        # 可达优先：并发探测中只要有一次确认可达，就不应被后续的瞬时错误覆盖
        if blocked is False or _BLOCKED_CACHE['blocked'] is False:
            _BLOCKED_CACHE['blocked'] = False
            _BLOCKED_CACHE['expire_at'] = _time.time() + 60
        else:
            _BLOCKED_CACHE['blocked'] = True
            _BLOCKED_CACHE['expire_at'] = _time.time() + _BLOCKED_CACHE_TTL
        return _BLOCKED_CACHE['blocked']


def locate_checkin_task(driver, timeout=8):
    """定位签到入口，返回 (element, is_new_ui)。

    优先 2026-11 改版后的 button.daily-check-in-task（文字「去签到 / 已完成」）；
    找不到时回退旧版「领取奖励」结构，兼容页面灰度期间新旧并存。
    """
    modules = import_selenium_modules()
    By = modules['By']
    EC = modules['EC']
    WebDriverWait = modules['WebDriverWait']
    TimeoutException = modules['TimeoutException']

    try:
        task = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, NEW_TASK_CSS)))
        return task, True
    except TimeoutException:
        pass
    return find_earn_element(driver), False


def pick_reward_button(driver, timeout, logger_adapter):
    """在签到弹窗内选择「500 积分」奖励按钮，返回 (按钮, 是否命中)。

    只选择文案匹配的 500 积分档位；没有匹配项时返回 (None, False)。禁止回退
    点击首个按钮，否则唯一选项是抽奖券时会替用户放弃当日积分。
    """
    modules = import_selenium_modules()
    By = modules['By']
    EC = modules['EC']
    WebDriverWait = modules['WebDriverWait']

    wait = WebDriverWait(driver, timeout)
    # 等按钮可见再读文案：弹窗已插入 DOM 但尚未显示时 text 为空，会被误判为不匹配
    buttons = wait.until(
        EC.visibility_of_all_elements_located((By.CSS_SELECTOR, NEW_REWARD_CSS)))
    if not buttons:
        return None, False
    for btn in buttons:
        try:
            text = re.sub(r"\s+", "", btn.text or "")
        except Exception:
            continue
        if REWARD_PATTERN.search(text):
            return wait.until(EC.element_to_be_clickable(btn)), True
    # 不再回退「首个按钮」：若唯一选项是抽奖券，回退等于替用户放弃当日积分。
    # 宁可失败（可重试）也不误领，符合「每天任选一种奖励，我们选 500 积分」的预期。
    option_texts = []
    for btn in buttons:
        try:
            option_texts.append(re.sub(r"\s+", "", btn.text or "")[:24])
        except Exception:
            option_texts.append("(读取失败)")
    logger_adapter.error(
        f"签到弹窗有 {len(buttons)} 个奖励选项且均不匹配「500 积分」，"
        f"放弃点击以避免误选。选项: {option_texts}")
    return None, False


def _cap_human_move(driver, times=3):
    """点击验证按钮前产生少量真实鼠标移动。

    Cap 会采集行为特征：零鼠标位移的 JS click 容易被判定为脚本触发，
    表现为组件能点到、随后消失，但 PoW 结果不被服务端接受、弹窗状态不变。
    这里只在页面空白区域做小幅移动，不点击任何元素。
    """
    try:
        from selenium.webdriver.common.action_chains import ActionChains
        body = driver.find_element("tag name", "body")
        # 落点按窗口尺寸动态取页面中下部：避开顶部导航栏（hover 到导航项可能弹出
        # 下拉菜单遮挡签到弹窗与 Cap 组件），同时也更像「把鼠标移向验证区域」的行为。
        # 用相对比例而非固定坐标，避免换窗口尺寸后坐标落到视口之外。
        try:
            size = driver.get_window_size()
            width, height = int(size.get("width", 1260)), int(size.get("height", 900))
        except Exception:
            width, height = 1260, 900
        # move_to_element_with_offset 的偏移是相对元素左上角测量的，
        # 若偏移超出 body 的可视尺寸，鼠标会落到元素外、轨迹等于没动。
        # 取 body 与窗口的较小值作为可用范围，保证落点一定在可视区域内。
        try:
            rect = body.rect or {}
            body_w = int(rect.get("width") or 0)
            body_h = int(rect.get("height") or 0)
        except Exception:
            body_w = body_h = 0
        span_w = min(width, body_w) if body_w > 0 else width
        span_h = min(height, body_h) if body_h > 0 else height
        for _ in range(times):
            x = random.randint(int(span_w * 0.25), max(int(span_w * 0.25) + 1, int(span_w * 0.70)))
            y = random.randint(int(span_h * 0.45), max(int(span_h * 0.45) + 1, int(span_h * 0.75)))
            ActionChains(driver).move_to_element_with_offset(body, x, y).perform()
            time.sleep(random.uniform(0.08, 0.22))
    except Exception:
        pass


def click_cap_trigger(driver, wait_seconds, logger_adapter):
    """点击 Cap 验证组件的触发按钮（雨云 2026-12 起改为点击触发模式）。

    cap-widget 是自定义元素 + open shadow DOM，触发按钮位于 shadowRoot 的
    .captcha-trigger，点击后才开始 PoW 计算；widget 就绪前带 disabled 属性。
    只读取 DOM 并模拟真实指针移动，不注入事件监听或任何 window 全局属性。
    """
    modules = import_selenium_modules()
    By = modules['By']
    CLICK_JS = """
        const host = arguments[0];
        const root = host.shadowRoot;
        if (!root) return 'no-shadow-root';
        const t = root.querySelector('.captcha-trigger');
        if (!t) return 'no-trigger';
        if (t.hasAttribute('disabled')) return 'disabled';
        t.click();
        return 'clicked';
    """
    deadline = time.time() + wait_seconds
    # 点击前做少量真实鼠标位移，降低「零位移 JS 点击」被识别为脚本的概率
    _cap_human_move(driver)
    # 提示 Cap 使用 2 个 solver worker：默认可能占满全部核心，
    # 导致 instrumentation 脚本抢不到 CPU 而在 20 秒内无法应答（instr_timeout）
    try:
        driver.execute_script(
            "const w=document.querySelector('cap-widget');"
            "if(w) w.setAttribute('data-cap-worker-count','2');")
    except Exception:
        pass
    # 记录最后一次点击尝试的状态，供超时后的诊断使用。
    # 此前该变量未初始化：一旦点击循环超时走到下面的告警分支，会抛 NameError
    # 而不是输出诊断，导致「Cap 未出现」这类失败被伪装成脚本异常。
    last_state = "init"
    while time.time() < deadline:
        try:
            widgets = driver.find_elements(By.CSS_SELECTOR, "cap-widget")
        except Exception:
            widgets = []
        for widget in widgets:
            try:
                state = driver.execute_script(CLICK_JS, widget)
            except Exception:
                continue
            last_state = state
            if state == "clicked":
                logger_adapter.info("已点击 Cap 点击验证按钮，等待 PoW 计算")
                return True
        time.sleep(0.4)
    # 失败时输出结构诊断：widget 是否存在、shadowRoot 内 trigger 状态。
    # 只输出结构属性、不涉及页面文本，符合既有隐私约定。
    # 此前失败只报「等不到已领取」，无法区分是选择器失配还是 PoW 未完成。
    logger_adapter.warning(f"未点击到 Cap 触发按钮（最后状态: {last_state}）")
    try:
        widgets = driver.find_elements(By.CSS_SELECTOR, "cap-widget")
        logger_adapter.warning(f"Cap 诊断: widget 数量={len(widgets)}")
        if widgets:
            diag = driver.execute_script("""
                const h = arguments[0];
                const r = h.shadowRoot;
                const t = r ? r.querySelector('.captcha-trigger') : null;
                return JSON.stringify({
                    disabled: h.hasAttribute('disabled'),
                    state: h.getAttribute('data-state') || '',
                    hasRoot: !!r,
                    hasTrigger: !!t,
                    triggerDisabled: t ? t.hasAttribute('disabled') : null
                });
            """, widgets[0])
            logger_adapter.warning(f"Cap 诊断: {diag}")
    except Exception as diag_error:
        logger_adapter.warning(f"Cap 诊断失败: {type(diag_error).__name__}")
    return False

def find_login_button(driver):
    """多策略定位登录按钮。

    原实现只用绝对路径 XPath（//*[@id="app"]/div[1]/div[1]/div/div[2]/fade/div/div/span/form/button），
    与签到按钮同类脆弱：Cookie 失效需要重新登录时，登录页一改版即 TimeoutException。
    """
    from selenium.webdriver.common.by import By
    candidates = [
        (By.CSS_SELECTOR, "form button[type='submit']"),
        (By.CSS_SELECTOR, "form input[type='submit']"),
        (By.XPATH, "//form//button[contains(normalize-space(.), '登录')]"),
        (By.XPATH, "//button[contains(normalize-space(.), '登录')]"),
        (By.XPATH, "//form//button"),
        (By.XPATH, '//*[@id="app"]/div[1]/div[1]/div/div[2]/fade/div/div/span/form/button'),
    ]
    for by, selector in candidates:
        try:
            for element in driver.find_elements(by, selector):
                if element.is_displayed():
                    logger.info(f"登录按钮定位成功，使用选择器: {selector}")
                    return element
        except Exception:
            continue
    return None

def dump_page_hints(driver, keywords=("领取", "奖励", "签到", "积分")):
    """页面结构诊断：只输出标签结构与关键字命中次数，不输出页面文本内容。

    原实现直接打印原始 HTML 片段。已登录页面可能含账号名、邮箱、积分等隐私数据，
    写入运行日志后对所有可查看日志的人可见，因此改为仅输出结构性信息。
    """
    log = logging.getLogger(__name__)
    try:
        html = driver.page_source or ""
        # URL 去掉查询串与片段，避免泄漏 token 等参数
        safe_url = (driver.current_url or "").split("?")[0].split("#")[0]
        log.warning(f"页面诊断 | URL: {safe_url} | HTML 长度: {len(html)}")
        for keyword in keywords:
            log.warning(f"页面诊断 | 关键字[{keyword}] 出现次数: {html.count(keyword)}")
        # 仅提取标签名与 id/class 属性，不含任何文本节点
        structures = re.findall(r'<([a-zA-Z][\w-]*)[^>]*?\b(?:id|class)="([^"]{0,60})"', html)
        seen = []
        for tag, attr in structures:
            item = f"{tag}[{attr}]"
            if item not in seen:
                seen.append(item)
            if len(seen) >= 40:
                break
        log.warning(f"页面诊断 | 结构标签(前{len(seen)}个): {', '.join(seen)}")
    except Exception as diag_error:
        log.warning(f"页面诊断输出失败: {type(diag_error).__name__}")

def _safe_url_for_log(url):
    """日志只保留 URL 的协议与主机，去掉路径参数、查询串与用户信息。"""
    try:
        parts = urlsplit(str(url or ""))
        if parts.scheme and parts.hostname:
            return f"{parts.scheme}://{parts.hostname}/..."
    except Exception:
        pass
    return "[URL已脱敏]"


def _sanitize_log_text(text, limit=120):
    """压缩单行文本并脱敏邮箱、长数字及高熵 token 片段。"""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or ""))
    cleaned = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[邮箱已脱敏]", cleaned)
    cleaned = re.sub(r"\b\d{7,}\b", "[数字已脱敏]", cleaned)
    cleaned = re.sub(r"[A-Za-z0-9_\-]{24,}", "[令牌已脱敏]", cleaned)
    return cleaned.strip()[:limit]


def _ensure_private_dir(path):
    os.makedirs(path, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, 0o700)


def _write_private_bytes(path, data):
    """以当前用户私有权限原子写入敏感文件，不留下临时明文。"""
    parent = os.path.dirname(os.path.abspath(path))
    _ensure_private_dir(parent)
    temp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = None
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
    finally:
        if fd is not None:
            os.close(fd)
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def _cookie_persistence_enabled():
    return os.getenv("COOKIE_PERSISTENCE", "true").strip().lower() not in (
        "0", "false", "no", "off")


def _cookie_key_material():
    """读取或生成本地 Cookie 密钥字节；不生成任何明文 Cookie。"""
    from cryptography.fernet import Fernet

    env_key = os.getenv("COOKIE_ENCRYPTION_KEY", "").strip()
    if env_key:
        return env_key.encode("ascii")
    _ensure_private_dir(os.path.dirname(os.path.abspath(COOKIE_KEY_PATH)))
    if os.path.exists(COOKIE_KEY_PATH):
        with open(COOKIE_KEY_PATH, "rb") as key_file:
            return key_file.read().strip()
    key = Fernet.generate_key()
    _write_private_bytes(COOKIE_KEY_PATH, key)
    return key


def _cookie_cipher():
    """返回 Fernet 认证加密器；Actions 不启用持久化，本地密钥独立存储。"""
    try:
        from cryptography.fernet import Fernet
        return Fernet(_cookie_key_material())
    except ImportError:
        logger.warning("缺少 cryptography，跳过 Cookie 持久化，改用密码登录")
    except Exception:
        logger.warning("Cookie 密钥无效或初始化失败，跳过 Cookie 持久化")
    return None


def _cookie_path_for(account_id, key_material=None):
    """文件名使用密钥化 HMAC，防止从公开/共享哈希离线枚举用户名。"""
    material = key_material or _cookie_key_material()
    account_hash = hmac.new(
        material, account_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return os.path.join(COOKIE_DIR, f"{account_hash}.json")


def _write_encrypted_cookies(cipher, cookie_path, cookies):
    raw = json.dumps(cookies, ensure_ascii=False).encode("utf-8")
    _write_private_bytes(cookie_path, cipher.encrypt(raw))


def save_cookies(driver, account_id):
    if not account_id or not _cookie_persistence_enabled():
        return
    _ensure_private_dir(COOKIE_DIR)
    cipher = _cookie_cipher()
    if cipher is None:
        return
    try:
        cookies = driver.get_cookies()
        material = _cookie_key_material()
        _write_encrypted_cookies(cipher, _cookie_path_for(account_id, material), cookies)
        logger.info("Cookie 已加密保存到本地")
    except Exception as e:
        logger.warning(f"保存加密 Cookie 失败: {type(e).__name__}")

def load_cookies(driver, account_id):
    if not account_id or not _cookie_persistence_enabled():
        return False
    _ensure_private_dir(COOKIE_DIR)
    cipher = _cookie_cipher()
    if cipher is None:
        return False
    try:
        cookie_path = _cookie_path_for(account_id)
        # 兼容旧版确定性哈希文件名：读取成功后写入新 HMAC 文件并擦除旧文件，
        # 不让历史明文或旧密文长期残留在目录中。
        legacy_path = os.path.join(
            COOKIE_DIR,
            f"{hashlib.sha256(account_id.encode('utf-8')).hexdigest()[:16]}.json")
        using_legacy_path = False
        if not os.path.exists(cookie_path) and os.path.exists(legacy_path):
            cookie_path = legacy_path
            using_legacy_path = True
        if not os.path.exists(cookie_path):
            logger.info("未找到本地 Cookie，将使用账号密码登录")
            return False
        with open(cookie_path, "rb") as handle:
            raw = handle.read()
        try:
            plain = cipher.decrypt(raw)
            cookies = json.loads(plain.decode("utf-8"))
        except Exception:
            # 旧版本明文 JSON 仅允许一次性读取并立即重写为密文，不保留明文。
            cookies = json.loads(raw.decode("utf-8"))
            if not isinstance(cookies, list):
                raise ValueError("invalid legacy cookie cache")
            _write_encrypted_cookies(cipher, cookie_path, cookies)
            logger.info("旧版明文 Cookie 已迁移为加密格式")
        if not isinstance(cookies, list):
            raise ValueError("invalid cookie cache")
        if using_legacy_path:
            target_path = _cookie_path_for(account_id)
            _write_encrypted_cookies(cipher, target_path, cookies)
            _write_private_bytes(cookie_path, cipher.encrypt(b"[]"))
            try:
                os.remove(cookie_path)
            except OSError:
                pass
        driver.get("https://app.rainyun.com/")
        time.sleep(1)
        added = 0
        for cookie in cookies:
            if 'expiry' in cookie:
                cookie['expiry'] = int(cookie['expiry'])
            try:
                driver.add_cookie(cookie)
                added += 1
            except Exception:
                pass
        if added == 0:
            logger.warning("Cookie 文件存在但全部加载失败，将使用账号密码登录")
            return False
        logger.info(f"已加载加密 Cookie（{added}/{len(cookies)} 条）")
        return True
    except Exception as e:
        logger.warning(f"加载加密 Cookie 失败（{type(e).__name__}），将使用账号密码登录")
        return False

def process_captcha(driver, wait, attempt=1, max_attempts=5):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.common.exceptions import TimeoutException
    import ICR

    try:
        wait.until(EC.presence_of_element_located((By.ID, "slideBg")))
    except TimeoutException:
        logger.info("未检测到可处理验证码内容，跳过验证码处理")
        return

    bg_bytes, sprite_bytes = download_captcha_img(driver, wait)

    positions = []
    if bg_bytes and sprite_bytes:
        try:
            positions = ICR.find_part_positions(bg_bytes, sprite_bytes, 'template')
        except Exception as ocr_error:
            logger.error(f"验证码识别异常: {ocr_error}")
    else:
        logger.error("验证码图片下载失败")

    if positions:
        logger.info(f"识别到 {len(positions)} 个图案位置")

        for i, (x, y) in enumerate(positions):
            logger.info(f"图案 {i + 1} 位于 ({int(x)}, {int(y)})")
            slideBg = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="slideBg"]')))
            style = slideBg.get_attribute("style")

            m_width = re.search(r'width:\s*([\d.]+)px', style)
            m_height = re.search(r'height:\s*([\d.]+)px', style)
            if not m_width or not m_height:
                # 原实现直接 .group(1)：样式缺失时抛出难以定位的 AttributeError
                raise RuntimeError(f"无法从验证码元素样式解析尺寸: {style!r}")
            bg_width = float(m_width.group(1))
            bg_height = float(m_height.group(1))

            # 直接用内存字节解码，避免并发下共享文件被覆盖/删除
            captcha = ICR.load_image(bg_bytes)
            if captcha is None:
                raise RuntimeError("验证码图片解析失败（内容损坏）")
            raw_w, raw_h = captcha.shape[1], captcha.shape[0]

            final_x = int(x / raw_w * bg_width - bg_width / 2)
            final_y = int(y / raw_h * bg_height - bg_height / 2)

            from selenium.webdriver import ActionChains
            ActionChains(driver).move_to_element_with_offset(slideBg, final_x, final_y).click().perform()

        confirm = wait.until(EC.element_to_be_clickable((By.XPATH, '//*[@id="tcStatus"]/div[2]/div[2]/div/div')))
        logger.info("提交验证码")
        confirm.click()
        time.sleep(5)
        result = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="tcOperation"]')))
        # class 改为包含判断：精确相等在 class 顺序或新增类名时会误判失败
        if 'show-success' in (result.get_attribute("class") or ""):
            logger.info("验证码通过")
            return
        else:
            logger.error("验证码未通过，正在重试")
    else:
        logger.error("验证码识别失败，正在重试")

    if attempt >= max_attempts:
        # 原实现无条件递归且无上限：验证码持续失败会递归到 RecursionError
        # 或撞上工作流超时上限。改为有限次数后向上抛出，由账号级重试兜底
        raise RuntimeError(f"验证码连续 {attempt} 次尝试未通过，放弃本次处理")

    reload = driver.find_element(By.XPATH, '//*[@id="reload"]')
    time.sleep(5)
    reload.click()
    time.sleep(5)
    process_captcha(driver, wait, attempt + 1, max_attempts)

def download_captcha_img(driver, wait):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC

    # 并发安全：原实现把验证码图片写入共享的固定路径 temp/captcha.jpg、temp/sprite.jpg，
    # 且每次先清空 temp 下所有文件。多账号并发时互相覆盖/删除，导致识别到错误图片或
    # 文件不存在。改为全程内存传递（bytes），不再落地共享路径。
    try:
        current_ua = driver.execute_script("return navigator.userAgent;")
    except Exception:
        current_ua = None

    slideBg = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="slideBg"]')))
    img1_style = slideBg.get_attribute("style")
    img1_url = get_url_from_style(img1_style)
    logger.info("开始下载验证码图片(1): " + _safe_url_for_log(img1_url))
    bg_bytes = download_image_bytes(img1_url, user_agent=current_ua)

    sprite = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="instruction"]/div/img')))
    img2_url = sprite.get_attribute("src")
    logger.info("开始下载验证码图片(2): " + _safe_url_for_log(img2_url))
    sprite_bytes = download_image_bytes(img2_url, user_agent=current_ua)

    return bg_bytes, sprite_bytes

class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连接已校验的公网 IP，同时按原域名做 TLS SNI 与证书校验。"""

    def __init__(self, hostname, pinned_ip, timeout=10):
        super().__init__(hostname, 443, timeout=timeout,
                         context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def connect(self):
        raw_socket = socket.create_connection((self._pinned_ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)


def _validate_public_image_url(url):
    """只允许 Rainyun HTTPS 域名且全部 DNS 答案均为公网地址，返回固定连接 IP。"""
    parts = urlsplit(str(url or "").strip())
    if (parts.scheme.lower() != "https" or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443) or parts.fragment):
        raise ValueError("图片 URL 必须为无凭据的 HTTPS 443 地址")
    host = parts.hostname.lower().rstrip(".")
    allowed = {".rainyun.com", "rainyun.com", ".rainyun.cn", "rainyun.cn"}
    extra = os.getenv("CAPTCHA_IMAGE_HOSTS", "")
    allowed.update(item.strip().lower().rstrip(".") for item in extra.split(",") if item.strip())
    if not any(host == item or (item.startswith(".") and host.endswith(item))
               for item in allowed):
        raise ValueError("图片域名不在允许列表")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as error:
        raise ValueError("图片域名解析失败") from error
    addresses = []
    for info in infos:
        address = str(info[4][0]).split("%")[0]
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise ValueError("图片域名解析到非公网地址")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise ValueError("图片域名没有可用地址")
    return host, addresses[0], parts


def _download_public_image(url, user_agent=None):
    """禁用自动重定向并逐跳校验域名、端口和解析 IP，避免 SSRF/重绑定。"""
    current_url = str(url or "")
    for hop in range(4):
        host, pinned_ip, parts = _validate_public_image_url(current_url)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        headers = {"Host": host}
        if user_agent:
            headers["User-Agent"] = user_agent
        connection = _PinnedHTTPSConnection(host, pinned_ip, timeout=10)
        try:
            connection.request("GET", target, headers=headers)
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location or hop >= 3:
                    raise ValueError("图片重定向缺失或次数过多")
                current_url = urljoin(current_url, location)
                continue
            if response.status != 200:
                raise ValueError(f"图片下载 HTTP {response.status}")
            chunks = []
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > 5 * 1024 * 1024:
                    raise ValueError("图片超过 5MB 上限")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            connection.close()
    raise ValueError("图片重定向次数过多")


def download_image_bytes(url, user_agent=None):
    """通过逐跳 SSRF 防护下载验证码图片；异常只记录类型，不输出签名 URL。"""
    try:
        return _download_public_image(url, user_agent=user_agent)
    except Exception as error:
        logger.error(f"下载验证码图片受阻或失败: {type(error).__name__}")
        return None

def read_points(driver):
    """读取当前积分；失败返回 None。

    积分属于展示信息，且其 XPath 为绝对路径（改版易失效），
    因此读取失败不应影响签到结论。
    """
    modules = import_selenium_modules()
    By = modules['By']
    try:
        raw = driver.find_element(
            By.XPATH,
            '//*[@id="app"]/div[1]/div[3]/div[2]/div/div/div[2]/div[1]/div[1]/div/p/div/h3'
        ).get_attribute("textContent")
        digits = ''.join(re.findall(r'\d+', raw or ''))
        return int(digits) if digits else None
    except Exception as points_error:
        logger.debug(f"读取积分失败: {type(points_error).__name__}")
        return None

def get_url_from_style(style):
    import re
    # 与验证码样式解析同理：re.search 返回 None 时直接 .group(1) 会抛误导性 AttributeError
    match = re.search(r'url\(["\']?(.*?)["\']?\)', style or "")
    if not match:
        raise RuntimeError(f"无法从样式解析图片地址: {style!r}")
    return match.group(1)

def _staggered_checkin(username, password, delay):
    """错峰后执行签到。

    延迟放在任务内部完成，使主线程可以立即提交全部任务：
    原实现把 sleep 放在提交循环里，worker 完成提交任务后必须等主线程睡醒
    才会收到下一个任务，并发窗口被浪费。
    """
    if delay > 0:
        time.sleep(delay)
    return run_checkin(username, password)


def run_checkin(account_user=None, account_pwd=None):
    modules = import_selenium_modules()
    By = modules['By']
    EC = modules['EC']
    WebDriverWait = modules['WebDriverWait']
    WebDriverWait = modules['WebDriverWait']
    TimeoutException = modules['TimeoutException']
    
    current_user = account_user or user
    current_pwd = account_pwd or pwd
    driver = None
    retry_stats = {'count': 0}
    # 本次运行前账号是否已处于「今日已签到」状态。
    # 用于重复触发时跳过重复通知，不影响签到结论本身。
    already_done = False

    masked_user = mask_username(current_user)
    
    class PrefixAdapter(logging.LoggerAdapter):
        def process(self, msg, kwargs):
            return '[%s] %s' % (self.extra['prefix'], msg), kwargs

    logger_adapter = PrefixAdapter(logger, {'prefix': masked_user})
    
    try:
        logger_adapter.info(f"开始执行签到任务...")

        # 海外 IP 被拦截时后续页面操作都会失败且报错含糊，提前探测给出明确结论
        if check_rainyun_blocked():
            logger_adapter.error("当前网络被雨云拦截（app.rainyun.com 不可达）")
            return {
                'status': False,
                'msg': '当前网络被雨云拦截，需使用国内网络或代理',
                'points': 0,
                'username': masked_user,
                'retries': retry_stats['count'],
                'already_done': already_done
            }

        logger_adapter.info("初始化独立浏览器环境")
        driver = init_selenium()
        
        # 仅清理 Selenium 自身注入的 cdc_ 标记；不注入 stealth、指纹、事件监听
        # 或 fetch 钩子。Cap 会检测这些页面属性，网络诊断只走 CDP/performance。
        if os.getenv("CLEAN_BROWSER", "true").strip().lower() in ("0", "false", "no"):
            logger_adapter.warning("CLEAN_BROWSER=false 已废弃：仍按无伪装模式执行")
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument", {"source": _CDC_CLEANUP_JS})
        logger_adapter.info("启用最小 cdc_ 清理；不注入指纹、事件监听或令牌钩子")
        
        wait = WebDriverWait(driver, timeout)
        
        load_cookies(driver, current_user)
        logger_adapter.info("正在跳转积分页...")
        driver.get("https://app.rainyun.com/account/reward/earn")
        time.sleep(3)
        
        if "/auth/login" in driver.current_url:
            logger_adapter.info("Cookie 已失效，使用账号密码登录")
            
            # 表单在页面加载/样式生效时可能被 Vue 重渲染，读取后立刻操作会抛
            # stale element；整段重试 3 次，超时仍交给原有的超时分支处理
            for attempt in range(3):
                try:
                    username = wait.until(EC.visibility_of_element_located((By.NAME, 'login-field')))
                    password = wait.until(EC.visibility_of_element_located((By.NAME, 'login-password')))
                    if attempt > 0:
                        # send_keys 是追加而非覆盖：重渲染可能保留了上次的值，
                        # 直接重试会拼成「useruser」。仅重试时清空，首次不动，
                        # 避免首次输入就触发 Vue 状态不同步。
                        username.clear()
                        password.clear()
                    username.send_keys(current_user)
                    password.send_keys(current_pwd)
                    # 填完密码可能触发重渲染，按钮重新获取，避免引用失效
                    login_button = find_login_button(driver)
                    if login_button is None:
                        raise TimeoutException("未定位到登录按钮")
                    login_button.click()
                    break
                except TimeoutException:
                    raise
                except Exception as login_error:
                    if "stale" not in str(login_error).lower() or attempt == 2:
                        raise
                    logger_adapter.warning("登录表单元素被重渲染，重试填写")
                    time.sleep(1)

            # 登录验证码（若触发）：用 5 秒短超时探测，避免无验证码时空等满 timeout
            try:
                captcha_wait = WebDriverWait(driver, 5)
                captcha_wait.until(EC.visibility_of_element_located((By.ID, 'tcaptcha_iframe_dy')))
                logger_adapter.warning("触发验证码！")
                driver.switch_to.frame("tcaptcha_iframe_dy")
                process_captcha(driver, wait)
            except TimeoutException:
                logger_adapter.info("未触发验证码")
            finally:
                driver.switch_to.default_content()

            # 登录结果轮询：同时看 URL 跳转（成功）、toast 错误（密码错误）与迟到的验证码。
            # 雨云的错误 toast 只存活约 5 秒，验证码也可能晚于 5 秒探测窗口才出现，
            # 因此持续轮询而非一次性 WebDriverWait。
            # 此处不调用 dismiss_modal_confirm：它会阻塞数秒并可能点掉其他按钮，
            # 导致 toast 在判断前过期；登录后的弹窗由签到前的两次调用兜底。
            TOAST_ERROR_XPATH = '/html/body/div[4]/div[2]/div/div/div[1]/div/div/div/div/small'
            LOGIN_ERROR_KEYWORDS = ("密码错误", "账号不存在", "用户名或密码", "登录失败",
                                    "账户或密码", "账号或密码", "验证失败")
            captcha_handled = False

            def _poll_login_state():
                """返回 'success' / ('error', text) / 'captcha' / None。"""
                url_now = driver.current_url or ""
                if ("/auth/" not in url_now
                        and ("/dashboard" in url_now or "/account" in url_now)):
                    return "success"
                if not captcha_handled:
                    try:
                        for fr in driver.find_elements(By.CSS_SELECTOR, "iframe[id^='tcaptcha_iframe']"):
                            if fr.is_displayed() and fr.size.get("width", 0) > 0:
                                return "captcha"
                    except Exception:
                        pass
                try:
                    for el in driver.find_elements(By.XPATH, TOAST_ERROR_XPATH):
                        text = (el.text or "").strip()
                        if text and any(k in text for k in LOGIN_ERROR_KEYWORDS):
                            return ("error", text)
                except Exception:
                    pass
                return None

            login_result = None
            login_deadline = time.time() + 30
            while time.time() < login_deadline:
                state = _poll_login_state()
                if state == "success":
                    login_result = "success"
                    break
                if isinstance(state, tuple):
                    login_result = state
                    break
                if state == "captcha":
                    logger_adapter.warning("登录过程中出现验证码，处理中...")
                    try:
                        captcha_frame = wait.until(EC.visibility_of_element_located(
                            (By.CSS_SELECTOR, "iframe[id^='tcaptcha_iframe']")))
                        driver.switch_to.frame(captcha_frame)
                        try:
                            process_captcha(driver, wait)
                        finally:
                            driver.switch_to.default_content()
                        driver.implicitly_wait(5)
                    except Exception as captcha_error:
                        logger_adapter.warning(
                            f"登录验证码处理异常: {type(captcha_error).__name__}")
                    captcha_handled = True
                    continue
                time.sleep(0.5)

            if login_result == "success":
                logger_adapter.info("登录成功！")
                save_cookies(driver, current_user)
                driver.get("https://app.rainyun.com/account/reward/earn")
                time.sleep(2)
            elif isinstance(login_result, tuple):
                fail_reason = "账号或密码错误或登录校验未通过，请检查 Secrets 中的 RAINYUN_USER / RAINYUN_PASS"
                logger_adapter.error(f"登录失败: {fail_reason}")
                return {
                    'status': False, 'msg': fail_reason, 'points': 0,
                    'username': masked_user,
                    'retries': retry_stats['count'],
                    'already_done': already_done
                }
            else:
                current_url = driver.current_url or ""
                login_form_present = bool(driver.find_elements(By.NAME, 'login-field'))
                logger_adapter.error(
                    f"登录超时（30 秒内无跳转也无错误提示），当前页面: "
                    f"{_safe_url_for_log(current_url)} | 登录表单仍在: {login_form_present}")
                return {
                    'status': False, 'msg': '登录超时（30 秒内无跳转也无错误提示）', 'points': 0,
                    'username': masked_user,
                    'retries': retry_stats['count'],
                    'already_done': already_done
                }
        else:
            logger_adapter.info("Cookie 有效，免密登录成功！")
        
        if "/account/reward/earn" not in driver.current_url:
            driver.get("https://app.rainyun.com/account/reward/earn")

        driver.implicitly_wait(5)
        time.sleep(1)
        dismiss_modal_confirm(driver, timeout)
        dismiss_modal_confirm(driver, timeout)
        
        earn, is_new_ui = locate_checkin_task(driver)
        if earn is None:
            logger_adapter.error(
                f"未定位到签到入口，当前 URL: {_safe_url_for_log(driver.current_url)}")
            dump_page_hints(driver)
            return {
                'status': False, 'msg': '未找到签到按钮（页面结构可能已更新）', 'points': 0,
                'username': masked_user,
                'retries': retry_stats['count'],
                'already_done': already_done
            }
        btn_text = (earn.text or "").strip()
        kind = classify_checkin_button(btn_text)
        logger_adapter.info(
            f"签到入口文字: [{btn_text}] -> 判定: {kind}"
            f"（{'2026-11 新版' if is_new_ui else '旧版'}结构）")

        # 无法判断状态时不得当作已签到成功（原实现会把空文本/未知文案一律判为已签到）
        if kind in ("empty", "unknown"):
            logger_adapter.error(f"签到按钮文案无法识别（{kind}），不判定为成功")
            dump_page_hints(driver)
            return {
                'status': False,
                'msg': '签到按钮文本为空' if kind == "empty" else '签到按钮文案无法识别',
                'points': 0,
                'username': masked_user,
                'retries': retry_stats['count'],
                'already_done': already_done
            }

        # 「需绑定 / 需实名」：账号侧条件未满足，点击也只会弹出绑定提示，
        # 直接给出明确结论，避免落到后续的超时异常里丢失原因
        if kind == "blocked":
            logger_adapter.error(
                f"签到入口显示「{btn_text}」，账号需先完成绑定或实名认证才能签到")
            return {
                'status': False,
                'msg': f'账号状态为「{btn_text}」，需先完成绑定或实名认证',
                'points': 0,
                'username': masked_user,
                'retries': retry_stats['count'],
                'already_done': already_done,
                # 账号侧条件未满足（未绑定/未实名），重试不会改变结果，
                # 标记为不可重试以免白跑 3 轮（12-11 就因此空耗 6~9 分钟）
                'retryable': False
            }

        if kind == "done":
            already_done = True
            logger_adapter.info(f"今日已签到（按钮显示: {btn_text}）")
        else:
            points_before = read_points(driver)
            # 验证码是否已处理过。Cap PoW 完成后验证码可能延迟弹出，
            # 需在后续轮询里继续检测，同时避免重复处理同一个验证码。
            captcha_done = False
            if is_new_ui:
                # 2026-11 新版结构：点「每日签到」→ 弹窗内选「500 积分」→ 点 Cap 等 PoW
                logger_adapter.info("点击每日签到，打开签到弹窗")
                earn.click()
                reward, _ = pick_reward_button(driver, 15, logger_adapter)
                if reward is None:
                    raise TimeoutException("签到弹窗里没有可用的奖励按钮")
                logger_adapter.info("选择签到奖励: 500 积分")
                reward.click()
                click_cap_trigger(driver, 10, logger_adapter)
            else:
                logger_adapter.info("点击领取奖励")
                earn.click()

            # 新旧版点击后都可能拉起腾讯验证码，统一在此处理
            state = wait_captcha_or_modal(driver, timeout)
            if state == "captcha":
                logger_adapter.info("处理验证码")
                try:
                    captcha_iframe = wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, "iframe[id^='tcaptcha_iframe']")))
                    driver.switch_to.frame(captcha_iframe)
                    process_captcha(driver, wait)
                finally:
                    driver.switch_to.default_content()
                driver.implicitly_wait(5)
                captcha_done = True
            else:
                logger_adapter.info("未触发验证码")

            # 点击后必须确认签到真的生效（按钮文案变为已完成，或积分增加）。
            # 原实现点击后无论是否生效都返回成功，会掩盖按钮被遮挡、点击无效等问题。
            verified = False
            verify_reason = ""
            seen_toasts = []
            # 新版需要等 Cap PoW 计算与领取生效。实测约 13~35 秒完成，窗口取 120 秒
            # （约 3.5 倍余量）。GitHub Actions 每个账号独占 runner，超时 25 分钟；
            # 拒签时检测到签到 POST 返回 4xx 立即结束，不在同 runner 重放 token。
            poll_deadline = time.time() + (120 if is_new_ui else 8)
            diag_logged = False
            cap_state_logged = False
            while time.time() < poll_deadline:
                time.sleep(3 if is_new_ui else 2)
                status_text = ""
                rejected_status = 0
                # Cap 组件状态与 console 错误：用于判断 PoW 是否被拒绝/超时
                if is_new_ui and not cap_state_logged:
                    try:
                        cap_state = driver.execute_script("""
                            const w = document.querySelector('cap-widget');
                            if (!w) return 'no-widget';
                            const r = w.shadowRoot;
                            return JSON.stringify({
                                state: w.getAttribute('data-state') || '',
                                hasRoot: !!r,
                                text: r ? (r.textContent || '').replace(/\\s+/g, ' ').slice(0, 60) : ''
                            });
                        """)
                        logger_adapter.info(f"Cap 状态: {cap_state}")
                        cap_state_logged = True
                    except Exception:
                        cap_state_logged = True
                if is_new_ui:
                    # 持续采集新增日志：redeem 403 / API 400 这类拒绝通常出现在
                    # 点击后 10 秒以上，只在第一轮采集会漏掉关键证据
                    try:
                        # driver.get_log 每次返回「自上次调用以来」的新增日志（取后清空），
                        # 因此直接遍历即可。原实现按累积下标切片（entries[seen:]），
                        # 从第二轮起 seen 已大于新增条数，导致后续日志被整体跳过，
                        # 正是「有时看得到 403、有时看不到」的原因。
                        entries = driver.get_log('browser') or []
                        for entry in entries:
                            msg = entry.get('message') or ''
                            level = entry.get('level')
                            low = msg.lower()
                            if level in ('SEVERE', 'WARNING') and any(
                                    k in low for k in ('cap', 'reward', 'redeem', '400', '403', 'error')):
                                logger_adapter.info(
                                    f"浏览器日志 [{level}]: {msg[:300]}")
                    except Exception:
                        pass
                    # 网络层诊断只读取 performance/CDP：记录状态，遇到签到 POST 4xx/5xx
                    # 时再按 requestId 读取响应体并脱敏，绝不读取或打印 cap_token。
                    rejected_status = 0
                    try:
                        perf_entries = driver.get_log('performance') or []
                        for perf in perf_entries:
                            try:
                                payload = json.loads(perf.get('message') or '{}')
                            except Exception:
                                continue
                            msg = payload.get('message') or {}
                            if msg.get('method') != 'Network.responseReceived':
                                continue
                            response = (msg.get('params') or {}).get('response') or {}
                            url = response.get('url') or ''
                            status = response.get('status')
                            is_redeem = 'cap.rainyun.cn' in url and 'redeem' in url
                            is_checkin = 'reward/tasks' in url
                            if is_redeem or is_checkin:
                                tag = 'Cap redeem' if is_redeem else '签到接口'
                                logger_adapter.info(f"网络响应 {tag} [{status}] {url[:110]}")
                        for rejection in extract_checkin_api_rejections(perf_entries):
                            rejected_status = rejection['status']
                            body = read_checkin_rejection_body(
                                driver, rejection['request_id'])
                            body_text = f" | 响应: {body}" if body else ""
                            logger_adapter.warning(
                                f"签到接口 POST 被拒绝 HTTP {rejected_status}{body_text}；"
                                "不重放同一 token，先复查页面与积分再决定是否失败")
                    except Exception:
                        pass
                # 诊断：签到结果通常以 toast 呈现（「签到成功」/「今日已签到」），
                # 此前只校验按钮文案与积分，领取反馈完全缺失，无法判断点击是否生效。
                # 这里仅采集可见提示文本供日志判断，不影响签到结论。
                for toast_sel in ("//div[contains(@class,'el-message')]",
                                  "//div[contains(@class,'toast')]",
                                  "//*[@role='alert']"):
                    try:
                        for toast_el in driver.find_elements(By.XPATH, toast_sel):
                            toast_text = (toast_el.text or "").strip()
                            if (toast_text and toast_el.is_displayed()
                                    and toast_text not in seen_toasts):
                                seen_toasts.append(toast_text)
                                logger_adapter.info(
                                    f"页面提示: {_sanitize_log_text(toast_text)}")
                    except Exception:
                        continue
                # Cap PoW 计算完成后，腾讯验证码可能延迟弹出（实测晚于
                # wait_captcha_or_modal 的窗口 10 秒以上）。此前没有在轮询里
                # 继续检测，导致签到停在验证码环节：按钮不变「已完成」、积分不动。
                if not captcha_done:
                    try:
                        iframes = driver.find_elements(
                            By.CSS_SELECTOR, "iframe[id^='tcaptcha_iframe']")
                        for fr in iframes:
                            if fr.is_displayed() and fr.size.get("width", 0) > 0:
                                logger_adapter.info("检测到迟到的验证码弹窗，处理中...")
                                driver.switch_to.frame(fr)
                                try:
                                    process_captcha(driver, wait)
                                finally:
                                    driver.switch_to.default_content()
                                driver.implicitly_wait(5)
                                captcha_done = True
                                # 验证码识别耗时较长，处理完重新给足确认窗口
                                poll_deadline = max(poll_deadline, time.time() + 120)
                                break
                    except Exception as captcha_error:
                        logger_adapter.warning(
                            f"迟到验证码处理异常: {type(captcha_error).__name__}")
                try:
                    if is_new_ui:
                        # 新版完成信号：弹窗内状态变「已领取」，或入口按钮变「已完成」
                        status_text = ""
                        title_text = ""
                        try:
                            status_text = driver.find_element(
                                By.CSS_SELECTOR, NEW_STATUS_CSS).text.strip()
                        except Exception:
                            pass
                        try:
                            title_text = driver.find_element(
                                By.CSS_SELECTOR, NEW_TITLE_CSS).text.strip()
                        except Exception:
                            pass
                        # 标题里出现「今日已签到」同样代表已完成（不同文案变体）
                        if "已领取" in status_text or "今日已签到" in title_text:
                            verified = True
                            # 入口显示「去签到」但验证阶段读到「今日已签到」，
                            # 说明该账号在此期间已被（其他会话或手动）领取，
                            # 需同步标记 already_done，否则通知会把「已完成」算成新领取
                        # 已进入点击领取流程并确认完成，属于本轮领取；
                        # 仅入口初始即为「已完成」才标记 already_done，避免完成通知被误去重。
                        if "今日已签到" in title_text:
                            logger_adapter.debug("领取完成后标题显示今日已签到，本轮按新领取记录")
                            verify_reason = f"弹窗标题 [{title_text}] 状态 [{status_text}]"
                            break
                        # 绑定/实名等前置条件只体现在弹窗标题：此时入口按钮可能仍显示
                        # 「去签到」、弹窗也能打开，但 Cap 组件根本不会加载。若不在此判定，
                        # 会白等满确认窗口并重试整轮，最终仍报「未能确认签到生效」
                        if any(k in title_text for k in ("绑定", "实名")):
                            logger_adapter.error(
                                f"签到前需完成前置条件，弹窗标题: [{title_text}]")
                            return {
                                'status': False,
                                'msg': f'签到前需完成前置条件: {title_text[:30]}',
                                'points': 0,
                                'username': masked_user,
                                'retries': retry_stats['count'],
                                'already_done': already_done,
                                'retryable': False
                            }
                        try:
                            text_after = driver.find_element(
                                By.CSS_SELECTOR, NEW_TASK_CSS).text.strip()
                        except Exception:
                            text_after = ""
                    else:
                        earn_after = find_earn_element(driver)
                        text_after = (earn_after.text or "").strip() if earn_after else ""

                    if classify_checkin_button(text_after) == "done":
                        verified = True
                        verify_reason = f"按钮文案变为 [{text_after}]"
                        break
                    points_after = read_points(driver)
                    if (points_before is not None and points_after is not None
                            and points_after > points_before):
                        verified = True
                        verify_reason = f"积分 {points_before} -> {points_after}"
                        break
                    verify_reason = f"按钮文案 [{text_after}]，积分 {points_before} -> {points_after}"
                    # 一次性诊断：区分「弹窗已关闭」与「弹窗仍在但未领取」，
                    # 并确认 Cap 组件是否还在，便于定位 PoW 是否完成
                    if not diag_logged:
                        diag_logged = True
                        try:
                            modal_present = bool(driver.find_elements(By.CSS_SELECTOR, ".daily-check-in"))
                        except Exception:
                            modal_present = None
                        try:
                            cap_present = bool(driver.find_elements(By.CSS_SELECTOR, "cap-widget"))
                        except Exception:
                            cap_present = None
                        logger_adapter.info(
                            f"签到诊断 | 弹窗容器: {modal_present} | Cap组件: {cap_present} | "
                            f"标题: [{title_text}] | 状态: [{status_text}] | "
                            f"入口: [{(text_after or '')[:40]}]")
                except Exception as verify_error:
                    verify_reason = f"校验异常: {type(verify_error).__name__}"
                if rejected_status:
                    verify_reason = (
                        f"签到接口 POST 被拒绝 HTTP {rejected_status}，页面仍未确认完成")
                    break

            if not verified:
                # 新版按钮有「已完成」状态，今日已签到会在上面的 done 分支处理；
                # 走到这里说明点了「去签到」却没等到「已领取 / 已完成」。
                # 此时不能当作成功：否则会写入当日状态、后续运行全部跳过，
                # 真正的未领取被永久掩盖。返回失败交由 CI 全新 runner 补跑。
                logger_adapter.warning(f"点击后未能确认签到生效（{verify_reason}）")
                # 只用 DOM 结构诊断，不再读取注入的全局事件数组。
                # 失败时输出页面结构诊断并带上「绑定/实名」关键字计数：
                # 未绑定账号会表现为点开弹窗后无法完成领取，需与 Cap 失败区分
                dump_page_hints(driver, keywords=("绑定", "实名", "领取", "签到", "验证", "积分"))
                return {
                    'status': False,
                    'msg': f'点击后未能确认签到生效（{verify_reason}）',
                    'points': points_before if points_before is not None else 0,
                    'username': masked_user,
                    'retries': retry_stats['count'],
                    'already_done': already_done
                }
            logger_adapter.info(f"签到已确认生效（{verify_reason}）")

        # 积分为展示信息且 XPath 为绝对路径，读取失败不影响签到结论
        current_points = read_points(driver)
        if current_points is None:
            current_points = 0
            logger_adapter.warning("读取积分失败（不影响签到结论）")
        else:
            logger_adapter.info(f"当前剩余积分: {current_points} | 约为 {current_points / 2000:.2f} 元")
        logger_adapter.info("签到任务执行成功！")
        return {
            'status': True,
            'msg': '签到成功',
            'points': current_points,
            'username': masked_user,
            'retries': retry_stats['count'],
            'already_done': already_done
        }
            
    except Exception as e:
        logger_adapter.error(f"签到任务执行失败: {type(e).__name__}")
        logger_adapter.debug(f"异常类型详情: {type(e).__name__}")
        return {
            'status': False,
            'msg': f'执行异常: {type(e).__name__}',
            'points': 0,
            'username': masked_user,
            'retries': retry_stats['count'],
            'already_done': already_done
        }
    finally:
        if driver is not None:
            try:
                logger_adapter.info("正在关闭 WebDriver...")
                try:
                    driver.quit()
                    logger_adapter.info("WebDriver 已安全关闭")
                except Exception as e:
                    logger_adapter.error(f"关闭 WebDriver 时出错: {type(e).__name__}")
                
                time.sleep(1)
                
                try:
                    if hasattr(driver, 'service') and driver.service.process:
                        process = driver.service.process
                        pid = process.pid
                        
                        if os.name == 'posix' and pid:
                            try:
                                subprocess.run(['pkill', '-9', '-P', str(pid)], stderr=subprocess.DEVNULL)
                            except Exception:
                                pass

                        if process.poll() is None:
                            process.terminate()
                            try:
                                process.wait(timeout=2)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait()
                            logger_adapter.info(f"已终止 ChromeDriver 进程 (PID: {pid})")
                except Exception as e:
                    logger_adapter.debug(f"清理 ChromeDriver 进程时出错: {type(e).__name__}")
                        
            except Exception as e:
                logger_adapter.error(f"WebDriver 清理过程出现异常: {type(e).__name__}")

        # 不调用 unload_selenium_modules()：并发账号共用全局模块，卸载会触发
        # By/EC 重新导入与对象身份变化；进程退出时由解释器统一释放即可。

def parse_accounts():
    usernames_raw = os.getenv("RAINYUN_USER", "").replace("\r\n", "\n").replace("\r", "\n")
    passwords_raw = os.getenv("RAINYUN_PASS", "").replace("\r\n", "\n").replace("\r", "\n")
    
    usernames = [u.strip() for u in usernames_raw.split("\n") if u.strip()]
    # 密码只判断是否为空，不 strip，保留合法密码首尾字符。
    passwords = [p for p in passwords_raw.split("\n") if p.strip()]

    if len(usernames) != len(passwords):
        raise ValueError(
            f"用户名({len(usernames)})与密码({len(passwords)})数量不匹配，"
            "请检查 RAINYUN_USER / RAINYUN_PASS，不能截断执行")

    accounts = [(u, p) for u, p in zip(usernames, passwords)
                if u and p and p.strip()]

    if not accounts:
        # 原实现会回退到假凭据 username/password 尝试登录，掩盖"未配置账号"的真实原因；
        # 改为显式失败，由 __main__ 以非零退出并触发工作流兜底通知
        raise ValueError(
            "未检测到有效账号：请检查 RAINYUN_USER / RAINYUN_PASS 配置"
            "（不能为空，且用户名与密码需一一对应）"
        )
    
    logger.info(f"检测到 {len(accounts)} 个账号")
    for i, (username, _) in enumerate(accounts, 1):
        masked_user = mask_username(username)
        logger.info(f"账号 {i}: {masked_user}")
    
    return accounts

def run_all_accounts():
    global notification_failed
    import concurrent.futures

    # 在开始处理前固定日期：签到归属本轮开始时间。若运行跨过北京时间零点，
    # 处理完再取日期会把前一天的签到记成第二天，导致次日被误判为已完成。
    run_date = beijing_today()

    # 兼容读取：优先工作流配置的 MAX_RETRIES，其次旧名 CHECKIN_MAX_RETRIES，默认 2
    # min_value=0：负数会让 while 条件首次即失败，导致一个账号都不签
    max_retries = _safe_int_value(
        os.getenv("MAX_RETRIES") or os.getenv("CHECKIN_MAX_RETRIES"), 2, "MAX_RETRIES", min_value=0)
    # min_value=1：ThreadPoolExecutor 拒绝非正数；上限 4：单实例 Chrome 约 300–500MB，
    # 并发过高会耗尽 runner 内存导致整轮失败
    max_workers = min(_safe_int_env("MAX_WORKERS", 2, min_value=1), 4)
    # 账号启动间隔上限（秒）：错峰启动降低同源风控概率，行为与原实现一致
    stagger_delay = _safe_int_env("MAX_DELAY", 15, min_value=0)

    configured_accounts = parse_accounts()

    # 单账号模式：CHECKIN_ACCOUNT_INDEX 为 1 起的原始账号序号（0=全部）。
    # 切片后仍保留原始序号，供 CI 产物汇总与缓存键使用。
    account_index = _safe_int_env("CHECKIN_ACCOUNT_INDEX", 0, min_value=0)
    if account_index > 0:
        if account_index > len(configured_accounts):
            raise ValueError(
                f"CHECKIN_ACCOUNT_INDEX={account_index} 超出账号数量 {len(configured_accounts)}")
        selected_offsets = [account_index - 1]
        accounts = [configured_accounts[account_index - 1]]
        logger.info(f"按 CHECKIN_ACCOUNT_INDEX 仅执行第 {account_index} 个账号")
    else:
        selected_offsets = list(range(len(configured_accounts)))
        accounts = configured_accounts

    # 以局部下标作为结果键，同时保留原始账号序号用于输出与失败索引。
    results = {}
    for i, (username, password) in enumerate(accounts):
        results[i] = {
            'username': username,
            'password': password,
            'result': None,
            'attempt_count': 0,
            'retry_count': 0,
            'index': selected_offsets[i] + 1
        }

    pending_indexes = list(range(len(accounts)))
    current_attempt = 0

    while pending_indexes and current_attempt <= max_retries:
        if current_attempt == 0:
            logger.info(f"========== 开始执行签到任务（共 {len(pending_indexes)} 个账号，并发数: {max_workers}） ==========")
        else:
            logger.info(f"========== 第 {current_attempt} 次重试（共 {len(pending_indexes)} 个失败账号） ==========")

        failed_indexes = []
        future_to_index = {}

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            for order, idx in enumerate(pending_indexes):
                entry = results[idx]
                account_idx = entry['index']
                # 错峰延迟放到任务内部执行：主线程立即提交全部任务，
                # 避免 sleep 期间已完成的 worker 空等、浪费并发窗口
                start_delay = 0
                if order > 0 and stagger_delay > 0:
                    # 下界不得高于配置值，否则 MAX_DELAY<5 时随机区间失真、配置失效
                    lower_bound = min(5, stagger_delay)
                    upper_bound = max(lower_bound, stagger_delay)
                    start_delay = random.randint(lower_bound, upper_bound)

                entry['attempt_count'] += 1
                retry_info = (
                    f"（第 {entry['attempt_count']} 次尝试）"
                    if entry['attempt_count'] > 1 else "")
                delay_info = f"（错峰 {start_delay} 秒后开始）" if start_delay else ""
                logger.info(
                    f"========== 启动账号 {account_idx}/{len(accounts)} {retry_info}{delay_info} ==========")

                future = executor.submit(
                    _staggered_checkin, entry['username'], entry['password'], start_delay)
                future_to_index[future] = idx

            for future in concurrent.futures.as_completed(future_to_index):
                idx = future_to_index[future]
                entry = results[idx]
                account_idx = entry['index']

                try:
                    result = future.result()
                    entry['result'] = result

                    if result['status']:
                        logger.info(f"✅ 账号 {account_idx} 签到成功")
                    elif result.get('retryable') is False:
                        # 不可重试错误（如需绑定/实名）：重试不会改变结果，直接计为失败
                        logger.error(
                            f"❌ 账号 {account_idx} 签到失败（不可重试）: {result['msg']}")
                    else:
                        logger.error(f"❌ 账号 {account_idx} 签到失败: {result['msg']}")
                        if entry['retry_count'] < max_retries:
                            entry['retry_count'] += 1
                            failed_indexes.append(idx)
                except Exception as e:
                    logger.error(f"❌ 账号 {account_idx} 执行异常: {type(e).__name__}")
                    # 必须写入占位结果：否则 entry['result'] 保持 None，
                    # 通知明细循环会跳过它，导致「失败数」与「明细条数」对不上，
                    # 用户无法判断哪个账号根本没跑完
                    entry['result'] = {
                        'status': False,
                        'msg': f'执行异常: {type(e).__name__}',
                        'points': 0,
                        'username': mask_username(entry['username']),
                        'retries': entry['retry_count'],
                        'already_done': False,
                        'retryable': True
                    }
                    if entry['retry_count'] < max_retries:
                        entry['retry_count'] += 1
                        failed_indexes.append(idx)

        pending_indexes = failed_indexes
        current_attempt += 1

        if pending_indexes:
            retry_wait = _safe_int_env("CHECKIN_RETRY_WAIT", 60, min_value=0)
            logger.info(f"等待 {retry_wait} 秒后开始重试 {len(pending_indexes)} 个失败账号...")
            time.sleep(retry_wait)

    final_results = [results[i]['result'] for i in range(len(accounts))]
    success_count = len([r for r in final_results if r and r['status']])

    retry_entries = [(results[i]['username'], results[i]['retry_count'], results[i]['result'])
                     for i in range(len(accounts)) if results[i]['retry_count'] > 0]
    if retry_entries:
        logger.info(f"重试统计: {len(retry_entries)} 个账号已执行重试")
        for username, count, res in retry_entries:
            masked_user = mask_username(username)
            final_status = "成功" if res and res['status'] else "失败"
            logger.info(f"  - {masked_user}: 已重试 {count} 次, 最终{final_status}")

    failed_count = len(accounts) - success_count
    failed_indexes = [
        results[i]['index'] for i in range(len(accounts))
        if not (results[i]['result'] and results[i]['result'].get('status'))
    ]

    # 每个矩阵账号使用独立的缓存键与状态文件：本账号成功即可记录日期，
    # 后续补跑时其他账号不会受影响；失败账号不写日期，继续等待新 runner。
    if accounts and failed_count == 0:
        if write_checkin_state(run_date):
            logger.info(f"已记录签到状态日期: {run_date}")

    notify_only_failure = os.getenv("NOTIFY_ONLY_FAILURE", "false").lower() == "true"

    if accounts:
        notify_enabled = os.getenv("NOTIFY_ENABLED", "true").strip().lower() != "false"
        skip_notify, skip_reason = should_skip_notify(
            final_results, failed_count, len(accounts), notify_enabled, notify_only_failure)
        if skip_notify:
            logger.info(skip_reason)
        else:
            try:
                import notify
                logger.info("正在发送通知...")
                
                # 通知需自带运行标识，避免多轮运行（尤其手动调试）时无法区分是哪一次
                total_count = len(accounts)
                if failed_count == 0:
                    status_mark = "✅"
                elif success_count == 0:
                    status_mark = "❌"
                else:
                    status_mark = "⚠️"

                trigger_event = os.getenv("TRIGGER_EVENT", "").strip()
                trigger_desc = {
                    "schedule": "定时任务",
                    "workflow_dispatch": "手动触发",
                }.get(trigger_event, trigger_event or "未知")

                # 统一按北京时间输出，避免本地运行时依赖机器时区
                beijing_now = datetime.now(timezone.utc) + timedelta(hours=8)

                # 重复触发命中时 success_count 含「此前已完成」的账号，
                # 标题需区分，否则重复运行会让人误以为又签了一次
                title_already_done = len([r for r in final_results if r and r.get('already_done')])
                title_suffix = (f"（{title_already_done} 个已完成）"
                                if title_already_done else "")
                notification_title = (
                    f"{status_mark} 雨云签到 {success_count}/{total_count} 成功{title_suffix}")
                notification_content = (
                    f"运行时间: {beijing_now.strftime('%Y-%m-%d %H:%M')}\n"
                    f"触发方式: {trigger_desc}\n"
                    f"总账户数: {total_count} | 成功: {success_count} | 失败: {failed_count}\n"
                )
                if os.getenv("GITHUB_RUN_URL", "").strip():
                    notification_content += f"运行日志: {os.getenv('GITHUB_RUN_URL').strip()}\n"
                notification_content += "\n详细结果：\n"
                
                for i, result in enumerate(final_results, 1):
                    if not result:
                        # 理论上不应出现（异常路径已补占位结果），保留兜底以免明细缺行
                        notification_content += f"\n{i}. 未执行（任务未返回结果）"
                    elif result['status']:
                        notification_content += f"\n{i}. {result['username']}: ✅ 成功 - 积分 {result['points']}"
                    else:
                        notification_content += f"\n{i}. {result['username']}: ❌ 失败 - {result['msg']}"
                
                send_result = notify.send(notification_title, notification_content)
                # 三态语义：ok=已送达；skipped=运维按 SKIP_PUSH_TITLE 主动跳过（不算失败，
                # 也不应触发兜底）；failed=所有渠道投递失败
                if send_result in ("ok", "skipped"):
                    # 仅在已送达或主动跳过时写标记：工作流据此判断无需再补发，
                    # 避免「结果已知但用户收不到任何提示」
                    try:
                        with open(NOTIFY_MARKER, "w", encoding="utf-8") as marker:
                            marker.write(notification_title)
                    except Exception as marker_error:
                        logger.warning(f"写入通知标记失败: {marker_error}")
                    if send_result == "skipped":
                        logger.info("通知已按 SKIP_PUSH_TITLE 主动跳过")
                else:
                    logger.error("所有通知渠道均推送失败，将以失败状态结束以便兜底通知")
                    notification_failed = True
            except Exception as e:
                logger.warning(f"发送通知失败: {e}")
                notification_failed = True
    
    logger.info("任务完成，检查残留僵尸进程...")
    cleanup_zombie_processes()
    # 不再卸载 selenium 模块：删除 sys.modules 条目会让后续重新导入生成新的类对象
    # （By/EC 身份不一致，脚本自身注释也记录过该竞态），而此调用点已在全部账号结束、
    # 进程即将退出时，卸载对内存没有任何实际收益，只增加风险。

    # 每个独立 runner 写出结构化结果，交由 ci_accounts.py 汇总与补跑。
    summary_results = []
    for i, result in enumerate(final_results):
        row = dict(result or {
            'status': False, 'msg': '未返回执行结果', 'points': 0,
            'username': mask_username(results[i]['username']),
            'retries': results[i]['retry_count'], 'already_done': False,
        })
        row['account_index'] = results[i]['index']
        summary_results.append(row)
    result_path = os.getenv("ACCOUNT_RESULT_PATH", "").strip()
    if result_path:
        write_account_result(result_path, {
            'schema': 1,
            'account_index': account_index if account_index > 0 else 0,
            'success_count': success_count,
            'failed_count': failed_count,
            'failed_indexes': failed_indexes,
            'results': summary_results,
        })

    github_output = os.getenv("GITHUB_OUTPUT")
    if github_output:
        try:
            with open(github_output, "a", encoding="utf-8") as out_file:
                out_file.write(f"failed_count={failed_count}\n")
                out_file.write(f"success_count={success_count}\n")
                out_file.write(f"total_count={len(accounts)}\n")
                out_file.write(
                    "failed_indexes=" + ",".join(str(i) for i in failed_indexes) + "\n")
        except Exception as output_error:
            logger.debug(f"写入 GITHUB_OUTPUT 失败: {type(output_error).__name__}")

    # 任一账号失败都返回失败，避免部分成功被工作流误标为整体成功。
    return len(accounts) > 0 and failed_count == 0


if __name__ == "__main__":
    # 配置（timeout/debug/linux/user/pwd）与 logger 已在模块级初始化，此处不再重复定义
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

    ver = "2.8 (独立 Runner 隔离执行)"
    logger.info("------------------------------------------------------------------")
    logger.info(f"雨云自动签到工作流 v{ver}")
    logger.info("------------------------------------------------------------------")

    setup_sigchld_handler()
    cleanup_zombie_processes()

    try:
        all_succeeded = run_all_accounts()
    except Exception as run_error:
        # 配置缺失等启动期错误：以非零退出，由工作流兜底通知告知用户
        logger.error(f"签到任务执行失败: {run_error}")
        sys.exit(1)

    # 任一账号失败即以非零退出，避免「部分成功但整体绿色」掩盖漏签。
    if not all_succeeded:
        logger.error("存在签到失败账号，以失败状态退出")
        sys.exit(1)

    # 签到成功但通知发送失败：同样以非零退出，让工作流兜底通知补发，
    # 避免「结果已知但用户收不到任何提示」
    if notification_failed:
        logger.error("通知发送失败，以失败状态退出以便触发兜底通知")
        sys.exit(2)
