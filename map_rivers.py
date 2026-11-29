from __future__ import annotations

from heapq import heapify, heappop, heappush

import numpy as np
from PIL import ImageDraw

from map_coasts import shirota
from map_details import _rastoyanie


def _sosedi(p, w, h):
    y, x = divmod(p, w)
    left, right = (x - 1) % w, (x + 1) % w
    base = y * w
    diagonal = right if y % 2 else left
    yield base + left
    yield base + right
    if y:
        yield base - w + x
        yield base - w + diagonal
    if y + 1 < h:
        yield base + w + x
        yield base + w + diagonal


def reki(seed, land, lakes, z, rain, count=None):
    h, w = land.shape
    rng = np.random.default_rng(seed ^ 0x54B7)
    distance = _rastoyanie(land, 85)
    elev = np.where(lakes, z * .48, z).ravel().tolist()
    coast = distance == 1
    water = (~land).ravel().tolist()
    # Priority-Flood раздает каждому участку сток в ближайшую открытую долину.
    parent = [-1] * (w * h)
    seen = water[:]
    heap = []
    for p in np.flatnonzero(coast):
        p = int(p)
        wet = [i for i in _sosedi(p, w, h) if water[i]]
        if wet:
            parent[p] = wet[int(rng.integers(len(wet)))]
            seen[p] = True
            heap.append((elev[p], p))
    heapify(heap)
    order = []
    while heap:
        z, p = heappop(heap)
        order.append(p)
        for q in _sosedi(p, w, h):
            if seen[q]:
                continue
            seen[q] = True
            parent[q] = p
            heappush(heap, (max(elev[q], z + .000045), q))

    area = (rain.ravel() * 3.8 + .30).tolist()
    for p in reversed(order):
        q = parent[p]
        area[q] += area[p]

    outlets = _ustya(order, parent, water, area, w, count)
    if not outlets:
        return []
    streams = []
    basin = [-1] * (h * w)
    for p in order:
        q = parent[p]
        mouth = p if water[q] else basin[q]
        basin[p] = mouth
        if mouth in outlets and area[p] >= outlets[mouth]:
            streams.append(p)
    upstream = [0] * (h * w)
    for p in streams:
        upstream[parent[p]] += 1

    paths = []
    phases = rng.uniform(0, 2 * np.pi, 4)
    for p in streams:
        if upstream[p] == 1:
            continue
        threshold = outlets[basin[p]]
        xy = []
        q = p
        while True:
            y, x = divmod(q, w)
            xy.append(((x + .31 + .50 * (y % 2)) / h, (y + .5) / h))
            q = parent[q]
            if water[q] or upstream[q] != 1:
                y, x = divmod(q, w)
                offset = .50 if water[q] else .31 + .50 * (y % 2)
                xy.append(((x + offset) / h, (y + .5) / h))
                break
        if len(xy) > 2 or upstream[p] >= 2 or area[p] >= threshold * 1.6:
            paths.append((p, q, _izgiby(np.asarray(xy), distance, phases), area[p] / threshold))
    return _soedinit(paths, upstream, area)


