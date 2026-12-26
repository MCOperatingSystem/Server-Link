# SPDX-License-Identifier: GPL-3.0-or-later
"""The sound and video nodes a machine's inside setup can use (rewritten from Audio
Nodes, without the ones a home network has no use for). Each node says:

  title, group          for the add menu
  ins, outs             its dots: [(label, kind)], kind "audio", "video", "text" or "onoff"
  opts                  its settings: [Opt]; values are kept as text in the setup
  src(props)            a source: {"args": [...ffmpeg input args...]} or {"feed": argv, "args": [...]}
  flt(props, have)      a filter: ffmpeg filter text with {i0} {i1}… {o0} {o1}… and {x0}… for
                        extra inputs; have = which inputs are wired
  extra(props)          extra ffmpeg inputs a filter needs (a picture file…)
  sink(props)           an output: {"args": [...ffmpeg output args...], "to": target}

Everything is turned into ffmpeg runs by compile.py, so it runs at full size (up to 4K)
and on the graphics card's encoder where there is one."""

import math
import os
import re
import shutil
import subprocess
import sys
import time

LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform.startswith("win")
MAC = sys.platform == "darwin"


class Opt:
    def __init__(self, key, label, kind="number", default="", lo=None, hi=None, step=None, choices=None, unit=""):
        self.key, self.label, self.kind, self.default = key, label, kind, str(default)
        self.lo, self.hi, self.step, self.choices, self.unit = lo, hi, step, choices, unit


def num(props, key, default=0.0, lo=None, hi=None):
    try:
        v = float(str(props.get(key, default)).replace(",", "."))
    except ValueError:
        v = float(default)
    if not math.isfinite(v):
        v = float(default)
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def on(props, key, default=False):
    v = str(props.get(key, "1" if default else "0")).lower()
    return v in ("1", "true", "yes", "on")


def esc(text):
    """Text inside an ffmpeg filter argument."""
    return str(text).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace(",", "\\,")


# ---------------------------------------------------------------------- devices

def _run(argv, timeout=5):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def pulse_list(what):
    """[(name, description)] of "sources" (microphones) or "sinks" (speakers)."""
    if not shutil.which("pactl"):
        return []
    out = []
    name = None
    for line in _run(["pactl", "list", what]).splitlines():
        line = line.strip()
        if line.startswith("Name:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Description:") and name:
            desc = line.split(":", 1)[1].strip()
            if what != "sources" or not name.endswith(".monitor"):
                out.append((name, desc))
            name = None
    return out


_dshow = {}


def dshow_list(kind):
    """(Windows) [(name, name)] of the "audio" or "video" devices ffmpeg can open."""
    if "t" not in _dshow or time.time() - _dshow["t"] > 30:
        _dshow.clear()
        _dshow["t"] = time.time()
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                               capture_output=True, encoding="utf-8", errors="replace", timeout=10)
            text = r.stderr
        except (OSError, subprocess.SubprocessError):
            text = ""
        section = None
        for line in text.splitlines():
            if "DirectShow video devices" in line:
                section = "video"
            elif "DirectShow audio devices" in line:
                section = "audio"
            if "Alternative name" in line or '"' not in line:
                continue
            name = line.split('"')[1]
            kind_ = "video" if "(video)" in line else "audio" if "(audio)" in line else section
            if kind_:
                _dshow.setdefault(kind_, []).append((name, name))
    return list(_dshow.get(kind, []))


_avf = {}


def avf_list(kind):
    """(Mac) [(name, name)] of the "audio" or "video" devices ffmpeg can open."""
    if "t" not in _avf or time.time() - _avf["t"] > 30:
        _avf.clear()
        _avf["t"] = time.time()
        try:
            text = subprocess.run(["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                                  capture_output=True, encoding="utf-8", errors="replace", timeout=10).stderr
        except (OSError, subprocess.SubprocessError):
            text = ""
        section = None
        for line in text.splitlines():
            if "AVFoundation" in line and "devices:" in line:
                section = "video" if "video" in line else "audio"
            elif section and (m := re.search(r"\] \[\d+\] (.+)$", line)):
                _avf.setdefault(section, []).append((m[1], m[1]))
    return list(_avf.get(kind, []))


def microphones():
    if WINDOWS or MAC:
        return [("", "Default microphone")] + (dshow_list if WINDOWS else avf_list)("audio")
    return [("", "Default microphone")] + pulse_list("sources")


def speakers():
    if not LINUX:
        return [("", "Default speakers")]
    return [("", "Default speakers")] + pulse_list("sinks")


def _mic_args(p):
    if WINDOWS:
        dev = p.get("device") or next(iter(n for n, _ in dshow_list("audio")), "")
        return {"args": ["-f", "dshow", "-audio_buffer_size", "40", "-i", f"audio={dev}"], "needs": dev,
                "missing": "No microphone found on this computer."}
    if MAC:
        return {"args": ["-f", "avfoundation", "-i", ":" + (p.get("device") or "default")],
                "needs": avf_list("audio"), "missing": "No microphone found on this computer."}
    return {"args": ["-f", "pulse", "-fragment_size", "1920", "-i", p.get("device") or "default"]}


def _camera_args(p):
    dev = p.get("device") or (cameras()[0][0])
    fps, size = str(int(num(p, "fps", 30))), _wh(p.get("size") or "1080")
    if WINDOWS:
        return {"args": ["-f", "dshow", "-rtbufsize", "200M", "-framerate", fps, "-video_size", size,
                         "-i", f"video={dev}"], "needs": dev, "missing": "No camera found on this computer."}
    if MAC:
        return {"args": ["-f", "avfoundation", "-framerate", fps, "-video_size", size, "-i", f"{dev}:none"],
                "needs": dev, "missing": "No camera found on this computer."}
    return {"args": ["-f", "v4l2", "-framerate", fps, "-video_size", size, "-input_format", "mjpeg", "-i", dev],
            "needs": dev, "missing": "No camera found on this computer."}


def cameras():
    out = []
    if WINDOWS:
        out = dshow_list("video")
    if MAC:
        out = [d for d in avf_list("video") if not d[0].startswith("Capture screen")]
    if LINUX:
        base = "/sys/class/video4linux"
        for dev in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            try:
                with open(os.path.join(base, dev, "name")) as f:
                    name = f.read().strip()
            except OSError:
                name = dev
            if "loopback" in name.lower() or "server link" in name.lower():
                continue
            out.append((f"/dev/{dev}", name))
    return out or [("", "No camera found")]


def loopback_camera():
    base = "/sys/class/video4linux"
    for dev in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, dev, "name")) as f:
                name = f.read().strip().lower()
        except OSError:
            continue
        if "loopback" in name or "server link" in name:
            return f"/dev/{dev}"
    return None


