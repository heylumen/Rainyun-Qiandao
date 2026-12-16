#!/usr/bin/env python3
# _*_ coding:utf-8 _*_
import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.parse
import smtplib
import ssl
from email.mime.text import MIMEText
from email.header import Header
from email.utils import formataddr

import requests

# 原先的 print 函数和主线程的锁
_print = print
mutex = threading.Lock()


# 定义新的 print 函数
def print(text, *args, **kw):
    """
    使输出有序进行，不出现多线程同一时间输出导致错乱的问题。
    """
    with mutex:
        _print(text, *args, **kw)


# 通知服务
# fmt: off
push_config = {
    'HITOKOTO': True,                  # 启用一言（随机句子）

    'BARK_PUSH': '',                    # bark IP 或设备码，例：https://api.day.app/DxHcxxxxxRxxxxxxcm/
    'BARK_ARCHIVE': '',                 # bark 推送是否存档
    'BARK_GROUP': '',                   # bark 推送分组
    'BARK_SOUND': '',                   # bark 推送声音
    'BARK_ICON': '',                    # bark 推送图标
    'BARK_LEVEL': '',                   # bark 推送时效性
    'BARK_URL': '',                     # bark 推送跳转URL

    'CONSOLE': False,                    # 控制台输出

    'DD_BOT_SECRET': '',                # 钉钉机器人的 DD_BOT_SECRET
    'DD_BOT_TOKEN': '',                 # 钉钉机器人的 DD_BOT_TOKEN

    'FSKEY': '',                        # 飞书机器人的 FSKEY

    'GOBOT_URL': '',                    # go-cqhttp
                                        # 推送到个人QQ：http://127.0.0.1/send_private_msg
                                        # 群：http://127.0.0.1/send_group_msg
    'GOBOT_QQ': '',                     # go-cqhttp 的推送群或用户
                                        # GOBOT_URL 设置 /send_private_msg 时填入 user_id=个人QQ
                                        #               /send_group_msg   时填入 group_id=QQ群
    'GOBOT_TOKEN': '',                  # go-cqhttp 的 access_token

    'GOTIFY_URL': '',                   # gotify地址,如https://push.example.de:8080
    'GOTIFY_TOKEN': '',                 # gotify的消息应用token
    'GOTIFY_PRIORITY': 0,               # 推送消息优先级,默认为0

    'IGOT_PUSH_KEY': '',                # iGot 聚合推送的 IGOT_PUSH_KEY

    'PUSH_KEY': '',                     # server 酱的 PUSH_KEY，兼容旧版与 Turbo 版

    'DEER_KEY': '',                     # PushDeer 的 PUSHDEER_KEY
    'DEER_URL': '',                     # PushDeer 的 PUSHDEER_URL

    'CHAT_URL': '',                     # synology chat url
    'CHAT_TOKEN': '',                   # synology chat token

    'PUSH_PLUS_TOKEN': '',              # push+ 微信推送的用户令牌
    'PUSH_PLUS_USER': '',               # push+ 微信推送的群组编码

    'WE_PLUS_BOT_TOKEN': '',            # 微加机器人的用户令牌
    'WE_PLUS_BOT_RECEIVER': '',         # 微加机器人的消息接收者
    'WE_PLUS_BOT_VERSION': 'pro',          # 微加机器人的调用版本

    'QMSG_KEY': '',                     # qmsg 酱的 QMSG_KEY
    'QMSG_TYPE': '',                    # qmsg 酱的 QMSG_TYPE

    'QYWX_ORIGIN': '',                  # 企业微信代理地址

    'QYWX_AM': '',                      # 企业微信应用

    'QYWX_KEY': '',                     # 企业微信机器人

    'TG_BOT_TOKEN': '',                 # tg 机器人的 TG_BOT_TOKEN
    'TG_USER_ID': '',                   # tg 机器人的 TG_USER_ID
    'TG_API_HOST': '',                  # tg 代理 api
    'TG_PROXY_AUTH': '',                # tg 代理认证参数
    'TG_PROXY_HOST': '',                # tg 机器人的 TG_PROXY_HOST
    'TG_PROXY_PORT': '',                # tg 机器人的 TG_PROXY_PORT
    'TG_PROXY_SCHEME': 'https',         # TG 代理协议，仅允许 https

    'AIBOTK_KEY': '',                   # 智能微秘书 个人中心的apikey 文档地址：http://wechat.aibotk.com/docs/about
    'AIBOTK_TYPE': '',                  # 智能微秘书 发送目标 room 或 contact
    'AIBOTK_NAME': '',                  # 智能微秘书  发送群名 或者好友昵称和type要对应好

    'SMTP_SERVER': '',                  # SMTP 发送邮件服务器，形如 smtp.exmail.qq.com:465
    'SMTP_SSL': 'false',                # SMTP 发送邮件服务器是否使用 SSL，填写 true 或 false
    'SMTP_EMAIL': '',                   # SMTP 收发件邮箱，通知将会由自己发给自己
    'SMTP_PASSWORD': '',                # SMTP 登录密码，也可能为特殊口令，视具体邮件服务商说明而定
    'SMTP_NAME': '',                    # SMTP 收发件人姓名，可随意填写

    'PUSHME_KEY': '',                   # PushMe 的 PUSHME_KEY
    'PUSHME_URL': '',                   # PushMe 的 PUSHME_URL

    'CHRONOCAT_QQ': '',                 # qq号
    'CHRONOCAT_TOKEN': '',              # CHRONOCAT 的token
    'CHRONOCAT_URL': '',                # CHRONOCAT的url地址

    'WEBHOOK_URL': '',                  # 自定义通知 请求地址
    'WEBHOOK_BODY': '',                 # 自定义通知 请求体
    'WEBHOOK_HEADERS': '',              # 自定义通知 请求头
    'WEBHOOK_METHOD': '',               # 自定义通知 请求方法
    'WEBHOOK_CONTENT_TYPE': '',         # 自定义通知 content-type

    'NTFY_URL': '',                     # ntfy地址,如https://ntfy.sh
    'NTFY_TOPIC': '',                   # ntfy的消息应用topic
    'NTFY_PRIORITY':'3',                # 推送消息优先级,默认为3
}
# fmt: on

