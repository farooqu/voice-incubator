"""Names likely to be misheard: the Names page's warning.

A name is flagged, with why, when it:

* has a code in it: letters and digits run together ("0afaa1", "8MB") --
  said as nobody would say it;
* has an unusual word: one the pronunciation dictionary doesn't have
  (English: the Kaldi model's, 124k words; a word with a pronunciation of
  the person's own counts as known) -- brand names ("Nanoleaf", "Govee") the
  speech model rarely heard. Other languages have no dictionary: not checked.

How many of the speech model's pieces spell a word was tried as a measure of
unusual and isn't one: with its 1024 pieces, common words split as much as
rare ones ("ceiling" 4, "dishwasher" 5, "sonos" 3, "govee" 3). Names with
many words, and names close to another device's, were flagged too and taken
out: too many ordinary names were.

Shared names (two devices, one name, where both are heard) are flagged
separately (store.name_clashes).
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable
from typing import Any

from adapt_ctc.text import spoken_words

_ORDINAL = re.compile(r"\d+(st|nd|rd|th)", re.IGNORECASE)


def codes(name: str) -> list[str]:
    """The written words of ``name`` with letters and digits run together
    ("0afaa1", "8MB"), but for ordinals ("2nd")."""
    return [
        word for word in re.findall(r"[^\W_]+", str(name))
        if any(c.isdigit() for c in word) and any(c.isalpha() for c in word) and not _ORDINAL.fullmatch(word)
    ]


def _words(name: str, language: str) -> tuple[str, ...]:
    spellings = spoken_words(name, language)
    return tuple(spellings[0]) if spellings else ()


def warnings(
    devices: dict[str, Any],
    area_names: Iterable[str],
    language: str,
    known: Callable[[str], bool] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Why each device's names may be misheard, by device: ``{name, why,
    text}`` (``why``: code or unusual). ``devices``: store.Device by entity
    id; ``area_names``: every area's names (their words aren't checked: the
    person said them already, naming the area); ``known``: whether the
    dictionary has a word (None: not checked)."""
    area_words = {w for name in area_names for w in _words(name, language)}
    out: dict[str, list[dict[str, str]]] = {}
    for entity_id, device in devices.items():
        found: list[dict[str, str]] = []
        for name in dict.fromkeys([*device.here, *device.house]):
            code = codes(name)
            if code:
                found.append({"name": name, "why": "code", "text": f"“{name}” has a code in it ({', '.join(code)})"})
            if known is not None:
                words = dict.fromkeys(_words(name, language))
                odd = [w for w in words if w.isalpha() and len(w) > 1 and w not in area_words and not known(w)]
                if odd:
                    found.append({"name": name, "why": "unusual", "text": f"“{name}” has an unusual word: {', '.join(odd)}"})
        if found:
            out[entity_id] = found
    return out


@functools.lru_cache(maxsize=4)
def dictionary(model_dir: str) -> Callable[[str], bool] | None:
    """Whether the Kaldi model's pronunciation dictionary (lexicon.db) in
    ``model_dir`` has a word; None without one."""
    from pathlib import Path  # pylint: disable=import-outside-toplevel

    try:
        from wyoming_wake_kaldi.lexicon import LexiconError, ModelLexicon  # pylint: disable=import-outside-toplevel

        lexicon = ModelLexicon(Path(model_dir))
    except (ImportError, LexiconError, OSError):
        return None

    @functools.lru_cache(maxsize=4096)
    def has(word: str) -> bool:
        return bool(lexicon.pronunciations(word))

    return has