def playing_apps():
    """[(app name, label)] of apps playing sound right now (PipeWire)."""
    if not shutil.which("pactl"):
        return []
    out, props = [], {}
    for line in _run(["pactl", "list", "sink-inputs"]).splitlines() + ["Sink Input #end"]:
        line = line.strip()
        if line.startswith("Sink Input #"):
            name = props.get("application.process.binary") or props.get("application.name")
            if name and (name, name) not in out:
                out.append((name, props.get("application.name") or name))
            props = {}
        elif " = " in line:
            k, _, v = line.partition(" = ")
            props[k.strip()] = v.strip().strip('"')
    return out


# ---------------------------------------------------------------------- sizes and encoders

SIZES = [("same", "Same as it comes (up to 4K)"), ("2160", "4K (2160p)"), ("1440", "1440p"), ("1080", "1080p"),
         ("720", "720p"), ("480", "480p")]
RATES = [("30", "30 per second"), ("60", "60 per second"), ("24", "24 per second"), ("15", "15 per second")]

_encoder = None


def video_encoder():
    """The best H.264 encoder that works here: graphics card first."""
    global _encoder
    if _encoder:
        return _encoder
    tries = [("h264_nvenc", ["-preset", "p1", "-tune", "ll"]),
             ("h264_qsv", ["-preset", "veryfast"]),
             ("h264_amf", ["-usage", "ultralowlatency"]),
             ("h264_videotoolbox", ["-realtime", "1"]),  # (Mac)
             ("libx264", ["-preset", "veryfast", "-tune", "zerolatency"]),
             ("libopenh264", [])]  # (Fedora's own ffmpeg has this one, not x264)
    for name, extra in tries:
        if name.endswith(("nvenc", "qsv", "amf", "videotoolbox")) and os.environ.get("SERVER_LINK_SOFTWARE_VIDEO"):
            continue
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=s=256x144:d=0.2", "-c:v", name, *extra, "-f", "null", "-"],
                           capture_output=True, timeout=20) if shutil.which("ffmpeg") else None
        if r is not None and r.returncode == 0:
            _encoder = (name, extra)
            return _encoder
    _encoder = ("libx264", ["-preset", "veryfast", "-tune", "zerolatency"])
    return _encoder


def bitrate_for(height):
    return {2160: "40M", 1440: "20M", 1080: "12M", 720: "6M", 480: "3M"}.get(height, "40M")


# ---------------------------------------------------------------------- the nodes

def _sources():
    return {
        "mic": dict(title="Microphone", group="Inputs", outs=[("Sound", "audio")],
                    opts=[Opt("device", "Device", "choice", "", choices=microphones)],
                    src=_mic_args),
        "app": dict(title="App audio", group="Inputs", outs=[("Sound", "audio")],
                    opts=[Opt("app", "App", "choice", "", choices=playing_apps)],
                    src=lambda p: {"feed": ["pw-record", "--format", "s16", "--rate", "48000", "--channels", "2",
                                            "-P", f"{{ stream.capture.sink=true target.object={p.get('app') or ''} }}",
                                            "-"],
                                   "args": ["-f", "s16le", "-ar", "48000", "-ac", "2"]}),
        "file": dict(title="Audio file", group="Inputs", outs=[("Sound", "audio")],
                     opts=[Opt("path", "File", "file", ""), Opt("loop", "Loop it", "toggle", "1")],
                     src=lambda p: {"args": ["-re"] + (["-stream_loop", "-1"] if on(p, "loop", True) else []) +
                                    ["-i", p.get("path") or ""], "needs": p.get("path")}),
        "tone": dict(title="Test tone", group="Inputs", outs=[("Sound", "audio")],
                     opts=[Opt("freq", "Pitch", default=440, lo=20, hi=20000, unit="Hz")],
                     src=lambda p: {"args": ["-re", "-f", "lavfi", "-i",
                                             f"sine=frequency={num(p, 'freq', 440, 20, 20000):g}:sample_rate=48000"]}),
        "camera": dict(title="Camera", group="Inputs", outs=[("Picture", "video")],
                       opts=[Opt("device", "Camera", "choice", "", choices=cameras),
                             Opt("size", "Size", "choice", "1080", choices=lambda: SIZES[1:]),
                             Opt("fps", "Frames", "choice", "30", choices=lambda: RATES)],
                       src=_camera_args),
        "screen": dict(title="Screen", group="Inputs", outs=[("Picture", "video")],
                       opts=[Opt("fps", "Frames", "choice", "30", choices=lambda: RATES),
                             Opt("cursor", "Show the mouse", "toggle", "1")],
                       src=lambda p: _screen(p)),
        "videofile": dict(title="Video file", group="Inputs", outs=[("Picture", "video"), ("Sound", "audio")],
                          opts=[Opt("path", "File", "file", ""), Opt("loop", "Loop it", "toggle", "1")],
                          src=lambda p: {"args": ["-re"] + (["-stream_loop", "-1"] if on(p, "loop", True) else []) +
                                         ["-i", p.get("path") or ""], "needs": p.get("path")}),
        "picture": dict(title="Picture", group="Inputs", outs=[("Picture", "video")],
                        opts=[Opt("path", "Picture (empty: a test picture)", "file", ""),
                              Opt("size", "Test picture size", "choice", "2160", choices=lambda: SIZES[1:])],
                        src=lambda p: {"args": ["-re", "-loop", "1", "-framerate", "30", "-i", p["path"]]} if p.get("path")
                        else {"args": ["-re", "-f", "lavfi", "-i", f"testsrc2=size={_wh(p.get('size') or '2160', 'x')}:rate=30"]}),
    }


