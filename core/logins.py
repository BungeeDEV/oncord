# SPDX-License-Identifier: GPL-3.0-or-later
"""Which login is whose. Two Discords, or two accounts, can be connected at the same time, so what comes from one must
not go out as the other."""

import base64
import contextlib
import threading
import time

import account
import injector
import whose_socket

QUIET = 60.0  # seconds without its connection or a request, then a login isn't in use
KEEP = 30  # sessions, and logins
UNSURE = object()  # from a Discord, but not known which

sessions = {}  # Discord's session id -> its connection, see _new(). It outlives the websocket: Phoenix resumes
seen = {}  # login (the authorization header) -> {"headers", "base", "at", "account"}
_now = threading.local()


def _new(login=None):
    return {
        "login": login,
        "account": account_of(login),
        "session": None,
        "flow": None,
        "closed": -1e9,  # time.monotonic()
        "presence": None,  # as Phoenix sent it, before plugins changed it
        "sent": None,
        "sent_at": -1e9,
        "timer": None,
        "plugins": {},  # what plugins keep for this connection
    }


# The connections


def of(flow):
    return flow.metadata.get("oncord_login")


def is_open(connection):
    return connection["flow"] in injector.GATEWAYS


def open_connections():
    """Those that signed in, or are about to."""
    return [c for c in map(of, list(injector.GATEWAYS)) if c]


def signs_in(flow, login):
    """Phoenix starts a new session. What it had before the connection broke goes on."""
    login = login if isinstance(login, str) else None
    before = of(flow)
    if before is None and login:
        before = next((c for c in reversed(sessions.values()) if c["login"] == login and not is_open(c)), None)
    if before is None or before["login"] != login:
        before = _new(login)
    sessions.pop(before["session"], None)
    before.update(session=None, flow=flow)
    flow.metadata["oncord_login"] = before
    return before


def signed_in(flow, ready):
    """READY says whose it is."""
    here = of(flow) or signs_in(flow, None)
    user = ready.get("user") if isinstance(ready, dict) else None
    if isinstance(user, dict) and user.get("id"):
        here["account"] = str(user["id"])
        if here["login"] in seen:
            seen[here["login"]]["account"] = here["account"]
        _remember(here, ready.get("session_id"))


def resumes(flow, d):
    """False if this proxy doesn't know whose session it is: a resumed one gets no READY."""
    session, login = d.get("session_id"), d.get("token")
    here = sessions.get(session)
    if here is None:
        # an older oncord that was updated while Discord was open knew you, but not the session
        whose = account_in(login)
        if whose is None or not account.is_mine(whose):
            return False
        here = dict(_new(login), account=whose)
    here["flow"] = flow
    flow.metadata["oncord_login"] = here
    _remember(here, session)
    return True


def _remember(connection, session):
    if not session:
        return
    connection["session"] = session
    sessions[session] = connection
    for old in [s for s, c in sessions.items() if not is_open(c) and c is not connection][
        : max(0, len(sessions) - KEEP)
    ]:
        del sessions[old]


def ended(flow):
    here = of(flow)
    if here and here["flow"] is flow:
        here.update(flow=None, closed=time.monotonic())


# The logins


def account_in(login):
    """A login starts with its account's id in base64. Only used to recognise an id that is known anyway."""
    if not isinstance(login, str):
        return None
    first = login.split(".")[0]
    try:
        uid = base64.urlsafe_b64decode(first + "=" * (-len(first) % 4)).decode("ascii")
    except ValueError:
        return None
    return uid if uid.isdigit() and 17 <= len(uid) <= 20 else None


def account_of(login):
    if login is None:
        return None
    known = seen.get(login, {}).get("account")
    if known is None:
        known = next((c["account"] for c in list(sessions.values()) if c["login"] == login and c["account"]), None)
    return known or account_in(login)


def used(login, headers, base):
    """Phoenix sent a request with it."""
    old = seen.pop(login, None)
    whose = old["account"] if old and old["account"] else account_of(login)
    seen[login] = {"headers": headers, "base": base, "at": time.monotonic(), "account": whose}
    while len(seen) > KEEP:
        seen.pop(next(iter(seen)), None)


def forget(login):
    """It was logged out."""
    seen.pop(login, None)


def _connected():
    return {c["account"] or c["login"] for c in open_connections() if c["login"]}


def accounts():
    """Of every login known, connected or not. One whose account isn't known yet counts as its own."""
    return {s["account"] or login for login, s in list(seen.items())} | _connected()


def several():
    return len(accounts()) > 1


def _login_for(who):
    """The newest one that Phoenix has used for a request."""
    return next((login for login, s in reversed(list(seen.items())) if (s["account"] or login) == who), None)


def to_ask_with(reads_by_itself):
    """The login for a request of oncord's: "" for the last one Phoenix used, None if it isn't certain whose it has to
    be."""
    known = accounts()
    if len(known) < 2:
        return next(filter(None, map(_login_for, known)), "")
    here = current()
    if here is UNSURE:
        return None
    if here is not None:
        return _login_for(account_of(here) or here)
    if not reads_by_itself:
        return None
    # nothing says where it's from, and it changes nothing: the account that is in use, if that's one
    now, busy = time.monotonic(), _connected()
    busy |= {s["account"] or login for login, s in list(seen.items()) if now - s["at"] < QUIET}
    busy |= {c["account"] or c["login"] for c in list(sessions.values()) if now - c["closed"] < QUIET}
    return _login_for(busy.pop()) if len(busy) == 1 else None


# Where what runs now came from


def current():
    """The login of the Discord that the event, request or click came from. None: nothing said so."""
    return getattr(_now, "login", None)


def this_account():
    """The id of the account that the event, request or click is about, or None if that isn't certain."""
    here = current()
    if here is UNSURE:
        return None
    return account_of(here) or (None if several() or len(account.yours) > 1 else account.my_id())


def connection_data(make):
    """What a plugin keeps for the connection its on_send is called for, from make() the first time."""
    kept = (getattr(_now, "connection", None) or nowhere)["plugins"]
    if make not in kept:  # an update of oncord brings a new one
        kept[make] = make()
    return kept[make]


nowhere = _new()  # for what no connection sent


@contextlib.contextmanager
def using(login, connection=None):
    before = current(), getattr(_now, "connection", None)
    _now.login, _now.connection = login, connection
    try:
        yield
    finally:
        _now.login, _now.connection = before


def from_connection(connection):
    return using(connection["login"] if connection else None, connection)


def keeping(fn):
    """fn for another thread, or for later: it still comes from the same Discord."""
    login, connection = current(), getattr(_now, "connection", None)
    if login is None:
        return fn

    def run(*args, **kwargs):
        with using(login, connection):
            return fn(*args, **kwargs)

    return run


def clicked_in(pid):
    """using() the login of that Phoenix. pid None: its native part is older and doesn't say."""
    if not several():
        return using(next(reversed(seen), None))  # it stays this one if another account signs in meanwhile
    return using(_login_in(pid) or UNSURE)


def _login_in(pid):
    if pid is None:
        return None
    ends = {}
    for c in open_connections():
        client = getattr(c["flow"], "client_conn", None)
        if client is not None and client.peername and client.sockname:
            ends[client.peername[1], client.sockname[1]] = c["login"]
    found = {ends[pair] for pair in whose_socket.owned(pid, ends)}
    return found.pop() if len(found) == 1 else None
