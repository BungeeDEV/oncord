# SPDX-License-Identifier: GPL-3.0-or-later
"""Shows what a music app on this computer is playing as your activity.

A thread reads the players every few seconds from where each system collects them: MPRIS on the session bus (Linux), the
media controls beside the volume (Windows, through PowerShell, as only that comes with a way to call them), or Music and
Spotify themselves (macOS). A song counts once it was read twice, so skipping through a list asks for nothing.

Discord only takes pictures that have a public address and an application to belong to. So a cover needs an application
ID, and one that is just a file on this computer needs "Look up covers".
"""

import base64
import binascii
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse

import oncord_api
from files import write_atomic
from logs import log, what
from oncord_api import (
    CUSTOM,
    LISTENING,
    PLAYING,
    WATCHING,
    Recent,
    api,
    data_dir,
    define_settings,
    download,
    presence_of,
    resend_presence,
)

NAME = "BetterMusicPresence"
DESCRIPTION = "Extends Music Rich-Presence beyond Spotify."
CATEGORY = "Profiles"
RESTART_NEEDED = False
EVENTS = ("READY", "SESSIONS_REPLACE")

SETTINGS = define_settings(
    NAME,
    {
        "applicationId": {
            "type": "string",
            "label": "Discord application ID",
            "description": "The ID of an application you made at discord.com/developers, needed for covers",
            "default": "",
            "on_change": lambda value: keep_app_id(value),
        },
        "lookUpCovers": {
            "type": "bool",
            "label": "Look up covers",
            "description": "Sends song and artist to Apple's iTunes search when the player has no cover link",
            "default": False,
        },
        "extraPlayers": {
            "type": "string",
            "label": "Also show",
            "description": "More music apps to show, by name, separated by commas",
            "default": "",
        },
        "hiddenPlayers": {
            "type": "string",
            "label": "Never show",
            "description": "Apps that are never shown, by name, separated by commas",
            "default": "",
        },
        "activityType": {
            "type": "select",
            "label": "Activity type",
            "description": "The word in front of the name",
            "default": LISTENING,
            "options": [(LISTENING, "Listening to"), (WATCHING, "Watching"), (PLAYING, "Playing")],
        },
        "memberList": {
            "type": "select",
            "label": "Member list",
            "description": "What the member list shows below your name",
            "default": "artist",
            "options": [("name", "The activity's name"), ("artist", "The artist"), ("title", "The song")],
        },
        "nameFormat": {
            "type": "select",
            "label": "Activity name",
            "description": "What the activity is called on your profile",
            "default": "player",
            "options": [
                ("player", "The app's name"),
                ("music", "Music"),
                ("artist", "The artist"),
                ("title", "The song"),
            ],
        },
        "showArtist": {
            "type": "bool",
            "label": "Artist",
            "description": "Shows who the song is by",
            "default": True,
        },
        "showAlbum": {
            "type": "bool",
            "label": "Album",
            "description": "Shows the album when someone points at the cover",
            "default": True,
        },
        "showProgress": {
            "type": "bool",
            "label": "Progress bar",
            "description": "Shows how far the song is, if the app says so",
            "default": True,
        },
        "showLinks": {
            "type": "bool",
            "label": "Song link",
            "description": "Opens the song's page when someone clicks its title, if the app gives one",
            "default": True,
        },
        "textStyle": {
            "type": "select",
            "label": "Text style",
            "description": "How the song, artist and album are written",
            "default": "normal",
            "options": [("normal", "As the app says"), ("lower", "all lowercase"), ("upper", "ALL UPPERCASE")],
        },
        "showPaused": {
            "type": "bool",
            "label": "Paused songs",
            "description": "Keeps a song you paused on your profile",
            "default": False,
        },
        "pausedMinutes": {
            "type": "number",
            "label": "Paused songs stay for",
            "description": "How many minutes a paused song stays, or 0 for as long as it's paused",
            "default": 10,
        },
        "hideWithSpotify": {
            "type": "bool",
            "label": "Leave Spotify to Discord",
            "description": "Hides Spotify's songs while Discord shows them itself",
            "default": True,
        },
        "hideWithActivity": {
            "type": "bool",
            "label": "Hide with other activities",
            "description": "Hides the song while another activity shows",
            "default": False,
        },
    },
)

# A player is a dict; position and duration are in ms, and None means the app didn't say.
# updated: when the position was right, if not now.


# Logs name apps but never songs, as people post their logs.

_said = {}


def tell_log(subject, text, *args):
    """Log it if it isn't what was said about this last."""
    if _said.get(subject) != (text, args):
        _said[subject] = text, args
        log.info("MusicPresence: " + text, *args)


# Kept outside settings.json, where writing could lose a value the user is typing.

TOKEN = re.compile(r"[\w-]{20,}\.[\w-]{4,}\.[\w-]{20,}")  # a bot's password


def kept_file():
    return data_dir() / "music-presence.json"


