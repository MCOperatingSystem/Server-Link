# SPDX-License-Identifier: GPL-3.0-or-later
"""How any kind of project is built, and for what: look(folder or archive) -> {"what", "targets": {"linux": {…}, …}}.

A target says how the project is built for it in a work machine (Debian, see work/tools.py):
  command   the commands
  packages  Debian packages
  tools     what Debian doesn't have, or not in the right version ("android", "rust:x86_64-pc-windows-gnu", …)
  spread    does distcc share its compiling out over the computers?
  versions  a mod for many versions of Minecraft: each version can go to another computer
Mac and iPhone programs can only be made on a Mac: their commands are for one (with Xcode and Homebrew)."""

import fnmatch
import json
import os
import re
import shlex
import tarfile

ORDER = ("linux", "windows", "android", "web", "linux-arm64", "device", "mac", "ios")
NAMES = {"linux": "Linux", "windows": "Windows", "android": "Android", "web": "the web", "linux-arm64": "Linux on ARM", "device": "the device",
         "mac": "Mac", "ios": "iPhone and iPad"}
APPLE = ("mac", "ios")
JOBS = '-j"$JOBS"'
WIN, ARM = "x86_64-w64-mingw32", "aarch64-linux-gnu"
MINGW = "g++-mingw-w64-x86-64 gcc-mingw-w64-x86-64"
CROSS = "g++-aarch64-linux-gnu gcc-aarch64-linux-gnu"
SKIP = {".git", "node_modules", "target", "build", ".gradle", "dist", "out", ".venv", "venv", "Pods"}
ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar.zst")
SOURCES = {".c": ("C", "gcc"), ".cpp": ("C++", "g++"), ".cc": ("C++", "g++"), ".cxx": ("C++", "g++")}


class Tree:
    """The names in a project (three folders deep) and what's in its small files."""

    def __init__(self, path):
        self.path, self.names, self.texts = path, set(), {}
        if os.path.isdir(path):
            for top, dirs, files in os.walk(path):
                rel = os.path.relpath(top, path)
                rel = "" if rel == "." else rel.replace(os.sep, "/") + "/"
                dirs[:] = [d for d in dirs if d not in SKIP] if rel.count("/") < 3 else []
                self.names.update(rel + n for n in (*files, *dirs))
                if len(self.names) > 20000:
                    break
        else:
            self._archive(path)

    def _archive(self, path):
        try:
            if path.endswith(".zip"):
                import zipfile
                with zipfile.ZipFile(path) as z:
                    self._entries([(i.filename, i.file_size, lambda i=i: z.read(i)) for i in z.infolist()])
            else:
                with tarfile.open(path) as t:
                    self._entries([(i.name, i.size, lambda i=i: t.extractfile(i).read() if i.isreg() else b"") for i in t.getmembers()])
        except Exception:  # noqa: BLE001 - (.zst before Python 3.14, or broken: the person types the command)
            self.names, self.texts = set(), {}

    def _entries(self, entries):
        entries = [(n.removeprefix("./").strip("/"), size, read) for n, size, read in entries if n.strip("./")]
        tops = {n.split("/")[0] for n, _, _ in entries}
        only = len(tops) == 1 and any("/" in n for n, _, _ in entries)   # (everything is in one folder)
        for n, size, read in entries:
            n = n.partition("/")[2] if only else n
            if not n or n.count("/") > 3 or set(n.split("/")[:-1]) & SKIP:
                continue
            self.names.add(n)
            if size < 200_000 and re.search(r"\.(toml|json|gradle|kts|properties|csproj|fsproj|vbproj|yaml|yml|godot|zon|xml|cfg|control)$|control$", n):
                self.texts[n] = read().decode(errors="replace")

    def has(self, *patterns):
        """The first name that fits one of the patterns ("*.sln"; a * doesn't go into folders)."""
        for p in patterns:
            if p in self.names:
                return p
            if "*" in p:
                found = sorted(n for n in self.names if n.count("/") == p.count("/") and fnmatch.fnmatch(n, p))
                if found:
                    return found[0]
        return None

    def read(self, name):
        if not name or name not in self.names:
            return ""
        if name not in self.texts and os.path.isdir(self.path):
            try:
                with open(os.path.join(self.path, name), encoding="utf-8", errors="replace") as f:
                    self.texts[name] = f.read(500_000)
            except OSError:
                self.texts[name] = ""
        return self.texts.get(name, "")

    def every(self, *endings):
        return "\n".join(self.read(n) for n in sorted(self.names) if n.endswith(endings))


