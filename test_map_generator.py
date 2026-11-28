import unittest
from io import BytesIO

import numpy as np
from PIL import Image

from map_generator import LAND, WATER, maska, render_map


class MapGeneratorTests(unittest.TestCase):
    def test_seed_repeats_and_regular_land_stays_off_both_poles(self):
        first = maska("2057", 2048)
        self.assertTrue(np.array_equal(first, maska("2057", 2048)))
        second = maska("2061", 2048)
        self.assertFalse(np.array_equal(first, second))
        for mapa in (first, second):
            self.assertGreater(mapa.mean(), 0.1)
            self.assertFalse(mapa[:61].any())
            self.assertFalse(mapa[-61:].any())

    def test_polar_land_has_water_toward_the_edge_and_toward_the_mainland(self):
        base = maska("2057", 2048)
        for north, south in ((True, False), (False, True), (True, True)):
            with self.subTest(north=north, south=south):
                mapa = maska("2057", 2048, north=north, south=south)
                self.assertFalse(mapa[:14].any())
                self.assertFalse(mapa[-14:].any())
                if north:
                    self.assertTrue(mapa[:200].any())
                    self.assertFalse(mapa[233:244].any())
                else:
                    self.assertTrue(np.array_equal(mapa[:244], base[:244]))
                if south:
                    self.assertTrue(mapa[-200:].any())
                    self.assertFalse(mapa[-244:-233].any())
                else:
                    self.assertTrue(np.array_equal(mapa[-244:], base[-244:]))

    def test_png_stores_selected_native_resolution_and_two_colors(self):
        preview, png = render_map("43", 2048)
        with Image.open(BytesIO(preview)) as img:
            self.assertEqual(img.size, (1280, 640))
        with Image.open(BytesIO(png)) as img:
            self.assertEqual(img.size, (2048, 1024))
            colors = img.convert("RGB").getcolors(2)
            self.assertIsNotNone(colors)
            self.assertEqual({color for _, color in colors}, {LAND, WATER})
