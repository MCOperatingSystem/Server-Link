# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs inside a work machine, around a build: what did it make?

  collect.py before FOLDER LIST       notes what's there
  collect.py after FOLDER LIST DEST   copies what's new to DEST: the programs, libraries and packages,
                                      or, when there's nothing like that, every new file"""

import json
import os
import shutil
import sys

SKIP = {".git", "CMakeFiles", "node_modules", ".gradle", "deps", "incremental", ".fingerprint", "meson-private", "meson-info",
        "__pycache__", ".venv", ".cache", "tmp", "caches", "autom4te.cache", ".deps"}
MADE = (".so", ".a", ".jar", ".deb", ".rpm", ".exe", ".dll", ".apk", ".aab", ".whl", ".appimage", ".zst", ".xz", ".gz", ".zip", ".pdf",
        ".wasm", ".iso", ".img", ".bin", ".elf", ".hex", ".uf2", ".ko", ".ipa", ".dmg", ".pck",
        ".msi", ".crate", ".nupkg")


def files(folder):
    out = {}
    for top, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP and not d.endswith(".p")]
        for n in names:
            p = os.path.join(top, n)
            try:
                out[os.path.relpath(p, folder)] = os.lstat(p).st_mtime_ns
            except OSError:
                pass
    return out


def product(path):
    name = os.path.basename(path).lower()
    if name.endswith(MADE) or ".so." in name or name == "bzimage":
        return True
    if name.endswith((".o", ".lo", ".obj", ".rmeta", ".rlib")) or not os.path.isfile(path):
        return False
    with open(path, "rb") as f:
        head = f.read(4)
    # (programs for Linux and Mac have no ending)
    return head in (b"\x7fELF", b"\xcf\xfa\xed\xfe") or head == b"\xca\xfe\xba\xbe" and not name.endswith(".class")


what, folder, listed = sys.argv[1:4]
if what == "before":
    with open(listed, "w") as f:
        json.dump(files(folder), f)
else:
    with open(listed) as f:
        old = json.load(f)
    new = [p for p, t in files(folder).items() if old.get(p) != t]
    good = [p for p in new if product(os.path.join(folder, p))] or [p for p in new if not p.endswith((".o", ".d", ".lo"))]
    os.makedirs(sys.argv[4], exist_ok=True)
    for p in good:
        dest = os.path.join(sys.argv[4], p)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            shutil.copy2(os.path.join(folder, p), dest, follow_symlinks=os.path.islink(os.path.join(folder, p)) and
                         not os.path.exists(os.path.join(folder, os.path.dirname(p), os.readlink(os.path.join(folder, p)))))
        except OSError as e:
            print(f"{p}: {e}")
    print(f"{len(good)} files made")
