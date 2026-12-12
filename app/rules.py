"""Rules: "when this happens, if these are true, do that" (the Rules tab).

Like Shortcuts on an iPhone: a rule has one trigger (when), conditions (if),
and actions (do, and otherwise). It can be built from blocks or written as
text, which reads like code:

    rule "Demon focus"
    when percent_reaches 50
    if level.difficulty contains demon and heart.bpm > 120
    do
      deafen
      alert "Locked in on {level.name}"
    otherwise
      alert "Not a demon"
    end

This file is the pure part (no threads, no audio): the rule format, checking
a rule, the text form, conditions and {variables} in text. app_rules.py runs them.

Rules only use what GD Quiet already does. No action presses keys or sends
anything to Geometry Dash: that would be a macro, which Pointercrate's and
AREDL's record rules don't allow.
"""

from __future__ import annotations

import math
import re
import secrets
from typing import Any

MAX_RULES = 50
MAX_CONDITIONS = 10
MAX_ACTIONS = 20          # in "do", and again in "otherwise"
MAX_TEXT = 200
MAX_NAME = 60
MAX_WAIT_S = 60.0


class RuleError(ValueError):
    """A rule that can't be used, with the line of its text form when known (1-based)."""

    def __init__(self, message: str, line: int = 0) -> None:
        super().__init__(message)
        self.line = line


# id: (what the Rules tab shows, the number it takes or "" for none)
TRIGGERS: dict[str, tuple[str, str]] = {
    "percent_reaches": ("The % reaches", "%"),
    "attempt_starts": ("An attempt starts", ""),
    "died": ("I die", ""),
    "new_best": ("I get a new best", ""),
    "level_complete": ("I beat a level", ""),
    "level_starts": ("I open a level", ""),
    "level_ends": ("I leave a level", ""),
    "muted": ("GD Quiet mutes", ""),
    "unmuted": ("GD Quiet unmutes", ""),
    "heart_above": ("My heart rate goes above", "BPM"),
    "fps_below": ("FPS drops below", "FPS"),
    "game_opens": ("Geometry Dash opens", ""),
    "game_closes": ("Geometry Dash closes", ""),
    "watching_on": ("Watching turns on", ""),
    "watching_off": ("Watching turns off", ""),
}

# name: (label, kind) with kind "number", "text" or "yes/no"
VARIABLES: dict[str, tuple[str, str]] = {
    "percent": ("The % right now", "number"),
    "percent_source": ("Where the % comes from (memory or screen)", "text"),
    "in_level": ("In a level", "yes/no"),
    "level.name": ("Level name", "text"),
    "level.id": ("Level ID", "text"),
    "level.difficulty": ("Difficulty (like extreme_demon)", "text"),
    "level.difficulty_name": ("Difficulty (like Extreme Demon)", "text"),
    "level.stars": ("Stars", "number"),
    "level.best": ("Best % on this level", "number"),
    "level.attempts": ("Attempts on this level", "number"),
    "level.saved": ("Level is saved in GD Quiet", "yes/no"),
    "level.on": ("Level is switched on", "yes/no"),
    "level.mute_at": ("Level's mute %", "number"),
    "level.favorite": ("Level is a favorite", "yes/no"),
    "run.start": ("Where this attempt started (%)", "number"),
    "run.from_start": ("This attempt started from 0", "yes/no"),
    "run.peak": ("Highest % this attempt", "number"),
    "event.percent": ("The % of the death or best that triggered this", "number"),
    "heart.bpm": ("Heart rate (BPM)", "number"),
    "fps": ("Geometry Dash's FPS", "number"),
    "account.signed_in": ("Signed in with Discord", "yes/no"),
    "account.name": ("Discord account name", "text"),
    "watching": ("Watching is on", "yes/no"),
    "muted": ("GD Quiet is muting", "yes/no"),
    "deafened": ("GD Quiet deafened Discord", "yes/no"),
    "memory.on": ("Reading the % from game memory", "yes/no"),
    "session.deaths": ("Deaths since GD Quiet opened", "number"),
    "session.attempts": ("Attempts since GD Quiet opened", "number"),
    "time.hour": ("Hour (0-23)", "number"),
    "time.minute": ("Minute", "number"),
    "time.weekday": ("Day (like monday)", "text"),
    # Connection and heart details (7.1.2)
    "ping": ("Ping to Geometry Dash's server in ms (Processing tab: ping on)", "number"),
    "heart.status": ("Heart rate status (live, connecting, no_data, off, auth, error)", "text"),
    "heart.source": ("Heart rate source (bluetooth, widget, pulsoid)", "text"),
    "heart.avg": ("Average BPM since GD Quiet opened", "number"),
    "heart.max": ("Highest BPM since GD Quiet opened", "number"),
    "heart.level_avg": ("Average BPM on this level", "number"),
    "heart.level_max": ("Highest BPM on this level", "number"),
    "heart.level_death": ("Average BPM at your deaths on this level", "number"),
    "game.open": ("Geometry Dash is open", "yes/no"),
    "sync.status": ("Level sync status (idle, syncing, synced, error, signed_out)", "text"),
    "tracker.connected": ("Tracker connected to Google", "yes/no"),
    "tracker.minutes_since_sync": ("Minutes since the Tracker last synced", "number"),
    "obs.connected": ("OBS answered the last time GD Quiet asked", "yes/no"),
    "obs.recording": ("GD Quiet has OBS recording", "yes/no"),
    "pulsoid.connected": ("Pulsoid connected", "yes/no"),
    "update.available": ("A GD Quiet update is waiting", "yes/no"),
    "app.version": ("GD Quiet's version", "text"),
}

