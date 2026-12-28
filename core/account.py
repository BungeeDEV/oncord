# SPDX-License-Identifier: GPL-3.0-or-later
"""Your own account, from READY."""

me = {"id": "0", "username": "you", "discriminator": "0", "avatar": None}
yours = set()  # ids of all accounts that logged in through oncord: `me` is only the last one


def on_ready(d):
    if isinstance(d, dict) and isinstance(d.get("user"), dict):
        yours.add(str(d["user"].get("id")))
        me.update({k: d["user"].get(k) for k in ("id", "username", "global_name", "discriminator", "avatar")})


def my_id():
    return me["id"] if me["id"] != "0" else None


def is_mine(uid):
    """Is it any account of yours?"""
    return uid is not None and (str(uid) in yours or str(uid) == str(my_id()))