for k in push_config:
    if os.getenv(k):
        v = os.getenv(k)
        push_config[k] = v


def _strict_bool(value):
    """严格解析布尔配置；无法识别的值返回 None，由调用方失败关闭。"""
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off", ""):
        return False
    return None


def _require_https_url(url):
    """可配置远端端点一律要求带主机名的 HTTPS；本地/HTTP 端点由用户改 TLS 代理。"""
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
        return (parsed.scheme.lower() == "https" and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


def bark(title: str, content: str) -> None:
    """
    使用 bark 推送消息。
    """
    if not push_config.get("BARK_PUSH"):
        print("bark 服务的 BARK_PUSH 未设置!!\n取消推送")
        return
    print("bark 服务启动")

    if push_config.get("BARK_PUSH").startswith("http"):
        url = f'{push_config.get("BARK_PUSH")}'
        if not url.lower().startswith("https://"):
            print("bark 仅允许 HTTPS URL，拒绝发送")
            return False
    else:
        url = f'https://api.day.app/{push_config.get("BARK_PUSH")}'

    bark_params = {
        "BARK_ARCHIVE": "isArchive",
        "BARK_GROUP": "group",
        "BARK_SOUND": "sound",
        "BARK_ICON": "icon",
        "BARK_LEVEL": "level",
        "BARK_URL": "url",
    }
    data = {
        "title": title,
        "body": content,
    }
    for pair in filter(
        lambda pairs: pairs[0].startswith("BARK_")
        and pairs[0] != "BARK_PUSH"
        and pairs[1]
        and bark_params.get(pairs[0]),
        push_config.items(),
    ):
        data[bark_params.get(pair[0])] = pair[1]
    headers = {"Content-Type": "application/json;charset=utf-8"}
    response = requests.post(
        url=url, data=json.dumps(data), headers=headers, timeout=15
    ).json()

    if response["code"] == 200:
        print("bark 推送成功！")
        return True
    print("bark 推送失败！")
    return False


def console(title: str, content: str) -> None:
    """
    使用 控制台 推送消息。
    """
    print(f"{title}\n\n{content}")
    return True


def dingding_bot(title: str, content: str) -> None:
    """
    使用 钉钉机器人 推送消息。
    """
    if not push_config.get("DD_BOT_SECRET") or not push_config.get("DD_BOT_TOKEN"):
        print("钉钉机器人 服务的 DD_BOT_SECRET 或者 DD_BOT_TOKEN 未设置!!\n取消推送")
        return
    print("钉钉机器人 服务启动")

    timestamp = str(round(time.time() * 1000))
    secret_enc = push_config.get("DD_BOT_SECRET").encode("utf-8")
    string_to_sign = "{}\n{}".format(timestamp, push_config.get("DD_BOT_SECRET"))
    string_to_sign_enc = string_to_sign.encode("utf-8")
    hmac_code = hmac.new(
        secret_enc, string_to_sign_enc, digestmod=hashlib.sha256
    ).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
    url = f'https://oapi.dingtalk.com/robot/send?access_token={push_config.get("DD_BOT_TOKEN")}&timestamp={timestamp}&sign={sign}'
    headers = {"Content-Type": "application/json;charset=utf-8"}
    data = {"msgtype": "text", "text": {"content": f"{title}\n\n{content}"}}
    response = requests.post(
        url=url, data=json.dumps(data), headers=headers, timeout=15
    ).json()

    if not response["errcode"]:
        print("钉钉机器人 推送成功！")
        return True
    print("钉钉机器人 推送失败！")
    return False


def feishu_bot(title: str, content: str) -> None:
    """
    使用 飞书机器人 推送消息。
    """
    if not push_config.get("FSKEY"):
        print("飞书 服务的 FSKEY 未设置!!\n取消推送")
        return
    print("飞书 服务启动")

    url = f'https://open.feishu.cn/open-apis/bot/v2/hook/{push_config.get("FSKEY")}'
    data = {"msg_type": "text", "content": {"text": f"{title}\n\n{content}"}}
    response = requests.post(url, data=json.dumps(data), timeout=15).json()

    if response.get("StatusCode") == 0 or response.get("code") == 0:
        print("飞书 推送成功！")
        return True
    print("飞书 推送失败！HTTP 状态或业务码异常")
    return False


def go_cqhttp(title: str, content: str) -> None:
    """
    使用 go_cqhttp 推送消息。
    """
    if not push_config.get("GOBOT_URL") or not push_config.get("GOBOT_QQ"):
        print("go-cqhttp 服务的 GOBOT_URL 或 GOBOT_QQ 未设置!!\n取消推送")
        return
    print("go-cqhttp 服务启动")

    if not _require_https_url(push_config.get("GOBOT_URL")):
        print("go-cqhttp 的 GOBOT_URL 仅允许 HTTPS，拒绝发送凭据")
        return False
    url = f'{push_config.get("GOBOT_URL")}?access_token={push_config.get("GOBOT_TOKEN")}&{push_config.get("GOBOT_QQ")}&message=标题:{title}\n内容:{content}'
    response = requests.get(url, timeout=15).json()

    if response["status"] == "ok":
        print("go-cqhttp 推送成功！")
        return True
    print("go-cqhttp 推送失败！")
    return False


def gotify(title: str, content: str) -> None:
    """
    使用 gotify 推送消息。
    """
    if not push_config.get("GOTIFY_URL") or not push_config.get("GOTIFY_TOKEN"):
        print("gotify 服务的 GOTIFY_URL 或 GOTIFY_TOKEN 未设置!!\n取消推送")
        return
    print("gotify 服务启动")

    if not _require_https_url(push_config.get("GOTIFY_URL")):
        print("gotify 的 GOTIFY_URL 仅允许 HTTPS，拒绝发送 token")
        return False
    url = f'{push_config.get("GOTIFY_URL")}/message?token={push_config.get("GOTIFY_TOKEN")}'
    data = {
        "title": title,
        "message": content,
        "priority": push_config.get("GOTIFY_PRIORITY"),
    }
    response = requests.post(url, data=data, timeout=15).json()

    if response.get("id"):
        print("gotify 推送成功！")
        return True
    print("gotify 推送失败！")
    return False


def iGot(title: str, content: str) -> None:
    """
    使用 iGot 推送消息。
    """
    if not push_config.get("IGOT_PUSH_KEY"):
        print("iGot 服务的 IGOT_PUSH_KEY 未设置!!\n取消推送")
        return
    print("iGot 服务启动")

    url = f'https://push.hellyw.com/{push_config.get("IGOT_PUSH_KEY")}'
    data = {"title": title, "content": content}
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    response = requests.post(url, data=data, headers=headers, timeout=15).json()

    if response["ret"] == 0:
        print("iGot 推送成功！")
        return True
    print("iGot 推送失败！")
    return False


def serverJ(title: str, content: str) -> None:
    """
    通过 serverJ 推送消息。
    """
    if not push_config.get("PUSH_KEY"):
        # 配置缺失属于契约被破坏：add_notify_function 只会收进已配置的渠道，
        # 若仍被调用说明调用方式有误。必须抛出，让 send() 计为失败，
        # 否则「实际什么都没发」会被误判为已成功通知，进而跳过兜底通知。
        raise ValueError("serverJ 服务的 PUSH_KEY 未设置")
    print("serverJ 服务启动")

    data = {"text": title, "desp": content.replace("\n", "\n\n")}

    match = re.match(r'sctp(\d+)t', push_config.get("PUSH_KEY"))
    if match:
        num = match.group(1)
        url = f'https://{num}.push.ft07.com/send/{push_config.get("PUSH_KEY")}.send'
    else:
        url = f'https://sctapi.ftqq.com/{push_config.get("PUSH_KEY")}.send'

    resp = requests.post(url, data=data, timeout=15)

    try:
        response = resp.json()
    except ValueError:
        # 网关错误或限流页可能返回 HTML，此时 .json() 会抛 JSONDecodeError。
        # 只输出状态码与脱敏片段：URL 内嵌 PUSH_KEY，绝不能打印
        snippet = re.sub(r"[A-Za-z0-9_\-]{16,}", "***", (resp.text or "")[:80])
        raise RuntimeError(
            f"serverJ 响应非 JSON（HTTP {resp.status_code}）：{snippet}")

    if response.get("errno") == 0 or response.get("code") == 0:
        print("serverJ 推送成功！")
        return True
    # 业务失败必须抛出让 send() 感知；错误文案脱敏后仅保留短诊断信息。
    detail = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[邮箱已脱敏]",
                    str(response.get("message") or ""))
    detail = re.sub(r"[A-Za-z0-9_\-]{24,}", "[令牌已脱敏]", detail)[:120]
    raise RuntimeError(f"serverJ 推送失败！HTTP {resp.status_code}：{detail}")


