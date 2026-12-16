# SPDX-License-Identifier: GPL-3.0-or-later
"""Turns a machine's inside setup into ffmpeg runs: every group of wired-together sound
and video nodes that ends in an output (speakers, a window, a file, a channel to another
machine…) becomes one ffmpeg with one filter graph. Nodes that lead nowhere don't run.

What arrives from a channel is pushed into ffmpeg (it listens on a 127.0.0.1 port);
what goes into a channel is read from ffmpeg the same way and sent, encrypted, to the
other machine (H.264 picture up to 4K, Opus sound, in MPEG-TS)."""

import hashlib
import json
import os
import socket

from ..node import setup as setups
from . import catalog

MEDIA = ("audio", "video")

# settings of the channel ends (shown on the "To …" and "From …" boxes)
CHANNEL_OPTS = {
    "video": [catalog.Opt("size", "Size", "choice", "same", choices=lambda: catalog.SIZES),
              catalog.Opt("fps", "Frames", "choice", "30", choices=lambda: catalog.RATES)],
    "audio": [catalog.Opt("kbps", "Quality", "choice", "128", choices=lambda: [
        ("64", "Speech (64 kbit/s)"), ("128", "Good (128 kbit/s)"), ("256", "Music (256 kbit/s)")])],
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Job:
    """One ffmpeg run."""

    def __init__(self):
        self.argv = []
        self.feeds = []        # (port, ("channel", cid) | ("cmd", argv))
        self.sends = []        # (port, cid): what ffmpeg writes there goes into that channel
        self.textfiles = {}    # path -> channel id whose text it shows
        self.nodes = []
        self.windows = False   # (shows a window: needs the person's screen)
        self.controls = []     # (port, width, height, input channel or None, title, nth opening): control windows
        self.taps = []         # (port, node id): what ffmpeg writes there goes to that text/files node
        self.players = []      # ports: raw sound for a player (speakers on Windows)

    def key(self):
        """Same key = the same run (ports aside)."""
        data = {"argv": [a if "127.0.0.1:" not in a else "tcp" for a in self.argv],
                "feeds": [f[1] for f in self.feeds], "sends": [s[1] for s in self.sends],
                "controls": [c[1:] for c in self.controls], "taps": [t[1] for t in self.taps],
                "players": len(self.players)}
        return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]


def subtitles_file(state_dir, nid):
    return os.path.join(state_dir, "subtitles", f"{nid}.txt")


def kind_of_port(node, side, index, channels):
    t = node["type"]
    if t in (setups.CHANNEL_IN, setups.CHANNEL_OUT):
        return (channels.get(node["props"].get("channel")) or {}).get("type")
    spec = catalog.NODES.get(t)
    if not spec:
        return None
    rows = spec["ins" if side == "i" else "outs"]
    return rows[index][1] if index < len(rows) else None


def is_sink(node, channels):
    t = node["type"]
    if t == setups.CHANNEL_OUT:
        return (channels.get(node["props"].get("channel")) or {}).get("type") in MEDIA and \
            (channels.get(node["props"].get("channel")) or {}).get("send")
    spec = catalog.NODES.get(t)
    return bool(spec and spec.get("sink"))


def is_source(node, channels):
    t = node["type"]
    if t == setups.CHANNEL_IN:
        ch = channels.get(node["props"].get("channel")) or {}
        return ch.get("type") in MEDIA and ch.get("receive")
    spec = catalog.NODES.get(t)
    return bool(spec and spec.get("src"))


