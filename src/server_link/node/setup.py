# SPDX-License-Identifier: GPL-3.0-or-later
"""A machine's inside setup: a node graph, the same shape as an Audio Nodes graph (.atm),
so Audio Nodes can open it.

  {"nodes": {ID: {"type", "x", "y", "props": {name: value}}},
   "links": [[FROM_ID, TO_ID, FROM_PORT, TO_PORT], ...]}

Channel ends are nodes of type "channel-in" (what arrives from the network) and
"channel-out" (what this machine sends), with props {"channel": CHANNEL_ID}.

Locks the person sets: node ids (that node stays exactly as it is), or a whole direction
of a kind, like "send:video" (no suggestion adds, changes or removes anything that sends
live video out of this machine). A suggestion never adds or removes a wire that touches
a locked node."""

import copy

CHANNEL_IN, CHANNEL_OUT = "channel-in", "channel-out"


def empty():
    return {"nodes": {}, "links": []}


def clean(setup):
    """A setup with only what belongs in one (anything odd dropped)."""
    out = empty()
    if not isinstance(setup, dict):
        return out
    for nid, n in (setup.get("nodes") or {}).items():
        if not isinstance(n, dict) or not n.get("type"):
            continue
        out["nodes"][str(nid)] = {"type": str(n["type"])[:60], "x": _num(n.get("x")), "y": _num(n.get("y")),
                                  "props": {str(k)[:80]: str(v)[:4000] for k, v in (n.get("props") or {}).items()}}
    for link in setup.get("links") or []:
        if not isinstance(link, (list, tuple)) or len(link) != 4:
            continue
        a, b = str(link[0]), str(link[1])
        if a in out["nodes"] and b in out["nodes"]:
            out["links"].append([a, b, int(_num(link[2])), int(_num(link[3]))])
    return out


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _kind_locked(node, kinds, channel_types):
    if node["type"] not in (CHANNEL_IN, CHANNEL_OUT):
        return False
    t = (channel_types or {}).get(node["props"].get("channel"))
    return f"{'receive' if node['type'] == CHANNEL_IN else 'send'}:{t}" in kinds


def merge(current, suggested, locks, channel_types=None):
    """The suggestion applied on top of the current setup, locked parts kept as they are.
    channel_types: {channel id: "text"|"files"|"video"|"audio"} for locks like "send:video"."""
    current, suggested = clean(current), clean(suggested)
    kinds = {x for x in locks or [] if ":" in x}
    locks = {x for x in locks or [] if ":" not in x}
    locks |= {nid for nid, n in current["nodes"].items() if _kind_locked(n, kinds, channel_types)}
    out = empty()
    for nid, n in suggested["nodes"].items():
        if nid not in locks and not _kind_locked(n, kinds, channel_types):
            out["nodes"][nid] = copy.deepcopy(n)
    for nid in locks:
        if nid in current["nodes"]:
            out["nodes"][nid] = copy.deepcopy(current["nodes"][nid])
        else:
            out["nodes"].pop(nid, None)  # (a locked id the person doesn't have stays empty)
    touches = lambda link: link[0] in locks or link[1] in locks  # noqa: E731
    links = [link for link in current["links"] if touches(link)]
    links += [link for link in suggested["links"] if not touches(link)]
    out["links"] = [link for link in links if link[0] in out["nodes"] and link[1] in out["nodes"]]
    return out


def channel_ends(setup):
    """{channel id: {"in": [node ids], "out": [node ids]}} that are plugged into something."""
    setup = clean(setup)
    used = {link[0] for link in setup["links"]} | {link[1] for link in setup["links"]}
    out = {}
    for nid, n in setup["nodes"].items():
        if n["type"] in (CHANNEL_IN, CHANNEL_OUT) and nid in used:
            cid = n["props"].get("channel")
            if cid:
                out.setdefault(cid, {"in": [], "out": []})["in" if n["type"] == CHANNEL_IN else "out"].append(nid)
    return out


# ------------------------------------------------------------------ Audio Nodes files (.atm)

def from_atm(text):
    """An Audio Nodes graph file as a setup."""
    setup = empty()
    for line in text.replace("\r\n", "\n").split("\n"):
        parts = line.split("\t")
        if parts[0] == "node" and len(parts) >= 5:
            props = {}
            for p in parts[5:]:
                k, _, v = p.partition("=")
                props[k] = v
            setup["nodes"][parts[1]] = {"type": parts[2], "x": _num(parts[3]), "y": _num(parts[4]), "props": props}
        elif parts[0] == "link" and len(parts) >= 5:
            setup["links"].append([parts[1], parts[2], int(_num(parts[3])), int(_num(parts[4]))])
    return clean(setup)


def to_atm(setup):
    setup = clean(setup)
    lines = []
    for nid, n in setup["nodes"].items():
        props = "".join(f"\t{k}={v}" for k, v in n["props"].items())
        lines.append(f"node\t{nid}\t{n['type']}\t{n['x']:g}\t{n['y']:g}{props}")
    for a, b, pa, pb in setup["links"]:
        lines.append(f"link\t{a}\t{b}\t{pa}\t{pb}")
    return "\n".join(lines) + "\n"
