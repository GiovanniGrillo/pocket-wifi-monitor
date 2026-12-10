"""Minimal QR code encoder (byte mode, error correction M, versions 1-6),
standard library only. Enough for a pairing URL of up to 106 characters.

    svg("http://100.64.0.1:8099/p/abc")  ->  '<svg ...>...</svg>'

Follows ISO/IEC 18004; layout and Reed-Solomon steps mirror Project Nayuki's
reference implementation (MIT), cut down to what this project needs.
"""

# version -> (total codewords, EC codewords per block, number of blocks), level M
_M_TABLE = {1: (26, 10, 1), 2: (44, 16, 1), 3: (70, 26, 1),
            4: (100, 18, 2), 5: (134, 24, 2), 6: (172, 16, 4)}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34]}
_FORMAT_M = 0  # format bits of level M


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _codewords(data: bytes):
    """Pick the smallest version, add mode/length/padding and EC, interleave."""
    for version, (total, ec, blocks) in _M_TABLE.items():
        capacity = total - ec * blocks          # data codewords
        if 4 + 8 + 8 * len(data) <= capacity * 8:
            break
    else:
        raise ValueError("text too long for a version 1-6 QR code")
    bits = [0, 1, 0, 0]                          # byte mode
    bits += [(len(data) >> i) & 1 for i in range(7, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))   # terminator
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < capacity:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    size = capacity // blocks                    # versions 1-6: equal blocks at level M
    div = _rs_divisor(ec)
    dblocks = [words[i * size:(i + 1) * size] for i in range(blocks)]
    eblocks = [_rs_remainder(b, div) for b in dblocks]
    out = [b[i] for i in range(size) for b in dblocks]
    out += [b[i] for i in range(ec) for b in eblocks]
    return version, out


def _matrix(text: str, mask=None):
    version, words = _codewords(text.encode("utf-8"))
    n = version * 4 + 17
    mod = [[False] * n for _ in range(n)]
    fn = [[False] * n for _ in range(n)]

    def put(x, y, dark):
        mod[y][x] = dark
        fn[y][x] = True

    for i in range(n):                           # timing patterns
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):   # finders + separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < n and 0 <= y < n:
                    d = max(abs(dx), abs(dy))
                    put(x, y, d not in (2, 4))
    pos = _ALIGN[version]
    for i, ax in enumerate(pos):                 # alignment patterns
        for j, ay in enumerate(pos):
            if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
    _draw_format(put, n, 0)                      # reserve the format areas

    i = 0                                        # data, zig-zag from bottom right
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(n):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = n - 1 - vert if upward else vert
                if not fn[y][x] and i < len(words) * 8:
                    mod[y][x] = (words[i >> 3] >> (7 - (i & 7))) & 1 == 1
                    i += 1
        right -= 2

    best = None
    for m in ([mask] if mask is not None else range(8)):
        grid = [row[:] for row in mod]
        for y in range(n):
            for x in range(n):
                if not fn[y][x] and _MASKS[m](x, y):
                    grid[y][x] = not grid[y][x]

        def put_on(x, y, dark, g=grid):
            g[y][x] = dark
        _draw_format(put_on, n, m)
        score = _penalty(grid)
        if best is None or score < best[0]:
            best = (score, grid)
    return best[1]


def _draw_format(put, n, mask):
    data = _FORMAT_M << 3 | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = (data << 10 | rem) ^ 0x5412

    def bit(i):
        return (bits >> i) & 1 == 1
    for i in range(6):
        put(8, i, bit(i))
    put(8, 7, bit(6))
    put(8, 8, bit(7))
    put(7, 8, bit(8))
    for i in range(9, 15):
        put(14 - i, 8, bit(i))
    for i in range(8):
        put(n - 1 - i, 8, bit(i))
    for i in range(8, 15):
        put(8, n - 15 + i, bit(i))
    put(8, n - 8, True)                          # the always-dark module


_MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


def _penalty(g):
    """Standard mask penalty (rules 1-4), used only to pick the best mask."""
    n = len(g)
    score = 0
    lines = g + [list(col) for col in zip(*g)]
    finder = ([True, False, True, True, True, False, True, False, False, False, False],
              [False, False, False, False, True, False, True, True, True, False, True])
    for line in lines:
        run, prev = 0, None
        for v in line:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
        for i in range(n - 10):
            if line[i:i + 11] in finder:
                score += 40
    for y in range(n - 1):
        for x in range(n - 1):
            if g[y][x] == g[y][x + 1] == g[y + 1][x] == g[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, g))
    score += abs(dark * 20 - n * n * 10) // (n * n) * 10
    return score


def svg(text: str, border: int = 4) -> str:
    """The QR code as a compact, scalable SVG (one path)."""
    g = _matrix(text)
    n = len(g) + 2 * border
    path = "".join(f"M{x + border},{y + border}h1v1h-1z"
                   for y, row in enumerate(g) for x, v in enumerate(row) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" '
            f'shape-rendering="crispEdges" role="img" aria-label="QR code">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{path}" fill="#000"/></svg>')