def t(command, packages="", tools=(), spread=False, **more):
    return {"command": command, "packages": packages, "tools": list(tools), "spread": spread, **more}


# ---------------------------------------------------------------------- one kind after the other

def _cmake(p):
    def build(folder, more=""):
        return f"cmake -S . -B {folder} -DCMAKE_BUILD_TYPE=Release{more} && cmake --build {folder} {JOBS}"
    return "CMake", {
        "linux": t(build("build-server-link"), spread=True),
        "windows": t(build("build-windows", ' -DCMAKE_TOOLCHAIN_FILE="$SL_TOOLS/windows.cmake"'), MINGW, spread=True),
        "linux-arm64": t(build("build-arm64", ' -DCMAKE_TOOLCHAIN_FILE="$SL_TOOLS/arm64.cmake"'), CROSS, spread=True),
        "mac": t("brew install cmake || true\ncmake -S . -B build-mac -DCMAKE_BUILD_TYPE=Release && cmake --build build-mac -j4")}


def _meson(p):
    def build(folder, more=""):
        return f"[ -d {folder} ] || meson setup {folder} --buildtype=release{more}\nmeson compile -C {folder} -j \"$JOBS\""
    return "Meson", {
        "linux": t(build("build-server-link"), spread=True),
        "windows": t(build("build-windows", ' --cross-file "$SL_TOOLS/windows.ini"'), MINGW, spread=True),
        "linux-arm64": t(build("build-arm64", ' --cross-file "$SL_TOOLS/arm64.ini"'), CROSS, spread=True),
        "mac": t("brew install meson\nmeson setup build-mac --buildtype=release && meson compile -C build-mac")}


def _make(p, first=""):
    # (./configure takes the other machine by name; a plain Makefile mostly listens to CC and CXX)
    if first:
        win, arm = f"{first} --host={WIN} && make {JOBS}", f"{first} --host={ARM} && make {JOBS}"
    else:
        win, arm = (f"make {JOBS} CC={x}-gcc CXX={x}-g++ AR={x}-ar" for x in (WIN, ARM))
        win += ' OS=Windows_NT LDFLAGS="-static"'
    first += " && " if first else ""
    return "Make" if not first else "Configure", {
        "linux": t(f"{first}make {JOBS}", spread=True), "windows": t(win, MINGW, spread=True), "linux-arm64": t(arm, CROSS, spread=True),
        "mac": t(f"{first}make -j4")}


def _rust(p):
    if p.has("src-tauri", "tauri.conf.json"):
        return _node(p)
    text = p.read("Cargo.toml") + p.every("/Cargo.toml")
    packages = "libssl-dev pkg-config"
    if re.search(r"\b(bevy|winit|eframe|iced|cpal|gtk4?|wgpu|minifb)\b", text):
        packages += " libasound2-dev libudev-dev libwayland-dev libxkbcommon-dev libgtk-3-dev libx11-dev"
    return "Rust", {
        "linux": t("cargo build --release", packages, ["rust"]),
        "windows": t("cargo build --release --target x86_64-pc-windows-gnu", MINGW, ["rust:x86_64-pc-windows-gnu"]),
        "linux-arm64": t("cargo build --release --target aarch64-unknown-linux-gnu", CROSS, ["rust:aarch64-unknown-linux-gnu"]),
        "web": t("cargo build --release --target wasm32-unknown-unknown", "", ["rust:wasm32-unknown-unknown"]),
        "mac": t("cargo build --release")}


def _go(p):
    def build(system, arch="amd64"):
        return f"mkdir -p out && CGO_ENABLED=0 GOOS={system} GOARCH={arch} go build -o out/ ./..."
    return "Go", {"linux": t("mkdir -p out && go build -o out/ ./...", "golang", ["go"]), "windows": t(build("windows"), "golang", ["go"]),
                  "linux-arm64": t(build("linux", "arm64"), "golang", ["go"]), "mac": t("mkdir -p out && go build -o out/ ./...")}


