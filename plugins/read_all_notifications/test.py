# SPDX-License-Identifier: GPL-3.0-or-later
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "tests"))
from helpers import PATH, FakeApi, temp_xdg, wait_for

temp_xdg()  # before the plugins load, so their native-*.txt go here
from parity_common import ME, P, dispatch, menu, send, sent, set_setting, turn_on

import account
import hidden_channels
from discord_data import OBFUSCATED


def test_parity_read_all_notifications():
    NAME = "ReadAllNotifications"
    pl = P[NAME]
    calls = []
    pl.api = FakeApi(calls=calls, miss=(200, {}), fresh=True)
    turn_on(NAME)
    assert pl.SETTINGS.store.includeDMs is False

    dispatch(
        "READY",
        {
            "user": {"id": ME},
            "guilds": [
                {
                    "id": "g",
                    "channels": [
                        {"id": "cat", "type": 4, "last_message_id": "99"},
                        {"id": "c1", "type": 0, "last_message_id": "20"},
                        {"id": "c2", "type": 0, "last_message_id": "5"},
                        {"id": "v1", "type": 2, "last_message_id": "8"},
                    ],
                    "threads": [{"id": "t1", "type": 11, "last_message_id": "40", "member": {}}],
                }
            ],
            "private_channels": [{"id": "d1", "type": 1, "last_message_id": "30"}],
            "read_state": {
                "entries": [
                    {"id": "c1", "last_message_id": "10"},
                    {"id": "c2", "last_message_id": "5"},
                    {"id": "v1", "last_message_id": "1"},
                    {"id": "t1", "last_message_id": "1"},
                ]
            },
        },
    )
    dispatch("THREAD_CREATE", {"id": "t2", "type": 11, "guild_id": "g", "last_message_id": "50", "owner_id": "77"})
    dispatch("THREAD_CREATE", {"id": "t3", "type": 11, "guild_id": "g", "last_message_id": "60", "owner_id": ME})
    dispatch("MESSAGE_ACK", {"channel_id": "t3", "message_id": "60"})
    dispatch("MESSAGE_CREATE", {"id": "61", "channel_id": "t3", "guild_id": "g", "author": {"id": "77"}})
    assert sorted(c for c, _ in pl.unread()) == ["c1", "t1", "t3", "v1"], pl.unread()
    dispatch("THREAD_UPDATE", {"id": "t3", "type": 11, "guild_id": "g", "thread_metadata": {"archived": True}})
    assert sorted(c for c, _ in pl.unread()) == ["c1", "t1", "v1"]
    dispatch("MESSAGE_ACK", {"channel_id": "v1", "message_id": "8"})

    asked = menu("server", NAME, "all", "5")
    assert asked.startswith("Mark 2 channels as read") and "Yes, Mark 2 Channels as Read" in asked, asked
    assert not calls, "nothing is sent before the yes"
    assert "2 channels" in menu("server", NAME, "all-yes", "5")
    assert calls[0][1] == "/read-states/ack-bulk" and len(calls[0][2]["read_states"]) == 2
    assert {r["channel_id"]: r["message_id"] for r in calls[0][2]["read_states"]} == {"c1": "20", "t1": "40"}
    assert sum(1 for e, _ in sent if e == "MESSAGE_ACK") == 2
    assert menu("server", NAME, "all", "5") == "Nothing unread."
    set_setting(NAME, "includeDMs", True)
    assert menu("server", NAME, "all", "5") == "Nothing unread.", "no read mark: Discord never said it's unread"
    dispatch("MESSAGE_ACK", {"channel_id": "d1", "message_id": "29"})
    assert "and DMs" in menu("server", NAME, "all", "5")
    assert "1 channel" in menu("server", NAME, "all-yes", "5")
    assert calls[-1][2]["read_states"][0]["channel_id"] == "d1"
    dispatch("GUILD_DELETE", {"id": "g"})
    dispatch("MESSAGE_CREATE", {"id": "70", "channel_id": "c1", "guild_id": "g", "author": {"id": "77"}})
    assert pl.unread() == []

    # A partial READY lists only channels with new messages, and read marks only where they changed.
    import oncord_api

    asked_for = []
    oncord_api.api = FakeApi({}, asked_for, record=PATH, fresh=True)
    set_setting(NAME, "includeDMs", False)
    dispatch(
        "READY",
        {
            "user": {"id": ME},
            "guilds": [
                {
                    "id": "p",
                    "data_mode": "partial",
                    "partial_updates": {},
                    "threads": [],
                    "channel_updates": [{"id": f"70{i}", "last_message_id": "9"} for i in range(5)],
                }
            ],
            "private_channels": [],
            "read_state": {
                "entries": [
                    {"id": "700", "last_message_id": "3"},
                    {"id": "701", "last_message_id": "0", "mention_count": 0},
                    {"id": "702", "last_message_id": None, "mention_count": 2},
                    {"id": "704", "last_message_id": "2"},
                ]
            },
        },
    )
    assert pl.unread() == [(f"70{i}", "9") for i in range(5)], pl.unread()
    for c in ("701", "703"):
        dispatch("MESSAGE_ACK", {"channel_id": c, "message_id": "9"})
    send("POST", "/api/v9/channels/700/messages/9/ack", {"token": None})
    assert [c for c, _ in pl.unread()] == ["702", "704"]
    send("POST", "/api/v9/channels/700/messages/8/ack", {"manual": True, "mention_count": 0})
    assert [c for c, _ in pl.unread()] == ["700", "702", "704"]
    send("POST", "/api/v9/read-states/ack-bulk", {"read_states": [{"channel_id": "704", "message_id": "9"}]})
    calls.clear()
    asked = menu("server", NAME, "all", "5")
    assert asked.startswith("Mark 2 channels as read"), asked
    dispatch("MESSAGE_ACK", {"channel_id": "700", "message_id": "9"})
    dispatch("MESSAGE_CREATE", {"id": "20", "channel_id": "702", "guild_id": "p", "author": {"id": "77"}})
    assert menu("server", NAME, "all-yes", "5") == "Done: 1 channel now read."
    assert [r for c in calls for r in c[2]["read_states"]] == [
        {"channel_id": "702", "message_id": "9", "read_state_type": 0}
    ]
    assert pl.unread() == [("702", "20")]
    assert asked_for == [], asked_for
    print("ReadAllNotifications parity ok")

    file, told = pl.FILE.path, []
    pl.notify = told.append

    def button():
        return file.read_text(encoding="utf-8").split("\t")[1].strip()

    assert button() == "Read All"
    calls.clear()
    assert pl.on_button("Sure?") is None and calls == []
    assert pl.on_button("Read All").startswith("Mark 1 channel as read"), "the question"
    assert button() == "Sure?" and calls == []
    assert pl.on_button("Read All") is None and pl.on_button("Sure?") is None and calls == []
    pl.question["since"] -= 2
    pl.on_command("click Sure?")
    assert wait_for(lambda: told == ["Done: 1 channel now read."]), told
    assert button() == "Read All" and len(calls) == 1 and pl.unread() == []
    assert pl.on_button("Read All") == "Nothing unread." and button() == "Read All"
    dispatch("MESSAGE_CREATE", {"id": "30", "channel_id": "702", "guild_id": "p", "author": {"id": "77"}})
    pl.ASK_FOR = 0.1
    pl.on_button("Read All")
    assert wait_for(lambda: button() == "Read All") and pl.question["ask"] is None and len(calls) == 1

    set_setting(NAME, "askFirst", False)
    assert pl.on_button("Read All") == "Done: 1 channel now read." and len(calls) == 2 and button() == "Read All"
    dispatch("MESSAGE_CREATE", {"id": "40", "channel_id": "702", "guild_id": "p", "author": {"id": "77"}})
    with pl.button_lock:
        assert pl.on_button("Read All") is None and len(calls) == 2, "a double click"
    assert menu("server", NAME, "all", "5") == "Done: 1 channel now read." and len(calls) == 3
    set_setting(NAME, "askFirst", True)
    print("ReadAllNotifications button ok")


