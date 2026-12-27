# SPDX-License-Identifier: GPL-3.0-or-later
"""Sets another status while a game runs, unless you're invisible. It goes by the activities Phoenix sends, and those
have the game's name but not its program file."""

import threading

from logs import log, what
from oncord_api import (
    COMPETING,
    LISTENING,
    PLAYING,
    STREAMING,
    WATCHING,
    config,
    define_settings,
    presence_of,
    resend_presence,
    save_config,
)

NAME = "AutoDndWhilePlaying"
DESCRIPTION = "Changes your status while a game runs and puts it back afterwards"
HOW = "Choose the games and apps in its settings"
CATEGORY = "Utility"

APPS = (PLAYING, STREAMING, LISTENING, WATCHING, COMPETING)  # activity types; a custom status is no app
SEEN_MOST = 15
NOT_TYPED = str.maketrans({"\u2122": "", "\u00ae": "", "\u00a9": "", "\u2019": "'"})  # "Rainbow Six\u00ae Siege"
lock = threading.RLock()


def tidy(name):
    return " ".join(str(name or "").split())


def key_of(name):
    return tidy(name.translate(NOT_TYPED)).casefold().removesuffix(".exe")


def parts(text):
    """A game's name can have a comma too, so both the list and a name are compared in pieces."""
    return [part for part in map(tidy, text.split(",")) if key_of(part)]


def places(name, listed):
    """Where the name's pieces start in the list's."""
    name, listed = [key_of(p) for p in parts(name)], [key_of(p) for p in listed]
    return [i for i in range(len(listed) - len(name) + 1) if name and listed[i : i + len(name)] == name]


def names_of(activities):
    found = [tidy(a.get("name")) for a in activities if isinstance(a, dict) and a.get("type") in APPS]
    return [n for n in dict.fromkeys(found) if key_of(n)]


def seen():
    names = config(NAME).get("seen")
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def remember(names):
    """What was seen is only kept on this computer."""
    with lock:
        old = seen()
        new = [n for n in names if n not in old]
        if new:
            try:
                save_config(NAME, {**config(NAME), "seen": (new + old)[:SEEN_MOST]})
            except OSError as error:  # the status still changes
                log.warning("AutoDndWhilePlaying: what runs wasn't noted: %s", what(error))


def choose(name, on):
    with lock:
        listed = parts(SETTINGS.store.games)
        for i in reversed(places(name, listed)):
            del listed[i : i + len(parts(name))]
        SETTINGS.set("games", ", ".join(listed + ([name] if on else [])))


def switches():
    names, listed = seen(), parts(SETTINGS.store.games)
    text = (
        "Switch on the ones that should change your status, or none for every game"
        if names
        else "Play something with this plugin on, and it shows up here"
    )
    rows = {"seen": {"type": "info", "label": "Games and apps seen lately", "description": text}}
    for name in names:
        rows[f"app:{name}"] = {
            "type": "bool",
            "label": name,
            "description": "",
            "get": lambda name=name: bool(places(name, listed)),
            "set": lambda on, name=name: choose(name, on),
        }
    return rows


def _changed(_value):
    resend_presence()


SETTINGS = define_settings(
    NAME,
    {
        "statusToSet": {
            "type": "select",
            "label": "Status to set",
            "description": "Your status while a game runs",
            "default": "dnd",
            "options": [
                ("online", "Online"),
                ("idle", "Idle"),
                ("dnd", "DND (no notifications)"),
                ("invisible", "Invisible"),
            ],
            "on_change": _changed,
        },
        "games": {
            "type": "string",
            "label": "Only for these games and apps",
            "description": "Names separated by commas, or empty for every game",
            "default": "",
            "on_change": _changed,
        },
    },
    more=switches,
)


def counts(activities):
    """Without a list every game does. An app that isn't a game, such as Spotify, only does if it's on the list."""
    listed = parts(SETTINGS.store.games)
    if not listed:
        return any(isinstance(a, dict) and a.get("type") == PLAYING for a in activities)
    return any(places(name, listed) for name in names_of(activities))


def on_send(op, d):
    p = presence_of(op, d)
    if not p:
        return False
    acts = p.get("activities")
    if not isinstance(acts, list):
        return False
    remember(names_of(acts))
    if not counts(acts):
        return False
    target = SETTINGS.store.statusToSet
    if p.get("status") in (target, "invisible"):
        return False
    p["status"] = target
    return True