def _wh(height, sep="x"):
    h = int(height) if str(height).isdigit() else 1080
    return f"{h * 16 // 9}{sep}{h}"


def _screen(p):
    fps = str(int(num(p, "fps", 30)))
    if WINDOWS:
        return {"args": ["-f", "gdigrab", "-framerate", fps, "-draw_mouse", "1" if on(p, "cursor", True) else "0",
                         "-i", "desktop"]}
    if MAC:  # (macOS asks the person once whether Server Link may see the screen)
        return {"args": ["-f", "avfoundation", "-framerate", fps, "-capture_cursor", "1" if on(p, "cursor", True) else "0",
                         "-i", "Capture screen 0:none"]}
    if LINUX and os.environ.get("WAYLAND_DISPLAY"):
        # Wayland: the desktop asks which screen to share (portal), PipeWire gives the picture
        return {"portal": True, "fps": fps, "cursor": on(p, "cursor", True)}
    return {"args": ["-f", "x11grab", "-framerate", fps, "-draw_mouse", "1" if on(p, "cursor", True) else "0",
                     "-i", os.environ.get("DISPLAY") or ":0"]}


def _filters():
    A = [("Sound", "audio")]
    V = [("Picture", "video")]
    return {
        # volume & dynamics
        "gain": dict(title="Volume", group="Volume & dynamics", ins=A, outs=A,
                     opts=[Opt("db", "Volume", default=0, lo=-60, hi=30, unit="dB")],
                     flt=lambda p, h: f"{{i0}}volume={num(p, 'db', 0, -60, 30):g}dB{{o0}}"),
        "agc": dict(title="Auto loudness", group="Volume & dynamics", ins=A, outs=A,
                    opts=[Opt("strength", "Strength", default=50, lo=0, hi=100, unit="%")],
                    flt=lambda p, h: f"{{i0}}dynaudnorm=f=150:g={int(3 + num(p, 'strength', 50, 0, 100) / 100 * 28) | 1}{{o0}}"),
        "comp": dict(title="Compressor", group="Volume & dynamics", ins=A, outs=A,
                     opts=[Opt("threshold", "Threshold", default=-20, lo=-60, hi=0, unit="dB"),
                           Opt("ratio", "Ratio", default=4, lo=1, hi=20), Opt("makeup", "Make-up gain", default=0, lo=0, hi=24, unit="dB")],
                     flt=lambda p, h: f"{{i0}}acompressor=threshold={num(p, 'threshold', -20, -60, 0):g}dB:"
                                      f"ratio={num(p, 'ratio', 4, 1, 20):g}:makeup={10 ** (num(p, 'makeup', 0, 0, 24) / 20):.3f}{{o0}}"),
        "limit": dict(title="Limiter", group="Volume & dynamics", ins=A, outs=A,
                      opts=[Opt("ceiling", "Ceiling", default=-1, lo=-30, hi=0, unit="dB")],
                      flt=lambda p, h: f"{{i0}}alimiter=limit={10 ** (num(p, 'ceiling', -1, -30, 0) / 20):.4f}:level=disabled{{o0}}"),
        "duck": dict(title="Ducking", group="Volume & dynamics", ins=[("A (gets quieter)", "audio"), ("B (plays over)", "audio")],
                     outs=A, opts=[Opt("amount", "How much quieter", default=12, lo=1, hi=40, unit="dB")],
                     flt=lambda p, h: (f"{{i0}}{{i1}}sidechaincompress=threshold=0.02:ratio={1 + num(p, 'amount', 12, 1, 40) / 2:g}"
                                       f":attack=20:release=400{{o0}}") if 1 in h else "{i0}anull{o0}"),
        # voice cleanup
        "denoise": dict(title="Noise suppression", group="Voice cleanup", ins=A, outs=A,
                        opts=[Opt("strength", "Strength", default=20, lo=1, hi=90, unit="dB")],
                        flt=lambda p, h: f"{{i0}}afftdn=nr={num(p, 'strength', 20, 1, 90):g}:nf=-40{{o0}}"),
        "declick": dict(title="Click removal", group="Voice cleanup", ins=A, outs=A, opts=[],
                        flt=lambda p, h: "{i0}adeclick{o0}"),
        "gate": dict(title="Noise gate", group="Voice cleanup", ins=A, outs=A,
                     opts=[Opt("threshold", "Opens above", default=-45, lo=-80, hi=0, unit="dB")],
                     flt=lambda p, h: f"{{i0}}agate=threshold={10 ** (num(p, 'threshold', -45, -80, 0) / 20):.5f}:range=0.001{{o0}}"),
        "filter": dict(title="Filter", group="Voice cleanup", ins=A, outs=A,
                       opts=[Opt("mode", "Kind", "choice", "highpass", choices=lambda: [
                           ("highpass", "Cut the lows"), ("lowpass", "Cut the highs"), ("bandpass", "Only a band"),
                           ("bandreject", "Cut a band")]), Opt("freq", "Frequency", default=120, lo=20, hi=20000, unit="Hz")],
                       flt=lambda p, h: f"{{i0}}{p.get('mode') if p.get('mode') in ('highpass', 'lowpass', 'bandpass', 'bandreject') else 'highpass'}"
                                        f"=f={num(p, 'freq', 120, 20, 20000):g}{{o0}}"),
        # tone & pitch
        "eq": dict(title="Equalizer", group="Tone & pitch", ins=A, outs=A,
                   opts=[Opt("low", "Bass", default=0, lo=-20, hi=20, unit="dB"), Opt("mid", "Middle", default=0, lo=-20, hi=20, unit="dB"),
                         Opt("high", "Treble", default=0, lo=-20, hi=20, unit="dB")],
                   flt=lambda p, h: f"{{i0}}bass=g={num(p, 'low', 0, -20, 20):g},equalizer=f=1000:t=o:w=1.5:g={num(p, 'mid', 0, -20, 20):g},"
                                    f"treble=g={num(p, 'high', 0, -20, 20):g}{{o0}}"),
        "pitch": dict(title="Pitch shift", group="Tone & pitch", ins=A, outs=A,
                      opts=[Opt("semitones", "Semitones", default=0, lo=-12, hi=12)],
                      flt=lambda p, h: f"{{i0}}rubberband=pitch={2 ** (num(p, 'semitones', 0, -12, 12) / 12):.4f}{{o0}}"),
        "stereo": dict(title="Stereo / pan", group="Tone & pitch", ins=A, outs=A,
                       opts=[Opt("pan", "Left ↔ right", default=0, lo=-1, hi=1, step=0.1), Opt("mono", "Mono", "toggle", "0")],
                       flt=lambda p, h: "{i0}" + ("pan=stereo|c0=.5*c0+.5*c1|c1=.5*c0+.5*c1," if on(p, "mono") else "") +
                       f"stereotools=balance_out={num(p, 'pan', 0, -1, 1):g}{{o0}}"),
        # effects
        "echo": dict(title="Echo", group="Effects", ins=A, outs=A,
                     opts=[Opt("ms", "Delay", default=300, lo=20, hi=2000, unit="ms"), Opt("decay", "Fade", default=40, lo=1, hi=90, unit="%")],
                     flt=lambda p, h: f"{{i0}}aecho=0.8:0.9:{num(p, 'ms', 300, 20, 2000):g}:{num(p, 'decay', 40, 1, 90) / 100:g}{{o0}}"),
        "reverb": dict(title="Reverb", group="Effects", ins=A, outs=A,
                       opts=[Opt("room", "Room size", default=50, lo=1, hi=100, unit="%")],
                       flt=lambda p, h: _reverb(num(p, "room", 50, 1, 100))),
        "chorus": dict(title="Chorus", group="Effects", ins=A, outs=A, opts=[],
                       flt=lambda p, h: "{i0}chorus=0.5:0.9:50|60|40:0.4|0.32|0.3:0.25|0.4|0.3:2|2.3|1.3{o0}"),
        "dist": dict(title="Distortion", group="Effects", ins=A, outs=A,
                     opts=[Opt("drive", "Drive", default=12, lo=0, hi=40, unit="dB")],
                     flt=lambda p, h: f"{{i0}}volume={num(p, 'drive', 12, 0, 40):g}dB,asoftclip=type=atan,"
                                      f"volume={-num(p, 'drive', 12, 0, 40) / 2:g}dB{{o0}}"),
        "crush": dict(title="Bitcrusher", group="Effects", ins=A, outs=A,
                      opts=[Opt("bits", "Bits", default=8, lo=1, hi=16), Opt("down", "Rough", default=4, lo=1, hi=64)],
                      flt=lambda p, h: f"{{i0}}acrusher=bits={num(p, 'bits', 8, 1, 16):g}:samples={num(p, 'down', 4, 1, 64):g}:mode=lin{{o0}}"),
        "robot": dict(title="Robot voice", group="Effects", ins=A, outs=A, opts=[],
                      flt=lambda p, h: "{i0}afftfilt=real='hypot(re\\,im)':imag='0':win_size=512:overlap=0.75{o0}"),
        # routing
        "mix": dict(title="Mix", group="Routing", ins=[("In 1", "audio"), ("In 2", "audio"), ("In 3", "audio"), ("In 4", "audio")],
                    outs=A, opts=[],
                    flt=lambda p, h: "".join(f"{{i{i}}}" for i in sorted(h)) + f"amix=inputs={len(h)}:normalize=0:dropout_transition=0{{o0}}"
                    if len(h) > 1 else f"{{i{min(h)}}}anull{{o0}}"),
        "delay": dict(title="Delay", group="Routing", ins=A, outs=A,
                      opts=[Opt("ms", "Delay", default=500, lo=0, hi=60000, unit="ms")],
                      flt=lambda p, h: f"{{i0}}adelay=delays={num(p, 'ms', 500, 0, 60000):g}:all=1{{o0}}"),
        "switch": dict(title="Switch", group="Routing", ins=[("Sound", "audio"), ("On/off", "onoff")], outs=A,
                       opts=[Opt("on", "On", "toggle", "1")],
                       flt=lambda p, h: "{i0}" + ("anull" if p.get("_on", on(p, "on", True)) else "volume=0") + "{o0}"),
        "coupler": dict(title="Splitter (A/B)", group="Routing", ins=A, outs=[("A", "audio"), ("B", "audio")],
                        opts=[Opt("to", "Send to", "choice", "both", choices=lambda: [("both", "Both"), ("a", "A only"), ("b", "B only")])],
                        flt=lambda p, h: "{i0}asplit=2[cs0][cs1];[cs0]volume=" + ("0" if p.get("to") == "b" else "1") +
                        "{o0};[cs1]volume=" + ("0" if p.get("to") == "a" else "1") + "{o1}"),
        # video
        "crop": dict(title="Crop", group="Video", ins=V, outs=V,
                     opts=[Opt(k, f"Cut off the {k}", default=0, lo=0, hi=45, unit="%") for k in ("left", "right", "top", "bottom")],
                     flt=lambda p, h: "{i0}crop=" + ":".join([
                         f"iw*{1 - (num(p, 'left', 0, 0, 45) + num(p, 'right', 0, 0, 45)) / 100:.4f}",
                         f"ih*{1 - (num(p, 'top', 0, 0, 45) + num(p, 'bottom', 0, 0, 45)) / 100:.4f}",
                         f"iw*{num(p, 'left', 0, 0, 45) / 100:.4f}", f"ih*{num(p, 'top', 0, 0, 45) / 100:.4f}"]) + "{o0}"),
        "resize": dict(title="Resize", group="Video", ins=V, outs=V,
                       opts=[Opt("size", "Size", "choice", "1080", choices=lambda: SIZES[1:] + [("1080v", "Vertical 1080×1920"), ("1080sq", "Square 1080×1080")])],
                       flt=lambda p, h: "{i0}scale=" + {"1080v": "1080:1920", "1080sq": "1080:1080"}.get(
                           p.get("size"), _wh(p.get("size") or "1080", ":")) + ":flags=lanczos{o0}"),
        "pip": dict(title="Picture-in-picture", group="Video", ins=[("Big picture", "video"), ("Small picture", "video")], outs=V,
                    opts=[Opt("corner", "Corner", "choice", "br", choices=lambda: [("br", "Bottom right"), ("bl", "Bottom left"),
                                                                              ("tr", "Top right"), ("tl", "Top left")]),
                          Opt("size", "Small size", default=25, lo=5, hi=60, unit="%")],
                    flt=lambda p, h: _pip(p) if 1 in h else "{i0}null{o0}"),
        "multiview": dict(title="Multi-view", group="Video", ins=[(f"Picture {i}", "video") for i in range(1, 5)], outs=V,
                          opts=[Opt("size", "Size", "choice", "1080", choices=lambda: SIZES[1:])],
                          flt=lambda p, h: _multiview(p, h)),
        "greenscreen": dict(title="Green screen", group="Video", ins=[("Picture", "video"), ("Background", "video")], outs=V,
                            opts=[Opt("color", "Colour to take out", "color", "#00ff00"),
                                  Opt("similar", "How close", default=15, lo=1, hi=60, unit="%")],
                            flt=lambda p, h: _greenscreen(p, h)),
        "overlay": dict(title="Picture overlay", group="Video", ins=V, outs=V,
                        opts=[Opt("path", "Picture (png with see-through parts)", "file", ""),
                              Opt("corner", "Where", "choice", "full", choices=lambda: [("full", "Over everything"), ("br", "Bottom right"),
                                                                                    ("bl", "Bottom left"), ("tr", "Top right"), ("tl", "Top left")])],
                        extra=lambda p: [["-loop", "1", "-i", p["path"]]] if p.get("path") else [],
                        flt=lambda p, h: _overlay(p)),
        "blur": dict(title="Blur / hide a part", group="Video", ins=V, outs=V,
                     opts=[Opt("x", "From the left", default=0, lo=0, hi=100, unit="%"), Opt("y", "From the top", default=0, lo=0, hi=100, unit="%"),
                           Opt("w", "Width", default=100, lo=1, hi=100, unit="%"), Opt("h", "Height", default=100, lo=1, hi=100, unit="%"),
                           Opt("strength", "Strength", default=20, lo=1, hi=60)],
                     flt=lambda p, h: _blur(p)),
        "fliprotate": dict(title="Flip & rotate", group="Video", ins=V, outs=V,
                           opts=[Opt("turn", "Turn", "choice", "0", choices=lambda: [("0", "Not"), ("90", "90° right"), ("180", "180°"), ("270", "90° left")]),
                                 Opt("mirror", "Mirror", "toggle", "0"), Opt("upside", "Upside down", "toggle", "0")],
                           flt=lambda p, h: "{i0}" + ",".join(
                               [{"90": "transpose=1", "180": "hflip,vflip", "270": "transpose=2"}.get(p.get("turn"), "null")]
                               + (["hflip"] if on(p, "mirror") else []) + (["vflip"] if on(p, "upside") else [])) + "{o0}"),
        "grade": dict(title="Colour grading", group="Video", ins=V, outs=V,
                      opts=[Opt("light", "Light", default=0, lo=-50, hi=50), Opt("contrast", "Contrast", default=0, lo=-50, hi=50),
                            Opt("color", "Colour", default=0, lo=-100, hi=100), Opt("vignette", "Dark edges", "toggle", "0"),
                            Opt("grain", "Grain", default=0, lo=0, hi=40)],
                      flt=lambda p, h: "{i0}eq=" + f"brightness={num(p, 'light', 0, -50, 50) / 100:.3f}:contrast={1 + num(p, 'contrast', 0, -50, 50) / 100:.3f}:"
                      f"saturation={1 + num(p, 'color', 0, -100, 100) / 100:.3f}" + (",vignette" if on(p, "vignette") else "") +
                      (f",noise=alls={int(num(p, 'grain', 0, 0, 40))}:allf=t" if num(p, "grain", 0) > 0 else "") + "{o0}"),
        "mixer": dict(title="Colour mixer", group="Video", ins=V, outs=V,
                      opts=[Opt(k, label, default=100, lo=0, hi=200, unit="%") for k, label in (("r", "Red"), ("g", "Green"), ("b", "Blue"))],
                      flt=lambda p, h: f"{{i0}}colorchannelmixer=rr={num(p, 'r', 100, 0, 200) / 100:g}:gg={num(p, 'g', 100, 0, 200) / 100:g}:"
                                       f"bb={num(p, 'b', 100, 0, 200) / 100:g}{{o0}}"),
        "clock": dict(title="Clock", group="Video", ins=V, outs=V,
                      opts=[Opt("corner", "Where", "choice", "tr", choices=lambda: [("tr", "Top right"), ("tl", "Top left"),
                                                                                ("br", "Bottom right"), ("bl", "Bottom left")])],
                      flt=lambda p, h: "{i0}drawtext=text='%{localtime\\:%H\\\\\\:%M\\\\\\:%S}':fontsize=h/18:fontcolor=white:"
                      "box=1:boxcolor=black@0.5:boxborderw=h/120:" + _corner_xy(p.get("corner") or "tr", "tw", "th") + "{o0}"),
        "subtitles": dict(title="Live subtitles", group="Video", ins=[("Picture", "video"), ("Text", "text")], outs=V, opts=[],
                          flt=lambda p, h: "{i0}drawtext=textfile='" + esc(p.get("_textfile", "")) + "':reload=1:fontsize=h/16:"
                          "fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=h/90:x=(w-tw)/2:y=h-th-h/12{o0}"
                          if p.get("_textfile") else "{i0}null{o0}"),
        "vdelay": dict(title="Video delay", group="Video", ins=V, outs=V,
                       opts=[Opt("ms", "Delay", default=200, lo=0, hi=5000, unit="ms")],
                       flt=lambda p, h: f"{{i0}}setpts=PTS+{num(p, 'ms', 200, 0, 5000) / 1000:g}/TB{{o0}}"),
    }


