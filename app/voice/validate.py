"""Check and resolve an Action before it runs (shared by rules and LLM).

- Only registry actions, only declared string args.
- Names are mapped to known targets (app index / sites / modes); callers can
  never supply a path or arbitrary URL.
"""
from __future__ import annotations

from dataclasses import dataclass

from voice.actions import (
    FOLDERS, REGISTRY, SETTINGS, SYSTEM_ACTION_LABELS, Action, ActionContext, ActionSpec, Risk,
    known_folder_path,
)
from voice.matching import best_match, score

AUTO_THRESHOLD = 0.85   # at or above: run without asking (SAFE actions)
ASK_THRESHOLD = 0.6     # between: ask "did you mean X?"; below: reject
MAX_ARG_LENGTH = 200


class Rejected(Exception):
    """Action cannot run. Message is shown to the user.

    `term` is set when a spoken name matched nothing, or matched several targets
    equally well (`choices` = their names), so the UI can offer suggest(term).
    """

    def __init__(self, message: str, term: str | None = None, choices: list[str] | None = None):
        super().__init__(message)
        self.term = term
        self.choices = choices or []


@dataclass
class Resolved:
    action: Action          # args resolved: canonical names, real path/url
    spec: ActionSpec
    score: float            # min(verb confidence, target match)
    label: str              # human readable, for confirm dialogs and logs
    heard: str = ""         # target as spoken, before resolution ("ร้าย"); "" for searches
    match: float = 1.0      # name-match score alone (score also includes verb confidence)

    @property
    def needs_confirm(self) -> bool:
        return self.spec.risk != Risk.SAFE or self.score < AUTO_THRESHOLD

    @property
    def kind(self) -> str | None:
        """Alias kind of the resolved target, or None (search)."""
        return {"open_app": "app", "open_url": "site", "run_mode": "mode",
                "close_app": "app"}.get(self.action.name)

    @property
    def target(self) -> str | None:
        return self.action.args.get("name") or self.action.args.get("site")


def resolve(action: Action, ctx: ActionContext) -> Resolved:
    spec = REGISTRY.get(action.name)
    if spec is None:
        raise Rejected(f"Unknown action: {action.name}")
    if spec.name in ctx.disabled:
        label = SYSTEM_ACTION_LABELS.get(spec.name, spec.name)
        raise Rejected(f"คำสั่ง \"{label}\" ถูกปิดใช้ไว้ใน Voice Settings")
    args = _check_args(action.args, spec)

    if spec.name == "web_search":
        resolved = Resolved(Action("web_search", {"query": args["query"]}), spec, 1.0,
                            f"ค้นหา \"{args['query']}\"")
    elif spec.name == "open_url":
        resolved = _resolve_target(args["site"], ctx, kinds=("site",))
    elif spec.name == "run_mode":
        resolved = _resolve_target(args["name"], ctx, kinds=("mode",))
    elif spec.name == "open_app":
        # "เปิด X" may also mean a site or a mode; pick the best match, apps win ties.
        resolved = _resolve_target(args["name"], ctx, kinds=("app", "site", "mode"))
    elif spec.name == "play_music":
        resolved = Resolved(Action("play_music", {"query": args["query"]}), spec, 1.0,
                            f"เล่น \"{args['query']}\" บน YouTube")
    elif spec.name == "open_folder":
        key, s = _match_fixed(args["name"], FOLDERS, "โฟลเดอร์")
        folder = FOLDERS[key]
        resolved = Resolved(Action("open_folder", {"name": folder, "path": known_folder_path(folder)}),
                            spec, s, f"เปิดโฟลเดอร์ {folder}")
    elif spec.name == "open_settings":
        key, s = _match_fixed(args["page"], SETTINGS, "หน้าตั้งค่า")
        resolved = Resolved(Action("open_settings", {"page": key, "uri": SETTINGS[key]}),
                            spec, s, f"เปิดตั้งค่า {key}")
    elif spec.name in _SYSTEM_RESOLVERS:
        resolved = _SYSTEM_RESOLVERS[spec.name](args, spec, ctx)
    else:
        raise Rejected(f"No resolver for action: {spec.name}")

    # A guessed verb lowers trust in the whole command.
    resolved.score = min(resolved.score, action.confidence)
    return resolved


FIXED_MIN = 0.75   # folder/settings names are short and few: weak guesses are noise


def _match_fixed(term: str, table: dict, what: str) -> tuple[str, float]:
    """Match against a fixed whitelist (folders, settings pages)."""
    key, s = best_match(term, table)
    if key is None or s < FIXED_MIN:
        raise Rejected(f"ไม่รู้จัก{what} \"{term}\"")
    return key, s


