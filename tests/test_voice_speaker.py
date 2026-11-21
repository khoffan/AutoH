"""Spoken replies (v2.2.1): Speaker with fake synth/player, and replies text. No model, no speaker."""
import os
import sys
import threading
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from voice import replies  # noqa: E402
from voice.actions import REGISTRY, Action  # noqa: E402
from voice.speaker import SAMPLE_RATE, Speaker, parse_speed, polish, respell  # noqa: E402
from voice.validate import Rejected, Resolved  # noqa: E402


class FakeSynth:
    def __init__(self, delay=0.0, fail=False):
        self.delay, self.fail = delay, fail
        self.calls = []

    def generate(self, text, speed):
        self.calls.append((text, speed))
        if self.fail:
            raise ValueError("too long")
        time.sleep(self.delay)
        return np.full(2400, 0.1, dtype=np.float32)


class FakePlayer:
    def __init__(self, fail=False):
        self.fail = fail
        self.played, self.stops = [], 0
        self.event = threading.Event()

    def play(self, audio, sample_rate):
        if self.fail:
            raise OSError("no output device")
        self.played.append((len(audio), sample_rate))
        self.last_audio = audio
        self.event.set()

    def stop(self):
        self.stops += 1


def make(enabled=True, speed=1.0, synth=None, player=None, load_error=None):
    logs = []
    synth = synth or FakeSynth()

    def factory():
        if load_error:
            raise load_error
        return synth
    speaker = Speaker(synth_factory=factory, player=player or FakePlayer(),
                      settings=lambda: (enabled, speed),
                      log=lambda message, level="WARN": logs.append((level, message)))
    speaker.warm_up().join()
    return speaker, synth, speaker._player, logs


