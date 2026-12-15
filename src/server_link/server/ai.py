# SPDX-License-Identifier: GPL-3.0-or-later
"""Sharing Local AI's models: the home server runs Local AI's own Ollama (installed with
Local AI from the MCOS Store), and paired computers use it through Server Link."""

import dataclasses
import os
import sys
import threading
import urllib.request

LIB = os.environ.get("SERVER_LINK_LOCAL_AI_LIB", "/usr/lib/mcos-local-ai")
BLOCK = os.path.join(os.environ.get("MCOS_BLOCK_DIR", "/var/lib/mcos-blocked"), "local-ai")

_lock = threading.Lock()
_state = {"ready": False, "message": "", "busy": False}


def _modules():
    if LIB not in sys.path and os.path.isdir(LIB):
        sys.path.insert(0, LIB)
    try:
        from mcos_local_ai import hardware, ollama
        return hardware, ollama
    except ImportError:
        return None, None


def installed():
    return not os.path.exists(BLOCK) and _modules()[1] is not None


def upstream():
    """Where Local AI's Ollama answers on this computer: (host, port)."""
    _, ollama = _modules()
    host = getattr(ollama, "HOST", "127.0.0.1:11435") if ollama else "127.0.0.1:11435"
    h, _, p = host.rpartition(":")
    return h or "127.0.0.1", int(p or 11435)


def specs():
    """What this computer has for AI (Local AI's own reading of it), as plain data."""
    hardware, _ = _modules()
    if not hardware:
        return None
    try:
        s = hardware.detect()
    except Exception:
        return None
    data = dataclasses.asdict(s)
    data["cpu_flags"] = sorted(data.get("cpu_flags") or [])
    return data


def status():
    if os.path.exists(BLOCK):
        return {"ready": False, "message": "Local AI can't be used on the server."}
    if not installed():
        return {"ready": False, "message": "Install Local AI on the server (MCOS Store) to share AI."}
    with _lock:
        return dict(_state)


def running():
    _, ollama = _modules()
    return bool(ollama and ollama.running())


def ensure(block=True):
    """Starts Local AI's Ollama (downloading it the first time). True when it answers."""
    hardware, ollama = _modules()
    if not ollama or os.path.exists(BLOCK):
        return False
    if ollama.running():
        with _lock:
            _state.update(ready=True, message="Ready", busy=False)
        return True
    with _lock:
        if _state["busy"]:
            busy = True
        else:
            busy = False
            _state.update(busy=True, message="Getting the AI ready…")
    if busy:
        if not block:
            return False
        for _ in range(1200):
            threading.Event().wait(0.5)
            with _lock:
                if not _state["busy"]:
                    return _state["ready"]
        return False

    def progress(text):
        with _lock:
            _state["message"] = text
    try:
        amd = False
        try:
            amd = any(g.vendor == "amd" for g in hardware.detect().gpus)
        except Exception:
            pass
        ollama.start(progress, amd=amd)
        ok = True
        msg = "Ready"
    except Exception as e:
        ok = False
        msg = f"The AI didn't start on the server: {e}"
    with _lock:
        _state.update(ready=ok, message=msg, busy=False)
    return ok


def prepare_in_background():
    if installed():
        threading.Thread(target=ensure, daemon=True).start()


def proxy_url(path):
    host, port = upstream()
    return f"http://{host}:{port}{path}"


def open_upstream(method, path, body, headers, timeout=900):
    req = urllib.request.Request(proxy_url(path), data=body, method=method, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)
