# -*- coding: utf-8 -*-
"""
wxbot —— 兼容层
让 WeChatBot 项目无需 wxautox4_wechatbot 即可运行。

用法：把 bot.py 顶部的导入
    from wxautox4_wechatbot import WeChat
改成
    from wxbot import WeChat

底层由 wechatauto 驱动：数据库监听接收 + 坐标/OCR 界面发送，
适配当前微信 4.x 自绘渲染（wxautox 旧版依赖的 x11 window 结构已不存在）。

差异说明：
  * 消息接收走本地数据库轮询（每秒一次），延迟约 1~2 秒。
  * 发送走坐标/OCR（打开会话 -> 输入 -> 回车），比旧版稍慢；
    默认用 wechatauto 的 fast 档节奏（见下方 WECHATAUTO_RHYTHM）。
  * 语音转文字、合并转发解析在兼容层不支持，会安全降级
    （返回空值/记录日志），不影响其它功能；语音取不到时用
    WxMessage.voice_note() 说明原因（没在微信里播放过 vs 库/索引问题）。
  * 拍一拍/撤回/语音通话已接上 wechatauto（UIA 热激活 + OCR），
    分别对应 WxMessage.tickle() / select_option('撤回') / WeChat.VoiceCall()。
  * 群消息发送者身份来自 wechatauto 1.2.4.1：WxMessage.sender_wxid 是真 wxid，
    WxMessage.sender 是备注/昵称，群里的图片/文件/语音同样能认出人。
  * 新增纯读库能力（都不驱动界面）：WeChat.GetGroupMembers() 群成员、
    GetRecalled() 撤回记录（配 StartRecallGuard()）、
    GetMoments() / GetNewMoments() / GetMomentInteractions() 朋友圈。
"""

# ---------------------------------------------------------------------------
# 来源与修改说明（GPL-3.0-or-later）
# 本文件改编自 fanyuantaier/wechatbot-new 的 wxbot.py 兼容层
#   https://github.com/fanyuantaier/wechatbot-new/blob/main/wxbot.py
# 底层由 wechatauto-replica（wechatauto）驱动：本地数据库监听 + UIA/坐标-OCR 发送。
# 适配 WeChatBot Desktop 4.5.0：
#   * 增加 WxMessage.sender_info()（群聊带 group_nickname，私聊不带），供桌面版
#     的群/私聊识别与群昵称显示使用；
#   * 导出 WxParam / 增加 IsOnline / GetMyInfo 兼容方法；
#   * 其余逻辑保持上游实现（数据库监听、发送、图片/表情下载与截取、拍一拍等）。
#   * 4.5.1 修复微信 4.2.x 文本发送：UIA 回车不再走 e.SendKeys（控件重建会抛异常），
#     改为 UIA 打开/粘贴 + WinInput 回车 + 输入框清空/数据库回读确认；若已回车但
#     无法确认则返回不可重试失败，避免上层重试造成重复消息。
#   * 4.6.0 新增 `PublishMoment(text, image_path=None, privacy=..., dry_run=False)`：
#     通过微信 4.2.x 自绘朋友圈界面长按/短按「发表」、编辑窗粘贴回读、设置可见范围、
#     点击发表并回读确认；已有草稿/文件框时拒绝操作；隐私标签核验失败会丢弃草稿；
#     图文失败在未发布前回退纯文字；已点击发表但结果不确定时标记不可重试。
#   * 4.6.0 新增 `AcceptFriendRequests(max_accept, dry_run)`：从 general.db
#     FMessageTable 判断有无 incoming 申请，再在「通讯录 → 新的朋友」/通知弹层里
#     点击「接受/同意/通过验证」；不直接写数据库，无申请时不抢窗口。
#   * 4.8.0 `PublishMoment` 支持多图（1..9 张九宫格）：新增 `image_paths=`，
#     兼容旧 `image_path=`；文件选择框粘贴带引号的多路径，失败时清理文件框/草稿
#     并回退纯文字；`dry_run=True` 仍只编辑校验后丢弃、绝不点击发表。
# ---------------------------------------------------------------------------

import glob
import logging
import os
import re
import sqlite3
import time

# wechatauto 1.2.3 起对每次对外写动作（发送/点赞/评论…）默认按 natural 档限速：
# 间隔 2.5~6s、120s 内 6 次后冷却 30~75s。本项目是连发多段的聊天机器人，
# 会被拖住，所以默认改成 fast 档（间隔 0.6~1.4s、20 次/120s）。用户自己设的
# 同名环境变量优先（setdefault），要更保守可设 WECHATAUTO_RHYTHM=natural。
os.environ.setdefault("WECHATAUTO_RHYTHM", "fast")

# wechatauto.logger 在导入时会清空 root logger 的全部 handler 并改成控制台/DEBUG，
# 这会抹掉 WeChatBot 已经挂好的文件日志与桌面控制通道（HTTP）处理器，导致 Bot
# 启动后日志“停在加载 wxbot 那一步”。这里保存/恢复 root logger 的处理器与级别，
# 让 wechatauto 的日志继续走 WeChatBot 自己的日志通道。
import logging as _logging

_ROOT_LOGGER = _logging.getLogger()
_SAVED_ROOT_HANDLERS = list(_ROOT_LOGGER.handlers)
_SAVED_ROOT_LEVEL = _ROOT_LOGGER.level

from wechatauto.wx import WeChat as _BaseWeChat
from wechatauto.wx import Chat as _BaseChat
from wechatauto import MediaDownloader
from wechatauto.moment import MomentDB
from wechatauto.param import WxResponse, WxParam
from wechatauto import wxlog
from wechatauto.utils.lock import LockManager

# 移除 wechatauto 自己添加的 handler（控制台彩色输出），恢复调用方原有的
# 处理器与日志级别。若调用方没有配置 handler（例如直接脚本导入），保持空 root。
for _h in list(_ROOT_LOGGER.handlers):
    if _h not in _SAVED_ROOT_HANDLERS:
        try:
            _ROOT_LOGGER.removeHandler(_h)
        except Exception:
            pass
for _h in _SAVED_ROOT_HANDLERS:
    if _h not in _ROOT_LOGGER.handlers:
        try:
            _ROOT_LOGGER.addHandler(_h)
        except Exception:
            pass
try:
    _ROOT_LOGGER.setLevel(_SAVED_ROOT_LEVEL)
except Exception:
    pass

log = logging.getLogger("wxbot")

_IMG_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")
_URL_RE = re.compile(r"https?://[^\s\"'<>\[\]]+")

# 微信自己的资源域名：卡片 XML 里到处是这种 stodownload / 头像 / 客服链接，
# 它们是二进制资源的下载地址，**不是**网页链接。以前正文里只要出现这种串就被
# 当成「链接」送去抓取，结果必然是「非 HTML / 提取不到文本」。实测 5307 行里
# 有 478 次命中的是 vweixinf.tc.qq.com、184 次是 wxapp.tc.qq.com。
_ASSET_HOSTS = (
    "vweixinf.tc.qq.com", "wxapp.tc.qq.com", "wxwinstore.getweapp.com",
    "wctcn.bd.qq.com", "store.icf.mmweb.qq.com", "c.weixin.com",
    "wx.qlogo.cn", "mmbiz.qpic.cn", "mmbiz.qlogo.cn",
    "support.weixin.qq.com", "help.wechat.com", "open.weixin.qq.com",
    "wx.tenpay.com", "url.tenpay.com", "tenpay.com", "wxapp.tenpay.com",
    "dldir1.qq.com", "dldir1v6.qq.com",
)


def is_wechat_asset_url(url):
    """True = 这是微信客户端的资源地址，不该当网页链接抓。"""
    if not url:
        return False
    low = str(url).strip().lower()
    if not low.startswith(("http://", "https://")):
        return False
    host = re.sub(r"^https?://", "", low).split("/")[0]
    if any(host == h or host.endswith("." + h.lstrip(".")) for h in _ASSET_HOSTS if h):
        return True
    # 剩下的按路径特征兜一层：这些都是下载端点或错误占位页
    return any(p in low for p in ("/stodownload", "encfilekey=",
                                  "checkresupdate", "/mp/waerrpage"))


def _first_http_url(text):
    """从 XML 里取第一个**像网页**的 http(s) 链接，资源地址一律不要。"""
    for m in _URL_RE.finditer(text or ""):
        u = m.group(0)
        if not is_wechat_asset_url(u):
            return u
    return ""


def _tag_val(text, *names):
    """取 <name>…</name> 或 <name xxx="…" /> 里的文本；CDATA 剥掉。取不到返回 ''。"""
    for name in names:
        m = re.search(r"<%s>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</%s>" % (name, name),
                      text or "", re.S)
        if m:
            v = _strip_tags(m.group(1))
            if v:
                return v
        # 属性形式：<location label="xx" /> / <name title="xx">
        for attr in ("label", "title", "poiname", "desc", "showmsg", "content", "name"):
            m = re.search(r"<%s\b[^>]*\b%s=\"([^\"]+)\"" % (name, attr), text or "")
            if m:
                v = _strip_tags(m.group(1))
                if v:
                    return v
        m = re.search(r"<%s\b[^/>]*>(.*?)" % name, text or "", re.S)
        if m:
            v = _strip_tags(re.sub(r"<[^>]+>", "", m.group(1)))
            if v:
                return v
    return ""


def _looks_like_xml(text):
    t = (text or "").lstrip()
    return t.startswith("<?xml") or (t.startswith("<") and (">" in t[:200] or "/>" in t[:200]))


def _split_sender_prefix(text):
    """群消息正文常是「发送者:\\n真身」。前缀不一定是 wxid_ 或纯数字，也可能是别名。

    返回 (前缀或None, 剩下的部分)。只有当剩下的部分明显是 XML 卡面时才剥，
    免得把「备注: 我今天很忙」这种正常文本也剁一截。
    """
    if not text:
        return None, text
    m = re.match(r"^[^\n:]{1,40}:\n", text)
    if m and _looks_like_xml(text[m.end():].lstrip()):
        return m.group(0).rstrip(":\n"), text[m.end():]
    return None, text


_MERGE_ITEM_RE = re.compile(r"<item\b([^>]*?)(?:/>|>(.*?)</item>)", re.S)
_MERGE_ATTR_RE = re.compile(r'([\w:]+)\s*=\s*"([^"]*)"')
_MERGE_SENDER_KEYS = ("sname", "sendernickname", "sendername", "sender")
_MERGE_TEXT_KEYS = ("msg", "msgdata", "content", "title", "digest")
_MERGE_TIME_KEYS = ("asmantime", "time", "timestamp", "createtime")
_MERGE_ENTITIES = (("&quot;", '"'), ("&apos;", "'"), ("&lt;", "<"),
                   ("&gt;", ">"), ("&#x0a;", "\n"), ("&#10;", "\n"), ("&amp;", "&"))


def _parse_merge_records(blob):
    """合并转发（``<record>`` 里的 ``<item>``）拆成 ``[[发送者, 内容, 时间], ...]``。

    bot 侧按三元素列表消费（``bot.py`` 的 ``msgtype == 'merge'`` 分支）。各版本属性名
    不一致，所以每个字段给一串候选键；整条解析不出来返回 ``[]``。以前 ``_merge``
    从没被赋过值，``get_messages()`` 永远返回 None —— 合并转发的内容对模型就是空的。
    """
    out = []
    for m in _MERGE_ITEM_RE.finditer(blob or ""):
        attrs = {k.lower(): v for k, v in _MERGE_ATTR_RE.findall(m.group(1) or "")}
        inner = m.group(2) or ""
        sender = next((attrs[k] for k in _MERGE_SENDER_KEYS if attrs.get(k)), "")
        text = next((attrs[k] for k in _MERGE_TEXT_KEYS if attrs.get(k)), "")
        text = text or _tag_val(inner, "title", "msg", "content", "desc")
        for a, b in _MERGE_ENTITIES:
            text = text.replace(a, b)
            sender = sender.replace(a, b)
        ts = next((attrs[k] for k in _MERGE_TIME_KEYS if attrs.get(k)), "")
        stamp = time.strftime("%m-%d %H:%M", time.localtime(int(ts))) if ts.isdigit() else ""
        text = _strip_tags(text or "").strip()
        if text:
            out.append([sender or "未知", text, stamp])
    return out


def _fold_xml_content(text, type_cn):
    """把消息正文里的整坨 XML 折成一行人类可读的话。

    兼容层的 content 会直接喂给模型、并被 bot 的链接正则扫一遍，所以这里
    返回 XML 原文等于同时污染提示词和制造「莫名识别到链接」。非 XML 原样返回。
    """
    if not text or "<" not in text:
        return text
    # 「发送者:\n<?xml…」这种形状：前缀不是 wxid_/纯数字时 _clean_content 那步剥不掉，
    # 于是 XML 整坨留在正文里（实测合并转发卡片就是这么漏网的）。
    _p, rest = _split_sender_prefix(text)
    text = rest
    if not _looks_like_xml(text):
        head = text[:300]
        if not (head.lstrip().startswith("<?xml") or "<appmsg" in head or "<emoji" in head
                or "<msg" in head):
            return text
    if type_cn == "动画表情":
        return "[动画表情]"
    if type_cn == "图片":
        return ""          # 图片正文本来就没人看，交给识图流程
    if type_cn == "视频":
        return "[视频]"
    if type_cn == "语音":
        return ""          # 语音走 voice_note() 说明可用性
    if type_cn == "位置":
        place = _tag_val(text, "location", "label", "poiname", "title")
        return ("[位置] " + place).strip()
    if type_cn == "红包":
        return "[红包] " + (_tag_val(text, "title", "showmsg") or "恭喜发财")
    if type_cn == "音视频通话":
        return "[语音/视频通话] " + _tag_val(text, "content", "title")
    if type_cn == "系统消息":
        plain = _strip_tags(text)
        return plain or "[系统消息]"
    # 文件/链接/卡片：按卡面类型分别折
    if "<refermsg" in text:
        return "[引用消息] " + (_tag_val(text, "title", "content") or "")
    if "<record" in text:
        return "[合并转发的聊天记录]"
    if "<findernamecard" in text or "<finder" in text:
        return "[视频号视频] " + _tag_val(text, "title", "desc")
    if "<wefilename" in text or "<appmsg" in text and "<cdnattachurl" in text:
        return "[文件] " + _tag_val(text, "wefilename", "title")
    title = _tag_val(text, "title")
    if title:
        # 拍一拍、公众号文章分享、小程序卡片等：只留标题，链接另由 _classify 判
        return "[卡片] " + title
    return "[卡片消息]"


# wechatauto 4.x 的消息正文列可能是 zstd 帧（首字节 28 B5 2F FD），
# get_messages 的摘要列已经解过，但 get_message_row 的原始列没有 —— 不解就
# 永远抽不到 URL，「链接/引用/合并转发」这套判据等于死代码（实测 336/336 是帧）。
def _decode_cell(value):
    if isinstance(value, (bytes, bytearray)):
        head = bytes(value[:4])
        if head == b"\x28\xb5\x2f\xfd":
            try:
                from wechatauto.db import _get_zstd_module, _zstd_decompress
                zstd = _get_zstd_module()
                if zstd is not None:
                    out = _zstd_decompress(zstd, bytes(value))
                    if out:
                        return out
            except Exception as e:  # 换版本/缺库时退回原值，别把整条消息判死
                log.debug("zstd 解压失败: %s" % e)
        return _to_text(value)
    return value


