#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Builds small projects of every kind, for every system, on two computers that chip in: for real, with
the tools from the internet.

  e2e_kinds.py machines [NAME…]     in virtual machines (needs KVM)
  e2e_kinds.py containers [NAME…]   in Docker containers with the same Debian instead (not how it's used, but quick)

A NAME is one of SAMPLES (or its start), "several", "again", "versions" or "wrong"; without one, all of them.
MOD: a folder with a real mod for many versions of Minecraft, for "versions" (otherwise a small one like it)."""

import fnmatch
import json
import os
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import SRC, Machine, wait  # noqa: E402

from server_link.node import compute  # noqa: E402
from server_link.vm import worker  # noqa: E402

mode, wanted = sys.argv[1], sys.argv[2:]
IMAGE = "server-link-work"

CONTAINERS = f"""
import os, subprocess, sys, zlib
sys.path.insert(0, {SRC!r})
from server_link.node import compute, daemon
from server_link.vm import worker

class Container(worker.Vm):
    def name(self):
        return "slk-" + os.path.basename(self.base)
    def running(self):
        r = subprocess.run(["docker", "inspect", "-f", "{{{{.State.Running}}}}", self.name()], capture_output=True, text=True)
        return r.stdout.strip() == "true"
    def pid(self):
        return 1 if self.running() else None
    def start(self, cores, ram_gb, seed=None):
        os.makedirs(self.base, exist_ok=True)
        subprocess.run(["docker", "rm", "-fv", self.name()], capture_output=True)
        subprocess.run(["docker", "run", "-d", "--privileged", "--name", self.name(), "--init", "-v", "/var/lib/containers", *os.environ.get("KINDS_DOCKER", "").split(), {IMAGE!r}, "sleep", "infinity"],
                       check=True, capture_output=True)
    def wait_ssh(self, timeout=300, check="true"):
        pass
    def ssh_argv(self, command):
        return ["docker", "exec", "-i", "-u", "ai", self.name(), "bash", "-c", command]
    def kill(self):
        subprocess.run(["docker", "rm", "-fv", self.name()], capture_output=True)
    stop = kill

worker.Vm = Container
worker.missing = lambda: None
worker.ready_system = lambda *a, **k: None
worker.new_disk = lambda system, vm: open(vm.p("disk.qcow2"), "w").close()
worker.limit = lambda cores: None
compute.total_cores = lambda: 8
compute.memory = lambda: (32, 24)
compute.disk_free = lambda: 100
sys.exit(daemon.main())
"""


class Helper(Machine):
    def start(self):
        if mode != "containers":
            return super().start()
        with open(os.path.join(self.home, "daemon.log"), "ab") as log:
            self.proc = subprocess.Popen([sys.executable, "-c", CONTAINERS], env=self.env, stdout=log, stderr=log)


HELLO_C = '#include <stdio.h>\nint main(void) { printf("hello\\n"); return 0; }\n'
HELLO_CPP = '#include <iostream>\nint main() { std::cout << "hello" << std::endl; }\n'
HELLO_JAVA = 'public class Hello { public static void main(String[] a) { System.out.println("hello"); } }\n'
MANIFEST = '''<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application android:label="Hello">
<activity android:name=".Main" android:exported="true"><intent-filter><action android:name="android.intent.action.MAIN"/>
<category android:name="android.intent.category.LAUNCHER"/></intent-filter></activity></application></manifest>'''
CMAKE = {"CMakeLists.txt": "cmake_minimum_required(VERSION 3.10)\nproject(hello CXX)\nadd_executable(hello main.cpp)\n", "main.cpp": HELLO_CPP}
MESON = {"meson.build": "project('hello', 'c')\nexecutable('hello', 'main.c')\n", "main.c": HELLO_C}
RUST = {"Cargo.toml": '[package]\nname = "hello"\nversion = "1.0.0"\nedition = "2021"\n', "src/main.rs": 'fn main() { println!("hello"); }\n'}
GO = {"go.mod": "module example.org/hello\n\ngo 1.22\n", "main.go": 'package main\n\nimport "fmt"\n\nfunc main() { fmt.Println("hello") }\n'}
DOTNET = {"Hello.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>',
          "Program.cs": 'System.Console.WriteLine("hello");\n'}
ZIG = {"build.zig": '''const std = @import("std");
pub fn build(b: *std.Build) void {
    const exe = b.addExecutable(.{ .name = "hello", .root_module = b.createModule(.{ .root_source_file = b.path("main.zig"),
        .target = b.standardTargetOptions(.{}), .optimize = b.standardOptimizeOption(.{}) }) });
    b.installArtifact(exe);
}
''', "build.zig.zon": '.{ .name = .hello, .version = "1.0.0", .minimum_zig_version = "0.15.1", .fingerprint = 0x3610a686e0693b16, .paths = .{""} }\n',
       "main.zig": "pub fn main() void {}\n"}
GODOT = {"project.godot": 'config_version=5\n\n[application]\n\nconfig/name="Hello Game"\nrun/main_scene="res://main.tscn"\nconfig/features=PackedStringArray("4.5", "GL Compatibility")\n\n'
                          '[rendering]\n\nrenderer/rendering_method="gl_compatibility"\n',
         "main.tscn": '[gd_scene format=3]\n\n[node name="Main" type="Node2D"]\n'}
ELECTRON = {"package.json": json.dumps({"name": "hello", "version": "1.0.0", "description": "x", "author": "x <x@example.org>", "homepage": "https://example.org", "main": "main.js",
                                        "devDependencies": {"electron": "^39.0.0", "electron-builder": "^26.0.0"}}),
            "main.js": "require('electron').app.quit()\n"}
BLINK = "void setup() { pinMode(13, OUTPUT); }\nvoid loop() { digitalWrite(13, HIGH); delay(500); digitalWrite(13, LOW); delay(500); }\n"

# name: (files, target, what has to come out of it, more for the job)
SAMPLES = {
    "c": ({"hello.c": HELLO_C}, "linux", "hello", {"file": "hello.c"}),
    "c-windows": ({"hello.c": HELLO_C}, "windows", "hello.exe", {"file": "hello.c"}),
    "cmake": (CMAKE, "linux", "build-server-link/hello", {}),
    "cmake-windows": (CMAKE, "windows", "build-windows/hello.exe", {}),
    "cmake-arm64": (CMAKE, "linux-arm64", "build-arm64/hello", {}),
    "meson-windows": (MESON, "windows", "build-windows/hello.exe", {}),
    "make-windows": ({"Makefile": "hello.exe: main.c\n\t$(CC) $(LDFLAGS) -o $@ $<\n", "main.c": HELLO_C}, "windows", "hello.exe", {}),
    "rust": (RUST, "linux", "target/release/hello", {}),
    "rust-windows": (RUST, "windows", "target/*/release/hello.exe", {}),
    "rust-arm64": (RUST, "linux-arm64", "target/*/release/hello", {}),
    "rust-web": (RUST, "web", "target/*/release/hello.wasm", {}),
    "go": (GO, "linux", "out/hello", {}),
    "go-windows": (GO, "windows", "out/hello.exe", {}),
    "zig-windows": (ZIG, "windows", "zig-out/bin/hello.exe", {}),
    "gradle": ({"build.gradle": "plugins { id 'java' }\njava { toolchain { languageVersion = JavaLanguageVersion.of(17) } }\n", "settings.gradle": "rootProject.name = 'hello'\n",
                "src/main/java/Hello.java": HELLO_JAVA}, "linux", "build/libs/hello.jar", {}),
    "maven": ({"pom.xml": "<project><modelVersion>4.0.0</modelVersion><groupId>x</groupId><artifactId>hello</artifactId><version>1</version><properties>"
                          "<maven.compiler.source>21</maven.compiler.source><maven.compiler.target>21</maven.compiler.target></properties></project>",
               "src/main/java/Hello.java": HELLO_JAVA}, "linux", "target/hello-1.jar", {}),
    "android": ({"settings.gradle": "pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }\n"
                                    "dependencyResolutionManagement { repositories { google(); mavenCentral() } }\nrootProject.name = 'hello'\ninclude ':app'\n",
                 "local.properties": "sdk.dir=/home/somebody/Android/Sdk\n", "gradle.properties": "android.useAndroidX=true\n",
                 "app/build.gradle": "plugins { id 'com.android.application' version '8.13.0' }\nandroid { namespace 'org.example.hello'; compileSdk 36\n"
                                     "defaultConfig { applicationId 'org.example.hello'; minSdk 26; targetSdk 36; versionCode 1; versionName '1' } }\n",
                 "gradle/wrapper/gradle-wrapper.properties": "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.14.3-bin.zip\n",
                 "app/src/main/AndroidManifest.xml": MANIFEST, "app/src/main/java/org/example/hello/Main.java":
                 "package org.example.hello;\npublic class Main extends android.app.Activity {}\n"}, "android", "app/build/outputs/apk/debug/app-debug.apk",
                {"command": "mkdir -p /tmp/w && (cd /tmp/w && touch settings.gradle && gradle wrapper --gradle-version 8.14.3) && "
                            "cp -r /tmp/w/gradle /tmp/w/gradlew . && ./gradlew assembleDebug", "tools": ["java", "android", "gradle"]}),
    "flutter": ({"pubspec.yaml": "name: hello\nenvironment:\n  sdk: ^3.5.0\ndependencies:\n  flutter:\n    sdk: flutter\n",
                 "lib/main.dart": "import 'package:flutter/widgets.dart';\nvoid main() => runApp(const Text('hello', textDirection: TextDirection.ltr));\n"}, "android",
                "build/app/outputs/flutter-apk/app-release.apk", {"command": "flutter create --platforms=android . && flutter build apk --release"}),
    "node": ({"package.json": '{"name": "hello", "version": "1.0.0", "scripts": {"build": "mkdir -p dist && node -p 1 > dist/one.txt"}}'}, "linux", "dist/one.txt", {}),
    "website": ({"package.json": '{"name": "hello", "version": "1.0.0", "scripts": {"build": "vite build"}, "devDependencies": {"vite": "^7.0.0"}}',
                 "index.html": "<script type=module src=/a.js></script>", "a.js": "console.log(1)\n"}, "web", "dist/index.html", {}),
    "electron": (ELECTRON, "linux", "dist/*.AppImage", {}),
    "electron-windows": (ELECTRON, "windows", "dist/*Setup*.exe", {}),
    "dotnet": (DOTNET, "linux", "publish/linux-x64/Hello", {}),
    "dotnet-windows": (DOTNET, "windows", "publish/win-x64/Hello.exe", {}),
    "wpf": ({"Hello.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>WinExe</OutputType><TargetFramework>net8.0-windows</TargetFramework>'
                             "<UseWPF>true</UseWPF></PropertyGroup></Project>",
             "App.xaml": '<Application x:Class="Hello.App" xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"/>',
             "App.xaml.cs": "namespace Hello; public partial class App : System.Windows.Application {}\n"}, "windows", "publish/win-x64/Hello.exe", {}),
    "godot": (GODOT, "linux", "out/linux/Hello Game.x86_64", {}),
    "godot-windows": (GODOT, "windows", "out/windows/Hello Game.exe", {}),
    "godot-web": (GODOT, "web", "out/web/index.wasm", {}),
    "potato": ({"potato.ino": BLINK}, "device", "out/potato.ino.hex", {"folder": "potato"}),   # (an Arduino Uno has 2 KB of memory)
    "platformio": ({"platformio.ini": "[env:uno]\nplatform = atmelavr\nboard = uno\nframework = arduino\n", "src/main.cpp": "#include <Arduino.h>\n" + BLINK}, "device",
                   ".pio/build/uno/firmware.hex", {}),
    "python": ({"pyproject.toml": '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n[project]\nname = "hello"\nversion = "1.0"\n',
                "hello.py": "print('hello')\n"}, "linux", "dist/hello-1.0-py3-none-any.whl", {}),
    "deb": ({"debian/control": "Source: hello\nMaintainer: X <x@example.org>\nBuild-Depends: debhelper-compat (= 13), libpng-dev\n\nPackage: hello\nArchitecture: any\nDescription: x\n",
             "debian/changelog": "hello (1.0) unstable; urgency=low\n\n  * x\n\n -- X <x@example.org>  Mon, 01 Dec 2025 00:00:00 +0000\n",
             "debian/rules": "#!/usr/bin/make -f\n%:\n\tdh $@\n", "debian/hello.install": "hello usr/bin\n", "debian/source/format": "3.0 (native)\n",
             "Makefile": "all: hello\nhello: main.c\n\t$(CC) -o $@ $<\n", "main.c": HELLO_C}, "linux", "out/hello_1.0_*.deb", {}),
    "rpm": ({"hello.spec": "Name: hello\nVersion: 1\nRelease: 1\nSummary: x\nLicense: MIT\nBuildRequires: gcc\nSource0: main.c\n%global debug_package %{nil}\n%description\nx\n"
                           "%build\ngcc -o hello %{SOURCE0}\n%install\ninstall -Dm755 hello %{buildroot}/usr/bin/hello\n%files\n/usr/bin/hello\n", "main.c": HELLO_C},
            "linux", "out/**hello-1-1.*.rpm", {}),
    "arch": ({"PKGBUILD": "pkgname=hello\npkgver=1\npkgrel=1\narch=(x86_64)\nsource=(main.c)\nsha256sums=(SKIP)\nbuild() { gcc -o hello main.c; }\n"
                          'package() { install -Dm755 hello "$pkgdir/usr/bin/hello"; }\n', "main.c": HELLO_C}, "linux", "out/hello-1-1-x86_64.pkg.tar.zst", {}),
}

laptop = Machine("laptop")
helpers = [Helper("bigpc"), Helper("otherpc")]
everyone = [laptop, *helpers]


def put(name, files, folder=None):
    base = os.path.join(laptop.home, "code", folder or name)
    shutil.rmtree(base, ignore_errors=True)
    for n, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(base, n)), exist_ok=True)
        with open(os.path.join(base, n), "w") as f:
            f.write(text)
        if n == "debian/rules":
            os.chmod(os.path.join(base, n), 0o755)
    return base


def job(name, fails=False, **what):
    t0, said = time.time(), ""
    j = c.call("POST", "/work", what)
    while j["state"] in ("waiting", "working"):
        time.sleep(0.5)
        j = next(x for x in c.call("GET", "/work")["jobs"] if x["id"] == j["id"])
        line = f"{j['state']} {j['note']} " + str([(h["name"], h["note"], h["count"]) for h in j["helpers"]])
        if line != said:
            print(f"{name:16} {time.time() - t0:5.0f} s  {line}", flush=True)
            said = line
        assert time.time() - t0 < 3000, "took too long"
    print(f"{name:16} {time.time() - t0:5.0f} s  {j['state']} {j['error']} {j['warnings']}", flush=True)
    if j["state"] != "done" and not fails:
        if j["log"]:
            with open(j["log"]) as f:
                print(f.read()[-5000:])
        raise AssertionError(f"{name}: {j['error']}")
    j["took"] = time.time() - t0
    j["files"] = sorted(os.path.relpath(os.path.join(t, f), j["out"]) for t, _, names in os.walk(j["out"]) for f in names) if j.get("out") else []
    return j


def sample(name):
    files, target, pattern, more = SAMPLES[name]
    more = dict(more)
    path = put(name, files, more.pop("folder", None))
    path = os.path.join(path, more.pop("file", ""))
    j = job(name, path=path, target=target, **more)
    found = [f for f in j["files"] if fnmatch.fnmatch(f, pattern)]
    assert found, (name, pattern, j["files"])
    kind = subprocess.run(["file", "-b", os.path.join(j["out"], found[0])], capture_output=True, text=True).stdout.strip()
    print(f"{name:16} OK {found[0]}: {kind[:110]}\n", flush=True)
    if target == "windows":
        assert "PE32" in kind, kind
    elif target == "linux-arm64":
        assert "aarch64" in kind, kind


def several():
    """Four builds at once: they run next to each other, on both computers."""
    work, results, errors = [], {}, []

    def one(n):
        try:
            path = put(f"several{n}", {**RUST, "build.rs": "fn main() { std::thread::sleep(std::time::Duration::from_secs(15)); }\n"})
            results[n] = job(f"several{n}", path=path, by="MCOS AI")
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    sample("rust")   # (so the time isn't Rust's download)
    t0 = time.time()
    for n in range(4):
        work.append(threading.Thread(target=one, args=(n,)))
        work[-1].start()
    for t in work:
        t.join()
    assert not errors, errors
    took = time.time() - t0
    where = {h["name"] for j in results.values() for h in j["helpers"] if h["count"]}
    print("four builds took", took, "on", where, flush=True)
    assert len(where) == 2 and all(j["files"] for j in results.values()), (where, results)
    assert sum(j["took"] for j in results.values()) > took * 1.5, "one after another?"


def again():
    """The same project once more: only what changed is compiled, on the same computer."""
    files = {**RUST, "build.rs": "fn main() { println!(\"cargo:rerun-if-changed=build.rs\"); std::thread::sleep(std::time::Duration::from_secs(20)); }\n",
             "old.txt": "x", "src/a.rs": "pub fn a() -> i32 { 1 }\n"}
    files["src/main.rs"] = 'mod a;\nfn main() { println!("{}", a::a()); }\n'
    path = put("again", files)
    first = job("again 1", path=path, keep=True, by="MCOS AI")
    with open(os.path.join(path, "src/a.rs"), "w") as f:
        f.write("pub fn a() -> i32 { 2 }\n")
    os.remove(os.path.join(path, "old.txt"))
    second = job("again 2", path=path, keep=True, by="MCOS AI")
    assert [h["name"] for h in first["helpers"] if h["count"]] == [h["name"] for h in second["helpers"] if h["count"]], (first, second)
    assert second["took"] < 18, second["took"]
    assert subprocess.run([os.path.join(second["out"], "target/release/hello")], capture_output=True, text=True).stdout == "2\n"
    assert not [f for f in second["files"] if f.endswith((".rs", ".txt")) and f != "build log.txt"], second["files"]


def versions():
    """A mod for many versions of Minecraft: every version comes out, both computers take some."""
    mod = os.environ.get("MOD")
    if not mod:       # (the shape of one: every version of Minecraft is a project of its own, like Stonecutter makes them)
        mod = put("mod", {"settings.gradle": "// stonecutter\nrootProject.name = 'mod'\nfor (v in ['1.20.1', '1.21.1', '1.21.4', '1.21.8', '26.1', '26.2']) {\n"
                                             "include v; project(':' + v).projectDir = file('versions/' + v); project(':' + v).buildFileName = '../../build.gradle' }\n",
                          "build.gradle": "apply plugin: 'java'\nbase { archivesName = 'mod-' + project.name }\nsourceSets.main.java.srcDirs = [rootProject.file('src')]\n"
                                          "tasks.named('jar') { doLast { Thread.sleep(5000) } }\n",
                          **{f"versions/{v}/x.txt": "" for v in ("1.20.1", "1.21.1", "1.21.4", "1.21.8", "26.1", "26.2")}, "src/Hello.java": HELLO_JAVA})
        subprocess.run(["bash", "-c", "mkdir -p gradle/wrapper"], cwd=mod, check=True)
        with open(os.path.join(mod, "gradlew"), "w") as f:      # (its wrapper is a program: the machine's own Gradle does here)
            f.write("#!/bin/sh\nexec gradle \"$@\"\n")
    j = job("versions", path=mod, **({} if os.environ.get("MOD") else {"tools": ["java", "gradle"]}))
    jars = [f for f in j["files"] if f.endswith(".jar") and "sources" not in f]
    print(jars, flush=True)
    assert len(jars) >= 5 and all(h["count"] for h in j["helpers"]) and len(j["helpers"]) == 2, j


def wrong():
    """A mistake is told with its line; what can't be built says why."""
    j = job("wrong", fails=True, path=put("wrong", {**RUST, "src/main.rs": "fn main() { let x: i32 = \"no\"; }\n"}))
    assert j["state"] == "failed" and "mismatched types" in j["error"] and "main.rs:1" in j["error"], j
    try:
        c.call("POST", "/work", {"path": put("unity", {"ProjectSettings/ProjectVersion.txt": "x"})})
        raise SystemExit("Unity?")
    except worker.WorkerError as e:
        assert "Unity" in str(e), e


try:
    if mode == "containers":
        setup = worker.SYSTEMS["work"]["setup"].replace("sudo systemctl", "true ") + "sudo mkdir -p /opt/programs; mkdir -p ~/work ~/.jobs\n"
        dockerfile = ("FROM debian:trixie\n" + os.environ.get("KINDS_DOCKERFILE", "").replace("\\n", "\n") + "\nRUN apt-get update && apt-get install -y sudo procps systemd-sysv && "
                      "useradd -m -s /bin/bash ai && echo 'ai ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/ai\nUSER ai\nWORKDIR /home/ai\n"
                      "COPY setup.sh /setup.sh\nRUN bash -e /setup.sh\n")
        d = os.path.join(laptop.home, "image")
        os.makedirs(d)
        for n, text in (("setup.sh", setup), ("Dockerfile", dockerfile)):
            with open(os.path.join(d, n), "w") as f:
                f.write(text)
        subprocess.run(["docker", "build", "-q", "--network=host", "-t", IMAGE, d], check=True)
    for m in everyone:
        m.see(*[o for o in everyone if o is not m])
        m.ready()
    code = laptop.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
    for h in helpers:
        h.cli("join", code, "--host", f"127.0.0.1:{laptop.port}")
        if mode == "containers":
            h.py("from server_link.node import compute; compute.decide(4)")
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
    others = {"several": several, "again": again, "versions": versions, "wrong": wrong}
    failed = []
    for name in [*SAMPLES, *others]:
        if wanted and name not in wanted and not any(w.endswith("*") and name.startswith(w[:-1]) for w in wanted):
            continue
        try:
            others[name]() if name in others else sample(name)
        except (AssertionError, worker.WorkerError) as e:
            failed.append(name)
            print(f"!!! {name}: {str(e)[:1500]}\n", flush=True)
    if failed:
        raise SystemExit(f"didn't work: {', '.join(failed)}")
    print("all good")
finally:
    if sys.exc_info()[0] not in (None, SystemExit):
        for m in everyone:
            m.tell()
    for m in everyone:
        m.proc.kill()
    if mode == "containers":
        for n in subprocess.run(["docker", "ps", "-aq", "--filter", "name=slk-"], capture_output=True, text=True).stdout.split():
            subprocess.run(["docker", "rm", "-fv", n], capture_output=True)
