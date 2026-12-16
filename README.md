# Rainyun-Qiandao-V2 (Selenium)

![GitHub Workflow Status](https://img.shields.io/github/actions/workflow/status/chizw/Rainyun-Qiandao/rainyun-sign.yml?style=flat-square)
![Python Version](https://img.shields.io/badge/python-3.9+-blue.svg?style=flat-square)
![License](https://img.shields.io/badge/license-GPL%20v3.0-green.svg?style=flat-square)
![GitHub Stars](https://img.shields.io/github/stars/chizw/Rainyun-Qiandao?style=flat-square)
![GitHub Forks](https://img.shields.io/github/stars/chizw/Rainyun-Qiandao?style=flat-square)

## Star 历史

[![Star History Chart](https://api.star-history.com/svg?repos=chizw/Rainyun-Qiandao&type=Date)](https://star-history.com/#chizw/Rainyun-Qiandao&Date)

## 项目概述

Rainyun-Qiandao-V2 是一个基于 Selenium 和 ICR（Image Captcha Recognition）的雨云自动签到工具，通过模拟浏览器操作和高级验证码识别，实现雨云账户的自动每日签到以赚取积分。当前版本 **v2.8**。

## 功能特性

![Features](https://img.shields.io/badge/features-18+-orange.svg?style=flat-square)

### 核心功能
- ✅ 自动完成雨云账户登录
- ✅ 适配 2026-11 新版签到流程：点「每日签到」→ 弹窗选「500 积分」→ 完成 Cap 验证
- ✅ 验证码自动识别（ICR 旋转分析+模板匹配），并处理延迟弹出的验证码
- ✅ 支持在本地环境和 GitHub Actions 中运行（CI 每账号独立全新 runner，Xvfb 有头模式，Cap 验证必需）
- ✅ ChromeDriver 自动匹配（优先使用系统路径，缺失时由 Selenium Manager 接管）
- ✅ 日志记录 URL、异常与响应体脱敏，便于排查问题

### 定时可靠性
- ✅ 定时任务配合仓库保活，避免 60 天不活跃被 GitHub 禁用
- ✅ 当日签到成功后，重复触发会自动跳过，不再重复打开浏览器与登录
- ✅ 启动前探测雨云可达性，海外 IP 被拦截时给出明确结论

### 多账户支持
- ✅ 支持多账户签到，Actions 每账号独立 runner，互不干扰
- ✅ 本地支持并发处理，可配置最大并发线程数
- ✅ 本地支持批量重试；Actions 仅对失败账号序号启动全新 runner 补跑
- ✅ 本地账户首次处理间隔 5-15 秒随机延时

### 浏览器环境
- ✅ 使用 Chrome 原生 UA、1260×900 窗口，不注入指纹/stealth 脚本，仅保留移除 Selenium `cdc_` 标记的最小兼容清理

### Cookie 缓存
- ✅ 本地 Cookie 使用 Fernet 认证加密，支持免密登录
- ✅ GitHub Actions 不读取、不写入、不缓存 Cookie，每次通过账号密码登录

### 通知推送
- ✅ 支持统一通知，汇总所有账户签到结果
- ✅ 支持多种通知推送方式（脚本内置 22 种渠道，下表列出常用的 7 种）

## 技术栈

![Python](https://img.shields.io/badge/Python-3.9+-3776AB?style=flat-square&logo=python&logoColor=white)
![Selenium](https://img.shields.io/badge/Selenium-4.27+-43B02A?style=flat-square&logo=selenium&logoColor=white)
![OpenCV](https://img.shields.io/badge/OpenCV-4.12+-5C3EE8?style=flat-square&logo=opencv&logoColor=white)
![Chrome](https://img.shields.io/badge/Chrome-Latest-4285F4?style=flat-square&logo=google-chrome&logoColor=white)

- Python 3.9+
- Selenium WebDriver 4.27+
- ICR 验证码识别模块（旋转分析+模板匹配）
- OpenCV 图像处理
- Cryptography（Fernet 认证加密本地 Cookie 与密钥）
- Google Chrome 浏览器

## 安装步骤

### 1. 环境要求

![Requirements](https://img.shields.io/badge/requirements-Python%203.9%2B%20Chrome-blue.svg?style=flat-square)

- Python 3.9 或更高版本（**GitHub Actions 已改用 3.15**：新版 runner 镜像为 Ubuntu 26.04，官方不再提供 Python 3.9 的构建，本地建议 3.12 及以上）
- Google Chrome 浏览器
- Linux 有头运行需 Xvfb（`xvfb` / `xvfb-run`）与中文字体

### 2. 克隆项目

```bash
git clone https://github.com/chizw/Rainyun-Qiandao.git
cd Rainyun-Qiandao
```

### 3. 安装依赖

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 4. 配置 ChromeDriver

本项目无需手动下载配置 ChromeDriver，按以下顺序选择：

1. `CHROMEDRIVER_PATH` 指定的路径
2. `/usr/local/bin/chromedriver`、`/usr/bin/chromedriver`
3. 以上都不存在时，由 Selenium 4 内置的 Selenium Manager 自动匹配版本（Windows 本地使用 Selenium Manager）

## 使用方法

### 本地运行

#### 方法一：通过环境变量配置

##### 单账户配置

```bash
# Windows (PowerShell)
$env:RAINYUN_USER = "your_username"
$env:RAINYUN_PASS = "your_password"

# Linux/macOS
export RAINYUN_USER="your_username"
export RAINYUN_PASS="your_password"

# 运行脚本
python rainyun.py
```

##### 多账户配置

支持多行格式，每行一个用户名/密码，数量不匹配会直接失败。Cap 验证可能复用同进程环境，本地多账号建议在 Linux 下用 `CHECKIN_ACCOUNT_INDEX` 配合 `xvfb-run` 按原始序号启动独立进程，线上由 Actions 矩阵自动隔离：

```bash
# Windows (PowerShell)
$env:RAINYUN_USER = "user1`nuser2`nuser3"
$env:RAINYUN_PASS = "pass1`npass2`npass3"

# Linux/macOS
export RAINYUN_USER="user1\nuser2\nuser3"
export RAINYUN_PASS="pass1\npass2\npass3"

# 运行脚本
python rainyun.py
```

脚本只读取进程环境变量，不自动加载 `.env` 文件。需要固定配置时，请在终端、IDE 运行配置或系统环境中显式设置。

### 使用 GitHub Actions 自动签到

![GitHub Actions](https://img.shields.io/badge/GitHub%20Actions-Automated-2088FF?style=flat-square&logo=github-actions&logoColor=white)

1. Fork 本仓库
2. 进入仓库的 `Settings` > `Secrets and variables` > `Actions`。Actions 不读取或缓存 Cookie，矩阵缓存键使用独立 HMAC 密钥。请先为 `ACCOUNT_KEY_SECRET` 生成至少 16 字节随机值（`python -c "import secrets; print(secrets.token_hex(32))"`）
3. 添加以下密钥：

| Secret名称 | 说明 | 必需 |
|-----------|------|------|
| RAINYUN_USER | 雨云用户名（支持多行，每行一个用户名） | ✅ |
| RAINYUN_PASS | 雨云密码（支持多行，每行一个密码，需与用户名数量匹配） | ✅ |
| ACCOUNT_KEY_SECRET | 账号缓存键与本地 Cookie 文件名使用的 HMAC 密钥（至少 16 字节随机值） | ✅ |

4. 可选的通知推送配置（工作流只转发以下渠道，其他通知配置仅本地运行生效）：

| Secret名称 | 说明 | 推送方式 |
|-----------|------|----------|
| PUSH_PLUS_TOKEN | Push+用户令牌 | 微信 |
| PUSH_PLUS_USER | Push+群组编码（可选） | 微信 |
| SMTP_SERVER | SMTP服务器地址 | 邮件 |
| SMTP_SSL | `true` 使用隐式 SMTPS；其他安全假值强制 STARTTLS，均校验证书与主机名 | 邮件 |
| SMTP_EMAIL | 邮箱地址 | 邮件 |
| SMTP_PASSWORD | 邮箱密码 | 邮件 |
| SMTP_NAME | 发件人姓名 | 邮件 |
| BARK_PUSH | Bark设备码或完整URL | iOS |
| DD_BOT_SECRET | 钉钉机器人密钥 | 钉钉 |
| DD_BOT_TOKEN | 钉钉机器人令牌 | 钉钉 |
| FSKEY | 飞书Webhook密钥 | 飞书 |
| TG_BOT_TOKEN | Telegram机器人令牌 | Telegram |
| TG_USER_ID | Telegram用户ID | Telegram |
| PUSH_KEY | Server酱密钥 | Server酱 |

5. 工作流每天北京时间 00:40（UTC 16:40）自动运行，也可以手动触发。GitHub 对低活跃仓库的定时任务可能延迟数小时，延迟后仍落在同一自然日，不影响当日签到；若计划点被整次丢弃，可由手动触发补跑

   - 手动输入：`notify` 默认 `false`（不推送、不自动补跑），`account_index` 可只调试第 N 个账号；`retry_indexes` 与 `is_retry` 由补跑自动传入。
   - 可选 **Variables**：`HITOKOTO`（`false` 关闭随机一言）、`NOTIFY_ONLY_FAILURE`（`true` 仅失败时通知）。
   - 执行流程：`test → prepare → sign-in × N → collect → report`。单账号失败不取消其他账号，`collect` 判失败后由 `retry` 仅补跑失败序号；每账号均为独立全新 runner，不缓存 Cookie，成功账号写入本账号日期状态后跳过重复执行。
   - `test`、`prepare`、`collect` 或 `retry` 早期失败且开启通知时，由 `early-failure-notify` 发送纯 curl 告警；正常签到结果由 `report` 汇总发送一条。

## 配置说明

### 环境变量

> 表中「默认值」为代码内置默认值；GitHub Actions 工作流会在 `rainyun-sign.yml` 中覆盖部分值。

| 变量名 | 说明 | 默认值 | 必需 |
|--------|------|--------|------|
| RAINYUN_USER | 雨云用户名（支持多行，每行一个用户名） | - | ✅ |
| RAINYUN_PASS | 雨云密码（支持多行，每行一个密码，需与用户名数量匹配） | - | ✅ |
| MAX_WORKERS | 最大并发线程数（上限 4，避免同时启动过多 Chrome 耗尽内存） | 2 | ❌ |
| MAX_RETRIES | 失败账号的最大重试轮数（总尝试次数 = 该值 + 1） | 2 | ❌ |
| CHECKIN_RETRY_WAIT | 每轮重试前的等待秒数 | 60 | ❌ |
| CHECKIN_ACCOUNT_INDEX | 仅执行第 N 个原始账号（1 起，0 或留空 = 全部）；Actions 每个矩阵作业固定为自己的原始序号，成功状态按账号缓存 | 0 | ❌ |
| MAX_DELAY | 账号错峰启动的随机延时上限（秒，实际在 5 与该值之间随机；该值小于 5 时下界同取该值） | 15 | ❌ |
| TIMEOUT | 元素等待超时（**毫秒**） | 15000 | ❌ |
| CHROMEDRIVER_PATH | 指定 ChromeDriver 可执行文件路径；留空则依次尝试 `/usr/local/bin/chromedriver`、`/usr/bin/chromedriver`，都不存在时由 Selenium Manager 自动管理 | - | ❌ |
| LINUX_MODE | 是否为 Linux 环境（默认按实际平台自动判断，一般无需设置）。是否无头由 `HEADLESS` 与 `DISPLAY` 决定 | 自动 | ❌ |
| HEADLESS | 是否使用无头浏览器（true/false）。CI 需设为 `false`，Cap 验证依赖有头模式；Linux 无 `DISPLAY` 会回退无头并报错 | false | ❌ |
| DEBUG | 是否启用调试模式（true/false，附加 Chrome detach 选项） | false | ❌ |
| COOKIE_PERSISTENCE | 是否允许本地 Cookie 加密持久化；Actions 固定 `false` | true | ❌ |
| COOKIE_ENCRYPTION_KEY | 可选 Fernet 密钥；未设置时在 `temp/cookie.key` 自动生成（权限 `0600`） | 自动生成 | ❌ |
| CAPTCHA_IMAGE_HOSTS | 额外允许的验证码图片域名白名单（逗号分隔，支持 `.example.com` 后缀）；默认仅允许雨云域名 | - | ❌ |
| NOTIFY_ONLY_FAILURE | 仅在有失败账号时推送通知（true/false） | false | ❌ |
| NOTIFY_ENABLED | 是否推送通知（设为 `false` 可静默运行，主要供手动调试使用） | true | ❌ |
| HITOKOTO | 是否在通知末尾附加随机一言（true/false）。关闭可省去一次外部请求 | true | ❌ |
| SKIP_PUSH_TITLE | 标题匹配任意一行时跳过推送（多行分隔） | - | ❌ |

### 关键设置

- 账号错峰启动：随机延时 5 ~ `MAX_DELAY` 秒（默认 5-15 秒）
- 元素等待超时：`TIMEOUT` 默认 15000 毫秒（即 15 秒）
- 页面加载超时：60 秒（避免页面挂起时长时间阻塞）
- 验证码识别使用 ICR 模块，支持旋转分析和模板匹配；验证码最多尝试 5 次
- 验证码图片全程内存传递，不写入共享文件，多账号并发互不影响
- Cap 验证：需 Xvfb 有头模式，不注入伪造 UA、指纹或令牌钩子；仅保留移除 Selenium `cdc_` 标记的最小兼容清理，否则 PoW 无法完成、签到会停在验证环节
- Cap 验证的四个前提：① 窗口尺寸必须小于虚拟屏幕（当前为 1260×900，屏幕为 1280×1024）；② 不注入伪造 UA；③ 禁用后台定时器节流；④ 点击验证按钮前产生真实鼠标轨迹（落点取页面中下部，避开顶部导航栏）
- Cap 领取确认窗口 120 秒（实测 13~35 秒完成，约 3.5 倍余量）；线上单账号作业 `timeout-minutes: 25`

### 通知机制

为保证「失败一定有通知」且「每轮最多一条」，脚本内通知与工作流兜底通知互斥：

| 场景 | 工作流状态 | 通知来源 |
|------|-----------|---------|
| 签到正常结束 | 有失败时 failure，否则 success | 脚本内汇总一条；全部此前已签到或 `NOTIFY_ONLY_FAILURE=true` 且无失败时跳过 |
| 账号失败且开启通知 | failure | `collect` 判失败，`retry` 仅把失败序号交给新运行；成功账号不重复执行 |
| 单元测试、矩阵准备、汇总或补跑派发失败 | failure | `early-failure-notify` 纯 curl 告警（仅在定时或手动开启通知时） |
| `report` 作业自身失败 | failure | `report` 内联纯 curl 兜底通知 |

- 通知内容包含运行时间（北京时间）、触发方式（定时任务/手动触发）、运行日志链接
- 手动触发 `notify=false` 时不推送、不自动补跑；失败仍使工作流失败
- `report` 正常送达时写入 `.notify_sent` 标记，内联兜底检测到标记后不再补发
- 各渠道仅在业务确认成功时返回成功；所有可配置远端地址仅允许 HTTPS，SMTP 校验证书并使用 SMTPS 或 STARTTLS；Telegram 代理仅支持 HTTPS（`TG_PROXY_SCHEME` 固定为 `https`，其他值拒绝发送）
- 自定义 JSON Webhook 先解析模板，再仅替换字符串值中的 `$title`/`$content`，内容不能闭合引号注入字段；HTTP 通知地址会被拒绝
- **兜底与早期失败通知只支持 Server 酱、Bark、飞书三种渠道**（Python 或依赖尚未就绪时只能用纯 curl）。若只配置 SMTP、钉钉、Telegram 等渠道，正常汇总可通知，但依赖安装失败等早期错误收不到告警——建议至少额外配置 `PUSH_KEY`

## Cookie 缓存功能

### 本地缓存

- Cookie 以 Fernet 认证密文保存在 `temp/cookies/<密钥化HMAC前16位>.json`，目录权限 `0700`，Cookie 文件、密钥与临时文件权限 `0600`
- 密钥来自 `COOKIE_ENCRYPTION_KEY`；未设置时自动生成 `temp/cookie.key`
- 旧版明文与旧确定性哈希文件读取成功后自动迁移并移除旧文件
- 有效期由雨云服务端决定；密钥无效、Cookie 失效或鉴权失败时回退账号密码登录，不降级明文

### GitHub Actions 缓存

- **不缓存 Cookie**：工作流固定 `COOKIE_PERSISTENCE=false`；仅缓存 pip 依赖与账号级签到日期
- 签到状态键 `rainyun-account-state-<HMAC>-<序号>-<日期>-<run_id>`，HMAC 使用独立 `ACCOUNT_KEY_SECRET`
- 每次运行在独立 runner 通过账号密码登录；旧版 Cookie 缓存应删除，GitHub 缓存不作为凭据保密存储

## 并发与重试机制

### 并发处理

本地兼容模式可在单进程内并发处理多个账号，并对失败账号按轮重试；Cap 验证存在同进程环境复用风险，实际多账号优先使用独立进程或下述 Actions 矩阵：

```
开始并发处理 N 个账户...
    ↓
[Worker-1] 处理账户 1
[Worker-2] 处理账户 2  (并发执行)
    ↓
收集失败账户
    ↓
等待 5-15 秒
    ↓
第 1 轮重试失败账户
    ↓
...
```

### 重试策略

- 本地同进程等待所有账户完成后统一重试失败账户；Actions 单账号只尝试一次（`MAX_RETRIES=0`）
- 同进程每轮重试前等待 `CHECKIN_RETRY_WAIT` 秒（默认 60 秒）
- 本地重试轮数由 `MAX_RETRIES` 控制（默认 2，即最多 3 次尝试）
- Actions 仅将失败账号序号交给 5 分钟后的新 `workflow_dispatch`，在全新 runner 重新取得 Cap 挑战，不在原环境重放同一 token

## 测试

项目包含回归测试（`unittest`，**不访问真实雨云账号、不触发真实签到或推送**）：

```bash
# 在项目根目录执行
python -m unittest discover -s tests -v
```

共 162 项，覆盖：账号解析与配置校验、签到按钮分类、奖励档位匹配、`run_checkin` 关键分支、通知成功/失败契约、TLS/HTTPS、日志与响应体脱敏、本地 Cookie 认证加密与旧文件迁移、Actions 禁止 Cookie 缓存、账号隔离矩阵、失败子集补跑、损坏与 NaN 结果聚合、合并通知、禁用令牌钩子与最小 `cdc_` 清理、SSRF 白名单、JSON Webhook 安全、重试计数、ICR 退化轮廓、工作流固定 SHA 等。

## 常见问题

### 1. Linux 系统怎么使用？

参考 [Linux 环境配置指南](https://github.com/SerendipityR-2022/Rainyun-Qiandao/issues/1#issuecomment-3096198779)。

### 2. 找不到元素或等待超时，报错 `NoSuchElementException`/`TimeoutException`

- 网页加载缓慢，尝试延长超时等待时间
- 更换连接性更好的网络环境
- 确认 Chrome 浏览器版本与系统兼容

### 3. 验证码识别失败

ICR 模块使用旋转分析和模板匹配算法，识别率较高，脚本会自动重试。若卡在 Cap 验证（点击后无反应、按钮不变「已完成」），常见原因有三类：① 没有 `DISPLAY`（Linux 需用 `xvfb-run` 以有头模式运行，且不要设置 `HEADLESS=true`）；② 窗口尺寸超出虚拟屏幕；③ 没有真实鼠标轨迹或 `cdc_` 标记未清理。当前默认已不注入伪造 UA/指纹，并保留 1260×900 窗口、真实指针移动和最小 `cdc_` 清理。

### 4. 依赖安装失败

确保 Python 版本为 3.9+，使用以下命令安装依赖：

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

如果遇到依赖冲突，可以尝试：

```bash
pip install --upgrade pip setuptools wheel
pip install -r requirements.txt
```

### 5. GitHub Actions 中 Chrome 初始化失败

- 确保 Chrome 和 ChromeDriver 版本匹配
- 检查 GitHub Actions 日志中的错误信息
- CI 需用 `xvfb-run` 以有头模式运行：无头模式下 Cap 验证无法完成，签到会停在验证环节

### 6. 多账户并发时出现端口冲突

GitHub Actions 为每个账号分配全新 runner 与 Xvfb，不存在端口共享；本地建议按 `CHECKIN_ACCOUNT_INDEX` 拆分独立进程与 `xvfb-run`。签到接口返回 HTTP 400 时脚本先复查页面与积分，确认未生效则只记录脱敏响应并交由全新 runner 补跑，不在原环境重放同一 token。

## GitHub Actions 缓存与执行环境

工作流仅缓存 pip 依赖与账号级签到日期状态，不下载或缓存 Chrome/ChromeDriver，不缓存任何 Cookie 或会话凭据。全部官方 Action 固定到完整提交 SHA；验证码图片下载仅允许授权 HTTPS 域名、443 端口与公网解析 IP，逐跳校验重定向并固定连接地址，防止 SSRF 与 DNS 重绑定。

## 版本历史

### v2.8 (2026-12-16)

- 🐛 修复多账号隔离与补跑：Actions 每账号独立全新 runner，`collect` 汇总失败序号，`retry` 仅通知新运行补跑失败账号
- 🔒 Actions 不再读取、写入或缓存 Cookie；本地 Cookie 改为 Fernet 认证加密、权限 `0600` 和密钥化 HMAC 文件名，旧文件读取成功后迁移
- 🔒 通知渠道改为严格成功/失败契约；所有可配置端点与 Telegram 代理强制 TLS，SMTP 验证证书并使用 SMTPS/STARTTLS；JSON Webhook 仅替换字符串值，避免字段注入
- 🔒 验证码图片下载逐跳限制授权 HTTPS 域名、端口与公网 IP 并固定连接地址，防止 SSRF/DNS 重绑定；日志和响应体内的 token/Bearer 凭据统一脱敏
- 🔧 修复新领取误标已完成、签到 400 未复查页面、账号密码错配截断、损坏/NaN 结果导致汇总崩溃、重试计数错误；工作流 Action 固定完整提交 SHA，移除第三方保活 Action 并补齐早期失败告警
- ✅ 工作流增加 162 项回归测试，覆盖通知契约、TLS、SSRF、加密 Cookie、账号矩阵、失败子集补跑与文档约束

### v2.7 (2026-12-12)

- 🐛 修复 Cap 人机验证无法通过：窗口超出虚拟屏幕、伪造 UA、无鼠标轨迹，都会导致验证看似通过但领取被拒
- 🐛 修复签到结果误判：已领取被判为失败、奖励档位可能误选成抽奖券
- 🐛 修复需绑定账号反复重试空耗时长，以及验证按钮未出现时丢失诊断信息
- 🐛 修复通知明细漏掉异常账号、Server 酱失败原因不可读
- ✨ 定时调整为每天北京时间 00:40 单时段，并新增仓库保活避免 60 天不活跃被禁用
- ✨ 新增 `CHECKIN_ACCOUNT_INDEX`，可只执行指定账号做单账号验证
- 🔧 兜底通知扩展为 Server 酱 / Bark / 飞书；Cookie 与临时文件不再依赖启动目录

### v2.6 (2026-12-07)

- 🐛 修复签到实际未生效：雨云改版后签到入口与流程变更，原实现点到其他任务的同名按钮，积分长期不增加却显示成功；现适配新流程，并改为按「已领取」状态校验
- 🐛 修复定时任务在 Ubuntu 26.04 runner 上全部失败（Python 3.9 不再提供构建）
- ✨ 定时改为三个时段互为补跑，规避 GitHub 定时任务延迟数小时乃至整次跳过；当日已签到后其余时段自动跳过
- ✨ 异常可定位：区分密码错误与登录超时；海外 IP 被拦截时直接给出结论
- 🔒 通知失败不再静默，日志中用户名脱敏，弱哈希改用 SHA-256
- ✨ 工作流增加单元测试门禁，测试不通过不执行签到

### v2.5 (2026-02-23)

- ✨ 新增随机浏览器指纹功能
- ✨ 新增 Cookie 缓存功能，支持免密登录
- ✨ 新增并发处理支持，可配置最大线程数
- ✨ 新增批量重试机制，等待所有账户完成后统一重试
- ✨ 新增页面加载超时处理和重试机制
- 🐛 修复 GitHub Actions 中 Chrome 初始化失败问题
- 🐛 修复多账户并发时的端口冲突问题
- 🐛 修复登录流程检测问题
- 📝 更新 GitHub Actions 工作流配置

### v2.4 (2026-02-12)

- ✨ 新增云端版本配置

### v2.3 (2026-02-11)

- ✨ 新增 ICR 验证码识别模块（旋转分析+模板匹配）
- ✨ 支持多账户签到
- ✨ 集成 7 种通知推送方式
- 🐛 修复 wait 变量作用域问题
- 🐛 修复 ChromeDriver 执行格式错误
- 🐛 修复依赖冲突问题
- 📝 更新 GitHub Actions 配置

## 贡献指南

欢迎提交 Issue 和 Pull Request 来改进本项目：

1. Fork 本仓库
2. 创建您的特性分支 (`git checkout -b feature/amazing-feature`)
3. 提交您的更改 (`git commit -m 'Add some amazing feature'`)
4. 推送到分支 (`git push origin feature/amazing-feature`)
5. 开启一个 Pull Request

## 许可证

![License](https://img.shields.io/badge/license-GPL%20v3.0-green.svg?style=flat-square)

本项目采用 GNU GENERAL PUBLIC LICENSE 许可证 - 查看 [LICENSE](LICENSE) 文件了解详情。

## 免责声明

- 本工具仅用于学习和个人使用
- 使用本工具应遵守雨云官方的用户协议和相关规定
- 作者不对因使用本工具可能产生的任何后果负责

## 工具依赖

- [Selenium](https://www.selenium.dev/) - 自动化测试工具
- [OpenCV](https://opencv.org/) - 开源计算机视觉库

## 鸣谢

- [SerendipityR-2022](https://github.com/SerendipityR-2022) - 项目初始版本
- [LeapYa](https://github.com/LeapYa/Rainyun-Qiandao) - 多账号并发签到、浏览器指纹随机化注入、Cookie 持久化与失效检测、Docker ChromeDriver 适配逻辑

---

![GitHub last commit](https://img.shields.io/github/last-commit/chizw/Rainyun-Qiandao?style=flat-square)
![GitHub issues](https://img.shields.io/github/issues/chizw/Rainyun-Qiandao?style=flat-square)
![GitHub closed issues](https://img.shields.io/github/issues-closed/chizw/Rainyun-Qiandao?style=flat-square)