def compile_setup(setup, channels, state_dir, memo=None, problems=None):
    """[Job] for this setup. channels: this machine's channels (state.my_channels()).
    memo keeps file names steady between runs; problems gets {node id: plain sentence}."""
    setup = setups.clean(setup)
    memo = memo if memo is not None else {}
    problems = problems if problems is not None else {}
    nodes = setup["nodes"]
    media_links = []
    for a, b, pa, pb in setup["links"]:
        ka = kind_of_port(nodes[a], "o", pa, channels)
        kb = kind_of_port(nodes[b], "i", pb, channels)
        if ka in MEDIA and kb in MEDIA and ka == kb:
            media_links.append((a, b, pa, pb, ka))
        elif ka == "onoff" and kb == "onoff":
            nodes[b]["props"]["_on"] = catalog.onoff_value(nodes[a], nid=a)
        elif ka == "input" and kb == "input" and nodes[a]["type"] == "control" and nodes[b]["type"] == setups.CHANNEL_OUT:
            ch = channels.get(nodes[b]["props"].get("channel")) or {}
            if ch.get("send") and setups.channel_ends(setup).get(nodes[b]["props"].get("channel")):
                nodes[a]["props"]["_input"] = nodes[b]["props"].get("channel")
        elif ka == "text" and kb == "text" and nodes[b]["type"] == "subtitles":
            nodes[b]["props"]["_textfile"] = subtitles_file(state_dir, b)
            if nodes[a]["type"] == setups.CHANNEL_IN:
                nodes[b]["props"]["_textchannel"] = nodes[a]["props"].get("channel")
    # which inputs each node has, and which nodes lead to an output
    into = {}
    for a, b, pa, pb, k in media_links:
        into.setdefault(b, {})[pb] = (a, pa, k)
    live = set()
    stack = [nid for nid, n in nodes.items() if is_sink(n, channels) and into.get(nid)]
    while stack:
        nid = stack.pop()
        if nid in live:
            continue
        n = nodes[nid]
        spec = catalog.NODES.get(n["type"]) or {}
        if spec.get("flt") and n["type"] != "mix" and 0 not in into.get(nid, {}):
            continue  # (a filter with nothing in its first dot passes nothing on)
        live.add(nid)
        for a, _, _ in into.get(nid, {}).values():
            stack.append(a)
    # drop what can't run (a source that isn't one, a filter whose input is dead)
    changed = True
    while changed:
        changed = False
        for nid in list(live):
            n = nodes[nid]
            ins = {pb: v for pb, v in into.get(nid, {}).items() if v[0] in live}
            spec = catalog.NODES.get(n["type"]) or {}
            dead = (not is_source(n, channels) and not ins) or (spec.get("flt") and n["type"] != "mix" and 0 not in ins)
            if dead:
                live.discard(nid)
                changed = True
    # groups that are wired together
    group = {nid: nid for nid in live}

    def find(x):
        while group[x] != x:
            group[x] = group[group[x]]
            x = group[x]
        return x
    for a, b, pa, pb, k in media_links:
        if a in live and b in live:
            group[find(a)] = find(b)
    groups = {}
    for nid in live:
        groups.setdefault(find(nid), []).append(nid)
    jobs = []
    for members in groups.values():
        job = _build(sorted(members), nodes, into, live, channels, memo, problems)
        if job:
            jobs.append(job)
    return jobs


