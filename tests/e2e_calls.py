#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Calls and My devices with the real app on a running Android (an emulator in CI), after e2e_allow.py:

    python3 tests/e2e_calls.py FOLDER_WITH_THE_APK FOLDER_FOR_PICTURES

A computer calls the phone while its screen is off and Do Not Disturb is on: it has to ring. Then the
phone becomes the computer's owner's device, its files open there, and a real (the emulator's) phone
call shows up on the computer and is declined from there."""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import urllib.parse  # noqa: E402

from e2e_allow import LINK, SHOTS, adb, network, see, shot, tap  # noqa: E402
from test_network import Machine, wait  # noqa: E402
from test_own import RATE, sound  # noqa: E402


def sh(*args):
    return adb("shell", *args, ok=False).decode(errors="replace")


def status(pc):
    return json.loads(pc.py("import json; from server_link.node import calls; print(json.dumps(calls.status()))"))


def alarm_volume():
    return re.search(r"volume is (\d+)", sh("cmd", "media_session", "volume", "--stream", "4", "--get")).group(1)


def ringing():
    """Is the app's ringtone playing, as an alarm?"""
    pid = sh("pidof", LINK).strip()
    return any("USAGE_ALARM" in x and "state:started" in x and pid in x for x in sh("dumpsys", "audio").splitlines())


def silence(mode):
    sh("cmd", "notification", "set_dnd", mode)
    time.sleep(1)
    print("Do Not Disturb:", mode, sh("settings", "get", "global", "zen_mode").strip(), flush=True)


def call_through(pc, name, api):
    # the screen is off and Do Not Disturb is on, the alarm volume low
    sh("cmd", "media_session", "volume", "--stream", "4", "--set", "1")
    for n, mode in enumerate(["priority"] + (["none"] if api < 35 else [])):
        silence(mode)
        sh("input", "keyevent", "KEYCODE_SLEEP")
        time.sleep(2)
        before, zen = alarm_volume(), sh("settings", "get", "global", "zen_mode")
        pc.cli("call", name)
        wait(lambda: status(pc)["state"] == "ringing", 40)
        wait(ringing)
        # (newer Androids don't let this test turn it down first: loud is what counts. 7 is the loudest)
        assert int(alarm_volume()) >= 4, f"it isn't loud enough to hear: {before} before, {alarm_volume()} now"
        see("Answer")
        shot(f"calls-1-rings-{mode}")
        if n == 0:
            tap("Answer")
        else:
            pc.cli("hangup")
            wait(lambda: not ringing())
            assert sh("settings", "get", "global", "zen_mode") == zen, "Do Not Disturb isn't as it was"
            continue
        wait(lambda: status(pc)["state"] == "active")
        wait(lambda: not ringing())
        assert alarm_volume() == before, "the volume isn't as it was"
        see("Mute")
        heard = os.path.join(pc.home, "heard-x")
        size = os.path.getsize(heard)
        time.sleep(5)
        got = (os.path.getsize(heard) - size) / 2 / RATE
        assert 3 < got < 8, f"{got} seconds of the phone's microphone in 5"
        assert "USAGE_VOICE_COMMUNICATION" in sh("dumpsys", "audio")
        shot("calls-2-talking")
        tap("Hang up")
        wait(lambda: status(pc)["state"] == "ended")
        time.sleep(3)
    silence("off")
    sh("input", "keyevent", "KEYCODE_WAKEUP")
    sh("wm", "dismiss-keyguard")


def main():
    os.makedirs(SHOTS, exist_ok=True)
    api = int(sh("getprop", "ro.build.version.sdk"))
    pc = Machine("callpc", env=sound("x", 600))
    try:
        pc.ready()
        sh("pm", "clear", LINK)
        for p in ("POST_NOTIFICATIONS", "RECORD_AUDIO", "READ_PHONE_STATE", "READ_CALL_LOG", "READ_CONTACTS", "ANSWER_PHONE_CALLS"):
            sh("pm", "grant", LINK, "android.permission." + p)
        sh("cmd", "notification", "allow_dnd", LINK)
        sh("appops", "set", LINK, "MANAGE_EXTERNAL_STORAGE", "allow")
        code = pc.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        link = "serverlink://join?" + urllib.parse.urlencode({"c": code, "n": "Home", "a": "10.0.2.2", "p": pc.port})
        network(pc)
        sh(f"am start -W -a android.intent.action.VIEW -d '{link}' {LINK}")
        see("Messenger")
        # (the emulator's own address isn't reachable from here: the computer goes through adb's)
        adb("forward", "tcp:47999", "tcp:47820")
        members = pc.state("state.network()['plan']['members']")
        phone = next(d for d, m in members.items() if m["kind"] == "phone")
        path = os.path.join(pc.env["XDG_STATE_HOME"], "server-link", "found.json")

        def reach():
            with open(path, "w") as f:
                json.dump({phone: {"addresses": ["127.0.0.1"], "port": 47999, "seen": time.time() + 3600}}, f)
        reach()
        name = members[phone]["name"]
        call_through(pc, name, api)
        print("The phone rings and talks", flush=True)

        reach()
        asked = json.loads(pc.py(f"import json; from server_link.node import own; print(json.dumps(own.ask({phone!r}, 'Alex')))"))
        pc.py(f"from server_link.node import own; own.confirm({asked!r})")
        sh("am", "start", "-W", "-n", f"{LINK}/.MainActivity", "--es", "tab", "Devices")
        see(asked["number"])
        shot("calls-3-my-devices")
        tap("Yes, it's mine")
        wait(lambda: "My devices:" in pc.cli("own").stdout, 40)
        sh("echo sand > /sdcard/DCIM/beach.txt")
        reach()  # (the phone was in touch since, and that put its real address back)
        got = pc.py(f"from server_link.node import ownfiles; print(ownfiles.Device({phone!r}).listing('Phone storage/DCIM'))")
        assert "beach.txt" in got, got
        time.sleep(2)
        shot("calls-4-allowed")
        print("The computer sees the phone's files", flush=True)

        adb("emu", "gsm", "call", "5551234")
        wait(lambda: status(pc).get("kind") == "line" and status(pc)["state"] == "ringing" and "5551234" in status(pc)["number"], 40)
        shot("calls-5-real-call")
        reach()
        pc.cli("hangup")
        wait(lambda: "mCallState=0" in sh("dumpsys", "telephony.registry"), 30)
        print("The phone's own call rings on the computer and is declined there", flush=True)
        crash = adb("logcat", "-b", "crash", "-d").decode(errors="replace")
        assert LINK not in crash, crash
    except BaseException:
        shot("calls-failed")
        with open(os.path.join(SHOTS, "calls-log.txt"), "wb") as f:
            f.write(adb("logcat", "-d", ok=False)[-400000:])
            f.write(adb("shell", "dumpsys", "audio", ok=False)[:200000])
        raise
    finally:
        pc.stop()


if __name__ == "__main__":
    main()
