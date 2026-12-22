"""内话（地对地电话）的测试。

    python -m unittest test_landline -v

不连服务器：两台 VoiceClient 各接一个替身 Mumble，替身把私聊文字转交给对方，
这样整条 call → answer → PTT → hangup 能在一个进程里走完。
"""

import sys
import threading
import types
import unittest
from unittest import mock

import numpy as np

for _name in ("opuslib", "opuslib.api", "opuslib.api.decoder",
              "opuslib.api.encoder", "opuslib.api.info", "opuslib.exceptions"):
    sys.modules.setdefault(_name, mock.MagicMock())

import landline
import voice
from pymumble_py3.constants import PYMUMBLE_MSG_TYPES_TEXTMESSAGE, PYMUMBLE_MSG_TYPES_VOICETARGET
from pymumble_py3 import mumble_pb2
from voice import VoiceClient


class CodecTest(unittest.TestCase):
    def test_round_trip(self):
        text = landline.encode("call", "abc-1", "hot", "zsss_app")
        self.assertTrue(text.startswith(landline.PREFIX))
        self.assertEqual(landline.decode(text),
                         {"op": "call", "id": "abc-1", "kind": "hot", "callsign": "ZSSS_APP"})

    def test_html_escaped_quotes_still_decode(self):
        """Murmur 关掉 allowhtml 时会把引号转义。"""
        text = landline.encode("hangup", "x1").replace('"', "&quot;")
        self.assertEqual(landline.decode(text)["op"], "hangup")

    def test_ordinary_chat_is_not_a_signal(self):
        for text in ("hello", "CANLINE/1 not json", "CANLINE/1 []", None, 5,
                     'CANLINE/1 {"op":"dial","id":"a"}',
                     'CANLINE/1 {"op":"call","id":"../../x"}',
                     'CANLINE/1 {"op":"call","id":"a","kind":"loud"}'):
            self.assertIsNone(landline.decode(text), text)

    def test_bad_callsign_is_dropped_not_fatal(self):
        body = landline.decode('CANLINE/1 {"op":"call","id":"a","callsign":"<b>x</b>"}')
        self.assertEqual(body["callsign"], "")

    def test_encode_rejects_bad_arguments(self):
        with self.assertRaises(ValueError):
            landline.encode("dial", "a")
        with self.assertRaises(ValueError):
            landline.encode("call", "has space")
        with self.assertRaises(ValueError):
            landline.encode("call", "a", kind="loud")


class LineTableTest(unittest.TestCase):
    def test_session_must_match_to_open_or_remove(self):
        table = landline.LineTable()
        table.add(landline.Line("a", "1001", 5, "cold", "", "calling"))
        self.assertIsNone(table.open("a", session=6), "别人不能替对方接听")
        self.assertIsNone(table.remove("a", session=6), "别人不能替对方挂断")
        self.assertEqual(table.open_sessions(), [])
        table.open("a", session=5)
        self.assertEqual(table.open_sessions(), [5])
        self.assertTrue(table.is_open_session(5))

    def test_duplicate_id_is_ignored(self):
        table = landline.LineTable()
        self.assertTrue(table.add(landline.Line("a", "1", 5, "cold", "", "ringing")))
        self.assertFalse(table.add(landline.Line("a", "1", 5, "cold", "", "ringing")))

    def test_remove_session_drops_all_lines_of_that_peer(self):
        table = landline.LineTable()
        table.add(landline.Line("a", "1", 5, "cold", "", "open"))
        table.add(landline.Line("b", "1", 5, "hot", "", "ringing"))
        table.add(landline.Line("c", "2", 7, "cold", "", "open"))
        self.assertEqual({l.id for l in table.remove_session(5)}, {"a", "b"})
        self.assertEqual(table.open_sessions(), [7])


# ---------- 两台客户端互打 ----------

class FakeUsers(dict):
    def __init__(self, myself_session):
        super().__init__()
        self.myself_session = myself_session

    @property
    def myself(self):
        return self.get(self.myself_session)


class FakeSoundOutput:
    def __init__(self):
        self.target = 0
        self.sent = []

    def add_sound(self, pcm):
        self.sent.append((self.target, len(pcm)))

    def get_buffer_size(self):
        return 0


class FakeServer:
    """记下每个会话的替身 Mumble，私聊文字按 session 投递给对方。"""

    def __init__(self):
        self.clients = {}     # session -> VoiceClient
        self.names = {}       # session -> 用户名（CID）

    def join(self, session, cid, client):
        self.clients[session] = client
        self.names[session] = cid
        mumble = FakeMumble(self, session)
        client.mumble = mumble
        client.connected = True
        client.running = True
        for other_session, other in self.clients.items():
            for s, name in self.names.items():
                other.mumble.users[s] = {"session": s, "name": name, "channel_id": 0}
        return mumble

    def deliver(self, actor, message):
        for session in message.session:
            client = self.clients.get(session)
            if client:
                client._on_text_message(types.SimpleNamespace(
                    actor=actor, message=message.message, session=list(message.session),
                    channel_id=[], tree_id=[]))


