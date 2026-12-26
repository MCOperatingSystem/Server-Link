# SPDX-License-Identifier: GPL-3.0-or-later
"""Speech for the Text to speech and Speech to text nodes, all on this computer.

Text to speech: espeak-ng (installed with Server Link); on Windows and Mac, their own voices.
Speech to text: Whisper. Uses whisper.cpp's whisper-cli when it's installed; otherwise
Server Link sets up faster-whisper once, by itself, in its own folder (about 300 MB with
the model), the first time the node is used. On Windows and Mac whisper.cpp comes with Server Link
and the model (about 150 MB) is downloaded the first time."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import wave

from .. import paths

TTS_RATE = 22050
STT_RATE = 16000


class SpeechError(Exception):
    """Shown on the node as it is."""


# ---------------------------------------------------------------------- text to speech

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"

_SAPI_VOICES = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)" \
               ".GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }"
_SAPI_SAY = """Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ($env:SL_VOICE) { $s.SelectVoice($env:SL_VOICE) }
$s.Rate = [int]$env:SL_RATE
$s.SetOutputToWaveFile($env:SL_OUT)
$s.Speak($env:SL_TEXT)
$s.Dispose()"""


def _ps(script, env=None, timeout=60):
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          env=dict(os.environ, **(env or {})), capture_output=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def voices():
    out = [("", "Default")]
    if WINDOWS:
        try:
            return out + [(v, v) for v in _ps(_SAPI_VOICES, timeout=20).stdout.splitlines() if v.strip()]
        except (OSError, subprocess.SubprocessError):
            return out
    if MAC:
        try:
            said = subprocess.run(["say", "-v", "?"], capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return out
        # ("Daniel (English (UK))  en_GB    # Hello! My name is Daniel.")
        found = (re.match(r"(.+?)\s+([a-z]{2,3}_\w+)\s+#", line) for line in said.splitlines())
        return out + [(m[1], f"{m[1]} ({m[2]})") for m in found if m]
    if not shutil.which("espeak-ng"):
        return out
    try:
        r = subprocess.run(["espeak-ng", "--voices"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return out
    seen = set()
    for line in r.stdout.splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 4 and cols[1] not in seen and "/" not in cols[1]:
            seen.add(cols[1])
            out.append((cols[1], f"{cols[3].replace('_', ' ')} ({cols[1]})"))
    return out


def synthesize(text, voice="", speed=170):
    """Mono 16-bit PCM at TTS_RATE."""
    if WINDOWS:
        return _sapi(text, voice, speed)
    if MAC:
        return _say(text, voice, speed)
    if not shutil.which("espeak-ng"):
        raise SpeechError("Text to speech needs espeak-ng (install the espeak-ng package).")
    argv = ["espeak-ng", "--stdout", "-s", str(int(speed))]
    if voice:
        argv += ["-v", voice]
    r = subprocess.run(argv + ["--", text[:5000]], capture_output=True, timeout=120)
    if r.returncode != 0 or not r.stdout:
        raise SpeechError("espeak-ng couldn't say that: " + r.stderr.decode(errors="replace").strip()[:200])
    with tempfile.SpooledTemporaryFile() as f:
        f.write(r.stdout)
        f.seek(0)
        return _pcm(f)


def _pcm(f):
    with wave.open(f, "rb") as w:
        pcm, rate, ch = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels()
    if ch == 2:
        pcm = b"".join(pcm[i:i + 2] for i in range(0, len(pcm), 4))
    if rate != TTS_RATE:
        pcm = _resample(pcm, rate, TTS_RATE)
    return pcm


def _sapi(text, voice, speed):
    """(Windows) one of Windows' own voices."""
    fd, path = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        rate = max(-10, min(10, round((float(speed) - 170) / 20)))
        r = _ps(_SAPI_SAY, {"SL_VOICE": voice or "", "SL_RATE": str(rate), "SL_OUT": path, "SL_TEXT": text[:5000]},
                timeout=120)
        if r.returncode != 0 or not os.path.getsize(path):
            raise SpeechError("Windows couldn't say that: " + (r.stderr.strip()[-200:] or "no sound came out"))
        with open(path, "rb") as f:
            return _pcm(f)
    except (OSError, subprocess.SubprocessError) as e:
        raise SpeechError(f"Windows couldn't say that: {e}") from None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _say(text, voice, speed):
    """(Mac) one of the Mac's own voices."""
    fd, path = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        argv = ["say", "-o", path, "--file-format=WAVE", f"--data-format=LEI16@{TTS_RATE}", "-r", str(int(speed)),
                *(["-v", voice] if voice else [])]
        r = subprocess.run(argv, input=text[:5000].encode(), capture_output=True, timeout=120)
        if r.returncode != 0 or not os.path.getsize(path):
            raise SpeechError("The Mac couldn't say that: " + (r.stderr.decode(errors="replace").strip()[-200:]
                                                               or "no sound came out"))
        with open(path, "rb") as f:
            return _pcm(f)
    except (OSError, subprocess.SubprocessError) as e:
        raise SpeechError(f"The Mac couldn't say that: {e}") from None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _resample(pcm, src, dst):
    import array
    a = array.array("h", pcm)
    n = int(len(a) * dst / src)
    return array.array("h", (a[min(len(a) - 1, int(i * src / dst))] for i in range(n))).tobytes()