def pushdeer(title: str, content: str) -> None:
    """
    通过PushDeer 推送消息
    """
    if not push_config.get("DEER_KEY"):
        print("PushDeer 服务的 DEER_KEY 未设置!!\n取消推送")
        return
    print("PushDeer 服务启动")
    data = {
        "text": title,
        "desp": content,
        "type": "markdown",
        "pushkey": push_config.get("DEER_KEY"),
    }
    url = "https://api2.pushdeer.com/message/push"
    if push_config.get("DEER_URL"):
        url = push_config.get("DEER_URL")
    if not _require_https_url(url):
        print("PushDeer 的 DEER_URL 仅允许 HTTPS，拒绝发送")
        return False

    response = requests.post(url, data=data, timeout=15).json()

    if len(response.get("content").get("result")) > 0:
        print("PushDeer 推送成功！")
        return True
    print("PushDeer 推送失败！")
    return False


def chat(title: str, content: str) -> None:
    """
    通过Chat 推送消息
    """
    if not push_config.get("CHAT_URL") or not push_config.get("CHAT_TOKEN"):
        print("chat 服务的 CHAT_URL或CHAT_TOKEN 未设置!!\n取消推送")
        return
    print("chat 服务启动")
    data = "payload=" + json.dumps({"text": title + "\n" + content})
    url = push_config.get("CHAT_URL") + push_config.get("CHAT_TOKEN")
    if not url.lower().startswith("https://"):
        print("Chat 通知仅允许 HTTPS URL，拒绝发送")
        return False
    response = requests.post(url, data=data, timeout=15)

    if response.status_code == 200:
        print("Chat 推送成功！")
        return True
    print("Chat 推送失败！")
    return False


def pushplus_bot(title: str, content: str) -> None:
    """
    通过 push+ 推送消息。
    """
    if not push_config.get("PUSH_PLUS_TOKEN"):
        print("PUSHPLUS 服务的 PUSH_PLUS_TOKEN 未设置!!\n取消推送")
        return
    print("PUSHPLUS 服务启动")

    url = "https://www.pushplus.plus/send"
    data = {
        "token": push_config.get("PUSH_PLUS_TOKEN"),
        "title": title,
        "content": content,
        "topic": push_config.get("PUSH_PLUS_USER"),
    }
    body = json.dumps(data).encode(encoding="utf-8")
    headers = {"Content-Type": "application/json"}
    response = requests.post(url=url, data=body, headers=headers, timeout=15).json()

    if response.get("code") == 200:
        print("PUSHPLUS 推送成功！")
        return True

    # 旧域名仅允许 HTTPS，不能为兼容而明文回传 token。
    url_old = "https://pushplus.hxtrip.com/send"
    headers["Accept"] = "application/json"
    response = requests.post(url=url_old, data=body, headers=headers, timeout=15).json()
    if response.get("code") == 200:
        print("PUSHPLUS(hxtrip) 推送成功！")
        return True
    print("PUSHPLUS 推送失败！")
    return False


