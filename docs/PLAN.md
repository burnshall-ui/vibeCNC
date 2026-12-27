# Vibe CNC — architecture plan

Revised on 2026-11-21 from the author's own plan (German, written for a coding
agent: multi-controller spec files, an intermediate representation, a verifier
loop) after going through it section by section. Where the two differ, this
file decides. It is meant to be built to, and changed when a decision changes.

## Principles

- **The simulator simulates; a person verifies.** Nothing it produces says
  "verified". The verifier loop's green result is called `lint_clean`: the
  linter finds nothing it knows. See the safety rule at the top of README.md.
- **No fine-tuning (LoRA) and no retrieval over PDF manuals.** Manuals are
  copyrighted and never enter the repository; chunked PDFs tear multi-block
  cycles and tables apart.
- **Spec files are the one place control data lives**: which words a cycle
  takes, their units, where a decimal point is forbidden, value ranges,
  pitfalls, examples. Linter, prompts and autocomplete read them. **Behaviour
  stays Python**: how a G71 is expanded into passes is an algorithm, in the
  parser, not data.
- **Fanuc 0i-TF (Plus), G-code system A, only.** A dialect abstraction is built
  when a second control actually arrives, not guessed in advance.
- **TOML read with `tomllib`, dataclasses, `unittest`.** Standard library only,
  so spec loading runs in the GUI-free suite next to the parser and linter.
- **Every card says where its content comes from** and whether it was checked
  on the real machine. Since 2026-11-21 the cards are checked against the
  FANUC 0i-F lathe operator's manual (B-64604EN-1/01, section 4.2), and each
  assumption names the section that supports it. The parser's assumptions
  stay `verified = false` until someone confirms them on the 0i-TF Plus; the
  0i-F manual is not that machine.
- **Works with every backend** (Claude, Ollama, OpenAI-compatible) and without
  tool calling.
- **Measured, not hoped for.** Every change that affects what a model sees is
  run through the evals before and after.

## Layout

Flat, in the existing package. New files arrive with the step that needs them.

```
vibe_cnc/
├── diagnostics.py     (A)  Diagnostic, severity
├── verifier.py        (A)  generate -> lint -> correct; GUI-free, takes the client as a parameter
├── specs.py           (B)  dataclasses, TOML loader, control selection, validation naming file and key
├── spec_context.py    (C)  cards into prompts; keyword pre-pass
├── ir.py              (D)  typed moves (Toolpath) and completed parse snapshot (ProgramAnalysis)
├── fanuc_blocks.py         FANUC block/word/stop reader and T-word/offset helpers
├── fanuc_cycles.py         FANUC cycle pass geometry without parser state
├── collision.py            chuck clipping in diameter space (dialect-free)
├── compensation.py         tool nose radius offset geometry (dialect-free)
├── lint_cycles.py          cycle-card and grooving blade checks
├── lint_machine.py         spindle, compensation and clearance checks on executed moves
├── gcode_plotter.py        snapshot view, playback rendering and FANUC text adapter
├── plot_geometry.py        view bounds, hit testing, datum labels and stock profiles (GUI-free)
├── plot_stock.py           blank, section and turned surface artists
├── plot_tools.py           tool markers and reusable tool artists
├── playback.py             playback controller, timing, timeline and tool lookup (GUI-free)
├── ui_styles.py            Qt stylesheet and scaling for the main window
├── ai_worker.py            Qt worker for AI requests and queued result delivery
├── assist_format.py        chat messages, diagnostics and verifier output (GUI-free)
└── ... everything that exists stays
specs/fanuc_0i_tf/
├── dialect.toml       (B)  system A; G and M codes with a short text (feeds autocomplete)
└── cycles/G70.toml ... G76.toml   (B)
evals/generate_eval.py (A)  measures the verifier as review_eval measures the analysis
```

Not created: `src/`, a parser base class, a second linter beside
`lint_engine.py`, a machine profile, a job file. Tools stay in
`tools/tools.json`, chuck limits in `config.yaml`, shop rules in `policies.md`,
until there is a reason to move them. New GUI-free test modules are listed in
the core job of `.github/workflows/ci.yml`.

