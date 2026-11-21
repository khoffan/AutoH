"""Spoken replies (v2.2.1): offline Thai text-to-speech with MakHam Paradee (PyThaiTTS).

`Speaker.speak(text)` never blocks: one worker thread turns the text into audio
and plays it. A newer sentence replaces an older one (pending or playing), so
replies never queue up. Everything degrades to silence: model missing, no audio
device, voice reply turned off -> the app keeps working, the text is still on screen.

The model and pythainlp take ~2 s to import, so `warm_up()` loads them in the
background at app start; until then `speak()` skips that sentence.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from typing import Callable, Protocol

import numpy as np

SAMPLE_RATE = 24000
DEFAULT_SPEED = 1.0
MIN_SPEED, MAX_SPEED = 0.8, 1.3

# polish(): Paradee peaks near 0.4 and pads ~170 ms of silence before each sentence.
TARGET_PEAK = 0.9        # louder, still no clipping
MAX_GAIN = 4.0           # never blow up near-silent audio
SILENCE_LEVEL = 0.01
LEAD_SECONDS = 0.06      # keep a little: Bluetooth headsets swallow the first syllable
TAIL_SECONDS = 0.10
FADE_SECONDS = 0.005     # no click where the silence was cut

# English names the G2P misreads, respelled in Thai. Each spelling was checked against
# the G2P's IPA output: loanword spellings like "วิชวล" / "แพด" get split into wrong
# syllables, so some entries use plainer spellings ("วิด ชัว", "แพ็ด").
# Longest first so "Visual Studio Code" wins over "Visual Studio". Case-insensitive, whole words.
PRONUNCIATIONS = {
    "Visual Studio Code": "วิด ชัว สตูดิโอ โค้ด",
    "Visual Studio": "วิด ชัว สตูดิโอ",
    "Notepad": "โน้ตแพ็ด",
    "OneNote": "วันโน้ต",
    "Chrome": "โครม",
    "ChatGPT": "แชตจีพีที",
    "AutoH": "ออโต้เอช",
    "DBeaver": "ดีบีเวอร์",
    "GitHub": "กิตฮับ",
}
_RESPELL = re.compile(
    r"(?<![A-Za-z])(" + "|".join(re.escape(name) for name in
                                 sorted(PRONUNCIATIONS, key=len, reverse=True)) + r")(?![A-Za-z])",
    re.IGNORECASE,
)
_RESPELL_LOOKUP = {name.lower(): thai for name, thai in PRONUNCIATIONS.items()}


class Synth(Protocol):
    def generate(self, text: str, speed: float):  # -> float32 mono numpy array at SAMPLE_RATE
        ...


class Player(Protocol):
    def play(self, audio, sample_rate: int) -> None: ...   # returns at once, plays in background
    def stop(self) -> None: ...


def parse_speed(value) -> float:
    """Setting text -> speed in [MIN_SPEED, MAX_SPEED]; bad values -> DEFAULT_SPEED."""
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return DEFAULT_SPEED
    if speed != speed:   # NaN
        return DEFAULT_SPEED
    return max(MIN_SPEED, min(MAX_SPEED, speed))


def respell(text: str) -> str:
    """"เปิด Notepad แล้วค่ะ" -> "เปิด โน้ตแพด แล้วค่ะ" (only names in PRONUNCIATIONS)."""
    return _RESPELL.sub(lambda m: _RESPELL_LOOKUP[m.group(1).lower()], text)


def polish(audio, sample_rate: int = SAMPLE_RATE):
    """Trim long leading/trailing silence, fade the cut edges, raise to TARGET_PEAK."""
    audio = np.asarray(audio, dtype=np.float32)
    loud = np.flatnonzero(np.abs(audio) > SILENCE_LEVEL)
    if loud.size == 0:
        return audio
    start = max(0, int(loud[0]) - int(LEAD_SECONDS * sample_rate))
    end = min(len(audio), int(loud[-1]) + 1 + int(TAIL_SECONDS * sample_rate))
    audio = audio[start:end].copy()
    fade = min(int(FADE_SECONDS * sample_rate), len(audio) // 2)
    if fade:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        audio[:fade] *= ramp
        audio[-fade:] *= ramp[::-1]
    peak = float(np.max(np.abs(audio)))
    if peak > 0:
        audio *= min(TARGET_PEAK / peak, MAX_GAIN)
    return audio


def read_settings() -> tuple[bool, float]:
    """(voice_reply on?, speed) from the settings table. Off when the DB cannot be read."""
    from config import database

    try:
        with database.connect() as conn:
            enabled = database.get_setting(conn, "voice_reply", "0") == "1"
            speed = parse_speed(database.get_setting(conn, "voice_reply_speed", str(DEFAULT_SPEED)))
    except sqlite3.Error:
        return False, DEFAULT_SPEED
    return enabled, speed


class ParadeeSynth:
    """MakHam Paradee: bundled 8 MB int8 ONNX model, female voice, 24 kHz. No download."""

    def __init__(self):
        _offline_environment()
        from pythaitts.pretrained.makham.paradee_tts import MakHamTTSParadee

        self._model = MakHamTTSParadee()
        self._lock = threading.Lock()

    def generate(self, text: str, speed: float):
        with self._lock:   # speed is a model attribute
            self._model.speed = speed
            return self._model.generate(respell(text))


def _offline_environment() -> None:
    """Before importing pythaitts: never reach Hugging Face, keep pythainlp out of the home folder."""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    if not os.environ.get("PYTHAINLP_DATA") and not os.environ.get("PYTHAINLP_DATA_DIR"):
        from config.get_base_dir import get_user_data_dir

        os.environ["PYTHAINLP_DATA"] = os.path.join(get_user_data_dir(), "pythainlp-data")


class SoundDevicePlayer:
    def play(self, audio, sample_rate: int) -> None:
        import sounddevice

        sounddevice.play(audio, sample_rate)

    def stop(self) -> None:
        import sounddevice

        sounddevice.stop()


def _default_log(message: str, level: str = "WARN") -> None:
    from core.logger import write_log

    write_log(message, level)


class Speaker:
    """Speaks short replies. Inject `synth_factory` / `player` / `settings` in tests."""

    def __init__(
        self,
        synth_factory: Callable[[], Synth] | None = None,
        player: Player | None = None,
        settings: Callable[[], tuple[bool, float]] | None = None,
        log: Callable[[str, str], None] | None = None,
    ):
        self._synth_factory = synth_factory or ParadeeSynth
        self._player = player or SoundDevicePlayer()
        self._settings = settings or read_settings
        self._log = log or _default_log
        self._synth: Synth | None = None
        self._error: str | None = None
        self._enabled, self._speed = False, DEFAULT_SPEED
        self._cond = threading.Condition()
        self._pending: tuple[str, float] | None = None
        self._generation = 0          # bumped by speak() / stop(): older audio is dropped
        self._closed = False
        self._play_failed = False     # log the device error once, not every sentence
        self._worker: threading.Thread | None = None
        self._loader: threading.Thread | None = None
        self.reload()

    # ------------------------------------------------------------ state

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def ready(self) -> bool:
        return self._synth is not None

    @property
    def loading(self) -> bool:
        return self._loader is not None and self._loader.is_alive()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def speed(self) -> float:
        return self._speed

    def reload(self) -> None:
        """Re-read voice_reply / voice_reply_speed (after Voice Settings are saved)."""
        try:
            enabled, speed = self._settings()
        except Exception as exc:   # a bad reader must not break the app
            self._log(f"Voice reply settings unreadable: {exc}", "WARN")
            enabled, speed = False, DEFAULT_SPEED
        self._enabled, self._speed = bool(enabled), parse_speed(speed)
        if not self._enabled:
            self.stop()

    # ------------------------------------------------------------ loading

    def warm_up(self) -> threading.Thread:
        """Load the model in the background (~2 s). `error` is set if it cannot load.

        Loads once: later calls return the same thread (already finished when loaded).
        """
        with self._cond:
            if self._loader is not None:
                return self._loader

            def run():
                try:
                    synth = self._synth_factory()
                except Exception as exc:   # missing package / model file / onnxruntime problem
                    self._error = f"โหลดเสียงพูดไม่ได้: {exc}"
                    return
                self._synth = synth
            self._loader = threading.Thread(target=run, name="speaker-warmup", daemon=True)
            self._loader.start()
            return self._loader

    # ------------------------------------------------------------ speaking

    def speak(self, text: str, force: bool = False, speed: float | None = None) -> bool:
        """Say `text` in the background, replacing anything still being said.

        `force` ignores the on/off setting (the "ทดลองฟัง" button). Returns False
        when nothing will be said (off, not loaded yet, failed to load, empty text).
        """
        text = (text or "").strip()
        if not text or not self.ready or self._closed or not (self._enabled or force):
            return False
        with self._cond:   # play() also runs under this lock: the old sentence stops first
            self._generation += 1
            self._pending = (text, parse_speed(self._speed if speed is None else speed))
            self._stop_player()
            self._ensure_worker()
            self._cond.notify()
        return True

    def stop(self) -> None:
        """Silence now: drop the pending sentence and stop playback. Safe to call any time."""
        with self._cond:
            self._generation += 1
            self._pending = None
            self._stop_player()

    def shutdown(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify()
        self.stop()
        if self._worker is not None:
            self._worker.join(timeout=1)

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, name="speaker", daemon=True)
            self._worker.start()

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                (text, speed), self._pending = self._pending, None
                generation = self._generation
            try:
                audio = polish(self._synth.generate(text, speed))
            except Exception as exc:   # e.g. text too long for the model
                self._log(f"Voice reply synth error: {exc}", "WARN")
                continue
            with self._cond:
                if generation != self._generation or self._closed or audio is None or len(audio) == 0:
                    continue   # replaced or stopped while generating
                try:
                    self._player.play(audio, SAMPLE_RATE)
                    self._play_failed = False
                except Exception as exc:   # no speaker, device busy
                    if not self._play_failed:
                        self._log(f"Voice reply cannot play: {exc}", "WARN")
                    self._play_failed = True

    def _stop_player(self) -> None:
        try:
            self._player.stop()
        except Exception:
            pass
