#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A machine for agents, for real (run by CI, needs KVM and the internet): one computer chips in,
another one asks for a machine there with each of SYSTEMS, waits for its KDE desktop, runs commands,
types and clicks in a real window, moves files both ways, watches it live and takes over, and
switches it off and on again.   e2e_machines.py PICTURES SYSTEM"""

import json
import os
import socket
import sys
import threading
import time

os.environ["SERVER_LINK_MACHINE_DISK"] = "8"  # (GitHub's computers have little room)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402

from server_link.node import compute  # noqa: E402
from server_link.vm.rfb import Screen  # noqa: E402

shots, system = sys.argv[1], sys.argv[2]
os.makedirs(shots, exist_ok=True)
host, laptop = Machine("host"), Machine("laptop")
data = os.path.join(host.env["XDG_DATA_HOME"], "server-link", "agent-machines")


def until(check, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        if v := check():
            return v
        time.sleep(1)
    raise AssertionError(f"timed out: {what}")


try:
    for a, b in ((host, laptop), (laptop, host)):
        a.see(b)
        a.ready()
    code = laptop.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
    host.cli("join", code, "--host", f"127.0.0.1:{laptop.port}")
    print(host.cli("compute", "2").stdout, flush=True)
    link = os.path.join(laptop.home, ".config", "server-link", "compute.json")
    wait(lambda: os.path.exists(link), 60)
    c = compute.Client.__new__(compute.Client)
    with open(link) as f:
        link = json.load(f)
    c.host, c.token = link["host"], link["token"]
    until(lambda: c.call("GET", "/machines")["places"], 60, "the host to be known")

    def make():
        m = c.call("POST", "/machines", {"name": "Test machine", "system": system})
        on = f"/on/{m['place']}/compute/{m['id']}"
        return m, on, ready(on, 5400)

    def ready(on, timeout):
        t0, said = time.time(), ""
        while time.time() - t0 < timeout:
            m = c.call("GET", on)
            if m["note"] != said:
                said = m["note"]
                print(f"{time.time() - t0:5.0f} s  {m['state']}  {said}", flush=True)
            if m["state"] == "on":
                return time.time() - t0
            assert m["state"] == "making", m
            time.sleep(1)
        raise AssertionError("took too long")

    def picture(name):
        conn, r = c.request("GET", on + "/picture")
        png = r.read()
        conn.close()
        assert png[:4] == b"\x89PNG", png[:80]
        size = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
        with open(os.path.join(shots, f"{system}-{name}.png"), "wb") as f:
            f.write(png)
        return size

    def run(command, wait=40):
        return c.call("POST", on + "/run", {"command": command, "wait": wait})

    def use(**what):
        for _ in range(20):
            try:
                return c.call("POST", on + "/use", what)
            except compute.WorkerError as e:
                assert "person" in str(e), e
                time.sleep(1)

    m, on, took = make()
    print(f"made in {took:.0f} s", flush=True)
    time.sleep(15)
    assert picture("1-desktop") == (1280, 800)
    out = run("cat /etc/os-release; uname -r; whoami; nproc; sudo id -u; echo $WAYLAND_DISPLAY; curl -sI https://deb.debian.org | head -1")
    print(out)
    assert out["code"] == 0 and "\nai\n2\n0\nwayland-" in out["out"] and "HTTP" in out["out"], out
    # this computer and the rest of the home stay out of reach
    s = socket.create_server(("0.0.0.0", 0))
    port = s.getsockname()[1]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.connect(("1.1.1.1", 53))
        own = u.getsockname()[0]
    socket.create_connection((own, port), 5).close()  # (it does answer, only not to the machine)
    out = run(f"g=$(ip route | awk '/default/ {{print $3; exit}}'); for a in $g {own} 10.0.2.2 127.0.0.1; do "
              f"timeout 4 bash -c \"echo > /dev/tcp/$a/{port}\" 2>/dev/null && echo REACHED $a; done; echo done")
    assert out["out"].strip() == "done", out
    s.close()

    # a long command goes on by itself, and can be stopped
    j = run("echo begin; sleep 300; echo end", wait=1)
    assert j["running"] and "begin" in j["out"], j
    j = c.call("POST", on + "/job", {"job": j["job"], "stop": True})
    assert not j["running"], j

    # typing in a real window, with letters no English keyboard has, saved by a shortcut
    run("touch ~/work/note.txt; kate ~/work/note.txt", wait=3)  # (its window stays when the command ends)
    time.sleep(12)
    use(do="click", x=760, y=420)
    text = "Hello World 123 a-b_c (x) @home! é ü 😀"
    use(do="type", text=text)
    time.sleep(1)
    picture("2-typed")
    use(do="keys", keys=["ctrl", "s"])
    time.sleep(2)
    out = run("cat ~/work/note.txt")
    assert out["out"].strip() == text, out
    # the mouse lands where it's told: a right click opens a menu, the picture changes
    use(do="click", x=640, y=400, button="right")
    time.sleep(1)
    picture("3-menu")
    use(do="keys", keys=["esc"])

    # files both ways
    folder = os.path.join(laptop.home, "a project")
    os.makedirs(folder)
    with open(os.path.join(folder, "main.c"), "w") as f:
        f.write('#include <stdio.h>\nint main(){puts("built");}\n')
    c.put(m["place"], m["id"], [folder], "~/work")
    out = run("cd 'a project' && gcc main.c -o app && ./app")
    assert out["out"].strip() == "built", out
    back = c.get(m["place"], m["id"], "a project", os.path.join(laptop.home, "back"))
    assert sorted(os.listdir(back)) == ["app", "main.c"], back

    # a person watches, then takes over: the agent has to wait
    scr = Screen(sock=c.screen(m["place"], m["id"]), small=True)
    got = []

    def watch():
        while True:
            scr.update()
            got.append(sum(scr.frame()[2][:400000:97]))
    threading.Thread(target=watch, daemon=True).start()
    until(lambda: got and got[-1] > 0, 30, "the live picture")
    assert (scr.w, scr.h) == (1280, 800)
    scr.pointer(300, 300, 0)
    time.sleep(0.5)
    c.call("POST", on + "/use", {"do": "move", "x": 5, "y": 5})  # (watching isn't taking over)
    scr.pointer(300, 300, 1)
    scr.pointer(300, 300, 0)
    time.sleep(0.5)
    try:
        c.call("POST", on + "/use", {"do": "move", "x": 5, "y": 5})
        raise AssertionError("the agent didn't wait")
    except compute.WorkerError as e:
        assert "person" in str(e), e
    scr.close()

    # off and on again: what's in it stays. A second one is quick
    c.call("POST", on + "/off", {})
    until(lambda: c.call("GET", on)["state"] == "off", 90, "off")
    c.call("POST", on + "/on", {})
    print(f"on again in {ready(on, 400):.0f} s")
    assert run("cat ~/work/note.txt")["out"].strip() == text
    c.call("POST", on + "/delete", {})
    until(lambda: not c.call("GET", "/machines")["machines"], 90, "deleted")
    m, on, took = make()
    print(f"a second one in {took:.0f} s")
    assert took < 240
    c.call("POST", on + "/delete", {})
    until(lambda: not c.call("GET", "/machines")["machines"], 90, "deleted")
    print("all good")
finally:
    for path, _, names in os.walk(data):
        for n in names:
            if n == "console.log" or n.endswith(("start.log", "-setup.log")):
                print(f"--- {n}")
                with open(os.path.join(path, n), errors="replace") as f:
                    print(f.read()[-12000:])
    for p in (host, laptop):
        p.stop()
    os.system("sudo -n dmesg | grep -i 'apparmor.*denied' | tail -20")
    os.system(f"pkill -f {data}")