def kept():
    try:
        data = json.loads(kept_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def keep(**changes):
    try:
        kept_file().parent.mkdir(parents=True, exist_ok=True)
        write_atomic(kept_file(), json.dumps(kept() | changes) + "\n")
    except OSError as e:
        log.warning("MusicPresence couldn't save its file: %s", what(e))


def keep_app_id(value):
    """The setting changed. A bot token goes away again at once: whoever has it controls the bot."""
    if TOKEN.search(value):
        SETTINGS.set("applicationId", kept().get("applicationId") or "")
        oncord_api.notify(
            "That was a bot token, so it wasn't saved. Music Presence needs the Application ID, a number under "
            "General Information at discord.com/developers."
        )
    elif not value.strip() or app_id():
        keep(applicationId=app_id())


def restore_app_id():
    saved = kept().get("applicationId")
    if SETTINGS.store.applicationId.strip():
        if saved != app_id():
            keep_app_id(SETTINGS.store.applicationId)
    elif isinstance(saved, str) and saved:
        SETTINGS.set("applicationId", saved)
        log.info("MusicPresence: the settings had lost the application ID, it's back")


# Matched against the app's id without dots and dashes. Short keys must be a whole word of it.
MUSIC_APPS = {
    "aimp": "AIMP",
    "amarok": "Amarok",
    "amberol": "Amberol",
    "amazonmusic": "Amazon Music",
    "applemusic": "Apple Music",
    "audacious": "Audacious",
    "cider": "Cider",
    "clementine": "Clementine",
    "cmus": "cmus",
    "deadbeef": "DeaDBeeF",
    "deezer": "Deezer",
    "dopamine": "Dopamine",
    "elisa": "Elisa",
    "feishin": "Feishin",
    "finamp": "Finamp",
    "foobar2000": "foobar2000",
    "fooyin": "fooyin",
    "gapless": "Gapless",
    "gnomemusic": "GNOME Music",
    "harmonoid": "Harmonoid",
    "hightide": "High Tide",
    "itunes": "iTunes",
    "kew": "kew",
    "lollypop": "Lollypop",
    "mpd": "MPD",
    "cinhimbnkkaeohfgghh": "YouTube Music",  # its Chrome app
    "musicyoutube": "YouTube Music",
    "musicbee": "MusicBee",
    "ncspot": "ncspot",
    "nuclear": "Nuclear",
    "plexamp": "Plexamp",
    "qobuz": "Qobuz",
    "quodlibet": "Quod Libet",
    "rhythmbox": "Rhythmbox",
    "sayonara": "Sayonara",
    "soundcloud": "SoundCloud",
    "spotify": "Spotify",
    "spotube": "Spotube",
    "strawberry": "Strawberry",
    "supersonic": "Supersonic",
    "tauon": "Tauon",
    "tidal": "TIDAL",
    "wacup": "WACUP",
    "winamp": "Winamp",
    "youtubemusic": "YouTube Music",
    "ytmdesktop": "YouTube Music",
    "zunemusic": "Media Player",
}
# Never shown, as they also play what isn't music.
OTHER_APPS = {
    "brave": "Brave",
    "chrome": "Chrome",
    "chromium": "Chromium",
    "308046b0af4a39cb": "Firefox",  # what Windows calls it
    "firefox": "Firefox",
    "mpv": "mpv",
    "msedge": "Edge",
    "opera": "Opera",
    "vivaldi": "Vivaldi",
    "vlc": "VLC",
}
APPS = MUSIC_APPS | OTHER_APPS
SHORT = 4

# Song links are shown for these sites only, as another address could be private.
SITES = {
    "open.spotify.com": "Spotify",
    "music.apple.com": "Apple Music",
    "music.youtube.com": "YouTube Music",
    "tidal.com": "TIDAL",
    "listen.tidal.com": "TIDAL",
    "www.deezer.com": "Deezer",
    "play.qobuz.com": "Qobuz",
    "soundcloud.com": "SoundCloud",
    "music.amazon.com": "Amazon Music",
}


def known_app(app_id):
    """The key in APPS for an app's id ("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify", "vlc.instance7"), or None."""
    words = set(re.findall(r"[a-z0-9]+", app_id.lower()))
    joined = re.sub(r"[^a-z0-9]", "", app_id.lower())
    hits = [key for key in APPS if key in words or (len(key) > SHORT and key in joined)]
    return max(hits, key=len, default=None)


def host_of(link):
    """The host of an https link, or ""."""
    try:
        u = urllib.parse.urlsplit(link or "")
        return (u.hostname or "") if u.scheme == "https" else ""
    except ValueError:
        return ""


def plain_name(app_id):
    """A name for an app nobody knows: "Some.Player.exe" -> "Some Player"."""
    name = app_id.split("!")[-1] if "!" in app_id else app_id
    name = re.sub(r"\.exe$", "", name.replace("\\", "/").rsplit("/", 1)[-1], flags=re.I)
    return re.sub(r"[._]+", " ", name).strip() or "Music"


def name_app(player):
    """Fill in the player's name, and whether it is a music app."""
    key = known_app(player["id"])
    site = SITES.get(host_of(player.get("url")))
    if site and key not in MUSIC_APPS:
        return dict(player, name=site, music=True)
    return dict(player, name=APPS.get(key) or player.get("name") or plain_name(player["id"]), music=key in MUSIC_APPS)


def listed(player, setting):
    """Is this app in a setting with names?"""
    key = known_app(player["id"])
    for name in filter(None, (n.strip() for n in setting.split(","))):
        if bare(name) in (bare(player["name"]), bare(player["id"])) or (key and known_app(name) == key):
            return True
    return False


def allowed(player):
    s = SETTINGS.store
    if listed(player, s.hiddenPlayers):
        return False
    return player["music"] or (known_app(player["id"]) not in OTHER_APPS and listed(player, s.extraPlayers))


NOT_SONGS = {"advertisement", "connecting...", "connecting…", "not playing"}


def tidy(player):
    """The player with its song's texts put right, or None if it isn't playing a song."""
    p = dict(player)
    for key in ("title", "artist", "album"):
        p[key] = " ".join(str(p.get(key) or "").split())
    if not p["title"] or p["title"].lower() in NOT_SONGS:
        return None
    if p["name"] == "Spotify" and not p["artist"] and p["title"].lower() == "spotify":  # between two songs, or an ad
        return None
    if p["name"] == "Apple Music":
        if not p["album"] and " — " in p["artist"]:  # on Windows both come as the artist
            p["artist"], p["album"] = p["artist"].rsplit(" — ", 1)
        p["album"] = re.sub(r" - (Single|EP)$", "", p["album"])
    p["artist"] = p["artist"].removesuffix(" - Topic")  # YouTube's own channels for artists
    return p


# Linux: MPRIS, with just enough of the D-Bus protocol to read each player's properties.


class Bus:
    """The session bus. Only calls whose arguments are one string or none."""

    TIMEOUT = 3  # seconds for an answer; a player that hangs is passed over
    MAX_MESSAGE = 8 * 1024 * 1024  # bytes; some players put the whole cover in there

    def __init__(self):
        self.sock = self._connect()
        self.serial = 0
        try:
            uid = str(os.getuid()).encode().hex().encode()
            self.sock.sendall(b"\0AUTH EXTERNAL " + uid + b"\r\n")
            if not self._line().startswith(b"OK"):
                raise ConnectionError("the session bus refused the login")
            self.sock.sendall(b"BEGIN\r\n")
            self.ask("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "Hello")
        except BaseException:
            self.close()
            raise

    def _connect(self):
        addresses = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path=/run/user/{os.getuid()}/bus"
        for address in addresses.split(";"):
            kind, _, rest = address.partition(":")
            parts = dict(p.split("=", 1) for p in rest.split(",") if "=" in p)
            path = urllib.parse.unquote(parts.get("path", ""))
            if "abstract" in parts:
                path = "\0" + urllib.parse.unquote(parts["abstract"])
            if kind != "unix" or not path:
                continue
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.TIMEOUT)
            try:
                sock.connect(path)
                return sock
            except OSError:
                sock.close()
        raise ConnectionError("no session bus")

    def close(self):
        self.sock.close()

    def _line(self):
        line = b""
        while not line.endswith(b"\r\n"):
            line += self._take(1)
            if len(line) > 4096:
                raise ConnectionError("not a bus")
        return line

    def _take(self, size):
        out = bytearray()
        while len(out) < size:
            part = self.sock.recv(min(size - len(out), 65536))
            if not part:
                raise ConnectionError("the session bus closed")
            out += part
        return bytes(out)

    def ask(self, to, path, interface, method, text=None):
        """The answer's values, or None if it was an error or none came in time."""
        self.serial += 1
        body = b"" if text is None else struct.pack("<I", len(text.encode())) + text.encode() + b"\0"
        fields = [(1, "o", path), (2, "s", interface), (3, "s", method), (6, "s", to)]
        if text is not None:
            fields.append((8, "g", "s"))
        head = b""
        for code, kind, value in fields:
            head += b"\0" * (-len(head) % 8)
            raw = value.encode()
            size = bytes([len(raw)]) if kind == "g" else struct.pack("<I", len(raw))
            head += bytes([code, 1]) + kind.encode() + b"\0" + size + raw + b"\0"
        start = struct.pack("<cBBBII", b"l", 1, 0, 1, len(body), self.serial) + struct.pack("<I", len(head))
        self.sock.sendall(start + head + b"\0" * (-len(head) % 8) + body)
        end = time.monotonic() + self.TIMEOUT
        while time.monotonic() < end:
            try:
                kind, serial, values = self._message()
            except TimeoutError:
                if self.half:  # the rest of a message would be read as the start of the next
                    raise
                return None
            if serial == self.serial and kind in (2, 3):
                return values if kind == 2 else None
        return None

    def _message(self):
        """(type, the serial it answers, its values). Signals and late answers come through here too."""
        self.half = False
        first = self._take(1)
        self.half = True
        order = {b"l": "<", b"B": ">"}.get(first)
        if not order:
            raise ConnectionError("not a D-Bus message")
        head = first + self._take(15)
        kind = head[1]
        size, _serial, fields = struct.unpack(order + "III", head[4:])
        if size + fields > self.MAX_MESSAGE:
            raise ConnectionError("a message too long to read")
        head += self._take(fields + -fields % 8)
        body = self._take(size)
        self.half = False
        known = dict(Values(head, order, 12).read("a(yv)"))
        if kind != 2:
            return kind, known.get(5), []
        return kind, known.get(5), Values(body, order).all(known.get(8, ""))


class Values:
    """Reads D-Bus values. https://dbus.freedesktop.org/doc/dbus-specification.html#message-protocol-marshaling"""

    FIXED = {"y": "B", "n": "h", "q": "H", "i": "i", "u": "I", "x": "q", "t": "Q", "d": "d", "b": "I", "h": "I"}
    DEEPEST = 64

    def __init__(self, data, order, at=0):
        self.data, self.order, self.at = data, order, at

    def all(self, signature):
        out = []
        while signature:
            one, signature = self.split(signature)
            out.append(self.read(one))
        return out

    @classmethod
    def split(cls, signature):
        """The first whole type, and the rest."""
        if signature[0] == "a":
            one, rest = cls.split(signature[1:])
            return "a" + one, rest
        if signature[0] not in "({":
            return signature[0], signature[1:]
        depth = 0
        for i, c in enumerate(signature):
            depth += (c in "({") - (c in ")}")
            if not depth:
                return signature[: i + 1], signature[i + 1 :]
        raise ValueError("a signature that doesn't end")

    def _align(self, size):
        self.at += -self.at % size

    def _number(self, code):
        size = struct.calcsize(code)
        self._align(size)
        value = struct.unpack_from(self.order + code, self.data, self.at)[0]
        self.at += size
        return value

    def _text(self, size):
        raw = self.data[self.at : self.at + size]
        self.at += size + 1
        return raw.decode("utf-8", "replace")

    def read(self, kind, depth=0):
        if depth > self.DEEPEST:
            raise ValueError("nested too deeply")
        c = kind[0]
        if c in self.FIXED:
            value = self._number(self.FIXED[c])
            return bool(value) if c == "b" else value
        if c in "so":
            return self._text(self._number("I"))
        if c == "g":
            return self._text(self._number("B"))
        if c == "v":
            return self.read(self._text(self._number("B")), depth + 1)
        if c == "a":
            size, inner = self._number("I"), kind[1:]
            self._align(8 if inner[0] in "({xtd" else {"y": 1, "g": 1, "v": 1, "n": 2, "q": 2}.get(inner[0], 4))
            end, out = self.at + size, []
            if inner == "y":
                self.at = end
                return self.data[end - size : end]
            while self.at < end:
                out.append(self.read(inner, depth + 1))
            return dict(out) if inner[0] == "{" else out
        if c in "({":
            self._align(8)
            out, rest = [], kind[1:-1]
            while rest:
                one, rest = self.split(rest)
                out.append(self.read(one, depth + 1))
            return tuple(out)
        raise ValueError("an unknown type")


MPRIS = "org.mpris.MediaPlayer2."


def text_of(value):
    """MPRIS has lists of artists; some players send a plain text."""
    return ", ".join(str(v) for v in value if v) if isinstance(value, list) else str(value or "")


def number_of(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def from_mpris(app_id, name, props):
    """A player from its MPRIS properties, or None while it's stopped."""
    song = props.get("Metadata")
    status = props.get("PlaybackStatus")
    if not isinstance(song, dict) or status not in ("Playing", "Paused"):
        return None
    if ":ad:" in str(song.get("mpris:trackid") or "").replace("/", ":"):  # Spotify's advertisements
        return None
    position, duration = number_of(props.get("Position")), number_of(song.get("mpris:length"))
    return {
        "id": app_id,
        "name": name,
        "playing": status == "Playing",
        "title": text_of(song.get("xesam:title")),
        "artist": text_of(song.get("xesam:artist")),
        "album": text_of(song.get("xesam:album")),
        "position": None if position is None else int(position // 1000),
        "duration": int(duration // 1000) if duration and duration > 0 else None,
        "updated": None,
        "cover": text_of(song.get("mpris:artUrl")),
        "url": text_of(song.get("xesam:url")),
    }


class Linux:
    PAUSE = 2  # seconds between two reads

    def __init__(self):
        self.bus = Bus()
        self.names = Recent(50)  # bus name -> Identity

    def read(self):
        answer = self.bus.ask("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")
        found = []
        for name in answer[0] if answer else []:
            # playerctld repeats the other players
            if not name.startswith(MPRIS) or name == MPRIS + "playerctld":
                continue
            props = self._all(name, "org.mpris.MediaPlayer2.Player")
            if not props:
                continue
            if name not in self.names:
                self.names[name] = text_of(self._all(name, "org.mpris.MediaPlayer2").get("Identity"))
            found.append(from_mpris(name.removeprefix(MPRIS), self.names[name], props))
        return [p for p in found if p]

    def _all(self, name, interface):
        answer = self.bus.ask(name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", "GetAll", interface)
        return answer[0] if answer and isinstance(answer[0], dict) else {}

    def close(self):
        self.bus.close()


# Windows: PowerShell reads the media controls and writes one base64 line per read, so no code page can break names.
# The script watches for oncord's process, as .NET doesn't mind writing to a closed pipe. No double quotes in it:
# they would have to survive the command line.
WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$songType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Wait-For($operation, $type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    if (-not $task.Wait(3000)) { throw 'no answer' }
    $task.Result
}
function Send-Line($text) {
    [Console]::Out.WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($text)))
    [Console]::Out.Flush()
}
function Get-Error($record) {
    $problem = $record.Exception
    while ($problem.InnerException) { $problem = $problem.InnerException }
    ConvertTo-Json -Compress -InputObject @{
        error = $problem.GetType().Name + ' in line ' + $record.InvocationInfo.ScriptLineNumber
    }
}
trap { Send-Line ('[' + (Get-Error $_) + ']'); exit 1 }
$manager = Wait-For ($managerType::RequestAsync()) $managerType
$oncord = Get-Process -Id $env:ONCORD_PID
while (-not $oncord.HasExited) {
    $rows = @()
    $sessions = @($manager.GetSessions() | Where-Object { $_.SourceAppUserModelId })
    if ($sessions.Count -eq 0) { $sessions = @($manager.GetCurrentSession() | Where-Object { $_ }) }
    foreach ($session in $sessions) {
        try {
            $status = [int]$session.GetPlaybackInfo().PlaybackStatus
            if ($status -ne 4 -and $status -ne 5) { continue }
            $song = Wait-For ($session.TryGetMediaPropertiesAsync()) $songType
            $line = $session.GetTimelineProperties()
            $rows += ConvertTo-Json -Compress -InputObject @{
                id = [string]$session.SourceAppUserModelId
                playing = $status -eq 4
                title = [string]$song.Title
                artist = [string]$song.Artist
                album = [string]$song.AlbumTitle
                position = [long]($line.Position - $line.StartTime).TotalMilliseconds
                duration = [long]($line.EndTime - $line.StartTime).TotalMilliseconds
                updated = $line.LastUpdatedTime.ToUnixTimeMilliseconds()
            }
        } catch { $rows += Get-Error $_ }
    }
    Send-Line ('[' + ($rows -join ',') + ']')
    Start-Sleep -Seconds 2
}
"""


def from_windows(line):
    """The players in one line of the script."""
    out = []
    for p in json.loads(base64.b64decode(line, validate=True)):
        if "error" in p:
            tell_log("error", "Windows didn't say what an app plays: %s", p["error"])
            continue
        said = p["duration"] > 0  # without a length the app doesn't report its position either
        out.append(
            dict(
                p,
                name="",
                position=p["position"] if said else None,
                duration=p["duration"] if said else None,
                updated=p["updated"] if p["updated"] > 0 else None,  # the year 1601: never
                cover="",
                url="",
            )
        )
    return out


class Windows:
    PAUSE = 0  # the script waits
    LONGEST = 30  # seconds; starting PowerShell takes a few

    def __init__(self):
        root = os.environ.get("SystemRoot", r"C:\Windows")
        shell = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        if not os.path.exists(shell):
            shell = shutil.which("powershell") or shell
        self.process = subprocess.Popen(
            [shell, "-NoProfile", "-NonInteractive", "-Command", WINDOWS_SCRIPT],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=dict(os.environ, ONCORD_PID=str(os.getpid())),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.lines = queue.SimpleQueue()
        threading.Thread(target=self._listen, daemon=True, name="oncord-musicpresence-windows").start()

    def _listen(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(b"")

    def read(self):
        try:
            line = self.lines.get(timeout=self.LONGEST)
        except queue.Empty:
            raise ConnectionError("the script that reads Windows' media controls doesn't answer") from None
        if not line:
            raise ConnectionError("the script that reads Windows' media controls ended")
        try:
            return from_windows(line.strip())
        except (binascii.Error, ValueError, KeyError, TypeError) as e:
            raise ConnectionError("the script that reads Windows' media controls wrote something else") from e

    def close(self):
        self.process.kill()
        self.process.wait()


# macOS blocks reading its media controls, so Music and Spotify are asked directly, without opening them.
MAC_SCRIPT = """
function run() {
    const found = [];
    for (const id of ['com.apple.Music', 'com.spotify.client']) {
        try {
            const app = Application(id);
            if (!app.running()) continue;
            const state = app.playerState();
            if (state !== 'playing' && state !== 'paused') continue;
            const song = app.currentTrack, spotify = id === 'com.spotify.client';
            found.push({
                id: id, playing: state === 'playing',
                title: song.name(), artist: song.artist(), album: song.album(),
                position: Math.round(app.playerPosition() * 1000),
                duration: Math.round(song.duration() * (spotify ? 1 : 1000)),
                cover: spotify ? song.artworkUrl() : '', track: spotify ? song.id() : '',
            });
        } catch (e) {}
    }
    return JSON.stringify(found);
}
"""


def from_mac(text):
    out = []
    for p in json.loads(text or "[]"):
        track = re.fullmatch(r"spotify:track:(\w+)", p.pop("track", "") or "", re.A)
        url = "https://open.spotify.com/track/" + track.group(1) if track else ""
        out.append(dict(p, name="", updated=None, duration=p.get("duration") or None, url=url))
    return out


class Mac:
    PAUSE = 5  # each read starts a program

    def read(self):
        try:
            done = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", MAC_SCRIPT],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=60,  # the first time, macOS' question is open
            )
            return from_mac(done.stdout.decode("utf-8", "replace").strip())
        except (subprocess.TimeoutExpired, ValueError, AttributeError) as e:
            raise ConnectionError("Music and Spotify couldn't be asked") from e

    def close(self):
        pass


def open_reader():  # tests swap this
    return {"win32": Windows, "darwin": Mac}.get(sys.platform, Linux)()


JUMP = 2500  # ms the start may move before it counts as a jump in the song
STUCK = 10_000  # ms; see started()
NEAR_END = 3000  # ms; a song "paused" there is over

now_playing = {"player": None, "start": None, "paused": None}
_last = {"key": None}


def now_ms():
    return int(time.time() * 1000)


def key_of(p):
    return p and (p["id"], p["title"], p["artist"], p["album"])


def position_of(p):
    """Where the song is now, or None."""
    if p["position"] is None:
        return None
    late = now_ms() - p["updated"] if p["playing"] and p.get("updated") else 0
    return p["position"] + max(0, late)


def started(p, before, start):
    """When the song started, in ms. It stays as it was unless the song jumped: every change is sent to Discord."""
    at = position_of(p)
    if at is None or (p["duration"] and at > p["duration"] + JUMP):
        return None
    new = now_ms() - at
    if start is None or key_of(p) != key_of(before) or not before["playing"]:
        return new
    if abs(new - start) < JUMP:
        return start
    if p["position"] == before["position"]:
        # Some apps always say 0. A song that starts over also says 0 again, but long after the last time.
        if not p.get("updated") or not before.get("updated") or p["updated"] - before["updated"] < STUCK:
            return start
    return new


def report(named):
    """Say which apps were found, and tell the user once about each unknown one that plays."""
    lines = [
        f"{p['id']} {'plays' if p['playing'] else 'is paused'}{'' if allowed(p) else ', not shown by your settings'}"
        for p in named
    ]
    tell_log("apps", "%s", "; ".join(sorted(lines)) or "no app plays anything")
    if any(allowed(p) for p in named):
        return
    unknown = (p for p in named if p["playing"] and known_app(p["id"]) not in OTHER_APPS)
    left_out = next((p for p in unknown if not listed(p, SETTINGS.store.hiddenPlayers)), None)
    told = kept().get("told") or []
    if left_out and left_out["name"] not in told:
        keep(told=[*told, left_out["name"]])
        oncord_api.notify(
            f"Music Presence doesn't know {left_out['name']}. If it is a music app, write {left_out['name']} under "
            "Also show in its settings."
        )


def pick(players):
    """The player to show: the one shown before while it plays, else the first that plays, else the paused one."""
    s, before = SETTINGS.store, now_playing["player"]
    named = [name_app(p) for p in players]
    report(named)
    good = [p for p in map(tidy, filter(allowed, named)) if p]
    good.sort(key=lambda p: not (before and p["id"] == before["id"]))
    playing = next((p for p in good if p["playing"]), None)
    if playing:
        return playing
    if not s.showPaused or not before:  # an app that opens with an old song hasn't played it
        return None
    paused = next((p for p in good if key_of(p) == key_of(before)), None)
    if not paused or (paused["duration"] and (paused["position"] or 0) > paused["duration"] - NEAR_END):
        return None
    since = now_playing["paused"]
    if since is not None and s.pausedMinutes > 0 and time.monotonic() - since > s.pausedMinutes * 60:
        return None
    return paused


def update(players):
    """Take in what the players say, and send the presence again if the activity changed."""
    p = pick(players)
    key, was = key_of(p), _last["key"]
    _last["key"] = key
    before = now_playing["player"]
    if key != key_of(before) and key != was:
        # Wait for the next read: some apps change the title first and the artist later, or stop for a moment between
        # two songs, and Discord takes only one update every 15 s.
        return
    if p is None:
        now_playing.update(player=None, start=None, paused=None)
    else:
        start = started(p, before, now_playing["start"]) if p["playing"] else None
        paused = None if p["playing"] else now_playing["paused"] or time.monotonic()
        now_playing.update(player=p, start=start, paused=paused)
    show(build(p, now_playing["start"]) if p else None)


GONE = 6 * 3600  # seconds before a refused picture is asked for again
NO_ANSWER = 5 * 60  # seconds before retrying a picture that got no answer
MAX_ANSWER = 1024 * 1024  # bytes of JSON
_assets = Recent(500)
_covers = Recent(500)
_failed = Recent(500)


def app_id():
    text = SETTINGS.store.applicationId.strip()
    return text if re.fullmatch(r"\d{17,20}", text, re.A) else ""


def failed(key):
    return time.monotonic() < _failed.get(key, 0)


def public_picture(link):
    """The link if anyone could open it. One to a server at home, or with a query, which may hold a login, stays here."""
    host = host_of(link)
    if "." not in host or re.fullmatch(r"[\d.]+", host) or host.endswith((".local", ".lan", ".home", ".internal")):
        return ""
    u = urllib.parse.urlsplit(link)
    return "" if u.query or u.username or u.password else link


def asset(link):
    """The asset id for a picture's link, or None. Blocks: the reading thread only."""
    app = app_id()
    key = (app, link)
    if key in _assets or failed(key):
        return _assets.get(key)
    status, data = api("POST", f"/applications/{app}/external-assets", {"urls": [link]})
    path = data[0].get("external_asset_path") if status == 200 and isinstance(data, list) and data else None
    tell_log("cover", "Discord %s", "took the cover" if path else f"didn't take the cover ({status or 'no answer'})")
    if path:
        _assets[key] = "mp:" + path
        return _assets[key]
    refused = 200 <= status < 500 and status != 429
    _failed[key] = time.monotonic() + (GONE if refused else NO_ANSWER)
    return None


def fetch(url):  # tests swap this
    return json.loads(download(url, agent="oncord (MusicPresence)", limit=MAX_ANSWER))


def bare(text):
    """A title or name to compare: no accents, signs, brackets or guests."""
    text = unicodedata.normalize("NFKD", text).casefold()
    short = re.sub(r"[(\[].*?[)\]]|\b(feat|ft)\b.*", " ", text)
    return re.sub(r"[\W_]+", "", short) or re.sub(r"\s+", "", text)


def found_cover(results, p):
    """The cover of this very song, "" if it isn't there: no cover is better than a wrong one."""
    title, artist, album = bare(p["title"]), bare(p["artist"]), bare(p["album"])
    same = []
    for r in results:
        by = bare(str(r.get("artistName") or ""))
        if r.get("artworkUrl100") and bare(str(r.get("trackName") or "")) == title and by:
            if by in artist or artist in by:
                same.append(r)
    same.sort(key=lambda r: not album or bare(str(r.get("collectionName") or "")) != album)
    return re.sub(r"/100x100bb\.", "/512x512bb.", same[0]["artworkUrl100"]) if same else ""


def look_up(p):
    """A link to the song's cover from Apple's search, or ""."""
    key = (p["artist"], p["title"], p["album"])
    if key in _covers or failed(key):
        return _covers.get(key, "")
    query = urllib.parse.urlencode({"term": f"{p['artist']} {p['title']}", "entity": "song", "limit": 25})
    try:
        answer = fetch("https://itunes.apple.com/search?" + query)
        results = [r for r in answer.get("results") or [] if isinstance(r, dict)]
    except (OSError, ValueError, AttributeError) as e:
        log.info("MusicPresence: no answer from the cover search (%s)", what(e))
        _failed[key] = time.monotonic() + NO_ANSWER
        return ""
    _covers[key] = found_cover(results, p)
    return _covers[key]


def cover(p):
    if not app_id():
        wrong = SETTINGS.store.applicationId.strip()
        tell_log("cover", "no covers: %s", "the application ID isn't one" if wrong else "no application ID")
        return None
    link = public_picture(p.get("cover"))
    if not link and SETTINGS.store.lookUpCovers and p["artist"]:
        link = look_up(p)
    return asset(link) if link else None


TEXT_MAX = 128  # Discord's limit for an activity's texts
MEMBER_LIST = {"name": 0, "artist": 1, "title": 2}  # Discord's status_display_type
state = {"activity": None, "thread": None, "others": [], "off": False}
_ours = Recent(20)
_lock = threading.Lock()
_wake = threading.Event()


def styled(text):
    style = SETTINGS.store.textStyle
    text = text.lower() if style == "lower" else text.upper() if style == "upper" else text
    return text if len(text) <= TEXT_MAX else text[: TEXT_MAX - 1].rstrip() + "…"


def build(p, start):
    s = SETTINGS.store
    title, artist = styled(p["title"]), styled(p["artist"]) if s.showArtist else ""
    album = p["album"] if s.showAlbum and bare(p["album"]) != bare(p["title"]) else ""
    names = {"player": p["name"], "music": "Music", "artist": artist, "title": title}
    second = artist
    if not p["playing"]:  # without it, a paused song looks like one that plays
        second = f"{artist[: TEXT_MAX - 9]} (paused)" if artist else "Paused"
    shown = MEMBER_LIST[s.memberList]
    a = {
        "type": s.activityType,
        "application_id": app_id() or "0",
        "flags": 1,  # an instance of a game
        "name": names[s.nameFormat] or p["name"],
        "details": title,
        "state": second,
        "status_display_type": 2 if shown == 1 and not artist else shown,
    }
    if s.showLinks and host_of(p.get("url")) in SITES:
        a["details_url"] = p["url"]
    if s.showProgress and start is not None:
        a["timestamps"] = {"start": start} | ({"end": start + p["duration"]} if p["duration"] else {})
    picture = cover(p)
    if picture:
        a["assets"] = {"large_image": picture} | ({"large_text": styled(album)} if album else {})
    return {k: v for k, v in a.items() if v != ""}


def signature(a):
    return a.get("name"), a.get("type"), a.get("details")


# Discord connects with the status "unknown", which must not be sent again as yours.
STATUSES = ("online", "idle", "dnd", "invisible")
_me = {"status": None, "session": None}


def status_from(sessions):
    """Your status as your sessions give it: this connection's, else the one for all of them, else the only one."""
    found = [s for s in sessions or [] if isinstance(s, dict) and s.get("status") in STATUSES]
    for wanted in (_me["session"], "all"):
        for s in found:
            if wanted and s.get("session_id") == wanted:
                return s["status"]
    return found[0]["status"] if len(found) == 1 else None


def resend():
    if _me["status"]:
        resend_presence()
    else:
        tell_log("held", "holding the update until Discord says what your status is")


def show(activity):
    with _lock:
        old, state["activity"] = state["activity"], activity
        if activity:
            _ours[signature(activity)] = True
    if activity != old:
        resend()


def hidden(own):
    """Does another activity of yours keep this one away?"""
    s, player = SETTINGS.store, now_playing["player"]
    # Discord's own Spotify activity reads the same as ours, but has a party
    others = [
        a for a in [*own, *state["others"]] if isinstance(a, dict) and (a.get("party") or signature(a) not in _ours)
    ]
    if s.hideWithActivity and any(a.get("type") != CUSTOM for a in others):
        return True
    if not s.hideWithSpotify or not player or player["name"] != "Spotify":
        return False
    return any(str((a.get("party") or {}).get("id") or "").startswith("spotify:") for a in others)


def enabled():
    return bool(oncord_api.hooks["plugin_enabled"](NAME))


RETRY = 30  # seconds before the players are opened again after an error


def read_once(reader):
    """Read the players and take them in. Returns the reader, None if it has to be opened again."""
    try:
        reader = reader or open_reader()
        update(reader.read())
        return reader
    except OSError as e:
        why = what(e) if e.strerror else str(e) or type(e).__name__  # ours have no private data
        log.warning("MusicPresence can't read the players: %s", why)
    except Exception:
        log.exception("MusicPresence couldn't update the activity")
    if reader:
        reader.close()
    show(None)
    return None


def loop():
    reader = None
    restore_app_id()
    while True:
        _wake.clear()
        with _lock:
            if state["off"] or not enabled():
                now_playing.update(player=None, start=None, paused=None)
                state["thread"] = state["activity"] = _last["key"] = None
                break
        reader = read_once(reader)
        _wake.wait(reader.PAUSE if reader else RETRY)
    if reader:
        reader.close()


def ensure_thread():
    with _lock:
        if state["thread"] is None:
            state["thread"] = threading.Thread(target=loop, daemon=True, name="oncord-musicpresence")
            state["thread"].start()


def on_switch(on):
    _failed.clear()
    _said.clear()
    state["off"] = not on  # after a changed file is loaded, enabled() speaks of the new copy
    if on:
        ensure_thread()
    _wake.set()


def on_dispatch(event, data):
    if event == "SESSIONS_REPLACE":
        sessions = data
    elif event == "READY":
        sessions = data.get("sessions")
        _me["session"] = data.get("session_id")
    else:
        return False
    ensure_thread()
    before = state["others"]
    state["others"] = [a for s in sessions or [] for a in s.get("activities") or []]
    known, status = _me["status"], status_from(sessions)
    if status:
        _me["status"] = status
    # hidden() may say something else now, or an update was held back
    if state["activity"] and (before != state["others"] or status and not known):
        resend()
    return False


def on_send(op, d):
    p = presence_of(op, d)
    if p is None:
        return False
    ensure_thread()
    fixed = False
    if op == 2:  # a new connection: what was known may be old
        _me["status"] = None
    elif p.get("status") in STATUSES:
        _me["status"] = p["status"]
    elif p.get("status") == "unknown" and _me["status"]:
        p["status"], fixed = _me["status"], True
        log.info('MusicPresence: sent your status as "%s" in place of "unknown"', p["status"])
    acts = p.get("activities")
    if not isinstance(acts, list):
        acts = p["activities"] = []
    a = state["activity"]
    if a is None:
        tell_log("status", "nothing to show in your status")
        return fixed
    if hidden(acts):
        tell_log("status", "not in your status: another activity shows")
        return fixed
    tell_log("status", "in your status")
    acts.append(dict(a))
    return True
