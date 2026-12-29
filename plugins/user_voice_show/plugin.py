# SPDX-License-Identifier: GPL-3.0-or-later
"""Marks who is in voice in the member list, and shows the channel in the mark's tooltip, their full profile and menu.
A click on the mark opens the channel.
READY is partial: in some servers nobody is seen in voice until someone joins or leaves, so the answer says "that oncord
has seen". It also leaves out the channels Phoenix knows, so a server's list is asked for once, when it's needed."""

import threading
import time

import chat_rows
import hidden_channels
import logins
import oncord_guilds
import profile_lines
from oncord_api import CDN, define_settings, guild_names, known_user, user_menu, users_in

NAME = "UserVoiceShow"
DESCRIPTION = "Shows who is in voice, in which channel, and whether you can join"
CATEGORY = "Voice"
NATIVE = True
PARTLY_NATIVE = True
HOW = None
RESTART_NEEDED = False

sections = profile_lines.Sections("voice")
watched = {}  # user id -> True: whose profile was opened

# user id -> "on", "muted", "deaf" or "locked", a space and the channel's id
# channel id -> "?" (more to look up), "+" (a click opens it) or "-", then the tooltip's lines, \x1f between them
MARKS = chat_rows.ChatFile("voice-marks")
NAMES = 10  # in a tooltip
STAGE = 13
EARLY_PER_MINUTE = 6  # servers looked up because someone's mark is on screen
EARLY_PER_HOUR = 60
EVERY = 0.25  # seconds between two writes: a big server has many voice events


SETTINGS = define_settings(
    NAME,
    {
        "memberList": {
            "type": "bool",
            "label": "Member list",
            "description": "Marks people who are in voice, and shows the channel and its people when you point at it",
            "default": True,
            "on_change": lambda _value: write_marks(),
        },
        "hiddenChannels": {
            "type": "bool",
            "label": "Hidden channels",
            "description": "Shows people in channels you can't see too, with a lock and without the name",
            "default": True,
            "on_change": lambda _value: refresh(),
        },
        "lookUp": {
            "type": "bool",
            "label": "Look up channels",
            "description": "Asks Discord once for a server's channels if their names or locks aren't known",
            "default": True,
            "on_change": lambda _value: write_marks(),
        },
        "profile": {
            "type": "bool",
            "label": "Profiles",
            "description": "Shows the voice channel in the full profile",
            "default": True,
            "on_change": lambda _value: show_all(),
        },
    },
)

marks_lock = threading.Lock()
marks = {"was": None, "at": 0.0, "timer": None}
asked_early = {}  # server id -> when


def about(gid, cid, listed):
    """(name or None, "", "locked": you can't join, or "hidden": you can't even see it)"""
    if gid is None:
        return "In a call", ""
    known = oncord_guilds.channel(cid) or {}
    left_out = not known and oncord_guilds.channels_known(gid)  # Discord's list may lack the ones you can't see
    if left_out or cid in listed or oncord_guilds.may_in(cid, oncord_guilds.VIEW_CHANNEL) is False:
        kind = known.get("type") or (listed.get(cid) or {}).get("type")
        return "Hidden stage channel" if kind == STAGE else "Hidden voice channel", "hidden"
    return known.get("name"), "locked" if oncord_guilds.may_in(cid, oncord_guilds.CONNECT) is False else ""


def unknown(gid):
    """Would asking Discord tell more about this server's channels?"""
    if not gid or not SETTINGS.store.lookUp:
        return False
    return oncord_guilds.may(gid, oncord_guilds.ADMINISTRATOR) is None or not oncord_guilds.channels_known(gid)


def name_of(uid):
    person = users.get(uid) or known_user(uid) or {}
    return profile_lines.CONTROL.sub(" ", person.get("global_name") or person.get("username") or "")


def together(uids):
    """Ann, Bob +3 more"""
    names = sorted(filter(None, map(name_of, uids)), key=str.casefold)[:NAMES]
    rest = len(uids) - len(names)
    if not names:
        return f"{rest} {'person' if rest == 1 else 'people'}"
    return ", ".join(names) + (f" +{rest} more" if rest else "")


def lines():
    """Of MARKS."""
    listed, rooms, out = hidden_channels.listed(), {}, {}
    for uid, (gid, cid, sound) in oncord_guilds.voice_places().items():
        rooms.setdefault((gid, cid), {})[uid] = sound
    for (gid, cid), people in rooms.items():
        name, lock = about(gid, cid, listed)
        if lock == "hidden" and not SETTINGS.store.hiddenChannels:
            continue
        where = [name or "A voice channel", gid and oncord_guilds.guild_name(gid), lock == "locked" and "Locked"]
        state = "?" if unknown(gid) else "-" if lock == "hidden" else "+"
        out[cid] = f"{state}{' \u00b7 '.join(t for t in where if t)}\x1f{together(people)}"
        for uid, sound in people.items():
            out[uid] = f"{'locked' if lock else sound} {cid}"
    return out


def write_marks():
    """Now, or once a write is allowed again."""
    with marks_lock:
        wait = marks["at"] + EVERY - time.monotonic()
        if wait > 0:
            if marks["timer"] is None:
                marks["timer"] = threading.Timer(wait, logins.keeping(_late))
                marks["timer"].daemon = True
                marks["timer"].start()
            return
        now = lines() if SETTINGS.store.memberList else {}
        if now == marks["was"]:
            return
        marks.update(was=now, at=time.monotonic())
        MARKS.clear()
        for uid, line in now.items():
            MARKS.set(uid, line)
        MARKS.write()


