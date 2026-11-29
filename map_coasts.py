from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

OCEAN_EDGE = .06
POLAR_LIMIT = .22
# Контуры служат опорными точками для разных типов материкового берега.
KONTURY = (
    ((-.92,-.50),(-.66,-.73),(-.34,-.69),(-.23,-.42),(.03,-.56),(.24,-.81),
     (.60,-.73),(.95,-.48),(.81,-.25),(.57,-.26),(.53,-.05),(.82,.10),
     (.76,.35),(.43,.45),(.42,.66),(.17,.92),(-.04,.78),(-.21,.32),
     (-.47,.36),(-.71,.53),(-.97,.43),(-.80,.13),(-1.02,-.12)),
    ((-.89,-.50),(-.54,-.87),(-.21,-.76),(.04,-.89),(.37,-.62),(.39,-.32),
     (.70,-.34),(1.00,-.17),(.85,.05),(.55,.03),(.77,.34),(.49,.48),
     (.31,.32),(.15,.56),(.05,.98),(-.16,.81),(-.28,.54),(-.56,.37),
     (-.81,.14),(-.78,-.11),(-.97,-.18)),
    ((-1.04,-.60),(-.84,-.80),(-.48,-.75),(-.20,-.90),(.18,-.77),
     (.43,-.81),(.60,-.51),(.95,-.54),(.87,-.26),(.58,-.32),(.23,-.36),
     (.13,-.11),(.28,.02),(.61,.01),(.72,.25),(.49,.47),(.30,.37),
     (.12,.52),(.20,.78),(-.08,.88),(-.43,.67),(-.38,.34),(-.68,.26),
     (-.91,.45),(-1.08,.29),(-.91,-.08),(-.80,-.26)),
    ((-.80,-.68),(-.49,-.92),(-.21,-.82),(.12,-.75),(.04,-.56),(.32,-.45),
     (.68,-.50),(1.02,-.38),(.88,-.13),(.57,.02),(.78,.19),(.81,.49),
     (.55,.66),(.30,.55),(.12,.72),(-.22,.83),(-.56,.71),(-.74,.45),
     (-.48,.23),(-.29,.00),(-.34,-.18),(-.62,-.21),(-.97,-.33)),
    ((-1.05,-.22),(-.88,-.54),(-.63,-.66),(-.50,-.53),(-.25,-.77),(.10,-.79),
     (.34,-.55),(.35,-.30),(.68,-.43),(.94,-.20),(.81,.04),(1.05,.31),
     (.74,.48),(.53,.24),(.27,.20),(.19,.47),(.32,.69),(.12,.91),
     (-.28,.76),(-.37,.49),(-.62,.38),(-.53,.14),(-.87,.18)),
    ((-1.02,-.15),(-.91,-.49),(-.68,-.72),(-.33,-.64),(-.09,-.82),(.09,-.62),
     (.36,-.57),(.47,-.34),(.83,-.32),(.98,-.08),(.69,.13),(.46,.04),
     (.56,.34),(.25,.59),(.06,.56),(-.11,.79),(-.40,.70),(-.54,.42),
     (-.35,.19),(-.48,-.02),(-.71,.15),(-.99,.21)),
    ((-1.02,-.42),(-.86,-.71),(-.60,-.84),(-.39,-.71),(-.07,-.79),(.25,-.66),
     (.47,-.58),(.66,-.42),(.49,-.23),(.66,-.04),(.91,-.05),(1.10,.12),
     (.95,.37),(.71,.44),(.46,.66),(.13,.75),(-.04,.56),(-.34,.67),
     (-.59,.61),(-.67,.40),(-.49,.22),(-.71,.09),(-.92,.14),(-.86,-.09)),
    ((-.95,-.71),(-.72,-.88),(-.46,-.69),(-.32,-.39),(-.09,-.33),(.15,-.57),
     (.47,-.66),(.64,-.49),(.51,-.28),(.75,-.16),(.98,.02),(.93,.25),
     (.62,.36),(.39,.29),(.12,.54),(.22,.72),(-.04,.94),(-.28,.84),
     (-.35,.60),(-.19,.34),(-.48,.30),(-.58,.04),(-.76,-.10),(-.91,-.31)),
)

POLYUSA = (
    ((1.01,.04),(.83,.23),(.81,.44),(.50,.58),(.34,.38),(.10,.42),
     (.08,.76),(-.19,.70),(-.39,.80),(-.57,.53),(-.47,.30),(-.73,.24),
     (-.91,.38),(-1.08,.19),(-.91,.02),(-.59,-.02),(-.50,-.24),
     (-.69,-.44),(-.46,-.64),(-.23,-.54),(.07,-.73),(.32,-.65),
     (.28,-.36),(.52,-.27),(.76,-.45),(1.02,-.36),(.90,-.18)),
    ((.94,-.02),(.77,.25),(.86,.46),(.63,.65),(.43,.61),(.30,.42),
     (.08,.48),(-.03,.74),(-.34,.91),(-.45,.66),(-.39,.48),(-.76,.53),
     (-.94,.35),(-.96,.17),(-.55,.08),(-.58,-.07),(-.88,-.19),
     (-1.23,-.35),(-1.20,-.49),(-.89,-.41),(-.69,-.35),(-.49,-.54),
     (-.19,-.77),(.02,-.70),(.31,-.81),(.62,-.72),(.70,-.43),(.55,-.26),(.85,-.30)),
)


