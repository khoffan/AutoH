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


# ---------------------------------------------------------------- group B
class SeveralCommandsTest(unittest.TestCase):
    def names(self, text):
        return [(a.name, a.args) for a in intents.parse(text)]

    def test_split_and_inherit_verb(self):
        self.assertEqual(self.names("เปิดไลน์กับ chrome"),
                         [("open_app", {"name": "ไลน์"}), ("open_app", {"name": "chrome"})])
        self.assertEqual(self.names("เสียง 30 แล้วล็อกเครื่อง"),
                         [("set_volume", {"level": 30}), ("lock_screen", {})])
        self.assertEqual(self.names("ปิด chrome กับ line"),
                         [("close_app", {"name": "chrome"}), ("close_app", {"name": "line"})])
        self.assertEqual(self.names("open line and chrome"),
                         [("open_app", {"name": "line"}), ("open_app", {"name": "chrome"})])

    def test_free_text_is_not_split(self):
        self.assertEqual(self.names("ค้นหาร้านกับข้าว"), [("web_search", {"query": "ร้านกับข้าว"})])
        self.assertEqual(self.names("เปิดเพลง ฉันกับเธอ"), [("play_music", {"query": "ฉันกับเธอ"})])

    def test_song_then_clear_command(self):
        self.assertEqual(self.names("เปิดเพลงรักแล้วเปิดไลน์"),
                         [("play_music", {"query": "รัก"}), ("open_app", {"name": "ไลน์"})])

    def test_whole_name_wins_when_split_fails(self):
        ctx = ctx_with({"Command and Conquer": r"C:\G\cnc.exe"})
        [item], rejected = interpret_detail("เปิด command and conquer", ctx)
        self.assertEqual(rejected, [])
        self.assertEqual(item.action.args["name"], "Command and Conquer")   # once, not twice

    def test_weak_whole_does_not_replace_split(self):
        # without the alias "ไลน์" is unknown; "ไลน์กับ chrome" as one name is a weak Chrome guess
        ctx = ctx_with({"LINE": r"C:\A\line.exe", "Google Chrome": r"C:\A\chrome.exe"})
        resolved, rejected = interpret_detail("เปิดไลน์กับ chrome", ctx)
        self.assertEqual([r.action.args["name"] for r in resolved], ["Google Chrome"])
        self.assertEqual(len(rejected), 1)

    def test_each_part_runs(self):
        ctx = ctx_with({"LINE": r"C:\A\line.exe", "Google Chrome": r"C:\A\chrome.exe"})
        ctx.aliases = {"ไลน์": ("LINE", "app")}
        opened = []
        ctx.open_app = lambda path, name: opened.append(name)
        resolved, rejected = interpret_detail("เปิดไลน์กับ chrome", ctx)
        self.assertEqual(rejected, [])
        execute(resolved, ctx, lambda q: True)
        self.assertEqual(opened, ["LINE", "Google Chrome"])