def wait_until(condition, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


class SpeakerTest(unittest.TestCase):
    def tearDown(self):
        for speaker in getattr(self, "_speakers", []):
            speaker.shutdown()

    def track(self, result):
        self._speakers = getattr(self, "_speakers", []) + [result[0]]
        return result

    def test_speaks_when_on(self):
        speaker, synth, player, _ = self.track(make(speed=1.2))
        self.assertTrue(speaker.speak("เปิด Notepad แล้วค่ะ"))
        self.assertTrue(player.event.wait(2))
        self.assertEqual(synth.calls, [("เปิด Notepad แล้วค่ะ", 1.2)])
        self.assertEqual(player.played, [(2400, 24000)])

    def test_silent_when_off(self):
        speaker, synth, player, _ = self.track(make(enabled=False))
        self.assertFalse(speaker.speak("สวัสดี"))
        time.sleep(0.05)
        self.assertEqual(synth.calls, [])

    def test_force_ignores_setting(self):   # the "ทดลองฟัง" button
        speaker, synth, player, _ = self.track(make(enabled=False))
        self.assertTrue(speaker.speak("ทดลอง", force=True, speed=0.9))
        self.assertTrue(player.event.wait(2))
        self.assertEqual(synth.calls, [("ทดลอง", 0.9)])

    def test_silent_until_loaded(self):
        speaker = Speaker(synth_factory=FakeSynth, player=FakePlayer(),
                          settings=lambda: (True, 1.0), log=lambda *a: None)
        self.assertFalse(speaker.ready)
        self.assertFalse(speaker.speak("ยังไม่พร้อม"))

    def test_empty_text(self):
        speaker, synth, _player, _ = self.track(make())
        self.assertFalse(speaker.speak("   "))

    def test_newer_sentence_replaces_older(self):
        speaker, synth, player, _ = self.track(make(synth=FakeSynth(delay=0.2)))
        speaker.speak("หนึ่ง")
        self.assertTrue(wait_until(lambda: len(synth.calls) == 1))   # "หนึ่ง" is being generated
        speaker.speak("สอง")
        speaker.speak("สาม")
        self.assertTrue(wait_until(lambda: len(player.played) == 1))
        time.sleep(0.4)
        self.assertEqual([text for text, _ in synth.calls], ["หนึ่ง", "สาม"])   # "สอง" never made
        self.assertEqual(len(player.played), 1)                               # "หนึ่ง" never played

    def test_speak_stops_current_audio(self):
        speaker, _synth, player, _ = self.track(make())
        before = player.stops
        speaker.speak("ประโยคใหม่")
        self.assertGreater(player.stops, before)

    def test_stop_drops_pending_and_stops_player(self):
        speaker, synth, player, _ = self.track(make(synth=FakeSynth(delay=0.2)))
        speaker.speak("ยาวๆ")
        self.assertTrue(wait_until(lambda: len(synth.calls) == 1))
        stops = player.stops
        speaker.stop()                       # e.g. voice key pressed while AutoH talks
        time.sleep(0.4)
        self.assertEqual(player.played, [])
        self.assertGreater(player.stops, stops)
        speaker.stop()                       # twice / when silent: fine

    def test_turning_off_stops(self):
        enabled = [True]
        player = FakePlayer()
        speaker = Speaker(synth_factory=FakeSynth, player=player,
                          settings=lambda: (enabled[0], 1.0), log=lambda *a: None)
        self._speakers = [speaker]
        stops = player.stops
        enabled[0] = False
        speaker.reload()
        self.assertFalse(speaker.enabled)
        self.assertGreater(player.stops, stops)

    def test_load_error_keeps_app_working(self):
        speaker, _synth, _player, _ = self.track(make(load_error=FileNotFoundError("paradee.onnx")))
        self.assertIn("paradee.onnx", speaker.error)
        self.assertFalse(speaker.ready)
        self.assertFalse(speaker.speak("เงียบ"))

    def test_player_error_logged_once(self):
        speaker, synth, _player, logs = self.track(make(player=FakePlayer(fail=True)))
        speaker.speak("หนึ่ง")
        self.assertTrue(wait_until(lambda: len(logs) == 1))
        speaker.speak("สอง")
        self.assertTrue(wait_until(lambda: len(synth.calls) == 2))
        time.sleep(0.05)
        self.assertEqual(len(logs), 1)
        self.assertIn("no output device", logs[0][1])

    def test_synth_error_does_not_kill_worker(self):
        synth = FakeSynth(fail=True)
        speaker, _s, player, logs = self.track(make(synth=synth))
        speaker.speak("ยาวเกินไป")
        self.assertTrue(wait_until(lambda: len(logs) == 1))
        synth.fail = False
        speaker.speak("สั้น")
        self.assertTrue(player.event.wait(2))

    def test_bad_settings_reader(self):
        def broken():
            raise RuntimeError("db locked")
        logs = []
        speaker = Speaker(synth_factory=FakeSynth, player=FakePlayer(), settings=broken,
                          log=lambda message, level="WARN": logs.append(message))
        self.assertFalse(speaker.enabled)
        self.assertEqual(len(logs), 1)

    def test_shutdown(self):
        speaker, _synth, _player, _ = make()
        speaker.speak("ลาก่อน")
        speaker.shutdown()
        self.assertFalse(speaker.speak("หลังปิด"))

    def test_parse_speed(self):
        self.assertEqual(parse_speed("1.1"), 1.1)
        self.assertEqual(parse_speed("5"), 1.3)
        self.assertEqual(parse_speed("0.1"), 0.8)
        self.assertEqual(parse_speed("fast"), 1.0)
        self.assertEqual(parse_speed(None), 1.0)
        self.assertEqual(parse_speed("nan"), 1.0)


class PolishTest(unittest.TestCase):
    def sentence(self, lead_s=0.17, voice_s=1.0, tail_s=0.2, level=0.4):
        silence = lambda seconds: np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)
        voice = (level * np.sin(np.linspace(0, 400 * np.pi, int(voice_s * SAMPLE_RATE)))).astype(np.float32)
        return np.concatenate([silence(lead_s), voice, silence(tail_s)])

    def test_louder_without_clipping(self):
        out = polish(self.sentence(level=0.4))
        self.assertAlmostEqual(float(np.abs(out).max()), 0.9, places=2)
        self.assertEqual(out.dtype, np.float32)

    def test_gain_is_capped(self):   # near-silent audio is not blown up into noise
        out = polish(self.sentence(level=0.02))
        self.assertLessEqual(float(np.abs(out).max()), 0.02 * 4.0 + 1e-6)

    def test_loud_audio_is_turned_down_to_target(self):
        self.assertAlmostEqual(float(np.abs(polish(self.sentence(level=1.0))).max()), 0.9, places=2)

    def test_trims_long_silence_but_keeps_a_little(self):
        out = polish(self.sentence(lead_s=0.17, tail_s=0.2))
        first = np.flatnonzero(np.abs(out) > 0.01)[0] / SAMPLE_RATE
        self.assertTrue(0.04 < first < 0.08, first)
        self.assertLess(len(out) / SAMPLE_RATE, 1.0 + 0.06 + 0.10 + 0.01)

    def test_edges_faded(self):
        out = polish(self.sentence(lead_s=0, tail_s=0))
        self.assertEqual(out[0], 0.0)
        self.assertEqual(out[-1], 0.0)

    def test_silence_and_empty_unchanged(self):
        self.assertEqual(len(polish(np.zeros(100, dtype=np.float32))), 100)
        self.assertEqual(len(polish(np.array([], dtype=np.float32))), 0)

    def test_speaker_plays_polished_audio(self):
        player = FakePlayer()
        speaker, *_ = make(player=player)
        try:
            speaker.speak("ดัง")
            self.assertTrue(player.event.wait(2))
        finally:
            speaker.shutdown()
        self.assertEqual(player.played[0][0], 2400)   # no silence in the fake: fade only
        self.assertAlmostEqual(float(np.abs(player.last_audio).max()), 0.4, places=2)   # 0.1 x MAX_GAIN


