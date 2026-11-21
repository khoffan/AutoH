"""Small windows for voice commands: toast, yes/no confirm, pick-from-list.

Confirm and pick block (wait_window) on the Tk thread and always end: no answer
before the timeout counts as "no" / "none", so nothing runs without the user.
With voice reply on (v2.2.1) each window says its question once when it opens.
"""
from __future__ import annotations

import customtkinter as ctk
from ui.theme import APP_THEME
from voice import replies
from voice.answers import is_cancel, pick_index, yes_no

CONFIRM_TIMEOUT_S = 8
PICK_TIMEOUT_S = 15
_MARGIN = 24


def _place_bottom_right(window, width, height):
    window.update_idletasks()
    x = window.winfo_screenwidth() - width - _MARGIN
    y = window.winfo_screenheight() - height - _MARGIN * 3
    window.geometry(f"{width}x{height}+{x}+{y}")


class Toast(ctk.CTkToplevel):
    """Bottom-right status line ("กำลังฟัง...", result). Reused between commands."""

    def __init__(self, master):
        super().__init__(master, fg_color=APP_THEME["surface"])
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self._label = ctk.CTkLabel(self, text="", wraplength=340, justify="left",
                                   font=ctk.CTkFont(size=14), text_color=APP_THEME["text"])
        self._label.pack(expand=True, fill="both", padx=16, pady=12)
        self._hide_job = None
        _place_bottom_right(self, 380, 72)
        self.withdraw()

    def show(self, text: str, hide_after_ms: int | None = 3500):
        if self._hide_job is not None:
            self.after_cancel(self._hide_job)
            self._hide_job = None
        self._label.configure(text=text)
        self.deiconify()
        self.lift()
        if hide_after_ms:
            self._hide_job = self.after(hide_after_ms, self.withdraw)


class _Dialog(ctk.CTkToplevel):
    """`voice`: the VoiceAssistant. While the window is open, holding the voice key
    records an answer that goes to `on_voice(text)` (set by each ask_* function)."""

    def __init__(self, master, title: str, timeout_s: int, height: int, voice=None):
        super().__init__(master, fg_color=APP_THEME["surface"])
        self._voice = voice
        self.on_voice = None
        self.title(title)
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.result = None
        self._remaining = timeout_s
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda _e: self.cancel())
        _place_bottom_right(self, 400, height)
        self._timer = ctk.CTkLabel(self, text="", font=ctk.CTkFont(size=12),
                                   text_color=APP_THEME["text_muted"])
        self._hint = ctk.CTkLabel(self, text="", font=ctk.CTkFont(size=12),
                                  text_color=APP_THEME["text_muted"])

    def _tick(self):
        if not self.winfo_exists():        # answered or closed: the pending timer just stops
            return
        if self._remaining <= 0:
            self.cancel()
            return
        self._timer.configure(text=f"ยกเลิกอัตโนมัติใน {self._remaining} วินาที (Esc)")
        self._remaining -= 1
        self.after(1000, self._tick)

    def run(self, voice_hint: str = "", spoken: str = ""):
        """`spoken`: said once when the window opens; cut off when it closes."""
        self._timer.pack(side="bottom", pady=(0, 10))
        listening = self._voice is not None and self.on_voice is not None
        if listening:
            self._hint.configure(text=f"🎙 หรือกดปุ่มเสียงค้างแล้วพูด {voice_hint}")
            self._hint.pack(side="bottom", pady=(0, 2))
            self._voice.answer = self.on_voice
        self._tick()
        self.lift()
        self.focus_force()
        self.grab_set()
        say = getattr(self._voice, "say", None)
        if say is not None and spoken:
            say(spoken)
        try:
            self.wait_window()
        finally:
            if listening and self._voice.answer is self.on_voice:
                self._voice.answer = None
            if say is not None and spoken:
                self._voice.stop_speaking()
        return self.result

    def not_understood(self, text: str):
        self._hint.configure(text=f"ไม่เข้าใจ \"{text}\" — ลองพูดอีกครั้ง", text_color=APP_THEME["danger"])

    def choose(self, value):
        self.result = value
        self.destroy()

    def cancel(self):
        self.result = None
        self.destroy()