def weplus_bot(title: str, content: str) -> None:
    """
    通过 微加机器人 推送消息。
    """
    if not push_config.get("WE_PLUS_BOT_TOKEN"):
        print("微加机器人 服务的 WE_PLUS_BOT_TOKEN 未设置!!\n取消推送")
        return
    print("微加机器人 服务启动")

    template = "txt"
    if len(content) > 800:
        template = "html"

    url = "https://www.weplusbot.com/send"
    data = {
        "token": push_config.get("WE_PLUS_BOT_TOKEN"),
        "title": title,
        "content": content,
        "template": template,
        "receiver": push_config.get("WE_PLUS_BOT_RECEIVER"),
        "version": push_config.get("WE_PLUS_BOT_VERSION"),
    }
    body = json.dumps(data).encode(encoding="utf-8")
    headers = {"Content-Type": "application/json"}
    response = requests.post(url=url, data=body, headers=headers, timeout=15).json()

    if response.get("code") == 200:
        print("微加机器人 推送成功！")
        return True
    print("微加机器人 推送失败！")
    return False


def qmsg_bot(title: str, content: str) -> None:
    """
    使用 qmsg 推送消息。
    """
    if not push_config.get("QMSG_KEY") or not push_config.get("QMSG_TYPE"):
        print("qmsg 的 QMSG_KEY 或者 QMSG_TYPE 未设置!!\n取消推送")
        return
    print("qmsg 服务启动")

    url = f'https://qmsg.zendee.cn/{push_config.get("QMSG_TYPE")}/{push_config.get("QMSG_KEY")}'
    payload = {"msg": f'{title}\n\n{content.replace("----", "-")}'.encode("utf-8")}
    response = requests.post(url=url, params=payload, timeout=15).json()

    if response.get("code") == 0:
        print("qmsg 推送成功！")
        return True
    print("qmsg 推送失败！")
    return False


def wecom_app(title: str, content: str) -> None:
    """
    通过 企业微信 APP 推送消息。
    """
    if not push_config.get("QYWX_AM"):
        print("QYWX_AM 未设置!!\n取消推送")
        return
    origin = push_config.get("QYWX_ORIGIN") or "https://qyapi.weixin.qq.com"
    if not _require_https_url(origin):
        print("企业微信 QYWX_ORIGIN 仅允许 HTTPS，拒绝发送 secret/token")
        return False
    QYWX_AM_AY = re.split(",", push_config.get("QYWX_AM"))
    if len(QYWX_AM_AY) not in (4, 5):
        print("QYWX_AM 设置错误：需要 4 或 5 段配置!!\n取消推送")
        return False
    print("企业微信 APP 服务启动")

    corpid = QYWX_AM_AY[0]
    corpsecret = QYWX_AM_AY[1]
    touser = QYWX_AM_AY[2]
    agentid = QYWX_AM_AY[3]
    try:
        media_id = QYWX_AM_AY[4]
    except IndexError:
        media_id = ""
    wx = WeCom(corpid, corpsecret, agentid)
    # 如果没有配置 media_id 默认就以 text 方式发送
    if not media_id:
        message = title + "\n\n" + content
        response = wx.send_text(message, touser)
    else:
        response = wx.send_mpnews(title, content, media_id, touser)

    if response == "ok":
        print("企业微信推送成功！")
        return True
    print("企业微信推送失败！")
    return False


class WeCom:
    def __init__(self, corpid, corpsecret, agentid):
        self.CORPID = corpid
        self.CORPSECRET = corpsecret
        self.AGENTID = agentid
        self.ORIGIN = push_config.get("QYWX_ORIGIN") or "https://qyapi.weixin.qq.com"
        self._validate_origin()

    def _validate_origin(self):
        if not _require_https_url(self.ORIGIN):
            raise ValueError("WeCom origin must use HTTPS")

    def get_access_token(self):
        url = f"{self.ORIGIN}/cgi-bin/gettoken"
        values = {
            "corpid": self.CORPID,
            "corpsecret": self.CORPSECRET,
        }
        req = requests.post(url, params=values, timeout=15)
        data = json.loads(req.text)
        return data["access_token"]

    def send_text(self, message, touser="@all"):
        send_url = (
            f"{self.ORIGIN}/cgi-bin/message/send?access_token={self.get_access_token()}"
        )
        send_values = {
            "touser": touser,
            "msgtype": "text",
            "agentid": self.AGENTID,
            "text": {"content": message},
            "safe": "0",
        }
        send_msges = bytes(json.dumps(send_values), "utf-8")
        respone = requests.post(send_url, send_msges, timeout=15)
        respone = respone.json()
        return respone["errmsg"]

    def send_mpnews(self, title, message, media_id, touser="@all"):
        send_url = (
            f"{self.ORIGIN}/cgi-bin/message/send?access_token={self.get_access_token()}"
        )
        send_values = {
            "touser": touser,
            "msgtype": "mpnews",
            "agentid": self.AGENTID,
            "mpnews": {
                "articles": [
                    {
                        "title": title,
                        "thumb_media_id": media_id,
                        "author": "Author",
                        "content_source_url": "",
                        "content": message.replace("\n", "<br/>"),
                        "digest": message,
                    }
                ]
            },
        }
        send_msges = bytes(json.dumps(send_values), "utf-8")
        respone = requests.post(send_url, send_msges, timeout=15)
        respone = respone.json()
        return respone["errmsg"]