def _build(members, nodes, into, live, channels, memo, problems):
    job = Job()
    job.nodes = members
    inputs, parts, outputs = [], [], []
    # consumers of each output dot
    uses = {}
    for b in members:
        for pb, (a, pa, k) in into.get(b, {}).items():
            if a in live:
                uses.setdefault((a, pa), []).append((b, pb, k))
    label_in = {}  # (node, input dot) -> label

    def hand_out(a, pa, base, k):
        consumers = uses.get((a, pa), [])
        if not consumers:
            parts.append(f"{base}{'anullsink' if k == 'audio' else 'nullsink'}")
            return
        if len(consumers) == 1:
            label_in[(consumers[0][0], consumers[0][1])] = base
            return
        outs = [f"[s{a}_{pa}_{i}]" for i in range(len(consumers))]
        parts.append(f"{base}{'asplit' if k == 'audio' else 'split'}={len(consumers)}{''.join(outs)}")
        for (b, pb, _), lab in zip(consumers, outs):
            label_in[(b, pb)] = lab

    # sources first
    for nid in members:
        n = nodes[nid]
        if not is_source(n, channels):
            continue
        if n["type"] == setups.CHANNEL_IN:
            cid = n["props"].get("channel")
            port = free_port()
            idx = len(inputs)
            inputs.append(["-f", "mpegts", "-probesize", "500000", "-analyzeduration", "500000", "-fflags", "nobuffer",
                           "-flags", "low_delay", "-i", f"tcp://127.0.0.1:{port}?listen=1"])
            job.feeds.append((port, ("channel", cid)))
            k = channels[cid]["type"]
            base = f"[n{nid}_0]"
            parts.append(f"[{idx}:{'a' if k == 'audio' else 'v'}:0]{'anull' if k == 'audio' else 'null'}{base}")
            hand_out(nid, 0, base, k)
            continue
        spec = catalog.NODES[n["type"]]
        try:
            src = spec["src"](n["props"])
        except Exception as e:  # noqa: BLE001 - a bad setting
            problems[nid] = f"Can't start: {e}"
            continue
        if "needs" in src and not src["needs"]:
            problems[nid] = src.get("missing") or "Pick what it plays (or which device) in its settings."
            continue
        if src.get("portal"):
            src = {"feed": ["server-link", "--screencast", src["fps"], "1" if src["cursor"] else "0"],
                   "args": ["-f", "matroska"]}
        idx = len(inputs)
        if "feed" in src or src.get("flow"):
            port = free_port()
            inputs.append(src["args"] + ["-i", f"tcp://127.0.0.1:{port}?listen=1"])
            job.feeds.append((port, ("flow", nid) if src.get("flow") else ("cmd", src["feed"])))
        else:
            inputs.append(src["args"])
        for p, (_, k) in enumerate(spec["outs"]):
            base = f"[n{nid}_{p}]"
            parts.append(f"[{idx}:{'a' if k == 'audio' else 'v'}:0]{'aresample=48000,anull' if k == 'audio' else 'null'}{base}")
            hand_out(nid, p, base, k)
    # filters, in an order where inputs come first
    done = {nid for nid in members if is_source(nodes[nid], channels)}
    pending = [nid for nid in members if catalog.NODES.get(nodes[nid]["type"], {}).get("flt")]
    while pending:
        progress = False
        for nid in list(pending):
            ins = {pb: v for pb, v in into.get(nid, {}).items() if v[0] in live}
            if not all(v[0] in done for v in ins.values()):
                continue
            pending.remove(nid)
            progress = True
            n = nodes[nid]
            spec = catalog.NODES[n["type"]]
            have = {pb for pb in ins if (nid, pb) in label_in}
            text = spec["flt"](n["props"], have)
            extra_labels = []
            for ex in (spec.get("extra") or (lambda p: []))(n["props"]):
                extra_labels.append(f"[{len(inputs)}:v:0]")
                inputs.append(ex)
            subs = {f"i{pb}": label_in.get((nid, pb), "") for pb in range(len(spec["ins"]))}
            subs.update({f"x{i}": lab for i, lab in enumerate(extra_labels)})
            for p, (_, k) in enumerate(spec["outs"]):
                subs[f"o{p}"] = f"[n{nid}_{p}]"
            if n["props"].get("_textfile"):
                job.textfiles[n["props"]["_textfile"]] = n["props"].get("_textchannel")
            for key, val in subs.items():
                text = text.replace("{" + key + "}", val)
            # private labels inside a node's text must not clash with another node's
            for word in ("[cs0]", "[cs1]", "[pips]", "[pipa]", "[mv0]", "[mv1]", "[mv2]", "[mv3]", "[gsf]", "[gsf2]",
                         "[gsa]", "[gsb]", "[gsbg]", "[ovp]", "[ovb]", "[bla]", "[blb]", "[blc]"):
                text = text.replace(word, word[:-1] + nid + "]")
            parts.append(text)
            done.add(nid)
            for p, (_, k) in enumerate(spec["outs"]):
                hand_out(nid, p, f"[n{nid}_{p}]", k)
        if not progress:
            for nid in pending:
                problems[nid] = "This is wired in a circle."
            return None
    # outputs
    for nid in members:
        n = nodes[nid]
        if not is_sink(n, channels):
            continue
        labels = [(pb, label_in[(nid, pb)]) for pb in sorted(into.get(nid, {})) if (nid, pb) in label_in]
        if not labels:
            continue
        if n["type"] == setups.CHANNEL_OUT:
            cid = n["props"].get("channel")
            k = channels[cid]["type"]
            port = free_port()
            lab = labels[0][1]
            if k == "video":
                size = n["props"].get("size") or "same"
                h = 2160 if size == "same" or not size.isdigit() else min(int(size), 2160)
                fps = int(catalog.num(n["props"], "fps", 30, 5, 60))
                enc, extra = catalog.video_encoder()
                parts.append(f"{lab}scale=-2:'min(ih,{h})':flags=lanczos,fps={fps},format=yuv420p[e{nid}]")
                args = ["-map", f"[e{nid}]", "-c:v", enc, *extra, "-b:v", catalog.bitrate_for(h), "-maxrate",
                        catalog.bitrate_for(h), "-bufsize", catalog.bitrate_for(h), "-g", str(fps),
                        "-bsf:v", "dump_extra=freq=keyframe"]
            else:
                kbps = n["props"].get("kbps") if n["props"].get("kbps") in ("64", "128", "256") else "128"
                parts.append(f"{lab}aresample=48000[e{nid}]")
                args = ["-map", f"[e{nid}]", "-c:a", "libopus", "-b:a", f"{kbps}k", "-application", "lowdelay",
                        "-frame_duration", "10", "-ac", "2"]
            outputs.append(args + ["-flush_packets", "1", "-muxdelay", "0", "-f", "mpegts",
                                   f"tcp://127.0.0.1:{port}?listen=1"])
            job.sends.append((port, cid))
            continue
        spec = catalog.NODES[n["type"]]
        props = n["props"]
        for (mid, k), v in memo.items():
            if mid == nid and k.startswith("_file_"):
                props[k] = v
        try:
            sink = spec["sink"](props)
        except Exception as e:  # noqa: BLE001
            problems[nid] = f"Can't start: {e}"
            continue
        for k, v in props.items():
            if k.startswith("_file_"):
                memo[(nid, k)] = v
        if "needs" in sink and not sink["needs"]:
            problems[nid] = {"vcam": "No virtual camera here: install v4l2loopback (Server Link asks for it)."}.get(
                sink.get("to"), "Something it needs is missing.")
            continue
        if sink.get("to") == "control":
            h = int(props.get("size")) if str(props.get("size", "")).isdigit() else 1080
            w = h * 16 // 9
            port = free_port()
            parts.append(f"{labels[0][1]}scale={w}:{h}:force_original_aspect_ratio=decrease,"
                         f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=rgb24[e{nid}]")
            outputs.append(["-map", f"[e{nid}]", "-f", "rawvideo", f"tcp://127.0.0.1:{port}?listen=1"])
            job.controls.append((port, w, h, props.get("_input"), props.get("#title") or "Server Link",
                                 props.get("#again") or "0"))
            job.windows = True
            continue
        if sink.get("to") == "player":
            port = free_port()
            outputs.append(["-map", labels[0][1]] + sink["args"] + [f"tcp://127.0.0.1:{port}?listen=1"])
            job.players.append(port)
            job.windows = True
            continue
        if sink.get("to") == "flow":
            port = free_port()
            lab = labels[0][1]
            if sink.get("pre"):
                parts.append(f"{lab}{sink['pre']}[e{nid}]")
                lab = f"[e{nid}]"
            outputs.append(["-map", lab] + sink["args"] + ["-flush_packets", "1", f"tcp://127.0.0.1:{port}?listen=1"])
            job.taps.append((port, nid))
            continue
        maps = []
        for pb, lab in labels:
            kind = spec["ins"][pb][1]
            if kind == "video" and sink.get("to") in ("window", "vcam"):
                parts.append(f"{lab}format=yuv420p[e{nid}_{pb}]")
                lab = f"[e{nid}_{pb}]"
            maps += ["-map", lab]
        job.windows |= sink.get("to") == "window"
        outputs.append(maps + sink["args"])
    if not outputs:
        return None
    argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    for a in inputs:
        argv += a
    argv += ["-filter_complex", ";".join(parts)]
    for o in outputs:
        argv += o
    job.argv = argv
    return job
