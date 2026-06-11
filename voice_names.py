"""Load contact names for Whisper hints and fuzzy post-correction."""

import json
import os
import re
import time
from difflib import SequenceMatcher

import main as brain

HERE = os.path.dirname(os.path.abspath(__file__))
NAMES_FILE = os.path.join(HERE, "names.txt")
CACHE_FILE = os.path.join(HERE, ".cache", "contact_names.json")
CACHE_MAX_AGE = int(os.getenv("VOICE_NAMES_CACHE_HOURS", "24")) * 3600
FUZZY_THRESHOLD = float(os.getenv("VOICE_FUZZY_THRESHOLD", "0.78"))
WHISPER_HINT_MAX = int(os.getenv("VOICE_HINT_MAX_CHARS", "420"))


def _parse_contact_lines(raw):
    names = []
    for line in (raw or "").splitlines():
        name = line.split(" - ")[0].strip()
        if name and name not in names:
            names.append(name)
    return names


def _load_names_file():
    if not os.path.isfile(NAMES_FILE):
        return []
    names = []
    with open(NAMES_FILE, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line not in names:
                names.append(line)
    return names


def _load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if time.time() - data.get("updated", 0) > CACHE_MAX_AGE:
            return []
        return data.get("names", [])
    except (OSError, json.JSONDecodeError, TypeError):
        return []


def _save_cache(names):
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated": time.time(), "names": names}, f, ensure_ascii=False)


def _fetch_mac_contacts():
    try:
        raw = brain.list_contacts()
        if not raw or raw.startswith("Error:"):
            return []
        names = _parse_contact_lines(raw)
        if names:
            _save_cache(names)
        return names
    except Exception:
        return []


def load_voice_names():
    """Merge Mac contacts, names.txt, .env VOICE_NAMES, and cache."""
    env_names = [
        n.strip()
        for n in os.getenv("VOICE_NAMES", "").split(",")
        if n.strip()
    ]
    sources = [
        ("names.txt", _load_names_file()),
        ("cache", _load_cache()),
        (".env", env_names),
    ]
    mac_names = _fetch_mac_contacts()
    if mac_names:
        sources.insert(0, ("Mac contacts", mac_names))

    merged = []
    seen = set()
    for source, names in sources:
        for name in names:
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                merged.append(name)

    return merged, {label: len(names) for label, names in sources if names}


def whisper_hint(names):
    """Build a Whisper prompt that fits token limits; prioritize longer/unique names."""
    if not names:
        return ("Voice command to the assistant Jarvis. "
                "User may mention foreign, Arabic, or non-English names.")

    ordered = sorted(names, key=lambda n: (-len(n), n.casefold()))
    prefix = "Voice command to Jarvis. Contact names include: "
    suffix = ". User may say foreign or Arabic names."
    budget = WHISPER_HINT_MAX - len(prefix) - len(suffix)
    picked = []
    used = 0
    for name in ordered:
        extra = len(name) + (2 if picked else 0)
        if used + extra > budget:
            break
        picked.append(name)
        used += extra

    if not picked:
        picked = [ordered[0][: max(20, budget - 3)] + "..."]

    return prefix + ", ".join(picked) + suffix


def _best_match(phrase, names_by_lower):
    phrase_cf = phrase.casefold()
    best_name = None
    best_score = 0.0
    for lower, canonical in names_by_lower.items():
        if len(phrase) < 2 and len(lower) > 8:
            continue
        if phrase_cf in lower or lower in phrase_cf:
            score = 0.95
        else:
            score = SequenceMatcher(None, phrase_cf, lower).ratio()
        if score > best_score:
            best_score = score
            best_name = canonical
    return best_name, best_score


def fix_names(text, names):
    """Fuzzy-correct transcribed phrases against the full name list."""
    if not text or not names:
        return text

    names_by_lower = {}
    for name in names:
        names_by_lower.setdefault(name.casefold(), name)

    words = text.split()
    out = []
    i = 0
    while i < len(words):
        matched = False
        for span in range(min(4, len(words) - i), 0, -1):
            phrase = " ".join(words[i : i + span])
            clean = re.sub(r"[^\w\s'-]", "", phrase, flags=re.UNICODE).strip()
            if not clean:
                continue
            canonical, score = _best_match(clean, names_by_lower)
            if canonical and score >= FUZZY_THRESHOLD:
                out.append(canonical)
                i += span
                matched = True
                break
        if not matched:
            out.append(words[i])
            i += 1
    return " ".join(out)
