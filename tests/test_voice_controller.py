"""VoiceAssistant end to end with fakes: no mic, no model, no Tk, temp database."""
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from config import database  # noqa: E402
from voice import controller as ctrl  # noqa: E402
from voice.controller import VoiceAssistant, VoiceUI  # noqa: E402
from voice.transcriber import TranscriberUnavailable  # noqa: E402

APPS = {"LINE": r"C:\line.exe", "Google Chrome": r"C:\chrome.exe", "MongoDB Compass": r"C:\c.exe"}
MODES = {"work": {"hotkey": "ctrl+alt+t", "apps": {}}}


class FakeTranscriber:
    def __init__(self, text="", error=None):
        self.text, self.error = text, error

    def warm_up(self):
        pass

    def transcribe(self, audio):
        if self.error:
            raise TranscriberUnavailable(self.error)
        return self.text


class FakeRecorder:
    def __init__(self, seconds=1.0):
        self.is_recording, self.seconds = False, seconds

    def start(self):
        self.is_recording = True

    def stop(self):
        self.is_recording = False
        return np.zeros(int(self.seconds * 16000), np.float32)


class FakeSpeaker:
    """Records what the assistant says / when it is silenced (voice.speaker.Speaker API)."""

    def __init__(self, enabled=True, ready=True, error=None):
        self.enabled, self.ready, self.error = enabled, ready, error
        self.loading = False
        self.events = []          # ("say", text) / ("stop",) / ("reload",) / ("warm_up",)
        self.forced = []          # (text, speed) said with force=True ("ทดลองฟัง")
        self.loaded = __import__("threading").Thread(target=lambda: None)

    @property
    def said(self):
        return [event[1] for event in self.events if event[0] == "say"]

    def speak(self, text, force=False, speed=None):
        if force:
            self.forced.append((text, speed))
        else:
            self.events.append(("say", text))
        return True

    def stop(self):
        self.events.append(("stop",))

    def reload(self):
        self.events.append(("reload",))

    def warm_up(self):
        self.events.append(("warm_up",))
        self.ready = self.error is None       # loads at once in the fake
        self.loaded = __import__("threading").Thread(target=lambda: None)
        self.loaded.start()
        return self.loaded


class ControllerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "autoh.db")
        self.patches = [
            mock.patch.object(database, "get_db_path", return_value=path),
            mock.patch.object(database, "get_base_dir", return_value=tmp),
            mock.patch.object(database, "get_user_data_dir", return_value=tmp),
            mock.patch.object(database, "_initialized_paths", set()),
            mock.patch.object(ctrl.app_index, "load", return_value=dict(APPS)),
            mock.patch.object(ctrl, "write_log"),
        ]
        for p in self.patches:
            p.start()
        self.shown, self.confirms, self.picks, self.modes_run, self.opened = [], [], [], [], []
        self.confirm_answer, self.pick_answer = True, None

    def tearDown(self):
        # start() / reload_speaker() log from background threads: let them finish while
        # write_log is still patched, or they write into the real autoh.db log.
        for thread in __import__("threading").enumerate():
            if thread.name.endswith("-load-report"):
                thread.join(timeout=5)
        for p in self.patches:
            p.stop()

    def make(self, text="", error=None, seconds=1.0, speaker=None):
        ui = VoiceUI(
            ui_call=lambda func, *args: func(*args),      # run "UI thread" work inline
            show=lambda text, ms=None: self.shown.append(text),
            confirm=lambda q: self.confirms.append(q) or self.confirm_answer,
            pick=lambda heard, options: self.picks.append((heard, options)) or self.pick_answer,
            run_mode=self.modes_run.append,
        )
        va = VoiceAssistant(ui, transcriber=FakeTranscriber(text, error), recorder=FakeRecorder(seconds),
                            speaker=speaker)
        va.reload(MODES)
        va.ctx.open_app = lambda path, name: self.opened.append(name)
        va.ctx.open_url = lambda url: self.opened.append(url)
        return va

    def speak(self, va):
        self.assertTrue(va.begin())
        va.end()
        # transcription thread -> ui_call inline; wait for it
        for t in list(__import__("threading").enumerate()):
            if t.daemon and t is not __import__("threading").current_thread():
                t.join(timeout=5)

    def history(self):
        with database.connect() as conn:
            return database.read_history(conn)

    # ------------------------------------------------------------ spoken replies (v2.2.1)

    def test_result_is_spoken(self):
        speaker = FakeSpeaker()
        va = self.make("เปิดไลน์", speaker=speaker)
        self.speak(va)
        self.assertEqual(speaker.said, ["เปิด LINE แล้วค่ะ"])
        self.assertIn("✓", self.shown[-1])            # the toast is unchanged

    def test_voice_key_silences_before_recording(self):
        speaker = FakeSpeaker()
        va = self.make("เปิดไลน์", speaker=speaker)
        recorder = va.recorder
        original_start = recorder.start

        def start():
            speaker.events.append(("recording",))
            original_start()
        recorder.start = start
        self.assertTrue(va.begin())
        self.assertEqual(speaker.events, [("stop",), ("recording",)])

    def test_voice_key_silences_even_when_busy(self):
        speaker = FakeSpeaker()
        va = self.make(speaker=speaker)
        va.busy = True
        self.assertFalse(va.begin())
        self.assertEqual(speaker.events, [("stop",)])

    def test_status_messages_are_not_spoken(self):
        speaker = FakeSpeaker()
        va = self.make("เปิดไลน์", speaker=speaker)
        self.speak(va)
        self.assertTrue(any("กำลังฟัง" in text for text in self.shown))
        self.assertTrue(any("ได้ยิน" in text for text in self.shown))
        self.assertEqual(len(speaker.said), 1)

    def test_not_understood_and_silence_spoken(self):
        speaker = FakeSpeaker()
        self.speak(self.make("ทำอะไรสักอย่างที่ไม่มี", speaker=speaker))
        self.speak(self.make("", speaker=speaker))
        self.assertEqual(speaker.said, ["ไม่เข้าใจคำสั่งค่ะ", "ไม่ได้ยินเสียงพูดค่ะ"])

    def test_short_press_is_not_spoken(self):
        speaker = FakeSpeaker()
        va = self.make("เปิดไลน์", seconds=0.1, speaker=speaker)
        self.speak(va)
        self.assertEqual(speaker.said, [])

    def test_disabled_action_spoken(self):
        speaker = FakeSpeaker()
        va = self.make("ล็อกเครื่อง", speaker=speaker)
        va.ctx.disabled = {"lock_screen"}
        self.speak(va)
        self.assertEqual(speaker.said, ["คำสั่ง ล็อกเครื่อง ถูกปิดใช้ไว้ค่ะ"])

    def test_handle_error_spoken(self):
        speaker = FakeSpeaker()
        va = self.make("เปิดไลน์", speaker=speaker)
        with mock.patch.object(ctrl, "interpret_detail", side_effect=RuntimeError("boom")):
            self.speak(va)
        self.assertEqual(speaker.said, ["เกิดข้อผิดพลาดค่ะ"])
        self.assertFalse(va.busy)

    def test_no_speaker_is_silent(self):
        va = self.make("เปิดไลน์")
        self.speak(va)                                  # must not fail without a speaker
        self.assertEqual(self.opened, ["LINE"])

    def test_model_loads_only_when_reply_is_on(self):
        off = FakeSpeaker(enabled=False, ready=False)
        self.make(speaker=off).start()
        self.assertNotIn(("warm_up",), off.events)
        on = FakeSpeaker(enabled=True, ready=False)
        self.make(speaker=on).start()
        self.assertIn(("warm_up",), on.events)

    def test_reload_speaker_after_settings_saved(self):
        speaker = FakeSpeaker(enabled=False, ready=False)
        va = self.make(speaker=speaker)
        speaker.enabled = True                          # user turned voice reply on
        va.reload_speaker()
        self.assertEqual(speaker.events[-2:], [("reload",), ("warm_up",)])

    def test_load_error_not_retried(self):
        speaker = FakeSpeaker(enabled=True, ready=False, error="โหลดเสียงพูดไม่ได้")
        self.make(speaker=speaker).reload_speaker()
        self.assertNotIn(("warm_up",), speaker.events)

    def test_reply_status(self):
        speaker = FakeSpeaker(enabled=False)
        va = self.make(speaker=speaker)
        self.assertEqual(va.reply_status, "ปิด")
        speaker.enabled = True
        self.assertEqual(va.reply_status, "เปิด")
        speaker.ready, speaker.loading = False, True
        self.assertEqual(va.reply_status, "กำลังโหลด...")
        speaker.error = "โหลดเสียงพูดไม่ได้: x"
        self.assertIn("ใช้ไม่ได้", va.reply_status)
        self.assertEqual(self.make().reply_status, "ใช้ไม่ได้")

    def test_try_speak_ignores_off_switch(self):
        speaker = FakeSpeaker(enabled=False)
        va = self.make(speaker=speaker)
        self.assertIsNone(va.try_speak("ทดลอง", 1.2))
        self.assertEqual(speaker.forced, [("ทดลอง", 1.2)])

    def test_try_speak_loads_first(self):
        speaker = FakeSpeaker(enabled=False, ready=False)
        va = self.make(speaker=speaker)
        self.assertIn("กำลังโหลด", va.try_speak("ทดลอง", 1.0))
        for t in __import__("threading").enumerate():
            if t.name == "speaker-try":
                t.join(timeout=5)
        self.assertIn(("warm_up",), speaker.events)
        self.assertEqual(speaker.forced, [("ทดลอง", 1.0)])

    def test_try_speak_reports_errors(self):
        va = self.make(speaker=FakeSpeaker(error="โหลดเสียงพูดไม่ได้: ไม่พบไฟล์"))
        self.assertEqual(va.try_speak("ทดลอง", 1.0), "โหลดเสียงพูดไม่ได้: ไม่พบไฟล์")
        self.assertEqual(self.make().try_speak("ทดลอง", 1.0), "เสียงพูดใช้ไม่ได้")

    def test_open_app_by_voice(self):
        va = self.make("เปิดไลน์")
        self.speak(va)
        self.assertEqual(self.opened, ["LINE"])
        self.assertFalse(va.busy)
        self.assertIn("✓", self.shown[-1])
        self.assertEqual(self.history()[0][4], "done")

    def test_uncertain_name_confirmed_is_learned_and_saved(self):
        va = self.make("เปิด มงโกดีบี คอมพาส")
        self.speak(va)
        self.assertEqual(len(self.confirms), 1)
        self.assertEqual(self.opened, ["MongoDB Compass"])
        with database.connect() as conn:
            self.assertEqual(database.read_aliases(conn)["มงโกดีบี คอมพาส"], ("MongoDB Compass", "app"))

    def test_unknown_name_pick_then_run(self):
        self.pick_answer = ("app", "LINE")
        va = self.make("เปิดร้าย")
        self.speak(va)
        self.assertEqual(self.picks[0][0], "ร้าย")
        self.assertEqual(self.opened, ["LINE"])
        with database.connect() as conn:
            self.assertEqual(database.read_aliases(conn)["ร้าย"], ("LINE", "app"))

    def test_unknown_name_pick_cancelled(self):
        va = self.make("เปิดร้าย")
        self.speak(va)
        self.assertEqual(self.opened, [])
        self.assertIn("✗", self.shown[-1])
        self.assertEqual(self.history()[0][4], "rejected")

    def test_run_mode_and_blocked_mode(self):
        va = self.make("เข้าโหมด work")
        self.speak(va)
        self.assertEqual(self.modes_run, ["work"])

        def blocked(name):
            raise RuntimeError("เปิด mode ไปแล้ว")
        va.ctx.run_mode = blocked
        self.speak(va)
        self.assertIn("เปิด mode ไปแล้ว", self.shown[-1])
        self.assertEqual(self.history()[0][4], "error")

    def test_cancelled_confirm_runs_nothing(self):
        self.confirm_answer = False
        va = self.make("เปิด crome")
        self.speak(va)
        self.assertEqual(self.opened, [])
        self.assertIn("ยกเลิก", self.shown[-1])

    def test_silence_and_short_press(self):
        va = self.make("")
        self.speak(va)
        self.assertIn("ไม่ได้ยิน", self.shown[-1])
        va = self.make("เปิดไลน์", seconds=0.1)
        va.begin()
        va.end()
        self.assertIn("สั้นเกินไป", self.shown[-1])
        self.assertEqual(self.opened, [])

    def test_model_missing_disables_voice(self):
        va = self.make(error="ไม่พบไฟล์ model เสียง")
        self.assertFalse(va.begin())
        self.assertIn("ไม่พบไฟล์ model", self.shown[-1])
        self.assertTrue(va.status.startswith("off"))

    def test_hotkey_setting(self):
        self.assertEqual(VoiceAssistant.hotkey(), "ctrl+alt+v")
        with database.connect() as conn:
            database.set_setting(conn, "voice_hotkey", "ctrl+shift+space")
        self.assertEqual(VoiceAssistant.hotkey(), "ctrl+shift+space")


if __name__ == "__main__":
    unittest.main()
