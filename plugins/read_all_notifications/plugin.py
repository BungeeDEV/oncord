# SPDX-License-Identifier: GPL-3.0-or-later
# Parts are based on Vencord's ReadAllNotificationsButton (index.tsx), GPL-3.0-or-later,
# Copyright (c) 2022 Vendicated and contributors.
# Other parts are based on phoecord's read_all_notifications.rs, GPL-3.0-or-later,
# Copyright (C) 2026 Cheterin Group. Changed for oncord, December 2026.
"""Marks every server channel and joined thread as read, after a yes, with /read-states/ack-bulk. A channel Discord
gave no read mark for (never opened, or unchanged in Phoenix's cache) counts from when you joined the server."""

import collections
import re
import threading
import time
from datetime import datetime

import chat_rows
import hidden_channels
import oncord_guilds
from logs import log
from oncord_api import (
    Ask,
    api,
    ask_menu,
    connected_accounts,
    created_ms,
    define_settings,
    id_number,
    is_muted,
    json_body,
    my_id,
    notify,
    send_event,
    user_action,
)

NAME = "ReadAllNotifications"
DESCRIPTION = "Marks what is unread in all your servers as read, after asking you"
CATEGORY = "Servers & Members"
NATIVE = True
PARTLY_NATIVE = True
HOW = None
RESTART_NEEDED = False

FILE = chat_rows.ChatFile("read-all")  # @text: what the button says
READ_ALL, SURE = "Read All", "Sure?"
ASK_FOR = 20.0  # seconds the button says "Sure?"
NOT_BEFORE = 1.0  # a double click on "Read All" is no yes

SETTINGS = define_settings(
    NAME,
    {
        "askFirst": {
            "type": "bool",
            "label": "Ask first",
            "description": "Asks before it marks anything as read, which you can't undo",
            "default": True,
        },
        "includeThreads": {
            "type": "bool",
            "label": "Include threads and posts",
            "description": "Marks the threads and forum posts you follow as read too",
            "default": True,
        },
        "includeMuted": {
            "type": "bool",
            "label": "Include muted",
            "description": "Marks muted servers and channels as read too",
            "default": True,
        },
        "includePings": {
            "type": "bool",
            "label": "Include pings",
            "description": "Marks channels where someone pinged you as read too",
            "default": True,
        },
        "includeDMs": {
            "type": "bool",
            "label": "Include DMs",
            "description": "Marks DMs and groups as read too",
            "default": False,
        },
        "skipServers": {
            "type": "string",
            "label": "Servers to skip",
            "description": "The IDs of servers that stay unread, with commas between them",
            "default": "",
        },
    },
)

THREAD_TYPES = (10, 11, 12)
CATEGORY_CHANNEL = 4

BATCH = 100  # channels per request, Discord's limit
TRIES = 5  # per batch, when Discord says wait or has a problem
LONGEST_WAIT = 120.0  # seconds; if Discord wants more, the rest stays unread
SPLITS = 20  # per click: how often a refused batch is halved to get round the channel Discord doesn't like

ACK = re.compile(r"^/channels/(\d+)/messages/(\d+)/ack$")


class Marks:
    """Of one account."""

    def __init__(self):
        self.read = {}  # channel id -> last read message id; "0": never read, but it has a ping for you
        self.kind = {}  # channel id -> "thread" (one you're in) | "dm"
        self.pinged = set()  # channel ids
        self.levels = {}  # server id, or None for DMs -> your user_guild_settings for it


_marks = {}  # account id -> its Marks


def marks():
    """Those of an account that logged out are forgotten once another one is here."""
    me = my_id()
    if me not in _marks:
        for other in set(_marks) - connected_accounts():
            del _marks[other]
    return _marks.setdefault(me, Marks())


def note_thread(t):
    """One you're in; archived ones are left alone."""
    if not isinstance(t, dict) or not t.get("id"):
        return
    if (t.get("thread_metadata") or {}).get("archived"):
        forget(t["id"])
    else:
        marks().kind[t["id"]] = "thread"