def wecom_bot(title: str, content: str) -> None:
    """
    通过 企业微信机器人 推送消息。
    """
    if not push_config.get("QYWX_KEY"):
        print("企业微信机器人 服务的 QYWX_KEY 未设置!!\n取消推送")
        return
    print("企业微信机器人服务启动")

    origin = push_config.get("QYWX_ORIGIN") or "https://qyapi.weixin.qq.com"
    if not _require_https_url(origin):
        print("企业微信 QYWX_ORIGIN 仅允许 HTTPS，拒绝发送 key")
        return False

    url = f"{origin}/cgi-bin/webhook/send?key={push_config.get('QYWX_KEY')}"
    headers = {"Content-Type": "application/json;charset=utf-8"}
    data = {"msgtype": "text", "text": {"content": f"{title}\n\n{content}"}}
    response = requests.post(
        url=url, data=json.dumps(data), headers=headers, timeout=15
    ).json()

    if response.get("errcode") == 0:
        print("企业微信机器人推送成功！")
        return True
    print("企业微信机器人推送失败！")
    return False


def telegram_bot(title: str, content: str) -> None:
    """
    使用 telegram 机器人 推送消息。
    """
    if not push_config.get("TG_BOT_TOKEN") or not push_config.get("TG_USER_ID"):
        print("tg 服务的 bot_token 或者 user_id 未设置!!\n取消推送")
        return
    print("tg 服务启动")

    if push_config.get("TG_API_HOST"):
        url = f"{push_config.get('TG_API_HOST')}/bot{push_config.get('TG_BOT_TOKEN')}/sendMessage"
        if not url.lower().startswith("https://"):
            print("Telegram API 主机仅允许 HTTPS URL，拒绝发送")
            return False
    else:
        url = (
            f"https://api.telegram.org/bot{push_config.get('TG_BOT_TOKEN')}/sendMessage"
        )
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    payload = {
        "chat_id": str(push_config.get("TG_USER_ID")),
        "text": f"{title}\n\n{content}",
        "disable_web_page_preview": "true",
    }
    proxies = None
    if push_config.get("TG_PROXY_HOST") and push_config.get("TG_PROXY_PORT"):
        try:
            port = int(push_config.get("TG_PROXY_PORT"))
        except (TypeError, ValueError):
            print("TG_PROXY_PORT 无效，拒绝发送")
            return False
        if not 0 < port < 65536:
            print("TG_PROXY_PORT 超出范围，拒绝发送")
            return False
        proxy_scheme = str(push_config.get("TG_PROXY_SCHEME") or "https").strip().lower()
        if proxy_scheme != "https":
            print("TG_PROXY_SCHEME 仅允许 https，拒绝明文传递代理凭据")
            return False
        proxy_host = str(push_config.get("TG_PROXY_HOST") or "")
        proxy_auth = push_config.get("TG_PROXY_AUTH")
        if proxy_auth:
            if "@" in proxy_host:
                print("TG_PROXY_HOST 已包含凭据，请改用 TG_PROXY_AUTH")
                return False
            auth = str(proxy_auth)
            username, separator, password = auth.partition(":")
            auth_encoded = urllib.parse.quote(username, safe="")
            if separator:
                auth_encoded += ":" + urllib.parse.quote(password, safe="")
            proxy_host = auth_encoded + "@" + proxy_host
        proxy_str = f"https://{proxy_host}:{port}"
        parsed_proxy = urllib.parse.urlsplit(proxy_str)
        if (parsed_proxy.scheme != "https" or not parsed_proxy.hostname
                or parsed_proxy.port != port):
            print("Telegram 代理地址无效，拒绝发送")
            return False
        proxies = {"http": proxy_str, "https": proxy_str}
    response = requests.post(
        url=url, headers=headers, params=payload, proxies=proxies, timeout=15
    ).json()

    if response.get("ok"):
        print("tg 推送成功！")
        return True
    print("tg 推送失败！")
    return False


def aibotk(title: str, content: str) -> None:
    """
    使用 智能微秘书 推送消息。
    """
    if (
        not push_config.get("AIBOTK_KEY")
        or not push_config.get("AIBOTK_TYPE")
        or not push_config.get("AIBOTK_NAME")
    ):
        print(
            "智能微秘书 的 AIBOTK_KEY 或者 AIBOTK_TYPE 或者 AIBOTK_NAME 未设置!!\n取消推送"
        )
        return
    print("智能微秘书 服务启动")

    if push_config.get("AIBOTK_TYPE") == "room":
        url = "https://api-bot.aibotk.com/openapi/v1/chat/room"
        data = {
            "apiKey": push_config.get("AIBOTK_KEY"),
            "roomName": push_config.get("AIBOTK_NAME"),
            "message": {"type": 1, "content": f"【青龙快讯】\n\n{title}\n{content}"},
        }
    else:
        url = "https://api-bot.aibotk.com/openapi/v1/chat/contact"
        data = {
            "apiKey": push_config.get("AIBOTK_KEY"),
            "name": push_config.get("AIBOTK_NAME"),
            "message": {"type": 1, "content": f"【青龙快讯】\n\n{title}\n{content}"},
        }
    body = json.dumps(data).encode(encoding="utf-8")
    headers = {"Content-Type": "application/json"}
    response = requests.post(url=url, data=body, headers=headers, timeout=15).json()
    if response.get("code") == 0:
        print("智能微秘书 推送成功！")
        return True
    print("智能微秘书 推送失败！")
    return False


