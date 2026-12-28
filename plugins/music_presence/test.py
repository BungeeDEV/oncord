# SPDX-License-Identifier: GPL-3.0-or-later
"""MusicPresence: the systems' players -> one activity in the sent presence. No network and no real player."""

import base64
import json
import os
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "tests"))
from parity_common import P, dispatch, notes, set_setting, turn_on  # noqa: E402

import oncord  # noqa: E402
import oncord_api

N = "MusicPresence"
APP = "222333444555666777"
m = P[N]
m.data_dir = lambda: pathlib.Path(tempfile.gettempdir()) / f"oncord-music-{os.getpid()}"
real_ensure = m.ensure_thread
m.ensure_thread = lambda: None  # the tests bring the players themselves
resent, asked, fetched, logged = [], [], [], []
m.log.info = lambda text, *args: logged.append(text % args)
oncord_api.hooks["resend_presence"] = lambda: resent.append(1)


def fake_api(method, path, body=None):
    asked.append((method, path, body))
    return 200, [{"external_asset_path": "external/" + body["urls"][0].rsplit("/", 1)[-1]}]


def fake_fetch(url):
    fetched.append(url)
    return {"results": RESULTS}


RESULTS = [
    {"trackName": "Song", "artistName": "Somebody Else", "artworkUrl100": "https://a.example/wrong/100x100bb.jpg"},
    {
        "trackName": "Song (Live)",
        "artistName": "Band",
        "collectionName": "Hits",
        "artworkUrl100": "https://a.example/h",
    },
    {
        "trackName": "Sóng",
        "artistName": "Band",
        "collectionName": "LP",
        "artworkUrl100": "https://a.example/lp/100x100bb.jpg",
    },
]
m.api, m.fetch = fake_api, fake_fetch


def player(**changes):
    p = {
        "id": "spotify",
        "name": "",
        "playing": True,
        "title": "Song",
        "artist": "Band",
        "album": "LP",
        "position": 30_000,
        "duration": 200_000,
        "updated": None,
        "cover": "https://i.scdn.co/image/abc",
        "url": "https://open.spotify.com/track/1",
    }
    return dict(p, **changes)


def play(*players):
    """Two reads with the same players, as it takes to show them."""
    m.update(list(players))
    m.update(list(players))
    return m.state["activity"]


def fresh(**settings):
    turn_on(N)
    play()
    m._me.update(status="online", session=None)
    for key, value in settings.items():
        set_setting(N, key, value)
    m._failed.clear()
    m._covers.clear()
    for calls in (resent, asked, fetched):
        calls.clear()


def sent_with(*own):
    pres = {"status": "online", "activities": list(own)}
    oncord.apply_send(3, pres)
    return pres["activities"]


def test_activity():
    fresh(applicationId=APP)
    m.update([player()])
    assert m.state["activity"] is None and not resent and not asked, "one read isn't enough"
    m.update([player()])
    a = m.state["activity"]
    assert (a["type"], a["name"], a["details"], a["state"]) == (2, "Spotify", "Song", "Band")
    assert a["application_id"] == APP and a["status_display_type"] == 1
    assert a["assets"] == {"large_image": "mp:external/abc", "large_text": "LP"}
    assert a["details_url"] == "https://open.spotify.com/track/1"
    assert a["timestamps"]["end"] - a["timestamps"]["start"] == 200_000
    assert abs(a["timestamps"]["start"] - (time.time() * 1000 - 30_000)) < 1000
    for _ in range(3):
        m.update([player(position=30_100)])
    assert len(resent) == 1 and len(asked) == 1, "the same song is sent and its cover asked for once"
    custom = {"type": 4, "name": "Custom Status"}
    assert sent_with(custom) == [custom, a]
    m.update([])
    assert m.state["activity"] == a, "a moment without a song, as between two"
    m.update([])
    assert m.state["activity"] is None and sent_with(custom) == [custom]


def test_without_an_application():
    fresh(lookUpCovers=True)
    a = play(player())
    assert a["application_id"] == "0" and "assets" not in a and not asked and not fetched
    set_setting(N, "applicationId", "my app")
    play(player())
    assert not asked