def suggest(term: str, ctx: ActionContext, limit: int = 5, minimum: float = 0.3):
    """Closest targets for a "did you mean...?" picker: [(kind, name, score)], best first."""
    from voice.matching import score

    pools = {"app": ctx.apps, "site": ctx.sites, "mode": ctx.modes}
    ranked = sorted(
        ((kind, name, score(term, name)) for kind, pool in pools.items() for name in pool),
        key=lambda item: item[2], reverse=True,
    )
    return [item for item in ranked if item[2] >= minimum][:limit]


def _check_args(args, spec: ActionSpec) -> dict:
    """Only declared args, each of its declared JSON type (string by default), within range."""
    if not isinstance(args, dict):
        raise Rejected("Arguments must be an object.")
    unknown = set(args) - set(spec.params)
    if unknown:
        raise Rejected(f"Unexpected arguments: {', '.join(sorted(unknown))}")
    clean = {}
    for key, value in args.items():
        schema = spec.params[key]
        kind = schema.get("type", "string")
        if kind == "integer":
            clean[key] = _check_int(key, value, schema)
        elif kind == "boolean":
            if not isinstance(value, bool):
                raise Rejected(f"'{key}' must be true or false.")
            clean[key] = value
        else:
            if not isinstance(value, str) or not value.strip():
                raise Rejected(f"'{key}' must be non-empty text.")
            if len(value) > MAX_ARG_LENGTH:
                raise Rejected(f"'{key}' is too long.")
            clean[key] = value.strip()
    missing = [k for k in spec.required if k not in clean]
    if missing:
        raise Rejected(f"Missing: {', '.join(missing)}")
    return clean


def _check_int(key: str, value, schema: dict) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Rejected(f"'{key}' must be a whole number.")
    low, high = schema.get("minimum"), schema.get("maximum")
    if (low is not None and value < low) or (high is not None and value > high):
        raise Rejected(f"'{key}' must be between {low} and {high}.")
    return value


# ---------------------------------------------------------------- system actions (v2.1)

def _resolve_close_app(args: dict, spec: ActionSpec, ctx: ActionContext) -> Resolved:
    try:
        found = _resolve_target(args["name"], ctx, kinds=("app",))
    except Rejected as exc:
        # No picker here: "search it on Google" makes no sense for closing.
        if exc.choices:
            raise Rejected(f"ไม่แน่ใจว่าจะปิดอันไหน: {' / '.join(exc.choices[:3])} — พูดชื่อให้ชัดขึ้น") from None
        raise Rejected(f"ไม่พบโปรแกรม \"{args['name']}\"") from None
    name, path = found.action.args["name"], found.action.args["path"]
    if not ctx.control().running_pids(path, name):
        raise Rejected(f"{name} ไม่ได้เปิดอยู่")
    return Resolved(Action("close_app", {"name": name, "path": path}), spec, found.score,
                    f"ปิดโปรแกรม {name}", heard=found.heard, match=found.match)


def _resolve_level(args: dict, spec: ActionSpec, ctx: ActionContext) -> Resolved:
    """set_volume / set_brightness: exactly one of level or delta."""
    what = "เสียง" if spec.name == "set_volume" else "ความสว่าง"
    if ("level" in args) == ("delta" in args):
        raise Rejected(f"ระบุระดับ{what} หรือจำนวนที่จะเพิ่ม/ลด อย่างใดอย่างหนึ่ง")
    if "level" in args:
        label = f"ตั้ง{what}เป็น {args['level']}%"
    elif args["delta"] == 0:
        raise Rejected(f"ไม่ได้บอกว่าจะเพิ่มหรือลด{what}เท่าไร")
    else:
        label = f"{'เพิ่ม' if args['delta'] > 0 else 'ลด'}{what} {abs(args['delta'])}%"
    return Resolved(Action(spec.name, args), spec, 1.0, label)


_FIXED_LABELS = {
    "lock_screen": "ล็อกเครื่อง",
    "sleep": "พักเครื่อง (sleep)",
    "shutdown": "ปิดเครื่อง",
    "restart": "รีสตาร์ทเครื่อง",
}


def _resolve_fixed(args: dict, spec: ActionSpec, ctx: ActionContext) -> Resolved:
    return Resolved(Action(spec.name, {}), spec, 1.0, _FIXED_LABELS[spec.name])