def forget(cid):
    for d in (marks().read, marks().kind):
        d.pop(cid, None)
    marks().pinged.discard(cid)


def joined(thread):
    """READY's guild threads are only yours."""
    mine = my_id()
    return bool(thread.get("member")) or (mine is not None and thread.get("owner_id") == mine)


def note_read_states(rs):
    entries = rs.get("entries") if isinstance(rs, dict) else rs
    for e in entries or []:
        if isinstance(e, dict) and e.get("id") and e.get("read_state_type", 0) == 0:
            if id_number(e.get("last_message_id") or "0") or e.get("mention_count"):
                marks().read[e["id"]] = e.get("last_message_id") or "0"
            (marks().pinged.add if e.get("mention_count") else marks().pinged.discard)(e["id"])


def note_levels(entries):
    for e in entries or []:
        if isinstance(e, dict):
            marks().levels[e.get("guild_id")] = e


def pings_me(message):
    if message.get("mention_everyone"):
        return True
    if any(isinstance(u, dict) and u.get("id") == my_id() for u in message.get("mentions") or []):
        return True
    roles = message.get("mention_roles")
    return bool(roles) and not oncord_guilds.member_roles(message.get("guild_id")).isdisjoint(roles)


EVENTS = (
    "READY",
    "READY_SUPPLEMENTAL",
    "GUILD_CREATE",
    "CHANNEL_DELETE",
    "THREAD_DELETE",
    "THREAD_CREATE",
    "THREAD_UPDATE",
    "THREAD_LIST_SYNC",
    "THREAD_MEMBER_UPDATE",
    "THREAD_MEMBERS_UPDATE",
    "MESSAGE_CREATE",
    "MESSAGE_ACK",
    "USER_GUILD_SETTINGS_UPDATE",
)


def on_dispatch(event, data):
    if not isinstance(data, dict):
        return False
    read, kind = marks().read, marks().kind
    if event == "READY":
        states = data.get("read_state")
        if not (isinstance(states, dict) and states.get("partial")):  # else only what changed since the last login
            read.clear()
            kind.clear()
            marks().pinged.clear()
        levels = data.get("user_guild_settings")
        if isinstance(levels, dict):
            if not levels.get("partial"):
                marks().levels.clear()
            levels = levels.get("entries")
        note_levels(levels)
        for guild in data.get("guilds") or []:
            for t in (guild.get("threads") or []) if isinstance(guild, dict) else []:
                note_thread(t)
        for c in data.get("private_channels") or []:
            if isinstance(c, dict) and c.get("id"):
                kind[c["id"]] = "dm"
        note_read_states(data.get("read_state"))
    elif event == "READY_SUPPLEMENTAL":
        note_read_states(data.get("read_state"))
    elif event == "GUILD_CREATE":
        for t in data.get("threads") or []:
            if isinstance(t, dict) and joined(t):
                note_thread(t)
    elif event in ("CHANNEL_DELETE", "THREAD_DELETE") and data.get("id"):
        forget(data["id"])
    elif event in ("THREAD_CREATE", "THREAD_UPDATE"):
        if data.get("id") in kind or joined(data):
            note_thread(data)
    elif event == "THREAD_LIST_SYNC":
        mine = {m.get("id") for m in data.get("members") or [] if isinstance(m, dict)}
        for t in data.get("threads") or []:
            if isinstance(t, dict) and (t.get("id") in mine or joined(t)):
                note_thread(t)
    elif event == "THREAD_MEMBER_UPDATE" and data.get("id"):
        kind.setdefault(data["id"], "thread")
    elif event == "THREAD_MEMBERS_UPDATE" and data.get("id"):
        if my_id() in (data.get("removed_member_ids") or []):
            forget(data["id"])
    elif event == "MESSAGE_CREATE" and data.get("channel_id") and data.get("id"):
        c = data["channel_id"]
        if c not in kind and not data.get("guild_id"):
            kind[c] = "dm"
        if (data.get("author") or {}).get("id") == my_id():
            read[c] = data["id"]
            marks().pinged.discard(c)
        elif pings_me(data):
            marks().pinged.add(c)
    elif event == "MESSAGE_ACK" and data.get("channel_id") and data.get("message_id"):
        read[data["channel_id"]] = data["message_id"]
        (marks().pinged.add if data.get("mention_count") else marks().pinged.discard)(data["channel_id"])
    elif event == "USER_GUILD_SETTINGS_UPDATE":
        note_levels([data])
    return False