class SpokenAnswerTest(unittest.TestCase):
    def test_yes_no(self):
        from voice.answers import yes_no

        for text in ("ใช่", "ใช่ครับ", "โอเค", "yes", "ตกลง", "เอา"):
            self.assertIs(yes_no(text), True, text)
        for text in ("ไม่", "ไม่ใช่", "ไม่เอา", "ยกเลิก", "no", "cancel"):
            self.assertIs(yes_no(text), False, text)
        for text in ("เปิดไลน์", "", "อะไรนะ"):
            self.assertIsNone(yes_no(text), text)

    def test_pick_index(self):
        from voice.answers import pick_index

        labels = ["OneNote", "AnyDesk", "Notepad"]
        self.assertEqual(pick_index("สอง", labels), 1)
        self.assertEqual(pick_index("อันที่ 3", labels), 2)
        self.assertEqual(pick_index("ข้อหนึ่ง", labels), 0)
        self.assertEqual(pick_index("notepad", labels), 2)
        self.assertIsNone(pick_index("ห้า", labels))
        self.assertIsNone(pick_index("อะไรก็ได้", labels))

    def test_assistant_records_answer_while_busy(self):
        from voice.controller import VoiceAssistant

        recorder = mock.Mock(is_recording=False)
        assistant = VoiceAssistant(mock.Mock(), transcriber=mock.Mock(error=None), recorder=recorder)
        assistant.busy = True
        self.assertFalse(assistant.begin())                 # busy, nobody asking
        got = []
        assistant.answer = got.append
        self.assertTrue(assistant.begin())                  # a question window is open
        assistant._deliver_answer("ใช่")
        self.assertEqual(got, ["ใช่"])
        self.assertTrue(assistant.busy)                     # the asking command still runs

    def test_confirm_window_takes_spoken_answer(self):
        import customtkinter as ctk

        from ui.voice_dialogs import ask_confirm

        try:
            root = ctk.CTk()
        except Exception as exc:  # no display
            self.skipTest(str(exc))
        root.withdraw()
        voice = mock.Mock(answer=None)
        root.after(300, lambda: voice.answer("ใช่ครับ"))
        self.assertTrue(ask_confirm(root, "ทดสอบ?", voice=voice))
        root.after(300, lambda: voice.answer("ไม่"))
        self.assertFalse(ask_confirm(root, "ทดสอบ?", voice=voice))
        self.assertIsNone(voice.answer)                     # released after the window closed

        # v2.2.1 voice reply: each window says its question once. Same Tk root on purpose:
        # an extra CTk() root here made the real ASR test that follows ~10x slower.
        from ui.voice_dialogs import ask_countdown, ask_pick

        voice = mock.Mock(answer=None)
        root.after(300, lambda: voice.answer("ใช่"))
        ask_confirm(root, "ปิดเครื่อง ใช่ไหม?", voice=voice)
        voice.say.assert_called_with("ปิดเครื่อง ใช่ไหมคะ")
        self.assertEqual(voice.stop_speaking.call_count, 1)   # cut off when the window closed

        root.after(300, lambda: voice.answer("สอง"))
        ask_pick(root, "โน้ต", [("app", "OneNote", 0.8), ("app", "Notepad", 0.7)], voice=voice)
        voice.say.assert_called_with("หมายถึงอันไหนคะ หนึ่ง OneNote สอง Notepad")

        root.after(300, lambda: voice.answer("ยกเลิก"))
        ask_countdown(root, "ปิดเครื่อง", 30, voice=voice)
        voice.say.assert_called_with("จะปิดเครื่องใน 30 วินาที พูดว่ายกเลิกเพื่อหยุดได้ค่ะ")
        self.assertEqual(voice.say.call_count, 3)              # once per window, not every tick
        root.destroy()
        # Free the Tk objects here, on the main thread. Left to a later GC run, they can be
        # collected inside another test's worker thread, where Tcl calls block for seconds.
        import gc
        gc.collect()


class BrightnessTest(unittest.TestCase):
    def test_phrases(self):
        cases = {"ความสว่าง 50": {"level": 50}, "จอสว่าง 70": {"level": 70},
                 "ปรับความสว่างจอเป็นสามสิบ": {"level": 30}, "เพิ่มความสว่าง": {"delta": 10},
                 "ลดความสว่างอีก 20": {"delta": -20}, "จอมืดลง": {"delta": -10}}
        for text, args in cases.items():
            [action] = intents.parse(text)
            self.assertEqual((action.name, action.args), ("set_brightness", args), text)
        self.assertEqual(intents.parse("ตั้งค่าหน้าจอ")[0].name, "open_settings")

    def test_runs_and_clamps(self):
        class Bright(FakeSystem):
            level = 95

            def get_brightness(self):
                return self.level

            def set_brightness(self, level):
                self.calls.append(("brightness", level))

        ctx = ctx_with({})
        ctx.system = Bright()
        resolved, _ = interpret_detail("เพิ่มความสว่าง 20", ctx)
        results = execute(resolved, ctx, lambda q: False)
        self.assertEqual(ctx.system.calls, [("brightness", 100)])
        self.assertEqual(results[0][1], "brightness 100%")

    def test_unsupported_screen_reports_error(self):
        class NoWmi(FakeSystem):
            def get_brightness(self):
                raise OSError("จอนี้ปรับความสว่างจากโปรแกรมไม่ได้")

        ctx = ctx_with({})
        ctx.system = NoWmi()
        resolved, _ = interpret_detail("เพิ่มความสว่าง", ctx)
        [(_item, outcome)] = execute(resolved, ctx, lambda q: True)
        self.assertTrue(outcome.startswith("error"))


# ---------------------------------------------------------------- group C
NOTEPAD = r"shell:AppsFolder\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"


