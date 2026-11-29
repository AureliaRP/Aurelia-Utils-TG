import unittest
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw

from map_coasts import kontury, land_mask
from map_details import details
from map_generator import LAND, MAX_ISLANDS, MAX_LAKES, WATER, MapCounts, maska, render_map


class MapGeneratorTests(unittest.TestCase):
    def test_maximum_details_fit_on_a_map_with_one_continent(self):
        chart = land_mask(kontury(2057, 1), 640)
        islands, lakes = details(2057, chart, islands=MAX_ISLANDS, lakes=MAX_LAKES)
        self.assertEqual((len(islands), len(lakes)), (1440, 630))

    def test_seed_repeats_and_regular_land_stays_off_both_poles(self):
        first = maska("2057", 2048)
        self.assertTrue(np.array_equal(first, maska("2057", 2048)))
        second = maska("2061", 2048)
        self.assertFalse(np.array_equal(first, second))
        for mapa in (first, second):
            self.assertGreater(mapa.mean(), 0.1)
            self.assertFalse(mapa[:61].any())
            self.assertFalse(mapa[-61:].any())

    def test_selected_poles_join_the_edge_and_stay_apart_from_mainland(self):
        base = maska("2057", 2048)
        for north, south in ((True, False), (False, True), (True, True)):
            with self.subTest(north=north, south=south):
                mapa = maska("2057", 2048, north=north, south=south)
                if north:
                    self.assertTrue(mapa[0].all())
                    self.assertFalse(mapa[207:225].any())
                    self.assertGreater(np.count_nonzero(mapa[65] != mapa[132]), 100)
                else:
                    self.assertTrue(np.array_equal(mapa[:244], base[:244]))
                if south:
                    self.assertTrue(mapa[-1].all())
                    self.assertFalse(mapa[-225:-207].any())
                    self.assertGreater(np.count_nonzero(mapa[-65] != mapa[-132]), 100)
                else:
                    self.assertTrue(np.array_equal(mapa[-244:], base[-244:]))

    def test_world_has_inland_lakes_and_detached_islands(self):
        img = Image.fromarray(maska("808", 2048)[::4, ::4].copy())
        w, h = img.size
        # Помечаем воду, доступную с кромки, остальная вода лежит внутри суши.
        for x, y in [(0, 0)] + [(edge, y) for edge in (0, w - 1) for y in range(h)]:
            if img.getpixel((x, y)) == 0:
                ImageDraw.floodfill(img, (x, y), 2)
        a = np.array(img)
        self.assertGreater(np.count_nonzero(a == 0), 180)
        islands = 0
        for y, x in np.argwhere(a == 1):
            if img.getpixel((int(x), int(y))) == 1:
                ImageDraw.floodfill(img, (int(x), int(y)), 3)
                islands += 1
        self.assertGreater(islands, 25)

    def test_png_stores_selected_native_resolution_and_two_colors(self):
        preview, png = render_map("43", 2048)
        with Image.open(BytesIO(preview)) as img:
            self.assertEqual(img.size, (1280, 640))
        with Image.open(BytesIO(png)) as img:
            self.assertEqual(img.size, (2048, 1024))
            colors = img.convert("RGB").getcolors(2)
            self.assertIsNotNone(colors)
            self.assertEqual({color for _, color in colors}, {LAND, WATER})

    def test_rivers_cut_land_and_leave_polar_edges_untouched(self):
        base = maska("2057", 2048, north=True, south=True)
        wet = maska("2057", 2048, north=True, south=True, rivers=True)
        self.assertTrue((wet <= base).all())
        self.assertGreater(np.count_nonzero(wet != base), 200)
        self.assertTrue(np.array_equal(wet[:210], base[:210]))
        self.assertTrue(np.array_equal(wet[-210:], base[-210:]))

    def test_map_counts_control_each_kind_of_geography(self):
        base = maska("2057", 2048, counts=MapCounts(3, 0, 0))
        continents = maska("2057", 2048, counts=MapCounts(5, 0, 0))
        islands = maska("2057", 2048, counts=MapCounts(3, 30, 0))
        lakes = maska("2057", 2048, counts=MapCounts(3, 0, 10))
        self.assertFalse(np.array_equal(base, continents))
        self.assertTrue((islands >= base).all())
        self.assertTrue((lakes <= base).all())
        self.assertGreater(np.count_nonzero(islands != base), 100)
        self.assertGreater(np.count_nonzero(lakes != base), 100)
