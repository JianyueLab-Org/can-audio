"""内话（地对地电话）：管制员之间点对点通话，走同一条 Mumble 连接。

信令用 Mumble 私聊文字（TextMessage 发给对方的会话），话音用 VoiceTarget 的
会话目标（whisper 给对方本人）——不需要额外的服务器、端口或频道，两端都只是
在已经登录的语音连接上多做一件事。

线路的规则（热线自动接通、来电响铃、谁能打给谁）全在 C# 里，这里只负责：
把 C# 的 call / answer / hangup 变成发给对方的消息，把对方发来的消息变成事件，
以及记住哪些线路已经接通（接通的线路决定 PTT 发到哪里、收到的话音算不算内话）。

消息格式（一行文字）：

    CANLINE/1 {"op": "call", "id": "…", "kind": "cold", "callsign": "ZSSS_APP"}

- op：call / answer / hangup
- id：线路编号，由主叫生成，1–64 个字母、数字、-、_
- kind：hot（热线）/ cold（冷线），只在 call 里有意义
- callsign：发送方的席位呼号，只用于显示；对方是谁以 Mumble 用户名（CID）为准
"""

import html
import json
import re
import threading

from i18n import t

PREFIX = "CANLINE/1 "
OPS = ("call", "answer", "hangup")
KINDS = ("hot", "cold")

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CALLSIGN = re.compile(r"[A-Z0-9_]{1,16}")


def encode(op, line_id, kind="cold", callsign=""):
    """组一条发给对方的信令文字。参数不合法时抛 ValueError（命令出错，回给 C#）。"""
    if op not in OPS:
        raise ValueError(t("line.unknown_op", op=op))
    if not isinstance(line_id, str) or not _ID.fullmatch(line_id):
        raise ValueError(t("line.bad_id"))
    if kind not in KINDS:
        raise ValueError(t("line.bad_kind", kind=kind))
    callsign = (callsign or "").strip().upper()
    if callsign and not _CALLSIGN.fullmatch(callsign):
        raise ValueError(t("line.bad_callsign"))
    body = {"op": op, "id": line_id}
    if op == "call":
        body["kind"] = kind
    if callsign:
        body["callsign"] = callsign
    return PREFIX + json.dumps(body, separators=(",", ":"))


def decode(text):
    """对方发来的文字是不是内话信令；是就返回 dict（op、id、kind、callsign），否则 None。

    别的私聊（人打的字）、格式不对、字段不合法的一律当作不是——这条路是任何
    同服用户都能往里发东西的，解析不了的直接丢掉，不报错也不回话。
    Murmur 在 allowhtml 关闭时会把引号转义成 &quot;，先还原。
    """
    if not isinstance(text, str):
        return None
    text = html.unescape(text).strip()
    if not text.startswith(PREFIX):
        return None
    try:
        body = json.loads(text[len(PREFIX):])
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    op, line_id = body.get("op"), body.get("id")
    kind = body.get("kind", "cold")
    callsign = body.get("callsign", "")
    if op not in OPS or not isinstance(line_id, str) or not _ID.fullmatch(line_id):
        return None
    if kind not in KINDS or not isinstance(callsign, str):
        return None
    callsign = callsign.strip().upper()
    if callsign and not _CALLSIGN.fullmatch(callsign):
        callsign = ""
    return {"op": op, "id": line_id, "kind": kind, "callsign": callsign}


class Line:
    """一条线路。state：calling（我打出去、对方还没接）/ ringing（对方打进来、
    我还没接）/ open（接通）。"""

    __slots__ = ("id", "cid", "session", "kind", "callsign", "state")

    def __init__(self, line_id, cid, session, kind, callsign, state):
        self.id = line_id
        self.cid = cid
        self.session = session
        self.kind = kind
        self.callsign = callsign
        self.state = state


class LineTable:
    """线路表。sync 线程、pymumble 的网络线程（收到信令、有人离开）和 bridge
    的命令线程都会改它，所以每个操作都在锁里，对外只给快照。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._lines = {}

    def add(self, line):
        """加一条新线路；同一编号已经在了返回 False（重复的 call 不再响一次）。"""
        with self._lock:
            if line.id in self._lines:
                return False
            self._lines[line.id] = line
            return True

    def get(self, line_id):
        with self._lock:
            return self._lines.get(line_id)

    def open(self, line_id, session=None):
        """把线路标成接通。给了 session 时必须对得上（防止别人替对方“接听”）。"""
        with self._lock:
            line = self._lines.get(line_id)
            if line is None or (session is not None and line.session != session):
                return None
            line.state = "open"
            return line

    def remove(self, line_id, session=None):
        """挂断：拿掉线路并返回它；给了 session 时必须对得上。"""
        with self._lock:
            line = self._lines.get(line_id)
            if line is None or (session is not None and line.session != session):
                return None
            return self._lines.pop(line_id)

    def remove_session(self, session):
        """对方下线：拿掉和这个会话之间的所有线路。"""
        with self._lock:
            gone = [line for line in self._lines.values() if line.session == session]
            for line in gone:
                del self._lines[line.id]
            return gone

    def clear(self):
        with self._lock:
            gone = list(self._lines.values())
            self._lines.clear()
            return gone

    def open_sessions(self):
        """接通的线路对应的会话，按会话号排序（编 VoiceTarget 用）。"""
        with self._lock:
            return sorted({line.session for line in self._lines.values() if line.state == "open"})

    def is_open_session(self, session):
        with self._lock:
            return any(line.session == session and line.state == "open" for line in self._lines.values())