def test_another_account_and_closed_channels():
    NAME = "ReadAllNotifications"
    pl = P[NAME]
    calls = []
    pl.api = FakeApi(calls=calls, miss=(200, {}), fresh=True)
    turn_on(NAME)

    def log_in(uid, entries, partial=False, **flags):
        data = {
            "user": {"id": uid},
            "guilds": [
                {
                    "id": "s",
                    "channels": [
                        {"id": c, "type": 0, "last_message_id": "9", "flags": flags.get(c, 0)} for c in ("801", "802")
                    ]
                    + [
                        {"id": "803", "type": 0, "last_message_id": "9", "parent_id": "cat"},
                        {"id": "cat", "type": 4, "flags": OBFUSCATED},
                    ],
                    "threads": [{"id": "804", "type": 11, "last_message_id": "9", "parent_id": "802"}],
                }
            ],
            "read_state": {"entries": [{"id": c, "last_message_id": "1"} for c in entries], "partial": partial},
        }
        account.on_ready(data)
        dispatch("READY", data)

    def ids():
        return sorted(c for c, _ in pl.unread())

    try:
        log_in(ME, ("801", "802", "803"))
        assert ids() == ["801", "802", "803", "804"]
        log_in(ME, ("801",), partial=True)
        assert ids() == ["801", "802", "803", "804"], "only what changed"
        log_in(ME, ("801",))
        assert pl.marks().read == {"801": "1"}, "a full list replaces the old one"

        assert menu("server", NAME, "all", "5").startswith("Mark 4 channel")
        log_in("555", ("801", "802"), partial=True)
        assert menu("server", NAME, "all-yes", "5") == "You changed accounts, so nothing was marked as read."
        assert not calls and ids() == ["801", "802", "803", "804"]
        turn_on()
        log_in(ME, ("801",))
        turn_on(NAME)
        assert ids() == ["801", "802", "803"], "logged in while the plugin was off"

        log_in(ME, ("801", "802", "804"))
        dispatch("MESSAGE_ACK", {"channel_id": "803", "message_id": "9"})
        assert ids() == ["801", "802", "804"]
        log_in(ME, ("801", "802", "804"), **{"802": OBFUSCATED})
        dispatch("MESSAGE_ACK", {"channel_id": "803", "message_id": "9"})
        assert ids() == ["801"], "neither a closed channel nor a thread in it"
        listed, hidden_channels.listed = hidden_channels.listed, lambda: {"801": {}}
        assert ids() == []
        hidden_channels.listed = listed
        assert menu("server", NAME, "all", "5").startswith("Mark 1 channel")
        dispatch("CHANNEL_UPDATE", {"id": "801", "type": 0, "guild_id": "s", "flags": OBFUSCATED})
        menu("server", NAME, "all-yes", "5")
        assert not calls, "closed since the question"
    finally:
        account.me["id"] = ME


