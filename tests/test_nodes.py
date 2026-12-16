# SPDX-License-Identifier: GPL-3.0-or-later
"""Every sound and video node: wired between test sources and file outputs, its ffmpeg
run starts and keeps running (so its filter text is right on this ffmpeg)."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
os.environ["SERVER_LINK_SOFTWARE_VIDEO"] = "1"

from server_link.media import catalog, compile as comp  # noqa: E402


def node(t, **p):
    return {"type": t, "x": 0, "y": 0, "props": {k: str(v) for k, v in p.items()}}


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class NodesTest(unittest.TestCase):
    def test_every_filter_runs(self):
        tmp = tempfile.mkdtemp(prefix="server-link-nodes-")
        logo = os.path.join(tmp, "logo.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=red@0.5:s=200x100,format=rgba",
                        "-frames:v", "1", logo], check=True)
        failed = []
        try:
            for t, spec in catalog.NODES.items():
                if not spec.get("flt"):
                    continue
                nodes, links = {"f": node(t, path=logo) if t == "overlay" else node(t)}, []
                for i, (_, k) in enumerate(spec["ins"]):
                    if k in ("audio", "video"):
                        nodes[f"s{i}"] = node("tone", freq=300 + 100 * i) if k == "audio" else node("picture", size="480")
                        links.append([f"s{i}", "f", 0, i])
                for p, (_, k) in enumerate(spec["outs"]):
                    nodes[f"o{p}"] = node("save", folder=tmp, format="wav") if k == "audio" else node("recorder", folder=tmp)
                    links.append(["f", f"o{p}", p, 0])
                problems = {}
                jobs = comp.compile_setup({"nodes": nodes, "links": links}, {}, tmp, {}, problems)
                if len(jobs) != 1:
                    failed.append(f"{t}: {problems}")
                    continue
                proc = subprocess.Popen(jobs[0].argv, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
                time.sleep(1.5)
                if proc.poll() is not None:
                    failed.append(f"{t}: {proc.stderr.read().decode(errors='replace')[-400:]}")
                else:
                    proc.terminate()
                    proc.wait()
                proc.stderr.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(failed, [])


if __name__ == "__main__":
    unittest.main()
