# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs inside a work machine, before a build: gets the tools Debian doesn't have, or not in the right
version. They stay in ~/tools for the next builds.

  SL_PACKAGES="…" tools.py PROJECT TOOL…    Debian packages, and tools like "java", "android", "rust:x86_64-pc-windows-gnu", "godot:4.5"
What a build has to know (PATH and the like) is written to ./env.sh."""

import contextlib
import fcntl
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

HOME = os.path.expanduser("~")
TOOLS = os.path.join(HOME, "tools")
BIN = os.path.join(TOOLS, "bin")
ARM = platform.machine() in ("aarch64", "arm64")
ROOM = 7 << 30          # bytes that have to be free before a build
LTS = (8, 11, 17, 21, 25)
env, path = {}, []


def say(text):
    print("SL:" + json.dumps({"note": text}), flush=True)


def run(*args, **more):
    r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **more)
    if r.returncode:
        raise SystemExit(f"error: {shlex.join(args)[:200]} didn't work: {r.stdout.strip()[-800:]}")
    return r.stdout


def apt(*packages):
    if subprocess.run(["dpkg", "-s", *packages], capture_output=True).returncode:
        with lock("apt"):
            say("Installing what it needs…")
            run("sudo", "apt-get", "update", "-q")
            r = subprocess.run(["sudo", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--no-install-recommends", *packages],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if r.returncode:
                raise SystemExit("error: Those packages couldn't be installed: " + (re.findall(r"^E: (.*)$", r.stdout, re.M) or [r.stdout[-500:]])[0])
            # (another compiler may have come along: its name leads to distcc too)
            subprocess.run("command -v update-distcc-symlinks >/dev/null && sudo update-distcc-symlinks", shell=True, capture_output=True)


@contextlib.contextmanager
def lock(name):
    """Several builds may want the same tool at once: one of them gets it."""
    with open(os.path.join(TOOLS, f".{name.replace('/', '_')}.lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def ask(url, tries=4):
    for n in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "server-link"}), timeout=60)
        except OSError as e:
            if getattr(e, "code", 0) == 404 or n == tries - 1:
                raise
            time.sleep(4 * (n + 1))


def text(url):
    with ask(url) as r:
        return r.read().decode()


def download(url, dest):
    for n in range(3):
        try:
            with ask(url) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
                size = r.headers.get("Content-Length")
                if size and int(size) != f.tell():
                    raise OSError("the download was cut off")
            return
        except OSError:
            if n == 2:
                raise


def unpacked(name, urls, strip=1):
    """A program from an archive, in ~/tools/NAME. The first of URLS that works is used."""
    folder = os.path.join(TOOLS, name)
    with lock(name):
        if os.path.isdir(folder):
            os.utime(folder)
            return folder
        say(f"Getting {name.replace('-', ' ')}… (only the first time)")
        why = None
        for url in urls if isinstance(urls, (list, tuple)) else [urls]:
            part, new = folder + ".download", folder + ".new"
            shutil.rmtree(new, ignore_errors=True)
            try:
                url = url() if callable(url) else url
                download(url, part)
                os.makedirs(new)
                if zipfile.is_zipfile(part):
                    run("unzip", "-q", part, "-d", new)
                else:
                    with tarfile.open(part) as a:
                        a.extractall(new, filter="fully_trusted")
            except OSError as e:
                why = e
                continue
            finally:
                if os.path.exists(part):
                    os.remove(part)
            inner = os.listdir(new)
            if strip and len(inner) == 1 and os.path.isdir(os.path.join(new, inner[0])):
                os.rename(os.path.join(new, inner[0]), folder)
                shutil.rmtree(new)
            else:
                os.rename(new, folder)
            return folder
        raise SystemExit(f"error: {name} couldn't be downloaded: {why}")


def latest_tag(repo):
    """The newest release of a GitHub project, without its API (which counts how often one asks)."""
    with ask(f"https://github.com/{repo}/releases/latest") as r:
        return urllib.request.unquote(r.url.rsplit("/", 1)[1])


# ---------------------------------------------------------------------- the project

def files(*endings, deep=4):
    for top, dirs, names in os.walk(project):
        rel = os.path.relpath(top, project)
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "build", ".gradle", "target")] if rel == "." or rel.count("/") < deep - 1 else []
        for n in names:
            if n.endswith(endings):
                yield os.path.join(top, n)


def read(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def number(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


# ---------------------------------------------------------------------- Java

def jdk(v):
    """Where Java V is."""
    if v in (21, 25):
        apt(f"openjdk-{v}-jdk-headless")
        return f"/usr/lib/jvm/java-{v}-openjdk-{'arm64' if ARM else 'amd64'}"
    arch = "aarch64" if ARM else "x64"

    def mirror():
        tag = latest_tag(f"adoptium/temurin{v}-binaries")
        name = tag.removeprefix("jdk").removeprefix("-").replace("-", "").replace("+", "_")
        return f"https://github.com/adoptium/temurin{v}-binaries/releases/download/{urllib.request.quote(tag)}/OpenJDK{v}U-jdk_{arch}_linux_hotspot_{name}.tar.gz"
    return unpacked(f"java-{v}", [f"https://api.adoptium.net/v3/binary/latest/{v}/ga/linux/{arch}/jdk/hotspot/normal/eclipse", mirror])


def minecraft_java(v):
    """The Java a version of Minecraft is made for."""
    v = number(v)
    return 25 if v >= (26,) else 21 if v >= (1, 20, 5) else 17 if v >= (1, 17) else 8


def java_needs():
    """(the Javas the project's files name, the newest its Gradle runs on, the oldest)"""
    gradle = number((re.search(r"gradle-([\d.]+)", read(os.path.join(project, "gradle", "wrapper", "gradle-wrapper.properties"))) or [0, ""])[1])
    most = 25
    for since, java in ((9, 1), 25), ((8, 5), 21), ((7, 3), 17), ((5, 0), 11), ((0,), 8):
        if gradle and gradle >= since:
            most = java
            break
    least = 17 if gradle >= (9,) else 8
    all_ = "\n".join(read(p) for p in files(".gradle", ".kts", ".toml", "gradle.properties", "pom.xml", ".json5", "build.sbt"))
    found = {int(x) for x in re.findall(r"""(?:JavaLanguageVersion\.of|jvmToolchain|VERSION_|JvmTarget\.JVM_|languageVersion\s*=|\brelease(?:\.set)?\s*[=(]|<release>|"""
                                        r"""<(?:maven\.compiler\.(?:source|target|release)|java\.version)>|java[._-]?version["']?\s*[=:]\s*["']?)[\s("']*(?:1[._])?(\d+)""", all_, re.I)}
    if re.search(r"minecraft|fabric|neoforge", all_, re.I):
        mc = re.findall(r"""(?:minecraft|mc)[\w.\-]*["']?\s*[=:]\s*["'](?:[~>=\s]*)(\d\d?\.[\d.]+\d)""", all_, re.I)
        mc += re.findall(r"""(?:minecraft|mc)[\w.\-]*\s*=\s*(\d\d?\.[\d.]+\d)""", all_, re.I)
        # (a mod for many versions: their names are the folders or the list in settings.gradle)
        mc += re.findall(r"""["'](\d\d?\.[\d.]+\d)(?:-\w+)?["']""", read(os.path.join(project, "settings.gradle")) + read(os.path.join(project, "settings.gradle.kts")))
        versions = os.path.join(project, "versions")
        mc += [n for n in os.listdir(versions) if re.match(r"\d\d?\.\d", n)] if os.path.isdir(versions) else []
        found |= {minecraft_java(v) for v in mc if v.startswith(("1.", "2"))}
    # (each one is rounded up to a version that's kept up to date)
    return {next(x for x in LTS if x >= v) for v in found if 5 <= v <= LTS[-1]}, most, least


def java(_=""):
    found, most, least = java_needs()
    fits = [v for v in LTS if least <= v <= most]
    runs = min((v for v in fits if v >= max([*found, 21])), default=fits[-1])
    homes = {v: jdk(v) for v in sorted({runs, *found})}
    env["JAVA_HOME"] = homes[runs]
    path.append(os.path.join(homes[runs], "bin"))
    # Gradle picks from these what a project's "toolchain" asks for
    d = os.path.join(HOME, ".gradle")
    os.makedirs(d, exist_ok=True)
    with lock("gradle.properties"):
        have = {v: jdk(v) for v in LTS if v in homes or os.path.isdir(os.path.join(TOOLS, f"java-{v}")) or
                v in (21, 25) and os.path.isdir(f"/usr/lib/jvm/java-{v}-openjdk-{'arm64' if ARM else 'amd64'}")}
        with open(os.path.join(d, "gradle.properties.new"), "w") as f:
            f.write(f"org.gradle.java.installations.paths={','.join(have.values())}\norg.gradle.caching=true\n"
                    "org.gradle.daemon.idletimeout=600000\n")
        os.replace(os.path.join(d, "gradle.properties.new"), os.path.join(d, "gradle.properties"))


def gradle(_=""):
    v = json.loads(text("https://services.gradle.org/versions/current"))
    path.append(os.path.join(unpacked(f"gradle-{v['version']}", f"https://services.gradle.org/distributions/gradle-{v['version']}-bin.zip"), "bin"))


def sbt(_=""):
    v = (re.search(r"sbt\.version\s*=\s*([\d.]+)", read(os.path.join(project, "project", "build.properties"))) or [0, ""])[1] or latest_tag("sbt/sbt").lstrip("v")
    path.append(os.path.join(unpacked(f"sbt-{v}", f"https://github.com/sbt/sbt/releases/download/v{v}/sbt-{v}.tgz"), "bin"))


# ---------------------------------------------------------------------- phones

def android(_=""):
    if ARM:
        raise SystemExit("error: Google has no Android build tools for ARM computers. Another computer has to build this.")
    sdk = os.path.join(TOOLS, "android-sdk")
    base = "https://dl.google.com/android/repository/"

    def newest():
        found = re.findall(r"commandlinetools-linux-(\d+)_latest\.zip", text(base + "repository2-3.xml"))
        return f"{base}commandlinetools-linux-{max(found, key=int)}_latest.zip"
    tools = unpacked("android-commandline-tools", newest)
    os.makedirs(sdk, exist_ok=True)
    env.update(ANDROID_HOME=sdk, ANDROID_SDK_ROOT=sdk)
    path.extend([os.path.join(tools, "bin"), os.path.join(sdk, "platform-tools")])
    with lock("android"):
        if not os.path.isdir(os.path.join(sdk, "platform-tools")):
            say("Getting Android's build tools… (only the first time)")
            go = {**os.environ, "JAVA_HOME": env.get("JAVA_HOME") or jdk(21)}
            manager = os.path.join(tools, "bin", "sdkmanager")
            # (with the licences accepted, Gradle gets by itself what else a project asks for)
            run(manager, f"--sdk_root={sdk}", "--licenses", input="y\n" * 50, env=go)
            run(manager, f"--sdk_root={sdk}", "platform-tools", input="y\n" * 50, env=go)
    # (a file from the person's own computer says where the SDK is there)
    for p in files("local.properties"):
        os.remove(p)


def flutter(_=""):
    folder = os.path.join(TOOLS, "flutter")
    with lock("flutter"):
        if not os.path.isdir(folder):
            say("Getting Flutter… (only the first time)")
            run("git", "clone", "-q", "--depth", "1", "-b", "stable", "https://github.com/flutter/flutter.git", folder + ".new")
            os.rename(folder + ".new", folder)
        run("git", "config", "--global", "--replace-all", "safe.directory", folder, folder)
        run(os.path.join(folder, "bin", "flutter"), "--disable-analytics")
    path.append(os.path.join(folder, "bin"))


# ---------------------------------------------------------------------- languages

def rust(target=""):
    env.update(RUSTUP_HOME=os.path.join(TOOLS, "rustup"), CARGO_HOME=os.path.join(TOOLS, "cargo"))
    path.append(os.path.join(TOOLS, "cargo", "bin"))
    go = {**os.environ, **env, "PATH": f"{path[-1]}:{os.environ['PATH']}"}
    with lock("rust"):
        if not os.path.exists(os.path.join(path[-1], "rustup")):
            say("Getting Rust… (only the first time)")
            arch = "aarch64" if ARM else "x86_64"
            download(f"https://static.rust-lang.org/rustup/dist/{arch}-unknown-linux-gnu/rustup-init", os.path.join(TOOLS, "rustup-init"))
            os.chmod(os.path.join(TOOLS, "rustup-init"), 0o755)
            run(os.path.join(TOOLS, "rustup-init"), "-y", "--no-modify-path", "--profile", "minimal", env=go)
        own = any(os.path.exists(os.path.join(project, n)) for n in ("rust-toolchain", "rust-toolchain.toml"))
        if not own and time.time() - os.stat(os.path.join(TOOLS, "rustup-init")).st_mtime > 7 * 86400:
            run("rustup", "update", "stable", env=go)
            os.utime(os.path.join(TOOLS, "rustup-init"))
        if own:   # (the project says which version it wants)
            run("rustup", "show", env=go, cwd=project)
        if target:
            run("rustup", "target", "add", target, env=go, cwd=project)
    env.update(CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER="x86_64-w64-mingw32-gcc", CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER="aarch64-linux-gnu-gcc")


def go(_=""):
    env["GOTOOLCHAIN"] = "auto"      # (gets the version a project asks for)


def node(_=""):
    want = re.search(r"\d+", read(os.path.join(project, ".nvmrc")) or read(os.path.join(project, ".node-version")) or "")
    all_ = json.loads(text("https://nodejs.org/dist/index.json"))
    v = next((x["version"] for x in all_ if want and x["version"].startswith(f"v{want[0]}.")), None) or next(x["version"] for x in all_ if x["lts"])
    path.append(os.path.join(unpacked(f"node-{v}", f"https://nodejs.org/dist/{v}/node-{v}-linux-{'arm64' if ARM else 'x64'}.tar.xz"), "bin"))
    env.update(COREPACK_ENABLE_DOWNLOAD_PROMPT="0", NEXT_TELEMETRY_DISABLED="1")
    here = {**os.environ, "PATH": f"{path[-1]}:{os.environ['PATH']}"}
    for name, sign in (("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock")):
        if os.path.exists(os.path.join(project, sign)) and not os.path.exists(os.path.join(path[-1], name)):
            with lock("node"):
                if os.path.exists(os.path.join(path[-1], "corepack")):
                    run("corepack", "enable", env=here)
                else:
                    run("npm", "install", "-g", name, env=here)


def dotnet(channel=""):
    folder = os.path.join(TOOLS, "dotnet")
    env.update(DOTNET_ROOT=folder, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1")
    path.append(folder)
    with lock("dotnet"):
        script = os.path.join(TOOLS, "dotnet-install.sh")
        done = os.path.join(TOOLS, f".dotnet-{channel or 'LTS'}")
        if not os.path.exists(done):
            say(f"Getting .NET {channel}… (only the first time)")
            download("https://dot.net/v1/dotnet-install.sh", script)
            run("bash", script, "--channel", channel or "LTS", "--install-dir", folder)
            open(done, "w").close()
        if os.path.exists(os.path.join(project, "global.json")):
            run("bash", script, "--jsonfile", os.path.join(project, "global.json"), "--install-dir", folder) if os.path.exists(script) else None


def pip(name, package):
    folder = os.path.join(TOOLS, name)
    with lock(name):
        if not os.path.exists(os.path.join(folder, "ready")):
            say(f"Getting {name}… (only the first time)")
            shutil.rmtree(folder, ignore_errors=True)
            run("python3", "-m", "venv", folder)
            run(os.path.join(folder, "bin", "pip"), "install", "-q", package)
            open(os.path.join(folder, "ready"), "w").close()
    return os.path.join(folder, "bin")


def zig(version=""):
    b = pip(f"zig-{version or 'newest'}", "ziglang" + (f"=={version}" if version else ""))
    script(os.path.join(os.path.dirname(b), "path", "zig"), f'exec {b}/python -m ziglang "$@"')
    path.append(os.path.join(os.path.dirname(b), "path"))


def platformio(_=""):
    path.append(pip("platformio", "platformio"))
    env["PLATFORMIO_CORE_DIR"] = os.path.join(TOOLS, "platformio-core")


def arduino(_=""):
    v = latest_tag("arduino/arduino-cli").lstrip("v")
    name = f"arduino-cli_{v}_Linux_{'ARM64' if ARM else '64bit'}.tar.gz"
    folder = unpacked(f"arduino-{v}", f"https://github.com/arduino/arduino-cli/releases/download/v{v}/{name}", strip=0)
    path.append(os.path.join(TOOLS, "arduino-path"))
    cli = shlex.quote(os.path.join(folder, "arduino-cli"))
    # (a board's own compiler comes along the first time it's asked for; other makers' lists are known here)
    script(os.path.join(path[-1], "arduino-cli"), f"""
export ARDUINO_DIRECTORIES_DATA={TOOLS}/arduino-data ARDUINO_BOARD_MANAGER_ADDITIONAL_URLS=\
"https://espressif.github.io/arduino-esp32/package_esp32_index.json https://arduino.esp8266.com/stable/package_esp8266com_index.json \
https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json"
for a; do case "$last" in -b|--fqbn) core=$(echo "$a" | cut -d: -f1,2);; esac; last=$a; done
if [ -n "$core" ]; then {cli} core list 2>/dev/null | grep -q "^$core " || {{ {cli} core update-index && {cli} core install "$core"; }} || exit 1; fi
exec {cli} "$@\"""")


# ---------------------------------------------------------------------- games

PRESETS = {"linux": ("Linux", "Linux/X11", "x86_64"), "windows": ("Windows Desktop", "Windows Desktop", "exe"), "web": ("Web", "HTML5", "html")}


def wine(_=""):
    """Runs the small Windows programs that make installers. They have 32 bits."""
    if ARM:
        raise SystemExit("error: installers for Windows can't be made on an ARM computer. Another computer has to build this.")
    if "i386" not in run("dpkg", "--print-foreign-architectures"):
        with lock("apt"):
            run("sudo", "dpkg", "--add-architecture", "i386")
    apt("wine", "wine64", "wine32:i386")
    if not os.path.isdir(os.path.expanduser("~/.wine/drive_c")):      # (its first start takes a minute, and builders don't wait that long)
        subprocess.run(["wine", "wineboot", "-i"], env={**os.environ, "WINEDEBUG": "-all", "WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=;mshtml="},
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)


def godot(version="4"):
    """Godot with its export templates, and "godot-export linux | windows | web"."""
    mono = version.endswith("-mono")
    v = version.removesuffix("-mono")
    base = "https://github.com/godotengine/godot/releases"
    if v == "4":
        v = latest_tag("godotengine/godot").removesuffix("-stable")
    elif v.count(".") == 1:   # (the project only says 4.5: its last fix release, 4.5.2)
        def there(x):
            try:
                urllib.request.urlopen(urllib.request.Request(f"{base}/tag/{x}-stable", method="HEAD", headers={"User-Agent": "server-link"}), timeout=60).close()
                return True
            except OSError as e:
                if getattr(e, "code", 0) == 404:
                    return False
                raise
        n = 0
        while there(f"{v}.{n + 1}"):
            n += 1
        v += f".{n}" if n else ""
    m = "_mono" if mono else ""
    arch = "arm64" if ARM else "x86_64"
    program = f"Godot_v{v}-stable{m}_linux{'_' if mono else '.'}{arch}"
    folder = unpacked(f"godot-{v}{m}", f"{base}/download/{v}-stable/{program}.zip")
    exe = next(os.path.join(folder, n) for n in os.listdir(folder) if n.startswith("Godot_v") and os.path.isfile(os.path.join(folder, n)))
    os.chmod(exe, 0o755)
    templates = unpacked(f"godot-templates-{v}{m}", f"{base}/download/{v}-stable/Godot_v{v}-stable{m}_export_templates.tpz")
    where = os.path.join(HOME, ".local/share/godot/export_templates", f"{v}.stable{'.mono' if mono else ''}")
    os.makedirs(os.path.dirname(where), exist_ok=True)
    if not os.path.lexists(where):
        os.symlink(templates, where)
    if mono:
        dotnet()
    script(os.path.join(folder, "path", "godot"), f'exec {shlex.quote(exe)} --headless "$@"')
    path.append(os.path.join(folder, "path"))
    script(os.path.join(folder, "path", "godot-export"), f'exec python3 {os.path.abspath(__file__)} --godot-export {shlex.quote(exe)} "$1"')


def godot_export(exe, system):
    """Exports the project in this folder. One without a preset for that system gets a plain one."""
    name, old, ending = PRESETS[system]
    presets = read("export_presets.cfg")
    found = re.findall(r'\[preset\.(\d+)\]\s*\n(.*?)(?=\n\[|\Z)', presets, re.S)
    mine = next((re.search(r'name="([^"]*)"', body)[1] for _, body in found if f'platform="{name}"' in body or f'platform="{old}"' in body), None)
    if not mine:
        n = len(found)
        mine = f"Server Link {system}"
        with open("export_presets.cfg", "a") as f:
            f.write(f'\n[preset.{n}]\n\nname="{mine}"\nplatform="{name}"\nrunnable=true\nexport_filter="all_resources"\ninclude_filter=""\nexclude_filter=""\n'
                    f'export_path=""\n\n[preset.{n}.options]\n\n' + ("binary_format/embed_pck=true\n" if system != "web" else ""))
    game = re.sub(r"[^\w .-]", "_", (re.search(r'config/name="([^"]*)"', read("project.godot")) or [0, "game"])[1]) or "game"
    out = os.path.join("out", system)
    os.makedirs(out, exist_ok=True)
    dest = os.path.abspath(os.path.join(out, "index.html" if system == "web" else f"{game}.{ending}"))
    subprocess.run([exe, "--headless", "--import"], timeout=1800)     # (so pictures and sounds are ready)
    code = subprocess.run([exe, "--headless", "--export-release", mine, dest]).returncode
    if code or not os.path.exists(dest):
        raise SystemExit("error: Godot couldn't export the project (see above)")


# ---------------------------------------------------------------------- the rest

def script(p, body):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(f"{p}.{os.getpid()}", "w") as f:
        f.write("#!/bin/sh\n" + body.strip("\n") + "\n")
    os.chmod(f"{p}.{os.getpid()}", 0o755)
    os.replace(f"{p}.{os.getpid()}", p)


def build_dep(_=""):
    """What a Debian package's own list says it needs."""
    with lock("apt"):
        run("sudo", "sh", "-c", "sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/*.sources 2>/dev/null; apt-get update -q")
        run("sudo", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "build-dep", "-y", "--no-install-recommends", "./", cwd=project)


LIST = """// Says which projects there are without setting them up (a mod for 60 versions of Minecraft is slow to set up).
gradle.settingsEvaluated { s ->
    def out = []
    def walk
    walk = { p -> p.children.each { if (it.children.isEmpty()) out << it.path; walk(it) } }
    walk(s.rootProject)
    println "SL-PROJECTS " + out.join(" ")
    throw new GradleException("that's all")
}
"""


def basics():
    """Files every build may use: cross-compiling with CMake and Meson, and other Linux systems."""
    for name, (system, cpu, tool, static) in {"windows": ("Windows", "x86_64", "x86_64-w64-mingw32", ' "-static"'), "arm64": ("Linux", "aarch64", "aarch64-linux-gnu", "")}.items():
        with open(os.path.join(TOOLS, f"{name}.cmake"), "w") as f:
            f.write(f"set(CMAKE_SYSTEM_NAME {system})\nset(CMAKE_SYSTEM_PROCESSOR {cpu if name == 'arm64' else 'AMD64'})\nset(CMAKE_C_COMPILER {tool}-gcc)\nset(CMAKE_CXX_COMPILER {tool}-g++)\n"
                    + (f"set(CMAKE_RC_COMPILER {tool}-windres)\nset(CMAKE_EXE_LINKER_FLAGS_INIT{static})\n" if static else "") +
                    f"set(CMAKE_FIND_ROOT_PATH /usr/{tool})\nset(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)\nset(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)\n"
                    "set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)\n")
        with open(os.path.join(TOOLS, f"{name}.ini"), "w") as f:
            f.write(f"[binaries]\nc = '{tool}-gcc'\ncpp = '{tool}-g++'\nar = '{tool}-ar'\nstrip = '{tool}-strip'\n" + (f"windres = '{tool}-windres'\n" if static else "") +
                    ("[built-in options]\nc_link_args = ['-static']\ncpp_link_args = ['-static']\n" if static else "") +
                    f"[host_machine]\nsystem = '{system.lower()}'\ncpu_family = '{cpu}'\ncpu = '{cpu}'\nendian = 'little'\n")
    with open(os.path.join(TOOLS, "list.gradle"), "w") as f:
        f.write(LIST)
    # contain IMAGE 'commands': in another Linux (a container inside this machine), with this folder
    script(os.path.join(BIN, "contain"), 'sudo podman run --rm --network=host --cgroups=disabled -v "$PWD":/project -w /project "docker.io/library/$1" bash -c "$2"\ncode=$?\n'
                                         'sudo chown -R "$(id -u):$(id -g)" .\nexit $code')


def room(keep):
    """Throws the oldest away when the disk gets full: old projects, then what can be downloaded again."""
    def free():
        return shutil.disk_usage(HOME).free
    if free() > ROOM:
        return
    kept = os.path.join(HOME, "kept")
    old = sorted((os.path.join(kept, n) for n in os.listdir(kept) if n != keep), key=os.path.getmtime) if os.path.isdir(kept) else []
    for p in old:
        with contextlib.suppress(BlockingIOError), open(p + "/.lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)      # (one that's being built stays)
            shutil.rmtree(p, ignore_errors=True)
        if free() > ROOM:
            return
    subprocess.run("sudo apt-get clean; [ -x /usr/bin/podman ] && sudo podman image prune -af", shell=True, capture_output=True)
    for p in (os.path.join(HOME, ".gradle", "caches", "build-cache-1"), os.path.join(HOME, ".cache"), os.path.join(HOME, ".npm")):
        if free() < ROOM:
            shutil.rmtree(p, ignore_errors=True)


ALL = {"java": java, "gradle": gradle, "sbt": sbt, "android": android, "flutter": flutter, "rust": rust, "go": go, "node": node, "dotnet": dotnet,
       "zig": zig, "platformio": platformio, "arduino": arduino, "godot": godot, "wine": wine, "build-dep": build_dep}

if __name__ == "__main__":
    if sys.argv[1] == "--godot-export":
        godot_export(sys.argv[2], sys.argv[3])
        sys.exit()
    project = os.path.abspath(sys.argv[1])
    os.makedirs(BIN, exist_ok=True)
    try:
        room(os.environ.get("SL_KEEP", ""))
        basics()
        if packages := os.environ.get("SL_PACKAGES", "").split():
            apt(*packages)
        for tool in sys.argv[2:]:
            name, _, version = tool.partition(":")
            if name not in ALL:
                raise SystemExit(f"error: there's no tool {name}")
            ALL[name](version)
    except OSError as e:
        raise SystemExit(f"error: a tool couldn't be downloaded: {e}") from e
    with open("env.sh", "w") as f:
        f.write(f"export SL_TOOLS={shlex.quote(TOOLS)}\nexport PATH={shlex.quote(':'.join([*reversed(path), BIN]))}:$PATH\n" +
                "".join(f"export {k}={shlex.quote(v)}\n" for k, v in env.items()))