def _gradle(p):
    text = p.every(".gradle", ".kts", ".toml", "gradle.properties")
    w = "chmod +x gradlew && ./gradlew" if p.has("gradlew") else "gradle"
    tools = ["java", *([] if p.has("gradlew") else ["gradle"])]
    android = re.search(r"com\.android\.(application|library)|androidApplication|android-application", text)
    if android:
        # (a debug build is signed with a key made on the spot, so it can be installed; the store's version needs the person's own key)
        out = {"android": t(f"{w} assembleDebug", "", ["java", "android", *tools[1:]])}
        if re.search(r"kotlin\W+multiplatform|compose\.desktop", text):
            out["linux"] = t(f"{w} assemble", "", ["java", "android", *tools[1:]])
        if p.has("iosApp", "ios"):
            out["ios"] = _xcode(p, "iosApp" if p.has("iosApp") else "ios")
        return "Android", out
    mod = re.search(r"fabric-loom|fabricmc|ornithe|neoforge|minecraftforge|architectury|paperweight|spigotmc|papermc|stonecutter|legacy-looming", text, re.I)
    # (Java runs the same everywhere: a .jar made on Linux is the one for Windows and Mac too)
    many = bool(re.search(r"stonecutter|preprocess|multiversion", text, re.I))
    return "Minecraft mod" if mod else "Gradle", {"linux": t(f"{w} build", "", tools, versions=many)}


def _maven(p):
    return "Maven", {"linux": t("mvn -B package", "maven", ["java"])}


def _node(p):
    try:
        d = json.loads(p.read("package.json") or "{}")
    except ValueError:
        d = {}
    d = d if isinstance(d, dict) else {}
    needs = {**(d.get("dependencies") or {}), **(d.get("devDependencies") or {})}
    scripts = d.get("scripts") or {}
    pm = "pnpm" if p.has("pnpm-lock.yaml") else "yarn" if p.has("yarn.lock") else "npm"
    install = f"{pm} install" if d else "true"
    run = f"\n{pm} run build" if "build" in scripts else ""
    x = {"npm": "npx --yes", "pnpm": "pnpm exec", "yarn": "yarn run"}[pm]
    tools = ["node"]
    native = "build-essential python3"
    if p.has("src-tauri", "tauri.conf.json"):
        tauri = "libwebkit2gtk-4.1-dev libgtk-3-dev librsvg2-dev libayatana-appindicator3-dev libssl-dev patchelf file"
        cli = f"{x} tauri" if d and "@tauri-apps/cli" in needs else "npx --yes @tauri-apps/cli@latest"
        return "Tauri", {
            "linux": t(f"{install}\n{cli} build --bundles deb,rpm", tauri, ["rust", "node"]),
            "windows": t(f"{install}\n{cli} build --target x86_64-pc-windows-gnu --bundles nsis", f"{MINGW} nsis", ["rust:x86_64-pc-windows-gnu", "node"]),
            "mac": t(f"{install}\n{cli} build")}
    if "electron" in needs:
        def pack(what):
            return f"{install}{run}\n{x} electron-builder {what} --publish never"
        return "Electron", {"linux": t(pack("--linux"), f"{native} rpm libarchive-tools", tools), "windows": t(pack("--win --x64"), native, [*tools, "wine"]),
                            "linux-arm64": t(pack("--linux --arm64"), f"{native} rpm libarchive-tools", tools),
                            "mac": t("export CSC_IDENTITY_AUTO_DISCOVERY=false\n" + pack("--mac"))}
    phone = "expo" in needs or "react-native" in needs or "@capacitor/core" in needs
    if phone:
        name = "Expo" if "expo" in needs else "React Native" if "react-native" in needs else "Capacitor"
        ready = {"Expo": lambda s: f"\nCI=1 npx --yes expo prebuild --platform {s} --no-install",
                 "Capacitor": lambda s: f"{run}\n[ -d {s} ] || npx --yes cap add {s}\nnpx --yes cap sync {s}"}.get(name, lambda s: "")
        what = "assembleRelease" if name != "Capacitor" else "assembleDebug"   # (their release builds are signed with the debug key)
        return name, {
            "android": t(f"{install}{ready('android')}\ncd android && chmod +x gradlew && ./gradlew {what}", native, ["node", "java", "android"]),
            "ios": t(f"{install}{ready('ios')}\n{_xcode(p, 'ios')['command']}"), **({"web": t(install + run, native, tools)} if run else {})}
    if not d:
        return None
    if run and any(k in needs for k in ("vite", "webpack", "next", "react-scripts", "parcel", "@angular/cli", "astro", "svelte")):
        return "Website", {"web": t(install + run, native, tools)}
    return "Node.js", {"linux": t(install + (run or f"\n{pm} pack"), native, tools)}