def smtp(title: str, content: str) -> None:
    """
    使用 SMTP 邮件 推送消息。
    """
    if (
        not push_config.get("SMTP_SERVER")
        or not push_config.get("SMTP_SSL")
        or not push_config.get("SMTP_EMAIL")
        or not push_config.get("SMTP_PASSWORD")
        or not push_config.get("SMTP_NAME")
    ):
        print(
            "SMTP 邮件 的 SMTP_SERVER 或者 SMTP_SSL 或者 SMTP_EMAIL 或者 SMTP_PASSWORD 或者 SMTP_NAME 未设置!!\n取消推送"
        )
        return
    print("SMTP 邮件 服务启动")

    message = MIMEText(content, "plain", "utf-8")
    message["From"] = formataddr(
        (
            Header(push_config.get("SMTP_NAME"), "utf-8").encode(),
            push_config.get("SMTP_EMAIL"),
        )
    )
    message["To"] = formataddr(
        (
            Header(push_config.get("SMTP_NAME"), "utf-8").encode(),
            push_config.get("SMTP_EMAIL"),
        )
    )
    message["Subject"] = Header(title, "utf-8")

    use_ssl = _strict_bool(push_config.get("SMTP_SSL"))
    if use_ssl is None:
        print("SMTP_SSL 配置值无效，拒绝降级发送")
        return False

    smtp_server = None
    try:
        # 统一验证证书与主机名；SMTP_SSL 默认上下文不校验证书，不能直接使用。
        tls_context = ssl.create_default_context()
        if use_ssl:
            smtp_server = smtplib.SMTP_SSL(
                push_config.get("SMTP_SERVER"), timeout=15, context=tls_context)
        else:
            smtp_server = smtplib.SMTP(push_config.get("SMTP_SERVER"), timeout=15)
            smtp_server.ehlo()
            if not smtp_server.has_extn("starttls"):
                raise RuntimeError("SMTP server does not support STARTTLS")
            smtp_server.starttls(context=tls_context)
            smtp_server.ehlo()
        smtp_server.login(
            push_config.get("SMTP_EMAIL"), push_config.get("SMTP_PASSWORD")
        )
        smtp_server.sendmail(
            push_config.get("SMTP_EMAIL"),
            push_config.get("SMTP_EMAIL"),
            message.as_bytes(),
        )
        print("SMTP 邮件 推送成功！")
        return True
    except Exception as error:
        print(f"SMTP 邮件 推送失败！{type(error).__name__}")
        return False
    finally:
        if smtp_server is not None:
            try:
                smtp_server.quit()
            except Exception:
                pass


def pushme(title: str, content: str) -> None:
    """
    使用 PushMe 推送消息。
    """
    if not push_config.get("PUSHME_KEY"):
        print("PushMe 服务的 PUSHME_KEY 未设置!!\n取消推送")
        return
    print("PushMe 服务启动")

    url = (
        push_config.get("PUSHME_URL")
        if push_config.get("PUSHME_URL")
        else "https://push.i-i.me/"
    )
    if not _require_https_url(url):
        print("PushMe 的 PUSHME_URL 仅允许 HTTPS，拒绝发送 key")
        return False
    data = {
        "push_key": push_config.get("PUSHME_KEY"),
        "title": title,
        "content": content,
        "date": push_config.get("date") if push_config.get("date") else "",
        "type": push_config.get("type") if push_config.get("type") else "",
    }
    response = requests.post(url, data=data, timeout=15)

    if response.status_code == 200 and response.text == "success":
        print("PushMe 推送成功！")
        return True
    print(f"PushMe 推送失败！HTTP {response.status_code}")
    return False


def chronocat(title: str, content: str) -> None:
    """
    使用 CHRONOCAT 推送消息。
    """
    if (
        not push_config.get("CHRONOCAT_URL")
        or not push_config.get("CHRONOCAT_QQ")
        or not push_config.get("CHRONOCAT_TOKEN")
    ):
        print("CHRONOCAT 服务的 CHRONOCAT_URL 或 CHRONOCAT_QQ 未设置!!\n取消推送")
        return

    print("CHRONOCAT 服务启动")

    user_ids = re.findall(r"user_id=(\d+)", push_config.get("CHRONOCAT_QQ"))
    group_ids = re.findall(r"group_id=(\d+)", push_config.get("CHRONOCAT_QQ"))

    if not _require_https_url(push_config.get("CHRONOCAT_URL")):
        print("CHRONOCAT_URL 仅允许 HTTPS，拒绝发送 token")
        return False
    url = f'{push_config.get("CHRONOCAT_URL")}/api/message/send'
    headers = {
        "Content-Type": "application/json",
        "Authorization": f'Bearer {push_config.get("CHRONOCAT_TOKEN")}',
    }

    sent = False
    for chat_type, ids in [(1, user_ids), (2, group_ids)]:
        if not ids:
            continue
        for chat_id in ids:
            data = {
                "peer": {"chatType": chat_type, "peerUin": chat_id},
                "elements": [
                    {
                        "elementType": 1,
                        "textElement": {"content": f"{title}\n\n{content}"},
                    }
                ],
            }
            response = requests.post(url, headers=headers, data=json.dumps(data), timeout=15)
            if response.status_code == 200:
                sent = True
                if chat_type == 1:
                    print("QQ个人消息推送成功！")
                else:
                    print("QQ群消息推送成功！")
            else:
                if chat_type == 1:
                    print("QQ个人消息推送失败！")
                else:
                    print("QQ群消息推送失败！")
    return sent


def ntfy(title: str, content: str) -> None:
    """
    通过 Ntfy 推送消息
    """
    def encode_rfc2047(text: str) -> str:
        """将文本编码为符合 RFC 2047 标准的格式"""
        encoded_bytes = base64.b64encode(text.encode('utf-8'))
        encoded_str = encoded_bytes.decode('utf-8')
        return f'=?utf-8?B?{encoded_str}?='

    if not push_config.get("NTFY_TOPIC"):
        print("ntfy 服务的 NTFY_TOPIC 未设置!!\n取消推送")
        return
    print("ntfy 服务启动")
    priority = '3'
    if not push_config.get("NTFY_PRIORITY"):
        print("ntfy 服务的NTFY_PRIORITY 未设置!!默认设置为3")
    else:
        priority = push_config.get("NTFY_PRIORITY")
    
    # 使用 RFC 2047 编码 title
    encoded_title = encode_rfc2047(title)

    data = content.encode(encoding='utf-8')
    headers = {
        "Title": encoded_title,  # 使用编码后的 title
        "Priority": priority
    }
    
    base_url = push_config.get("NTFY_URL") or "https://ntfy.sh"
    if not _require_https_url(base_url):
        print("Ntfy 的 NTFY_URL 仅允许 HTTPS，拒绝发送")
        return False
    url = base_url.rstrip("/") + "/" + push_config.get("NTFY_TOPIC")
    response = requests.post(url, data=data, headers=headers, timeout=15)
    if response.status_code == 200:  # 使用 response.status_code 进行检查
        print("Ntfy 推送成功！")
        return True
    print("Ntfy 推送失败！")
    return False

