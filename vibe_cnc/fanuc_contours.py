"""FANUC contour label lookup and G70–G73 checks without motion state."""


class ContourIndex:
    def __init__(self, lines):
        """N number -> every line that carries it, for the P and Q words of a
        cycle. The first is the block a cycle runs; more than one is a
        mistake the manual forbids (B-64604EN-1/01, 4.2.8).

        Read as integers so N100 and N0100 are the same block, the way the
        control reads them.
        """
        self.blocks = lines
        self.labels = {}
        for block in lines:
            if block.words and block.code.upper().startswith("N"):
                letter, digits = block.words[0]
                if letter == "N" and digits.isdigit():
                    self.labels.setdefault(int(digits), []).append(block.line)

    def resolve(self, code, line, warn) -> range | None:
        """Return the inclusive source rows or report an unresolved reference."""
        line_num = line.line
        labels = []
        for address in "PQ":
            text = line.text(address)
            # Never round a reference to a different block. A trailing point
            # is diagnosed separately by the cycle card.
            digits, _, fraction = text.partition(".")
            if not digits.lstrip("+").isdigit() or fraction.strip("0"):
                warn(
                    line_num,
                    "CYCLE_REFERENCE_INVALID",
                    f"G{code} {address}{text} is not a block number. No cycle drawn.",
                )
                return None
            labels.append(int(digits))
        first_block, last_block = labels
        starts = self.labels.get(first_block)
        ends = self.labels.get(last_block)
        if not starts or not ends or ends[0] < starts[0]:
            warn(
                line_num,
                "CYCLE_BLOCKS_MISSING",
                f"P{first_block}/Q{last_block} do not name a block range "
                "in this program — the cycle cannot be expanded",
            )
            return None
        start_line, end_line = starts[0], ends[0]
        self._check(code, first_block, last_block, start_line, end_line, warn)
        return range(start_line, end_line + 1)

    def _check(self, code, first_block, last_block, start_line, end_line, warn):
        """What the control refuses in the contour of G70 to G73.

        From B-64604EN-1/01, 4.2.1 to 4.2.4 and 4.2.8, for the 0i-F; not
        checked on the machine:
        - the first contour block of G71, G72 and G73 carries G00 or G01
          itself, a modal one from before does not count (PS0065);
        - it moves X for G71 and Z for G72 (PS0325);
        - no G40, G41 or G42 between P and Q (PS0325): compensation is
          switched on before the cycle and off after the contour;
        - the N numbers P and Q name occur once in the program.
        """
        first = self.blocks[start_line - 1]
        if code in (71, 72, 73) and not any(g in (0, 1) for g in first.g_codes):
            warn(
                start_line,
                "CONTOUR_FIRST_BLOCK",
                f"G{code}: the first contour block N{first_block} has no G00 or G01 of "
                "its own — the control stops with alarm PS0065",
            )
        if code in (71, 72):
            axis = "X" if code == 71 else "Z"
            incremental = "U" if code == 71 else "W"
            if first.value(axis) is None and first.value(incremental) is None:
                warn(
                    start_line,
                    "CONTOUR_START_AXIS",
                    f"G{code}: the first contour block N{first_block} does not move "
                    f"{axis} — the control stops with alarm PS0325",
                )
        for offset in range(start_line, end_line + 1):
            if any(g in (40, 41, 42) for g in self.blocks[offset - 1].g_codes):
                warn(
                    offset,
                    "CONTOUR_COMPENSATION",
                    f"G40, G41 or G42 between P{first_block} and Q{last_block} — the "
                    "control stops with alarm PS0325; switch compensation on before "
                    "the cycle and off after the contour",
                )
        for number in dict.fromkeys((first_block, last_block)):
            found = self.labels.get(number, [])
            for again in found[1:]:
                warn(
                    again,
                    "BLOCK_NUMBER_TWICE",
                    f"N{number} is in line {found[0]} already, and a cycle names it "
                    "with P or Q: those numbers must occur once in the program",
                )


def check_type_one_contour(code, contour, first_line, start, line_num, warn):
    """G71/G72 type I cannot cut a pocket.

    Type I is the usual form: the first contour block moves only the axis
    the passes step along -- X for G71, Z for G72. Its passes cut from the
    start side until the contour stops them, so the contour must only ever
    move towards the start point's side along that axis, and only one way
    along the other. A contour that turns back -- Ø40 first and then down
    to Ø30 further in -- leaves its passes running straight through the
    finished shape: drawn, they cut into the part. Type II, with both
    axes in the first contour block, is meant for pockets and is not
    judged here. The control stops with alarm PS0064 (first axis) or
    PS0329 (second axis): B-64604EN-1/01, 4.2.1 and 4.2.2, for the 0i-F;
    not checked on the machine.
    """
    moves = [letter for letter in "XUZW" if first_line.value(letter) is not None]
    if any(letter in moves for letter in ("ZW" if code == 71 else "XU")):
        return  # type II
    level, travel = (0, 1) if code == 71 else (1, 0)
    steps = list(zip(contour, contour[1:]))

    def against(axis, allowed):
        """The first step along axis that goes against `allowed` (+1 or -1)."""
        return next(((a, b) for a, b in steps if (b[axis] - a[axis]) * allowed < -1e-6), None)

    # Along the stepping axis: towards the side the cycle starts on.
    side = start[level] - contour[0][level]
    turn, axis = (
        (against(level, 1 if side > 0 else -1), level) if abs(side) > 1e-6 else (None, level)
    )
    if turn is None:
        # Along the cutting axis: one way only, the way the contour first goes.
        first = next(
            (b[travel] - a[travel] for a, b in steps if abs(b[travel] - a[travel]) > 1e-6), 0.0
        )
        turn, axis = (against(travel, 1 if first > 0 else -1), travel) if first else (None, travel)
    if turn is None:
        return
    a, b = turn
    names = ("X", "Z")
    warn(
        line_num,
        "CYCLE_CONTOUR_TURNS_BACK",
        f"G{code}: the contour turns back in {names[axis]} "
        f"({names[axis]}{a[axis]:g} → {names[axis]}{b[axis]:g}). Type I, with only "
        f"{names[level]} in the first contour block, cannot cut a pocket: the passes "
        "run through the finished shape",
    )
