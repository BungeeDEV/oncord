# SPDX-License-Identifier: GPL-3.0-or-later
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "tests"))
from parity_common import P, set_setting, turn_on  # noqa: E402

import oncord
import oncord_api
import plugin_commands

N = "AutoDndWhilePlaying"


def phoenix(status, *names, kind=0):
    """The status others see when Phoenix sends this."""
    d = {"status": status, "since": 0, "afk": False, "activities": [{"name": n, "type": kind} for n in names]}
    oncord.apply_send(3, d)
    return d["status"]


def rows():
    return {
        r[4]: r for r in plugin_commands.plugin_setting_rows() if r[0] == N and (r[1] == "seen" or r[1][:4] == "app:")
    }


def test_parity_auto_dnd_while_playing():
    pl = P[N]
    turn_on(N)

    d = pl.SETTINGS.defs["statusToSet"]
    assert d["type"] == "select" and d["default"] == "dnd" and d["description"] == "Your status while a game runs"
    assert d["options"] == [
        ("online", "Online"),
        ("idle", "Idle"),
        ("dnd", "DND (no notifications)"),
        ("invisible", "Invisible"),
    ]
    assert pl.SETTINGS.store.statusToSet == "dnd"

    GAME = {"name": "Minecraft", "type": 0}
    SONG = {"name": "Spotify", "type": 2}

    def phoenix(status, acts=(GAME,), op=3):
        p = {"status": status, "since": 0, "afk": False, "activities": list(acts)}
        d = {"token": "x", "presence": p} if op == 2 else p
        oncord.apply_send(op, d)
        return p["status"]

    assert phoenix("online") == "dnd"
    assert phoenix("idle") == "dnd"
    assert phoenix("dnd") == "dnd"
    assert phoenix("invisible") == "invisible"
    assert phoenix("online", op=2) == "dnd", "identify's first presence too"
    assert phoenix("online", acts=[SONG]) == "online"
    assert phoenix("idle", acts=[]) == "idle"

    set_setting(N, "statusToSet", "Idle")
    assert pl.SETTINGS.store.statusToSet == "idle"
    assert phoenix("online") == "idle" and phoenix("dnd") == "idle" and phoenix("invisible") == "invisible"
    set_setting(N, "statusToSet", "invisible")
    assert phoenix("online") == "invisible" and phoenix("dnd") == "invisible"
    set_setting(N, "statusToSet", "online")
    assert phoenix("dnd") == "online" and phoenix("idle") == "online" and phoenix("invisible") == "invisible"

    turn_on()
    assert phoenix("online") == "online", "off: unchanged"
    print("AutoDndWhilePlaying parity ok")


def test_only_these():
    turn_on(N)
    assert phoenix("online", "Minecraft") == "dnd", "empty: every game"
    set_setting(N, "games", " minecraft ,Rainbow Six Siege, cs2.exe,, Warhammer 40,000: Space Marine 2")
    for name in (
        "Minecraft", "MINECRAFT", "Rainbow Six\u00ae  Siege", "CS2", "cs2.exe", "Warhammer 40,000: Space Marine 2",
    ):  # fmt: skip
        assert phoenix("online", name) == "dnd", name
    for name in ("Celeste", "Minecraft 2", "Mine", "Space Marine 2", "", ","):
        assert phoenix("online", name) == "online", name

    set_setting(N, "games", " , ")
    assert phoenix("online", "Celeste") == "dnd", "only commas: empty"
    set_setting(N, "games", "")
    assert phoenix("online", "Spotify", kind=2) == "online", "music is no game"
    set_setting(N, "games", "spotify")
    assert phoenix("online", "Spotify", kind=2) == "dnd", "unless you chose it"
    assert phoenix("online", "Spotify", kind=4) == "online", "a custom status is no app"


def test_two_games_and_their_end():
    turn_on(N)
    set_setting(N, "games", "Minecraft")
    assert phoenix("online", "Celeste") == "online"
    assert phoenix("online", "Celeste", "Minecraft") == phoenix("online", "Minecraft", "Celeste") == "dnd"
    assert phoenix("online", "Celeste") == "online", "the listed one closed, the other still runs"
    assert phoenix("online", "Minecraft") == "dnd"
    assert phoenix("online") == "online"


def test_status_changed_by_hand():
    """Phoenix always sends the status you picked, so there is nothing to put back wrongly."""
    turn_on(N)
    set_setting(N, "games", "Minecraft")
    assert phoenix("online", "Minecraft") == "dnd"
    assert phoenix("idle", "Minecraft") == "dnd", "picked during the game"
    assert phoenix("idle") == "idle", "and there after it"
    assert phoenix("invisible", "Minecraft") == "invisible" and phoenix("invisible") == "invisible"
    assert phoenix("dnd", "Minecraft") == "dnd" and phoenix("dnd") == "dnd", "your own Do Not Disturb stays"
    assert phoenix("idle", "Celeste") == "idle"


def test_seen_lately():
    resends = []
    before, oncord_api.hooks["resend_presence"] = oncord_api.hooks["resend_presence"], lambda: resends.append(1)
    pl = P[N]
    try:
        turn_on(N)
        assert list(rows()) == ["Games and apps seen lately"]
        assert rows()["Games and apps seen lately"][5].startswith("Play something")
        phoenix("invisible", "Celeste")
        phoenix("online", "Warhammer 40,000: Space Marine 2", "Celeste")
        assert list(rows())[1:] == ["Warhammer 40,000: Space Marine 2", "Celeste"]
        assert all(r[2:4] == ("bool", False) for r in list(rows().values())[1:]), "none on: every game"

        def switch(name, on):
            plugin_commands.set_plugin_setting(N, f"app:{name}", "1" if on else "0")

        switch("Warhammer 40,000: Space Marine 2", True)
        assert len(resends) == 1, "it applies at once"
        assert pl.SETTINGS.store.games == "Warhammer 40,000: Space Marine 2"
        assert phoenix("online", "Celeste") == "online"
        assert phoenix("online", "Warhammer 40,000: Space Marine 2") == "dnd"
        set_setting(N, "games", "Tetris, celeste, " + pl.SETTINGS.store.games)
        assert rows()["Celeste"][3] is True, "typed names show as switched on"
        switch("Warhammer 40,000: Space Marine 2", False)
        assert pl.SETTINGS.store.games == "Tetris, celeste"
        switch("Celeste", False)
        switch("Celeste", False)
        assert pl.SETTINGS.store.games == "Tetris" and rows()["Celeste"][3] is False
        switch("Celeste", True)
        switch("Celeste", True)
        assert pl.SETTINGS.store.games == "Tetris, Celeste"

        for n in range(40):
            phoenix("online", f"Game {n}")
        assert len(oncord_api.config(N)["seen"]) == 15 and "Game 39" in rows() and "Celeste" not in rows()
        assert phoenix("online", "Celeste") == "dnd", "still chosen"
    finally:
        oncord_api.hooks["resend_presence"] = before


def test_settings_cant_be_saved():
    turn_on(N)
    pl = P[N]
    save = pl.save_config

    def busy(*_args):
        raise PermissionError(13, "in use")

    pl.save_config = busy
    try:
        assert phoenix("online", "Celeste") == "dnd"
    finally:
        pl.save_config = save


if __name__ == "__main__":
    test_parity_auto_dnd_while_playing()
    test_only_these()
    test_two_games_and_their_end()
    test_status_changed_by_hand()
    test_seen_lately()
    test_settings_cant_be_saved()
    print("AutoDndWhilePlaying games ok")