def on_request(req):
    """What Phoenix itself marks as read (or, by hand, as unread)."""
    if req.method != "POST":
        return
    read = marks().read
    m = ACK.match(req.oncord_path)
    if m:
        read[m.group(1)] = m.group(2)
        body = json_body(req)
        pings = isinstance(body, dict) and body.get("mention_count")
        (marks().pinged.add if pings else marks().pinged.discard)(m.group(1))
    elif req.oncord_path == "/read-states/ack-bulk":
        body = json_body(req)
        for r in (body.get("read_states") if isinstance(body, dict) else None) or []:
            if isinstance(r, dict) and r.get("read_state_type", 0) == 0 and r.get("channel_id") and r.get("message_id"):
                read[str(r["channel_id"])] = str(r["message_id"])
                marks().pinged.discard(str(r["channel_id"]))


def kind_of(c):
    kind = marks().kind
    if c["type"] == CATEGORY_CHANNEL:
        return None
    if c["type"] in THREAD_TYPES or kind.get(c["id"]) == "thread":
        return "thread" if kind.get(c["id"]) == "thread" and not c["archived"] else None
    if c["guild_id"]:
        return "guild"
    if c["type"] in (1, 3) or kind.get(c["id"]) == "dm":
        return "dm"
    return None


def joined_ms(gid):
    """When you joined the server, or 0 if READY left it out."""
    try:
        return datetime.fromisoformat((oncord_guilds.guild(gid) or {}).get("joined_at")).timestamp() * 1000
    except (TypeError, ValueError):
        return 0


def muted(c, by_id):
    """Itself, its category or forum, or its server."""
    entry = marks().levels.get(c["guild_id"]) or {}
    if is_muted(entry):
        return True
    own = {o.get("channel_id"): o for o in entry.get("channel_overrides") or [] if isinstance(o, dict)}
    forum = by_id.get(c["parent_id"]) or {}
    return any(is_muted(own.get(place)) for place in (c["id"], c["parent_id"], forum.get("parent_id")))


def unread():
    here, s = marks(), SETTINGS.store
    kinds = {"guild"} | ({"thread"} if s.includeThreads else set()) | ({"dm"} if s.includeDMs else set())
    channels = oncord_guilds.all_channels()
    by_id = {c["id"]: c for c in channels}
    closed = {c["id"] for c in channels if c["hidden"]} | set(hidden_channels.listed())  # you can't open them
    skipped = set(re.findall(r"\d+", s.skipServers))
    joined = {}

    def is_new(c):
        last, seen, gid = c["last_message_id"], here.read.get(c["id"]), c["guild_id"]
        if seen is not None:
            return id_number(last) > id_number(seen)
        if not gid or not id_number(last):  # READY has a mark for each unread DM
            return False
        if gid not in joined:
            joined[gid] = joined_ms(gid)
        return created_ms(last) > joined[gid]

    return [
        (c["id"], c["last_message_id"])
        for c in channels
        if c["last_message_id"]
        and c["id"] not in closed
        and not (c["type"] in THREAD_TYPES and c["parent_id"] in closed)  # a closed category says nothing
        and kind_of(c) in kinds
        and c["guild_id"] not in skipped
        and is_new(c)
        and (s.includePings or not c["guild_id"] or c["id"] not in here.pinged)  # a DM is no ping
        and (s.includeMuted or not muted(c, by_id))
    ]


def send(batch):
    """The last status. Marking the same twice changes nothing, so it's sent again when Discord says wait or has a
    problem; api() waits before the next try."""
    status = 0
    for _ in range(TRIES):
        status, answer = api(
            "POST",
            "/read-states/ack-bulk",
            {"read_states": [{"channel_id": c, "message_id": m, "read_state_type": 0} for c, m in batch]},
        )
        if status not in (0, 429) and status < 500:
            break
        if isinstance(answer, dict) and answer.get("oncord"):  # longer than api() waits by itself
            if answer["retry_after"] > LONGEST_WAIT:
                break
            time.sleep(answer["retry_after"])
    return status


