#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Allow flow with the real apps on a running Android (an emulator in CI):

    python3 tests/e2e_allow.py FOLDER_WITH_BOTH_APKS FOLDER_FOR_PICTURES

A computer on this machine makes a network and is its connected AI (with a pretend AI runner).
Server Link joins it with the join link, MCOS asks to use the AI, the person presses Allow, and a
chat message gets its answer; then again after Android stopped Server Link."""

import glob
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine  # noqa: E402

APKS, SHOTS = (os.path.abspath(p) for p in sys.argv[1:3])
LINK, MCOS = "org.mcos.serverlink", "org.mcos.localai"


class Runner(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def answer(self, d):
        body = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def parse_request(self):
        """Like the real Ollama: a call for a name it doesn't know gets an empty 403."""
        if not super().parse_request():
            return False
        if self.headers.get("Host", "").rsplit(":", 1)[0] in ("localhost", "127.0.0.1"):
            return True
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def do_GET(self):
        self.answer({"version": "9.9.9"} if self.path == "/api/version" else
                    {"models": [{"name": "hf.co/unsloth/gemma-4-E4B-it-GGUF:Q4_K_M"}]})

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/show":
            return self.answer({"capabilities": ["completion"]})
        said = d["messages"][-1]["content"].split("\n")[0]
        self.send_response(200)
        self.send_header("Connection", "close")
        self.end_headers()
        for word in ("The", " big", " PC", " heard", " " + said):
            self.wfile.write(json.dumps({"message": {"content": word}, "done": False}).encode() + b"\n")
            self.wfile.flush()
        self.wfile.write(json.dumps({"done": True, "done_reason": "stop"}).encode() + b"\n")
        self.close_connection = True


def adb(*args, ok=True, **kw):
    r = subprocess.run(["adb", *args], capture_output=True, timeout=180, **kw)
    if ok and r.returncode:
        raise AssertionError(f"adb {args}: {r.stderr.decode()} {r.stdout.decode()}")
    return r.stdout


def shot(name):
    with open(os.path.join(SHOTS, name + ".png"), "wb") as f:
        f.write(adb("exec-out", "screencap", "-p"))