def test_settings():
    fresh(memberList="title", nameFormat="artist", activityType=3, textStyle="upper", showProgress=False)
    a = play(player())
    assert (a["name"], a["details"], a["type"], a["status_display_type"]) == ("BAND", "SONG", 3, 2)
    assert "timestamps" not in a
    fresh(showArtist=False, showLinks=False)
    a = play(player())
    assert "state" not in a and "details_url" not in a and a["status_display_type"] == 2
    fresh(applicationId=APP)
    a = play(player(album="song", url="http://192.168.0.2/private"))
    assert "details_url" not in a and "large_text" not in a["assets"]
    assert len(play(player(title="y" * 300))["details"]) == 128


def test_which_app():
    names = {
        "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify": "Spotify",
        "Spotify.exe": "Spotify",
        "AppleInc.AppleMusicWin_nzyj5cx40ttqa!App": "Apple Music",
        "com.apple.Music": "Apple Music",
        "com.squirrel.TIDAL.TIDAL": "TIDAL",
        "foobar2000.exe": "foobar2000",
        "Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic": "Media Player",
        "vlc.instance7389": "VLC",
        "Some_New.Player.exe": "Some New Player",
    }
    for app, name in names.items():
        assert m.name_app(player(id=app, url=""))["name"] == name, app
    assert m.known_app("compdf.exe") is None, "mpd is a word of its own"
    fresh()
    film = player(id="vlc", url="")
    assert play(film) is None and play(player(id="chrome.exe", url="https://www.youtube.com/watch?v=1")) is None
    assert play(player(id="firefox.instance1", url="https://music.youtube.com/watch?v=1"))["name"] == "YouTube Music"
    set_setting(N, "extraPlayers", "mpv, vlc, chrome, new")
    assert play(film) is None and play(player(id="chrome.exe", url="")) is None, "never, also when named"
    new = player(id="new.exe", url="")
    assert play(new)["name"] == "new"
    set_setting(N, "hiddenPlayers", "New, spotify")
    assert play(new) is None and play(player()) is None
    # the one shown stays while it plays
    fresh()
    tidal = player(id="tidal", url="")
    play(tidal)
    assert play(player(), tidal)["name"] == "TIDAL"
    assert play(player(), dict(tidal, playing=False))["name"] == "Spotify"


def test_says_why_nothing_shows():
    fresh()
    logged.clear()
    film = player(id="OperaSoftware.OperaGXWebBrowser.1", url="", title="Private Film")
    new = player(id="My.Player.exe", url="")
    n = len(notes)
    play(film)
    assert len(notes) == n, "browsers are left alone"
    for _ in range(3):
        play(film, new)
    assert len(notes) == n + 1 and "write My Player under Also show" in notes[-1], "told once"
    assert any("OperaGX" in line and "not shown" in line for line in logged), logged
    play(player(), film)
    sent_with()
    assert "in your status" in logged[-1] and not any("Film" in x or "Song" in x for x in logged), "no songs"
    assert m.name_app(player(id="308046B0AF4A39CB", url=""))["name"] == "Firefox"
    assert m.name_app(player(id="music.youtube.com-1A2B_x!App", url=""))["name"] == "YouTube Music"


def test_application_id_is_kept():
    fresh()
    s = m.SETTINGS

    def written(value):
        """settings.json changes without the user."""
        oncord_api.save_config(N, dict(oncord_api.config(N), applicationId=value))

    s.set("applicationId", APP)
    written("")  # lost, not cleared by the user
    m.restore_app_id()
    assert s.store.applicationId == APP
    n = len(notes)
    token = "x" * 26 + "." + "y" * 6 + "." + "z" * 38
    s.set("applicationId", token)
    assert s.store.applicationId == APP and len(notes) == n + 1 and "bot token" in notes[-1]
    written(token)  # from an older version
    m.restore_app_id()
    assert s.store.applicationId == APP and token not in m.kept_file().read_text()
    s.set("applicationId", "")
    m.restore_app_id()
    assert s.store.applicationId == "", "cleared by the user"