## Data contracts

### Cycle card

English (it is in the repository); keywords in both languages, because the
shop asks in German.

```toml
code = "G76"
name = "Multiple threading cycle"
keywords = ["thread", "gewinde", "steigung", "pitch", "g76"]

[source]
text = "mentorcnc.com training pages citing the Fanuc manual; the manual itself not read"
verified = false            # true once checked on the 0i-TF Plus
verified_on = ""            # date, machine

[[block]]                   # first block: no X, Z, U or W
[block.words.P]
form = "mmrraa"             # finishing passes, run-out in 0.1 lead, tool angle
decimal_point = false
[block.words.Q]
unit = "0.001 mm"
decimal_point = false
min = 0
meaning = "minimum depth of cut, radius"
[block.words.R]
unit = "mm"
meaning = "finishing allowance"

[[block]]                   # second block
recognized_by = ["X", "U", "Z", "W"]
[block.words.R]
unit = "mm"
meaning = "taper: radius difference start to end"
# X/U, Z/W, P (thread height, 0.001 mm radius), Q (first cut), F (lead)

[[assumption]]
text = "Depth after n passes is first * sqrt(n), never less than the minimum cut"
verified = false

[[assumption]]
text = "F is the lead whether G98 or G99 is active"
verified = false

[[example]]
title = "M20x2.5 external, 30 long"
code = '''
G00 X24. Z5.
G76 P020060 Q100 R0.05
G76 X16.93 Z-30. P1534 Q400 F2.5
'''
```

**Examples are tests.** Every example in a card must come through the linter
without a finding and be drawn by the parser, so a card and the tools can never
disagree in silence.

### Diagnostic

```python
Severity = Literal["ERROR", "WARNING", "INFO"]

@dataclass(frozen=True)
class Diagnostic:
    line: int                           # 1-based line in the program
    severity: Severity
    rule: str                           # stable id, e.g. "DECIMAL_POINT"
    message: str                        # for the operator
    token: Optional[str] = None         # e.g. "Q0.4"; None where there is nothing to point at
    hint: Optional[str] = None          # a concrete fix, for the operator and the model
    related_code: Optional[str] = None  # e.g. "G76", to fetch its card
```

Severity follows the consequence:

| Severity | Meaning | Rules |
|---|---|---|
| ERROR | the control alarms, the machine can crash, or a shop safety rule breaks | decimal point in P/Q of G70–G76; cycle blocks missing or no contour; an arc that cannot be made; feed or depth of cut zero; G50 S not before G96; a protected M-code commented out; at M30 the tool not in front of what was cut; no program end (whole programs only); a tool change with the tool not in front of what was cut; **chuck collision** (it used to show only in the plot); a cut or a cycle before the spindle runs (whole programs only); header without **G40** or without **G21**; an arc too tight for the tool nose; from the manual: a G70–G73 contour whose first block has no G00/G01 of its own or (G71, G72) does not move its axis, G40/G41/G42 between P and Q, a block number P or Q names that occurs twice, G76 P fields out of range, a G76 allowance not below the thread height |
| WARNING | a shop rule about form | rest of the header (G18, G80, G97), work offset G54, the other G41/G42 checks, too many cycle passes, code after the program end, G41/G42 still on in G74–G76, a G74/G75 step wider than the grooving blade |
| INFO | a hint without a finding | the G76 "check F/S/R" heuristic |

`lint_clean` means no ERROR and no WARNING.

**Snippets.** A snippet is a piece of a program, not a program. The rules
about a whole program (header, spindle start, retract before M30, program end)
do not apply to it; the rules about cycles, arcs, feeds and collisions always
do. Who says it is a snippet is the caller: the operator's switch for GEN-CODE,
and an analysis of the editor is always of a program. It was read off the
draft until 2026-11-21 (no M30, so a snippet), and a "complete program" that
came back without its M30 passed clean.

### IR

What the parser already records, typed (`vibe_cnc/ir.py`). X is always a
diameter, in mm. Nothing in it is a G-code or M-code: those are dialect.

