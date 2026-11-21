"""Glue between push-to-talk, speech-to-text and the command pipeline.

UI-agnostic: the Tk app passes callbacks. Threading:
- begin()/end() and handle_text() run on the UI thread.
- Transcription runs on a worker thread; the result comes back via `ui_call`.
- Spoken replies (v2.2.1, optional `speaker`) never block: Speaker has its own thread.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable

from config import database
from core.logger import write_log
from voice import app_index, replies
from voice.actions import ActionContext
from voice.pipeline import (
    apply_pick, declined_term, execute, history_record, interpret_detail, picker_options,
)
from voice.recorder import PushToTalkRecorder, RecorderError
from voice.transcriber import Transcriber, TranscriberUnavailable

DEFAULT_HOTKEY = "ctrl+alt+v"
MIN_AUDIO_SECONDS = 0.3


@dataclass
class VoiceUI:
    ui_call: Callable[..., None]                         # run func(*args) on the UI thread
    show: Callable[[str, int | None], None]              # toast text, hide after ms (None = keep)
    confirm: Callable[[str], bool]                       # yes/no, False on timeout
    pick: Callable[[str, list], tuple[str, str] | None]  # (heard, options) -> (kind, name)
    run_mode: Callable[[str], None]                      # raises RuntimeError if blocked
    countdown: Callable[[str, int], bool] | None = None  # (label, s) -> go ahead; None = never


class VoiceAssistant:
    def __init__(self, ui: VoiceUI, transcriber=None, recorder=None, speaker=None):
        self.ui = ui
        self.transcriber = transcriber or Transcriber()
        self.recorder = recorder or PushToTalkRecorder()
        self.speaker = speaker            # voice.speaker.Speaker, or None = never speak
        self.ctx = ActionContext(apps={}, modes={}, aliases={})
        self.busy = False
        self.answer: Callable[[str], None] | None = None   # set while a question window is open

    # ------------------------------------------------------------ setup

    @staticmethod
    def hotkey() -> str:
        try:
            with database.connect() as conn:
                return database.get_setting(conn, "voice_hotkey", DEFAULT_HOTKEY) or DEFAULT_HOTKEY
        except sqlite3.Error:
            return DEFAULT_HOTKEY

    @staticmethod
    def enabled() -> bool:
        try:
            with database.connect() as conn:
                return database.get_setting(conn, "voice_enabled", "1") != "0"
        except sqlite3.Error:
            return True

    @staticmethod
    def save_settings(enabled: bool, hotkey: str) -> bool:
        try:
            with database.connect() as conn:
                database.set_setting(conn, "voice_enabled", "1" if enabled else "0")
                database.set_setting(conn, "voice_hotkey", hotkey)
            return True
        except sqlite3.Error as exc:
            print(f"Cannot save voice settings: {exc}")
            return False

    def start(self) -> None:
        """Load the speech model in the background (~3s); reload() builds the context.

        The result is logged: the packaged app has no console, so the log is the
        only place to see why voice is off.
        """
        started = time.perf_counter()
        loader = self.transcriber.warm_up()

        def report():
            if loader is not None:
                loader.join()
            error = getattr(self.transcriber, "error", None)
            if error:
                write_log(f"Voice model not loaded: {error}", "WARN")
            else:
                write_log(f"Voice model loaded in {time.perf_counter() - started:.1f}s", "VOICE")

        threading.Thread(target=report, name="voice-load-report", daemon=True).start()
        self.reload_speaker()

    def reload_speaker(self) -> None:
        """Re-read the voice reply settings; load the TTS model only once it is turned on
        (off by default, so most users never pay its ~2 s / RAM)."""
        if self.speaker is None:
            return
        self.speaker.reload()
        if (self.speaker.enabled and not self.speaker.ready and self.speaker.error is None
                and self.enabled()):
            self.load_speaker()

    def load_speaker(self) -> threading.Thread | None:
        """Start loading the TTS model (once) and log how it went."""
        if self.speaker is None:
            return None
        started = time.perf_counter()
        loader = self.speaker.warm_up()
        if self.speaker.ready:
            return loader

        def report():
            loader.join()
            if self.speaker.error:
                write_log(f"Voice reply not loaded: {self.speaker.error}", "WARN")
            else:
                write_log(f"Voice reply loaded in {time.perf_counter() - started:.1f}s", "VOICE")
        threading.Thread(target=report, name="speaker-load-report", daemon=True).start()
        return loader

    @staticmethod
    def save_reply_settings(on: bool, speed: float) -> bool:
        """Voice Settings: "พูดตอบด้วยเสียง" switch and speed. Call reload_speaker() after."""
        low, high = database.VOICE_REPLY_SPEED_RANGE
        try:
            with database.connect() as conn:
                database.set_setting(conn, "voice_reply", "1" if on else "0")
                database.set_setting(conn, "voice_reply_speed", f"{max(low, min(high, speed)):g}")
            return True
        except sqlite3.Error as exc:
            print(f"Cannot save voice reply settings: {exc}")
            return False

    @property
    def reply_status(self) -> str:
        """One line for Voice Settings."""
        if self.speaker is None:
            return "ใช้ไม่ได้"
        if self.speaker.error:
            return f"ใช้ไม่ได้ ({self.speaker.error})"
        if not self.speaker.enabled:
            return "ปิด"
        if self.speaker.ready:
            return "เปิด"
        return "กำลังโหลด..." if self.speaker.loading else "เปิด (โหลดเสียงเมื่อใช้ครั้งแรก)"

    def try_speak(self, text: str, speed: float) -> str | None:
        """The "ทดลองฟัง" button: say `text` even if voice reply is off.

        Returns a message for the window, or None when it is being said now. If the
        model is not loaded yet it loads (~2 s) and then speaks.
        """
        if self.speaker is None:
            return "เสียงพูดใช้ไม่ได้"
        if self.speaker.error:
            return self.speaker.error
        if self.speaker.ready:
            self.speaker.speak(text, force=True, speed=speed)
            return None
        loader = self.load_speaker()

        def speak_when_loaded():
            loader.join()
            if self.speaker.ready:
                self.speaker.speak(text, force=True, speed=speed)
        threading.Thread(target=speak_when_loaded, name="speaker-try", daemon=True).start()
        return "กำลังโหลดเสียงพูด (ครั้งแรกประมาณ 3 วินาที)..."

    def say(self, text: str) -> None:
        if self.speaker is not None and text:
            self.speaker.speak(text)

    def stop_speaking(self) -> None:
        if self.speaker is not None:
            self.speaker.stop()

    def reload(self, modes: dict) -> None:
        apps = dict(app_index.load(modes))
        for settings in modes.values():               # mode apps are always known
            apps.update({name: path for name, path in settings.get("apps", {}).items() if path})
        try:
            with database.connect() as conn:
                aliases = database.read_aliases(conn)
                disabled = database.read_disabled_actions(conn)
                usage = database.read_usage(conn)
        except sqlite3.Error:
            aliases, disabled, usage = dict(database.DEFAULT_ALIASES), set(), {}
        self.ctx.apps, self.ctx.modes, self.ctx.aliases = apps, modes, aliases
        self.ctx.disabled, self.ctx.usage = disabled, usage
        self.ctx.run_mode = self.ui.run_mode

    @property
    def status(self) -> str:
        if not self.enabled():
            return "off (ปิดไว้ในหน้า Voice Settings)"
        if self.transcriber.error:
            return f"off ({self.transcriber.error})"
        return "ready"

    # ------------------------------------------------------------ push-to-talk

    def begin(self) -> bool:
        """Key down. Returns False if voice cannot start now.

        While a confirm / pick / countdown window is open (`answer` is set), the key
        records an answer to it ("ใช่", "สอง", "ยกเลิก") instead of a new command.
        Any reply being spoken stops first: AutoH must not hear itself.
        """
        self.stop_speaking()
        if self.recorder.is_recording or (self.busy and self.answer is None):
            return False
        if self.transcriber.error:
            self.ui.show(f"สั่งด้วยเสียงไม่ได้: {self.transcriber.error}", 5000)
            return False
        try:
            self.recorder.start()
        except RecorderError as exc:
            self.ui.show(str(exc), 5000)
            write_log(f"Voice: {exc}", "WARN")
            return False
        self.ui.show("🎙 กำลังฟัง... ปล่อยปุ่มเมื่อพูดจบ", None)
        return True

    def end(self) -> None:
        """Key up: stop recording and transcribe in the background."""
        if not self.recorder.is_recording:
            return
        audio = self.recorder.stop()
        if len(audio) < MIN_AUDIO_SECONDS * 16000:
            self.ui.show("สั้นเกินไป กดค้างแล้วพูด", 2500)
            return
        answering = self.answer is not None
        self.busy = True
        self.ui.show("กำลังแปลงเสียง...", None)
        threading.Thread(target=self._transcribe, args=(audio, answering), daemon=True).start()

    def _transcribe(self, audio, answering: bool = False) -> None:
        try:
            text = self.transcriber.transcribe(audio)
        except Exception as exc:
            if isinstance(exc, TranscriberUnavailable):
                message, spoken = f"สั่งด้วยเสียงไม่ได้: {exc}", "สั่งด้วยเสียงไม่ได้ค่ะ"
            else:
                write_log(f"Voice transcribe error: {exc}", "ERROR")
                message, spoken = "แปลงเสียงไม่สำเร็จ", "แปลงเสียงไม่สำเร็จค่ะ"
            if answering:   # the command that asked is still running: report only, stay busy
                self.ui.ui_call(self.ui.show, message, 4000)
            else:
                self.ui.ui_call(self._finish, message, spoken)
            return
        self.ui.ui_call(self._deliver_answer if answering else self.handle_text, text)

    def _deliver_answer(self, text: str) -> None:
        """UI thread: hand a spoken answer to the open window (still busy with its command)."""
        self.ui.show(f"ได้ยิน: \"{text}\"", 2500)
        if self.answer is not None:
            self.answer(text)

    def _finish(self, message: str, spoken: str = "") -> None:
        """End of a command: toast `message`, say `spoken` (a short sentence, or nothing)."""
        self.busy = False
        self.ui.show(message, 4000)
        self.say(spoken)

    # ------------------------------------------------------------ commands

    def handle_text(self, text: str) -> None:
        """UI thread: text -> (pick) -> (confirm) -> run -> history."""
        try:
            if not text:
                self._finish("ไม่ได้ยินเสียงพูด", "ไม่ได้ยินเสียงพูดค่ะ")
                return
            self.ui.show(f"ได้ยิน: \"{text}\"", None)
            resolved, rejected = interpret_detail(text, self.ctx)

            for exc in rejected:   # unknown name: pick a target or search/play it, once
                if exc.term:
                    choice = self.ui.pick(exc.term, picker_options(exc.term, self.ctx))
                    if choice:
                        resolved, rejected = apply_pick(choice, exc.term, text, self.ctx, _save_alias)
                    break

            results = execute(resolved, self.ctx, self.ui.confirm, save_alias=_save_alias,
                              countdown=self.ui.countdown)

            term = declined_term(results)   # "no" to a guess: let the user pick the right one
            if term:
                choice = self.ui.pick(term, picker_options(term, self.ctx))
                if choice:
                    resolved, rejected = apply_pick(choice, term, text, self.ctx, _save_alias)
                    results = execute(resolved, self.ctx, self.ui.confirm, save_alias=_save_alias,
                              countdown=self.ui.countdown)
            self._record(text, resolved, results)
            self._finish(_summary(text, resolved, rejected, results),
                         replies.result_text(text, resolved, rejected, results))
        except Exception as exc:   # never leave the assistant stuck in busy
            write_log(f"Voice handle error: {exc}", "ERROR")
            self._finish("เกิดข้อผิดพลาด ดู log", "เกิดข้อผิดพลาดค่ะ")

    def _record(self, text, resolved, results) -> None:
        source, actions, result = history_record(resolved, results)
        for item, outcome in results or []:          # keep usage current without a reload
            if outcome != "cancelled" and not outcome.startswith("error") and item.target:
                self.ctx.usage[item.target] = self.ctx.usage.get(item.target, 0) + 1
        try:
            with database.connect() as conn:
                database.add_history(conn, text, source, actions, result)
        except sqlite3.Error as exc:
            print(f"Cannot save command history: {exc}")
        write_log(f"Voice heard=\"{text}\" -> {result} {[a['name'] for a in actions]}", "VOICE")


_MODIFIERS = {"ctrl", "alt", "shift", "windows", "win", "left windows", "right windows"}


def validate_voice_hotkey(hotkey: str, taken: set[str]) -> str | None:
    """Error message, or None if `hotkey` can be used for push-to-talk."""
    import keyboard

    hotkey = hotkey.strip().lower()
    if not hotkey:
        return "ใส่ปุ่มลัด เช่น ctrl+alt+v"
    parts = [part.strip() for part in hotkey.split("+")]
    if not any(part in _MODIFIERS for part in parts) or all(part in _MODIFIERS for part in parts):
        return "ต้องมีปุ่ม ctrl/alt/shift/win อย่างน้อย 1 ปุ่ม และปุ่มปกติ 1 ปุ่ม"
    try:
        keyboard.parse_hotkey(hotkey)
    except ValueError as exc:
        return f"ปุ่มลัดไม่ถูกต้อง: {exc}"
    if hotkey in {t.lower() for t in taken}:
        return f"{hotkey} ถูกใช้แล้ว (ระบบหรือ mode อื่น)"
    return None


def _save_alias(alias: str, target: str, kind: str) -> None:
    try:
        with database.connect() as conn:
            database.write_alias(conn, alias, target, kind)
        write_log(f"Voice learned alias \"{alias}\" -> {target} ({kind})", "VOICE")
    except sqlite3.Error as exc:
        print(f"Cannot save alias: {exc}")


def _summary(text, resolved, rejected, results) -> str:
    if not resolved:
        return f"✗ {rejected[0]}" if rejected else f"✗ ไม่เข้าใจ \"{text}\""
    lines = []
    for item, outcome in results:
        if outcome == "cancelled":
            lines.append(f"– ยกเลิก: {item.label}")
        elif outcome.startswith("error"):
            lines.append(f"✗ {item.label}: {outcome[len('error: '):]}")
        else:
            lines.append(f"✓ {item.label}")
    return "\n".join(lines)