class FakeMumble:
    def __init__(self, server, session):
        self.server = server
        self.session = session
        self.users = FakeUsers(session)
        self.sound_output = FakeSoundOutput()
        self.messages = []

    def send_message(self, type, message):
        self.messages.append((type, message))
        if type == PYMUMBLE_MSG_TYPES_TEXTMESSAGE:
            self.server.deliver(self.session, message)

    def is_alive(self):
        return True

    def line_targets(self):
        """最近一次编的内话 VoiceTarget 里有哪些会话。"""
        for type, message in reversed(self.messages):
            if type == PYMUMBLE_MSG_TYPES_VOICETARGET and message.id == voice.LINE_TARGET_ID:
                return sorted(s for entry in message.targets for s in entry.session)
        return None


def make_pair():
    server = FakeServer()
    events = {"1001": [], "1002": []}
    a = VoiceClient("host", "1001", "pw", on_line=lambda **e: events["1001"].append(e))
    b = VoiceClient("host", "1002", "pw", on_line=lambda **e: events["1002"].append(e))
    server.join(11, "1001", a)
    server.join(22, "1002", b)
    return server, a, b, events


class IntercomFlowTest(unittest.TestCase):
    def test_call_answer_hangup(self):
        server, a, b, events = make_pair()
        self.assertTrue(a.line("call", "L1", cid="1002", kind="cold", callsign="ZSSS_APP"))
        self.assertEqual(events["1002"], [{"op": "call", "id": "L1", "cid": "1001", "kind": "cold",
                                           "callsign": "ZSSS_APP", "reason": None}])
        self.assertEqual(a.mumble.line_targets(), None, "没接通之前不编发话目标")

        self.assertTrue(b.line("answer", "L1", callsign="ZSSS_CTR"))
        self.assertEqual(events["1001"][-1]["op"], "answer")
        self.assertEqual(events["1001"][-1]["callsign"], "ZSSS_CTR")
        self.assertEqual(a.mumble.line_targets(), [22])
        self.assertEqual(b.mumble.line_targets(), [11])

        self.assertTrue(a.line("hangup", "L1"))
        self.assertEqual(events["1002"][-1]["op"], "hangup")
        self.assertEqual(events["1002"][-1]["reason"], "remote")
        self.assertEqual(a.mumble.line_targets(), [])
        self.assertEqual(b.mumble.line_targets(), [])

    def test_call_to_someone_not_on_voice_returns_false(self):
        server, a, b, events = make_pair()
        self.assertFalse(a.line("call", "L1", cid="9999"))
        self.assertIsNone(a._lines.get("L1"))

    def test_cannot_call_yourself(self):
        server, a, b, events = make_pair()
        self.assertFalse(a.line("call", "L1", cid="1001"))

    def test_answer_from_wrong_session_is_ignored(self):
        """第三个人伪造“接听”，不能把线路接通。"""
        server, a, b, events = make_pair()
        c = VoiceClient("host", "1003", "pw")
        server.join(33, "1003", c)
        a.line("call", "L1", cid="1002")
        a._on_text_message(types.SimpleNamespace(
            actor=33, message=landline.encode("answer", "L1"), session=[11], channel_id=[], tree_id=[]))
        self.assertEqual(a._lines.get("L1").state, "calling")
        self.assertEqual(events["1001"], [])

    def test_only_private_messages_are_signals(self):
        """发到频道 / 频道树的信令不能让人响铃，收件人里没有自己的也不算。"""
        server, a, b, events = make_pair()
        for recipients in ({"channel_id": [0]}, {"tree_id": [0]}, {"session": [11]}, {},
                           {"session": [22], "channel_id": [0]}):
            message = mumble_pb2.TextMessage(actor=11, message=landline.encode("call", "L1"),
                                             **recipients)
            b._on_text_message(message)
            self.assertIsNone(b._lines.get("L1"), recipients)
        self.assertEqual(events["1002"], [])
        b._on_text_message(mumble_pb2.TextMessage(
            actor=11, session=[22], message=landline.encode("call", "L1")))
        self.assertEqual(events["1002"][-1]["op"], "call")

    def test_peer_leaving_hangs_up(self):
        server, a, b, events = make_pair()
        a.line("call", "L1", cid="1002")
        b.line("answer", "L1")
        a._on_user_removed({"session": 22}, event={"session": 22})
        self.assertEqual(events["1001"][-1]["op"], "hangup")
        self.assertEqual(events["1001"][-1]["reason"], "offline")
        self.assertEqual(a.mumble.line_targets(), [])

    def test_reconnect_closes_lines(self):
        server, a, b, events = make_pair()
        a.line("call", "L1", cid="1002")
        a._stack = None
        a._resync_after_reconnect()
        self.assertEqual(events["1001"][-1]["reason"], "reconnect")
        self.assertIsNone(a._lines.get("L1"))

    def test_unknown_op_raises(self):
        server, a, b, events = make_pair()
        with self.assertRaises(ValueError):
            a.line("dial", "L1", cid="1002")

    def test_not_connected_raises(self):
        client = VoiceClient("host", "1001", "pw")
        with self.assertRaises(ValueError):
            client.line("call", "L1", cid="1002")