def test_what_apps_get_wrong():
    fresh()
    assert play(player(title="Advertisement")) is None and play(player(title=" ")) is None
    assert play(player(title="Spotify", artist="")) is None
    play(player(id="AppleMusicWin", artist="Band — Song - Single", album="", url=""))
    p = m.now_playing["player"]
    assert (p["artist"], p["album"]) == ("Band", "Song")


def test_position():
    now = m.now_ms()
    p = m.name_app(player())
    start = m.started(p, None, None)
    assert abs(start - (now - 30_000)) < 500
    assert m.started(dict(p, position=31_000), p, start) == start, "about where it should be"
    assert m.started(dict(p, position=90_000), p, start) < start - 50_000, "a jump"
    assert m.started(dict(p, position=30_000), p, start - 60_000) == start - 60_000, "stuck"
    assert m.started(dict(p, position=None), p, start) is None
    # Windows says when the position was right
    old = dict(p, position=0, updated=now - 40_000)
    assert abs(m.position_of(old) - 40_000) < 500
    assert abs(m.position_of(dict(old, playing=False))) == 0
    again = dict(p, position=0, updated=now)
    assert m.started(again, old, now - 40_000) >= now - 500, "the song started over"
    assert m.started(again, dict(old, updated=now - 2000), now - 40_000) == now - 40_000, "an app that always says 0"


def test_paused():
    quiet = player(playing=False)
    fresh()
    play(player())
    assert play(quiet) is None, "off by default"
    fresh(showPaused=True)
    assert play(quiet) is None, "it never played"
    play(player())
    a = play(quiet)
    assert a["state"] == "Band (paused)" and "timestamps" not in a
    m.now_playing["paused"] -= 11 * 60
    assert play(quiet) is None, "after pausedMinutes"
    play(player())
    assert play(player(playing=False, position=199_000)) is None, "over, not paused"


def test_covers():
    fresh(applicationId=APP)
    for link in ("file:///tmp/a.png", "http://a.example/x", "https://192.168.1.2/x", "https://nas.local/x"):
        assert not m.public_picture(link), link
    assert not m.public_picture("https://music.example.org/art?token=1")
    assert "assets" not in play(player(cover="file:///tmp/a.png")) and not fetched, "nothing is looked up unasked"
    set_setting(N, "lookUpCovers", True)
    a = play(player(cover="file:///tmp/a.png"))
    assert asked[-1][2] == {"urls": ["https://a.example/lp/512x512bb.jpg"]} and "assets" in a, "the right album"
    play()
    play(player(cover=""))
    assert len(fetched) == 1, "looked up once"
    assert "assets" not in play(player(title="Unknown", cover=""))
    # no answer: not again right away, and the song shows without its cover
    m.fetch = lambda url: fetched.append(url) or (_ for _ in ()).throw(OSError("offline"))
    try:
        n = len(fetched)
        play(player(title="Other", cover=""))
        m.update([player(title="Other", cover="")])
        assert len(fetched) == n + 1 and m.state["activity"]["details"] == "Other"
    finally:
        m.fetch = fake_fetch
    m.api = lambda *a: asked.append(a) or (429, {"retry_after": 5})
    try:
        n = len(asked)
        play(player(title="Third", cover="https://i.scdn.co/image/new"))
        m.update([player(title="Third", cover="https://i.scdn.co/image/new")])
        assert len(asked) == n + 1
    finally:
        m.api = fake_api


def test_unknown_status():
    """Discord's "unknown" from connecting never goes out as your status."""

    def sends(op, status):
        pres = {"status": status, "activities": []}
        oncord.apply_send(op, pres if op == 3 else {"presence": pres})
        return pres["status"]

    fresh()
    assert sends(2, "unknown") == "unknown", "connecting is left as Discord does it"
    play(player())
    assert m.state["activity"] and not resent, "held: the status isn't known"
    dispatch("READY", {"session_id": "me", "sessions": [{"session_id": "me", "status": "dnd", "activities": []}]})
    assert len(resent) == 1, "the held update goes out"
    assert sends(3, "unknown") == "dnd"
    dispatch(
        "SESSIONS_REPLACE", [{"session_id": "all", "status": "online"}, {"session_id": "me", "status": "invisible"}]
    )
    assert sends(3, "unknown") == "invisible", "this connection's, and invisible stays"
    assert sends(3, "idle") == "idle" and sends(3, "unknown") == "idle"
    play()
    assert sends(3, "unknown") == "idle", "also with nothing playing"


