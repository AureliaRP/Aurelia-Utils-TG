from __future__ import annotations

import numpy as np
from PIL import Image

from map_coasts import shirota
from map_details import _rastoyanie


def _pole(rng, shape, rows, cols):
    tile = rng.random((rows, cols + 2), dtype=np.float32)
    tile[:, 0] = tile[:, -2]
    tile[:, -1] = tile[:, 1]
    h, w = shape
    return np.asarray(Image.fromarray(tile).resize((w, h), Image.Resampling.BICUBIC, box=(1, 0, cols + 1, rows)))


def vysoty(rng, land):
    # Горные дуги и гряды затухают к побережью. Шум дробит их на хребты и отроги.
    h, w = land.shape
    y, x = np.indices(land.shape, dtype=np.float32)
    x /= h
    y /= h
    x += .088 * (_pole(rng, land.shape, 9, 18) - .5)
    y += .076 * (_pole(rng, land.shape, 9, 18) - .5)
    base = _pole(rng, land.shape, 10, 21)
    hills = _pole(rng, land.shape, 26, 52)
    crest = 1 - np.abs(_pole(rng, land.shape, 70, 139) * 2 - 1)
    bumps = _pole(rng, land.shape, 149, 293)
    ridges = np.zeros(land.shape, dtype=np.float32)
    centers = np.argwhere(_rastoyanie(land, 18) >= 13)
    for iy, ix in centers[rng.permutation(len(centers))[:22]]:
        dx = (x - ix / h + 1) % 2 - 1
        dy = y - iy / h
        a = rng.uniform(0, 6.3)
        c, s = np.cos(a), np.sin(a)
        u = (dx * c + dy * s) / rng.uniform(.043, .182)
        v = dx * -s + dy * c - rng.uniform(-.038, .038) * u**2 + .018 * (hills - .5)
        ridge = np.exp(-(u**2 + (v / rng.uniform(.008, .041))**2)) * rng.uniform(.50, 1.06)
        np.maximum(ridges, ridge, out=ridges)
    shore = _rastoyanie(land, 95).astype(np.float32) / 95
    rise = 1 - np.exp(-9 * shore)
    z = rise * (.043 + .20 * shore**.70 + .14 * base + .085 * hills + .043 * (bumps - .48)
                + ridges * (.29 + .39 * crest + .19 * bumps))
    return np.where(land, z, 0).astype(np.float32)


def doshd(z, land):
    # Влажность по ветру и дождливая наветренная сторона, как в Mapgen4.
    h, w = z.shape
    latitude = np.abs(np.linspace(-1, 1, h))
    supply = .40 + .53 * np.exp(-(latitude / .27)**2) + .38 * np.exp(-((latitude - .61) / .23)**2)

    def vetrom(east):
        prior = w - 1 if east else 0
        cols = range(w) if east else range(w - 1, -1, -1)
        moisture = supply.copy()
        rain = np.zeros(z.shape, dtype=np.float32)
        for _ in range(2):
            for i in cols:
                lift = np.maximum(0, z[:, i] - z[:, prior])
                condens = np.minimum(.63, .005 + lift * 2.3)
                rain[:, i] = moisture * (.16 + condens * 6.2)
                moisture = np.where(land[:, i], moisture * (1 - condens), moisture + .15 * (supply - moisture))
                prior = i
        return rain

    western = ((latitude >= .26) & (latitude <= .75))[:, None]
    return np.where(western, vetrom(True), vetrom(False)) + .085


_LAND = ((0, (132, 163, 113)), (.10, (155, 177, 127)), (.24, (183, 187, 133)),
         (.45, (189, 164, 119)), (.65, (167, 137, 109)), (.84, (196, 178, 156)),
         (1, (245, 238, 224)))
_SEA = ((0, (68, 139, 155)), (.19, (59, 123, 145)), (.45, (49, 106, 133)),
        (.78, (42, 91, 122)), (1, (38, 83, 117)))