# wechatauto 语音可用性的 reason -> 说明（见 MediaDownloader.list_voice_status）
_VOICE_REASON_ZH = {
    "audio_not_downloaded": "微信没把这段音频存到本地（要在微信里播放过一次才有）",
    "audio_missing_from_media_db": "音频索引里查不到这段音频",
    "session_not_in_media_index": "这个会话不在音频索引里",
    "no_server_id": "这条语音没有服务端 ID",
    "empty_blob": "音频数据是空的",
}

# 微信数据库中文类型 -> bot 使用的英文类型
_TYPE_MAP = {
    "文本": "text",
    "图片": "image",
    "语音": "voice",
    "视频": "video",
    "动画表情": "emotion",
    "表情": "emotion",
    "位置": "location",
    "文件/链接/卡片": "file",
    "系统消息": "system",
    "引用消息": "quote",
    "撤回消息": "recall",
}


def _to_text(x):
    if x is None:
        return ""
    if isinstance(x, bytes):
        try:
            return x.decode("utf-8", "ignore")
        except Exception:
            return ""
    return str(x)


def _strip_tags(text):
    text = re.sub(r"<[^>]+>", " ", text)
    for a, b in (
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&amp;", "&"),
        ("&quot;", '"'),
        ("&apos;", "'"),
        ("&#10;", "\n"),
        ("&nbsp;", " "),
    ):
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", text).strip()


def _extract_url(blob):
    m = _URL_RE.search(blob)
    return m.group(0) if m else None


def read_history_text(who, limit=30, max_chars=4000, db=None):
    """纯读库版聊天记录（不启动 GUI/UIA），配置编辑器用这个。

    和 :meth:`WeChat.GetHistoryText` 同一套格式化逻辑，只是不依赖界面，
    每次自己开一个 :class:`WeChatDB`（传 ``db`` 可复用已有实例）。

    Returns:
        (username, text)：解析不到会话是 (None, "")；读库失败时 username
        有值、text 为空串，调用方据此区分「没这个人」和「读不到」。
    """
    from wechatauto.db import WeChatDB

    if db is None:
        try:
            db = WeChatDB()
        except Exception as e:
            wxlog.warning("打开微信数据库失败: %s" % e)
            return None, ""
    text_db = db
    uname = None
    name = (who or "").strip()
    if not name:
        # 空名字绝不能往下走：search_contact("") 会命中昵称为空的
        # notifymessage 会话，读出来是「有 username 但没内容」的假成功。
        return None, ""
    if name.endswith("@chatroom") or name.startswith(("wxid_", "gh_")):
        uname = name
    elif name in ("filehelper", "文件传输助手"):
        uname = "filehelper"
    else:
        for _ in range(5):
            try:
                for hit in text_db.search_contact(name):
                    if name in (hit.get("nick_name"), hit.get("remark")):
                        uname = hit["username"]
                        break
                break
            except (sqlite3.DatabaseError, sqlite3.OperationalError) as e:
                log.warning("数据库暂不可用(解析会话): %s", e)
                time.sleep(1.5)
        if uname is None:
            # 群不在 search_contact 的覆盖范围里（实测 5/5 个群按群名读不到，
            # 按 xxx@chatroom 才读到），拿 nickname_map 反查一次。
            try:
                for u, n in (text_db.nickname_map() or {}).items():
                    if n == name:
                        uname = u
                        break
            except Exception as e:
                log.warning("按昵称反查会话失败: %s" % e)
        if uname is None:
            # 也可能直接传了个 username 进来
            uname = name
    if not uname:
        return None, ""

    def nick_of(wxid):
        try:
            return text_db.nickname_map().get(wxid, "") or ""
        except Exception:
            return ""

    try:
        rows = text_db.get_messages(uname, limit=max(1, _as_int(limit, 30)))
    except Exception as e:
        wxlog.warning("读取聊天记录失败 (%s): %s" % (who, e))
        return uname, ""
    is_group = uname.endswith("@chatroom")
    # 群里的"对方"不是一个人：正文里没有 wxid 前缀的那几条（图片/表情/语音）
    # 只能标成一个不带名字的群成员，别拿串号的名字冒充，也别写成"对方"骗模型是一对一。
    peer_nick = "群成员" if is_group else (nick_of(uname) or uname)
    return uname, format_history_rows(rows, nick_of, peer_nick=peer_nick,
                                       max_chars=_as_int(max_chars, 0),
                                       self_ids=resolve_self_ids(text_db, uname, rows))


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_XML_SELF_RE = re.compile(r'fromusername\s*=\s*["\']?\s*([A-Za-z0-9_\-@]+)')
_MSG_TABLE_RE = re.compile(r'^Msg_[0-9a-f]{32}$')
_SENDER_PREFIX_RE = re.compile(r"^(wxid_[^\s:\n]+|gh_[^\s:\n]+|\d{6,}):\n")

# 「把同一句话再说一遍」这种指令。风格档案是模型从聊天记录总结出来、又原样当
# system prompt 用的：记录里只要出现过连发的同一句（旧版发送重试会把一条消息
# 发两遍），总结就会写成「偶尔回同一句话刷几遍」，AI 于是真的开始复读。
_REPEAT_HINTS = ("同一句", "复读", "刷屏", "刷几遍", "说两遍", "发两遍",
                 "重复一遍", "重复这句", "再发一遍")
_CLAUSE_SEP = re.compile(r"[，,；;、]")
_SENT_END = re.compile(r"[。！？!?]")
_ACTION_PARTS = ("[tickle]", "[tickle_self]", "[recall]")
_SENT_KEEP = re.compile(r"(?<=[。！？!?\n])")


def sanitize_history_profile(text):
    """删掉风格档案里教模型「重复/连发同一句」的子句，其余原样保留。

    只处理命中的行：按句号/分号/逗号切开，丢掉含重复暗示的子句再拼回去。
    生成端（config_editor 的 PROFILE_PROMPT_HEADER）已经加了禁令，这里是为了
    兜住用户机器上**已经生成好**的档案——重新生成之前它们还在生效。
    """
    if not isinstance(text, str) or not text:
        return text

    def _hit(seg):
        return any(h in seg for h in _REPEAT_HINTS)

    lines = []
    changed = 0
    for line in text.splitlines():
        if not _hit(line):
            lines.append(line)
            continue
        changed += 1
        sentences = []
        for sent in _SENT_END.split(line):
            kept = [c.strip() for c in _CLAUSE_SEP.split(sent)
                    if c.strip() and not _hit(c)]
            if not kept:
                continue
            merged = "，".join(kept)
            # 只剩一个列表序号（"3."）就没有保留价值
            if not re.sub(r"^\s*\d+[.、]\s*", "", merged).strip("，。 "):
                continue
            sentences.append(merged + "。")
        if sentences:
            lines.append("".join(sentences))
    if changed:
        log.info("风格档案里删掉了 %d 行「重复同一句」的指令（多半是发送重试留下的假风格）",
                 changed)
    return "\n".join(lines)


def collapse_repeated_sentences(text, min_len=6):
    """把一段里**相邻且完全相同**的长句压成一句；短语气词（"哈哈。"）不动。"""
    if not isinstance(text, str) or not text:
        return text
    out = []
    for sent in _SENT_KEEP.split(text):
        core = sent.strip()
        if (out and core and len(core) >= int(min_len)
                and core == out[-1].strip() and out[-1].strip()):
            continue
        out.append(sent)
    return "".join(out)


def dedupe_repeated_parts(parts, min_sentence=6):
    """发送前去掉相邻重复的文本段。

    * 相邻两段完全相同（"晚安$晚安"）只留一段；
    * 一段内部相邻两句完全相同且够长，只留一句；
    * [tickle]/[tickle_self]/[recall] 是动作，不参与合并。
    """
    out = []
    for part in parts or []:
        if not isinstance(part, str) or not part.strip():
            continue
        if part in _ACTION_PARTS:
            out.append(part)
            continue
        part = collapse_repeated_sentences(part, min_sentence)
        if out and out[-1] not in _ACTION_PARTS and out[-1] == part:
            continue
        out.append(part)
    return out


def acquire_instance_lock(path):
    """同一目录只允许一个 bot 进程（返回 ``(句柄, 状态)``）。

    状态：``locked`` 拿到锁；``busy`` 已有实例在跑；``error:<原因>`` 锁文件都打不开
    （宁可放行也不要把程序挡死）。Windows 用 ``msvcrt`` 建议锁，进程崩溃由系统释放，
    不会留下"死锁文件"；句柄必须一直存活到进程退出。
    """
    try:
        fh = open(path, "a+b")
    except OSError as e:
        return None, "error:%s" % e
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            fh.close()
        except Exception:
            pass
        return None, "busy"
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(b"pid=%d\n" % os.getpid())
        fh.flush()
    except OSError:
        pass
    return fh, "locked"


def release_instance_lock(fh):
    """释放 :func:`acquire_instance_lock` 的锁（重启 execv 前必须调用）。"""
    if fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        fh.close()
    except Exception:
        pass


def status_votes(db, username, since=0, until=0, cap=0):
    """``{sender_id: [条数, 其中 status==2 的条数]}``。

    ``status`` 不在 ``get_messages()`` 的返回里，只能自己开分片读；读不到就回空表，
    调用方退到「只看 XML」这一条证据上。

    窗口参数是给热路径留的：历史格式化只查被格式化的那批消息的时间跨度
    （``since``/``until``），实时判定只看这个会话最近的 ``cap`` 条 ——
    一个几万条的群全表扫一遍是不能放在收消息的循环里的。
    """
    out = {}
    try:
        conns = db._msg_conns(username)
    except Exception as e:
        wxlog.warning("读 status 失败（只用 XML 证据判定「我」）: %s" % e)
        return {}
    try:
        for conn, table in conns or []:
            if not _MSG_TABLE_RE.match(str(table)):      # 表名进 SQL 前先卡死格式
                continue
            sql = 'SELECT real_sender_id, status FROM "%s"' % table
            args = []
            if since and until:
                sql += " WHERE create_time BETWEEN ? AND ?"
                args += [int(since), int(until)]
            if cap:
                sql += " ORDER BY sort_seq DESC LIMIT ?"
                args.append(int(cap))
            try:
                for sid, st in conn.execute(sql, args):
                    v = out.setdefault(str(sid), [0, 0])
                    v[0] += 1
                    if st == 2:
                        v[1] += 1
            except Exception as e:
                wxlog.warning("分片 %s 读 status 失败: %s" % (table, e))
    finally:
        # _msg_conns 的 docstring 写着「调用方负责 close 连接」——不关的话，
        # Windows 上这几个句柄会让缓存重建的 os.replace 一直失败（PermissionError 13），
        # 监听轮询和防撤回扫描从此每轮报错、也再收不到新消息。2.2.8 就是这么炸的。
        for conn, _table in conns or []:
            try:
                conn.close()
            except Exception:
                pass
    return out


def classify_senders(rows, own_wxid, votes):
    """这个会话里哪些 ``sender_id`` 是「我」，返回 ``(self_ids, 证据列表)``。

    ``real_sender_id`` 是**分片内**的短编号，同一个人换个分片就换个号：本机实测
    2025-07~2026-02 自己是 4、2026-06 之后是 2，所以 ``== 2`` 会把整段旧历史里的
    我算成对方（风格档案于是描述的是对方的口吻）。只认两条正向证据：
    ① ``status == 2``（微信给自己发的消息打的标，跨分片稳）；
    ② 表情/图片 XML 里的 ``fromusername`` == 本机 wxid。
    整场都没有正向证据才退回 ``== 2``；只要判得出「我」，剩下的 id 一律算对方
    —— 群里十几个成员编号，不该有一个靠 ``== 2`` 混进来。
    """
    win, xml = {}, {}
    for r in rows or []:
        sid = str(r.get("sender_id"))
        win[sid] = win.get(sid, 0) + 1
        m = _XML_SELF_RE.search(_to_text(r.get("content")))
        if m and own_wxid and m.group(1) == own_wxid:
            xml[sid] = xml.get(sid, 0) + 1
    self_ids, ev = set(), []

    def positive(sid):
        n, st2 = votes.get(sid, [0, 0])
        return st2 >= max(1, int(0.3 * n)) or bool(xml.get(sid))

    decided = any(positive(s) for s in set(list(win) + list(votes)))
    for sid in sorted(set(list(win) + list(votes))):
        n, st2 = votes.get(sid, [0, 0])
        x = xml.get(sid, 0)
        if st2 >= max(1, int(0.3 * n)):
            is_self, how = True, "status=2 占 %d/%d" % (st2, n)
        elif x:
            is_self, how = True, "表情 XML 里 fromusername 是本机号，%d 条" % x
        elif not decided and sid == "2":
            is_self, how = True, "整场都没有正向证据，退回 sender_id==2"
        else:
            is_self, how = False, "无正向证据（status=2 只有 %d/%d）" % (st2, n)
        if is_self:
            self_ids.add(sid)
        ev.append((sid, win.get(sid, 0), is_self, how))
    return self_ids, ev


def resolve_self_ids(db, username, rows=None, cap=0):
    """历史/实时两条路共用的入口：拿本机 wxid + status 证据，判出「我」的编号集合。"""
    try:
        own = (getattr(db, "wxid", "") or "").strip()
    except Exception:
        own = ""
    since = until = 0
    if rows:
        ts = [_as_int(r.get("create_time")) for r in rows if _as_int(r.get("create_time"))]
        if ts:
            since, until = min(ts), max(ts)
    try:
        votes = status_votes(db, username, since=since, until=until, cap=cap)
    except Exception as e:
        wxlog.warning("判定「我」的 sender_id 失败（退回 sender_id==2）: %s" % e)
        votes = {}
    ids, _ev = classify_senders(rows or [], own, votes)
    return ids