```python
Point = Tuple[float, float]            # (x diameter, z)
Purpose = Literal["rapid", "cut", "finish", "thread", "comp"]

@dataclass(frozen=True)
class Move:
    line: int
    start: Point
    end: Point
    purpose: Purpose

@dataclass(frozen=True)
class Arc:
    line: int
    start: Point
    end: Point
    centre: Point                      # absolute; I/K or R is only how it was written
    radius: float
    clockwise: bool
    purpose: Purpose = "cut"

@dataclass(frozen=True)
class ToolChange:
    line: int
    tool: int
    at: Point

@dataclass(frozen=True)
class Stock:                           # from a (STOCK D.. L.. Z..) comment
    diameter: float
    length: float
    z_front: float

@dataclass(frozen=True)
class Toolpath:
    moves: Tuple[Union[Move, Arc], ...]        # in the order the tool makes them
    compensated: Tuple[Union[Move, Arc], ...]  # the G41/G42 path, drawn beside
    tool_changes: Tuple[ToolChange, ...]
    stock: Optional[Stock]
    skipped: FrozenSet[int]                    # contour lines a cycle stepped past
```

Collisions are not instructions; they are diagnostics, and stay on the
parser. So does the modal state per block, which the position display shows
as the control writes it (G00, M03): dialect.

Planned at first and left out until something needs them (2026-11-21): a
feed and feed mode on every move, a thread pass with its lead, spindle
events, the offset number of a tool change. The parser does not follow which
F a cycle's moves run at -- G71's own F for the roughing, the contour's for
G70 -- and a wrong number is worse than none. They come with the cycle time,
together with the tests that settle those rules.

## Steps

### A — Verifier loop on the existing linter (done 2026-11-21)

1. The AI client holds a conversation: a list of messages, for all three
   backends. `ask()` stays as the one-question form.
2. `Diagnostic` with severity, as above. Chuck collisions become diagnostics.
   Snippets are linted without the whole-program rules.
3. The generation prompt asks for exactly one code block. None, or more than
   one, is shown as it came and is not `lint_clean`.
4. `verifier.py`: draft, lint, and on an ERROR or WARNING a correction message
   carrying the diagnostics. At most three corrections. A correction whose
   findings repeat an earlier attempt's stops the loop. **Delete guard:** every
   cycle and every tool of the draft must still be in a correction, or the
   correction is rejected and the model is told why. The best attempt wins:
   fewest ERRORs, then fewest WARNINGs.
