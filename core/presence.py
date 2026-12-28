# SPDX-License-Identifier: GPL-3.0-or-later
"""Your presence: what Phoenix sends to Discord, and how plugins change it."""

import json
import threading
import time

import injector
import logins
import plugin_loader
from logs import log
from oncord_api import DROP

# Seconds between presence updates (op 3) of one connection, counting Phoenix's own. Earlier resends become one, sent
# when the time is up.
PRESENCE_GAP = 15.0


def _copy(d):
    return json.loads(json.dumps(d))


def apply_send(op, d):
    """True if a plugin edited it, DROP if it mustn't go out."""
    changed = False
    for p in plugin_loader.active().with_hook("on_send"):
        result = plugin_loader.call(p, "on_send", op, d)
        if result is DROP:
            return DROP
        if result:
            changed = True
    return changed


def from_phoenix(connection, d):
    """Before plugins change it."""
    connection["presence"] = _copy(d)


def sent(connection, d):
    """From Phoenix or from us."""
    connection["sent"] = _copy(d)
    connection["sent_at"] = time.monotonic()


def resend_presence():
    """So a changed setting applies now, on each connection with its own presence. Safe from any thread."""
    injector.on_loop(_resend_presence)


def _resend_presence():
    for connection in logins.open_connections():
        try:
            _resend(connection)
        except Exception:
            log.exception("could not resend presence")


def _resend(connection):
    flow = connection["flow"]
    # Discord ends a connection that sends one before it has signed in; from then on events have numbers
    if not connection["presence"] or not logins.is_open(connection) or flow.metadata.get("oncord_seq") is None:
        return
    d = _copy(connection["presence"])
    with logins.from_connection(connection):
        dropped = apply_send(3, d) is DROP
    if dropped or d == connection["sent"]:
        return
    wait = connection["sent_at"] + PRESENCE_GAP - time.monotonic()
    if wait > 0:
        _resend_in(connection, wait)
        return
    injector.inject(flow, False, injector.compact({"op": 3, "d": d}), True)
    sent(connection, d)


def _resend_in(connection, seconds):
    if connection["timer"] is None:
        t = threading.Timer(seconds, _timer_done, (connection,))
        t.daemon = True
        connection["timer"] = t
        t.start()


def _timer_done(connection):
    connection["timer"] = None
    injector.on_loop(_resend, connection)
