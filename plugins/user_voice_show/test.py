# SPDX-License-Identifier: GPL-3.0-or-later
"""UserVoiceShow: who is in which voice channel, from gateway voice states."""

import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "tests"))
from helpers import FakeApi, temp_xdg, wait_for

temp_xdg()  # before the plugins load, so their native-*.txt go here
from parity_common import ME, P, answer, dispatch, menu, set_setting, turn_on

import discord_api
import oncord_api
import oncord_guilds
from discord_data import OBFUSCATED


def test_parity_user_voice_show():
    N = "UserVoiceShow"

    def find(uid):
        return menu("user", N, "find", uid)

    turn_on()
    dispatch("VOICE_STATE_UPDATE", {"guild_id": "5", "channel_id": "50", "user_id": "1", "session_id": "x"})
    assert oncord_guilds.voice_of("1") == ("5", "50")

    turn_on(N)
    assert find("1") == "That person is in a voice channel on a server."
    dispatch(
        "READY",
        {
            "user": {"id": ME},
            "users": [
                {"id": "1", "username": "juice", "global_name": "Juice WRLD"},
                {"id": "2", "username": "ski", "global_name": None},
                {"id": "3", "username": "skimask"},
            ],
            "guilds": [
                {
                    "id": "5",
                    "properties": {"name": "No Matter What"},
                    "channels": [{"id": "50", "name": "studio", "type": 2}],
                    "voice_states": [{"channel_id": "50", "user_id": "1", "session_id": "a"}],
                },
                {"id": "6", "data_mode": "partial", "properties": {"name": "Other"}},
            ],
        },
    )
    assert find("1") == "Juice WRLD is in studio on No Matter What."
    assert find("2") == "ski isn't in a voice channel that oncord has seen."

    # voice states come in READY_SUPPLEMENTAL
    dispatch(
        "READY_SUPPLEMENTAL",
        {"guilds": [{"id": "6", "voice_states": [{"channel_id": "60", "user_id": "2", "session_id": "b"}]}]},
    )
    assert find("2") == "ski is in a voice channel on Other."

    dispatch(
        "VOICE_STATE_UPDATE",
        {
            "guild_id": "5",
            "channel_id": "51",
            "user_id": "1",
            "session_id": "a",
            "member": {"user": {"id": "1", "username": "juice", "global_name": "Juice WRLD"}},
        },
    )
    assert find("1") == "Juice WRLD is in a hidden voice channel on No Matter What."
    dispatch("CHANNEL_UPDATE", {"id": "51", "name": "booth", "guild_id": "5"})
    assert find("1") == "Juice WRLD is in booth on No Matter What."
    dispatch("VOICE_STATE_UPDATE", {"guild_id": "5", "channel_id": None, "user_id": "1", "session_id": "a"})
    assert "isn't in a voice" in find("1")

    dispatch(
        "GUILD_CREATE", {"id": "6", "name": "Other", "channels": [{"id": "60", "name": "lounge"}], "voice_states": []}
    )
    assert "isn't in a voice" in find("2")

    dispatch(
        "CALL_CREATE", {"channel_id": "900", "voice_states": [{"user_id": "3", "channel_id": "900", "session_id": "c"}]}
    )
    assert find("3") == "skimask is in a call in a DM or group."
    dispatch("CALL_DELETE", {"channel_id": "900"})
    assert "isn't in a voice" in find("3")

    dispatch("VOICE_STATE_UPDATE", {"guild_id": "5", "channel_id": "50", "user_id": "1", "session_id": "a"})
    dispatch("GUILD_DELETE", {"id": "5"})
    assert "isn't in a voice" in find("1")
    print("UserVoiceShow ok")


def rows_of(text):
    return dict(row.split("\t") for row in text.split("\n") if row)


