#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Renders and compiling over several computers, for real: a laptop leads, two computers help.

  e2e_work.py machines   two PCs with virtual machines (needs KVM and the internet)
  e2e_work.py server     a PC with a virtual machine and a server that renders directly
  e2e_work.py boxes      two servers, compiling in the sandbox too (no KVM; not how it's used, but quick)

One picture in strips has to look the same as Blender's own, compositing and noise removal included. Then
an animation with physics nobody baked and a texture from another folder, as a film; a C++ project
compiled by both; and with "boxes" a computer that goes away in the middle.
BLENDER_DIR: an unpacked Blender to use instead of downloading one."""

import glob
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time

os.environ["SERVER_LINK_MACHINE_DISK"] = "6"  # (GitHub's computers have little room)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import SRC, TMP, Machine, wait  # noqa: E402

from server_link.node import compute  # noqa: E402
from server_link.vm import worker  # noqa: E402

mode = sys.argv[1]
SERIES = os.environ.get("BLENDER_SERIES", "5.0")
given = os.environ.get("BLENDER_DIR")
if given:   # a blender.org of our own
    version = subprocess.run([f"{given}/blender", "-b", "--version"], capture_output=True, text=True).stdout.split()[1]
    SERIES = version.rsplit(".", 1)[0]

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = f'<a href="Blender{SERIES}/"><a href="blender-{version}-linux-x64.tar.xz">'.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    os.environ["SERVER_LINK_BLENDER_URL"] = f"http://127.0.0.1:{site.server_address[1]}"
    worker.BLENDER = [os.environ["SERVER_LINK_BLENDER_URL"]]

BOXES = f"""
import sys
sys.path.insert(0, {SRC!r})
from server_link.node import compute, daemon
compute.BOXED = ("render", "build")
compute.apps = lambda: ["render", "build"]
compute.total_cores = lambda: 2
sys.exit(daemon.main())
"""


class Helper(Machine):
    def start(self):
        if mode != "boxes":
            return super().start()
        self.proc = subprocess.Popen([sys.executable, "-c", BOXES], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


SCENE = """
import bpy, os, sys
out, other = sys.argv[-2:]
s = bpy.context.scene
s.render.engine = 'CYCLES'
s.cycles.samples = 32 * MORE
s.cycles.use_denoising = True
s.render.resolution_x, s.render.resolution_y, s.render.resolution_percentage = 480, 271, 100
img = bpy.data.images.new('t', 64, 64)
img.generated_type = 'COLOR_GRID'
img.filepath_raw = other + '/grid.png'
img.file_format = 'PNG'
img.save()
m = bpy.data.materials.new('floor')
m.use_nodes = True
t = m.node_tree.nodes.new('ShaderNodeTexImage')
t.image = bpy.data.images.load(other + '/grid.png')
b = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
m.node_tree.links.new(t.outputs[0], b.inputs[0])
bpy.ops.mesh.primitive_plane_add(size=16, location=(0, 0, -1))
floor = bpy.context.object
floor.data.materials.append(m)
for i in range(3):
    bpy.ops.mesh.primitive_uv_sphere_add(location=(i * 2 - 3, 2, 0))
if hasattr(s, 'compositing_node_group'):
    tree = bpy.data.node_groups.new('C', 'CompositorNodeTree')
    tree.interface.new_socket('Image', in_out='OUTPUT', socket_type='NodeSocketColor')
    s.compositing_node_group, end = tree, tree.nodes.new('NodeGroupOutput')
else:
    s.use_nodes = True
    tree = s.node_tree
    tree.nodes.clear()
    end = tree.nodes.new('CompositorNodeComposite')
r, inv = tree.nodes.new('CompositorNodeRLayers'), tree.nodes.new('CompositorNodeInvert')
tree.links.new(r.outputs['Image'], inv.inputs['Color'])
tree.links.new(inv.outputs[0], end.inputs[0])
bpy.ops.wm.save_as_mainfile(filepath=out + '/picture.blend')
tree.links.new(r.outputs['Image'], end.inputs[0])
cube = bpy.data.objects['Cube']
cube.location.z = 4
for ob, kind in ((cube, 'ACTIVE'), (floor, 'PASSIVE')):
    bpy.context.view_layer.objects.active = ob
    bpy.ops.rigidbody.object_add(type=kind)
s.frame_start, s.frame_end = 1, 24
s.cycles.samples = 4 * MORE
s.render.resolution_percentage = 50
if hasattr(s.render.image_settings, 'media_type'):
    s.render.image_settings.media_type = 'VIDEO'
s.render.image_settings.file_format = 'FFMPEG'
bpy.ops.wm.save_as_mainfile(filepath=out + '/falling.blend', compress=True)
"""


def pixels(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    return raw.stdout


def difference(a, b):
    a, b = pixels(a), pixels(b)
    assert len(a) == len(b), (len(a), len(b))
    d = [abs(x - y) for x, y in zip(a, b)]
    return sum(d) / len(d), max(d)


laptop = Machine("laptop")
helpers = [Helper("bigpc", server=mode == "boxes"), Helper("otherpc", server=mode != "machines")]
everyone = [laptop, *helpers]
try:
    for m in everyone:
        m.see(*[o for o in everyone if o is not m])
        m.ready()
    code = laptop.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
    for h in helpers:
        h.cli("join", code, "--host", f"127.0.0.1:{laptop.port}")
        if given:
            to = os.path.join(h.env["XDG_DATA_HOME"], "server-link", "agent-machines", "programs", f"blender-{version}-linux-x64")
            os.makedirs(os.path.dirname(to))
            shutil.copytree(given, to, symlinks=True, copy_function=os.link)
        if os.path.exists(h.env["SERVER_LINK_SERVER_MARK"]):
            laptop.py(f"from server_link.node import compute; compute.set_for('{h.device}', True, 25)")
        else:
            print(h.cli("compute", "2").stdout, flush=True)
    link = os.path.join(laptop.home, ".config", "server-link", "compute.json")
    wait(lambda: os.path.exists(link), 60)
    c = compute.Client.__new__(compute.Client)
    with open(link) as f:
        link = json.load(f)
    c.host, c.token = link["host"], link["token"]
    wait(lambda: len(c.call("GET", "/work")["places"]) == 2, 90)
    print(c.call("GET", "/work")["places"], flush=True)

    if not given:
        given = worker.blender(worker.newest_blender(SERIES), lambda t: None)
    project, other = os.path.join(laptop.home, "My film"), os.path.join(laptop.home, "textures")
    os.makedirs(project)
    os.makedirs(other)
    with open(os.path.join(TMP, "scene.py"), "w") as f:
        f.write(SCENE.replace("MORE", {"boxes": "1", "machines": "10", "server": "40"}[mode]))  # (long enough for a machine to start)
    r = subprocess.run([f"{given}/blender", "-b", "--factory-startup", "-P", os.path.join(TMP, "scene.py"), "--", project, other],
                       capture_output=True, text=True)
    assert os.path.exists(f"{project}/falling.blend"), r.stdout + r.stderr

    def job(during=None, **what):
        t0, said = time.time(), ""
        j = c.call("POST", "/work", what)
        while j["state"] in ("waiting", "working"):
            j = next(x for x in c.call("GET", "/work")["jobs"] if x["id"] == j["id"])
            line = f"{j['state']} {j['progress']:.2f} {j['note']} " + str([(h["name"], h["note"], h["count"]) for h in j["helpers"]])
            if line != said:
                print(f"{time.time() - t0:5.0f} s  {line}", flush=True)
                said = line
            if during:
                during(j)
            assert time.time() - t0 < 2400, "took too long"
            time.sleep(0.5)
        print(f"{time.time() - t0:5.0f} s  {j['state']} {j['error']} {j['warnings']} {j['result']}\n", flush=True)
        if j["state"] != "done" and j["log"]:
            with open(j["log"]) as f:
                print(f.read()[-5000:])
        assert j["state"] == "done", j
        return j

    def shared(j, least=1):
        assert len(j["helpers"]) == 2 and all(h["count"] >= least for h in j["helpers"]), j["helpers"]

    def made():
        end = time.time() + 1500
        while any(m["state"] == "making" for m in c.call("GET", "/machines")["machines"]):
            assert time.time() < end
            time.sleep(2)
        print([(m["place_name"], m["state"], m["note"]) for m in c.call("GET", "/machines")["machines"]], flush=True)

    # the first jobs are done by whoever is ready; machines still being made or getting Blender go on for the next one
    for _ in range(4 if mode != "boxes" else 0):
        j = job(path=f"{project}/picture.blend", what="picture")
        if len(j["helpers"]) == 2 and all(h["count"] for h in j["helpers"]):
            break
        made()

    # one picture, in strips
    j = job(path=f"{project}/picture.blend", what="picture")
    shared(j)
    assert not j["warnings"], j
    subprocess.run([f"{given}/blender", "-b", f"{project}/picture.blend", "-o", f"{TMP}/own_####", "-F", "PNG", "-f", "1"], check=True,
                   capture_output=True)
    d = difference(j["result"], glob.glob(f"{TMP}/own_*.png")[0])
    print("difference from Blender's own:", d, flush=True)
    assert d[0] < 0.2, d

    # an animation
    j = job(path=f"{project}/falling.blend", what="animation")
    shared(j)
    frames = sorted(os.listdir(os.path.join(j["out"], "Frames")))
    assert len(frames) == 24 and j["result"].endswith("falling.mp4"), (frames, j)
    n = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", j["result"]],
                       capture_output=True, text=True).stdout.strip()
    assert n == "24", n
    # (the cube really fell, the same on both computers: its last frames are those of one run)
    subprocess.run([f"{given}/blender", "-b", f"{project}/falling.blend", "-P", "/dev/stdin"], check=True, capture_output=True, text=True, input=f"""
import bpy
s = bpy.context.scene
for f in range(1, 25):
    s.frame_set(f)
if hasattr(s.render.image_settings, 'media_type'):
    s.render.image_settings.media_type = 'IMAGE'
s.render.image_settings.file_format = 'PNG'
s.render.filepath = {TMP + '/last.png'!r}
bpy.ops.render.render(write_still=True)
""")
    d = difference(os.path.join(j["out"], "Frames", frames[-1]), f"{TMP}/last.png")
    print("last frame's difference:", d, flush=True)
    assert d[0] < 0.5, d

    # a C++ project, compiled by both
    code = os.path.join(laptop.home, "calc")
    os.makedirs(code)
    many = 30
    for i in range(many):
        with open(f"{code}/part{i}.cpp", "w") as f:
            f.write(f"#include <regex>\n#include <map>\n#include <string>\n#include <algorithm>\nint part{i}(const std::string &s) {{ std::map<std::string, int> m; "
                    f"std::regex r(\"[a-z]+{i}\"); m[s] = std::regex_match(s, r); return m[s] + {i}; }}\n")
    with open(f"{code}/main.cpp", "w") as f:
        f.write("#include <cstdio>\n#include <string>\n" + "".join(f"int part{i}(const std::string &);\n" for i in range(many)) +
                "int main() { int n = 0;" + "".join(f" n += part{i}(\"x\");" for i in range(many)) + " std::printf(\"%d\\n\", n); }\n")
    if mode == "boxes":   # (this computer's cmake may live where the sandbox doesn't see it)
        with open(f"{code}/Makefile", "w") as f:
            f.write("calc: $(patsubst %.cpp,%.o,$(wildcard *.cpp))\n\t$(CXX) -o $@ $^\n%.o: %.cpp\n\t$(CXX) -O2 -c -o $@ $<\n")
    else:
        with open(f"{code}/CMakeLists.txt", "w") as f:
            f.write("cmake_minimum_required(VERSION 3.10)\nproject(calc CXX)\nfile(GLOB S *.cpp)\nadd_executable(calc ${S})\n")
    if mode == "server":   # (the server rendered without a machine: its first one is made now)
        job(path=code)
        made()
    j = job(path=code)
    print(j["helpers"])
    assert any(h["count"] >= 5 for h in j["helpers"] if h["note"].startswith(("Compiling", "Done"))), j["helpers"]
    program = next(p for p in glob.glob(j["out"] + "/**/calc", recursive=True))
    assert int(subprocess.run([program], capture_output=True, text=True).stdout) == sum(range(many))

    # (nothing of it is left in the machines, which stay on: the next build would talk to it)
    wait(lambda: mode != "boxes" or subprocess.run(["pgrep", "-f", TMP + ".*[t]unnel.py"], capture_output=True).returncode, 15)
    shutil.rmtree(j["out"])
    j = job(path=code)
    assert j["progress"] == 1 and glob.glob(j["out"] + "/**/calc", recursive=True), j

    # code with a mistake: said at once, with the line
    with open(f"{code}/part3.cpp", "a") as f:
        f.write("int broken() { return nothing; }\n")
    try:
        for i in range(6, many):
            os.remove(f"{code}/part{i}.cpp")
        job(path=code)
        raise SystemExit("a broken build was fine?")
    except AssertionError as e:
        assert "nothing" in str(e) and "part3.cpp" in str(e), e

    if mode == "boxes":   # one of them goes away in the middle: the other does the rest
        gone = []

        def pull(j):
            if not gone and j["progress"] > 0.2 and all(h["count"] for h in j["helpers"]) and len(j["helpers"]) == 2:
                gone.append(1)
                helpers[1].proc.kill()
                print("--- pulled the plug on one", flush=True)
        j = job(pull, path=f"{project}/falling.blend", what="animation")
        assert gone and len(os.listdir(os.path.join(j["out"], "Frames"))) == 24, j
    print("all good")
finally:
    for m in everyone:
        m.stop()
        for path in glob.glob(os.path.join(m.env["XDG_DATA_HOME"], "server-link", "agent-machines", "*.log")):
            with open(path, errors="replace") as f:
                print(f"--- {m.name} {os.path.basename(path)}\n{f.read()[-6000:]}")
    os.system(f"pkill -f {TMP}")
    shutil.rmtree(TMP, ignore_errors=True)