def screen():
    """[(words, (x, y))] of what's on the screen now."""
    adb("shell", "uiautomator", "dump", "/sdcard/ui.xml", ok=False)
    raw = adb("exec-out", "cat", "/sdcard/ui.xml", ok=False)
    adb("shell", "rm", "-f", "/sdcard/ui.xml", ok=False)
    try:
        nodes = ET.fromstring(raw).iter("node")
    except ET.ParseError:
        return []
    out = []
    for n in nodes:
        x1, y1, x2, y2 = map(int, re.findall(r"-?\d+", n.get("bounds")))
        for words in (n.get("text"), n.get("content-desc")):
            if words:
                out.append((words, ((x1 + x2) // 2, (y1 + y2) // 2)))
    return out


def see(*words, timeout=90):
    """Waits for a text that is (or, with a * at its end, begins with) one of these; returns where it is."""
    end = time.time() + timeout
    seen = []
    while time.time() < end:
        seen = screen()
        for w in words:
            for text, at in seen:
                a, b = text.lower(), w.lower()
                if a == b or (b.endswith("*") and a.startswith(b[:-1])):
                    return at
        # (Android's own home screen can hang on a slow emulator, and its question covers the app: wait
        # for it. One of our apps hanging still fails the test: its name isn't in this list)
        stuck = [t for t, _ in seen if t in ("Pixel Launcher isn't responding", "System UI isn't responding")]
        wait_at = [at for t, at in seen if t == "Wait"]
        if stuck and wait_at:
            print(stuck[0], "- waiting for it", flush=True)
            adb("shell", "input", "tap", *map(str, wait_at[0]))
        crash = adb("logcat", "-b", "crash", "-d").decode(errors="replace")
        if LINK in crash or MCOS in crash:
            raise AssertionError("An app crashed:\n" + crash)
        time.sleep(1)
    raise AssertionError(f"Never saw {words}. On the screen: {[t for t, _ in seen]}")


def tap(*words, **kw):
    x, y = see(*words, **kw)
    adb("shell", "input", "tap", str(x), str(y))


def network(pc):
    """Wait until the phone reaches this PC: right after it started, its network isn't always up."""
    end = time.time() + 90
    while time.time() < end:
        if b"reached" in adb("shell", f"nc -z -w 3 10.0.2.2 {pc.port} && echo reached", ok=False):
            return
        time.sleep(2)
    print("The phone didn't reach this PC in 90 seconds", file=sys.stderr)


def ask(text):
    tap("Ask MCOS*")
    for _ in range(5):
        adb("shell", "input", "text", text)
        time.sleep(1)
        if any(words == text for words, _ in screen()):
            break
        # (on a busy emulator the letters can arrive in another order: "gaain")
        adb("shell", "input", "keyevent", "KEYCODE_MOVE_END")
        adb("shell", "input", "keyevent", *["KEYCODE_DEL"] * (len(text) + 2))
    else:
        raise AssertionError(f"Couldn't type {text!r}. On the screen: {[t for t, _ in screen()]}")
    tap("Send")
    see(f"The big PC heard {text}*")


def no_hangs():
    """None of our apps hung (their windows about that are switched off: see flow())."""
    log = adb("logcat", "-b", "all", "-d", "-s", "ActivityManager").decode(errors="replace")
    hung = [x for x in log.splitlines() if "ANR in " + LINK in x or "ANR in " + MCOS in x]
    assert not hung, hung


def flow(pc):
    # (a slow emulator's home screen can hang for good, and its window about that comes back every few
    # seconds and takes the taps meant for the app: no such windows, no_hangs() looks for ours instead)
    adb("shell", "settings", "put", "global", "hide_error_dialogs", "1")
    for apk in sorted(glob.glob(os.path.join(APKS, "*.apk"))):
        adb("install", "-r", apk)
    adb("shell", "pm", "grant", LINK, "android.permission.POST_NOTIFICATIONS", ok=False)  # (Android 13 and newer)
    adb("logcat", "-b", "all", "-c", ok=False)

    code = pc.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
    pc.py("from server_link.node import ai; ai.set_here(True)")
    link = "serverlink://join?" + urllib.parse.urlencode({"c": code, "n": "Home", "a": "10.0.2.2", "p": pc.port})
    network(pc)
    adb("shell", f"am start -W -a android.intent.action.VIEW -d '{link}' {LINK}")
    see("Messenger")
    shot("1-joined")

    adb("shell", "am", "start", "-W", "-n", f"{MCOS}/.MainActivity")
    see("Allow")
    shot("2-mcos-asks")
    tap("Allow")
    see("Let MCOS*")
    shot("3-question")
    tap("No")
    see("Use the AI on*")  # (the question has an "Allow" too: only MCOS's own is meant, once the question is gone)
    tap("Allow")
    see("Let MCOS*")
    tap("Allow")
    see("Ask MCOS*")
    shot("4-allowed")
    ask("hello")
    shot("5-chat")

    # Android (or a phone maker's battery saver) stopped both: it's still allowed and still works
    adb("shell", "am", "force-stop", MCOS)
    adb("shell", "am", "force-stop", LINK)
    adb("shell", "am", "start", "-W", "-n", f"{MCOS}/.MainActivity")
    see("Ask MCOS*")
    ask("again")
    shot("6-after-restart")


def main():
    os.makedirs(SHOTS, exist_ok=True)
    runner = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Runner)
    threading.Thread(target=runner.serve_forever, daemon=True).start()
    os.environ["SERVER_LINK_AI_RUNNER"] = f"127.0.0.1:{runner.server_port}"
    pc = Machine("bigpc")
    try:
        pc.ready()
        flow(pc)
        no_hangs()
        print("Allow and chat work")
    except BaseException:
        shot("failed")
        with open(os.path.join(SHOTS, "log.txt"), "wb") as f:
            f.write(adb("logcat", "-d", ok=False)[-400000:])
        raise
    finally:
        pc.stop()


if __name__ == "__main__":
    main()