def test_marks_in_the_member_list():
    N = "UserVoiceShow"
    uv = P[N]
    turn_on(N)

    def says(**want):
        want = {k[1:]: f"{v} 50" for k, v in want.items()}
        text = lambda: uv.MARKS.path.read_text(encoding="utf-8")  # noqa: E731
        people = lambda: {k: v for k, v in rows_of(text()).items() if k != "50"}  # noqa: E731
        return wait_for(lambda: people() == want), text()

    def state(uid, channel="50", **more):
        dispatch("VOICE_STATE_UPDATE", {"guild_id": "5", "channel_id": channel, "user_id": uid, **more})

    dispatch("READY", {"user": {"id": ME}, "guilds": []})
    dispatch(
        "GUILD_CREATE",
        {
            "id": "5",
            "name": "No Matter What",
            "channels": [{"id": "50", "name": "studio", "type": 2}],
            "voice_states": [
                {"channel_id": "50", "user_id": "1"},
                {"channel_id": "50", "user_id": "2", "self_mute": True},
            ],
        },
    )
    assert all(says(_1="on", _2="muted")), says(_1="on", _2="muted")
    state("2", self_mute=True, self_deaf=True)
    state("1", None)
    assert says(_2="deaf")[0], says(_2="deaf")
    state("2")
    assert says(_2="on")[0], says(_2="on")
    set_setting(N, "memberList", False)
    assert says()[0], says()
    set_setting(N, "memberList", True)
    assert says(_2="on")[0], says(_2="on")
    turn_on()
    state("1")
    assert says(_2="on")[0], says(_2="on")
    turn_on(N)
    uv.on_command("marks")
    assert says(_1="on", _2="on")[0], says(_1="on", _2="on")
    print("UserVoiceShow marks ok")


def test_profile():
    uv = P["UserVoiceShow"]
    turn_on("UserVoiceShow")
    uv.sections.clear()

    def text():
        return uv.sections.path.read_text(encoding="utf-8")

    dispatch(
        "GUILD_CREATE",
        {
            "id": "8",
            "name": "Home",
            "channels": [{"id": "80", "name": "sofa", "type": 2}],
            "voice_states": [{"channel_id": "80", "user_id": "21", "session_id": "a"}],
        },
    )
    answer("/api/v9/users/21/profile", {"user": {"id": "21"}})
    assert text().startswith("21\t0\tr\t0\tIn Voice\tsofa\x1f") and "Home" in text(), text()
    assert "\x1fchannel " in text(), text()
    uv.SETTINGS.set("profile", False)
    assert text() == "", "switched off for profiles"
    uv.SETTINGS.set("profile", True)
    assert "Home" in text()
    dispatch("VOICE_STATE_UPDATE", {"guild_id": "8", "channel_id": "80", "user_id": "22", "session_id": "b"})
    assert "22\t" not in text()
    dispatch("VOICE_STATE_UPDATE", {"guild_id": "8", "channel_id": None, "user_id": "21", "session_id": "a"})
    assert text() == ""