def test_forums_and_settings():
    NAME = "ReadAllNotifications"
    pl = P[NAME]
    turn_on(NAME)

    def at(day, n=0):
        return str((86400_000 * day << 22) + n)  # an id made on that day of 2015

    dispatch(
        "READY",
        {
            "user": {"id": ME},
            "guilds": [
                {
                    "id": "50",
                    "joined_at": "2015-01-11T00:00:00+00:00",
                    "channels": [
                        {"id": "500", "type": 0, "last_message_id": at(5)},
                        {"id": "501", "type": 0, "last_message_id": at(20)},
                        {"id": "502", "type": 15, "last_message_id": at(20)},
                        {"id": "503", "type": 0, "last_message_id": at(20), "parent_id": "509"},
                        {"id": "504", "type": 15, "parent_id": "509"},
                        {"id": "509", "type": 4},
                    ],
                    "threads": [{"id": "505", "type": 11, "last_message_id": at(20), "parent_id": "504", "member": {}}],
                },
                {"id": "60", "channels": [{"id": "600", "type": 2, "last_message_id": at(20)}]},
            ],
            "read_state": {
                "entries": [
                    {"id": "501", "last_message_id": at(12), "mention_count": 1},
                    {"id": "502", "last_message_id": at(20)},
                ]
            },
            "user_guild_settings": {
                "entries": [{"guild_id": "50", "channel_overrides": [{"channel_id": "509", "muted": True}]}]
            },
        },
    )

    def ids():
        return sorted(c for c, _ in pl.unread())

    assert ids() == ["501", "503", "505", "600"], "never opened, but not what is older than you there"
    post = {"id": at(30), "type": 11, "guild_id": "50", "parent_id": "502", "owner_id": "77"}
    dispatch("THREAD_CREATE", post)
    assert "502" not in ids(), "only made visible, not new"
    dispatch("THREAD_CREATE", dict(post, newly_created=True))
    assert ("502", at(30)) in pl.unread(), "a new post makes its forum unread"
    said = {"id": at(31), "channel_id": "506", "channel_type": 11, "guild_id": "50", "author": {"id": "77"}}
    dispatch("MESSAGE_CREATE", said)
    assert "506" not in ids(), "a thread you're not in"

    for key, value, left in (
        ("includeThreads", False, ["501", "502", "503", "600"]),
        ("includeMuted", False, ["501", "502", "600"]),
        ("includePings", False, ["502", "503", "505", "600"]),
        ("skipServers", "7, 50", ["600"]),
    ):
        before = getattr(pl.SETTINGS.store, key)
        set_setting(NAME, key, value)
        assert ids() == left, (key, ids())
        set_setting(NAME, key, before)

    set_setting(NAME, "includePings", False)
    dispatch("MESSAGE_CREATE", dict(said, channel_id="600", guild_id="60", channel_type=2, mentions=[{"id": ME}]))
    assert "600" not in ids()
    dispatch("MESSAGE_ACK", {"channel_id": "600", "message_id": at(31)})
    dispatch("MESSAGE_CREATE", dict(said, id=at(32), channel_id="600", guild_id="60", channel_type=2))
    assert "600" in ids(), "read since the ping"
    set_setting(NAME, "includePings", True)