def mark(todo):
    """(channels done, error text or None)"""
    here, done, refused, splits = marks(), 0, 0, SPLITS
    batches = collections.deque(todo[i : i + BATCH] for i in range(0, len(todo), BATCH))
    while batches:
        batch = batches.popleft()
        status = send(batch)
        if 200 <= status < 300:
            for c, m in batch:
                here.read[c] = m
                here.pinged.discard(c)
                send_event(
                    "MESSAGE_ACK", {"channel_id": c, "message_id": m, "version": 0, "mention_count": 0, "flags": 0}
                )
            done += len(batch)
            continue
        log.warning("ReadAllNotifications: Discord said %s to %s channels", status or "nothing", len(batch))
        if status not in (400, 403, 404):  # the next batch would fare no better
            said = "Discord said no ({}) after {} of {} channels. Try again later for the rest."
            return done, said.format(status or "no answer", done, len(todo))
        if len(batch) > 1 and splits:
            splits -= 1
            half = len(batch) // 2
            batches.extend((batch[:half], batch[half:]))
        else:
            refused += len(batch)
    return done, f"{plural(done, 'channel')} now read. Discord refused {refused}." if refused else None


def plural(n, word):
    return "{} {}{}".format(n, word, "" if n == 1 else "s")


def read_all(todo):
    still, read = dict(unread()), marks().read  # or read since the question
    todo = [(c, m) for c, m in todo if c in still and id_number(m) > id_number(read.get(c))]
    done, error = mark(todo)
    return error or "Done: {} now read.".format(plural(done, "channel"))


def ask_all(_gid):
    todo = unread()  # the yes marks these, up to the messages they have now
    if not todo:
        return "Nothing unread."
    if not SETTINGS.store.askFirst:
        return read_all(todo)
    count, account = plural(len(todo), "Channel"), my_id()
    dms = " and DMs" if SETTINGS.store.includeDMs else ""

    def yes():
        if account != my_id():
            return "You changed accounts, so nothing was marked as read."
        return read_all(todo)

    return Ask(
        f"Mark {count.lower()} as read, in all your servers{dms}? You can't undo it.",
        f"Yes, Mark {count} as Read",
        yes,
    )


button_lock = threading.Lock()
question = {"ask": None, "since": 0.0}


def label(text):
    if FILE.option("text", text):
        FILE.write()


def close_question(ask):
    """Unless another question is open by now."""
    with button_lock:
        if question["ask"] is ask:
            question["ask"] = None
            label(READ_ALL)


def on_button(text):
    """text: what the button said. The first click asks, a second one within ASK_FOR is the yes."""
    if button_lock.locked():  # a double click, or still marking without a question
        return None
    with button_lock:
        open_ask, age = question["ask"], time.monotonic() - question["since"]
        if text == SURE:
            if open_ask is None or age < NOT_BEFORE:
                return None
            question["ask"] = None
            label(READ_ALL)
        elif open_ask is not None:
            return None
        else:
            ask = ask_all(None)
            if not isinstance(ask, Ask):
                return ask
            question.update(ask=ask, since=time.monotonic())
            label(SURE)
    if text == SURE:
        return open_ask.do()
    end = threading.Timer(ASK_FOR, close_question, (ask,))
    end.daemon = True
    end.start()
    return f'{ask.text} If so, click "{SURE}" within {ASK_FOR:.0f} seconds.'


def on_command(args):
    text = args.removeprefix("click ")
    if text not in (READ_ALL, SURE):
        return

    def run():
        answer = on_button(text)
        if answer:
            notify(answer)

    threading.Thread(target=user_action(run), daemon=True, name="oncord-read-all").start()


label(READ_ALL)
ask_menu("server", NAME, "all", "Mark All Servers as Read", ask_all)