# op: label (in code: the op itself; "is" and "is not" are read as == and !=)
OPS: dict[str, str] = {
    "==": "is",
    "!=": "is not",
    ">": "is more than",
    ">=": "is at least",
    "<": "is less than",
    "<=": "is at most",
    "contains": "contains",
    "startswith": "starts with",
    "isset": "has a value",
    "isempty": "is empty",
}
_NO_VALUE_OPS = ("isset", "isempty")

# id: (label, [(param, kind, label)]) with kind "number", "text", "on/off" or "sound"
ACTIONS: dict[str, tuple[str, list[tuple[str, str, str]]]] = {
    "mute": ("Mute my apps (this attempt)", []),
    "unmute": ("Unmute my apps (this attempt)", []),
    "mute_at": ("Mute at a % (this attempt)", [("value", "number", "%")]),
    "deafen": ("Deafen in Discord", []),
    "undeafen": ("Undeafen in Discord (if GD Quiet deafened you)", []),
    "pause_music": ("Pause music", [("app", "text", "app, like spotify.exe (empty: your Pause apps, else your apps to mute)")]),
    "play_music": ("Play the music a rule paused", []),
    "clip": ("Save an OBS clip", [("text", "text", "clip name")]),
    "alert": ("Show an alert", [("text", "text", "message")]),
    "sound": ("Play a sound", [("sound", "sound", "sound")]),
    "watching": ("Turn watching on or off", [("on", "on/off", "")]),
    "app_volume": ("Set an app's mute level", [("app", "text", "app, like spotify.exe"), ("value", "number", "%")]),
    "sync_tracker": ("Sync my Tracker sheet", []),
    "sync_levels": ("Sync my levels", []),
    "wait": ("Wait", [("value", "number", "seconds")]),
}
SOUNDS = ("best", "mute", "unmute")


def new_rule_id() -> str:
    return secrets.token_hex(6)


# ---------------------------------------------------------------------------
# Checking a rule (from the page, the config file or the text form)
# ---------------------------------------------------------------------------


def _number(value: Any, what: str, lo: float, hi: float) -> float:
    if isinstance(value, bool):
        raise RuleError(f"{what} needs to be a number.")
    try:
        n = float(str(value).strip().rstrip("%")) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        raise RuleError(f"{what} needs to be a number.") from None
    if not math.isfinite(n):
        raise RuleError(f"{what} needs to be a number.")
    return round(max(lo, min(hi, n)), 2)


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    text = "" if value is None or isinstance(value, (dict, list)) else str(value)
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", text)   # invisible direction marks
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()[:limit]


