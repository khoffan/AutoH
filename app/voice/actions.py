"""Action registry shared by the rule parser (v2.0) and the LLM interpreter (v2.1).

Every action the app can perform is declared here once. Nothing outside this
registry can be executed from voice input.
"""
from __future__ import annotations

import webbrowser
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable
from urllib.parse import quote_plus


class Risk(str, Enum):
    SAFE = "safe"            # run without asking (if the name match is confident)
    CONFIRM = "confirm"      # always ask first
    CRITICAL = "critical"    # ask first + cancellable countdown (v2.1)


@dataclass
class Action:
    name: str
    args: dict = field(default_factory=dict)
    confidence: float = 1.0   # < 1.0 when the verb itself was guessed (fuzzy), see intents


@dataclass
class ActionContext:
    """Everything handlers and the resolver may use. Side effects are injectable for tests."""

    apps: dict[str, str]                       # app name -> path (app_index)
    modes: dict[str, dict]                     # from load_config()["modes"]
    aliases: dict[str, tuple[str, str]]        # spoken alias -> (target, kind)
    sites: dict[str, str] = field(default_factory=lambda: dict(SITES))
    open_app: Callable[[str, str], None] | None = None   # (path, name)
    open_url: Callable[[str], None] = webbrowser.open
    run_mode: Callable[[str], None] | None = None
    open_path: Callable[[str], None] | None = None   # folders and ms-settings: URIs; os.startfile
    find_video: Callable[[str], str | None] | None = None   # query -> YouTube video id; default: web
    system: object | None = None               # voice.system.SystemControl or a fake; default: real
    disabled: set[str] = field(default_factory=set)   # action names the user turned off (v2.1)
    usage: dict[str, int] = field(default_factory=dict)  # target name -> times used (v2.2)

    def control(self):
        if self.system is None:
            from voice import system

            self.system = system.default()
        return self.system


def _startfile(target: str) -> None:
    import os

    os.startfile(target)


@dataclass(frozen=True)
class ActionSpec:
    name: str
    description: str
    params: dict                     # JSON-schema "properties"
    required: tuple[str, ...]
    risk: Risk
    handler: Callable[[dict, ActionContext], str]


SITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "facebook": "https://www.facebook.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
}

YOUTUBE_SEARCH = "https://www.youtube.com/results?search_query="
YOUTUBE_WATCH = "https://www.youtube.com/watch?v="


def find_first_video(query: str, timeout: float = 4.0) -> str | None:
    """First regular video (not ad/short) on YouTube's search page, or None.

    No API key: reads the same page a browser gets. Any failure (offline, page
    format changed) returns None and the caller falls back to the search page.
    """
    import re
    import urllib.request

    request = urllib.request.Request(YOUTUBE_SEARCH + quote_plus(query), headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Accept-Language": "th,en;q=0.8",
    })
    patterns = [  # most specific first; ads (adSlotRenderer) and Shorts (reel*) never match
        r'"videoRenderer":\{"videoId":"([\w-]{11})"',
        r'"contentId":"([\w-]{11})","contentType":"LOCKUP_CONTENT_TYPE_VIDEO"',
        r'"url":"/watch\?v=([\w-]{11})"',
    ]
    for _attempt in range(2):             # one retry: the first request occasionally fails
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                html = response.read(3_000_000).decode("utf-8", "replace")
        except Exception:
            continue
        for pattern in patterns:
            match = re.search(pattern, html)
            if match:
                return match.group(1)
    return None

# Spoken folder name -> Windows known folder. Paths come from the shell API
# (handles OneDrive redirection), never from what was said.
FOLDERS = {
    "desktop": "Desktop", "เดสก์ท็อป": "Desktop", "เดสท็อป": "Desktop",
    "documents": "Documents", "เอกสาร": "Documents",
    "downloads": "Downloads", "ดาวน์โหลด": "Downloads",
    "pictures": "Pictures", "รูปภาพ": "Pictures", "รูป": "Pictures",
    "music": "Music", "เพลง": "Music",
    "videos": "Videos", "วิดีโอ": "Videos", "วีดีโอ": "Videos",
}
_KNOWN_FOLDER_IDS = {
    "Desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "Documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "Pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "Music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "Videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}

# Spoken settings page -> fixed ms-settings: URI (whitelist).
SETTINGS = {
    "home": "ms-settings:", "หน้าหลัก": "ms-settings:",
    "wifi": "ms-settings:network-wifi", "ไวไฟ": "ms-settings:network-wifi",
    "network": "ms-settings:network-status", "เครือข่าย": "ms-settings:network-status",
    "อินเทอร์เน็ต": "ms-settings:network-status", "เน็ต": "ms-settings:network-status",
    "bluetooth": "ms-settings:bluetooth", "บลูทูธ": "ms-settings:bluetooth",
    "sound": "ms-settings:sound", "เสียง": "ms-settings:sound",
    "display": "ms-settings:display", "หน้าจอ": "ms-settings:display", "จอ": "ms-settings:display",
    "battery": "ms-settings:batterysaver", "แบตเตอรี่": "ms-settings:batterysaver",
    "แบต": "ms-settings:batterysaver",
    "update": "ms-settings:windowsupdate", "อัปเดต": "ms-settings:windowsupdate",
    "อัพเดท": "ms-settings:windowsupdate", "อัพเดต": "ms-settings:windowsupdate",
    "apps": "ms-settings:appsfeatures", "แอป": "ms-settings:appsfeatures",
    "แอพ": "ms-settings:appsfeatures",
    "microphone": "ms-settings:privacy-microphone", "ไมโครโฟน": "ms-settings:privacy-microphone",
    "ไมค์": "ms-settings:privacy-microphone",
    "mouse": "ms-settings:mousetouchpad", "เมาส์": "ms-settings:mousetouchpad",
    "keyboard": "ms-settings:keyboard", "คีย์บอร์ด": "ms-settings:keyboard",
    "language": "ms-settings:regionlanguage", "ภาษา": "ms-settings:regionlanguage",
}


def known_folder_path(folder: str) -> str:
    """Real path of a Windows known folder ("Downloads"), with a home-dir fallback."""
    import os

    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        guid = uuid.UUID(_KNOWN_FOLDER_IDS[folder])
        buf = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref((ctypes.c_byte * 16).from_buffer_copy(guid.bytes_le)), 0, None, ctypes.byref(buf)
        )
        if hr == 0 and buf.value:
            path = buf.value
            ctypes.windll.ole32.CoTaskMemFree(buf)
            return path
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), folder)