def _rotate(nodes, angle):
    c, s = np.cos(angle), np.sin(angle)
    return nodes @ np.array(((c, s), (-s, c)))


def _spline(nodes):
    t = np.linspace(0, 1, 160, endpoint=False)[:, None, None]
    a, b, c, d = (np.roll(nodes, i, axis=0) for i in (1, 0, -1, -2))
    curve = b + .5 * t * (c - a + t * (2*a - 5*b + 4*c - d + t * (-a + 3*b - 3*c + d)))
    return curve.transpose(1, 0, 2).reshape(-1, 2)


def _noise(rng, t, n):
    knots = rng.uniform(-1, 1, n)
    u = t * n
    i = u.astype(int)
    f = u - i
    f = f * f * (3 - 2*f)
    return knots[i % n] * (1 - f) + knots[(i + 1) % n] * f


def _bereg(nodes, rng, strength=1.0):
    line = _spline(nodes)
    ring = np.vstack((line, line[0]))
    length = np.r_[0, np.linalg.norm(np.diff(ring, axis=0), axis=1).cumsum()]
    t = np.linspace(0, 1, 4096, endpoint=False)
    line = np.column_stack([np.interp(t * length[-1], length, axis) for axis in ring.T])
    back = line - np.roll(line, 24, axis=0)
    front = np.roll(line, -24, axis=0) - line
    tangent = front + back
    normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
    normal /= np.maximum(np.linalg.norm(normal, axis=1)[:, None], 1e-7)
    # На узких мысах и в глубине бухт шероховатость тише.
    bend = np.linalg.norm(front - back, axis=1) / (24 * length[-1] / len(t))
    room = 1 / (1 + 8 * bend**2)
    rough = .72 + .46 * _noise(rng, t, 6)
    d = sum(amp * _noise(rng, t, n) for n, amp in (
        (14, .070), (39, .040), (89, .020), (205, .009),
        (421, .0045), (829, .0018), (1679, .0007),
    ))
    return line + (strength * rough * d * room)[:, None] * normal


def _materik(rng, index, size):
    nodes = np.array(KONTURY[index])
    nodes *= rng.uniform(.90, 1.10, (len(nodes), 1))
    nodes += rng.normal(0, .047, nodes.shape)
    line = _bereg(nodes, rng, rng.uniform(.8, 1.35))
    stretch = rng.uniform(.79, 1.35)
    line *= (stretch * rng.choice((-1, 1)), rng.choice((-1, 1)) / stretch)
    return _rotate(line * np.sqrt(size / ploshad(line)), rng.uniform(-np.pi, np.pi))


def ploshad(poly):
    x, y = poly.T
    return .5 * abs(x @ np.roll(y, 1) - y @ np.roll(x, 1))