def _cond_value(value: Any) -> Any:
    """A condition's value: a number, yes/no or text (never a list or NaN)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    return _text(value)


def clean_condition(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RuleError("A condition is missing its parts.")
    var = str(raw.get("var") or "")
    if var not in VARIABLES:
        raise RuleError(f"Unknown variable: {var or '(none)'}.")
    op = str(raw.get("op") or "")
    op = {"is": "==", "is not": "!=", "starts with": "startswith"}.get(op, op)
    if op not in OPS:
        raise RuleError(f"Unknown comparison: {raw.get('op') or '(none)'}.")
    if op in _NO_VALUE_OPS:
        return {"var": var, "op": op}
    value = _cond_value(raw.get("value"))
    if op in (">", ">=", "<", "<="):
        value = _number(value, f"The value for {var}", -1e9, 1e9)
    return {"var": var, "op": op, "value": value}


def clean_action(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RuleError("An action is missing its parts.")
    kind = str(raw.get("do") or "")
    if kind not in ACTIONS:
        raise RuleError(f"Unknown action: {kind or '(none)'}.")
    out: dict[str, Any] = {"do": kind}
    for param, ptype, _label in ACTIONS[kind][1]:
        value = raw.get(param)
        if ptype == "number":
            lo, hi = (0.0, MAX_WAIT_S) if kind == "wait" else (0.0, 100.0)
            out[param] = _number(value, f"{ACTIONS[kind][0]}", lo, hi)
        elif ptype == "on/off":
            if isinstance(value, str):
                value = value.strip().lower() in ("on", "true", "yes", "1")
            out[param] = bool(value)
        elif ptype == "sound":
            out[param] = value if value in SOUNDS else "best"
        else:
            text = _text(value)
            if param == "app":
                text = text.lower()[:80]
            out[param] = text
    if kind == "alert" and not out.get("text"):
        raise RuleError("An alert needs a message.")
    if kind == "app_volume" and not out.get("app"):
        raise RuleError("Set an app's mute level needs the app's name.")
    return out


def _part(raw: dict[str, Any], key: str, kind: type) -> Any:
    value = raw.get(key)
    return value if isinstance(value, kind) else kind()


def clean_rule(raw: Any) -> dict[str, Any]:
    """A rule in the saved format, or RuleError saying what's wrong."""
    if not isinstance(raw, dict):
        raise RuleError("That isn't a rule.")
    when: dict[str, Any] = _part(raw, "when", dict)
    event = str(when.get("event") or "")
    if event not in TRIGGERS:
        raise RuleError("Pick what starts the rule (When).")
    trigger: dict[str, Any] = {"event": event}
    unit = TRIGGERS[event][1]
    if unit:
        hi = 100.0 if unit == "%" else 1000.0
        trigger["value"] = _number(when.get("value"), f"{TRIGGERS[event][0]}", 0.0, hi)
    conds: list[Any] = _part(raw, "if", list)
    if len(conds) > MAX_CONDITIONS:
        raise RuleError(f"A rule can have at most {MAX_CONDITIONS} conditions.")
    do: list[Any] = _part(raw, "do", list)
    otherwise: list[Any] = _part(raw, "else", list)
    if len(do) > MAX_ACTIONS or len(otherwise) > MAX_ACTIONS:
        raise RuleError(f"A rule can have at most {MAX_ACTIONS} actions in each part.")
    rule = {
        "id": raw.get("id") if isinstance(raw.get("id"), str) and re.fullmatch(r"[0-9a-f]{12}", raw["id"]) else new_rule_id(),
        "name": _text(raw.get("name"), MAX_NAME) or "My rule",
        "enabled": raw.get("enabled") is not False,
        "when": trigger,
        "match": "any" if raw.get("match") == "any" else "all",
        "if": [clean_condition(c) for c in conds],
        "do": [clean_action(a) for a in do],
        "else": [clean_action(a) for a in otherwise],
    }
    if not rule["do"] and not rule["else"]:
        raise RuleError("Add at least one action (Do).")
    return rule