def _reverb(room):
    s = room / 100
    taps = [int(29 + 80 * s), int(53 + 140 * s), int(83 + 230 * s), int(127 + 330 * s)]
    decays = [round(0.5 * s + 0.2, 2), round(0.4 * s + 0.15, 2), round(0.3 * s + 0.1, 2), round(0.25 * s + 0.05, 2)]
    return "{i0}aecho=0.8:0.85:" + "|".join(map(str, taps)) + ":" + "|".join(map(str, decays)) + "{o0}"


def _corner_xy(corner, w="w", h="h"):
    m = "H/30"
    return {"tl": f"x={m}:y={m}", "tr": f"x=W-{w}-{m}:y={m}", "bl": f"x={m}:y=H-{h}-{m}",
            "br": f"x=W-{w}-{m}:y=H-{h}-{m}"}.get(corner, f"x=W-{w}-{m}:y=H-{h}-{m}").replace("W", "w" if w == "tw" else "W").replace(
        "H", "h" if w == "tw" else "H")


def _pip(p):
    size = num(p, "size", 25, 5, 60) / 100
    return ("{i1}{i0}scale2ref=w=main_w*" + f"{size:.3f}" + ":h=ow/a[pips][pipa];[pipa][pips]overlay=" +
            _corner_xy(p.get("corner") or "br") + "{o0}")


