from __future__ import annotations

from copy import deepcopy
import re
from typing import Any

from screen_reader import level_ids_look_alike, level_name_similarity, normalize_level_name, split_level_id

# OCR reads within this similarity of a saved level name snap to that level.
MATCH_CUTOFF = 0.8

PROFILE_FIELDS = (
    "mute_at_percent",
    "selected_apps",
    "watch_mode",
    "target_process",
    "custom_region",
)


def profile_key(level_name: str) -> str:
    return normalize_level_name(level_name)


def clean_level_id(level_id: object) -> str | None:
    """Digits-only level ID without leading zeros, or None."""
    digits = "".join(ch for ch in str(level_id or "") if ch.isdigit())
    return str(int(digits)) if digits else None


def level_key(level_name: str, level_id: object = None) -> str:
    """Profile key: "id:<levelID>" when the ID is known, else the normalised name."""
    lid = clean_level_id(level_id)
    return f"id:{lid}" if lid else profile_key(level_name)


def find_matching_profile(profiles: dict[str, Any], label: str) -> str | None:
    """Return the key of the saved level for an OCR'd label, or None.

    "{levelName} ({levelID})" labels match on the level ID only; the name is
    ignored because different levels can share a name. Name-only labels match
    the closest saved name, tolerating misreads like "clubstep sii@ttpos".
    """
    name, level_id = split_level_id(label)
    if level_id:
        for key, profile in profiles.items():
            if isinstance(profile, dict) and (
                key == f"id:{level_id}" or clean_level_id(profile.get("level_id")) == level_id
            ):
                return key
        return None

    key = profile_key(name)
    if not key:
        return None
    if isinstance(profiles.get(key), dict):
        return key
    best_key, best_score = None, 0.0
    for other_key, profile in profiles.items():
        if not isinstance(profile, dict):
            continue
        score = level_name_similarity(name, str(profile.get("name") or other_key))
        if score > best_score:
            best_key, best_score = other_key, score
    return best_key if best_score >= MATCH_CUTOFF else None


def build_level_profile(
    level_name: str, config: dict[str, Any], enabled: bool = True, level_id: object = None
) -> dict[str, Any]:
    threshold = float(config.get("mute_at_percent", 50.0))
    selected_apps = config.get("selected_apps")
    apps = (
        sorted({name.strip().lower() for name in selected_apps if isinstance(name, str) and name.strip()})
        if isinstance(selected_apps, list)
        else []
    )
    return {
        "name": level_name.strip(),
        "mute_at_percent": max(0.0, min(100.0, threshold)),
        "selected_apps": apps,
        "watch_mode": str(config.get("watch_mode") or "auto_window"),
        "target_process": str(config.get("target_process") or "geometrydash.exe"),
        "custom_region": deepcopy(config.get("custom_region")),
        "enabled": bool(enabled),
        "level_id": clean_level_id(level_id),
    }


def profile_enabled(profile: dict[str, Any]) -> bool:
    return bool(profile.get("enabled", True))


def find_lookalike_level(profiles: dict[str, Any], label: str) -> str | None:
    """For a "{levelName} ({levelID})" read whose ID matches no saved level:
    the saved level with a similar name and an almost-identical ID, if any.
    That's an OCR misread of the ID, not a new level."""
    name, level_id = split_level_id(label)
    if not level_id:
        return None
    best_key, best_attempts = None, -1
    for key, profile in profiles.items():
        if not isinstance(profile, dict):
            continue
        other_id = clean_level_id(profile.get("level_id"))
        if not other_id or other_id == level_id:
            continue
        if level_name_similarity(name, str(profile.get("name") or "")) < MATCH_CUTOFF:
            continue
        if not level_ids_look_alike(level_id, other_id):
            continue
        attempts = int(profile.get("attempts") or 0)
        if attempts > best_attempts:
            best_key, best_attempts = key, attempts
    return best_key


def _is_untouched_auto_level(profile: dict[str, Any]) -> bool:
    """Auto-added, still switched off, no % and no apps chosen: nothing the user set."""
    return (
        bool(profile.get("auto_added"))
        and not profile_enabled(profile)
        and profile.get("mute_at_percent") in (None, "")
        and "selected_apps" not in profile
    )