5. The chat shows a status line ("Lint clean – no known faults" or "2 findings
   remain") and the diff from draft to result. Nothing is put into the editor;
   the operator does that.
6. `evals/generate_eval.py`: a fixed list of tasks; it measures how often the
   first draft is `lint_clean`, how often the result is, how many rounds it
   took, how often the delete guard fired. It measures lint cleanliness, not
   whether the code does what was asked.

Done when: a draft with `Q0.4` in a G76 is corrected in the second round (mock
client); an identical repeated finding stops the loop; the delete guard, the
snippet rule and a chuck collision as a diagnostic are tested; the generate
eval has run once against a real model.

### B — Specs, narrow (done 2026-11-21)

`specs.py`; `dialect.toml` for system A, which also feeds the autocomplete
table (its G90/G91/G94 entries describe another G-code system today); cards
G70–G76 drafted from what the parser, the linter and `policies.md` already
assume, every one `verified = false` until confirmed on the machine. The
linter reads decimal-point rules and value ranges from the cards; the code
that did it by hand is removed, not kept beside.

Done when: autocomplete reads `dialect.toml`; the decimal-point and range rules
come from the cards; every card example is `lint_clean` and drawn; a broken
card names its file and key when loaded.

### C — Cards in the prompt (done 2026-11-21)

`spec_context.py` finds G/M codes and keywords in the request and the program
and puts the one to three matching cards into the prompt, with a short sheet
from `dialect.toml`. For the review, the generation and the loop's corrections.

Done when: "cut an M20x2.5 thread" brings in `G76.toml`, deterministically;
both evals have run before and after. The concrete question: does the model
find the `R0.5` arc it missed on 2026-11-21 once it has the card?

Tool calling only if the evals show the pre-pass is not enough.

**Outcome.** A request that names a cycle gets that cycle's card; one that
names none gets the cards its keywords point to; a review gets the cards of
the cycles in the code; a correction the card of a cycle a finding names. At
most three, with the dialect sheet. Measured on 2026-11-21 with
`tencent/hy4-flash`, `--repeat 3`, with and without the cards on the same
day: the review found 74 and 76 of 84 faults, first drafts were lint clean 18
times in 24 either way. No measurable gain for that model. The `R0.5` arc was
missed every time either way; no card covers G02/G03. With the cards the
model no longer reported a missing retract after a G70 or G76 that returns to
its start point in front of the face, which the operator decided is a retract
(the linter judged it so only later, against the face of the STOCK comment or
Z0). The generate tasks turned out to ask for
the very parts of the card examples, so with the cards a model can copy them.

### D — IR

`ir.py`; the parser returns IR, and the old `paths` dict is derived from it as
long as anything reads it, so every existing test keeps running unchanged and
is the safety net. Then the plotter reads IR and the derived `paths` goes.
From the original dry-run idea only "no retract before a tool change" comes
along, as a rule. Done 2026-11-22: `RETRACT_BEFORE_TOOL_CHANGE`, an ERROR,
judged as the retract before M30 is, from the IR's tool changes. Over the six
sample programs and 86 drafts of the generate eval (105 T words) it reports
nothing; the review eval keeps its 25 fault cases.

Done when: `tests/test_reference.py` passes without one changed number; the
sample programs look the same (checked by eye, as before).

In three steps, each with every test green:
1. The parser records the IR and derives `paths` from it (`ir.as_paths`);
   nothing that reads `paths` changes. Done 2026-11-21: all 960 tests ran
   unchanged; `tests/test_ir.py` checks what holds for every program (the
   tool never jumps, an arc runs on its circle, nothing in it is a G-code).
2. The readers that are not the plotter read the IR: the lint engine, the
   stock model, the main window's playback steps. Done 2026-11-21; only the
   stock model's tests changed, in how they build the playback, not in what
   they expect.
3. The plotter reads the IR, `paths` and `as_paths` go. Done 2026-11-21:
   `parse()` returns the toolpath. The plotter, rendered before and after
   for the reference and the six sample programs in three states each,
   drew the same 21 pictures pixel for pixel. Most tests still read the old
   shape, which `tests/old_paths.py` derives from the toolpath for them
   alone; `tests/test_reference.py` differs only in that import and in how
   it reads the program, not in one number. A test can move to the
   toolpath whenever it is touched.

### Parser and lint follow the same program (2026-12-27)

`fanuc_blocks.py` keeps the source line, executable text and written words.
The parser and cycle cards share the same blocks. A padded G075 is G75.
A trailing point in P or Q still matters. An unfinished parenthesis hides
the rest of that editor line. Protected signals and STOCK still need the
original text.

`fanuc_cycles.py` works out passes. `compensation.py` offsets moves and
`collision.py` clips them against the chuck. The parser owns modal state,
stops and diagnostics. Editor lint reuses a completed parse for the same
text and chuck. Edits awaiting redraw use the editor's tool
table in a separate parse. A tool edit invalidates the plot. Each verifier
draft gets its own analysis.

- `lint_cycles.py` checks the written words against the cards even when
  the simulator can draw a path. A range error only explains a missing
  depth on the same cycle, line and address. The G71 setup and the failed
  call can therefore each have a finding.
- G70 needs P and Q. In G71 through G73 either word identifies a call.
  An incomplete call gives `CYCLE_REFERENCE_MISSING` at that line and
  supplies no setup values. Without a range the simulator cannot know
  which blocks to skip. Later blocks remain visible and the diagnostic
  flags the path as uncertain. Unknown labels keep `CYCLE_BLOCKS_MISSING`.
- `lint_machine.py` follows executed moves and spindle state. Cycle setups
  also need a spindle start in a whole program. G41/G42 entry is judged
  on the first move under compensation. Clearance is judged before the
  tool change and after the last move at program end. A skipped G28
  counts at neither point. Code after M30 still gets `CODE_AFTER_END`.
- An explicit tip zero is a choice. A missing or invalid direction still
  falls back to the centre with a warning when compensation needs it.
  `TOOL_LIBRARY_UNAVAILABLE` reports a failed read at compensation.

The six local samples and three fixtures kept their moves, compensated
paths, tool changes, stock profiles, skipped lines, modal states, stops,
collisions and findings. The 25 review mutations and 86 saved generation
attempts kept their findings too. One lint of the 34-line shaft went from
343 comment removals to 34 and from four tool table reads to one.

These are offline comparisons. Recovery after a malformed call, cycle
expansion and machine-specific turret clearance remain unverified on
the Takisawa. Human review is still required before machine use.

### Dialect boundary prepared for future controls (2026-12-27)

- `ProgramAnalysis` in `ir.py` captures one completed parse (`Toolpath`,
  blocks, modal state, stops, warnings, collisions, program end, chuck and
  tool snapshot). The plotter, playback, main window and lint modules read
  that snapshot instead of reaching into `GCodeParser` internals; arc
  clearance samples arcs directly through `arc_geometry.sample_arc`.
- `ToolpathPlotWidget.set_analysis()` accepts a completed `ProgramAnalysis`
  directly. A new control supplies ordered moves with one-based source lines,
  X as diameter and Z in millimetres. The editor uses `GCodePlotterWidget`
  to parse FANUC text and refresh it after tool library changes. Reframing
  the view reuses the loaded snapshot and playback index.
- The datum mark uses the optional `wcs` label of the active modal state
  during playback. The overview shows a single declared label or `X0 Z0`
  when absent or ambiguous. The view draws programmed coordinates and
  applies no machine work offsets.
- `specs.py` resolves a control spec folder through `machine.control`
  (defaulting to `fanuc_0i_tf`) and rejects unknown or invalid names.
  The main window, `LintEngine`, `GCodeCompleter`, `analysis_prompt.py`
  and both evals receive the loaded `Specs` rather than hardcoding FANUC
  manual citations or loading dialect tables at import time.
- Remaining FANUC-specific assumptions (`readout.py`, shop rules in
  `lint_engine.py`, `verifier.py`'s delete guard, and `T`-word formatting
  in `tool_model.py`) stay concrete until a second controller is chosen.

### Later

| Topic | When |
|---|---|
| Second controller (dialect frontend + specs) | when a second control is selected; add its `specs/<control>/` folder and parser frontend against `ProgramAnalysis`/`Toolpath`, and generalize `readout.py`, `lint_engine.py`, `verifier.py` and `T`-word formatting only then |
| Tool calling | when the evals show the pre-pass is not enough |
| Generate tasks of their own | the eval's parts must differ from the card examples |
| G75 with Z travel and Q0 | lint-clean today; the manual does not say what the control does |
| Rapid through stock | needs the material removed so far: checking against the blank raises false alarms. `stock_model.py` now keeps it for the picture, but takes each tool body as a square quadrant behind the tip, which removes more than a real insert; a check built on it would miss rapids into what a real insert leaves standing |
| Machine profile (travel, max rpm) | when the values are measured, not estimated |
| PDF importer for machine manuals | local only; produces card drafts with `verified = false` for a person to check; the manual never enters the repository |

## Cut from the original plan, and why

- Speculative `DialectParser` base class and Sinumerik support: one control
  today; geometry, `ProgramAnalysis` and spec loading stay clean so a second
  control can plug in once chosen.
- YAML and pydantic: neither is in the standard library; the GUI-free suite
  runs without dependencies.
- `src/` and pytest: no gain over the existing package and unittest.
- Three-level config merge and `active_job.yaml`: tools, chuck limits and the
  program header already hold this; a third copy would drift.
- `num_ctx` raised to 16384: already configurable; raised when a prompt needs it.
- `verified=True` as the loop's result: the linter knows a handful of rule
  families and does not see everything a person must.