def _dotnet(p):
    text = p.every(".csproj", ".fsproj", ".vbproj", ".props")
    versions = re.findall(r"net(\d+\.0)", text)
    tools = [f"dotnet:{v}" for v in sorted(set(versions), key=float)] or ["dotnet"]
    windows = re.search(r"-windows|UseWPF|UseWindowsForms|WinExe", text)
    library = text and not re.search(r"<OutputType>\s*(Win)?Exe|Sdk\.Web|Microsoft\.NET\.Sdk\.Worker", text)
    what = p.has("*.sln", "*.slnx", "*.csproj", "*.fsproj", "*.vbproj", "*/*.csproj", "*/*.fsproj")

    def publish(rid):
        # (a whole solution can't be published for one system: each of its programs is)
        single = shlex.quote(what) if not what.endswith((".sln", ".slnx")) else '"$f"'
        go = f"dotnet publish {single} -c Release -r {rid} --self-contained -p:PublishSingleFile=true -p:EnableWindowsTargeting=true -o publish/{rid}"
        if what.endswith((".sln", ".slnx")):
            return f"for f in $(grep -rlE --include='*.*proj' '<OutputType>(Win)?Exe|Sdk.Web' .); do {go}/$(basename \"$f\" | sed 's/\\.[a-z]*proj$//') || exit 1; done"
        return go
    if library:
        return ".NET", {"linux": t(f"dotnet build {shlex.quote(what)} -c Release", "libicu-dev", tools)}
    out = {"windows": t(publish("win-x64"), "libicu-dev", tools)}
    if not re.search(r"net\d+\.0-windows|UseWPF|UseWindowsForms", text):
        out.update({"linux": t(publish("linux-x64"), "libicu-dev", tools), "linux-arm64": t(publish("linux-arm64"), "libicu-dev", tools),
                    "mac": t(publish("osx-arm64"))})
    return (".NET for Windows" if windows else ".NET"), out


def _python(p):
    spec = p.has("*.spec") if "Analysis(" in p.read(p.has("*.spec")) else None
    env = "python3 -m venv /tmp/v && . /tmp/v/bin/activate"
    need = " && pip install -r requirements.txt" if p.has("requirements.txt") else ""
    if spec:
        return "Python program", {"linux": t(f"{env} && pip install pyinstaller{need} && pyinstaller --noconfirm {shlex.quote(spec)}", "python3-dev"),
                                  "mac": t(f"{env} && pip install pyinstaller{need} && pyinstaller --noconfirm {shlex.quote(spec)}")}
    return "Python", {"linux": t(f"{env} && pip install build && python -m build", "python3-dev")}


def _zig(p):
    v = re.search(r'minimum_zig_version\s*=\s*"([\d.]+)', p.read("build.zig.zon"))
    tools = ["zig" + (f":{v[1]}" if v else "")]

    def build(target=""):
        return f"zig build -Doptimize=ReleaseSafe{target}"
    return "Zig", {"linux": t(build(), "", tools), "windows": t(build(" -Dtarget=x86_64-windows"), "", tools),
                   "linux-arm64": t(build(" -Dtarget=aarch64-linux"), "", tools), "mac": t("brew install zig\n" + build())}


def _godot(p):
    m = re.search(r'config/features=PackedStringArray\("(\d+\.\d+)"', p.read("project.godot"))
    tools = [f"godot:{m[1] if m else '4'}" + ("-mono" if '"C#"' in p.read("project.godot") else "")]
    return "Godot game", {s: t(f"godot-export {s}", "libfontconfig1", tools) for s in ("linux", "windows", "web")}


def _flutter(p):
    if "sdk: flutter" not in p.read("pubspec.yaml"):
        return "Dart", {"linux": t("mkdir -p out && dart pub get && for f in bin/*.dart; do dart compile exe \"$f\" -o out/$(basename \"$f\" .dart); done", "", ["flutter"])}
    out = {"android": t("flutter build apk --release", "", ["flutter", "java", "android"]), "web": t("flutter build web", "", ["flutter"]),
           "linux": t("flutter build linux --release", "clang libgtk-3-dev liblzma-dev", ["flutter"]),
           "mac": t("flutter build macos --release"), "ios": t("flutter build ios --release --no-codesign\n" + IPA)}
    return "Flutter", {k: v for k, v in out.items() if p.has({"mac": "macos"}.get(k, k))} or out