def _late():
    with marks_lock:
        marks["timer"] = None
    write_marks()


VOICE_EVENTS = {
    "READY", "READY_SUPPLEMENTAL", "GUILD_CREATE", "GUILD_DELETE", "VOICE_STATE_UPDATE", "PASSIVE_UPDATE_V1",
    "PASSIVE_UPDATE_V2", "CALL_CREATE", "CALL_UPDATE", "CALL_DELETE",
}  # fmt: skip
# what changes a channel's name or whether you can join it
PLACE_EVENTS = {
    "GUILD_UPDATE", "CHANNEL_CREATE", "CHANNEL_UPDATE", "CHANNEL_DELETE", "GUILD_ROLE_UPDATE", "GUILD_ROLE_DELETE",
    "GUILD_MEMBER_UPDATE",
}  # fmt: skip
NAMED_EVENTS = {"READY", "READY_SUPPLEMENTAL", "GUILD_CREATE", "VOICE_STATE_UPDATE", "PASSIVE_UPDATE_V2"}
users = {}  # user id -> {"username", "global_name"}


def remember_users(data):
    for u in users_in(data):
        users[str(u["id"])] = {"username": u.get("username") or "", "global_name": u.get("global_name")}


def icon(gid):
    picture = (oncord_guilds.guild(gid) or {}).get("icon")
    return f"{CDN}/icons/{gid}/{picture}.webp?size=100&quality=lossless" if picture else ""


def show(uid):
    place = oncord_guilds.voice_of(uid) if SETTINGS.store.profile else None
    rows = []
    if place:
        server, cid = place
        if server is None:
            rows = [profile_lines.item("In a call", second="Direct Messages")]
        else:
            name, lock = about(server, cid, hidden_channels.listed())
            second = [oncord_guilds.guild_name(server), lock == "locked" and "Locked"]
            if lock != "hidden" or SETTINGS.store.hiddenChannels:
                rows = [
                    profile_lines.item(
                        name or "A voice channel",
                        picture=icon(server),
                        command="" if lock == "hidden" else f"channel {cid}",
                        second=" \u00b7 ".join(t for t in second if t),
                    )
                ]
    sections.set(uid, None, profile_lines.ROWS, "In Voice", rows)


def show_all():
    for uid in list(watched):
        show(uid)


def refresh():
    write_marks()
    show_all()


def early(gid):
    """May a server be asked about before anyone points at a mark? Each once an hour."""
    now = time.monotonic()
    with marks_lock:
        for old in [g for g, at in asked_early.items() if now - at >= 3600]:
            del asked_early[old]
        last_minute = sum(now - at < 60 for at in asked_early.values())
        if gid in asked_early or last_minute >= EARLY_PER_MINUTE or len(asked_early) >= EARLY_PER_HOUR:
            return False
        asked_early[gid] = now
        return True


def look_up(gid):
    """Not as the user's click: the mouse may only pass over a mark."""
    if not unknown(gid):
        return

    def ask():
        oncord_guilds.guild_name(gid, ask=True)
        if oncord_guilds.may(gid, oncord_guilds.ADMINISTRATOR) is None:
            guild_names()  # says what you may do in each server
        oncord_guilds.channels_in(gid, ask=True)
        refresh()

    threading.Thread(target=logins.keeping(ask), daemon=True, name="oncord-voice-look-up").start()


def on_response(req, data):
    opened = profile_lines.opened(req, data)
    if opened:
        watched[opened[0]] = True
        while len(watched) > profile_lines.KEEP:
            watched.pop(next(iter(watched)))
        show(opened[0])
        if SETTINGS.store.profile:
            look_up((oncord_guilds.voice_of(opened[0]) or (None,))[0])
    return False


def on_dispatch(event, data):
    if event in NAMED_EVENTS and isinstance(data, dict):
        remember_users(data)
        for uid in list(watched):
            if event != "VOICE_STATE_UPDATE" or uid == str(data.get("user_id")):
                show(uid)
    if event == "GUILD_MEMBER_UPDATE" and str((data.get("user") or {}).get("id")) != oncord_guilds.me["id"]:
        return False
    if event in VOICE_EVENTS or event in PLACE_EVENTS:
        write_marks()
    return False


def on_command(args):
    """From native.list.c."""
    what, _, which = args.partition(" ")
    if what == "marks":
        write_marks()
    elif what in ("shown", "person"):  # their mark is on screen, or the mouse on it
        gid = (oncord_guilds.voice_of(which) or (None,))[0]
        if what == "person" or (unknown(gid) and early(gid)):
            look_up(gid)


def menu_voice(uid, gid):
    name = name_of(uid) or "That person"
    place = oncord_guilds.voice_of(uid)
    if place is None:
        return f"{name} isn't in a voice channel that oncord has seen."
    server, cid = place
    if server is None:
        return f"{name} is in a call in a DM or group."
    where = oncord_guilds.guild_name(server, ask=True) or "a server"
    listed = hidden_channels.listed()
    if about(server, cid, listed)[1] != "hidden":
        oncord_guilds.channel(cid, ask=True)
    channel, lock = about(server, cid, listed)
    if lock == "hidden":
        return f"{name} is in a {channel[0].lower()}{channel[1:]} on {where}."
    return f"{name} is in {channel or 'a voice channel'} on {where}{", but you can't join it" if lock else ''}."


write_marks()
user_menu(NAME, "find", "Find Voice Channel", menu_voice)