def test_locks_and_look_up():
    N = "UserVoiceShow"
    uv = P[N]
    turn_on(N)
    view, connect = oncord_guilds.VIEW_CHANNEL, oncord_guilds.CONNECT

    def says(uid, want, state="+"):
        def line():
            """The mark, and its tooltip's first line."""
            rows = rows_of(uv.MARKS.path.read_text(encoding="utf-8"))
            if uid not in rows:
                return None
            sound, cid = rows[uid].split(" ")
            return f"{rows[cid][0]}{sound} {rows[cid][1:].split(chr(31))[0]}"

        want = want and state + want
        assert wait_for(lambda: line() == want), (uid, line(), want)

    def room(cid, *rules, **more):
        rules = [{"id": i, "allow": str(allow), "deny": str(deny)} for i, allow, deny in rules]
        return {"id": cid, "type": 2, "name": f"room {cid}", "permission_overwrites": rules, **more}

    everything = [
        room("71"),
        room("72", ("7", 0, connect)),
        room("73", ("7", 0, connect), ("r1", connect, 0)),
        room("74", ("7", 0, view), type=13),
        room("75", ("r1", connect, 0), (ME, 0, connect)),
        room("76", name="___hidden___", flags=OBFUSCATED),
    ]
    people = [{"channel_id": c["id"], "user_id": "3" + c["id"], "self_mute": True} for c in everything]
    people.append({"channel_id": "79", "user_id": "379"})  # in no list
    server = {
        "id": "7",
        "properties": {"name": "Club", "owner_id": "99"},
        "roles": [{"id": "7", "permissions": str(view | connect)}, {"id": "r1", "permissions": "0"}],
    }
    ready = {"user": {"id": ME}, "merged_members": [[{"user_id": ME, "roles": ["r1"]}]]}

    def check():
        says("371", "muted room 71 \u00b7 Club")
        says("372", "locked room 72 \u00b7 Club \u00b7 Locked")
        says("373", "muted room 73 \u00b7 Club")
        says("374", "locked Hidden stage channel \u00b7 Club", "-")
        says("375", "locked room 75 \u00b7 Club \u00b7 Locked")
        says("376", "locked Hidden voice channel \u00b7 Club", "-")
        says("379", "locked Hidden voice channel \u00b7 Club", "-")

    oncord_guilds.reset()
    dispatch("READY", {**ready, "guilds": [{**server, "channels": everything, "voice_states": people}]})
    check()
    assert menu("user", N, "find", "376").endswith("is in a hidden voice channel on Club.")
    assert menu("user", N, "find", "372").endswith("is in room 72 on Club, but you can't join it.")
    set_setting(N, "hiddenChannels", False)
    says("374", None)
    says("372", "locked room 72 \u00b7 Club \u00b7 Locked")
    set_setting(N, "hiddenChannels", True)
    dispatch("CHANNEL_UPDATE", {**room("72"), "guild_id": "7"})
    says("372", "muted room 72 \u00b7 Club")
    dispatch("GUILD_MEMBER_UPDATE", {"guild_id": "7", "user": {"id": ME}, "roles": []})
    says("373", "locked room 73 \u00b7 Club \u00b7 Locked")

    # READY leaves out a server's channels when Phoenix knows them: asked for once
    mine = [{"id": "7", "name": "Club", "owner": False, "permissions": str(view | connect)}]
    asked = FakeApi({"/guilds/7/channels": (200, everything), "/users/@me/guilds": (200, mine)})
    real, oncord_api.api, discord_api.api = oncord_api.api, asked, asked
    server["properties"] = {"name": "Club"}
    discord_api._names()["at"] = -1e9
    try:
        oncord_guilds.reset()
        dispatch("READY", {**ready, "guilds": [{**server, "voice_states": people}]})
        says("372", "muted A voice channel \u00b7 Club", "?")
        says("379", "on A voice channel \u00b7 Club", "?")
        set_setting(N, "lookUp", False)
        uv.on_command("person 372")
        time.sleep(0.2)
        uv.on_command("shown 372")
        assert asked.calls == [], "switched off"
        set_setting(N, "lookUp", True)
        uv.asked_early.clear()
        uv.on_command("shown 372")  # nobody has to point at it
        check()
        uv.on_command("person 372")
        uv.on_command("person 1")
        time.sleep(0.2)
        assert [c[1] for c in asked.calls] == ["/users/@me/guilds", "/guilds/7/channels"], asked.calls
    finally:
        oncord_api.api = discord_api.api = real
    print("UserVoiceShow locks ok")


def test_who_is_there_and_early_look_ups():
    uv = P["UserVoiceShow"]
    turn_on("UserVoiceShow")
    oncord_guilds.reset()
    dispatch("READY", {"user": {"id": ME}, "guilds": []})
    crowd = [
        {"channel_id": "91", "user_id": f"4{n:02}", "member": {"user": {"id": f"4{n:02}", "username": f"u{n:02}"}}}
        for n in range(13)
    ]
    crowd[0]["member"]["user"]["global_name"] = "Zoe\tB"
    crowd.append({"channel_id": "91", "user_id": "499"})  # no name known
    crowd.append({"channel_id": "92", "user_id": "498"})
    rooms = [{"id": "91", "name": "big", "type": 2}, {"id": "92", "name": "small", "type": 2}]
    dispatch("GUILD_CREATE", {"id": "9", "name": "Hall", "channels": rooms, "voice_states": crowd})
    now = uv.lines()
    names = ", ".join(f"u{n:02}" for n in range(1, 11))
    assert now["91"][1:] == f"big \u00b7 Hall\x1f{names} +4 more", now["91"]
    assert now["92"][1:] == "small \u00b7 Hall\x1f1 person", now["92"]
    assert uv.together(["400", "401"]) == "u01, Zoe B"

    uv.asked_early.clear()
    assert [uv.early(str(g)) for g in range(8)] == [True] * uv.EARLY_PER_MINUTE + [False] * 2
    assert not uv.early("0"), "each once an hour"
    for g in uv.asked_early:
        uv.asked_early[g] -= 61
    assert uv.early("7") and not uv.early("0")
    for g in uv.asked_early:
        uv.asked_early[g] -= 3600
    assert uv.early("0")
    uv.asked_early.clear()
    print("UserVoiceShow people ok")


if __name__ == "__main__":
    test_profile()
    test_parity_user_voice_show()
    test_marks_in_the_member_list()
    test_locks_and_look_up()
    test_who_is_there_and_early_look_ups()