def _multiview(p, have):
    ins = sorted(have)
    h = int(p.get("size") or 1080) if str(p.get("size") or "").isdigit() else 1080
    if len(ins) == 1:
        return f"{{i{ins[0]}}}scale={_wh(h, ':')}{{o0}}"
    if len(ins) == 2:
        cell = (h * 16 // 9 // 2, h // 2)
        layout = "0_0|w0_0"
        pad = f",pad={h * 16 // 9}:{h}:0:(oh-ih)/2"
    else:
        cell = (h * 16 // 9 // 2, h // 2)
        layout = "0_0|w0_0|0_h0|w0_h0"[: len("0_0|w0_0|0_h0|w0_h0") if len(ins) == 4 else len("0_0|w0_0|0_h0")]
        pad = f",pad={h * 16 // 9}:{h}:0:0"
    parts = [f"{{i{i}}}scale={cell[0]}:{cell[1]}:force_original_aspect_ratio=decrease,pad={cell[0]}:{cell[1]}:(ow-iw)/2:(oh-ih)/2,setsar=1[mv{i}]"
             for i in ins]
    return ";".join(parts) + ";" + "".join(f"[mv{i}]" for i in ins) + f"xstack=inputs={len(ins)}:layout={layout}:fill=black{pad}{{o0}}"


def _greenscreen(p, have):
    color = (p.get("color") or "#00ff00").lstrip("#")
    if len(color) != 6 or any(c not in "0123456789abcdefABCDEF" for c in color):
        color = "00ff00"
    key = f"chromakey=0x{color}:{num(p, 'similar', 15, 1, 60) / 100:.3f}:0.05"
    if 1 in have:
        return "{i0}" + key + "[gsf];{i1}[gsf]scale2ref[gsb][gsf2];[gsb][gsf2]overlay=format=auto{o0}"
    return "{i0}" + key + "[gsf];[gsf]split[gsa][gsb];[gsa]drawbox=c=black:t=fill[gsbg];[gsbg][gsb]overlay=format=auto{o0}"


def _overlay(p):
    if not p.get("path"):
        return "{i0}null{o0}"
    if (p.get("corner") or "full") == "full":
        return "{x0}{i0}scale2ref[ovp][ovb];[ovb][ovp]overlay=format=auto{o0}"
    return "{x0}{i0}scale2ref=w=main_w/4:h=ow/a[ovp][ovb];[ovb][ovp]overlay=" + _corner_xy(p.get("corner")) + ":format=auto{o0}"


def _blur(p):
    x, y = num(p, "x", 0, 0, 100) / 100, num(p, "y", 0, 0, 100) / 100
    w, h = num(p, "w", 100, 1, 100) / 100, num(p, "h", 100, 1, 100) / 100
    w, h = min(w, 1 - x) or 0.01, min(h, 1 - y) or 0.01
    s = int(num(p, "strength", 20, 1, 60))
    return ("{i0}split[bla][blb];[blb]crop=" + f"iw*{w:.4f}:ih*{h:.4f}:iw*{x:.4f}:ih*{y:.4f},boxblur={s}:2[blc];"
            f"[bla][blc]overlay=W*{x:.4f}:H*{y:.4f}" + "{o0}")


def _sinks():
    A = [("Sound", "audio")]
    V = [("Picture", "video")]
    return {
        "out": dict(title="Speakers / virtual mic", group="Outputs", ins=A,
                    opts=[Opt("device", "Play on", "choice", "", choices=lambda: speakers() + (
                        [("@mic", "Server Link microphone (other apps can pick it)")] if LINUX else []))],
                    sink=lambda p: {"to": "player", "args": ["-f", "s16le", "-ar", "48000", "-ac", "2"]} if WINDOWS else
                    {"to": "speakers", "args": ["-f", "audiotoolbox", "-"]} if MAC else
                    {"to": "virtual-mic" if p.get("device") == "@mic" else "pulse",
                                    "args": ["-f", "pulse", "-buffer_duration", "40"] +
                                    (["-device", "server_link_mic" if p.get("device") == "@mic" else p.get("device")]
                                     if p.get("device") else []) + ["Server Link"]}),
        "vcam": dict(title="Virtual camera", group="Outputs", ins=V, opts=[],
                     sink=lambda p: {"to": "vcam", "args": ["-f", "v4l2", "-pix_fmt", "yuv420p", loopback_camera() or "/dev/null"],
                                     "needs": loopback_camera()}),
        "preview": dict(title="Preview window", group="Outputs", ins=V,
                        opts=[*([] if MAC else [Opt("full", "Full screen", "toggle", "0")]), Opt("#title", "Window name", "text", "Server Link")],
                        # (on a Mac only a program's main part may open a window, which ffmpeg's video isn't)
                        sink=lambda p: {"to": "control"} if MAC else {"to": "window", "args": ["-pix_fmt", "yuv420p", "-f", "sdl2"] +
                                        (["-window_fullscreen", "1"] if on(p, "full") else []) + [p.get("#title") or "Server Link"]}),
        "control": dict(title="Control window", group="Outputs", ins=V, outs=[("Mouse & keyboard", "input")],
                        opts=[Opt("size", "Size", "choice", "1080", choices=lambda: SIZES[1:4]),
                              Opt("#title", "Window name", "text", "Server Link")],
                        sink=lambda p: {"to": "control"}),
        **({} if os.environ.get("SERVER_LINK_VM") else {
            "input-here": dict(title="Mouse & keyboard here", group="Outputs", ins=[("Mouse & keyboard", "input")], opts=[],
                               help="Lets what arrives move this computer's mouse and press its keys. "
                                    "On Wayland the desktop asks you once first.")}),
        "recorder": dict(title="Recorder", group="Outputs", ins=[("Picture", "video"), ("Sound", "audio")],
                         opts=[Opt("folder", "Folder", "folder", "")],
                         sink=lambda p: {"to": "file", "file": _record_path(p, "mkv"), "args": [
                             "-c:v", video_encoder()[0], *video_encoder()[1], "-c:a", "aac", "-b:a", "192k", _record_path(p, "mkv")]}),
        "save": dict(title="Save sound", group="Outputs", ins=A,
                     opts=[Opt("folder", "Folder", "folder", ""), Opt("format", "Kind", "choice", "flac",
                                                                     choices=lambda: [("flac", "FLAC (no loss)"), ("mp3", "MP3"), ("wav", "WAV")])],
                     sink=lambda p: {"to": "file", "args": [_record_path(p, p.get("format") if p.get("format") in ("flac", "mp3", "wav") else "flac")]}),
    }


def _record_path(p, ext):
    folder = os.path.expanduser(p.get("folder") or os.path.join("~", ("Movies" if MAC else "Videos") if ext == "mkv" else "Music", "Server Link"))
    os.makedirs(folder, exist_ok=True)
    key = "_file_" + ext
    if not p.get(key) or os.path.dirname(p[key]) != folder:
        p[key] = os.path.join(folder, time.strftime(f"%Y-%m-%d %H.%M.%S.{ext}"))
    return p[key]


def _other():
    return {
        "onoff": dict(title="On/off", group="Logic", outs=[("On/off", "onoff")], opts=[Opt("on", "On", "toggle", "1")]),
        "timer": dict(title="On/off timer", group="Logic", outs=[("On/off", "onoff")],
                      opts=[Opt("start", "On from", "text", "08:00"), Opt("end", "Off at", "text", "22:00")]),
        "note": dict(title="Note", group="Logic", opts=[Opt("Note", "Note", "text", "")]),
    }


def _vm():
    """The nodes of a virtual machine's own Server Link: its screen, sound and microphone."""
    if not os.environ.get("SERVER_LINK_VM"):
        return {}
    from .. import osdep
    return {
        "vm-screen": dict(title="This VM's screen", group="Inputs", outs=[("Picture", "video")],
                          opts=[Opt("fps", "Frames", "choice", "30", choices=lambda: RATES)],
                          src=lambda p: {"feed": osdep.command("--vm-screen", str(int(num(p, "fps", 30)))),
                                         "args": ["-f", "nut"]}),
        "vm-sound": dict(title="This VM's sound", group="Inputs", outs=[("Sound", "audio")], opts=[],
                         src=lambda p: {"args": ["-f", "pulse", "-i", os.environ.get("SERVER_LINK_VM_SINK", "") + ".monitor"]}),
        "vm-input": dict(title="This VM's mouse & keyboard", group="Outputs", ins=[("Mouse & keyboard", "input")], opts=[]),
        "vm-mic": dict(title="This VM's microphone", group="Outputs", ins=[("Sound", "audio")], opts=[],
                       sink=lambda p: {"to": "pulse", "args": ["-f", "pulse", "-device",
                                                               os.environ.get("SERVER_LINK_VM_SOURCE", ""), "VM microphone"]}),
    }


def _ai_models():
    try:
        from ..node import flow
        names = flow.ai_models()
    except Exception:  # noqa: BLE001 - Local AI not there
        names = []
    return [("", "Local AI's model")] + [(n, n) for n in names]


def _voices():
    try:
        from ..node import speech
        return speech.voices()
    except Exception:  # noqa: BLE001
        return [("", "Default")]


SENSE = [("low", "Low"), ("medium", "Medium"), ("high", "High")]


def _flow():
    """Nodes the background service runs itself (text, files, on/off), some fed by sound or video."""
    T, F = [("Text", "text")], [("Files", "files")]
    return {
        "ai": dict(title="AI", group="AI & text", ins=[("Question", "text"), ("Files", "files")], outs=[("Answer", "text")],
                   opts=[Opt("model", "Model", "choice", "", choices=_ai_models),
                         Opt("instructions", "Instructions (how it should answer)", "text", ""),
                         Opt("memory", "Remembers the conversation", "toggle", "1")]),
        "stt": dict(title="Speech to text", group="AI & text", ins=[("Sound", "audio")], outs=T,
                    opts=[Opt("language", "Language", "choice", "auto", choices=lambda: [
                        ("auto", "Any (it guesses)"), ("en", "English"), ("sk", "Slovak"), ("cs", "Czech"),
                        ("de", "German"), ("es", "Spanish"), ("fr", "French"), ("pl", "Polish")])],
                    sink=lambda p: {"to": "flow", "args": ["-ac", "1", "-ar", "16000", "-f", "s16le"]}),
        "tts": dict(title="Text to speech", group="AI & text", ins=T, outs=[("Speech", "audio")],
                    opts=[Opt("voice", "Voice", "choice", "", choices=_voices),
                          Opt("speed", "Speed", "number", "170", lo=80, hi=400, step=10, unit="words a minute")],
                    src=lambda p: {"flow": True, "args": ["-f", "s16le", "-ar", "22050", "-ac", "1"]}),
        "notify": dict(title="Notification", group="AI & text", ins=T,
                       opts=[Opt("#title", "Title", "text", "Server Link")]),
        "clipboard": dict(title="Clipboard", group="AI & text", ins=[("Put on the clipboard", "text")],
                          outs=[("What you copy", "text")], opts=[]),
        "textlog": dict(title="Text log", group="AI & text", ins=T,
                        opts=[Opt("folder", "Folder", "folder", ""), Opt("#name", "File name", "text", "Server Link log.txt")]),
        "textfilter": dict(title="Text filter", group="AI & text", ins=T, outs=T,
                           opts=[Opt("contains", "Only lines with one of these words (commas)", "text", ""),
                                 Opt("skip", "Drop lines with one of these words (commas)", "text", ""),
                                 Opt("template", "Template ({text} = the line)", "text", "{text}")]),
        "keyword": dict(title="Keyword trigger", group="AI & text", ins=T, outs=[("On/off", "onoff")],
                        opts=[Opt("on_words", "Words that switch it on (commas)", "text", "on"),
                              Opt("off_words", "Words that switch it off (commas)", "text", "off"),
                              Opt("seconds", "Switches off by itself after", "number", "0", lo=0, hi=86400, unit="s, 0 = never")]),
        "watchfolder": dict(title="Watch folder", group="Files", outs=F,
                            opts=[Opt("folder", "Folder", "folder", "")]),
        "mirror": dict(title="Mirror folder (RAID backup)", group="Files", ins=F, outs=F,
                       opts=[Opt("folder", "Folder kept the same everywhere", "folder", ""),
                             Opt("limit_gb", "Most space it may use here", "number", "0", lo=0, hi=1000000,
                                 unit="GB, 0 = no limit")]),
        "runcmd": dict(title="Run command", group="AI & text", ins=T, outs=[("Output", "text")],
                       opts=[Opt("command", "Command", "text", ""),
                             Opt("mode", "The text that arrives", "choice", "input", choices=lambda: [
                                 ("input", "goes to its input"), ("arg", "is added as its last word")])]),
        "snapshot": dict(title="Snapshot", group="Files", ins=[("Picture", "video")], outs=[("Pictures", "files")],
                         opts=[Opt("every", "Every", "number", "10", lo=1, hi=86400, unit="s"),
                               Opt("folder", "Also keep them in", "folder", "")],
                         sink=lambda p: {"to": "flow", "args": ["-r", f"1/{int(num(p, 'every', 10, 1, 86400))}",
                                                                "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe"]}),
        "motion": dict(title="Motion detector", group="Detect", ins=[("Picture", "video")], outs=[("On/off", "onoff")],
                       opts=[Opt("sense", "Sensitivity", "choice", "medium", choices=lambda: SENSE),
                             Opt("hold", "Stays on for", "number", "10", lo=1, hi=3600, unit="s")],
                       sink=lambda p: {"to": "flow", "pre": "fps=5,scale=64:36,format=gray",
                                       "args": ["-f", "rawvideo"]}),
        "messenger": dict(title="Messenger", group="AI & text", hidden=True,
                          ins=[("Messages in", "text"), ("Files in", "files")],
                          outs=[("Messages out", "text"), ("Files out", "files")],
                          opts=[Opt("ai", "Answer with AI (an AI contact)", "toggle", "0"),
                                Opt("model", "Model", "choice", "", choices=_ai_models),
                                Opt("instructions", "Instructions (how it should answer)", "text", "")]),
        "voice": dict(title="Voice detector", group="Detect", ins=[("Sound", "audio")], outs=[("On/off", "onoff")],
                      opts=[Opt("sense", "Sensitivity", "choice", "medium", choices=lambda: SENSE),
                            Opt("hold", "Stays on for", "number", "2", lo=0.5, hi=600, step=0.5, unit="s")],
                      sink=lambda p: {"to": "flow", "args": ["-ac", "1", "-ar", "16000", "-f", "s16le"]}),
    }


FLOW_ONOFF = {}  # node id -> True/False, set by the background service's text/files nodes

NODES = {}
for _make in (_sources, _filters, _sinks, _other, _vm, _flow):
    for _k, _v in _make().items():
        _v.setdefault("ins", [])
        _v.setdefault("outs", [])
        _v.setdefault("opts", [])
        NODES[_k] = _v
if not LINUX:
    for _k in ("app", "vcam"):  # (PipeWire app sound and v4l2loopback are Linux things)
        NODES.pop(_k, None)

GROUPS = ["AI & text", "Files", "Detect", "Inputs", "Outputs", "Volume & dynamics", "Voice cleanup", "Tone & pitch", "Effects", "Routing", "Video", "Logic"]


def onoff_value(node, now=None, nid=None):
    """What an on/off or timer node says right now."""
    p = node["props"]
    if node["type"] not in ("onoff", "timer"):
        return bool(FLOW_ONOFF.get(nid))
    if node["type"] == "onoff":
        return on(p, "on", True)
    if node["type"] == "timer":
        now = now or time.localtime()
        cur = now.tm_hour * 60 + now.tm_min

        def mins(t, d):
            try:
                h, m = str(t).split(":")
                return int(h) * 60 + int(m)
            except ValueError:
                return d
        a, b = mins(p.get("start"), 480), mins(p.get("end"), 1320)
        return a <= cur < b if a <= b else (cur >= a or cur < b)
    return True