def test_many_channels():
    NAME = "ReadAllNotifications"
    pl = P[NAME]
    turn_on(NAME)
    todo = [(str(i), "9") for i in range(1000, 1350)]
    slept, answers, batches = [], [], []

    def answer(_method, _path, body):
        got = [r["channel_id"] for r in body["read_states"]]
        batches.append(got)
        return answers.pop(0) if answers else (400, None) if bad.intersection(got) else (200, {})

    pl.api, real_time, bad = answer, pl.time, set()
    pl.time = type("Time", (), {"sleep": staticmethod(slept.append), "monotonic": staticmethod(real_time.monotonic)})
    try:
        held = {"oncord": True, "retry_after": 40.0}
        answers[:] = [(200, {}), (429, {"retry_after": 3}), (0, None), (503, None), (429, held)]
        assert pl.mark(todo) == (350, None) and slept == [40.0], "waits, then goes on"
        assert [len(b) for b in batches] == [100] * 6 + [100, 50]

        bad.add("1120")
        done, error = pl.mark(todo)
        assert done == 349 and error == "349 channels now read. Discord refused 1.", error

        bad.update(c for c, _ in todo)
        batches.clear()
        assert pl.mark(todo)[0] == 0 and len(batches) == 4 + 2 * pl.SPLITS, "it doesn't ask forever"

        bad.clear()
        batches.clear()
        answers[:] = [(200, {})] + [(503, None)] * pl.TRIES
        done, error = pl.mark(todo)
        assert done == 100 and "after 100 of 350" in error and len(batches) == 1 + pl.TRIES
        answers[:] = [(429, dict(held, retry_after=3000.0))]
        assert pl.mark(todo)[0] == 0 and slept == [40.0], "too long to wait for"
    finally:
        pl.time = real_time


if __name__ == "__main__":
    test_parity_read_all_notifications()
    test_another_account_and_closed_channels()
    test_forums_and_settings()
    test_many_channels()