def _colors(stops):
    t, rgb = zip(*stops)
    return np.column_stack([np.interp(np.linspace(0, 1, 256), t, channel) for channel in zip(*rgb)]).astype(np.float32)


def _shelf(coast):
    # Евклидово расстояние до шельфовой кромки, с замыканием по долготе.
    limit = 56
    h, w = coast.shape
    rings = np.pad(coast, ((0, 0), (limit, limit)), mode="wrap")
    x = np.arange(-limit, w + limit, dtype=np.int16)
    left = np.maximum.accumulate(np.where(rings, x, -2 * w), axis=1)[:, limit:-limit]
    right = np.minimum.accumulate(np.where(rings, x, 2 * w)[:, ::-1], axis=1)[:, ::-1][:, limit:-limit]
    row = np.minimum(limit, np.minimum(x[limit:-limit] - left, right - x[limit:-limit]))**2
    distance = row.copy()
    for dy in range(1, min(h, limit)):
        np.minimum(distance[dy:], row[:-dy] + dy*dy, out=distance[dy:])
        np.minimum(distance[:-dy], row[dy:] + dy*dy, out=distance[:-dy])
    return 1 - np.exp(-.125 * np.sqrt(distance.astype(np.float32)))


def atlas(mapa, bereg, shelf, z, rain, north, south):
    w, h = mapa.size
    lat = np.linspace(0, 1, len(z))
    rows = np.interp(lat, shirota(lat, north, south), np.arange(len(z)))
    i = rows.astype(int)
    j = np.minimum(i + 1, len(z) - 1)
    f = (rows - i).astype(np.float32)[:, None]
    z = z[i] * (1 - f) + z[j] * f
    rain = rain[i] * (1 - f) + rain[j] * f
    # Ледовые купола помещаются в маску полярных берегов на той же проекции.
    ice = (north & (lat < .205)) | (south & (lat > .794))
    snow = np.clip((np.abs(lat - .5) - .31) * 4.2, 0, 1)
    z = np.where(ice[:, None], snow[:, None] * .42 + .25 * z, z)
    depth = _shelf(shelf)
    slope_y = np.gradient(z, axis=0)
    slope_x = (np.roll(z, -1, axis=1) - np.roll(z, 1, axis=1)) / 2
    light = np.clip(1 + (slope_y + slope_x * .74) * 3.0, .62, 1.3)
    fields = [Image.fromarray(a.astype(np.float32)) for a in (z, rain, depth, light)]
    land, sea = _colors(_LAND), _colors(_SEA)
    out = Image.new("RGB", (w, h))
    for top in range(0, h, 128):
        bottom = min(h, top + 128)
        relief, wet, ocean, sun = (
            np.asarray(field.resize((w, bottom - top), Image.Resampling.BICUBIC,
                                    box=(0, top * field.height / h, field.width, bottom * field.height / h)))
            for field in fields
        )
        ice_band = np.interp(np.arange(top, bottom) / h, lat, snow).astype(np.float32)[:, None]
        polar = np.interp(np.arange(top, bottom) / h, lat, ice)[:, None] * .94
        rgb = land[(np.clip(relief, 0, 1) * 255).astype(np.uint8)]
        dryness = np.clip(.62 - wet * 3.6, 0, .72) * np.clip(1 - relief * 2.0, 0, 1)
        rgb += dryness[:, :, None] * np.array((30, 12, -16), dtype=np.float32)
        frost = np.maximum(np.maximum(polar, ice_band * .82), np.clip((relief - .71) * 3.5, 0, 1))[:, :, None]
        rgb *= 1 - frost
        rgb += frost * np.array((236, 240, 235), dtype=np.float32)
        rgb *= sun[:, :, None]
        stripe = (0, top, w, bottom)
        open_sea = np.asarray(bereg.crop(stripe)) == 0
        rgb[open_sea] = sea[(np.clip(ocean[open_sea], 0, 1) * 255).astype(np.uint8)]
        inland = ~open_sea & (np.asarray(mapa.crop(stripe)) == 0)
        rgb[inland] = (53, 120, 147)
        out.paste(Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8)), (0, top))
    return out