class IntercomAudioTest(unittest.TestCase):
    def test_line_ptt_uses_line_target_and_radio_ptt_does_not(self):
        server, a, b, events = make_pair()
        a.line("call", "L1", cid="1002")
        b.line("answer", "L1")
        a._tx_channels = [5]
        with mock.patch.object(a, "_transmit_loop"):
            a.start_transmit("line")
            self.assertEqual(a._tx_target_id, voice.LINE_TARGET_ID)
            a.stop_transmit()
            a.start_transmit("radio")
            self.assertEqual(a._tx_target_id, voice.PTT_TARGET_ID)
            a.stop_transmit()

    def test_line_ptt_without_open_line_does_nothing(self):
        server, a, b, events = make_pair()
        with mock.patch.object(a, "_transmit_loop"):
            a.start_transmit("line")
        self.assertFalse(a.transmitting)

    def test_remote_hangup_stops_line_transmission(self):
        server, a, b, events = make_pair()
        a.line("call", "L1", cid="1002")
        b.line("answer", "L1")
        with mock.patch.object(a, "_transmit_loop"):
            a.start_transmit("line")
            self.assertTrue(a.transmitting)
            b.line("hangup", "L1")
        self.assertFalse(a.transmitting)

    def test_line_audio_is_played_not_routed_to_a_frequency(self):
        server, a, b, events = make_pair()
        a.line("call", "L1", cid="1002")
        b.line("answer", "L1")
        rx = []
        a.on_rx = lambda *args: rx.append(args)
        pcm = (np.ones(960, dtype=np.int16) * 1000).tobytes()
        with mock.patch.object(a, "_forward_cross_couple") as forward:
            a._on_sound({"session": 22, "name": "1002", "channel_id": 0},
                        types.SimpleNamespace(pcm=pcm, target=voice.AUDIO_CONTEXT_WHISPER))
        self.assertEqual(rx, [], "内话不能点亮任何频率")
        forward.assert_not_called()
        self.assertIn(("line", 22), a._rx_mix_frames)

    def test_radio_from_an_open_line_peer_still_goes_to_the_frequency(self):
        """接着线路的对方按电台 PTT：照常点亮频率、转发交叉耦合，不当内话播。"""
        pcm = (np.ones(960, dtype=np.int16) * 1000).tobytes()
        for context, mine in ((voice.AUDIO_CONTEXT_SHOUT, 5), (voice.AUDIO_CONTEXT_LISTEN, 0)):
            with self.subTest(context=context):
                server, a, b, events = make_pair()
                a.line("call", "L1", cid="1002")
                b.line("answer", "L1")
                a.mumble.users[11]["channel_id"] = mine
                a.mumble.channels = {5: {"name": voice.syncplan.channel_name(118500)}}
                a._channel_to_khz = {5: 118500}
                a._listening = {5} if context == voice.AUDIO_CONTEXT_LISTEN else set()
                rx = []
                a.on_rx = lambda *args: rx.append(args)
                with mock.patch.object(a, "_forward_cross_couple") as forward:
                    a._on_sound({"session": 22, "name": "1002", "channel_id": 0},
                                types.SimpleNamespace(pcm=pcm, target=context))
                self.assertEqual(rx, [(118500, True, "1002")])
                forward.assert_called_once()
                self.assertIn((118500, 22), a._rx_mix_frames)
                self.assertNotIn(("line", 22), a._rx_mix_frames)

    def test_line_audio_ignores_range_policy(self):
        server, a, b, events = make_pair()
        a.line("call", "L1", cid="1002")
        b.line("answer", "L1")
        a.set_range_audio_policy({"1002": False})
        pcm = (np.ones(960, dtype=np.int16) * 1000).tobytes()
        a._on_sound({"session": 22, "name": "1002", "channel_id": 0},
                    types.SimpleNamespace(pcm=pcm, target=voice.AUDIO_CONTEXT_WHISPER))
        self.assertIn(("line", 22), a._rx_mix_frames)


if __name__ == "__main__":
    unittest.main()
