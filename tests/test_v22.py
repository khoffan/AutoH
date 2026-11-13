"""v2.2: start with Windows, usage favourites, media keys, teach from history."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
sys.path.insert(0, os.path.dirname(__file__))

from config import database  # noqa: E402
from test_upgrade_v21 import TempDBCase  # noqa: E402
from test_voice_system import FakeSystem as _FakeSystem  # noqa: E402
from voice import intents  # noqa: E402
from voice.actions import ActionContext  # noqa: E402
from voice.pipeline import execute, interpret_detail  # noqa: E402


class FakeSystem(_FakeSystem):
    def media(self, key):
        self.calls.append(("media", key))


def ctx_with(apps, usage=None):
    return ActionContext(apps=apps, modes={}, aliases={}, system=FakeSystem(), usage=usage or {})


# ---------------------------------------------------------------- group A
class AutostartTest(unittest.TestCase):
    def test_dev_run_cannot_enable(self):
        from core import autostart

        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertFalse(autostart.supported())
            self.assertFalse(autostart.set_enabled(True))

    def test_frozen_writes_and_removes_run_value(self):
        from core import autostart

        store = {}

        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        fake = mock.Mock()
        fake.HKEY_CURRENT_USER, fake.KEY_SET_VALUE, fake.REG_SZ = 1, 2, 3
        fake.OpenKey.side_effect = lambda *a: Key()
        fake.SetValueEx.side_effect = lambda key, name, _r, _t, value: store.__setitem__(name, value)
        fake.DeleteValue.side_effect = lambda key, name: store.pop(name)
        fake.QueryValueEx.side_effect = lambda key, name: (store[name], 1) if name in store \
            else (_ for _ in ()).throw(OSError())
        with mock.patch.dict(sys.modules, {"winreg": fake}), \
             mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", r"C:\Apps\AutoH\AutoH.exe"):
            self.assertTrue(autostart.set_enabled(True))
            self.assertEqual(store["AutoH"], '"C:\\Apps\\AutoH\\AutoH.exe"')
            self.assertTrue(autostart.is_enabled())
            self.assertTrue(autostart.set_enabled(False))
            self.assertFalse(autostart.is_enabled())


class UsageTest(TempDBCase):
    APPS = {"OneNote": r"C:\A\onenote.exe", "Notepad": r"C:\A\notepad.exe"}

    def test_read_usage_counts_done_commands_only(self):
        with self.db() as conn:
            for result in ("done", "done", "cancelled"):
                database.add_history(conn, "เปิดโน๊ด", "rule",
                                     [{"name": "open_app", "args": {"name": "Notepad"}}], result)
            database.add_history(conn, "เปิดยูทูบ", "rule",
                                 [{"name": "open_url", "args": {"site": "youtube"}}], "done")
            database.add_history(conn, "x", "none", "not json", "rejected")
            self.assertEqual(database.read_usage(conn), {"Notepad": 2, "youtube": 1})

    def test_favourite_breaks_near_tie_without_asking(self):
        [item], _ = interpret_detail("เปิดโน๊ด", ctx_with(self.APPS, {"Notepad": 5}))
        self.assertEqual(item.action.args["name"], "Notepad")
        self.assertFalse(item.needs_confirm)

    def test_no_clear_favourite_still_asks(self):
        for usage in ({}, {"Notepad": 2}, {"Notepad": 5, "OneNote": 3}):
            resolved, rejected = interpret_detail("เปิดโน๊ด", ctx_with(self.APPS, usage))
            self.assertTrue(rejected or resolved[0].needs_confirm, usage)

    def test_favourite_never_beats_exact_name(self):
        [item], _ = interpret_detail("เปิด onenote", ctx_with(self.APPS, {"Notepad": 50}))
        self.assertEqual(item.action.args["name"], "OneNote")

    def test_favourite_must_be_near(self):
        # Notepad used a lot, but "เปิดวันโน้ต" is not near it: no silent jump
        apps = dict(self.APPS, **{"Where Winds Meet": r"C:\G\wwm.exe"})
        resolved, rejected = interpret_detail("เปิดวันโน้ต", ctx_with(apps, {"Notepad": 50}))
        self.assertTrue(rejected or resolved[0].needs_confirm)


class MediaTest(unittest.TestCase):
    def test_phrases(self):
        cases = {"หยุดเพลง": "play_pause", "เล่นต่อ": "play_pause", "pause": "play_pause",
                 "ปิดเพลง": "play_pause", "เพลงถัดไป": "next", "ข้ามเพลง": "next", "next song": "next",
                 "เพลงก่อนหน้า": "previous", "ย้อนเพลง": "previous"}
        for text, key in cases.items():
            [action] = intents.parse(text)
            self.assertEqual((action.name, action.args), ("media", {"key": key}), text)

    def test_play_music_unchanged(self):
        self.assertEqual(intents.parse("เปิดเพลง สบาย")[0].name, "play_music")
        self.assertEqual(intents.parse("play despacito")[0].name, "play_music")
        self.assertEqual(intents.parse("ปิด chrome")[0].name, "close_app")

    def test_runs_without_asking(self):
        ctx = ctx_with({})
        resolved, _ = interpret_detail("เพลงถัดไป", ctx)
        execute(resolved, ctx, lambda q: False)
        self.assertEqual(ctx.control().calls, [("media", "next")])

    def test_unknown_key_rejected(self):
        from voice.actions import Action
        from voice.validate import Rejected, resolve

        with self.assertRaises(Rejected):
            resolve(Action("media", {"key": "volume_up"}), ctx_with({}))


class TeachFromHistoryTest(unittest.TestCase):
    def test_spoken_name(self):
        from ui.voice_settings import _spoken_name

        self.assertEqual(_spoken_name("เปิดโน๊ด"), "โน๊ด")
        self.assertEqual(_spoken_name("ปิด chrome"), "chrome")
        self.assertIsNone(_spoken_name("เสียง 30"))
        self.assertIsNone(_spoken_name("ค้นหาราคาทอง"))


if __name__ == "__main__":
    unittest.main()