def _platformio(p):
    return "microcontroller", {"device": t("pio run", "", ["platformio"])}


def _arduino(p):
    return "Arduino", {"device": t(
        # (the folder has to have the main file's name, and a link to it isn't enough)
        's=$(grep -lE "void +setup *\\(" *.ino | head -1); d="$(dirname "$(pwd -P)")/sketch/${s%.ino}" && '
        'rm -rf "$d" && mkdir -p "$d" && cp -a . "$d" && rm -rf "$d/out" && '
        'arduino-cli compile -b "${BOARD:-arduino:avr:uno}" --output-dir out "$d"', "", ["arduino"],
                                   note="For an Arduino Uno. For another board put BOARD=… in front (BOARD=esp32:esp32:esp32).")}


def _deb(p):
    return "Debian package", {"linux": t("dpkg-buildpackage -us -uc -b && mkdir -p out && cp ../*.deb out/", "devscripts fakeroot dpkg-dev debhelper", ["build-dep"],
                                         spread=True)}


def _rpm(p):
    spec = shlex.quote(p.has("*.spec"))
    return "Fedora package", {"linux": t(
        f"contain fedora:latest 'dnf install -y rpm-build rpmdevtools dnf-plugins-core && dnf builddep -y {spec}; mkdir -p out /root/rpmbuild/SOURCES; "
        f"cp -r . /root/rpmbuild/SOURCES/; spectool -g -R {spec}; rpmbuild -ba {spec} && cp -r /root/rpmbuild/RPMS/. /root/rpmbuild/SRPMS/. out/'", "podman")}


def _arch(p):
    return "Arch package", {"linux": t(
        "contain archlinux:base-devel 'pacman -Syu --noconfirm && useradd -m b && echo \"b ALL=(ALL) NOPASSWD: ALL\" >> /etc/sudoers && chown -R b . && "
        "sudo -u b makepkg -s --noconfirm -f && mkdir -p out && cp *.pkg.tar.* out/'", "podman")}


# ---------------------------------------------------------------------- Apple's

# (an app that isn't signed with somebody's Apple account, as the file iPhones take)
IPA = ('app=$(find . -type d -name "*.app" -path "*iphoneos*" | head -1); [ -n "$app" ] && rm -rf ipa && mkdir -p ipa/Payload out && cp -R "$app" ipa/Payload/ && '
       '(cd ipa && zip -qry "../out/$(basename "$app" .app)-unsigned.ipa" Payload) && rm -rf ipa')


def _xcode(p, folder=".", mac=False):
    go = f"cd {shlex.quote(folder)}\n" if folder != "." else ""
    sdk = "macosx" if mac else "iphoneos"
    where = "generic/platform=macOS" if mac else "generic/platform=iOS"
    end = 'mkdir -p out && for a in dd/Build/Products/Release*/*.app; do [ -d "$a" ] && ditto -c -k --keepParent "$a" "out/$(basename "$a").zip"; done; ls out' if mac else IPA
    return t(go + "[ -f project.yml ] && brew install xcodegen && xcodegen\n[ -f Podfile ] && pod install\n"
             'w=$(ls -d *.xcworkspace 2>/dev/null | head -1); if [ -n "$w" ]; then set -- -workspace "$w"; else set -- -project "$(ls -d *.xcodeproj | head -1)"; fi\n'
             's=${SCHEME:-$(xcodebuild "$@" -list -json | python3 -c "import json,sys; d=json.load(sys.stdin); d=d.get(\'workspace\') or d[\'project\']; '
             'n=[s for s in d[\'schemes\'] if not s.startswith(\'Pods\')]; print(d.get(\'name\') if d.get(\'name\') in n else n[0])")}\n'
             f'xcodebuild "$@" -scheme "$s" -configuration Release -sdk {sdk} -destination "{where}" -derivedDataPath dd CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO build || exit 1\n'
             + end)


def _apple(p):
    text = p.every("project.yml", "Package.swift")
    if not p.has("*.xcodeproj", "*.xcworkspace", "project.yml", "Podfile"):
        return "Swift", {"linux": t("contain swift:latest 'swift build -c release'", "podman"), "mac": t("swift build -c release")}
    for n in sorted(p.names):
        if n.endswith(".xcodeproj/project.pbxproj"):
            text += p.read(n)
    out = {}
    if re.search(r"iphoneos|IPHONEOS_DEPLOYMENT_TARGET|platform:\s*iOS|\biOS\b", text) or not text:
        out["ios"] = _xcode(p)
    if re.search(r"SDKROOT = macosx|MACOSX_DEPLOYMENT_TARGET|platform:\s*macOS|\bmacosx\b", text):
        out["mac"] = _xcode(p, mac=True)
    return "Xcode", out or {"ios": _xcode(p)}