def parse_headers(headers):
    if not headers:
        return {}

    parsed = {}
    lines = headers.split("\n")

    for line in lines:
        i = line.find(":")
        if i == -1:
            continue

        key = line[:i].strip().lower()
        val = line[i + 1 :].strip()
        parsed[key] = parsed.get(key, "") + ", " + val if key in parsed else val

    return parsed


def parse_string(input_string, value_format_fn=None):
    matches = {}
    pattern = r"(\w+):\s*((?:(?!\n\w+:).)*)"
    regex = re.compile(pattern)
    for match in regex.finditer(input_string):
        key, value = match.group(1).strip(), match.group(2).strip()
        try:
            value = value_format_fn(value) if value_format_fn else value
            json_value = json.loads(value)
            matches[key] = json_value
        except (json.JSONDecodeError, TypeError, ValueError):
            matches[key] = value
    return matches


def _transform_json_strings(value, transform):
    """只转换 JSON 字符串值，键名保持原样，避免内容改写 JSON 结构。"""
    if isinstance(value, dict):
        return {key: _transform_json_strings(item, transform)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_transform_json_strings(item, transform) for item in value]
    if isinstance(value, str):
        return transform(value)
    return value


def _json_contains_placeholder(value, placeholder):
    if isinstance(value, dict):
        return any(_json_contains_placeholder(item, placeholder)
                   for item in value.values())
    if isinstance(value, list):
        return any(_json_contains_placeholder(item, placeholder) for item in value)
    return isinstance(value, str) and placeholder in value


def parse_body(body, content_type, value_format_fn=None):
    if isinstance(body, str) and not body:
        return body
    if content_type == "text/plain":
        return value_format_fn(body) if value_format_fn else body

    if content_type == "application/json":
        try:
            parsed_json = json.loads(body) if isinstance(body, str) else body
        except (TypeError, ValueError) as error:
            raise ValueError("WEBHOOK_BODY 不是合法 JSON") from error
        if value_format_fn:
            parsed_json = _transform_json_strings(parsed_json, value_format_fn)
        return json.dumps(parsed_json, ensure_ascii=False)

    parsed = parse_string(body, value_format_fn)
    if content_type == "application/x-www-form-urlencoded":
        return urllib.parse.urlencode(parsed, doseq=True)
    return parsed


def custom_notify(title: str, content: str) -> None:
    """
    通过 自定义通知 推送消息。
    """
    if not push_config.get("WEBHOOK_URL") or not push_config.get("WEBHOOK_METHOD"):
        print("自定义通知的 WEBHOOK_URL 或 WEBHOOK_METHOD 未设置!!\n取消推送")
        return

    print("自定义通知服务启动")

    WEBHOOK_URL = push_config.get("WEBHOOK_URL")
    WEBHOOK_METHOD = push_config.get("WEBHOOK_METHOD")
    WEBHOOK_CONTENT_TYPE = push_config.get("WEBHOOK_CONTENT_TYPE")
    WEBHOOK_BODY = push_config.get("WEBHOOK_BODY") or ""
    WEBHOOK_HEADERS = push_config.get("WEBHOOK_HEADERS")
    if not _require_https_url(WEBHOOK_URL):
        print("自定义通知仅允许 HTTPS URL")
        return False

    try:
        json_template = (json.loads(WEBHOOK_BODY)
                         if WEBHOOK_CONTENT_TYPE == "application/json" else None)
    except (TypeError, ValueError):
        print("自定义通知 WEBHOOK_BODY 不是合法 JSON")
        return False

    for placeholder in ("$title", "$content"):
        in_url = placeholder in str(WEBHOOK_URL)
        in_body = (_json_contains_placeholder(json_template, placeholder)
                   if WEBHOOK_CONTENT_TYPE == "application/json"
                   else placeholder in str(WEBHOOK_BODY))
        if not (in_url or in_body):
            print(f"自定义通知的 URL 或 JSON 字符串值/请求体必须包含 {placeholder}")
            return False

    def _fill(template):
        # 仅作为 JSON 解析后的字符串值转换或纯文本替换；
        # 单次正则替换避免 title 中的字面量 "$content" 被二次展开。
        return re.sub(
            r"\$(?:title|content)",
            lambda match: title if match.group(0) == "$title" else content,
            str(template),
        )

    headers = parse_headers(WEBHOOK_HEADERS)
    try:
        body = parse_body(
            json_template if WEBHOOK_CONTENT_TYPE == "application/json" else WEBHOOK_BODY,
            WEBHOOK_CONTENT_TYPE, _fill)
        formatted_url = str(WEBHOOK_URL).replace(
            "$title", urllib.parse.quote_plus(title)
        ).replace("$content", urllib.parse.quote_plus(content))
        response = requests.request(
            method=WEBHOOK_METHOD, url=formatted_url, headers=headers,
            timeout=15, data=body, allow_redirects=False
        )
    except Exception as error:
        print(f"自定义通知请求失败: {type(error).__name__}")
        return False

    if 200 <= response.status_code < 300:
        print("自定义通知推送成功！")
        return True
    print(f"自定义通知推送失败！HTTP {response.status_code}")
    return False