def merge_duplicate_levels(profiles: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Fold OCR-misread duplicates into the real level.

    A level is a duplicate when it's untouched (auto-added, off, no %, no apps)
    and another level has a similar name and an almost-identical ID. Its best %
    and attempts are merged into that level (best = higher, attempts added up).
    Levels you've set up yourself are never removed. Returns (profiles, removed keys).
    """
    result = {k: dict(v) for k, v in profiles.items() if isinstance(v, dict)}
    removed: list[str] = []
    # Most-played first, so misreads fold into the level you actually played.
    order = sorted(result, key=lambda k: int(result[k].get("attempts") or 0), reverse=True)
    for dup_key in reversed(order):
        dup = result.get(dup_key)
        if dup is None or not _is_untouched_auto_level(dup):
            continue
        dup_id = clean_level_id(dup.get("level_id"))
        if not dup_id:
            continue
        keeper_key = None
        for key in order:
            if key == dup_key or key in removed or key not in result:
                continue
            keeper = result[key]
            keeper_id = clean_level_id(keeper.get("level_id"))
            if (
                keeper_id
                and level_name_similarity(str(dup.get("name") or ""), str(keeper.get("name") or "")) >= MATCH_CUTOFF
                and level_ids_look_alike(dup_id, keeper_id)
                and int(keeper.get("attempts") or 0) >= int(dup.get("attempts") or 0)
            ):
                keeper_key = key
                break
        if keeper_key is None:
            continue
        keeper = result[keeper_key]
        bests = [b for b in (keeper.get("best_percent"), dup.get("best_percent")) if isinstance(b, (int, float))]
        if bests:
            keeper["best_percent"] = max(bests)
        attempts = int(keeper.get("attempts") or 0) + int(dup.get("attempts") or 0)
        if attempts:
            keeper["attempts"] = attempts
        del result[dup_key]
        removed.append(dup_key)
    return result, removed


def new_auto_added_profile(level_name: str, level_id: object = None) -> dict[str, Any]:
    """A level added automatically the first time it's seen.

    It starts switched off with no threshold, and stores no apps or capture
    settings, so it changes nothing until the user sets it up.
    """
    return {
        "name": level_name.strip(),
        "level_id": clean_level_id(level_id),
        "enabled": False,
        "mute_at_percent": None,
        "auto_added": True,
    }


def profile_threshold(profile: dict[str, Any]) -> float | None:
    value = profile.get("mute_at_percent")
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def profile_mute_until(profile: dict[str, Any]) -> float | None:
    """Where this level's mute zone ends (audio back at this %), or None."""
    value = profile.get("mute_until_percent")
    try:
        pct = None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None
    return pct if pct is not None and 0 < pct < 100 else None


def profile_mutes_to_end(profile: dict[str, Any]) -> bool:
    """The level's "unmute at" is 100: muted to the end, whatever the overall setting says."""
    value = profile.get("mute_until_percent")
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 100


def apply_level_profile(config: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Copy a level's saved settings into the config. Settings the level doesn't
    have (or an empty threshold) leave the current values alone."""
    updated = deepcopy(config)
    for key in PROFILE_FIELDS:
        if key not in profile or profile[key] is None:
            continue
        value = profile[key]
        if key == "mute_at_percent":
            threshold = profile_threshold(profile)
            if threshold is None:
                continue
            updated[key] = max(0.0, min(100.0, threshold))
        elif key == "selected_apps":
            # Levels can arrive from sync: only a list of app names is used.
            if isinstance(value, list):
                updated[key] = sorted({a.strip().lower() for a in value if isinstance(a, str) and a.strip()})
        elif key in ("watch_mode", "target_process", "custom_region"):
            # Not applied: a level keeps the capture settings from when it was saved (or
            # from the PC that synced it, with another screen), and they can't be changed
            # per level, so playing it put an old capture box back. Capture is set once.
            continue
        else:
            updated[key] = deepcopy(value)
    return updated


# "Startpos" copies of a level: "Bloodbath Startpos", "Bloodbath (start pos)",
# "Bloodbath SP", "[Start Position] Bloodbath"...
_STARTPOS_RE = re.compile(
    # The % the copy starts at, right after the word, goes too: "Bloodbath SP 50%".
    r"[(\[{]?\s*\b(?:start[\s_\-]*pos(?:ition)?s?|sp)\b(?:\s*@?\s*\d{1,3}(?:\.\d+)?\s*%?(?!\w))?\s*[)\]}]?", re.IGNORECASE
)
_COPY_WORDS_RE = re.compile(r"\b(?:copy|version|ver)\b", re.IGNORECASE)
STARTPOS_NAME_CUTOFF = 0.88


def startpos_base(name: str) -> str | None:
    """For a startpos copy's name, the normalised name of the level it's a copy of
    ("Bloodbath Startpos" -> "bloodbath"); None if the name isn't a startpos copy."""
    text = str(name or "")
    if not _STARTPOS_RE.search(text):
        return None
    base = normalize_level_name(_COPY_WORDS_RE.sub(" ", _STARTPOS_RE.sub(" ", text)))
    return base or None


def startpos_base_display(name: str) -> str:
    """A startpos copy's name without the startpos words, as typed: "Bloodbath SP" -> "Bloodbath"."""
    text = _COPY_WORDS_RE.sub(" ", _STARTPOS_RE.sub(" ", str(name or "")))
    return re.sub(r"\s+", " ", text).strip(" -_")


def name_initials(name: str) -> str:
    """Initials of a level name, numbers kept whole: "Theory of Everything 2" -> "toe2"."""
    parts = re.findall(r"[a-z]+|\d+", str(name or "").casefold())
    return "".join(part if part.isdigit() else part[0] for part in parts)


# Saved on a startpos copy by "Group under": the level it goes under, or this to never group it.
NOT_GROUPED = "none"


def startpos_parents(profiles: dict[str, Any]) -> dict[str, str]:
    """{startpos copy's key: key of the saved level it belongs under}.

    A copy belongs under the saved level whose name is the copy's name without
    "startpos" (an almost identical name counts too, for OCR misreads), or
    whose initials it is: "ToE 2 startpos" goes under "Theory of Everything 2".
    A level picked with "Group under" (the profile's "startpos_parent") always
    wins, and "none" keeps it on its own. Copies whose level isn't saved
    aren't listed. With several matching levels, the most played one wins.
    """
    names = {k: str(p.get("name") or k) for k, p in profiles.items() if isinstance(p, dict)}
    bases = {k: startpos_base(n) for k, n in names.items()}
    regular = {k: normalize_level_name(n) for k, n in names.items() if bases[k] is None}

    def played(key: str) -> tuple[int, str]:
        try:
            return int(profiles[key].get("gd_attempts") or profiles[key].get("attempts") or 0), key
        except (TypeError, ValueError):
            return 0, key

    out: dict[str, str] = {}
    for child in names:
        chosen = profiles[child].get("startpos_parent")
        if chosen == NOT_GROUPED:
            continue
        if isinstance(chosen, str) and chosen and chosen != child and chosen in names:
            out[child] = chosen
            continue
        base = bases[child]
        if not base:
            continue
        found = [k for k, norm in regular.items() if norm == base]
        if not found and len(base) >= 5:
            found = [k for k in regular if level_name_similarity(names[k], base) >= STARTPOS_NAME_CUTOFF]
        if not found and 2 <= len(base) <= 8:
            # An abbreviation: "ToE 2" for "Theory of Everything 2", "SW" for "Sonic Wave".
            found = [
                k for k in regular
                if len(re.findall(r"[a-z]+|\d+", names[k].casefold())) >= 2 and name_initials(names[k]) == base
            ]
        if found:
            out[child] = max(found, key=played)
    # One level deep only: a level that's itself grouped under another can't hold copies.
    # Two levels grouped under each other made both vanish (from the Tracker's sheet too).
    for child in sorted(out):
        parent = out.get(child)
        if parent is None or parent not in out:
            continue
        if out[parent] == child:
            if profiles[child].get("startpos_parent") != parent:
                continue   # the other one of the pair was picked by hand: it keeps its group
            del out[child]
        else:
            out[child] = out[parent]   # a copy of a copy goes under the main level
    return out