# ---------------------------------------------------------------------- speech to text

def _home():
    return os.path.join(paths.data(), "speech")


WORKER = r'''
import json, sys
from faster_whisper import WhisperModel
model = WhisperModel(sys.argv[1], device="auto", compute_type="int8", download_root=sys.argv[2])
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    job = json.loads(line)
    segs, _ = model.transcribe(job["wav"], language=job.get("lang") or None, vad_filter=True)
    print(json.dumps({"text": " ".join(s.text.strip() for s in segs).strip()}), flush=True)
'''


class Transcriber:
    """One per node; the Whisper behind it is shared by every node of this service."""

    lock = threading.Lock()
    worker = None
    status = ""

    def __init__(self, language="auto"):
        self.language = "" if language in ("", "auto") else language

    def __call__(self, pcm):
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            path = f.name
        try:
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(STT_RATE)
                w.writeframes(pcm)
            cli = shutil.which("whisper-cli") or shutil.which("whisper-cpp")
            if cli and (WINDOWS or MAC) and not _cpp_model():
                _download_model()
            if cli and _cpp_model():
                return self._cpp(cli, path)
            return self._faster(path)
        finally:
            os.remove(path)

    def _cpp(self, cli, path):
        argv = [cli, "-m", _cpp_model(), "-f", path, "-nt", "-np", "-l", self.language or "auto"]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise SpeechError("whisper.cpp couldn't listen: " + r.stderr.strip()[-200:])
        return " ".join(r.stdout.split())

    def _faster(self, path):
        with Transcriber.lock:
            w = Transcriber.worker
            if w is None or w.poll() is not None:
                w = Transcriber.worker = _start_worker()
            w.stdin.write(json.dumps({"wav": path, "lang": self.language}) + "\n")
            w.stdin.flush()
            line = w.stdout.readline()
        if not line:
            Transcriber.worker = None
            raise SpeechError("Speech to text stopped. It starts again with the next words.")
        return json.loads(line).get("text", "")


MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin"


def _download_model():
    """(Windows and Mac) whisper.cpp's model, once (about 150 MB)."""
    import urllib.request
    with Transcriber.lock:
        if _cpp_model():
            return
        os.makedirs(_home(), exist_ok=True)
        part = os.path.join(_home(), "ggml-base.bin.part")
        Transcriber.status = "Getting speech to text ready (one time, about 150 MB)…"
        try:
            with urllib.request.urlopen(MODEL_URL, timeout=60) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            os.replace(part, os.path.join(_home(), "ggml-base.bin"))
        except OSError as e:
            raise SpeechError(f"Couldn't download speech to text (is the internet on?): {e}") from None
        finally:
            Transcriber.status = ""


def _cpp_model():
    for p in (os.path.join(_home(), "ggml-base.bin"), "/usr/share/whisper.cpp/ggml-base.bin"):
        if os.path.exists(p):
            return p
    return None


def _start_worker():
    if WINDOWS or getattr(sys, "frozen", False):
        raise SpeechError("Speech to text is missing from this Server Link: install it again.")
    home = _home()
    venv = os.path.join(home, "venv")
    py = os.path.join(venv, "bin", "python")
    os.makedirs(home, exist_ok=True)
    if not os.path.exists(os.path.join(home, "ready")):
        Transcriber.status = "Getting speech to text ready (one time, about 300 MB)…"
        r = subprocess.run([sys.executable, "-m", "venv", venv], capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise SpeechError("Couldn't set up speech to text: " + (r.stderr.strip()[-200:] or "python venv failed"))
        r = subprocess.run([py, "-m", "pip", "install", "--quiet", "faster-whisper"], capture_output=True,
                           text=True, timeout=1800)
        if r.returncode != 0:
            raise SpeechError("Couldn't download speech to text (is the internet on?): " + r.stderr.strip()[-200:])
        open(os.path.join(home, "ready"), "w").close()
    with open(os.path.join(home, "worker.py"), "w") as f:
        f.write(WORKER)
    Transcriber.status = "Loading speech to text…"
    w = subprocess.Popen([py, os.path.join(home, "worker.py"), os.environ.get("SERVER_LINK_WHISPER", "base"),
                          os.path.join(home, "models")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=open(os.path.join(home, "worker.log"), "w"), text=True)
    if not w.stdout.readline():
        raise SpeechError("Speech to text didn't start. See " + os.path.join(home, "worker.log"))
    Transcriber.status = ""
    return w