def format_history_rows(rows, nick_of=None, self_nick="我", peer_nick="",
                        max_chars=0, self_ids=None):
    """把 ``db.get_messages()`` 的消息行转成可读文本，用于喂给模型。

    每行 ``[月-日 时:分] 名字：内容``。行序按 ``sort_seq``（同值时按 ``local_id``）
    **升序**排好 —— ``WeChatDB.get_messages()`` 返回的是「最近 N 条、新的在前」，
    直接顺着读会变成倒着说话。名字的取法：自己发的用 ``self_nick``，
    群里其它人优先用真实 wxid 换备注/昵称（wechatauto 1.2.4.1 的
    ``sender_username``），私聊用 ``peer_nick``。非文本消息只写类型
    （``[图片]`` 等），系统/撤回消息丢掉——它们对「模仿说话风格」没用，
    还会把微信自己的文案带进上下文。

    Args:
        rows: ``WeChatDB.get_messages()`` 返回的行。
        nick_of: ``wxid -> 备注/昵称`` 的函数，缺省就不换名。
        self_nick: 账号主人这一方显示成什么，默认「我」。
        peer_nick: 私聊对方的名字；群聊里用不到（按每条消息的发送者取名）。
        max_chars: >0 时从**头部**截断（保留最近的对话）。
    """
    ordered = sorted(rows or [], key=lambda r: (_as_int(r.get("sort_seq")),
                                                _as_int(r.get("local_id"))))
    self_ids = self_ids if self_ids else {"2"}
    lines = []
    for row in ordered:
        type_cn = row.get("type") or ""
        if type_cn in ("系统消息", "撤回消息"):
            continue
        content = _to_text(row.get("content")).strip()
        m = _SENDER_PREFIX_RE.match(content)
        if type_cn and type_cn != "文本":
            # 语音/图片/表情这些没有可直接模仿的文字，只留类型标记
            content = "[%s]" % type_cn
        else:
            content = (content[m.end():] if m else content).strip()
        if not content:
            continue
        sender_id = row.get("sender_id")
        if str(sender_id) in self_ids:
            who = self_nick
        elif m:
            # 群里：正文前缀里的 wxid 才是发送者。sender_username 拿的是
            # message_resource 的全局 rowid，跨分片会串号，不能用来认人。
            who = (nick_of(m.group(1)) if nick_of else "") or m.group(1)
        else:
            who = peer_nick or "对方"
        ts = _as_int(row.get("create_time"))
        stamp = time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "时间未知"
        lines.append("[%s] %s：%s" % (stamp, who, content))
    text = "\n".join(lines)
    if max_chars and len(text) > max_chars:
        text = text[-max_chars:]
    return text


class WxMessage:
    """bot 兼容消息对象（对齐 wxautox4_wechatbot 的消息接口）"""

    def __init__(self, row, chat, db, media, self_wxid, self_ids=None):
        self._row = row
        self._chat = chat
        self._db = db
        self._media = media
        self._self_wxid = self_wxid or ""
        self.local_id = row.get("local_id")
        self.create_time = row.get("create_time")
        self.sort_seq = row.get("sort_seq")

        type_cn = row.get("type") or ""
        self._type_cn = type_cn
        self.type = _TYPE_MAP.get(type_cn, "text")

        sender_id = row.get("sender_id")
        self._is_group = bool(
            self._chat
            and str(getattr(self._chat, "_wxid", "")).endswith("@chatroom")
        )
        # self_ids 由调用方按 status/XML 证据判好传进来（一个会话算一次，见
        # WeChat._make_listen_cb）。real_sender_id 是分片内的短编号，写死 ==2
        # 在换过分片编号的机器上会把"我"当成"对方"，于是自己回复自己。
        is_self = str(sender_id) in (self_ids or {"2"})
        self.attr = "self" if is_self else "friend"

        content = _to_text(row.get("content"))
        prefix = self._extract_prefix_sender(content)
        self.sender_wxid = self._resolve_sender_wxid(row, prefix)
        self.sender = self._resolve_sender(sender_id, prefix)
        self.content = self._clean_content(content, prefix, type_cn)

        self.quote_content = None
        self._link_url = None
        self._merge = None
        self._file_path = None
        self._file_name = None
        self._cached_full = None
        self._classify()

    # ---------------------------------------------------------------- 内部

    def _full_row(self):
        if self._cached_full is None:
            try:
                if (
                    self._chat
                    and getattr(self._chat, "_wxid", None)
                    and self.local_id is not None
                ):
                    full = (
                        self._db.get_message_row(self._chat._wxid, self.local_id) or {}
                    )
                    # 原始列可能是 zstd 帧，不解的话判据永远拿到空串
                    self._cached_full = {
                        k: _decode_cell(v) for k, v in full.items()
                    }
                else:
                    self._cached_full = {}
            except Exception:
                self._cached_full = {}
        return self._cached_full

    @staticmethod
    def _extract_prefix_sender(content):
        m = re.match(r"^(wxid_[^\s:\n]+|gh_[^\s:\n]+|\d{6,}):\n", content)
        return m.group(1) if m else None

    def _resolve_sender_wxid(self, row, prefix):
        """真实发送者 wxid（wechatauto 1.2.4.1 起由 db 层把 real_sender_id 换好）。

        纯数字要丢掉：1.2.4 之前那套兜底会把数字 rowid 冒充成用户名。
        拿不到时退正文前缀（文本消息里才有），再拿不到就是空字符串。
        """
        if self.attr == "self":
            return self._self_wxid
        value = str(row.get("sender_username") or "").strip()
        if value and not value.isdigit():
            return value
        return prefix or ""

    def _nickname_of(self, wxid):
        """wxid -> 备注/昵称（进程内缓存，逐条查 contact.db 太贵）。"""
        if not wxid:
            return ""
        try:
            return self._db.nickname_map().get(wxid, "") or ""
        except Exception:
            return ""

    def _resolve_sender(self, sender_id, prefix):
        # 微信4.x 数据库里 real_sender_id 只是短数字ID，不能当 wxid 用。
        if self.attr == "self":
            try:
                return self._db.get_self_info().get("nick_name") or "我"
            except Exception:
                return "我"
        if self._is_group:
            # 群里先用真 wxid 换名字：图片/文件/语音这些类型正文里没有
            # "wxid_xxx:\n" 前缀，旧实现只能回落到一个无意义的数字。
            name = self._nickname_of(self.sender_wxid) or self._nickname_of(prefix)
            return name or ("群成员%s" % sender_id if str(sender_id).isdigit() else str(sender_id))
        # 私聊：对方就是聊天窗口本身
        try:
            return self._chat.who or "对方"
        except Exception:
            return "对方"

    @staticmethod
    def _clean_content(content, prefix, type_cn=""):
        if prefix:
            content = re.sub(r"^" + re.escape(prefix) + r":\n", "", content)
        content = content.replace("[文本]", "").strip()
        return _fold_xml_content(content, type_cn)

    def _classify(self):
        if self._type_cn == "文件/链接/卡片":
            full = self._full_row()
            raw = _to_text(full.get("content"))
            packed = _to_text(full.get("packed_info"))
            summary = _to_text(self._row.get("content"))
            # 摘要列(get_messages)通常是解开的 XML，原始列解压后字段更全；
            # 两边都看一眼，取信息多的那份。
            blob = "\n".join(t for t in (raw, packed, summary) if t)
            title = _tag_val(blob, "title")

            if "<refermsg" in blob:
                self.type = "quote"
                self.quote_content = (
                    _tag_val(blob, "content") or title or self.content or "[引用消息]"
                )
                return
            if "<record" in blob:
                self.type = "merge"
                self._merge = _parse_merge_records(blob)
                return

            # 链接卡片：只认卡面 <url> 里的网页地址。以前是「blob 里有 http 就算链接」，
            # 于是视频号/表情卡片的 stodownload 资源地址被当成网页链接送去抓取。
            url = _first_http_url(_tag_val(blob, "url")) or _first_http_url(_tag_val(blob, "linkurl"))
            if not url and "<findernamecard" not in blob and "<wefilename" not in blob:
                # 公众号文章一类会把链接直接写在正文里，过滤掉资源域名后仍可接受
                url = _first_http_url(_strip_tags(blob))
            if url:
                self.type = "link"
                self._link_url = url
                return

            if "<wefilename" in blob or "<md5" in blob and "<appmsg" not in blob:
                self.type = "file"
                self._file_name = _tag_val(blob, "wefilename", "title")
                return
            self.type = "file"
        elif self._type_cn == "系统消息":
            if "拍了拍" in self.content:
                self.attr = "tickle"

    # ------------------------------------------------------------- 对外接口

    def to_text(self):
        if self.type == "voice":
            return ""
        return self.content

    def get_url(self):
        return self._link_url

    def get_messages(self):
        return self._merge or []

    def voice_status(self):
        """这条语音的音频到底在不在本地（委托 wechatauto 的 voice_status）。

        取不到音频时 `download_voice()` 只返回 None，调用方分不清「微信本地
        根本没存这段音频」和「库读挂了」；这里给出 reason。非语音/查不到返回 {}。
        """
        if self.type != "voice" or not self._chat or self.local_id is None:
            return {}
        wxid = getattr(self._chat, "_wxid", None)
        if not wxid:
            return {}
        try:
            return self._media.voice_status(wxid, self.local_id) or {}
        except Exception as e:
            wxlog.debug("语音状态查询失败: %s" % e)
            return {}

    def voice_note(self):
        """语音可用性的一句话说明（供拼进模型上下文）。非语音返回空串。"""
        if self.type != "voice":
            return ""
        status = self.voice_status()
        reason = status.get("reason")
        if reason == "ok":
            return "音频在本地，但本兼容层不做语音转文字"
        if reason:
            return _VOICE_REASON_ZH.get(reason, "音频不可用 (%s)" % reason)
        return "音频不可用"

    def download(self):
        if (
            self.type == "image"
            and self._chat
            and getattr(self._chat, "_wxid", None)
            and self.local_id is not None
        ):
            try:
                p = self._media.download_image(self._chat._wxid, self.local_id)
                if p:
                    return p
            except Exception as e:
                log.warning("图片下载失败: %s", e)
            # 原图未下载到本地时，回退到缩略图 _t.dat，图片识别仍可用
            try:
                return self._download_thumbnail()
            except Exception as e:
                log.warning("缩略图下载失败: %s", e)
        return None

    def _download_thumbnail(self):
        row = self._db.get_message_row(self._chat._wxid, self.local_id)
        if not row:
            return None
        md5 = self._media._img_md5(row)
        if not md5:
            return None
        base = os.path.join(self._db.account_dir, "msg", "attach")
        hits = glob.glob(os.path.join(base, "**", md5 + "_t.dat"), recursive=True)
        if not hits:
            return None
        data = self._media.decrypt_image(hits[0])
        if not data:
            return None
        if data[:4] == b"\x89PNG":
            ext = "png"
        elif data[:3] == b"GIF":
            ext = "gif"
        else:
            ext = "jpg"
        out = os.path.join(
            self._media.save_dir, "%s_%s_thumb.%s" % (self._chat._wxid, self.local_id, ext)
        )
        os.makedirs(self._media.save_dir, exist_ok=True)
        with open(out, "wb") as f:
            f.write(data)
        return out

    def capture(self, save_dir: str = None):
        """截取当前表情消息画面，返回图片路径；失败返回 None。

        委托 wechatauto 的 EmojiMessage.capture()：打开会话 → 滚动到底 →
        对最后一条消息区域截图并自动裁剪。非表情消息返回 None。
        """
        if self.type != "emotion":
            return None
        try:
            from wechatauto.wx import _db_row_to_message

            # 兼容层把 "表情"/"动画表情" 都归一为 emotion，但 wechatauto
            # 的消息工厂只认 "动画表情"，这里统一后再委托。
            row = dict(self._row)
            if row.get("type") == "表情":
                row["type"] = "动画表情"
            msg = _db_row_to_message(row, self._chat, self._self_wxid)
            return msg.capture(save_dir)
        except Exception as e:
            log.warning("表情截图失败: %s", e)
            return None

    def tickle(self, who: str = None) -> bool:
        """对消息所在会话的对方发起「拍一拍」。

        委托 wechatauto 的 Chat.Poke（右键对方头像 + OCR 菜单）。返回
        是否成功。不指定 who 时拍当前会话对象。
        """
        try:
            chat = self._chat
            if chat is None:
                log.warning("拍一拍失败: 无会话对象")
                return False
            resp = chat.Poke(who or getattr(chat, "who", None))
            return bool(resp and resp.get("status") in ("成功",))
        except Exception as e:
            log.warning("拍一拍失败: %s", e)
            return False

    def select_option(self, option: str, **kwargs) -> bool:
        """对消息所在会话执行菜单操作（当前支持「撤回」）。

        委托 wechatauto 的 Chat.RecallLastMessage。返回是否成功。
        """
        if option not in ("撤回", "recall"):
            log.info("select_option(%s) 暂不支持，已忽略", option)
            return False
        try:
            chat = self._chat
            if chat is None:
                log.warning("撤回失败: 无会话对象")
                return False
            resp = chat.RecallLastMessage(getattr(chat, "who", None))
            return bool(resp and resp.get("status") in ("成功",))
        except Exception as e:
            log.warning("撤回失败: %s", e)
            return False

    def sender_info(self):
        """wxautox4 风格 sender_info：群聊带 group_nickname，私聊不带。

        WeChatBot Desktop 的群/私聊判定与发送者显示依赖该信号；wechatauto
        已在 WxMessage 中解析出真实发送者 wxid/昵称，这里只做兼容映射。
        """
        name = str(self.sender or "")
        info = {"display_name": name, "nickname": name}
        try:
            if self._is_group and name:
                info["group_nickname"] = name
            if getattr(self, "sender_wxid", ""):
                info["id"] = self.sender_wxid
        except Exception:
            pass
        return info

    def __str__(self):
        return "<WxMessage %s from %s: %s>" % (self.type, self.sender, self.content[:50])


def find_listen_alias(listen, uname):
    """在 ``wx.listen`` 里找已经订阅了 ``uname`` 的键（同一会话的另一个名字）。"""
    if not uname:
        return None
    for name, entry in (listen or {}).items():
        chat = entry[0] if isinstance(entry, tuple) else entry
        if getattr(chat, "_wxid", None) == uname:
            return name
    return None