def clean_rules(raw: Any) -> list[dict[str, Any]]:
    """The saved list, keeping every rule that still works (a damaged one is left out)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        try:
            rule = clean_rule(item)
        except RuleError:
            continue
        if rule["id"] in seen:
            rule["id"] = new_rule_id()
        seen.add(rule["id"])
        out.append(rule)
        if len(out) >= MAX_RULES:
            break
    return out


# ---------------------------------------------------------------------------
# Conditions and {variables}
# ---------------------------------------------------------------------------


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    try:
        n = float(str(value).strip().rstrip("%"))
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("yes", "true", "on"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("no", "false", "off"):
        return False
    return None


def _same(have: Any, want: Any) -> bool:
    if isinstance(have, bool) or isinstance(want, bool):
        a, b = _as_bool(have), _as_bool(want)
        return a is not None and a == b
    a, b = _as_number(have), _as_number(want)
    if a is not None and b is not None:
        return abs(a - b) < 1e-9
    return str(have if have is not None else "").strip().casefold() == str(want if want is not None else "").strip().casefold()


def condition_true(cond: dict[str, Any], values: dict[str, Any]) -> bool:
    have = values.get(cond["var"])
    op = cond["op"]
    if op == "isset":
        return have is not None and have != ""
    if op == "isempty":
        return have is None or have == ""
    want = cond.get("value")
    if op == "==":
        return _same(have, want)
    if op == "!=":
        return not _same(have, want)
    if op in (">", ">=", "<", "<="):
        a, b = _as_number(have), _as_number(want)
        if a is None or b is None:
            return False
        return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]
    text, part = str(have if have is not None else "").casefold(), str(want if want is not None else "").casefold()
    if op == "contains":
        return bool(part) and part in text
    return bool(part) and text.startswith(part)


def conditions_true(rule: dict[str, Any], values: dict[str, Any]) -> bool:
    conds = rule.get("if") or []
    if not conds:
        return True
    results = (condition_true(c, values) for c in conds)
    return any(results) if rule.get("match") == "any" else all(results)


def show_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".") if math.isfinite(value) else ""
    return str(value)


def fill_in(text: str, values: dict[str, Any]) -> str:
    """{level.name} and the like replaced by their values; unknown names left as typed."""
    return re.sub(
        r"\{([A-Za-z_.]+)\}",
        lambda m: show_value(values.get(m.group(1).lower())) if m.group(1).lower() in VARIABLES else m.group(0),
        str(text or ""),
    )[:MAX_TEXT]


# ---------------------------------------------------------------------------
# The text form ("code")
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|>=|<=|==|!=|>|<|[^\s<>=!"]+|!')


def _tokens(line: str, number: int) -> list[str]:
    out: list[str] = []
    pos = 0
    while pos < len(line):
        if line[pos].isspace():
            pos += 1
            continue
        if line[pos] == "#":
            break   # a comment
        m = _TOKEN_RE.match(line, pos)
        if not m:   # only a " with no closing " gets here
            raise RuleError('A text in quotes isn\'t closed (add a ").', number)
        out.append(m.group(0))
        pos = m.end()
    return out


def _unquote(token: str) -> str:
    if token.startswith('"') and token.endswith('"') and len(token) >= 2:
        return re.sub(r'\\(.)', r"\1", token[1:-1])
    return token


def _value_token(token: str) -> Any:
    if token.startswith('"'):
        return _unquote(token)
    low = token.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    n = _as_number(token)
    if n is not None and re.fullmatch(r"-?\d+(?:\.\d+)?%?", token):
        return int(n) if n.is_integer() else n
    return token


def _quote(text: Any) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _parse_conditions(tokens: list[str], number: int) -> tuple[list[dict[str, Any]], str]:
    conds: list[dict[str, Any]] = []
    joins: set[str] = set()
    i = 0
    while i < len(tokens):
        var = tokens[i].lower()
        if var not in VARIABLES:
            raise RuleError(f"Unknown variable: {var}. Click one in Variables to see the names.", number)
        i += 1
        if i >= len(tokens):
            raise RuleError(f"{var} needs a comparison, like == or >.", number)
        op = tokens[i].lower()
        if op == "is" and i + 1 < len(tokens) and tokens[i + 1].lower() == "not":
            op, i = "!=", i + 1
        elif op == "is":
            op = "=="
        if op not in OPS:
            raise RuleError(f"Unknown comparison: {tokens[i]}.", number)
        i += 1
        cond: dict[str, Any] = {"var": var, "op": op}
        if op not in _NO_VALUE_OPS:
            if i >= len(tokens) or tokens[i].lower() in ("and", "or"):
                raise RuleError(f"{var} {op} needs a value after it.", number)
            cond["value"] = _value_token(tokens[i])
            i += 1
        try:
            conds.append(clean_condition(cond))
        except RuleError as exc:
            raise RuleError(str(exc), number) from None
        if i < len(tokens):
            join = tokens[i].lower()
            if join not in ("and", "or"):
                raise RuleError(f"Expected and / or, found {tokens[i]}.", number)
            joins.add(join)
            i += 1
            if i >= len(tokens):
                raise RuleError(f"Nothing after {join}.", number)
    if len(joins) > 1:
        raise RuleError("Use only and, or only or, in one rule.", number)
    return conds, ("any" if joins == {"or"} else "all")


def _parse_action(tokens: list[str], number: int) -> dict[str, Any]:
    kind = tokens[0].lower()
    if kind not in ACTIONS:
        raise RuleError(f"Unknown action: {tokens[0]}.", number)
    params = ACTIONS[kind][1]
    args = tokens[1:]
    if len(args) > len(params):
        raise RuleError(f"{kind} takes {len(params) or 'no'} value{'' if len(params) == 1 else 's'}.", number)
    raw: dict[str, Any] = {"do": kind}
    for (param, _ptype, _label), token in zip(params, args):
        raw[param] = _unquote(token) if token.startswith('"') else token
    needed = [p[0] for p in params if p[1] in ("number", "on/off") or (kind == "app_volume" and p[0] == "app")]
    if any(p not in raw for p in needed):
        example = {"mute_at": "mute_at 60", "wait": "wait 2", "watching": "watching on",
                   "app_volume": 'app_volume "spotify.exe" 20'}.get(kind, kind)
        raise RuleError(f"{kind} needs a value, like: {example}.", number)
    try:
        return clean_action(raw)
    except RuleError as exc:
        raise RuleError(str(exc), number) from None


def parse_rule(text: str) -> dict[str, Any]:
    """The text form -> a rule (checked). RuleError names the line that's wrong."""
    raw: dict[str, Any] = {"if": [], "do": [], "else": []}
    part = ""          # "", "do" or "else"
    seen_when = ended = False
    # Curly quotes (pasted from a notes app or a phone) work like straight ones.
    text = re.sub("[“”„‟″]", '"', str(text or ""))
    lines = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ").split("\n")
    if len(lines) > 200:
        raise RuleError("That's too long for one rule.")
    for number, line in enumerate(lines, start=1):
        tokens = _tokens(line, number)
        if not tokens:
            continue
        if ended:
            raise RuleError("Nothing can come after end.", number)
        word = tokens[0].lower()
        if word == "rule" and not seen_when and not part:
            if len(tokens) != 2:
                raise RuleError('Write the name in quotes: rule "My rule".', number)
            raw["name"] = _unquote(tokens[1])
        elif word == "when":
            if seen_when or part:
                raise RuleError("A rule has one when, before do.", number)
            if len(tokens) < 2 or tokens[1].lower() not in TRIGGERS:
                raise RuleError(f"Unknown trigger after when. Use one of: {', '.join(TRIGGERS)}.", number)
            event = tokens[1].lower()
            raw["when"] = {"event": event}
            if TRIGGERS[event][1]:
                if len(tokens) != 3:
                    raise RuleError(f"when {event} needs a number, like when {event} 50.", number)
                raw["when"]["value"] = tokens[2]
            elif len(tokens) != 2:
                raise RuleError(f"when {event} takes no number.", number)
            seen_when = True
        elif word == "if":
            if not seen_when or part or raw["if"]:
                raise RuleError("if goes once, after when and before do.", number)
            raw["if"], raw["match"] = _parse_conditions(tokens[1:], number)
            if not raw["if"]:
                raise RuleError("if needs a condition.", number)
        elif word == "do":
            if not seen_when or part:
                raise RuleError("do goes once, after when (and if).", number)
            part = "do"
            if len(tokens) > 1:
                raw["do"].append(_parse_action(tokens[1:], number))
        elif word in ("otherwise", "else"):
            if part != "do":
                raise RuleError("otherwise goes after do.", number)
            part = "else"
            if len(tokens) > 1:
                raw["else"].append(_parse_action(tokens[1:], number))
        elif word == "end":
            if not part:
                raise RuleError("end goes after do.", number)
            ended = True
        elif part:
            raw[part].append(_parse_action(tokens, number))
            if len(raw[part]) > MAX_ACTIONS:
                raise RuleError(f"A rule can have at most {MAX_ACTIONS} actions in each part.", number)
        else:
            raise RuleError(f"Expected when, if or do, found {tokens[0]}.", number)
    if not seen_when:
        raise RuleError("A rule needs a when line, like: when died.")
    if not part:
        raise RuleError("A rule needs a do line with its actions.")
    return clean_rule(raw)