def one() -> str:
    """
    获取一条一言。第三方服务不可用时返回空字符串，不阻断通知主流程。
    """
    try:
        res = requests.get("https://v1.hitokoto.cn/", timeout=5).json()
        return res["hitokoto"] + "    ----" + res["from"]
    except Exception as one_error:
        print(f"获取一言失败（不影响推送内容）: {one_error}")
        return ""


def add_notify_function():
    notify_function = []
    if push_config.get("BARK_PUSH"):
        notify_function.append(bark)
    if push_config.get("CONSOLE") and _strict_bool(push_config.get("CONSOLE")) is True:
        notify_function.append(console)
    if push_config.get("DD_BOT_TOKEN") and push_config.get("DD_BOT_SECRET"):
        notify_function.append(dingding_bot)
    if push_config.get("FSKEY"):
        notify_function.append(feishu_bot)
    if push_config.get("GOBOT_URL") and push_config.get("GOBOT_QQ"):
        notify_function.append(go_cqhttp)
    if push_config.get("GOTIFY_URL") and push_config.get("GOTIFY_TOKEN"):
        notify_function.append(gotify)
    if push_config.get("IGOT_PUSH_KEY"):
        notify_function.append(iGot)
    if push_config.get("PUSH_KEY"):
        notify_function.append(serverJ)
    if push_config.get("DEER_KEY"):
        notify_function.append(pushdeer)
    if push_config.get("CHAT_URL") and push_config.get("CHAT_TOKEN"):
        notify_function.append(chat)
    if push_config.get("PUSH_PLUS_TOKEN"):
        notify_function.append(pushplus_bot)
    if push_config.get("WE_PLUS_BOT_TOKEN"):
        notify_function.append(weplus_bot)
    if push_config.get("QMSG_KEY") and push_config.get("QMSG_TYPE"):
        notify_function.append(qmsg_bot)
    if push_config.get("QYWX_AM"):
        notify_function.append(wecom_app)
    if push_config.get("QYWX_KEY"):
        notify_function.append(wecom_bot)
    if push_config.get("TG_BOT_TOKEN") and push_config.get("TG_USER_ID"):
        notify_function.append(telegram_bot)
    if (
        push_config.get("AIBOTK_KEY")
        and push_config.get("AIBOTK_TYPE")
        and push_config.get("AIBOTK_NAME")
    ):
        notify_function.append(aibotk)
    if (
        push_config.get("SMTP_SERVER")
        and push_config.get("SMTP_SSL")
        and push_config.get("SMTP_EMAIL")
        and push_config.get("SMTP_PASSWORD")
        and push_config.get("SMTP_NAME")
    ):
        notify_function.append(smtp)
    if push_config.get("PUSHME_KEY"):
        notify_function.append(pushme)
    if (
        push_config.get("CHRONOCAT_URL")
        and push_config.get("CHRONOCAT_QQ")
        and push_config.get("CHRONOCAT_TOKEN")
    ):
        notify_function.append(chronocat)
    if push_config.get("WEBHOOK_URL") and push_config.get("WEBHOOK_METHOD"):
        notify_function.append(custom_notify)
    if push_config.get("NTFY_TOPIC"):
        notify_function.append(ntfy)
    if not notify_function:
        print(f"无推送渠道，请检查通知变量是否正确")
    return notify_function


def send(title: str, content: str, ignore_default_config: bool = False, **kwargs):
    """发送通知。

    返回三态字符串，供调用方区分语义：
      "ok"      —— 至少一个渠道投递成功
      "skipped" —— 命中 SKIP_PUSH_TITLE，运维主动跳过（不是失败，不应触发兜底）
      "failed"  —— 无可用渠道、内容为空，或所有渠道均投递失败
    """
    if kwargs:
        global push_config
        if ignore_default_config:
            push_config = kwargs  # 清空从环境变量获取的配置
        else:
            push_config.update(kwargs)

    if not content:
        print(f"{title} 推送内容为空！")
        return "failed"

    # 根据标题跳过一些消息推送，环境变量：SKIP_PUSH_TITLE 用回车分隔
    skipTitle = os.getenv("SKIP_PUSH_TITLE")
    if skipTitle:
        if title in re.split("\n", skipTitle):
            print(f"{title} 在SKIP_PUSH_TITLE环境变量内，跳过推送！")
            return "skipped"

    notify_function = add_notify_function()
    if not notify_function:
        print("未配置任何通知渠道，跳过推送")
        return "failed"

    if _strict_bool(push_config.get("HITOKOTO")) is not False:
        extra = one()
        if extra:
            content += "\n\n" + extra

    # 各渠道在线程内执行：线程异常不会传播到主线程，
    # 必须收集每个渠道的结果并返回，调用方据此判断是否需要兜底通知
    results = []

    def _run_channel(mode):
        try:
            outcome = mode(title, content)
            results.append(outcome is True)
            if outcome is not True:
                print(f"{mode.__name__} 未确认送达")
        except Exception as channel_error:
            # 只输出渠道名与异常类型：请求异常常含内嵌凭据的 URL。
            print(f"{mode.__name__} 推送异常: {type(channel_error).__name__}")
            results.append(False)

    # daemon=True：个别渠道（如无 socket 超时的 SMTP）挂死时，不阻塞进程退出
    ts = [
        threading.Thread(target=_run_channel, args=(mode,), name=mode.__name__, daemon=True)
        for mode in notify_function
    ]
    [t.start() for t in ts]
    # 整体截止时间 30 秒：串行 join(timeout=30) 会让多个挂死渠道的等待累加
    # （N 个渠道即 N×30 秒），改为共享同一个截止点，通知阶段最多阻塞 30 秒
    deadline = time.time() + 30
    for t in ts:
        t.join(timeout=max(0.0, deadline - time.time()))

    return "ok" if any(results) else "failed"


def main():
    send("title", "content")


if __name__ == "__main__":
    main()