def _rassadit(rng, n, order):
    # Сохраняем разницу размеров от крупнейшего материка до малых.
    sizes = np.geomspace(1, rng.uniform(.15, .24), n) * rng.uniform(.87, 1.13, n)
    sizes *= rng.uniform(.55, .72) / sizes.sum()
    shapes = [_materik(rng, i, size) for i, size in zip(order, sizes)]
    h, w = 160, 320
    sea = int(.087 * h)
    x, y = np.arange(w)[None, :], np.arange(h)[:, None]
    seam = int(rng.integers(w))
    ocean = (seam + int(rng.integers(w // 4, 3 * w // 4))) % w
    dy = y - rng.uniform(.32, .69) * h
    dx = (x - ocean + w // 2) % w - w // 2 + dy * rng.uniform(-.55, .55)
    taken = (dx / rng.uniform(.19, .31) / h) ** 2 + (dy / rng.uniform(.26, .39) / h) ** 2 < 1
    taken[:, np.abs((x[0] - seam + w // 2) % w - w // 2) < 4] = True
    land = []
    for shape in shapes:
        line = shape - shape.min(axis=0)
        line *= min(1, (h - 2 * sea - 9) / (line[:, 1].max() * h))
        for _ in range(8):
            pw, ph = (line.max(axis=0) * h).astype(int) + 1
            img = Image.new("L", (pw + 8, ph + 8))
            ImageDraw.Draw(img).polygon(list(map(tuple, line * h + 4)), fill=1)
            footprint = np.asarray(img).astype(bool)
            margin = np.asarray(img.filter(ImageFilter.MaxFilter(9))).astype(bool)
            # Дублируем долготы, чтобы пролив сохранялся и на стыке карты.
            used = np.concatenate((taken, taken[:, :pw + 8]), axis=1)
            for x, y in zip(rng.integers(w, size=160), rng.integers(sea, h - sea - ph + 1, size=160)):
                if np.any(used[y - 4:y + ph + 4, x:x + pw + 8] & margin):
                    continue
                cols = np.arange(x + 4, x + 4 + pw) % w
                taken[y:y + ph, cols] |= footprint[4:-4, 4:-4]
                land.append(line + ((x + 4) / h, y / h))
                break
            else:
                line *= .91
                continue
            break
        else:
            return []
    return land


def _kontinenty(rng, n):
    order = rng.permutation(len(KONTURY))
    sizes = rng.uniform(.47, 1.48, n) ** 2
    sizes /= sizes.sum()
    if n >= 6:
        packed = _rassadit(rng, n, order)
        if packed:
            return packed
    land = []
    total = rng.uniform(.55, .72) if n > 1 else rng.uniform(.30, .43)
    for i, ((xmin, ymin, xmax, ymax), share) in enumerate(zip(_sektora(rng, n), sizes)):
        line = _materik(rng, order[i], total * share)
        # Между секторами остается море, даже если соседние берега очень выступают.
        room = np.array((xmax - xmin, ymax - ymin))
        line *= np.minimum(1, room / np.ptp(line, axis=0))
        lo = (xmin, ymin) - line.min(axis=0)
        hi = (xmax, ymax) - line.max(axis=0)
        land.append(line + lo + (hi - lo) * rng.uniform(.17, .83, size=2))
    return land


def _sektora(rng, n):
    pairs = int(rng.integers(n // 4, n // 2 + 1)) if n >= 4 else 0
    layout = rng.permutation([2] * pairs + [1] * (n - 2 * pairs))
    widths = rng.uniform(.72, 1.44, len(layout)) * np.where(layout == 2, 1.22, 1)
    widths *= 2 / widths.sum()
    left = rng.uniform(0, 2)
    for rows, width in zip(layout, widths):
        x0, x1 = left + .023, left + width - .023
        if rows == 1:
            yield x0, .08, x1, .92
        else:
            bay = rng.uniform(.43, .57)
            yield x0, .08, x1, bay - .027
            yield x0, bay + .027, x1, .92
        left += width


def _polar(shape, rng, south):
    nodes = np.array(shape) * rng.uniform(.84, 1.16, (len(shape), 1))
    angle = np.arctan2(nodes[:, 1], nodes[:, 0])
    d = (angle - rng.uniform(-np.pi, np.pi) + np.pi) % (2 * np.pi) - np.pi
    nodes *= (1 + rng.uniform(.33, .74) * np.exp(-(d / .27) ** 2))[:, None]
    shift = rng.uniform(-np.pi, np.pi)
    nodes += (np.cos(shift) * .24, np.sin(shift) * .24)
    nodes[:, 0] *= rng.choice((-1, 1))
    ring = _rotate(_bereg(nodes, rng, 1.15), rng.uniform(-np.pi, np.pi))
    ring = np.vstack((ring, ring[0]))
    theta = np.unwrap(np.arctan2(ring[:, 1], ring[:, 0])) / np.pi
    if theta[-1] < theta[0]:
        theta, ring = theta[::-1], ring[::-1]
    r = np.linalg.norm(ring, axis=1)
    span = rng.uniform(.153, .188) if not south else rng.uniform(.182, .200)
    lat = span * r / r.max()
    edge = int(south)
    if south:
        lat = 1 - lat
    return np.column_stack((np.r_[theta, theta[-1], theta[0]], np.r_[lat, edge, edge]))


def kontury(seed, continents=None):
    rng = np.random.default_rng(seed)
    n = int(rng.integers(4, 7)) if continents is None else continents
    land = _kontinenty(rng, n)
    return land, _polar(POLYUSA[0], rng, False), _polar(POLYUSA[1], rng, True)


def shirota(y, north, south):
    t = (y - .5) / (.5 - OCEAN_EDGE)
    delta = (POLAR_LIMIT - OCEAN_EDGE) * np.clip(np.abs(t), 0, 1) ** 2
    if north:
        y = y + np.where(t < 0, delta, 0)
    if south:
        y = y - np.where(t > 0, delta, 0)
    return y


def zalit(draw, poly, w, meridian, color, north=False, south=False):
    h = w // 2
    x = (poly[:, 0] - meridian) * h
    y = shirota(poly[:, 1], north, south) * h
    x += (x[0] % w) - x[0]
    draw.polygon(list(zip(x, y)), fill=color)
    if x.min() < 0:
        draw.polygon(list(zip(x + w, y)), fill=color)
    if x.max() >= w:
        draw.polygon(list(zip(x - w, y)), fill=color)


def land_mask(geography, width, north=False, south=False, meridian=0.0):
    land, north_cap, south_cap = geography
    mask = Image.new("L", (width, width // 2))
    draw = ImageDraw.Draw(mask)
    for poly in land:
        zalit(draw, poly, width, meridian, 1, north, south)
    if north:
        zalit(draw, north_cap, width, meridian, 1)
    if south:
        zalit(draw, south_cap, width, meridian, 1)
    return np.asarray(mask)