def rule_code(rule: dict[str, Any]) -> str:
    """A rule -> its text form (parse_rule reads it back the same)."""
    lines = [f"rule {_quote(rule.get('name') or 'My rule')}"]
    when = rule.get("when") or {}
    event = str(when.get("event") or "")
    lines.append(f"when {event}" + (f" {show_value(when.get('value'))}" if TRIGGERS.get(event, ("", ""))[1] else ""))
    conds = []
    for c in rule.get("if") or []:
        part = f"{c['var']} {c['op']}"
        if c["op"] not in _NO_VALUE_OPS:
            value = c.get("value")
            if isinstance(value, bool):
                part += " yes" if value else " no"
            elif isinstance(value, (int, float)):
                part += f" {show_value(float(value))}"
            else:
                part += f" {_quote(value if value is not None else '')}"
        conds.append(part)
    if conds:
        lines.append("if " + (" or " if rule.get("match") == "any" else " and ").join(conds))

    def action_line(a: dict[str, Any]) -> str:
        bits = [a["do"]]
        for param, ptype, _label in ACTIONS[a["do"]][1]:
            value = a.get(param)
            if ptype == "number":
                bits.append(show_value(float(value or 0)))
            elif ptype == "on/off":
                bits.append("on" if value else "off")
            elif ptype == "sound":
                bits.append(str(value or "best"))
            elif value:
                bits.append(_quote(value))
            elif param == "app" and a["do"] == "pause_music":
                break
        return "  " + " ".join(bits)

    lines.append("do")
    lines += [action_line(a) for a in rule.get("do") or []]
    if rule.get("else"):
        lines.append("otherwise")
        lines += [action_line(a) for a in rule["else"]]
    lines.append("end")
    return "\n".join(lines)


def describe(rule: dict[str, Any]) -> str:
    """One line for the list: "When I die, if ..., then: alert, sound"."""
    when = rule.get("when") or {}
    label, unit = TRIGGERS.get(str(when.get("event")), ("?", ""))
    text = f"When {label if label.startswith('I ') else label[0].lower() + label[1:]}"
    if unit:
        text += f" {show_value(when.get('value'))}{'%' if unit == '%' else ' ' + unit}"
    conds = rule.get("if") or []
    if conds:
        joined = (" or " if rule.get("match") == "any" else " and ").join(
            f"{c['var']} {OPS[c['op']]}" + ("" if c["op"] in _NO_VALUE_OPS else f" {show_value(c.get('value'))}")
            for c in conds
        )
        text += f", if {joined}"
    acts = [a["do"].replace("_", " ") for a in rule.get("do") or []]
    text += ": " + (", ".join(acts) if acts else "nothing")
    if rule.get("else"):
        text += "; otherwise " + ", ".join(a["do"].replace("_", " ") for a in rule["else"])
    return text
