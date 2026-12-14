"""Two commands said together: "turn on the lights and turn off the TV".

In a language that hears them (its ``compound`` module: English so far), a
sentence whose best match leaves a joining word unexplained ("and", "then",
"and then": ``JOINERS``) -- or that matched nothing, with one in it -- is
heard again as two clauses, split at the joining word: each matched on its
own stretch of the audio, as a command alone would be (typed, on its own
words). Only when the whole doesn't explain it, so "add apples and bananas
to the shopping list" and "play rock and roll" stay one.

The optional ``compound_gate`` setting screens only these split attempts.
Off by default, ``evaluate`` records what ``evidence`` would skip alongside
what actually matched. ``enabled`` skips the search when neither reading
suggests a command. It can miss a pair only recognizable on separate audio.

A clause that is no command alone borrows from the other (``borrowings``):

- the first, the second's last words -- "turn off the kitchen | and bedroom
  lights": "turn off the kitchen lights";
- the second, the first's first words -- "turn off the lights | and the TV":
  "turn off the TV"; "turn on the lights in the kitchen | and the bedroom":
  "turn on the lights in the bedroom".

The shortest borrowing that is a command with nothing left over is taken.
A second that names nothing acts on what the first named, when it can:
"turn on the kitchen lights and set the brightness to 50" sets the kitchen's
(``target``); and a pronoun in the second is what the first acted on: "turn
on the TV and set its volume to 50%" (the server, voice_incubator/context.py).
"And" within an amount -- "an hour and a half" -- joins no commands.

At most two clauses. Both are commands, or it is no command at all: what
was asked is never half done -- the sentence goes on as one that matched
nothing (to the conversation agent, which may well do both), never to the
fallback's meaning or model, which would pick one. A command that asks
first (``confirm``) isn't run with another: nothing is, and it says so.
Both run in order, and what each says is said as one sentence (the
language's ``both``): "Turned off the lights and the TV."
"""

from __future__ import annotations

from typing import Any

from adapt_ctc.text import sentence_key

from . import languages, triggers


def joiners() -> tuple[str, ...]:
    """The app's language's joining words, the longest first; none: one
    sentence is one command."""
    module = languages.current().compound
    return tuple(module.JOINERS) if module is not None else ()


def joining_words() -> set[str]:
    """Each word of a joiner ("and", "then")."""
    return {word for joiner in joiners() for word in joiner.split()}


def leaves_joined(decision: Any, words: list[str]) -> bool:
    """Whether a decision is half of what was said: its match leaves a
    joining word unexplained -- or there is no match, and the sentence
    (``words``) has one between others."""
    joining = joining_words()
    if not joining:
        return False
    intent = getattr(decision, "intent", None)
    if getattr(decision, "command", None) is not None:
        return intent is not None and any(w.text.lower().strip(".,") in joining for w in intent.unexplained)
    return has_joiner(words)


def has_joiner(words: list[str]) -> bool:
    """Whether ``words`` have a joining word between others."""
    joining = joining_words()
    return any(w.lower().strip(".,!?") in joining for w in words[1:-1])


def splits(words: list[str]) -> list[tuple[int, int]]:
    """Where ``words`` may be two clauses: each joiner's (start, end) word
    indexes, words on both sides; "and then" as one. Not one that joins the
    parts of an amount ("an hour and a half": the language's
    ``within_an_amount``)."""
    lowered = [w.lower().strip(".,") for w in words]
    module = languages.current().compound
    out = []
    i = 0
    while i < len(lowered):
        for joiner in joiners():
            parts = joiner.split()
            if lowered[i : i + len(parts)] == parts:
                amount = module is not None and module.within_an_amount(lowered[:i], lowered[i + len(parts) :])
                if 0 < i and i + len(parts) < len(lowered) and not amount:
                    out.append((i, i + len(parts)))
                i += len(parts) - 1
                break
        i += 1
    return out


def evidence(decision: Any, audio: Any, transcript: Any, recognizer: Any, heard_triggers: Any) -> str:
    """Keep trying when either reading suggests even one command: the two
    halves may share their action or target. One required group alone can
    be just a question word. Don't ask for another reading to decide."""
    if decision.command or decision.doubt or decision.skipped:
        return "command"
    if (decision.transcript_pass or {}).get("unspellable") or not audio.spotting.words:
        return "uncertain"
    for reading in (audio, transcript):
        if reading is None:
            continue
        if reading.matches or any(r.spans or r.heard_groups >= 2 for r in reading.rejected):
            return "match"
        if any(m.kind == "name" for hit in reading.spotting.hits if hit.heard for m in hit.meanings):
            return "name"
    # Examples and sentence triggers may have no keywords at all.
    for text in dict.fromkeys((audio.transcript, audio.tdt_transcript)):
        words = (text or "").split()
        for start, end in splits(words):
            for clause in (" ".join(words[:start]), " ".join(words[end:])):
                if sentence_key(clause, recognizer.config.language) in recognizer.examples or triggers.match(heard_triggers, clause):
                    return "example"
    return "none"


def borrowings(first: list[str], second: list[str], which: str) -> list[str]:
    """What a clause that is no command alone may be heard as, shortest
    first: the ``first`` with the second's last words, or the ``second``
    with the first's first words."""
    if which == "first":
        return [" ".join(first + second[n:]) for n in range(len(second) - 1, 0, -1)]
    return [" ".join(first[:n] + second) for n in range(1, len(first))]


def device_names(entity_ids: list[str], names: dict[str, Any], devices: dict[str, Any]) -> list[str]:
    """What each device is called: its first name on the Names page."""
    said = [devices[e].phrases[0] if e in devices and devices[e].phrases else _name(names.get("entities", {}).get(e)) for e in entity_ids]
    return [s for s in said if s]


def _name(entry: Any) -> str | None:
    """A name entry's name: ``{name: ...}``, or (an adapt-ctc config's) the name itself."""
    return entry if isinstance(entry, str) else (entry or {}).get("name")


def target(slots: dict[str, Any], names: dict[str, Any], devices: dict[str, Any]) -> str | None:
    """What a command named, as said again after another that named
    nothing, in the language's words: its devices ("the TV": its compound
    module's ``devices``), else its areas or floors ("in the Kitchen": its
    speech's ``place``); None when it named none, or the language hears no
    two commands at once."""
    module = languages.current().compound
    if module is None:
        return None
    if slots.get("entity"):
        said = device_names(slots["entity"], names, devices)
        return module.devices(said) if said else None
    for kind in ("area", "floor"):
        if slots.get(kind):
            said = [name for name in (_name(names.get(f"{kind}s", {}).get(i)) for i in slots[kind]) if name]
            return languages.speech().place([(kind, name) for name in said]) if said else None
    return None


def both(first: str | None, second: str | None) -> str | None:
    """What two commands say, as one: None when both are silent; the one
    that says something; else the language's sentence for both (each
    already at its level of verbosity: "" is the acknowledgement sound)."""
    said = [s for s in (first, second) if s is not None]
    if not said:
        return None
    spoken = [s for s in said if s.strip()]
    if len(spoken) < 2:
        return spoken[0] if spoken else ""
    module = languages.current().compound
    return module.both(spoken[0], spoken[1]) if module is not None else f"{spoken[0]} {spoken[1]}"


def alone(description: str) -> str:
    """Said for a command that asks first, said with another."""
    module = languages.current().compound
    return module.alone(description) if module is not None else description
