# SPDX-License-Identifier: GPL-3.0-or-later
"""Sharing MC OS Server's Minecraft servers: paired computers see them, start and stop
them and get the address to join (same user, so the same systemd user services)."""

import os
import sys

LIB = os.environ.get("SERVER_LINK_MCOS_SERVER_LIB", "/usr/lib/mcos-server")


def _modules():
    if LIB not in sys.path and os.path.isdir(LIB):
        sys.path.insert(0, LIB)
    try:
        from mcos_server import players, servers
        return servers, players
    except ImportError:
        return None, None


def installed():
    return _modules()[0] is not None


def _find(sid):
    servers, _ = _modules()
    if not servers:
        return None
    return next((s for s in servers.all_servers() if s.id == sid), None)


def listing():
    servers, players = _modules()
    if not servers:
        return {"servers": [], "message": "Install MC OS Server on the server (MCOS Store) to share Minecraft servers."}
    out = []
    for s in servers.all_servers():
        state = s.state()
        entry = {"id": s.id, "name": s.name, "kind": s.kind, "version": s.mc, "state": state,
                 "port": s.port, "players": None, "max_players": None}
        try:
            entry["max_players"] = int(s.properties().get("max-players") or 20)
        except (ValueError, OSError):
            pass
        if state == "running" and players:
            try:
                entry["players"] = len(players.online(s) or [])
            except Exception:
                pass
        out.append(entry)
    msg = "" if out else "No Minecraft servers yet. Make one with MC OS Server on the server."
    return {"servers": out, "message": msg}


def start(sid):
    s = _find(sid)
    if not s:
        raise LookupError("That Minecraft server isn't on the home server anymore.")
    if not s.cfg.get("eula"):
        raise RuntimeError("Open MC OS Server on the server once and start it there first.")
    s.start()  # (mcos-server --run sets the server up itself)


def stop(sid):
    s = _find(sid)
    if not s:
        raise LookupError("That Minecraft server isn't on the home server anymore.")
    s.stop()