def _ustya(order, parent, water, area, w, count):
    h = len(water) // w
    depth = [0] * (w * h)
    for p in reversed(order):
        q = parent[p]
        depth[q] = max(depth[q], depth[p] + 1)
    minimum = 27 if count is None else 7
    mouths = sorted((p for p in order if water[parent[p]] and depth[p] >= 5 and area[p] >= minimum),
                    key=area.__getitem__, reverse=True)
    amount = 32 if count is None else count
    if amount == 0:
        return {}
    gap2 = max(3, w // 91)**2
    chosen = {}
    coords = []
    skipped = []
    for p in mouths:
        y, x = divmod(p, w)
        if any(min(abs(x - cx), w - abs(x - cx))**2 + (y - cy)**2 < gap2 for cx, cy in coords):
            skipped.append(p)
            continue
        chosen[p] = max(4, min(40, area[p] / 6))
        coords.append((x, y))
        if len(chosen) == amount:
            return chosen
    chosen.update((p, max(4, min(40, area[p] / 6))) for p in skipped[:amount - len(chosen)])
    return chosen


def _smooth(coords):
    for _ in range(2):
        a, b = coords[:-1], coords[1:]
        mids = np.stack((a * .75 + b * .25, a * .25 + b * .75), axis=1).reshape(-1, 2)
        coords = np.vstack((coords[0], mids, coords[-1]))
    return coords


def _izgiby(coords, distance, phases):
    coords[:, 0] = np.unwrap(coords[:, 0] * np.pi) / np.pi
    # Соседние русла изгибаются одним непрерывным полем.
    h, w = distance.shape
    x, y = coords.T
    i = np.clip((y * h).astype(int), 0, h - 1)
    j = (x % 2 * h).astype(int) % w
    inset = np.maximum(0, distance[i, j].astype(float) - 1)
    scale = np.minimum(.0071, inset / h * .30)
    a, b, c, d = phases
    dx = .65 * np.sin(np.pi * (13*x + 9*y) + a) + .35 * np.sin(np.pi * (25*x - 17*y) + b)
    dy = .65 * np.sin(np.pi * (8*x - 14*y) + c) + .35 * np.sin(np.pi * (17*x + 27*y) + d)
    curve = coords + scale[:, None] * np.column_stack((dx, dy))
    if len(curve) < 5:
        return _smooth(curve)
    inner = (curve[1:-2:2] + curve[2:-1:2]) * .5
    return _smooth(np.vstack((curve[0], inner, curve[-1])))


def _edinichnyi(v):
    return v / max(np.linalg.norm(v), 1e-8)


def _soedinit(paths, upstream, area):
    # Главное русло сохраняет направление по обе стороны слияния.
    into = {}
    out = {}
    for p, q, xy, _ in paths:
        if upstream[q] >= 2 and (q not in into or area[p] > into[q][0]):
            into[q] = (area[p], _edinichnyi(xy[-1] - xy[-min(4, len(xy))]))
        if upstream[p] >= 2:
            out[p] = _edinichnyi(xy[min(3, len(xy) - 1)] - xy[0])
    tangent = {}
    for p in into.keys() & out.keys():
        incoming, outgoing = into[p][1], out[p]
        tangent[p] = _edinichnyi(incoming + outgoing) if incoming @ outgoing > -.75 else outgoing

    joined = []
    for p, q, xy, flow in paths:
        length = np.r_[0, np.linalg.norm(np.diff(xy, axis=0), axis=1).cumsum()]
        arm = min(.0024, length[-1] * .21)
        a, b = 1, len(xy) - 1
        start, end = xy[:1], xy[-1:]
        if p in tangent:
            a = np.searchsorted(length, arm, side="right")
            start = np.vstack((xy[0], xy[0] + tangent[p] * arm * .5))
        if q in tangent:
            b = np.searchsorted(length, length[-1] - arm)
            approach = _edinichnyi(xy[-1] - xy[-min(4, len(xy))])
            turn = tangent[q] if area[p] == into[q][0] else _edinichnyi(approach + 1.35 * tangent[q])
            end = np.vstack((xy[-1] - turn * arm * .5, xy[-1]))
        joined.append((np.vstack((start, xy[a:b], end)), flow))
    return joined


def _zakrugl(coords):
    # У каждой дуги совпадают касательные с соседними прямыми участками.
    keep = np.r_[True, np.linalg.norm(np.diff(coords, axis=0), axis=1) > 1e-8]
    coords = coords[keep]
    while len(coords) > 2:
        legs = np.diff(coords, axis=0)
        length = np.linalg.norm(legs, axis=1)
        ends = (legs[:-1] * legs[1:]).sum(axis=1) < -.75 * length[:-1] * length[1:]
        if not ends.any():
            break
        coords = coords[np.r_[True, ~ends, True]]
        coords = coords[np.r_[True, np.linalg.norm(np.diff(coords, axis=0), axis=1) > 1e-8]]
    if len(coords) < 3:
        return coords
    step = np.diff(coords, axis=0)
    lengths = np.linalg.norm(step, axis=1)
    d = .47 * np.minimum(lengths[:-1], lengths[1:])
    mids = coords[1:-1]
    a = mids - step[:-1] * (d / lengths[:-1])[:, None]
    b = mids + step[1:] * (d / lengths[1:])[:, None]
    t = np.linspace(0, 1, 16)[None, :, None]
    bends = (1 - t)**2 * a[:, None] + 2*t*(1-t)*mids[:, None] + t**2 * b[:, None]
    return np.vstack((coords[0], bends.reshape(-1, 2), coords[-1]))


def draw_rivers(img, paths, north, south, overview):
    w, h = img.size
    draw = ImageDraw.Draw(img)
    for points, flow in paths:
        y = shirota(points[:, 1], north, south)
        xy = _zakrugl(np.column_stack((points[:, 0], y))) * h
        xy[:, 0] += (xy[0, 0] % w) - xy[0, 0]
        width = min(5, max(2 if overview else 1, round(w * .00021 * flow ** .30)))
        draw.line(list(map(tuple, xy)), fill=0, width=width, joint="curve")
        if xy[:, 0].min() < width:
            draw.line(list(map(tuple, xy + (w, 0))), fill=0, width=width, joint="curve")
        if xy[:, 0].max() > w - width:
            draw.line(list(map(tuple, xy - (w, 0))), fill=0, width=width, joint="curve")