class WeChat(_BaseWeChat):
    """兼容层主类：在 wechatauto.wx.WeChat 之上补齐 bot 需要的接口。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._media = MediaDownloader(self._db)
        self._recall_guard = None
        self._moment_db_cache = None

    # ---------------------------------------------------------- 基础兼容
    # 上游 wechatauto 的 WeChat 没有 IsOnline/GetMyInfo；桌面端会读取
    # wx.nickname 并调用 IsOnline（可选），这里补齐兼容方法。
    def IsOnline(self):
        try:
            return bool(self._gui and self._db)
        except Exception:
            return True

    def GetMyInfo(self):
        name = str(getattr(self, "nickname", "") or "")
        return {"display_name": name, "nickname": name, "id": getattr(self, "wxid", "") or ""}

    # ------------------------------------------------------------- 消息监听

    def _make_listen_cb(self, chat, callback):
        self_wxid = ""
        try:
            self_wxid = self._db.get_self_info()["username"]
        except Exception:
            pass
        # 一个会话只判一次（订阅时），不放在每条消息的回调里。cap=400：只看这个
        # 会话最近的几百条，几万条的群不做全表扫。
        wxid = str(getattr(chat, "_wxid", "") or "")
        self_ids = resolve_self_ids(self._db, wxid, cap=400) if wxid else set()
        if wxid:
            wxlog.info("会话 %s 的「我」= sender_id %s"
                       % (wxid, "、".join(sorted(self_ids)) or "（未判出，按 2 兜底）"))

        def _wrapper(row, listener):
            try:
                msg = WxMessage(row, chat, self._db, self._media, self_wxid, self_ids)
                callback(msg, chat)
            except Exception:
                import traceback

                wxlog.debug("wxbot 监听回调错误:\n%s" % traceback.format_exc())

        return _wrapper

    def AddListenChat(self, nickname=None, callback=None, **kwargs):
        """校验昵称确实存在后再监听；找不到返回失败（falsy），供 bot 退出。

        相比基类更稳健：
          * 微信写库瞬间会抛 sqlite "database disk image is malformed"，这里做重试；
          * 预先设置水位后再注册回调，避免水位初始化失败导致旧消息洪泛。
        """
        if not nickname:
            return WxResponse.failure("昵称为空")
        if nickname in self.listen:
            return WxResponse.failure("该聊天已监听")
        uname = self._resolve_uname(nickname)
        if uname is None:
            return WxResponse.failure("找不到聊天窗口: %s" % nickname)
        # 同一个会话可能被两个名字（备注/昵称）各订阅一次：监听器按 wxid 分发，
        # 两个回调都会触发，于是每条消息各回一遍。只登记别名，不重复注册。
        alias = find_listen_alias(self.listen, uname)
        if alias is not None:
            existing_chat = self.listen[alias]
            existing_chat = existing_chat[0] if isinstance(existing_chat, tuple) else existing_chat
            wrapper = self._listen_wrappers.get(alias)
            self.listen[nickname] = (existing_chat, callback)
            if wrapper is not None:
                self._listen_wrappers[nickname] = wrapper
            wxlog.warning("会话 %s 已经以「%s」监听，新增的「%s」只登记别名，不重复订阅",
                          uname, alias, nickname)
            return existing_chat
        if not self._listener_is_listening:
            self._listener_start()  # 首次调用，listen 为空，仅启动监听线程
        chat = _BaseChat(nickname, self._gui, self._db)
        if uname != chat._wxid:
            chat._wxid = uname
        self.listen[nickname] = (chat, callback)
        self._listen_wrappers[nickname] = self._make_listen_cb(chat, callback)
        listener = self._listener
        if listener is None:
            return WxResponse.failure("监听器未启动: %s" % nickname)
        # 先设水位（带重试），再注册回调
        for attempt in range(5):
            try:
                msgs = self._db.get_messages(uname, limit=1)
                listener._watermark[uname] = msgs[0]["sort_seq"] if msgs else 0
                listener.add_listener(uname, self._listen_wrappers[nickname])
                return chat
            except (sqlite3.DatabaseError, sqlite3.OperationalError) as e:
                log.warning("数据库暂不可用(第%d次, %s): %s", attempt + 1, nickname, e)
                time.sleep(1.5)
        return WxResponse.failure("监听失败: %s" % nickname)

    def _resolve_uname(self, nickname):
        """昵称 -> username；数据库瞬时不可用时重试。找不到返回 None。"""
        if nickname in ("filehelper", "文件传输助手"):
            return "filehelper"
        for _ in range(5):
            try:
                for hit in self._db.search_contact(nickname):
                    if nickname in (hit.get("nick_name"), hit.get("remark")):
                        return hit["username"]
                return None
            except (sqlite3.DatabaseError, sqlite3.OperationalError) as e:
                log.warning("数据库暂不可用(解析昵称): %s", e)
                time.sleep(1.5)
        return None

    # --------------------------------------------------------------- 发送

    def _display_name(self, who):
        """who 可能是昵称，也可能是 username(wxid/@chatroom)，统一转成界面显示名。"""
        if not who:
            return who
        if who in ("filehelper", "文件传输助手"):
            return "文件传输助手"
        try:
            nick = self._db.get_nickname(who)
            if nick and nick != who:
                return nick
        except Exception:
            pass
        return who

    # ---- 稳定文本发送（针对微信 4.2.x 的 UIA 回车/焦点问题） -----------------
    # 现象：wechatauto 的 UIA send_text() 在 e.SendKeys("{Enter}") 时，微信发送后
    # 会重建输入框控件，SendKeys 可能在回车已投递后仍抛异常，返回 False 并置
    # _send_attempted=True，调用方只能报“已尝试发送但结果未确认”；上层若重试就会
    # 重复发送（实测一条消息被发 3 次），不重试又可能让用户以为没发出去。
    # 这里改用「UIA 打开会话 + 粘贴/回读 + WinInput 投递回车 + 输入框清空/
    # 数据库回读确认」，并在发送前把微信置前、刷新失效的窗口/UIA；回车一旦投递
    # 就不再走会自动重试的 wechatauto 发送，避免重复。

    def _wait_db_confirm(self, uname, text, since_id=None, since_ts=None, timeout=3.0):
        if not uname or not text:
            return False
        want = str(text).strip()
        if not want:
            return False
        deadline = time.time() + max(0.0, timeout)
        while True:
            try:
                rows = self._db.get_messages(uname, limit=60)
                for r in rows:
                    lid = r.get('local_id')
                    try:
                        if since_id is not None and lid is not None and int(lid) <= int(since_id):
                            continue
                    except Exception:
                        pass
                    if since_ts is not None:
                        try:
                            if int(r.get('create_time') or 0) < int(since_ts) - 2:
                                continue
                        except Exception:
                            pass
                    c = str(r.get('content') or '').strip()
                    if c == want or (want in c and len(want) >= 4):
                        return True
            except Exception as e:
                log.debug("发送后数据库回读失败: %s", e)
            if time.time() >= deadline:
                return False
            time.sleep(0.5)

    def _uia_input_cleared(self, uia):
        """True=输入框已清空；False=仍有文字；None=读不到（控件已重建/销毁）。"""
        try:
            e = uia._chat_input()
            if e is None:
                return None
            val = uia._read_edit_value(e)
            if val is None:
                return None
            return not str(val).strip()
        except Exception:
            return None

    def _stable_uia_send_text(self, text, target):
        """UIA 稳定文本发送。返回 WxResponse；返回 None 表示未投递回车、可安全走原路径。"""
        gui = self._gui
        uname = None
        since_id = None
        since_ts = int(time.time())
        try:
            gui.main_hwnd  # 确认属性存在
            try:
                if hasattr(gui, 'is_alive') and not gui.is_alive():
                    if hasattr(gui, '_reacquire_main_window'):
                        gui._reacquire_main_window()
            except Exception:
                pass
            try:
                uname = self._resolve_uname(target)
            except Exception:
                uname = None
            if uname:
                try:
                    latest = self._db.get_messages(uname, limit=1)
                    if latest:
                        since_id = latest[0].get('local_id')
                except Exception:
                    since_id = None
            uia = gui._get_uia()
            if uia is None:
                wxlog.info("发送前 UIA 不可用，尝试热激活/置前微信…")
                try:
                    gui.ensure_visible()
                except Exception:
                    pass
                uia = gui._get_uia(refresh=True)
            if uia is None:
                # 4.5.1 调试开关：冻结版若 UIA 仍不可用，把真实异常打出来（WARNING 级）
                if os.environ.get('WECHATBOT_WX_DEBUG') == '1':
                    try:
                        import uiautomation as _auto
                        _bin = os.path.join(os.path.dirname(os.path.abspath(_auto.__file__)), 'bin')
                        wxlog.warning("UIA debug: import uiautomation OK; file=%s; bin=%s; exists=%s",
                                      getattr(_auto, '__file__', None), _bin, os.path.isdir(_bin))
                    except Exception as _exc:
                        wxlog.warning("UIA debug: import uiautomation failed: %s: %s",
                                      type(_exc).__name__, _exc)
                    try:
                        from wechatauto.uia_driver import WeChatUIA as _WeChatUIA
                        _probe = _WeChatUIA(hwnd=gui.main_hwnd)
                        _ok = _probe.ensure_window()
                        wxlog.warning("UIA debug: WeChatUIA ensure_window=%s hwnd=%s",
                                      _ok, gui.main_hwnd)
                    except Exception as _exc:
                        wxlog.warning("UIA debug: WeChatUIA failed: %s: %s",
                                      type(_exc).__name__, _exc)
                return None
            if gui._window_kind(uia) in ('chat', 'history'):
                return None
            try:
                gui.bring_to_front(keep_topmost=True)
            except Exception:
                pass
            try:
                if not uia.ensure_window():
                    return None
                if target and uia.current_chat() != target:
                    if not uia.open_chat(target):
                        # 可能停在朋友圈/通讯录等非聊天页：先切回聊天页再试一次
                        try:
                            if hasattr(uia, 'back_to_chat_tab') and uia.back_to_chat_tab():
                                if uia.open_chat(target):
                                    wxlog.info("UIA 切回聊天页后已打开会话: %s", target)
                                else:
                                    raise RuntimeError("切回聊天页后仍打不开会话")
                            else:
                                raise RuntimeError("无法切回聊天页")
                        except Exception as _open_exc:
                            wxlog.warning("UIA 打开会话失败，交回原发送路径: %s (%s)", target, _open_exc)
                            return None
                e = uia._chat_input()
                if e is None and hasattr(uia, 'back_to_chat_tab'):
                    try:
                        if uia.back_to_chat_tab():
                            e = uia._chat_input()
                    except Exception:
                        pass
                if e is None:
                    wxlog.warning("UIA 未找到聊天输入框: %s", target)
                    return None
                ok = False
                for attempt in range(2):
                    try:
                        if attempt == 0:
                            e = uia._chat_input() or e
                        uia._paste_into(e, text, clear=True)
                    except Exception as exc:
                        wxlog.warning("UIA 粘贴失败（第%d次）: %s", attempt + 1, exc)
                        try:
                            e.SendKeys("{Ctrl}a{Delete}", waitTime=0.05)
                        except Exception:
                            pass
                        time.sleep(0.3)
                        continue
                    time.sleep(0.25)
                    try:
                        ok, _got, _score = uia._paste_landed(e, text)
                    except Exception:
                        ok, _got, _score = False, '', 0.0
                    if ok:
                        break
                    try:
                        e.SendKeys("{Ctrl}a{Delete}", waitTime=0.05)
                    except Exception:
                        pass
                    time.sleep(0.35)
                if not ok:
                    wxlog.warning("UIA 输入框内容回读不匹配（未回车，可安全回退/重试）")
                    return None
                # 回车用 WinInput 投递（与 OCR 发送一致），避免 e.SendKeys 在控件
                # 重建时抛异常；一旦按下就不再交给会自动重试的旧路径。
                try:
                    gui._input.key(0x0D)  # VK_RETURN
                except Exception as exc:
                    wxlog.warning("投递回车失败: %s", exc)
                    # 不确认是否已投递，按未确认处理，禁止上层重复发送。
                    if self._wait_db_confirm(uname, text, since_id, since_ts, timeout=4.0):
                        return WxResponse.success(f'消息已发送：{text}', data={'content': text})
                    return WxResponse.failure(
                        '已尝试发送但结果未确认，为避免重复发送不再自动重试',
                        data={'content': text, 'retryable': False})
                cleared = None
                deadline = time.time() + 2.8
                while time.time() < deadline:
                    time.sleep(0.25)
                    cleared = self._uia_input_cleared(uia)
                    if cleared is True:
                        break
                if cleared is True:
                    return WxResponse.success(f'消息已发送：{text}', data={'content': text})
                if self._wait_db_confirm(uname, text, since_id, since_ts, timeout=3.0):
                    return WxResponse.success(f'消息已发送：{text}', data={'content': text})
                return WxResponse.failure(
                    '已尝试发送但结果未确认，为避免重复发送不再自动重试',
                    data={'content': text, 'retryable': False})
            finally:
                try:
                    gui.restore_zorder()
                except Exception:
                    pass
        except Exception as exc:
            log.warning("稳定 UIA 发送异常（交回原路径）: %s", exc)
            return None

    def SendMsg(self, msg, who=None, **kwargs):
        target = self._display_name(who)
        if isinstance(msg, str) and not kwargs.get('at'):
            try:
                with LockManager.acquire():
                    result = self._stable_uia_send_text(msg, target)
                if result is not None:
                    return result
            except Exception as exc:
                log.warning("稳定 UIA 发送失败，回退原发送路径: %s", exc)
        return super().SendMsg(msg, who=target, **kwargs)

    def SendFiles(self, filepath, who=None, **kwargs):
        who = self._display_name(who)
        if isinstance(filepath, str) and filepath.lower().endswith(_IMG_EXTS):
            try:
                return self._gui.send_image(filepath, who)
            except Exception as e:
                log.warning("send_image 失败，回退为文件发送: %s", e)
        return super().SendFiles(filepath, who=who, **kwargs)

    # ----------------------------------------------------------- 会话/窗口

    def GetListenChatType(self, nickname):
        """直接从已注册的监听对象读取聊天类型，避免全量扫描会话。

        返回 "group"/"friend"；未监听该昵称时返回 None。
        """
        if not nickname:
            return None
        entry = self.listen.get(nickname)
        if not entry:
            return None
        chat = entry[0] if isinstance(entry, tuple) else entry
        try:
            info = chat.ChatInfo()
        except Exception as e:
            log.warning("GetListenChatType(%s) 失败: %s", nickname, e)
            return None
        return info.get("chat_type")

    def GetAllSubWindow(self):
        """返回所有会话的 Chat 实例（用于 bot 判断群聊/私聊）。

        会话上限从 50 提到 500：wechatauto 自己的监听发现用的就是 500，
        50 会让「最近 50 个会话之外」的群聊判不出类型（get_chat_type_info
        的回退路径依赖这个列表）。
        """
        subs = []
        try:
            for row in self._db.get_sessions(limit=500):
                username = row.get("username")
                if not username:
                    continue
                name = username
                try:
                    nick = self._db.get_nickname(username)
                    if nick and nick != username:
                        name = nick
                except Exception:
                    pass
                chat = _BaseChat(name, self._gui, self._db)
                if username != chat._wxid:
                    chat._wxid = username
                subs.append(chat)
        except Exception as e:
            log.warning("GetAllSubWindow 失败: %s", e)
        return subs

    def _as_session_username(self, name):
        """把会话标识统一成 username。

        传进来的可能已经是 username（`xxx@chatroom` / `wxid_xxx`），这时不能
        再走一遍通讯录搜索——`_resolve_uname` 是按昵称/备注匹配的，对群 wxid
        会返回 None，于是「按 wxid 查群成员」会查不到。
        """
        if not name:
            return None
        text = str(name)
        if text.endswith("@chatroom") or text.startswith(("wxid_", "gh_")):
            return text
        if text in ("filehelper", "文件传输助手"):
            return "filehelper"
        try:
            return self._resolve_uname(text)
        except Exception:
            return None

    # --------------------------------------------------------------- 群成员

    def GetGroupMembers(self, nickname):
        """群成员列表（静态读库，不点界面）。

        每条含 username / nick_name / remark / is_owner。wechatauto 的
        GetGroupMembers 只对 `@chatroom` 生效，配合监听回调里的
        `msg.sender_wxid` 能认出「不在通讯录里的人」。非群聊/找不到返回 []。
        """
        uname = self._as_session_username(nickname or "")
        if not uname or not uname.endswith("@chatroom"):
            return []
        try:
            return self._db.get_group_members(uname) or []
        except Exception as e:
            wxlog.warning("群成员查询失败 (%s): %s" % (nickname, e))
            return []

    # ------------------------------------------------------------ 防撤回

    def GetNickname(self, user):
        """wxid/username -> 备注或昵称（拿不到就返回空串，不抛异常）。

        朋友圈动态只给发布者 wxid，要对上「用户列表」里填的名字就得用它。
        """
        if not user:
            return ""
        try:
            name = self._db.nickname_map().get(user, "")
            if name:
                return name
        except Exception:
            pass
        try:
            name = self._db.get_nickname(user)
            return "" if name == user else (name or "")
        except Exception:
            return ""

    def StartRecallGuard(self, backfill=50, scan_interval=None, scan_limit=None):
        """挂上 wechatauto 的 RecallGuard（镜像 + 媒体备份 + 撤回复原）。

        只读微信库、只写自己的镜像目录（默认 ~/Documents/wechatauto_recall），
        不驱动界面。覆盖范围是当前**已监听**的会话：传 users=None 给底层会
        监听全部会话，轮询成本随会话数线性涨。

        Args:
            backfill: 启动时把每个会话最近多少条历史消息补进镜像（0 表示不补）。
            scan_interval: 撤回轮询间隔秒数，None 用底层默认 2.0。
            scan_limit: 每会话每轮重读最近多少条，None 用底层默认 30。

        返回是否挂载成功。重复调用是幂等的。
        """
        if self._recall_guard is not None:
            return True
        if self._listener is None:
            wxlog.warning("RecallGuard 未启动：监听器尚未启动")
            return False
        users = []
        for name in list(self.listen.keys()):
            try:
                uname = self._resolve_uname(name)
            except Exception:
                uname = None
            if uname and uname not in users:
                users.append(uname)
        if not users:
            wxlog.warning("RecallGuard 未启动：监听列表为空")
            return False
        kwargs = {}
        try:
            if scan_interval:
                kwargs["scan_interval"] = max(0.5, float(scan_interval))
            if scan_limit:
                kwargs["scan_limit"] = max(1, int(scan_limit))
        except (TypeError, ValueError):
            kwargs = {}
        try:
            from wechatauto.recall import RecallGuard

            guard = RecallGuard(self._db, downloader=self._media, **kwargs)
            guard.watch(self._listener, users=users, backfill=int(backfill or 0))
        except Exception as e:
            wxlog.warning("RecallGuard 启动失败: %s" % e)
            return False
        self._recall_guard = guard
        log.info("防撤回已挂载，覆盖 %d 个会话", len(users))
        return True

    def StopRecallGuard(self):
        guard, self._recall_guard = self._recall_guard, None
        if guard is not None:
            try:
                guard.close()
            except Exception as e:
                wxlog.debug("RecallGuard 关闭异常: %s" % e)

    def GetRecalled(self, chat=None, limit=20):
        """撤回事件记录（新的在前）：chat/revoke_time/revoker/original_content。

        chat 传昵称或 username，留空为全部会话。original_content 是监听期间
        存进镜像的原文；监听之前就被撤回的救不回来，这一条会是空串。
        未挂 RecallGuard 时返回 []。
        """
        if self._recall_guard is None:
            return []
        uname = self._as_session_username(chat) if chat else None
        try:
            return self._recall_guard.get_recalled(uname, limit=limit) or []
        except Exception as e:
            wxlog.warning("读取撤回记录失败: %s" % e)
            return []

    # ------------------------------------------------------------- 聊天记录

    def ResolveSession(self, nickname):
        """昵称/备注/username -> 会话 username；找不到返回 None。纯读库。"""
        return self._as_session_username(nickname or "")

    def GetHistoryText(self, who, limit=30, max_chars=4000):
        """读某个会话最近的聊天记录并转成文本（纯读库，不驱动界面）。

        Args:
            who: 昵称、备注或 username。
            limit: 读最近多少条消息（非文本只留类型标记）。
            max_chars: 文本上限，超出从头部截断（保留最近的）。

        Returns:
            (username, text)：解析不到会话时是 (None, "")；读库失败时
            username 有值、text 为空串，调用方据此区分「没这个人」和「读不到」。
        """
        return read_history_text(who, limit=limit, max_chars=max_chars, db=self._db)

    # ------------------------------------------------------------ 朋友圈

    def _moment_db(self):
        if self._moment_db_cache is None:
            self._moment_db_cache = MomentDB(self._db)
        return self._moment_db_cache

    def GetMoments(self, who=None, limit=5):
        """读某人最近的朋友圈动态（纯读库，不驱动界面）。

        who 传昵称/username；留空读自己的。返回 feed 列表，每条含
        tid / nickname / text / create_time / images / videos / likes / comments。
        """
        try:
            username = self._as_session_username(who) if who else None
            return self._moment_db().get_moments(
                username=username or self._db.wxid, limit=limit
            ) or []
        except Exception as e:
            wxlog.warning("读取朋友圈失败 (%s): %s" % (who, e))
            return []

    def GetNewMoments(self, since_tid=None, limit=200):
        """增量拉取比 since_tid 新的动态，返回 (feeds, new_latest_tid)。

        适合自己写「有新朋友圈就处理」的轮询：无新动态时 feeds 为空、
        new_latest_tid 为 None（水位不用推进）。

        注意水位要用返回的 new_latest_tid（int），别用 feed['tid']：自己发的
        动态 tid 是 wxid 字符串，拿它当水位会直接抛 TypeError。
        """
        try:
            return self._moment_db().get_moments_since(since_tid, limit=limit)
        except Exception as e:
            wxlog.warning("增量读取朋友圈失败: %s" % e)
            return [], None

    def GetMomentInteractions(self, only_unread=False, limit=50):
        """他人对我朋友圈的点赞/评论通知（SnsMessage_tmp3，纯读库）。

        每条含 type(1=赞/2=评论)、from_nickname、content、create_time、unread。
        """
        try:
            return self._moment_db().get_interactions(
                limit=limit, only_unread=only_unread
            ) or []
        except Exception as e:
            wxlog.warning("读取朋友圈互动失败: %s" % e)
            return []

    # ------------------------------------------------------------ 朋友圈发布（4.6.0）

    def _moment_pid(self):
        try:
            pid = getattr(self._gui, "pid", None)
            if pid:
                return int(pid)
        except Exception:
            pass
        try:
            import win32process
            return int(win32process.GetWindowThreadProcessId(self._gui.main_hwnd)[1])
        except Exception:
            return 0

    def _moment_windows(self):
        """当前微信进程的可见顶层窗口（选择文件、朋友圈编辑窗、隐私弹层等）。"""
        import win32gui
        import win32process
        pid = self._moment_pid()
        out = []

        def _cb(hwnd, _):
            try:
                if win32gui.IsWindowVisible(hwnd) and win32gui.IsWindowEnabled(hwnd):
                    _, p = win32process.GetWindowThreadProcessId(hwnd)
                    if not pid or p == pid:
                        out.append(hwnd)
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        return out

    @staticmethod
    def _moment_title(hwnd):
        try:
            import win32gui
            return (win32gui.GetWindowText(hwnd) or "").strip()
        except Exception:
            return ""

    def _moment_find_uia_class(self, class_names):
        import uiautomation as auto
        wanted = set(class_names)
        for hwnd in self._moment_windows():
            try:
                root = auto.ControlFromHandle(hwnd)
                if (root.ClassName or "") in wanted:
                    return hwnd, root
            except Exception:
                continue
        return None, None

    def _moment_find_editor(self):
        return self._moment_find_uia_class(("mmui::SnsPublishPanel",))

    def _moment_find_privacy(self):
        """找隐私弹层：必须含「私密」单选项，避免误认同名窗口。

        微信 4.2.x 实测弹层是顶层窗口 mmui::XLayerWindow；若以后版本换了
        弹层类名，只要窗口里同时有「私密」单选项也认，避免死认类名找不到。
        """
        import uiautomation as auto
        fallback = None
        for hwnd in self._moment_windows():
            try:
                root = auto.ControlFromHandle(hwnd)
                if self._moment_dfs_find(root, "RadioButtonControl", "私密", max_depth=12) is None:
                    continue
                if (root.ClassName or "") in ("mmui::XLayerWindow", "mmui::XDialog"):
                    return hwnd, root
                if fallback is None:
                    fallback = (hwnd, root)
            except Exception:
                continue
        if fallback is not None:
            return fallback
        return None, None

    def _moment_find_file_dialog(self):
        for hwnd in self._moment_windows():
            title = self._moment_title(hwnd)
            if title in ("选择文件", "打开", "Open") or "选择文件" in title:
                return hwnd
        return None

    def _moment_find_confirm(self, button_name):
        import uiautomation as auto
        for hwnd in self._moment_windows():
            try:
                root = auto.ControlFromHandle(hwnd)
                if self._moment_dfs_find(root, "ButtonControl", button_name, max_depth=12) is not None:
                    return hwnd, root
            except Exception:
                continue
        return None, None

    @staticmethod
    def _moment_dfs_find(root, control_type, name=None, class_name=None, max_depth=18):
        """深度遍历查找控件。

        微信 4.2 的朋友圈编辑窗是自绘控件树，uiautomation 的
        root.ButtonControl(Name=...) 走 UIA FindFirst 常常找不到（但
        GetChildren 里明明有）；这里统一沿 GetChildren 递归匹配。
        """
        try:
            stack = [(root, 0)]
            while stack:
                c, depth = stack.pop(0)
                if depth > max_depth:
                    continue
                try:
                    cname = (c.Name or "").strip()
                    ccls = c.ClassName or ""
                    ctype = c.ControlTypeName
                    if (control_type is None or ctype == control_type) and \
                            (name is None or cname == name) and \
                            (class_name is None or ccls == class_name):
                        return c
                except Exception:
                    pass
                try:
                    for ch in c.GetChildren():
                        stack.append((ch, depth + 1))
                except Exception:
                    pass
        except Exception:
            pass
        return None

    def _moment_control(self, hwnd, kind, name=None, timeout=2.5, exists_wait=0.35):
        """从 hwnd 重新取 UIA 根并深度遍历查找控件（窗口重建/UIA 瞬时失效时重试）。"""
        import uiautomation as auto
        deadline = time.time() + max(0.1, timeout)
        last = None
        while time.time() < deadline:
            try:
                root = auto.ControlFromHandle(hwnd)
                c = self._moment_dfs_find(root, kind, name)
                if c is not None:
                    return root, c
            except Exception as exc:
                last = exc
            time.sleep(0.2)
        if last is not None:
            wxlog.debug("朋友圈 UIA 查找 %s(%s) 未命中: %s", kind, name, last)
        return None, None

    @staticmethod
    def _moment_read_value(ctrl):
        try:
            vp = ctrl.GetValuePattern()
            if vp is None:
                return None
            return vp.Value
        except Exception:
            return None

    def _moment_ocr_window(self, hwnd):
        """对窗口截图并 OCR，返回 [(text,x,y,w,h)]（窗口内相对坐标）。"""
        try:
            import win32gui
            from PIL import ImageGrab
            from wechatauto.guia import ScreenOCR
            rc = win32gui.GetWindowRect(hwnd)
            im = ImageGrab.grab(bbox=rc)
            return ScreenOCR.recognize(im) or []
        except Exception as exc:
            wxlog.debug("朋友圈窗口 OCR 失败: %s", exc)
            return []

    def _moment_click_ocr(self, hwnd, needles):
        """在窗口内 OCR 查找文字并点击；返回是否点击。"""
        try:
            import win32gui
            import pyautogui
            rc = win32gui.GetWindowRect(hwnd)
            items = self._moment_ocr_window(hwnd)
            for needle in needles:
                for text, x, y, w, h in items:
                    if needle in (text or ""):
                        pyautogui.click(rc[0] + x + w // 2, rc[1] + y + h // 2)
                        return True
        except Exception as exc:
            wxlog.debug("朋友圈 OCR 点击失败: %s", exc)
        return False

    @staticmethod
    def _moment_click_in_window(hwnd, rx, ry):
        try:
            import win32gui
            import pyautogui
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            x = int(left + (right - left) * rx)
            y = int(top + (bottom - top) * ry)
            pyautogui.click(x, y)
            return True
        except Exception:
            return False

    def _moment_long_press(self, hwnd, rx, ry, seconds=1.5):
        pos = None
        try:
            import win32gui
            import pyautogui
            pos = pyautogui.position()
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            x = int(left + (right - left) * rx)
            y = int(top + (bottom - top) * ry)
            pyautogui.moveTo(x, y)
            pyautogui.mouseDown()
            time.sleep(seconds)
            pyautogui.mouseUp()
            return True
        except Exception as exc:
            wxlog.warning("朋友圈长按失败: %s", exc)
            return False
        finally:
            if pos is not None:
                try:
                    import pyautogui
                    pyautogui.moveTo(pos)
                except Exception:
                    pass

    def _moment_bring_front(self):
        try:
            if hasattr(self._gui, "is_alive") and not self._gui.is_alive():
                if hasattr(self._gui, "_reacquire_main_window"):
                    self._gui._reacquire_main_window()
            self._gui.bring_to_front(keep_topmost=True)
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.ShowWindow(self._gui.main_hwnd, 9)
                ctypes.windll.user32.SetForegroundWindow(self._gui.main_hwnd)
            except Exception:
                pass
        time.sleep(0.4)
        # 提前热激活/初始化 UIA：否则自绘朋友圈页的「发表」按钮尚未进控件树，
        # 直接 Find 会失败并落到坐标猜测（容易点空）。
        try:
            uia = self._gui._get_uia()
            if uia is None:
                self._gui._get_uia(refresh=True)
        except Exception as exc:
            wxlog.debug("朋友圈 UIA 预热失败: %s", exc)
        time.sleep(0.3)

    def _moment_release_foreground(self):
        try:
            self._gui.restore_zorder()
        except Exception:
            pass
        try:
            uia = self._gui._get_uia()
            if uia is not None and hasattr(uia, "back_to_chat_tab"):
                uia.back_to_chat_tab()
        except Exception:
            pass

    def _moment_click_main_publish(self, long_press=False):
        """点击朋友圈页右上角「发表」：短按=选图片，长按=纯文字。"""
        try:
            import win32gui
            import pyautogui
            main_hwnd = self._gui.main_hwnd
            root, btn = self._moment_control(main_hwnd, "ButtonControl", "发表", timeout=3.5)
            if btn is None:
                # 再热激活一次 UIA 并重试，避免只拿到 Qt 壳
                try:
                    self._gui._get_uia(refresh=True)
                except Exception:
                    pass
                root, btn = self._moment_control(main_hwnd, "ButtonControl", "发表", timeout=3.0)
            if btn is not None:
                rc = btn.BoundingRectangle
                x = (rc.left + rc.right) // 2
                y = (rc.top + rc.bottom) // 2
                wxlog.info("朋友圈「发表」按钮已定位: (%s,%s) 长按=%s", x, y, bool(long_press))
            else:
                # 自绘相机图标通常位于右上角固定像素位置（标题栏下）
                l, t, r, b = win32gui.GetWindowRect(main_hwnd)
                x, y = int(r - 82), int(t + 56)
                wxlog.warning("朋友圈「发表」按钮 UIA 未命中，改用坐标 (%s,%s)", x, y)
            if long_press:
                pos = None
                try:
                    pos = pyautogui.position()
                    pyautogui.moveTo(x, y)
                    pyautogui.mouseDown()
                    time.sleep(1.5)
                    pyautogui.mouseUp()
                    return True
                finally:
                    if pos is not None:
                        try:
                            pyautogui.moveTo(pos)
                        except Exception:
                            pass
            pyautogui.click(x, y)
            return True
        except Exception as exc:
            wxlog.warning("点击朋友圈「发表」失败: %s", exc)
            return False

    def _moment_open_text_editor(self):
        if not self._moment_click_main_publish(long_press=True):
            return None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            edh, ed = self._moment_find_editor()
            if ed is not None:
                return edh, ed
            # 长按没被识别成长按时，可能弹出选择文件框：取消之，避免挡住后续操作
            dlg = self._moment_find_file_dialog()
            if dlg:
                try:
                    import pyautogui
                    import ctypes
                    ctypes.windll.user32.SetForegroundWindow(dlg)
                    time.sleep(0.2)
                    pyautogui.press("esc")
                except Exception:
                    pass
                return None, None
            time.sleep(0.25)
        return None, None

    def _moment_select_image(self, image_path):
        """短按发表 → 选择文件对话框 → 输入路径 → 打开；返回编辑窗。"""
        if not self._moment_click_main_publish(long_press=False):
            wxlog.warning("朋友圈配图：未能点击「发表」按钮")
            return None, None
        dlg = None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            dlg = self._moment_find_file_dialog()
            if dlg:
                break
            time.sleep(0.25)
        if not dlg:
            return None, None
        try:
            import pyautogui
            import pyperclip
            import ctypes
            ctypes.windll.user32.SetForegroundWindow(dlg)
            time.sleep(0.35)
            pyautogui.hotkey("alt", "n")
            time.sleep(0.25)
            pyperclip.copy(os.path.abspath(image_path))
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.25)
            pyautogui.press("enter")
        except Exception as exc:
            wxlog.warning("选择朋友圈图片失败: %s", exc)
            try:
                import pyautogui
                pyautogui.press("esc")
            except Exception:
                pass
            return None, None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if not self._moment_find_file_dialog():
                break
            time.sleep(0.25)
        deadline = time.time() + 10.0
        while time.time() < deadline:
            edh, ed = self._moment_find_editor()
            if ed is not None:
                return edh, ed
            time.sleep(0.25)
        # 清理残留的选择文件框，避免卡住后续发送
        try:
            dlg = self._moment_find_file_dialog()
            if dlg:
                import pyautogui
                import ctypes
                ctypes.windll.user32.SetForegroundWindow(dlg)
                pyautogui.press("esc")
        except Exception:
            pass
        return None, None

    @staticmethod
    def _moment_normalize_images(image_path=None, image_paths=None):
        """合并 image_path/image_paths，去重、过滤无效文件、最多 9 张。

        返回绝对路径列表（顺序为输入顺序，越界/重复/无效条目被忽略并记录 warning）。
        旧调用只传 image_path 时行为与 4.6.0 一致（有效则 1 张，否则纯文字）。
        """
        raw = []
        if image_path:
            raw.append(image_path)
        if image_paths is not None:
            if isinstance(image_paths, (str, os.PathLike)):
                raw.append(image_paths)
            else:
                try:
                    raw.extend(list(image_paths))
                except (TypeError, ValueError):
                    raw.append(image_paths)
        valid = []
        seen = set()
        ignored = 0
        overflow = 0
        for item in raw:
            if item is None:
                continue
            try:
                text = str(item).strip()
            except Exception:
                continue
            if not text:
                continue
            if not os.path.isfile(text):
                ignored += 1
                wxlog.warning("朋友圈配图不存在或不是文件，已忽略: %s", text)
                continue
            abs_path = os.path.abspath(text)
            key = os.path.normcase(abs_path)
            if key in seen:
                continue
            if len(valid) >= 9:
                overflow += 1
                continue
            seen.add(key)
            valid.append(abs_path)
        if overflow:
            wxlog.warning("朋友圈最多支持 9 张图片，已截断 %d 张多余图片", overflow)
        return valid

    @staticmethod
    def _moment_format_dialog_paths(image_paths):
        """Windows 文件选择框文件名栏的多路径格式：每个路径带双引号、空格分隔。"""
        return " ".join('"' + os.path.abspath(str(path)) + '"' for path in image_paths)

    def _moment_cleanup_file_dialog(self):
        """尽力关闭残留的文件选择对话框；失败忽略。"""
        try:
            import ctypes
            import pyautogui
            dlg = self._moment_find_file_dialog()
            if not dlg:
                return False
            try:
                ctypes.windll.user32.SetForegroundWindow(dlg)
            except Exception:
                pass
            time.sleep(0.25)
            pyautogui.press("esc")
            time.sleep(0.35)
            return True
        except Exception as exc:
            wxlog.debug("关闭朋友圈文件选择框失败（忽略）: %s", exc)
            return False

    def _moment_paste_paths_into_dialog(self, dlg, image_paths):
        """把带引号的多路径写入 Windows 文件选择框并回车；失败返回 False。"""
        try:
            import ctypes
            import pyautogui
            import pyperclip
            ctypes.windll.user32.SetForegroundWindow(dlg)
            time.sleep(0.35)
            pyautogui.hotkey("alt", "n")
            time.sleep(0.25)
            try:
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.08)
            except Exception:
                pass
            pyperclip.copy(self._moment_format_dialog_paths(image_paths))
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.35)
            pyautogui.press("enter")
            return True
        except Exception as exc:
            wxlog.warning("朋友圈配图：输入文件路径失败: %s", exc)
            return False

    def _moment_editor_image_count(self, edh):
        """读取编辑窗里已加载的图片格数量；读取失败返回 -1。"""
        try:
            import uiautomation as auto
            root = auto.ControlFromHandle(edh)
            if root is None:
                return -1
        except Exception:
            return -1
        count = 0
        visited = 0
        stack = [root]
        while stack and visited < 1200:
            ctrl = stack.pop()
            visited += 1
            try:
                if (ctrl.ControlTypeName == "ListItemControl"
                        and (ctrl.ClassName or "") == "mmui::PublishImageGridCell"):
                    count += 1
                children = ctrl.GetChildren() or []
            except Exception:
                children = []
            for child in children:
                stack.append(child)
        return count

    def _moment_wait_editor_images(self, edh, expected, timeout=12.0):
        deadline = time.time() + timeout
        last = -1
        while time.time() < deadline:
            last = self._moment_editor_image_count(edh)
            if last >= expected:
                return last
            time.sleep(0.3)
        return last

    def _moment_add_image_in_editor(self, edh, image_path, expected_count):
        """点击编辑窗「添加图片」格，通过文件框追加一张图；等待图片格增加。"""
        # 追加前把「添加图片」格滚进可视区再点（多图/长文时它可能在折叠线以下）
        cell, center = self._moment_scroll_into_view(edh, "ListItemControl", "添加图片", timeout=4.0)
        if center is None:
            wxlog.warning("朋友圈多图：未找到可见的「添加图片」按钮")
            return False
        try:
            import pyautogui
            pyautogui.click(center[0], center[1])
        except Exception as exc:
            wxlog.warning("朋友圈多图：点击「添加图片」失败: %s", exc)
            return False
        dlg = None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            dlg = self._moment_find_file_dialog()
            if dlg:
                break
            time.sleep(0.25)
        if not dlg:
            wxlog.warning("朋友圈多图：追加图片时未出现文件选择框")
            return False
        if not self._moment_paste_paths_into_dialog(dlg, [image_path]):
            self._moment_cleanup_file_dialog()
            return False
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if not self._moment_find_file_dialog():
                break
            time.sleep(0.25)
        if self._moment_find_file_dialog():
            wxlog.warning("朋友圈多图：追加图片的文件选择框未关闭")
            self._moment_cleanup_file_dialog()
            return False
        count = self._moment_wait_editor_images(edh, expected_count + 1, timeout=12.0)
        if count < 0:
            # UIA 无法读取数量时，用短暂等待作为降级（无法精确统计）
            time.sleep(1.5)
            return True
        return count >= expected_count + 1

    def _moment_add_images_sequence(self, edh, image_paths, start_count):
        """从 start_count 开始逐张追加剩余图片，返回最终图片数。"""
        count = start_count
        if count < 0:
            return count
        for index, path in enumerate(image_paths):
            if index < count:
                continue
            if count >= 9:
                break
            if not self._moment_add_image_in_editor(edh, path, count):
                wxlog.warning("朋友圈多图：追加第 %d 张图片失败，保留已加载的 %d 张", index + 1, count)
                break
            new_count = self._moment_editor_image_count(edh)
            if new_count >= 0:
                count = new_count
            else:
                count += 1
        return count

    def _moment_editor_after_multi_paste(self, image_paths):
        """多路径粘贴后等待编辑窗出现，并按实际图片格数决定后续。"""
        deadline = time.time() + 12.0
        edh = ed = None
        while time.time() < deadline:
            edh, ed = self._moment_find_editor()
            if ed is not None:
                break
            time.sleep(0.25)
        if ed is None:
            return None, None, 0
        time.sleep(0.8)  # 给多张缩略图一点加载时间
        count = self._moment_wait_editor_images(edh, 1, timeout=8.0)
        if count < 0:
            # 无法读取时按“全部成功”处理，保持旧行为（不拖慢正常路径）
            return edh, ed, len(image_paths)
        if count < len(image_paths):
            # 文件名栏长度限制/系统只接受了部分路径：用「添加图片」逐张补足
            wxlog.info("朋友圈多图：多路径粘贴仅加载 %d/%d 张，改用逐张追加", count, len(image_paths))
            count = self._moment_add_images_sequence(edh, image_paths, count)
        return edh, ed, count

    def _moment_select_images(self, image_paths):
        """短按发表 → 文件对话框粘贴多路径 → 打开；返回 (edh, ed, used_count)。

        Windows 文件对话框支持 ``"C:\\a.png" "C:\\b.png"`` 形式的多选，但文件名栏
        对路径总长度有限制（实测 3 个长路径会只加载前 2 个）。因此粘贴后会读取编辑
        窗里的 ``mmui::PublishImageGridCell`` 数量；不足时用「添加图片」逐张补足。
        多路径粘贴完全失败时会再尝试单张选图进入编辑窗并逐张追加；仍失败则清理
        文件框/草稿并返回 (None, None, 0)，由调用方回退纯文字。
        """
        paths = [str(path) for path in (image_paths or []) if str(path or "").strip()]
        if not paths:
            return None, None, 0
        if len(paths) == 1:
            edh, ed = self._moment_select_image(paths[0])
            return edh, ed, (1 if ed is not None else 0)

        # 1) 先尝试多路径一次选中
        used_count = 0
        edh = ed = None
        if self._moment_click_main_publish(long_press=False):
            dlg = None
            deadline = time.time() + 8.0
            while time.time() < deadline:
                dlg = self._moment_find_file_dialog()
                if dlg:
                    break
                time.sleep(0.25)
            if dlg and self._moment_paste_paths_into_dialog(dlg, paths):
                deadline = time.time() + 10.0
                while time.time() < deadline:
                    if not self._moment_find_file_dialog():
                        break
                    time.sleep(0.25)
                if not self._moment_find_file_dialog():
                    edh, ed, used_count = self._moment_editor_after_multi_paste(paths)
                else:
                    wxlog.warning("朋友圈多图：多路径粘贴后文件选择框未关闭，清理后改单张逐次添加")
                    self._moment_cleanup_file_dialog()
            else:
                self._moment_cleanup_file_dialog()
        else:
            wxlog.warning("朋友圈多图：未能点击「发表」按钮")
            self._moment_cleanup_file_dialog()

        if ed is not None and used_count >= len(paths):
            return edh, ed, used_count

        # 2) 多路径完全失败 / 未进入编辑窗：清理半成品，用单张选图进入编辑窗再逐张追加
        if ed is None:
            wxlog.warning("朋友圈多图：多路径选择未打开编辑窗，尝试单张进入后逐张添加")
            self._moment_cleanup_file_dialog()
            stray_h, stray_ed = self._moment_find_editor()
            if stray_ed is not None:
                self._moment_discard_editor(stray_h)
            edh, ed = self._moment_select_image(paths[0])
            if ed is None:
                self._moment_cleanup_file_dialog()
                return None, None, 0
            time.sleep(0.8)
            count = self._moment_editor_image_count(edh)
            if count < 0:
                count = 1
            count = self._moment_add_images_sequence(edh, paths, count)
            return edh, ed, count

        # 3) 编辑窗已打开，但多路径只加载了部分图片：逐张补足
        if used_count < len(paths):
            used_count = self._moment_add_images_sequence(edh, paths, used_count)
        return edh, ed, used_count

    def _moment_paste_text(self, edh, text):
        """点击编辑框粘贴文本并回读校验；返回 (ok, message)。"""
        import pyautogui
        import pyperclip
        want = str(text or "")
        last = ""
        for attempt in range(3):
            root, e = self._moment_control(edh, "EditControl", None, timeout=2.0)
            if e is None:
                last = "未找到朋友圈输入框"
                time.sleep(0.4)
                continue
            try:
                rc = e.BoundingRectangle
                pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                time.sleep(0.2)
                pyperclip.copy(want)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.45)
                val = self._moment_read_value(e)
                if val is None:
                    last = "输入框不支持回读"
                    # 再点一次并粘贴，避免焦点没进框
                    pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                    pyperclip.copy(want)
                    pyautogui.hotkey("ctrl", "v")
                    time.sleep(0.45)
                    val = self._moment_read_value(e)
                if val is not None and want.strip() and want.strip() in str(val):
                    return True, ""
                last = f"回读不一致（读到 {str(val)[:30]!r}）"
            except Exception as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(0.35)
        return False, last or "粘贴失败"

    def _moment_privacy_label(self, edh):
        """读取编辑窗当前可见范围：返回 '私密'/'公开'/''。"""
        root, c = self._moment_control(edh, "TextControl", "私密", timeout=0.8, exists_wait=0.2)
        if c is not None:
            return "私密"
        root, c = self._moment_control(edh, "TextControl", "公开", timeout=0.8, exists_wait=0.2)
        if c is not None:
            return "公开"
        # OCR 兜底：编辑窗里通常只有一处可见范围文字
        texts = " ".join(t for t, *_ in self._moment_ocr_window(edh))
        if "仅自己可见" in texts or "私密" in texts:
            return "私密"
        if "公开" in texts:
            return "公开"
        return ""

    def _moment_editor_viewport(self, edh):
        """返回编辑窗滚动内容区的屏幕矩形 (l, t, r, b)。

        微信 4.2.x 的朋友圈编辑窗是自绘控件：正文/图片/「提醒谁看」「谁可以看」
        都在 qt_scrollarea_viewport 里滚动，底部「发表/取消」固定不动。正文多行
        或多图时，UIA 里控件的 BoundingRectangle 仍是**未裁剪**的逻辑坐标：
        直接点它的中心可能落在滚动区之外（甚至正好落到固定的「发表/取消」上）。
        因此点击前必须先滚进这个可视区，并以这个矩形校验落点。
        """
        try:
            import win32gui
            wl, wt, wr, wb = win32gui.GetWindowRect(edh)
        except Exception:
            wl = wt = wr = wb = 0
        try:
            import uiautomation as auto
            root = auto.ControlFromHandle(edh)
            stack = [root]
            best = None
            visited = 0
            while stack and visited < 800:
                ctrl = stack.pop()
                visited += 1
                try:
                    if (ctrl.AutomationId or "") == "qt_scrollarea_viewport":
                        rc = ctrl.BoundingRectangle
                        cand = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                        if cand[2] > cand[0] and cand[3] > cand[1]:
                            if best is None or ((cand[2] - cand[0]) * (cand[3] - cand[1])) > (
                                (best[2] - best[0]) * (best[3] - best[1])
                            ):
                                best = cand
                    for child in (ctrl.GetChildren() or []):
                        stack.append(child)
                except Exception:
                    continue
            if best is not None:
                return best
        except Exception as exc:
            wxlog.debug("读取朋友圈编辑窗内容区失败（改用比例估算）: %s", exc)
        # 兜底：按 410x610 实测编辑窗边距等比例估算（左右 6.1%、上 9.3%、下 19.5%）
        w = max(1, wr - wl)
        h = max(1, wb - wt)
        return (
            wl + int(round(w * 0.061)),
            wt + int(round(h * 0.093)),
            wr - int(round(w * 0.061)),
            wb - int(round(h * 0.195)),
        )

    @staticmethod
    def _moment_center_in_viewport(rect, viewport, margin=6):
        """控件中心点落在可视内容区（留 margin 边距）内则返回 (cx, cy)，否则 None。"""
        try:
            if hasattr(rect, "left"):
                l, t, r, b = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
            else:
                l, t, r, b = (int(v) for v in rect)
            vl, vt, vr, vb = (int(v) for v in viewport)
            cx = (l + r) // 2
            cy = (t + b) // 2
        except Exception:
            return None
        if vl + margin <= cx <= vr - margin and vt + margin <= cy <= vb - margin:
            return cx, cy
        return None

    def _moment_wheel_editor(self, edh, notches, viewport=None):
        """在编辑窗内容区滚动滚轮（notches>0 向上，<0 向下，一格约 10px）。

        实测 pyautogui.scroll 在 Qt 自绘编辑窗里几乎不动（6 格仅 5px）；
        逐格 win32api.mouse_event(MOUSEEVENTF_WHEEL) 6 格稳定滚 60px。
        """
        try:
            import win32api
            import win32con
            vp = viewport or self._moment_editor_viewport(edh)
            win32api.SetCursorPos(((vp[0] + vp[2]) // 2, (vp[1] + vp[3]) // 2))
            time.sleep(0.05)
            delta = 120 if notches > 0 else -120
            for _ in range(abs(int(notches))):
                win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
                time.sleep(0.05)
            time.sleep(0.25)
            return True
        except Exception as exc:
            wxlog.debug("滚动朋友圈编辑窗失败（忽略）: %s", exc)
            return False

    def _moment_scroll_editor_down(self, edh, clicks=-6):
        """向下滚朋友圈编辑窗（保留旧接口：内部走逐格滚轮）。"""
        return self._moment_wheel_editor(edh, clicks)

    def _moment_scroll_into_view(self, edh, kind, name, viewport=None, timeout=1.5, max_notches=30):
        """找到控件并滚动编辑窗，直到它的中心进入可视内容区。

        返回 (ctrl, (cx, cy))；控件不存在或滚到头仍不可见时返回 (None, None)。
        每次最多滚 2 格（约 20px），滚动后重新读取 UIA 控件（节点可能重建）。
        """
        vp = viewport or self._moment_editor_viewport(edh)
        root, ctrl = self._moment_control(edh, kind, name, timeout=timeout)
        if ctrl is None:
            return None, None
        scrolled = 0
        last_rect = None
        stagnant = 0
        while ctrl is not None:
            try:
                rc = ctrl.BoundingRectangle
                rect = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
            except Exception:
                return None, None
            center = self._moment_center_in_viewport(rect, vp)
            if center is not None:
                return ctrl, center
            cy = (rect[1] + rect[3]) // 2
            down = cy > vp[3]
            up = cy < vp[1]
            if not (down or up):
                # 中心在可视区但落在边距带内：行高大于可视区时按可视范围夹一下落点
                cx = (rect[0] + rect[2]) // 2
                cy_in = min(max(cy, vp[1] + 8), vp[3] - 8)
                if vp[0] + 8 <= cx <= vp[2] - 8 and vp[1] + 8 <= cy_in <= vp[3] - 8:
                    return ctrl, (cx, cy_in)
                return None, None
            if rect == last_rect:
                stagnant += 1
                if stagnant >= 2:
                    break  # 滚不动了（已到顶部/底部）
            else:
                stagnant = 0
            last_rect = rect
            if scrolled >= max_notches:
                break
            step = -2 if down else 2
            if not self._moment_wheel_editor(edh, step, vp):
                break
            scrolled += abs(step)
            time.sleep(0.2)
            root, ctrl = self._moment_control(edh, kind, name, timeout=1.0)
        return None, None

    def _moment_wait_privacy_layer(self, timeout=2.5):
        """等待可见范围弹层出现；返回 (hwnd, root) 或 (None, None)。"""
        deadline = time.time() + max(0.2, timeout)
        while True:
            ph, pd = self._moment_find_privacy()
            if pd is not None or time.time() >= deadline:
                return ph, pd
            time.sleep(0.2)

    def _moment_set_privacy(self, edh, ui_label):
        """设置可见范围；ui_label 为 '公开' 或 '私密'。返回 (ok, message)。

        先滚动把「谁可以看」带进可视内容区再点它的中心；UIA 找不到时用 OCR 只点
        截图里看得见的「谁可以看」文字。绝不再用盲坐标补点（折叠区外可能正好是
        「发表/取消」按钮，误点会直接把没设好隐私的动态发出去）。
        """
        import pyautogui
        import win32gui
        vp = self._moment_editor_viewport(edh)
        btn, center = self._moment_scroll_into_view(
            edh, "ButtonControl", "谁可以看", viewport=vp, timeout=1.5
        )
        clicked = False
        if center is not None:
            try:
                pyautogui.click(center[0], center[1])
                clicked = True
            except Exception:
                clicked = False
        if not clicked:
            # OCR 兜底：截图只包含可视内容，不会点到折叠区外的按钮
            clicked = self._moment_click_ocr(edh, ("谁可以看",))
            if clicked:
                wxlog.info("朋友圈可见范围：UIA 未命中，按 OCR 可见文字点击「谁可以看」")
        ph, pd = self._moment_wait_privacy_layer(2.5)
        if pd is None:
            # 第一次点击可能只把编辑窗激活/聚焦：重新定位后再点一次
            wxlog.info("未发现可见范围弹层，重新定位「谁可以看」后再点一次")
            vp = self._moment_editor_viewport(edh)
            btn, center = self._moment_scroll_into_view(
                edh, "ButtonControl", "谁可以看", viewport=vp, timeout=1.2
            )
            if center is not None:
                try:
                    pyautogui.click(center[0], center[1])
                except Exception:
                    pass
            else:
                self._moment_click_ocr(edh, ("谁可以看",))
            ph, pd = self._moment_wait_privacy_layer(2.5)
        if pd is None:
            return False, "没有找到可见范围弹层"
        # 选择单选项（UIA 优先，OCR 兜底）
        chosen = False
        root, radio = self._moment_control(ph, "RadioButtonControl", ui_label, timeout=1.5)
        if radio is not None:
            try:
                rc = radio.BoundingRectangle
                pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                chosen = True
            except Exception:
                chosen = False
        if not chosen:
            chosen = self._moment_click_ocr(ph, (ui_label,))
        if not chosen:
            return False, f"没有点中「{ui_label}」"
        time.sleep(0.4)
        # 点确定（UIA 优先，相对坐标/OCR 兜底）
        root, okbtn = self._moment_control(ph, "ButtonControl", "确定", timeout=1.5)
        if okbtn is not None:
            try:
                rc = okbtn.BoundingRectangle
                pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
            except Exception:
                self._moment_click_in_window(ph, 0.35, 0.86)
        else:
            self._moment_click_in_window(ph, 0.35, 0.86)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not win32gui.IsWindow(ph):
                break
            time.sleep(0.2)
        time.sleep(0.4)
        label = self._moment_privacy_label(edh)
        if label != ui_label:
            return False, f"可见范围未确认（当前 {label or '未知'}，期望 {ui_label}）"
        return True, ""

    def _moment_discard_editor(self, edh):
        """取消并丢弃本次自动打开的草稿（会点「不保留」）。"""
        try:
            import win32gui
            if not win32gui.IsWindow(edh):
                return True
        except Exception:
            return True
        try:
            # 若隐私弹层还开着，先取消
            ph, _pd = self._moment_find_privacy()
            if ph:
                import pyautogui
                pyautogui.press("esc")
                time.sleep(0.5)
            root, cancel = self._moment_control(edh, "ButtonControl", "取消", timeout=1.2)
            if cancel is not None:
                try:
                    rc = cancel.BoundingRectangle
                    import pyautogui
                    pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                except Exception:
                    self._moment_click_in_window(edh, 0.655, 0.86)
            else:
                self._moment_click_in_window(edh, 0.655, 0.86)
            ch, cd = self._moment_find_confirm("不保留")
            deadline = time.time() + 3.0
            while time.time() < deadline:
                if ch or cd:
                    break
                time.sleep(0.2)
                ch, cd = self._moment_find_confirm("不保留")
            if ch and cd is not None:
                root, b = self._moment_control(ch, "ButtonControl", "不保留", timeout=1.2)
                if b is not None:
                    try:
                        rc = b.BoundingRectangle
                        import pyautogui
                        pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                    except Exception:
                        pass
            deadline = time.time() + 3.0
            while time.time() < deadline:
                if not win32gui.IsWindow(edh):
                    return True
                time.sleep(0.2)
        except Exception as exc:
            wxlog.debug("丢弃朋友圈草稿失败: %s", exc)
        return False

    def _moment_wait_editor_gone(self, edh, timeout=10.0):
        import win32gui
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not win32gui.IsWindow(edh):
                return True
            time.sleep(0.25)
        return False

    def _moment_post_db_confirmed(self, text, username, since_ts, timeout=6.0):
        want = str(text or "").strip()
        if not want:
            return False
        deadline = time.time() + max(0.0, timeout)
        while True:
            try:
                feeds = self._moment_db().get_moments(
                    limit=20, username=username or self._db.wxid,
                    since=int(since_ts) - 3,
                ) or []
                for f in feeds:
                    if str(f.get("text") or "").strip() == want:
                        return True
            except Exception as exc:
                wxlog.debug("朋友圈发布后回读数据库失败: %s", exc)
            if time.time() >= deadline:
                return False
            time.sleep(0.7)

    def PublishMoment(self, text, image_path=None, privacy="公开", dry_run=False, image_paths=None):
        """发布一条微信朋友圈（4.8.0，支持 1..9 张图九宫格）。

        实现：把微信置前 → 进入朋友圈 → 短按「发表」选图（多图时在文件选择框
        文件名栏粘贴 ``"路径1" "路径2"``）/长按「发表」打开纯文字编辑窗 → 粘贴正文
        回读 → 设置可见范围 → 点击「发表」→ 等编辑窗关闭。
        仅支持微信最新版后端（wechatauto）；失败时返回 data['retryable']：
        False 表示已经点过「发表」/结果不确定，调用方不得重试以免重复发帖。

        Args:
            text: 朋友圈正文（1..1500 字；超长截断）
            image_path: 可选单张本地图片路径（4.6.0 兼容参数）
            privacy: '公开' / '仅自己可见'（也接受 '私密'/'public'/'private'）
            dry_run: True 时只编辑并校验后丢弃草稿，不点击发表（测试用）
            image_paths: 可选多图列表（1..9 张，list/tuple/路径字符串）；与
                image_path 同时给出时合并去重；不存在/非文件被忽略；超过 9 张截断。
                全部无效/多图选择失败时回退纯文字（与旧配图失败逻辑一致）。

        data 新增：``images``（实际请求的有效路径列表）、``image_count``（请求数量）、
        ``images_used``（实际随编辑器加载的张数）；``image_used`` 仍为 bool 兼容。
        """
        import win32gui
        clean = str(text or "").strip()
        if not clean:
            return WxResponse.failure("朋友圈正文为空", data={"retryable": True})
        if len(clean) > 1500:
            clean = clean[:1500].rstrip()
        p = str(privacy or "公开").strip().lower()
        private = p in ("仅自己可见", "私密", "private", "私密动态", "self")
        ui_label = "私密" if private else "公开"
        display_label = "仅自己可见" if private else "公开"
        images = self._moment_normalize_images(image_path, image_paths)
        image = images[0] if images else ""
        data = {"content": clean, "privacy": display_label, "image_path": image,
                "images": list(images), "image_count": len(images), "images_used": 0,
                "image_used": False, "dry_run": bool(dry_run), "retryable": True}
        followed = False
        final_clicked = False
        edh = None
        used_count = 0
        try:
            with LockManager.acquire():
                # 已有正在编辑的朋友圈窗口：绝不覆盖/丢弃用户自己的草稿
                existing_edh, existing_ed = self._moment_find_editor()
                if existing_ed is not None:
                    return WxResponse.failure(
                        "检测到已有朋友圈编辑窗口，已跳过自动发布（不会动你的草稿）",
                        data={"retryable": True, **data})
                if self._moment_find_file_dialog():
                    return WxResponse.failure(
                        "当前有文件选择窗口，已跳过自动发布", data={"retryable": True, **data})
                self._moment_bring_front()
                followed = True
                try:
                    switched = bool(self.SwitchToMoments())
                except Exception as exc:
                    wxlog.warning("进入朋友圈失败: %s", exc)
                    switched = False
                if not switched:
                    return WxResponse.failure("无法打开朋友圈页面，请确认微信已登录", data={"retryable": True, **data})
                time.sleep(0.8)
                # 再次确认没有草稿（防止切换期间用户打开）
                existing_edh, existing_ed = self._moment_find_editor()
                if existing_ed is not None:
                    return WxResponse.failure(
                        "检测到已有朋友圈编辑窗口，已跳过自动发布（不会动你的草稿）",
                        data={"retryable": True, **data})
                import time as _time
                before_ts = _time.time()
                used_count = 0
                images_selected = False
                if images:
                    # 仅先选前 3 张：3 张以内「谁可以看」仍在可视区，方便先设隐私；
                    # 超过 3 张的剩余图片在设置可见范围后逐张追加（多图文件名栏有长度限制）。
                    edh, ed, used_count = self._moment_select_images(images[:3])
                    if ed is not None:
                        images_selected = True
                        data["images_used"] = int(used_count)
                        data["image_used"] = bool(used_count)
                    else:
                        wxlog.warning(
                            "朋友圈配图添加失败（请求 %d 张），尝试改发纯文字", len(images)
                        )
                        # 若半途出现编辑窗但配图未成功，先丢弃再走纯文字
                        stray_h, stray_ed = self._moment_find_editor()
                        if stray_ed is not None:
                            self._moment_discard_editor(stray_h)
                        # 清掉可能残留的选择文件框
                        self._moment_cleanup_file_dialog()
                        edh, ed = self._moment_open_text_editor()
                        used_count = 0
                else:
                    edh, ed = self._moment_open_text_editor()
                    used_count = 0
                data["images_used"] = int(used_count)
                data["image_used"] = bool(used_count)
                if ed is None:
                    return WxResponse.failure(
                        "未能打开朋友圈编辑窗口" + ("（配图/选图失败）" if images else ""),
                        data={"retryable": True, **data})
                # 粘贴正文
                ok, reason = self._moment_paste_text(edh, clean)
                if not ok:
                    self._moment_discard_editor(edh)
                    return WxResponse.failure(f"朋友圈正文写入失败：{reason}", data={"retryable": True, **data})
                # 设置可见范围（正文多行/多图时「谁可以看」会被滚出可视区，
                # _moment_set_privacy 内部会自动滚动到可视区内再点）
                ok, reason = self._moment_set_privacy(edh, ui_label)
                if not ok:
                    self._moment_discard_editor(edh)
                    return WxResponse.failure(f"朋友圈可见范围设置失败：{reason}", data={"retryable": True, **data})
                # 9 宫格：隐私设置完成后，逐张追加第 4..9 张（多路径文件名栏有长度限制）
                if images_selected and len(images) > used_count:
                    used_count = self._moment_add_images_sequence(edh, images, used_count)
                    data["images_used"] = int(used_count)
                    data["image_used"] = bool(used_count)
                    if used_count < len(images):
                        wxlog.warning(
                            "朋友圈多图：最终只加载 %d/%d 张（其余追加失败），继续使用已加载图片",
                            used_count, len(images),
                        )
                    else:
                        wxlog.info("朋友圈多图：已加载全部 %d 张图片", used_count)
                # 再读一遍正文，确保还在
                try:
                    _r, e = self._moment_control(edh, "EditControl", None, timeout=1.2)
                    val = self._moment_read_value(e) if e is not None else None
                    if val is not None and clean not in str(val):
                        self._moment_discard_editor(edh)
                        return WxResponse.failure("朋友圈正文校验失败（编辑框内容不一致）", data={"retryable": True, **data})
                except Exception:
                    pass
                if dry_run:
                    discarded = self._moment_discard_editor(edh)
                    data.update({
                        "dry_run": True,
                        "discarded": discarded,
                        "images_used": int(used_count),
                        "image_used": bool(used_count),
                        "retryable": True,
                    })
                    return WxResponse.success("朋友圈编辑校验通过（dry run，未发布）", data=data)
                # 点击发表：只点一次
                root, pub = self._moment_control(edh, "ButtonControl", "发表", timeout=1.5)
                clicked = False
                if pub is not None:
                    try:
                        rc = pub.BoundingRectangle
                        import pyautogui
                        pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                        clicked = True
                    except Exception:
                        clicked = False
                if not clicked:
                    clicked = self._moment_click_in_window(edh, 0.35, 0.86)
                if not clicked:
                    self._moment_discard_editor(edh)
                    return WxResponse.failure("未找到/点中朋友圈「发表」按钮", data={"retryable": True, **data})
                final_clicked = True
                gone = self._moment_wait_editor_gone(edh, timeout=10.0)
                if not gone:
                    # 发表已点击但窗口未关：结果不确定，禁止重试；清理自己的草稿避免卡住
                    try:
                        wxlog.warning("已点击发表但编辑窗口未关闭，结果不确定；清理草稿并停止重试")
                        self._moment_discard_editor(edh)
                    except Exception:
                        pass
                    data.update({
                        "retryable": False,
                        "image_used": bool(used_count),
                        "images_used": int(used_count),
                    })
                    return WxResponse.failure(
                        "已点击发表但结果未确认，为避免重复发布不再自动重试",
                        data=data)
                confirmed = False
                if not private:
                    confirmed = self._moment_post_db_confirmed(clean, None, before_ts, timeout=6.0)
                data.update({
                    "image_used": bool(used_count),
                    "images_used": int(used_count),
                    "db_confirmed": confirmed,
                    "retryable": True,
                })
                wxlog.info(
                    "朋友圈发布完成：范围=%s，配图=%d 张，正文长度=%d，数据库确认=%s",
                    display_label, int(used_count), len(clean), confirmed,
                )
                return WxResponse.success("朋友圈已发布", data=data)
        except Exception as exc:
            wxlog.warning("PublishMoment 异常: %s", exc)
            data.update({"retryable": not final_clicked})
            if final_clicked:
                data["retryable"] = False
            return WxResponse.failure(f"朋友圈发布异常：{type(exc).__name__}: {exc}", data=data)
        finally:
            try:
                if edh is not None and win32gui.IsWindow(edh) and not final_clicked:
                    self._moment_discard_editor(edh)
            except Exception:
                pass
            if followed:
                self._moment_release_foreground()

    # ------------------------------------------------------------ 自动通过好友申请（4.6.0）

    def _friend_incoming_rows(self):
        """从 general.db:FMessageTable 读取待处理的好友申请（is_sender_=0）。

        仅用于判断「有没有新申请」和日志里的昵称/验证消息；真正接受仍走界面
        （点击「新的朋友」里的「接受」），不写数据库、不伪造状态。
        """
        import sqlite3
        rows = []
        try:
            for rel, path, _ in getattr(self._db, "_db_files", []):
                if os.path.basename(path).lower() != "general.db":
                    continue
                conn = self._db._open(rel)
                try:
                    cur = conn.execute(
                        "SELECT user_name_, type_, timestamp_, content_, is_sender_, scene_ "
                        "FROM FMessageTable WHERE is_sender_=0 ORDER BY timestamp_ DESC"
                    )
                    for r in cur.fetchall():
                        rows.append({
                            "user_name": str(r[0] or ""),
                            "type": r[1],
                            "timestamp": r[2],
                            "content": str(r[3] or ""),
                            "scene": r[5],
                        })
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
                break
        except Exception as exc:
            wxlog.debug("读取好友申请记录失败: %s", exc)
        return rows

    @staticmethod
    def _friend_accept_names():
        return ("接受", "同意", "通过验证", "接受验证", "接受好友申请", "接受并添加", "通过")

    def _friend_collect_accept_buttons(self, roots):
        """在若干顶层 UIA 树里收集可见的「接受」按钮（控制名/类）。"""
        out = []
        names = set(self._friend_accept_names())
        import uiautomation as auto
        for hwnd in self._moment_windows():
            try:
                root = auto.ControlFromHandle(hwnd)
            except Exception:
                continue
            stack = [(root, 0)]
            while stack:
                c, depth = stack.pop(0)
                if depth > 16:
                    continue
                try:
                    nm = (c.Name or "").strip()
                    if c.ControlTypeName == "ButtonControl" and nm in names:
                        out.append((hwnd, c, nm))
                except Exception:
                    pass
                try:
                    for ch in c.GetChildren():
                        stack.append((ch, depth + 1))
                except Exception:
                    pass
        return out

    def _friend_click_control(self, ctrl):
        try:
            rc = ctrl.BoundingRectangle
            if rc.right <= rc.left or rc.bottom <= rc.top:
                return False
            import pyautogui
            pyautogui.click((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
            return True
        except Exception as exc:
            wxlog.debug("点击好友申请按钮失败: %s", exc)
            return False

    def _friend_open_new_friends(self):
        """切到通讯录 → 确保「新的朋友」列表展开；返回主窗口 UIA 树。"""
        import uiautomation as auto
        import pyautogui
        main_hwnd = self._gui.main_hwnd
        root = auto.ControlFromHandle(main_hwnd)
        tab = self._moment_dfs_find(root, "ButtonControl", "通讯录", max_depth=10)
        if tab is None:
            wxlog.warning("未找到「通讯录」入口")
            return None
        self._friend_click_control(tab)
        time.sleep(0.9)
        # 如果「新的朋友」下没有请求行，点一下分组标题展开
        root = auto.ControlFromHandle(main_hwnd)
        has_row = self._moment_dfs_find(root, "ListItemControl", None, class_name="mmui::ContactsCellNewFriendView", max_depth=14)
        if has_row is None:
            grp = self._moment_dfs_find(root, "ListItemControl", "新的朋友", max_depth=14)
            if grp is not None:
                self._friend_click_control(grp)
                time.sleep(0.8)
        # 悬停在请求行上：部分版本接受按钮只在悬停时出现
        try:
            root = auto.ControlFromHandle(main_hwnd)
            row = self._moment_dfs_find(root, "ListItemControl", None, class_name="mmui::ContactsCellNewFriendView", max_depth=14)
            if row is not None:
                rc = row.BoundingRectangle
                pyautogui.moveTo((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                time.sleep(0.4)
        except Exception:
            pass
        return auto.ControlFromHandle(main_hwnd)

    def AcceptFriendRequests(self, max_accept=5, dry_run=False):
        """检查并接受「新的朋友」里的好友申请（4.6.0）。

        安全约束：
          * 只点击文字为「接受/同意/通过验证」等的按钮；点之前绝不修改数据库；
          * 最多接受 max_accept 个；无新申请时完全不打开通讯录、不抢窗口；
          * 已有好友/旧记录在界面上没有接受按钮时不会做任何操作；
          * dry_run=True 只检查可接受按钮数量，不点击。

        Returns WxResponse；data:
          accepted: [{'name','message','user_name'}]（按数据库记录近似对应）
          accepted_count, remaining_buttons, pending, scanned, dry_run, retryable
        """
        import hashlib
        import uiautomation as auto
        try:
            max_accept = max(0, int(max_accept))
        except Exception:
            max_accept = 5
        data = {"accepted": [], "accepted_count": 0, "remaining_buttons": 0,
                "pending": 0, "scanned": False, "dry_run": bool(dry_run),
                "retryable": True}
        followed = False
        try:
            with LockManager.acquire():
                # 先看当前顶层窗口（收到好友申请时微信可能已弹接受提示）
                buttons = self._friend_collect_accept_buttons([])
                rows = self._friend_incoming_rows()
                data["pending"] = len(rows)
                fingerprint = hashlib.sha1(
                    repr([(r.get("user_name"), r.get("timestamp"), r.get("content")) for r in rows]).encode("utf-8")
                ).hexdigest()
                cached = getattr(self, "_friend_no_button_cache", None)
                if not buttons and not rows:
                    data["retryable"] = True
                    return WxResponse.success("没有新的好友申请", data=data)
                if not buttons and cached and cached[0] == fingerprint and time.time() - cached[1] < 600:
                    wxlog.info("好友申请界面暂无可接受按钮（10 分钟内不重复检查）")
                    return WxResponse.success("好友申请记录已处理或界面无可接受按钮", data=data)
                if not buttons:
                    self._moment_bring_front()
                    followed = True
                    self._friend_open_new_friends()
                    time.sleep(0.4)
                    buttons = self._friend_collect_accept_buttons([])
                data["scanned"] = True
                if dry_run:
                    data["remaining_buttons"] = len(buttons)
                    data["retryable"] = True
                    wxlog.info("好友申请 dry-run：待接受按钮 %d 个（未点击）", len(buttons))
                    return WxResponse.success(f"可接受好友申请 {len(buttons)} 个（dry run）", data=data)
                accepted = 0
                approved_rows = []
                for idx in range(min(max_accept, len(buttons))):
                    # 每次重新收集，确保按钮仍存在（界面已刷新）
                    buttons = self._friend_collect_accept_buttons([])
                    if not buttons:
                        break
                    hwnd, ctrl, nm = buttons[0]
                    before = len(buttons)
                    if not self._friend_click_control(ctrl):
                        wxlog.warning("好友申请按钮点击失败: %s", nm)
                        break
                    time.sleep(1.1)
                    after = self._friend_collect_accept_buttons([])
                    if len(after) < before:
                        accepted += 1
                        if idx < len(rows):
                            approved_rows.append(rows[idx])
                        wxlog.info("已接受好友申请：%s %s", rows[idx].get("user_name") if idx < len(rows) else "",
                                   (rows[idx].get("content") if idx < len(rows) else "")[:60])
                        # 若出现二次确认弹层，点一次「接受/确定」
                        for _ in range(2):
                            extra = [b for b in after
                                     if b[0] != self._gui.main_hwnd and b[2] in ("接受", "确定", "完成")]
                            if not extra:
                                break
                            eh, ec, en = extra[0]
                            if en == "接受" and len(after) >= before:
                                break
                            self._friend_click_control(ec)
                            time.sleep(0.8)
                            after = self._friend_collect_accept_buttons([])
                    else:
                        wxlog.warning("好友申请按钮点击后界面未变化（可能需弹出确认/风控），停止本次接受")
                        break
                    if accepted >= max_accept:
                        break
                remaining = self._friend_collect_accept_buttons([])
                data["accepted_count"] = accepted
                data["accepted"] = [
                    {"user_name": r.get("user_name"), "name": r.get("user_name"),
                     "message": r.get("content")} for r in approved_rows
                ]
                data["remaining_buttons"] = len(remaining)
                data["retryable"] = True
                if remaining:
                    # 还有可接受的按钮（可能是本次达到上限/新申请），不写无按钮缓存
                    wxlog.info("好友申请：本次接受 %d 个，界面仍有 %d 个待接受按钮", accepted, len(remaining))
                else:
                    self._friend_no_button_cache = (fingerprint, time.time())
                if accepted:
                    return WxResponse.success(f"已接受 {accepted} 个好友申请", data=data)
                if rows:
                    self._friend_no_button_cache = (fingerprint, time.time())
                return WxResponse.failure("未找到可接受的好友申请按钮", data=data)
        except Exception as exc:
            wxlog.warning("AcceptFriendRequests 异常: %s", exc)
            data["retryable"] = True
            return WxResponse.failure(f"自动通过好友申请失败：{type(exc).__name__}: {exc}", data=data)
        finally:
            if followed:
                try:
                    self._moment_release_foreground()
                except Exception:
                    pass

    # ------------------------------------------------------------ 通话/撤回

    def VoiceCall(self, user_id=None, **kwargs):
        """发起语音通话（委托 wechatauto 的 Chat.VoiceCall）。

        需 UIA 驱动可用（热激活后生效）；失败时返回 False 由调用方降级。
        """
        try:
            chat = _BaseChat(user_id, self._gui, self._db)
            resp = chat.VoiceCall(video=bool(kwargs.get("video", False)))
            return bool(resp and resp.get("status") in ("成功",))
        except Exception as e:
            wxlog.warning("VoiceCall 失败 (%s): %s", user_id, e)
            return False