def test_other_activities():
    fresh()
    a = play(player())
    spotify = {"type": 2, "name": "Spotify", "details": "Song", "party": {"id": "spotify:42"}}
    assert sent_with(spotify) == [spotify], "Discord shows Spotify itself"
    dispatch("SESSIONS_REPLACE", [{"activities": [dict(a)]}])
    assert sent_with() == [a], "our own activity, back from Discord"
    dispatch("SESSIONS_REPLACE", [{"activities": [spotify]}])
    assert sent_with() == []
    set_setting(N, "hideWithSpotify", False)
    assert sent_with() == [a]
    dispatch("SESSIONS_REPLACE", [])
    game = {"type": 0, "name": "Game"}
    assert sent_with(game) == [game, a]
    set_setting(N, "hideWithActivity", True)
    assert sent_with(game) == [game]


# Linux


def packed(order, kind, value, at):
    """value as D-Bus bytes that start at offset `at`: enough types for a player."""
    size = {"s": 4, "o": 4, "u": 4, "x": 8, "g": 1, "v": 1, "a": 4, "(": 8, "{": 8}[kind[0]]
    out = b"\0" * (-at % size)
    if kind in "so":
        return out + struct.pack(order + "I", len(value.encode())) + value.encode() + b"\0"
    if kind == "g":
        return out + bytes([len(value)]) + value.encode() + b"\0"
    if kind in "ux":
        return out + struct.pack(order + {"u": "I", "x": "q"}[kind], value)
    if kind == "v":
        out += packed(order, "g", value[0], 0)
        return out + packed(order, value[0], value[1], at + len(out))
    if kind[0] == "a":
        inner = kind[1:]
        items = list(value.items()) if inner[0] == "{" else value
        first = at + len(out) + 4
        pad = b"\0" * (-first % (8 if inner[0] in "({x" else 4 if inner[0] in "sou" else 1))
        body = b""
        for item in items:
            body += packed(order, inner, item, first + len(pad) + len(body))
        return out + struct.pack(order + "I", len(body)) + pad + body
    rest = kind[1:-1]
    for part in value:
        one, rest = m.Values.split(rest)
        out += packed(order, one, part, at + len(out))
    return out


def message(order, kind, serial, signature="", value=None):
    body = packed(order, signature, value, 0) if signature else b""
    fields = [(5, ("u", serial))] + ([(8, ("g", signature))] if signature else [])
    head = b""
    for code, variant in fields:
        head += b"\0" * (-len(head) % 8) + bytes([code]) + packed(order, "v", variant, len(head) % 8 + 1)
    start = (b"l" if order == "<" else b"B") + bytes([kind, 0, 1]) + struct.pack(order + "III", len(body), 9, len(head))
    return start + head + b"\0" * (-len(head) % 8) + body


SONG = {
    "mpris:trackid": ("o", "/org/player/1"),
    "xesam:title": ("s", "Déjà Vu"),
    "xesam:artist": ("as", ["Ann", "Bob"]),
    "mpris:length": ("x", 200_000_000),
}
PROPS = {"PlaybackStatus": ("s", "Playing"), "Position": ("x", 5_000_000), "Metadata": ("a{sv}", SONG)}


