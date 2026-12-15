"""Unit tests for issue #1: start-up sync without audible gaps or jumps.

- small corrections are absorbed gradually (single frames added/dropped)
- large corrections wait for a quiet moment, else apply after a deadline with fades
- the release lead is learned per device and only ever lowered

    python3 -m unittest tests.test_sync_corrections -v
"""

import array
import math
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "service.sendspin", "resources", "lib"))
sys.path.insert(0, os.path.join(HERE, "fakekodi"))

from sendspin.audio import AudioFormat, AudioPipeline  # noqa: E402

FMT = AudioFormat(44100, 2, 16)
FRAME = FMT.frame_bytes
BLOCK_FRAMES = 882  # 20 ms


def tone(amp, frames=BLOCK_FRAMES):
    return array.array("h", [int(amp * math.sin(i / 5)) for i in range(frames) for _ in (0, 1)]).tobytes()


LOUD, QUIET = tone(12000), tone(100)


def pipeline():
    p = AudioPipeline(clock=None, lead_ms=3000)
    p.fmt = FMT
    return p


def frames_changed(p, block, max_blocks=10000):
    """Feed ``block`` until no correction is pending; return (frames added (+) / dropped (-), blocks)."""
    total = blocks = 0
    while p.adjust_pending and blocks < max_blocks:
        total += (len(p._apply_adjust(block)) - len(block)) // FRAME
        blocks += 1
    return total, blocks


class GradualCorrection(unittest.TestCase):
    def test_small_insert_is_spread_and_exact(self):
        p = pipeline()
        p.adjust_output(-169_000)  # Kodi early by 169 ms: add that much audio
        added, blocks = frames_changed(p, LOUD)
        self.assertEqual(added, FMT.bytes_for_us(169_000) // FRAME)
        # at 0.5 % per block the change must be spread over many blocks, never a gap
        self.assertGreater(blocks, 1000)

    def test_small_drop_is_spread_and_exact(self):
        p = pipeline()
        p.adjust_output(120_000)
        dropped, blocks = frames_changed(p, LOUD)
        self.assertEqual(dropped, -(FMT.bytes_for_us(120_000) // FRAME))
        self.assertGreater(blocks, 1000)

    def test_slew_never_creates_a_jump(self):
        p = pipeline()
        p.adjust_output(-100_000)
        out = array.array("h")
        out.frombytes(p._apply_adjust(LOUD))
        src = array.array("h")
        src.frombytes(LOUD)
        jump = max(abs(out[i + 2] - out[i]) for i in range(0, len(out) - 2, 2))
        ref = max(abs(src[i + 2] - src[i]) for i in range(0, len(src) - 2, 2))
        self.assertLessEqual(jump, ref)
        self.assertFalse(any(out[i] == 0 and out[i + 2] == 0 and out[i + 4] == 0
                             for i in range(0, len(out) - 4, 2) if abs(src[min(i, len(src) - 1)]) > 1000),
                         "no runs of silence inside loud audio")


class LargeCorrection(unittest.TestCase):
    def test_waits_for_quiet_moment(self):
        p = pipeline()
        p.adjust_output(-700_000)
        self.assertEqual(len(p._apply_adjust(LOUD)), len(LOUD), "loud audio passes untouched")
        self.assertTrue(p.adjust_pending)
        out = p._apply_adjust(QUIET)
        self.assertEqual((len(out) - len(QUIET)) // FRAME, FMT.bytes_for_us(700_000) // FRAME)
        self.assertFalse(p.adjust_pending)

    def test_deadline_applies_with_fades(self):
        p = pipeline()
        p.adjust_output(-700_000)
        p._pending_deadline = time.monotonic() - 1
        out = array.array("h")
        out.frombytes(p._apply_adjust(LOUD))
        tail = out[(BLOCK_FRAMES - 1) * 2:(BLOCK_FRAMES) * 2]  # last audio frame before the silence
        self.assertEqual(list(tail), [0, 0], "faded out to zero before the gap")
        nxt = array.array("h")
        nxt.frombytes(p._apply_adjust(LOUD))
        self.assertEqual(nxt[0], 0, "next audio fades in from zero")

    def test_large_drop_total_is_exact(self):
        p = pipeline()
        p.adjust_output(500_000)
        p._pending_deadline = time.monotonic() - 1
        dropped, _ = frames_changed(p, LOUD)
        self.assertEqual(dropped, -(FMT.bytes_for_us(500_000) // FRAME))

    def test_new_stream_discards_pending(self):
        p = pipeline()
        p.adjust_output(-700_000)
        p.fmt = None
        p.start(FMT)
        self.assertFalse(p.adjust_pending)


class LearnedLead(unittest.TestCase):
    def test_next_lead_applies_on_new_stream_and_is_clamped(self):
        p = pipeline()
        p.next_lead_us = 2_200_000
        p.start(FMT)
        self.assertEqual(p.lead_us, 2_200_000)
        p.next_lead_us = 9_000_000  # never above the configured / advertised lead
        p.end()
        p.start(AudioFormat(48000, 2, 16))
        self.assertEqual(p.lead_us, p.base_lead_us)
        self.assertEqual(p.base_lead_us, 3_000_000)

    def test_start_lead_learns_lowers_only_and_persists(self):
        tmp = tempfile.mkdtemp()
        try:
            import xbmcaddon
            orig = xbmcaddon.Addon.getAddonInfo
            xbmcaddon.Addon.getAddonInfo = lambda self, key: tmp + "/" if key == "profile" else orig(self, key)
            import importlib
            import kodi_bridge
            importlib.reload(kodi_bridge)
            lead = kodi_bridge.StartLead(3000)
            lead.learn(-720)  # Kodi early: needs less lead (full step for big errors)
            self.assertAlmostEqual(lead.offset_ms, -720)
            lead.learn(-40)  # small residuals move it half way
            self.assertAlmostEqual(lead.offset_ms, -740)
            lead.learn(+5000)  # a late box can never raise the lead above the configured value
            self.assertEqual(lead.offset_ms, 0.0)
            lead.learn(-600)
            again = kodi_bridge.StartLead(3000)  # survives a restart
            self.assertAlmostEqual(again.offset_ms, -600)
            self.assertEqual(kodi_bridge.StartLead(2000).offset_ms, 0.0, "stored per configured lead")
        finally:
            xbmcaddon.Addon.getAddonInfo = orig
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
