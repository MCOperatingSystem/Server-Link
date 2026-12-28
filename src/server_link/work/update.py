# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs inside a work machine, before a project is built again: brings the copy of last time up to date,
so only what changed is compiled.

  update.py NEW KEPT LIST    files of NEW go to KEPT (NEW is used up); LIST is written for collect.py

A file that's the same keeps its date, a changed one is from now, and one that's gone from the project
goes here too. What the build itself made stays."""

import filecmp
import json
import os
import shutil
import sys


def names(folder):
    for top, dirs, files in os.walk(folder):
        links = [d for d in dirs if os.path.islink(os.path.join(top, d))]
        for n in files + links:
            yield os.path.relpath(os.path.join(top, n), folder)


def same(a, b):
    if os.path.islink(a) or os.path.islink(b):
        return os.path.islink(a) and os.path.islink(b) and os.readlink(a) == os.readlink(b)
    return os.path.isfile(b) and os.stat(a).st_mode == os.stat(b).st_mode and filecmp.cmp(a, b, shallow=False)


new, kept, listed = sys.argv[1:4]
note = kept.rstrip("/") + ".sent.json"
try:
    with open(note) as f:
        before = json.load(f)
except (OSError, ValueError):
    before = []
    shutil.rmtree(kept, ignore_errors=True)   # (nobody knows what's in there)
os.makedirs(kept, exist_ok=True)
sent = sorted(names(new))
if os.path.exists(note):
    os.remove(note)        # (cut off in the middle: the next build starts from nothing)
for n in set(before) - set(sent):
    p = os.path.join(kept, n)
    if os.path.lexists(p) and (os.path.islink(p) or not os.path.isdir(p)):
        os.remove(p)
changed = 0
for n in sent:
    a, b = os.path.join(new, n), os.path.join(kept, n)
    if os.path.lexists(b) and same(a, b):
        continue
    changed += 1
    if os.path.isdir(b) and not os.path.islink(b):
        shutil.rmtree(b)
    elif os.path.lexists(b):
        os.remove(b)
    folder = os.path.dirname(b)
    while folder != kept and not os.path.isdir(folder):    # (a file where there's a folder now)
        if os.path.lexists(folder):
            os.remove(folder)
        folder = os.path.dirname(folder)
    os.makedirs(os.path.dirname(b), exist_ok=True)
    if before and not os.path.islink(a):
        os.utime(a)
    os.rename(a, b)
for top, _, _ in os.walk(new):     # (empty folders count too)
    os.makedirs(os.path.join(kept, os.path.relpath(top, new)), exist_ok=True)
shutil.rmtree(new)
with open(listed, "w") as f:
    json.dump({n: os.lstat(os.path.join(kept, n)).st_mtime_ns for n in sent}, f)
with open(note, "w") as f:
    json.dump(sent, f)
print(f"{changed} of {len(sent)} files are new")