def _closed(name):
    def say(p):
        return name, {}
    return say


# (a file that tells, how it's built). The first that fits counts, so the most telling ones come first.
KINDS = (
    (("ProjectSettings/ProjectVersion.txt",), _closed("Unity")), (("*.uproject",), _closed("Unreal Engine")),
    (("project.godot",), _godot), (("pubspec.yaml",), _flutter), (("platformio.ini",), _platformio), (("*.ino",), _arduino),
    (("package.json",), _node), (("gradlew", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"), _gradle), (("pom.xml",), _maven),
    (("debian/control",), _deb), (("PKGBUILD",), _arch),
    (("*.xcodeproj", "*.xcworkspace", "project.yml", "Package.swift"), _apple),
    (("*.sln", "*.slnx", "*.csproj", "*.fsproj", "*.vbproj", "*/*.csproj", "*/*.fsproj"), _dotnet),
    (("Cargo.toml", "src-tauri"), _rust), (("go.mod",), _go), (("build.zig",), _zig), (("CMakeLists.txt",), _cmake), (("meson.build",), _meson),
    (("Kbuild",), lambda p: ("Linux kernel", {"linux": t(f"make defconfig && make {JOBS}", "libelf-dev libssl-dev bc cpio libdw-dev", spread=True)})),
    (("configure",), lambda p: _make(p, "chmod +x configure && ./configure")), (("autogen.sh",), lambda p: _make(p, "sh ./autogen.sh && ./configure")),
    (("configure.ac",), lambda p: _make(p, "autoreconf -fi && ./configure")),
    (("*.pro",), lambda p: ("Qt", {"linux": t(f"qmake6 && make {JOBS}", "qt6-base-dev qt6-tools-dev libgl-dev", spread=True)})),
    (("Makefile", "makefile", "GNUmakefile"), _make),
    (("build.xml",), lambda p: ("Ant", {"linux": t("ant", "ant", ["java"])})), (("build.sbt",), lambda p: ("Scala", {"linux": t("sbt package", "", ["java", "sbt"])})),
    (("pyproject.toml", "setup.py"), _python),
    (("*.spec",), lambda p: _python(p) if "Analysis(" in p.read(p.has("*.spec")) else _rpm(p)),
)
FILES = {n for names, _ in KINDS for n in names if "*" not in n and "/" not in n and n != "src-tauri"}
CLOSED = {"Unity": "Unity projects need Unity's own editor with the person's Unity account: build it there.",
          "Unreal Engine": "Unreal projects need Epic's engine (over 100 GB) with the person's Epic account: build it in the Unreal editor."}


def source(name):
    """One file of C or C++."""
    stem, ending = os.path.splitext(name)
    what, cc = SOURCES[ending]
    n, s = shlex.quote(name), shlex.quote(stem)
    mac = "clang" if cc == "gcc" else "clang++"
    return what, {"linux": t(f"{cc} -O2 {n} -o {s} -lm"), "windows": t(f"{WIN}-{cc} -O2 -static {n} -o {s}.exe -lm", MINGW),
                  "linux-arm64": t(f"{ARM}-{cc} -O2 {n} -o {s} -lm", CROSS), "mac": t(f"{mac} -O2 {n} -o {s} -lm")}


def look(path):
    """(what it is or "", its targets, the likeliest first)"""
    if os.path.isfile(path) and os.path.splitext(path)[1] in SOURCES:
        return source(os.path.basename(path))
    p = Tree(path)
    for names, how in KINDS:
        if p.has(*names) and (found := how(p)):
            what, targets = found
            return what, dict(sorted(targets.items(), key=lambda x: ORDER.index(x[0])))
    return "", {}


def unknown_target(what, targets, asked):
    """Why it can't be built for that, in one plain sentence."""
    if what in CLOSED:
        return CLOSED[what]
    can = " and ".join(NAMES[x] for x in targets) or "nothing by itself: say the command"
    return f"A {what or 'project like this'} can't be built for {NAMES.get(asked, asked)} here. It can for {can}."
