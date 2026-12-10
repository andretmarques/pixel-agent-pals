"""A QR code for one short link. Fixed size (version 5, low correction), which holds 106 characters."""

SIZE, DATA, CHECK = 37, 108, 26


def _check_words(words):
    """Reed-Solomon check words over GF(256)."""
    exp, value = [], 1
    for _ in range(255):
        exp.append(value)
        value = value << 1 ^ (0x11D if value & 0x80 else 0)
    log = {v: i for i, v in enumerate(exp)}
    times = lambda a, b: exp[(log[a] + log[b]) % 255] if a and b else 0
    generator = [1]
    for i in range(CHECK):
        generator = [times(a, exp[i]) ^ b for a, b in zip([0] + generator, generator + [0])]
    rest = [0] * CHECK
    for word in words:
        lead = word ^ rest[0]
        rest = [r ^ times(lead, g) for r, g in zip(rest[1:] + [0], generator[1:])]
    return rest


def matrix(text):
    """Rows of booleans, True for a dark square."""
    raw = text.encode()
    if len(raw) > DATA - 2:
        raise ValueError("This link is too long for the QR code")
    bits = "0100" + f"{len(raw):08b}" + "".join(f"{b:08b}" for b in raw) + "0000"
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [0xEC if i % 2 == 0 else 0x11 for i in range(DATA - len(words))]
    stream = iter("".join(f"{w:08b}" for w in words + _check_words(words)) + "0" * 7)

    grid = [[None] * SIZE for _ in range(SIZE)]
    for top, left in ((0, 0), (0, SIZE - 7), (SIZE - 7, 0)):  # the three big corners, each with a light border
        for y in range(-1, 8):
            for x in range(-1, 8):
                if 0 <= top + y < SIZE and 0 <= left + x < SIZE:
                    ring = max(abs(y - 3), abs(x - 3))
                    grid[top + y][left + x] = ring in (0, 1, 3)
    for y in range(-2, 3):
        for x in range(-2, 3):
            grid[30 + y][30 + x] = max(abs(y), abs(x)) != 1
    for i in range(8, SIZE - 8):
        grid[6][i] = grid[i][6] = i % 2 == 0
    mark = "111011111000100"  # low correction, mask 0
    for i, bit in enumerate(mark):
        dark = bit == "1"
        grid[8][i if i < 6 else i + 1 if i < 8 else SIZE - 15 + i] = dark
        grid[SIZE - 1 - i if i < 7 else 15 - i if i < 9 else 14 - i][8] = dark
    grid[8][SIZE - 8] = mark[7] == "1"
    grid[SIZE - 8][8] = True

    x, up = SIZE - 1, True
    while x > 0:
        if x == 6:
            x -= 1
        for y in range(SIZE - 1, -1, -1) if up else range(SIZE):
            for column in (x, x - 1):
                if grid[y][column] is None:
                    grid[y][column] = (next(stream) == "1") ^ ((y + column) % 2 == 0)
        x, up = x - 2, not up
    return grid


def terminal(text, color=True):
    """The code as text, two rows per line, with the light border a camera needs."""
    blank = [False] * (SIZE + 4)
    rows = [blank, blank] + [[False, False] + r + [False, False] for r in matrix(text)] + [blank, blank, blank]
    lines = []
    for top, bottom in zip(rows[::2], rows[1::2]):
        line = "".join("█▀▄ "[2 * a + b] for a, b in zip(top, bottom))
        lines.append(f"\033[38;5;231;48;5;16m{line}\033[0m" if color else line)
    return "\n".join(lines)


def svg(text):
    path = "".join(f"M{x} {y}h1v1h-1z" for y, row in enumerate(matrix(text)) for x, dark in enumerate(row) if dark)
    return f'<svg viewBox="-3 -3 {SIZE + 6} {SIZE + 6}" shape-rendering="crispEdges" role="img" aria-label="QR code with the studio link"><path d="{path}"/></svg>'