class FakeBus(m.Bus):
    """A bus at the other end of a socket pair, which answers in the given byte order."""

    def __init__(self, order):
        self.sock, there = socket.socketpair()
        self.sock.settimeout(5)
        self.serial = 0
        answers = [
            message(order, 2, 1, "as", [m.MPRIS + "player", m.MPRIS + "playerctld", "org.other"]),
            message(order, 4, 0) + message(order, 2, 2, "a{sv}", PROPS),  # a signal comes in between
            message(order, 3, 3, "s", "no Identity"),
        ]

        def serve():
            with there:
                for answer in answers:
                    there.recv(4096)
                    there.sendall(answer)

        threading.Thread(target=serve, daemon=True).start()


def test_mpris():
    for order in "<>":
        reader = m.Linux.__new__(m.Linux)
        reader.bus, reader.names = FakeBus(order), {}
        (p,) = reader.read()
        reader.close()
        assert (p["id"], p["title"], p["artist"], p["playing"]) == ("player", "Déjà Vu", "Ann, Bob", True), p
        assert (p["position"], p["duration"], p["cover"]) == (5000, 200_000, "")
    ad = {"PlaybackStatus": "Playing", "Metadata": {"mpris:trackid": "spotify:ad:1", "xesam:title": "Buy"}}
    assert m.from_mpris("spotify", "", ad) is None
    assert m.from_mpris("x", "", {"PlaybackStatus": "Stopped", "Metadata": {}}) is None
    assert m.from_mpris("x", "", {"PlaybackStatus": "Playing"}) is None


# Windows and macOS


def test_windows_lines():
    said = {"id": "a.exe", "playing": True, "title": "宇多田", "artist": "", "album": ""}
    rows = [dict(said, position=12_500, duration=200_000, updated=5), dict(said, position=0, duration=0, updated=-9)]
    first, second = m.from_windows(base64.b64encode(json.dumps(rows).encode()))
    assert first["title"] == "宇多田" and (first["position"], first["updated"]) == (12_500, 5)
    assert (second["position"], second["duration"], second["updated"]) == (None, None, None)
    assert m.from_windows(base64.b64encode(b"[]")) == []
    logged.clear()
    assert m.from_windows(base64.b64encode(b'[{"error":"COMException in line 40"}]')) == []
    assert "COMException in line 40" in logged[-1]
    assert '"' not in m.WINDOWS_SCRIPT, "it is an argument on a command line"


def test_mac_lines():
    row = {"id": "com.spotify.client", "playing": True, "title": "S", "artist": "B", "album": "", "position": 1}
    (p,) = m.from_mac(json.dumps([dict(row, duration=9, cover="", track="spotify:track:abc")]))
    assert p["url"] == "https://open.spotify.com/track/abc" and "track" not in p
    (p,) = m.from_mac(json.dumps([dict(row, duration=0, cover="", track="spotify:local:my:file")]))
    assert p["url"] == "" and p["duration"] is None and m.from_mac("") == []


def test_thread():
    """It starts with the plugin, opens the players again after an error, and ends with the plugin."""
    opened, closed = [], []

    class Reader:
        PAUSE = 0.01

        def __init__(self):
            opened.append(self)

        def read(self):
            if len(opened) == 1:
                raise ConnectionError("gone")
            return [player()]

        def close(self):
            closed.append(self)

    def until(what):
        end = time.monotonic() + 5
        while not what():
            assert time.monotonic() < end, what
            time.sleep(0.01)

    real, m.open_reader, m.RETRY, m.ensure_thread = m.open_reader, Reader, 0.01, real_ensure
    try:
        fresh()
        m.on_switch(True)
        m.on_switch(True)
        until(lambda: m.state["activity"])
        turn_on()
        m.on_switch(False)
        until(lambda: m.state["thread"] is None and len(closed) == 2)
        assert len(opened) == 2 and m.state["activity"] is None
    finally:
        m.open_reader, m.ensure_thread = real, lambda: None


if __name__ == "__main__":
    test_activity()
    test_without_an_application()
    test_settings()
    test_which_app()
    test_says_why_nothing_shows()
    test_application_id_is_kept()
    test_what_apps_get_wrong()
    test_position()
    test_paused()
    test_covers()
    test_unknown_status()
    test_other_activities()
    test_mpris()
    test_windows_lines()
    test_mac_lines()
    test_thread()
    print("MusicPresence ok")