def ask_confirm(master, question: str, timeout_s: int = CONFIRM_TIMEOUT_S, voice=None) -> bool:
    dialog = _Dialog(master, "AutoH", timeout_s, height=175 if voice else 150, voice=voice)

    def on_voice(text):
        answer = yes_no(text)
        if answer is None:
            dialog.not_understood(text)
        elif answer:
            dialog.choose(True)
        else:
            dialog.cancel()
    dialog.on_voice = on_voice
    ctk.CTkLabel(dialog, text=question, wraplength=360, font=ctk.CTkFont(size=15, weight="bold"),
                 text_color=APP_THEME["text"]).pack(padx=16, pady=(16, 10))
    row = ctk.CTkFrame(dialog, fg_color="transparent")
    row.pack(fill="x", padx=16)
    ctk.CTkButton(row, text="ใช่ (Enter)", command=lambda: dialog.choose(True),
                  fg_color=APP_THEME["primary"], hover_color=APP_THEME["primary_hover"]
                  ).pack(side="left", expand=True, fill="x", padx=(0, 6))
    ctk.CTkButton(row, text="ไม่ใช่", command=dialog.cancel, fg_color=APP_THEME["surface_alt"],
                  text_color=APP_THEME["text"], hover_color=APP_THEME["panel_border"]
                  ).pack(side="left", expand=True, fill="x", padx=(6, 0))
    dialog.bind("<Return>", lambda _e: dialog.choose(True))
    return dialog.run("\"ใช่\" / \"ไม่\"", replies.confirm_text(question)) is True


class _Countdown(_Dialog):
    """Opposite default of _Dialog: when time runs out the action GOES AHEAD.

    Shown only after the user already said yes (shutdown / restart). Cancel, Esc or
    closing the window stops it. If AutoH exits meanwhile, nothing runs.
    """

    def __init__(self, master, label: str, seconds: int, voice=None):
        super().__init__(master, "AutoH", seconds, height=185 if voice else 160, voice=voice)
        self._label = label
        self.on_voice = lambda text: self.cancel() if is_cancel(text) else self.not_understood(text)

    def _tick(self):
        if not self.winfo_exists():        # answered or closed: the pending timer just stops
            return
        if self._remaining <= 0:
            self.choose(True)
            return
        self._timer.configure(text=f"{self._label}ใน {self._remaining} วินาที")
        self._remaining -= 1
        self.after(1000, self._tick)


def ask_countdown(master, label: str, seconds: int, voice=None) -> bool:
    """True = time ran out, go ahead. False = cancelled."""
    dialog = _Countdown(master, label, seconds, voice=voice)
    ctk.CTkLabel(dialog, text=f"⏳ กำลังจะ{label}", wraplength=360,
                 font=ctk.CTkFont(size=15, weight="bold"), text_color=APP_THEME["text"]
                 ).pack(padx=16, pady=(16, 10))
    ctk.CTkButton(dialog, text="ยกเลิก (Esc)", command=dialog.cancel,
                  fg_color=APP_THEME["danger"], hover_color=APP_THEME["danger_hover"],
                  text_color=APP_THEME["danger_text"]).pack(fill="x", padx=16)
    dialog._timer.configure(font=ctk.CTkFont(size=14, weight="bold"), text_color=APP_THEME["danger"])
    return dialog.run("\"ยกเลิก\"", replies.countdown_text(label, seconds)) is True


def ask_pick(master, heard: str, options: list[tuple[str, str, float]],
             timeout_s: int = PICK_TIMEOUT_S, voice=None) -> tuple[str, str] | None:
    """options: [(kind, name, score)]. Returns (kind, name) or None."""
    dialog = _Dialog(master, "AutoH", timeout_s, height=(135 if voice else 110) + 44 * len(options),
                     voice=voice)

    def on_voice(text):
        if is_cancel(text):
            dialog.cancel()
            return
        index = pick_index(text, [name for _kind, name, _s in options])
        if index is None:
            dialog.not_understood(text)
        else:
            dialog.choose(options[index][:2])
    dialog.on_voice = on_voice
    ctk.CTkLabel(dialog, text=f"\"{heard}\" หมายถึงอันไหน?", wraplength=360,
                 font=ctk.CTkFont(size=15, weight="bold"), text_color=APP_THEME["text"]
                 ).pack(padx=16, pady=(16, 8))
    labels = {"app": "โปรแกรม", "site": "เว็บ", "mode": "โหมด"}
    fallbacks = {"web_search": "🔎 ค้นหา \"{}\" ใน Google", "play_music": "▶ เล่น \"{}\" บน YouTube"}
    for n, (kind, name, _score) in enumerate(options, 1):
        text = (f"{n}. " + fallbacks[kind].format(name)) if kind in fallbacks \
            else f"{n}. {name}  ({labels.get(kind, kind)})"
        ctk.CTkButton(dialog, text=text, anchor="w",
                      command=lambda k=kind, v=name: dialog.choose((k, v)),
                      fg_color=APP_THEME["surface_alt"], text_color=APP_THEME["text"],
                      hover_color=APP_THEME["selection"]).pack(fill="x", padx=16, pady=3)
        dialog.bind(str(n), lambda _e, k=kind, v=name: dialog.choose((k, v)))
    return dialog.run("เลขข้อ เช่น \"สอง\" หรือ \"ยกเลิก\"", replies.pick_text(heard, options))
