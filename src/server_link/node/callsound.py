# SPDX-License-Identifier: GPL-3.0-or-later
"""The sound of a call on this computer: microphone in, speakers out, as small pieces of plain sound
(48000 Hz, one channel, 16 bit). On Linux through PipeWire's echo cancelling, so a call on speakers
doesn't hear itself; on Windows and Mac through ffmpeg (headphones are better there)."""

import os
import shlex
import shutil
import subprocess
import threading
import time

from .. import osdep

RATE = 48000
PIECE = RATE // 50 * 2       # 20 ms
AHEAD = 0.25                 # seconds of sound that may wait to be played: later than that is dropped
RAW = ["-f", "s16le", "-ar", str(RATE), "-ac", "1"]
QUIET = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]


class Player:
    """A program that plays what's written to it, kept from falling behind."""

    def __init__(self, argv):
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0)
        self.until = 0.0  # (when everything given so far has been played)

    def feed(self, pcm):
        now = time.monotonic()
        if self.until - now > AHEAD:
            return
        self.until = max(self.until, now) + len(pcm) / 2 / RATE
        try:
            self.proc.stdin.write(pcm)
        except (OSError, ValueError):
            pass

    def close(self):
        _end(self.proc)


class Recorder:
    """A program whose output is given to on_sound(pcm) in pieces of 20 ms."""

    def __init__(self, argv, on_sound):
        self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.on_sound, self.heard = on_sound, 0
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            while block := self.proc.stdout.read(PIECE):
                self.heard += len(block)
                self.on_sound(block)
        except (OSError, ValueError):
            pass

    def close(self):
        _end(self.proc)


def _end(proc):
    try:
        if proc.stdin:
            proc.stdin.close()
    except OSError:
        pass
    proc.terminate()
    try:
        proc.wait(2)
    except subprocess.TimeoutExpired:
        proc.kill()


def _pa(tool, device=None):
    return [tool, "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=30", "--client-name=Server Link call"] + \
        ([f"--device={device}"] if device else [])


def recorder_argv(device=None):
    if os.environ.get("SERVER_LINK_CALL_MIC"):  # (tests: a made-up microphone)
        return shlex.split(os.environ["SERVER_LINK_CALL_MIC"])
    if osdep.LINUX and shutil.which("parec"):
        return _pa("parec", device)
    from ..media.catalog import _mic_args
    a = _mic_args({"device": device or ""})
    if "needs" in a and not a["needs"]:
        raise RuntimeError(a.get("missing") or "No microphone found on this computer.")
    return [*QUIET, *a["args"], *RAW, "-flush_packets", "1", "-"]


def player_argv(device=None):
    if os.environ.get("SERVER_LINK_CALL_SPEAKER"):
        return shlex.split(os.environ["SERVER_LINK_CALL_SPEAKER"])
    if osdep.LINUX and shutil.which("pacat"):
        return _pa("pacat", device) + ["--playback"]
    if osdep.LINUX:
        return [*QUIET[:-1], *RAW, "-i", "pipe:0", "-f", "pulse", "-buffer_duration", "40", "Server Link call"]
    if osdep.MAC:
        return [*QUIET[:-1], *RAW, "-i", "pipe:0", "-f", "audiotoolbox", "-"]
    return ["ffplay", "-hide_banner", "-loglevel", "error", "-nodisp", "-autoexit", "-fflags", "nobuffer", "-flags", "low_delay",
            "-probesize", "32", "-analyzeduration", "0", "-f", "s16le", "-ar", str(RATE), "-ch_layout", "mono", "-i", "pipe:0"]


class Echo:
    """PipeWire's echo cancelling between the usual microphone and speakers, while a call lasts."""

    def __init__(self, tag):
        self.module = self.sink = self.source = None
        if not osdep.LINUX or not shutil.which("pactl") or os.environ.get("SERVER_LINK_CALL_MIC"):
            return
        sink, source = f"server_link_out_{tag}", f"server_link_in_{tag}"
        try:
            r = subprocess.run(["pactl", "load-module", "module-echo-cancel", "aec_method=webrtc", f"sink_name={sink}",
                                f"source_name={source}"], capture_output=True, text=True, timeout=8)
            if r.returncode == 0 and r.stdout.strip():
                self.module, self.sink, self.source = r.stdout.strip(), sink, source
        except (OSError, subprocess.SubprocessError):
            pass

    def close(self):
        if self.module:
            subprocess.run(["pactl", "unload-module", self.module], capture_output=True, timeout=8)
            self.module = None


class Talk:
    """Someone talks and listens at this computer."""

    def __init__(self, tag, on_sound):
        self.echo = Echo(tag)
        self.player = self.recorder = None
        try:
            self.player = Player(player_argv(self.echo.sink))
            self.recorder = Recorder(recorder_argv(self.echo.source), on_sound)
        except Exception:
            self.close()
            raise

    def feed(self, pcm):
        self.player.feed(pcm)

    def close(self):
        for x in (self.recorder, self.player, self.echo):
            if x:
                x.close()


# ---------------------------------------------------------------------- ringing

RINGS = ("/usr/share/sounds/ocean/stereo/phone-incoming-call.oga", "/usr/share/sounds/freedesktop/stereo/phone-incoming-call.oga")


class Ring:
    """Rings at this computer (or, for the one who calls, plays the "it's ringing there" tone) until closed."""

    def __init__(self, tone=False):
        self.over, self.proc = threading.Event(), None
        threading.Thread(target=self._run, args=(tone,), daemon=True).start()

    def _run(self, tone):
        path = None if tone else next((p for p in RINGS if os.path.exists(p)), None)
        beep = "sine=frequency=425:sample_rate=48000:duration=1" if tone else \
            "sine=frequency=660:sample_rate=48000:duration=0.4,asplit[a][b];[b]asetrate=60000,aresample=48000[c];[a][c]concat=n=2:v=0:a=1"
        while not self.over.is_set():
            src = ["-i", path] if path else ["-f", "lavfi", "-i", beep]
            try:
                make = subprocess.Popen([*QUIET, *src, *(["-af", "volume=0.35"] if not path else []), *RAW, "-"],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self.proc = subprocess.Popen(player_argv(), stdin=make.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                make.stdout.close()
                while self.proc.poll() is None and not self.over.wait(0.1):
                    pass
                make.kill()
                make.wait()
            except (OSError, RuntimeError, subprocess.SubprocessError):
                return
            self.over.wait(3 if tone else 1)
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def close(self):
        self.over.set()
