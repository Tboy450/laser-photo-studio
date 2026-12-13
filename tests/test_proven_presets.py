"""Black tin #21 and kraft tag presets match the recorded runs they come from (December 7 and 9, 2026)."""
import unittest

from lps import presets


def builtin(key):
    return next(m for m in presets.BUILTIN if m.key == key)


class ProvenPresets(unittest.TestCase):
    def test_black_tin_matches_four_tin_run(self):
        m = builtin("black-tin-red-hill-21")
        self.assertEqual(m.badge, "PROVEN")
        self.assertEqual((m.style, m.power, m.feed, m.pitch, m.passes, m.interlace, m.scan_direction, m.row_feed),
                         ("floyd", 1000, 250, 0.1, 1, 1, "forward", 6000))
        self.assertFalse(m.thin_pass)
        self.assertFalse(m.negative)
        self.assertEqual(m.piece, "tin51face")
        self.assertIn(m.piece, presets.PIECES)

    def test_kraft_matches_badge_run(self):
        m = builtin("kraft-tag-borax-20")
        self.assertEqual(m.badge, "PROVEN")
        self.assertEqual((m.style, m.power, m.feed, m.pitch, m.passes, m.interlace),
                         ("floyd", 200, 6000, 0.15, 1, 1))
        self.assertEqual(m.piece, "kraft-tag")
        tag = presets.PIECES["kraft-tag"]
        # Same size and zero as the December 9 roster and badge jobs ("Kraft tag, usable face").
        self.assertEqual((tag["shape"], tag["w"], tag["h"], tag["origin"], tuple(tag["margins"])),
                         ("rect", 55.5625, 55.5625, "center", (0.0, 0.0, 0.0, 0.0)))
        saved = dict(name="Kraft tag, usable face", shape="rect", w=55.5625, h=55.5625, origin="center",
                     margins=[0, 0, 0, 0], keepouts=[])
        self.assertEqual(presets.matching_piece_key(dict(saved, corner=0.0)), "kraft-tag")

    def test_no_wrong_row_spacing_note(self):
        for key in presets.PROVEN_AT_STORED_PITCH:
            self.assertFalse(any("Proven at 0.10 mm rows" in n for n in builtin(key).notes), key)
        self.assertTrue(any("Proven at 0.10 mm rows" in n for n in builtin("pine-layers").notes))

    def test_keys_unique_and_listed(self):
        keys = [m.key for m in presets.BUILTIN]
        self.assertEqual(len(keys), len(set(keys)))
        listed = [m.key for m in presets.load_materials()]
        self.assertIn("black-tin-red-hill-21", listed)
        self.assertIn("kraft-tag-borax-20", listed)


if __name__ == "__main__":
    unittest.main()