class StoreAppsInModesTest(unittest.TestCase):
    def test_mode_manager_lists_store_apps(self):
        from ui.config_window import _with_store_apps

        store = [{"name": "Notepad", "path": NOTEPAD, "source": "store"},
                 {"name": "Discord", "path": r"shell:AppsFolder\x!App", "source": "store"}]
        with mock.patch("system.store_apps.get_store_apps", return_value=store):
            apps = _with_store_apps([{"name": "Discord", "path": r"C:\D\discord.exe"}])
        self.assertEqual([a["name"] for a in apps], ["Discord", "Notepad"])   # desktop Discord kept
        self.assertEqual(apps[0]["path"], r"C:\D\discord.exe")

    def test_mode_opens_store_app_once(self):
        from core import launcher

        system = mock.Mock()
        system.running_pids.return_value = set()
        with mock.patch("voice.system.default", return_value=system), \
             mock.patch("os.startfile", create=True) as start, \
             mock.patch.object(launcher, "write_log"):
            launcher.safe_open_app(NOTEPAD, "Notepad")
            start.assert_called_once_with(NOTEPAD)
            system.running_pids.return_value = {42}
            launcher.safe_open_app(NOTEPAD, "Notepad")
            start.assert_called_once()                       # already running: not again

    def test_voice_index_keeps_store_apps_of_modes(self):
        from voice import app_index

        modes = {"work": {"apps": {"Notepad": NOTEPAD}}}
        with mock.patch("system.normalize.normalize_apps", return_value=[]), \
             mock.patch("system.registry.get_apps_from_registry", return_value=[]), \
             mock.patch("system.start_menus.get_apps_from_start_menu", return_value=[]), \
             mock.patch("system.store_apps.get_store_apps", return_value=[]):
            apps = app_index.scan_apps(modes)
        self.assertEqual(apps, [("Notepad", NOTEPAD, "mode")])


class AppListCleanupTest(unittest.TestCase):
    def names(self, reg=(), menu=()):
        from system import normalize

        with mock.patch("builtins.print"), \
             mock.patch("system.shortcuts.lnk_target", side_effect=lambda p: TARGETS.get(p, "")):
            return sorted(a["name"] for a in normalize.normalize_apps(list(reg), list(menu)))

    def test_helpers_from_registry_are_dropped(self):
        reg = [{"name": n, "exe": "", "source": "registry"} for n in
               ("NVIDIA Container", "SENetFilter version 1.0.0.1", "NVIDIA Watchdog Plugin", "Steam")]
        self.assertEqual(self.names(reg=reg), ["Steam"])

    def test_same_program_merges_to_short_name(self):
        menu = [{"name": n, "path": rf"C:\M\{i}.lnk", "source": "start_menu"} for i, n in enumerate(
            ("DBeaver", "DBeaver 25.3.1 (current user)", "Zoom Workplace", "Zoom Workplace (64-bit)",
             "AutoH", "AutoH version 2.1.0", "Legion Space", "LegionSpace"))]
        self.assertEqual(self.names(menu=menu), ["AutoH", "DBeaver", "LegionSpace", "Zoom Workplace"])

    def test_shortcut_target_checked(self):
        menu = [{"name": n, "path": p, "source": "start_menu"} for n, p in (
            ("Docker Desktop", r"C:\M\docker.lnk"), ("Game Launcher", r"C:\M\game.lnk"),
            ("Manual", r"C:\M\m.lnk"), ("Rockstar Games Launcher", r"C:\M\r.lnk"))]
        self.assertEqual(self.names(menu=menu), ["Game Launcher", "Rockstar Games Launcher"])


TARGETS = {
    r"C:\M\docker.lnk": r"C:\D\Docker Desktop Installer.exe",
    r"C:\M\game.lnk": r"C:\G\game.exe",
    r"C:\M\m.lnk": r"C:\D\guide.chm",
    r"C:\M\r.lnk": r"C:\R\LauncherPatcher.exe",      # a launcher, not an installer
}


class CloseOldStoreAppTest(unittest.TestCase):
    def test_falls_back_to_frame_window(self):
        class Frames(FakeSystem):
            def close_windows(self, pids):
                return 0

            def close_frame_windows(self, title):
                self.calls.append(("frame", title))
                return 1

        calc = r"shell:AppsFolder\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"
        ctx = ctx_with({"Calculator": calc})
        ctx.system = Frames(running=("Calculator",))
        resolved, _ = interpret_detail("ปิด calculator", ctx)
        [(_item, outcome)] = execute(resolved, ctx, lambda q: True)
        self.assertEqual(ctx.system.calls, [("frame", "Calculator")])
        self.assertTrue(outcome.startswith("closed"))


if __name__ == "__main__":
    unittest.main()
