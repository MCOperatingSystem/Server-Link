#!/usr/bin/python3
"""What Server Link does differently on a Mac, on a real one (GitHub's)."""

import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from server_link import discovery, osdep  # noqa: E402
from server_link.media import catalog  # noqa: E402
from server_link.node import speech  # noqa: E402


@unittest.skipUnless(sys.platform == "darwin", "needs a Mac")
class Mac(unittest.TestCase):
    def test_speech(self):
        voices = speech.voices()
        self.assertGreater(len(voices), 2, voices)
        pcm = speech.synthesize("Hello from this computer", voices[1][0])
        self.assertGreater(len(pcm), speech.TTS_RATE)  # (half a second)
        self.assertGreater(max(pcm), 0)

    def test_clipboard(self):
        osdep.clipboard_set("Žltý kôň €")
        self.assertEqual(osdep.clipboard_get(), "Žltý kôň €")

    def test_the_computer(self):
        total, free = osdep.mac_memory()
        self.assertTrue(1 << 30 < free < total, (total, free))
        self.assertAlmostEqual(osdep.total_ram_gb(), total / 1024 ** 3)
        self.assertIn("en0", osdep.mac_ports())
        kinds = {a.name: a.kind for a in discovery.adapters()}
        self.assertTrue(kinds and set(kinds.values()) <= {"wifi", "wired", "cable"}, kinds)
        print(osdep.mac_ports(), kinds, catalog.microphones(), catalog.cameras())

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_ffmpeg_has_what_the_nodes_need(self):
        said = subprocess.run(["ffmpeg", "-hide_banner", "-devices"], capture_output=True, text=True).stdout
        for device in ("avfoundation", "audiotoolbox"):
            self.assertIn(device, said)
        name, extra = catalog.video_encoder()
        self.assertIn(name, ("h264_videotoolbox", "libx264"))
        for node in ("mic", "camera", "screen"):
            self.assertEqual(catalog.NODES[node]["src"]({})["args"][:2], ["-f", "avfoundation"])


if __name__ == "__main__":
    unittest.main()