REGISTRY: dict[str, ActionSpec] = {}


def register(spec: ActionSpec) -> None:
    REGISTRY[spec.name] = spec


def tool_definitions() -> list[dict]:
    """Registry as LLM tool definitions (v2.1)."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "input_schema": {
                "type": "object",
                "properties": spec.params,
                "required": list(spec.required),
            },
        }
        for spec in REGISTRY.values()
    ]


# ---------------------------------------------------------------- handlers
# Handlers receive args already resolved by validate.resolve() (canonical names, real paths).

def _open_app(args: dict, ctx: ActionContext) -> str:
    if ctx.open_app is None:
        # Like clicking the icon: focus if running, launch if not (modes use safe_open_app).
        from core.launcher import open_or_focus

        how = open_or_focus(args["path"], args["name"])
        return f"{how} app {args['name']}"
    ctx.open_app(args["path"], args["name"])
    return f"opened app {args['name']}"


def _open_url(args: dict, ctx: ActionContext) -> str:
    ctx.open_url(args["url"])
    return f"opened {args['url']}"


def _web_search(args: dict, ctx: ActionContext) -> str:
    ctx.open_url("https://www.google.com/search?q=" + quote_plus(args["query"]))
    return f"searched {args['query']}"


def _run_mode(args: dict, ctx: ActionContext) -> str:
    if ctx.run_mode is None:
        raise RuntimeError("run_mode is not available")
    ctx.run_mode(args["name"])
    return f"ran mode {args['name']}"


_NAME = {"name": {"type": "string", "description": "Name as the user said it."}}

register(ActionSpec(
    "open_app", "Open an installed program by name.", _NAME, ("name",), Risk.SAFE, _open_app,
))
register(ActionSpec(
    "open_url", "Open a known website by name (e.g. youtube, gmail).",
    {"site": {"type": "string", "description": "Website name."}}, ("site",), Risk.SAFE, _open_url,
))
register(ActionSpec(
    "web_search", "Search the web in the default browser.",
    {"query": {"type": "string", "description": "Search text."}}, ("query",), Risk.SAFE, _web_search,
))
register(ActionSpec(
    "run_mode", "Run a saved AutoH mode (opens its apps and URLs).", _NAME, ("name",), Risk.SAFE,
    _run_mode,
))


def _play_music(args: dict, ctx: ActionContext) -> str:
    video_id = (ctx.find_video or find_first_video)(args["query"])
    if video_id:
        ctx.open_url(YOUTUBE_WATCH + video_id)          # video page autoplays
        return f"playing {args['query']} on YouTube"
    ctx.open_url(YOUTUBE_SEARCH + quote_plus(args["query"]))
    return f"searched {args['query']} on YouTube (no video found)"


def _open_folder(args: dict, ctx: ActionContext) -> str:
    (ctx.open_path or _startfile)(args["path"])
    return f"opened folder {args['name']}"


def _open_settings(args: dict, ctx: ActionContext) -> str:
    (ctx.open_path or _startfile)(args["uri"])
    return f"opened settings {args['page']}"


register(ActionSpec(
    "play_music", "Play a song or artist (first YouTube result, autoplay).",
    {"query": {"type": "string", "description": "Song, artist or genre."}}, ("query",), Risk.SAFE,
    _play_music,
))
register(ActionSpec(
    "open_folder", "Open a standard folder: desktop, documents, downloads, pictures, music, videos.",
    _NAME, ("name",), Risk.SAFE, _open_folder,
))
register(ActionSpec(
    "open_settings", "Open a Windows Settings page (wifi, bluetooth, sound, display, ...).",
    {"page": {"type": "string", "description": "Settings page name."}}, ("page",), Risk.SAFE,
    _open_settings,
))


# ---------------------------------------------------------------- system actions (v2.1)
# Actions the user can turn off in Voice Settings (setting "disabled_actions"), with their labels.
SYSTEM_ACTION_LABELS = {
    "close_app": "ปิดโปรแกรม",
    "set_volume": "ปรับระดับเสียง",
    "media": "ควบคุมเพลง (หยุด / เล่นต่อ / ถัดไป)",
    "set_brightness": "ปรับความสว่างจอ",
    "mute": "ปิด / เปิดเสียง",
    "lock_screen": "ล็อกเครื่อง",
    "sleep": "พักเครื่อง (sleep)",
    "shutdown": "ปิดเครื่อง",
    "restart": "รีสตาร์ทเครื่อง",
}
VOLUME_STEP = 10          # "เพิ่มเสียง" without a number


def _close_app(args: dict, ctx: ActionContext) -> str:
    pids = ctx.control().running_pids(args["path"], args["name"])   # fresh: the app may have exited
    if not pids:
        return f"{args['name']} ไม่ได้เปิดอยู่แล้ว"
    count = ctx.control().close_windows(pids)
    if count == 0 and args["path"].lower().startswith("shell:appsfolder\\"):
        count = ctx.control().close_frame_windows(args["name"])   # Calculator & co. (v2.2)
    if count == 0:
        return f"{args['name']} ไม่มีหน้าต่างให้ปิด (อาจทำงานอยู่ใน tray)"
    return f"closed {args['name']} ({count} window{'s' if count > 1 else ''})"


def _set_volume(args: dict, ctx: ActionContext) -> str:
    system = ctx.control()
    if "level" in args:
        level = args["level"]
    else:
        level = system.get_volume() + args["delta"]
    level = max(0, min(100, level))
    system.set_volume(level)
    return f"volume {level}%"


def _set_brightness(args: dict, ctx: ActionContext) -> str:
    system = ctx.control()
    level = args["level"] if "level" in args else system.get_brightness() + args["delta"]
    level = max(0, min(100, level))
    system.set_brightness(level)
    return f"brightness {level}%"


def _mute(args: dict, ctx: ActionContext) -> str:
    ctx.control().set_mute(args["on"])
    return "muted" if args["on"] else "unmuted"


MEDIA_LABELS = {"play_pause": "หยุด / เล่นเพลงต่อ", "next": "เพลงถัดไป", "previous": "เพลงก่อนหน้า",
                "stop": "หยุดเพลง"}


def _media(args: dict, ctx: ActionContext) -> str:
    ctx.control().media(args["key"])
    return f"media {args['key']}"


def _lock_screen(args: dict, ctx: ActionContext) -> str:
    ctx.control().lock()
    return "locked"


def _sleep(args: dict, ctx: ActionContext) -> str:
    ctx.control().sleep()
    return "sleeping"


def _shutdown(args: dict, ctx: ActionContext) -> str:
    ctx.control().shutdown()
    return "shutting down"


def _restart(args: dict, ctx: ActionContext) -> str:
    ctx.control().restart()
    return "restarting"


register(ActionSpec(
    "close_app", "Close an open program by name (asks the user first; never force-kills).",
    _NAME, ("name",), Risk.CONFIRM, _close_app,
))
register(ActionSpec(
    "set_volume", "Set the speaker volume to a level (0-100) or change it by a delta (-100..100). "
    "Give exactly one of level or delta.",
    {"level": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Volume percent."},
     "delta": {"type": "integer", "minimum": -100, "maximum": 100, "description": "Change in percent."}},
    (), Risk.SAFE, _set_volume,
))
register(ActionSpec(
    "set_brightness", "Set the built-in screen brightness to a level (0-100) or change it by a "
    "delta (-100..100). Give exactly one of level or delta.",
    {"level": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Brightness percent."},
     "delta": {"type": "integer", "minimum": -100, "maximum": 100, "description": "Change in percent."}},
    (), Risk.SAFE, _set_brightness,
))
register(ActionSpec(
    "mute", "Mute (on=true) or unmute (on=false) the speakers.",
    {"on": {"type": "boolean", "description": "true = mute, false = unmute."}}, ("on",), Risk.SAFE, _mute,
))
register(ActionSpec(
    "media", "Control the playing music or video: play_pause, next, previous, stop.",
    {"key": {"type": "string", "enum": list(MEDIA_LABELS), "description": "Media key."}},
    ("key",), Risk.SAFE, _media,
))
register(ActionSpec("lock_screen", "Lock the computer (Windows+L).", {}, (), Risk.SAFE, _lock_screen))
register(ActionSpec("sleep", "Put the computer to sleep (asks first).", {}, (), Risk.CONFIRM, _sleep))
register(ActionSpec(
    "shutdown", "Shut down the computer (asks first, then a cancellable countdown).",
    {}, (), Risk.CRITICAL, _shutdown,
))
register(ActionSpec(
    "restart", "Restart the computer (asks first, then a cancellable countdown).",
    {}, (), Risk.CRITICAL, _restart,
))