def _resolve_media(args: dict, spec: ActionSpec, ctx: ActionContext) -> Resolved:
    from voice.actions import MEDIA_LABELS

    if args["key"] not in MEDIA_LABELS:
        raise Rejected(f"ไม่รู้จักปุ่มเพลง \"{args['key']}\"")
    return Resolved(Action("media", args), spec, 1.0, MEDIA_LABELS[args["key"]])


def _resolve_mute(args: dict, spec: ActionSpec, ctx: ActionContext) -> Resolved:
    return Resolved(Action("mute", args), spec, 1.0, "ปิดเสียง" if args["on"] else "เปิดเสียง")


_SYSTEM_RESOLVERS = {
    "close_app": _resolve_close_app,
    "set_volume": _resolve_level,
    "set_brightness": _resolve_level,
    "mute": _resolve_mute,
    "media": _resolve_media,
    **{name: _resolve_fixed for name in _FIXED_LABELS},
}


AMBIGUOUS_MARGIN = 0.05   # runner-up this close to the best (non-exact) match -> let the user pick


def _same_key(name: str) -> str:
    """'Zoom Workplace (64-bit)' and 'Zoom Workplace' are the same program; 'claude' site = app."""
    from voice.matching import core_name, normalize

    return normalize(core_name(name)).replace(" ", "")


def _resolve_target(term: str, ctx: ActionContext, kinds: tuple[str, ...]) -> Resolved:
    heard = term
    # 1. Alias (e.g. "ไลน์" -> "line") may also redirect to another kind.
    alias, alias_score = best_match(term, ctx.aliases)
    if alias is not None and alias_score >= AUTO_THRESHOLD:
        target, kind = ctx.aliases[alias]
        if kind in kinds:
            term, kinds = target, (kind,)

    # 2. Best candidate across allowed kinds. Order = tie-break priority.
    pools = {"app": ctx.apps, "site": ctx.sites, "mode": ctx.modes}
    ranked = sorted(
        ((kind, name, score(term, name)) for kind in kinds for name in pools[kind]),
        key=lambda item: -item[2],          # stable: kinds order breaks exact ties
    )
    if not ranked or ranked[0][2] < ASK_THRESHOLD:
        raise Rejected(f"ไม่พบ \"{term}\"", term=heard)
    best_kind, best_name, best_score = ranked[0]
    match = best_score

    # 3. Not an exact hit: a clear favourite among the near matches wins without asking.
    favourite = _favourite(ranked, ctx.usage) if best_score < 1.0 else None
    if favourite is not None:
        best_kind, best_name, match = favourite
        best_score = max(match, AUTO_THRESHOLD)

    # 4. Not an exact hit and another, different target is about as close: ask, don't guess.
    elif best_score < 1.0:
        close = [name for _kind, name, s in ranked if s > best_score - AMBIGUOUS_MARGIN]
        distinct = list(dict.fromkeys(close, None))
        if len({_same_key(name) for name in distinct}) > 1:
            raise Rejected(f"ไม่แน่ใจว่า \"{heard}\" หมายถึงอันไหน", term=heard, choices=distinct)

    if best_kind == "app":
        action = Action("open_app", {"name": best_name, "path": ctx.apps[best_name]})
        label = f"เปิดโปรแกรม {best_name}"
    elif best_kind == "site":
        action = Action("open_url", {"site": best_name, "url": ctx.sites[best_name]})
        label = f"เปิดเว็บ {best_name}"
    else:
        action = Action("run_mode", {"name": best_name})
        label = f"เข้าโหมด {best_name}"
    return Resolved(action, REGISTRY[action.name], best_score, label, heard=heard, match=match)


USAGE_WINDOW = 0.1    # near matches: within this much of the best score
USAGE_MIN = 3         # the favourite has been used by voice at least this often ...
USAGE_RATIO = 3       # ... and this many times more than any other near match


def _favourite(ranked, usage: dict[str, int]):
    """(kind, name, score) of the clearly most-used near match, or None.

    "โน๊ด" is about as close to OneNote as to Notepad; if Notepad was opened by
    voice 12 times and OneNote never, Notepad is what the user means.
    """
    if not usage:
        return None
    best = ranked[0][2]
    near = [item for item in ranked if item[2] > best - USAGE_WINDOW and item[2] >= ASK_THRESHOLD]
    top = max(near, key=lambda item: usage.get(item[1], 0))
    top_uses = usage.get(top[1], 0)
    others = max((usage.get(name, 0) for _k, name, _s in near if _same_key(name) != _same_key(top[1])),
                 default=0)
    if top_uses >= USAGE_MIN and top_uses >= USAGE_RATIO * max(others, 1):
        return top
    return None