class RespellTest(unittest.TestCase):
    def test_known_names(self):
        self.assertEqual(respell("เปิด Notepad แล้วค่ะ"), "เปิด โน้ตแพ็ด แล้วค่ะ")
        self.assertEqual(respell("ปิด google chrome"), "ปิด google โครม")
        self.assertEqual(respell("เปิด Visual Studio Code"), "เปิด วิด ชัว สตูดิโอ โค้ด")
        self.assertEqual(respell("เปิด Visual Studio"), "เปิด วิด ชัว สตูดิโอ")

    def test_whole_words_only(self):
        self.assertEqual(respell("เปิด chromebook"), "เปิด chromebook")
        self.assertEqual(respell("เปิด VS Code"), "เปิด VS Code")
        self.assertEqual(respell("ไม่มีชื่ออังกฤษ"), "ไม่มีชื่ออังกฤษ")


def item(action, label, args=None):
    return Resolved(Action(action, args or {}), REGISTRY[action], 1.0, label)


class RepliesTest(unittest.TestCase):
    SYMBOLS = set("✓✗–🔎▶⏳🎙\"“”()")

    def assertSpoken(self, text):
        self.assertTrue(text)
        self.assertFalse(self.SYMBOLS & set(text), text)
        for name in REGISTRY:   # no internal action name leaks ("set_volume")
            if "_" in name:
                self.assertNotIn(name, text)

    def test_confirm(self):
        self.assertEqual(replies.confirm_text("ปิดเครื่อง ใช่ไหม?"), "ปิดเครื่อง ใช่ไหมคะ")
        self.assertEqual(replies.confirm_text("เปิดโปรแกรม Notepad ใช่ไหม?"),
                         "เปิด Notepad ใช่ไหมคะ")
        self.assertEqual(replies.confirm_text("เปิดเว็บ YouTube ใช่ไหม?"), "เปิด YouTube ใช่ไหมคะ")
        self.assertEqual(replies.confirm_text("พักเครื่อง (sleep) ใช่ไหม?"), "พักเครื่อง ใช่ไหมคะ")

    def test_pick_reads_at_most_three(self):
        options = [("app", "OneNote", 0.8), ("app", "Notepad", 0.7), ("site", "Netflix", 0.6),
                   ("web_search", "โน้ต", 0), ("play_music", "โน้ต", 0)]
        text = replies.pick_text("โน้ต", options)
        self.assertEqual(text, "หมายถึงอันไหนคะ หนึ่ง OneNote สอง Notepad สาม Netflix")

    def test_pick_fallbacks(self):
        text = replies.pick_text("x", [("web_search", "x", 0), ("play_music", "x", 0)])
        self.assertEqual(text, "หมายถึงอันไหนคะ หนึ่ง ค้นหาใน Google สอง เล่นบน YouTube")

    def test_countdown(self):
        self.assertEqual(replies.countdown_text("ปิดเครื่อง", 30),
                         "จะปิดเครื่องใน 30 วินาที พูดว่ายกเลิกเพื่อหยุดได้ค่ะ")

    def test_results_table(self):
        cases = [
            ([item("open_app", "เปิดโปรแกรม Notepad")], ["opened app Notepad"],
             "เปิด Notepad แล้วค่ะ"),
            ([item("set_volume", "เพิ่มเสียง 10%", {"delta": 10})], ["volume 40%"], "เสียง 40% แล้วค่ะ"),
            ([item("set_volume", "ตั้งเสียงเป็น 30%", {"level": 30})], ["volume 30%"],
             "เสียง 30% แล้วค่ะ"),
            ([item("set_brightness", "ตั้งความสว่างเป็น 70%", {"level": 70})], ["brightness 70%"],
             "ความสว่าง 70% แล้วค่ะ"),
            ([item("lock_screen", "ล็อกเครื่อง")], ["locked"], "ล็อกเครื่องแล้วค่ะ"),
            ([item("sleep", "พักเครื่อง (sleep)")], ["sleeping"], "พักเครื่องแล้วค่ะ"),
            ([item("web_search", "ค้นหา \"ร้านกาแฟ\"", {"query": "ร้านกาแฟ"})], ["searched ร้านกาแฟ"],
             "ค้นหา ร้านกาแฟแล้วค่ะ"),
            ([item("open_app", "เปิดโปรแกรม เครื่องคิดเลข", {"name": "เครื่องคิดเลข", "path": "c"})],
             ["opened app เครื่องคิดเลข"], "เปิด เครื่องคิดเลขแล้วค่ะ"),
            ([item("close_app", "ปิดโปรแกรม Chrome", {"name": "Chrome", "path": "c"})],
             ["Chrome ไม่มีหน้าต่างให้ปิด (อาจทำงานอยู่ใน tray)"], "Chrome ไม่มีหน้าต่างให้ปิดค่ะ"),
            ([item("close_app", "ปิดโปรแกรม ไลน์", {"name": "ไลน์", "path": "c"})],
             ["ไลน์ ไม่ได้เปิดอยู่แล้ว"], "ไลน์ ไม่ได้เปิดอยู่แล้วค่ะ"),
            ([item("shutdown", "ปิดเครื่อง")], ["cancelled"], "ยกเลิกแล้วค่ะ"),
            ([item("open_app", "เปิดโปรแกรม LINE")], ["error: [WinError 2] not found"],
             "เปิด LINE ไม่สำเร็จค่ะ"),
            ([item("open_app", "เปิดโปรแกรม LINE"), item("open_app", "เปิดโปรแกรม Chrome")],
             ["opened app LINE", "opened app Chrome"], "ทำแล้ว 2 คำสั่งค่ะ"),
            ([item("open_app", "เปิดโปรแกรม LINE"), item("set_volume", "ตั้งเสียงเป็น 30%")],
             ["opened app LINE", "error: boom"], "ทำแล้ว 1 คำสั่ง ไม่สำเร็จ 1 คำสั่งค่ะ"),
            ([item("open_app", "เปิดโปรแกรม LINE"), item("shutdown", "ปิดเครื่อง")],
             ["opened app LINE", "cancelled"], "ทำแล้ว 1 คำสั่ง ยกเลิก 1 คำสั่งค่ะ"),
            ([item("open_app", "a"), item("open_app", "b")], ["cancelled", "cancelled"],
             "ยกเลิกแล้วค่ะ"),
        ]
        for resolved, outcomes, expected in cases:
            with self.subTest(expected=expected):
                text = replies.result_text("x", resolved, [], list(zip(resolved, outcomes)))
                self.assertEqual(text, expected)
                self.assertSpoken(text)

    def test_rejected(self):
        cases = [
            ([], NOT := replies.NOT_UNDERSTOOD),
            ([Rejected("ไม่เข้าใจคำสั่ง \"อะไรสักอย่างยาวๆ\"")], NOT),
            ([Rejected("Unknown action: foo_bar")], NOT),
            ([Rejected("'level' must be between 0 and 100.")], NOT),
            ([Rejected("ไม่พบ \"chrome\"", term="chrome")], "ไม่พบ chrome ค่ะ"),
            ([Rejected("คำสั่ง \"ปิดเครื่อง\" ถูกปิดใช้ไว้ใน Voice Settings")],
             "คำสั่ง ปิดเครื่อง ถูกปิดใช้ไว้ค่ะ"),
            ([Rejected("ไม่แน่ใจว่าจะปิดอันไหน: Chrome / Code — พูดชื่อให้ชัดขึ้น")],
             "ไม่แน่ใจว่าจะปิดอันไหน Chrome Code พูดชื่อให้ชัดขึ้นค่ะ"),
        ]
        for rejected, expected in cases:
            with self.subTest(expected=expected):
                text = replies.result_text("x", [], rejected, [])
                self.assertEqual(text, expected)
                self.assertSpoken(text)


if __name__ == "__main__":
    unittest.main()
