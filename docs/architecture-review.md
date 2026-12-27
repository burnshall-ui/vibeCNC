# Architecture review · 27 December 2026

**Baseline** `d83c092` on local `main`. This is a review of the simulator.
[PLAN.md](PLAN.md) remains the architecture plan. The findings and diagrams
below describe that baseline. No second controller has been chosen.

**Follow-up for findings 1–3.** The app now stops at unsupported units,
planes and unresolved calls. Playback, stock, lint and AI checks share the
limit. F5 and the button now use the same [CAMotics preview](../README.md#camotics-preview).
The operator chose a confirmation before any fallback copy to the VM
share. The remaining findings are open.

**Recommendation.** Keep the single desktop process, the profile registry
and the shared lathe geometry. First make an incomplete simulation visible
to every consumer. A program outside the supported units or plane can
currently produce a plausible path and zero findings. Next settle the two
CAMotics entry points. Then try one narrow slice of a real second dialect
before generalizing the parser.

## Current data flow

Solid arrows show data or actions. Dashed arrows show configuration or reuse.

```mermaid
flowchart TD
    Config["config.yaml + specs"] --> Registry["controls.py"]
    Registry --> Profile["Control and FANUC profile"]
    Main["Main window"] --> Editor["Editor and libraries"]
    Profile -.-> Editor
    Editor --> Adapter["GCodePlotterWidget / 150 ms timer"]
    Adapter --> Parser["GCodeParser + FANUC helpers"]
    Profile -.-> Parser
    Parser --> Analysis["ProgramAnalysis + Toolpath"]
    Analysis --> Plot["ToolpathPlotWidget / stock / tools"]
    Plot -->|parsed signal| Playback["PlaybackController + timeline"]
    Playback -->|frame| Plot
    Playback --> DRO["Position display"]
    Analysis -.->|matching snapshot| Lint["LintEngine"]
    Editor -->|current text| Lint
    Lint -->|pending edit or draft| Fresh["Separate parser instance"]
    Fresh -->|analysis| Lint
    Profile -.-> Lint
    Profile -.-> Assist["AI prompts + verifier"]
    Assist -->|draft and corrections| Lint
    Main -->|F5 after lint| Rewrite["CAMotics rewrite"]
    Main -->|CAMOTICS 3D button| Raw["Raw temporary file"]
    Raw -->|launch fails| Share["VM share"]
    Main -->|explicit VM copy after lint| Share
```

**What already works well**

- [Control](../vibe_cnc/controls.py) pairs registered code with validated
  specs. [Main](../vibe_cnc.py) passes that selection to the editor, libraries,
  plotter, linter and AI client. Parser state stays local to each instance.
- [Toolpath](../vibe_cnc/ir.py) carries moves, arcs, changes and stock.
  [Geometry](../vibe_cnc/arc_geometry.py), [collision](../vibe_cnc/collision.py)
  and [material removal](../vibe_cnc/stock_model.py) work without Qt. Keep
  one implementation for compatible lathe geometry.
- [Lint](../vibe_cnc/lint_engine.py) checks the source, control ID and chuck
  settings before reusing a snapshot. A pending edit gets a fresh analysis
  using the snapshot's tools. [Tests](../tests/test_main_panel.py) exercise
  this race and separate AI drafts. Preserve those tests during extraction.

## Findings in priority order

### 1. High · Unsupported units and planes can pass lint

[ModalState.apply_g](../vibe_cnc/fanuc_modal.py) records G20, G17 and G19.
[FanucRules.findings](../vibe_cnc/fanuc_lint.py) looks for required words
in the header. A later change can leave those checks satisfied.
[The parser](../vibe_cnc/gcode_parser.py) still builds X/Z paths with raw
coordinates. [The readout](../vibe_cnc/readout.py) can display inches while
[the geometry contract](../vibe_cnc/ir.py) requires millimetres and X diameter.
This conflicts with the [documented metric limit](../README.md#simulation-limits).

**Reproduction in the simulator only.** Use a chuck face at −100 mm,
diameter unset, an empty tool table and the default lint policies. Replace
line 4 below with each variant. Both parser and linter used the same profile.

```text
G18 G21 G40 G80 G97 G54
G99 S800 M03
G00 X40 Z2
G20 G01 Z-5 F0.1
G00 X200 Z200
M30
```

| Line 4 | Observed geometry or state | Whole-program lint |
|---|---|---|
| `G20 G01 Z-5 F0.1` | Z ends at numeric −5, modal unit G20 | No findings |
| `G01 Z-127 F0.1` | Z ends at −127 mm, the metric equivalent of −5 inches | Two `CHUCK_COLLISION` findings on entry and exit |
| `G17 G02 X44 Z2 I1 K0` | X/Z arc ending at (44, 2), modal plane G17 | No findings |
| `G19 G02 X44 Z2 I1 K0` | Same X/Z arc, modal plane G19 | No findings |

**First change.** Have the FANUC parser report unsupported execution state
on the source line and mark the analysis incomplete. Stop deriving geometry
at the first unsupported operation. Preserve earlier valid moves and allow
source checks to continue. Display the limit in the plot and playback.
Make it a blocking finding for whole programs, snippets and AI corrections.
An incomplete path cannot establish clearance or remaining stock.

**Acceptance.** Exercise all four rows, a snippet without a header, padded
words, comments, a change after M30 and a normal G18/G21 program. Assert the
diagnostic, last trustworthy move and stock boundary. Keep hand-calculated
[reference expectations](../tests/test_reference.py) unchanged.

### 2. High · Unexpanded calls can change the simulated state

Using the same fixture, `G65 P9010 T0512 F123 S456` produced no line-4
motion and no findings, yet changed the recorded station from 0 to 5,
feed to 123 and spindle command from 800 to 456. `M98 P1000` also produced
no findings or simulated call body. These are observations of the app.
The effect of a specific machine's macro is unknown.

[The parser](../vibe_cnc/gcode_parser.py) calls `apply_auxiliary` before
the non-motion return. [The profile](../vibe_cnc/fanuc_macros.py) already
recognizes calls. [The verifier](../vibe_cnc/fanuc_assist.py) compares literal
calls between drafts, which cannot establish the effect of those calls.

**First change.** Classify calls before applying ordinary motion or tool
semantics. Mark unsupported execution explicitly and keep the last known
state. Decide the handling of mixed blocks from the selected controller's
documentation. Test that arguments alone cannot create a simulated tool
change and that an unresolved call cannot yield a clean verification.
Keep insertion and completion available.

### 3. High · Two CAMotics actions have different destinations and checks

| Action | Local lint | Payload and destination |
|---|---|---|
| CAMOTICS 3D button | Skipped | Raw timestamped file. On launch failure, automatically attempts the configured VM share |
| F5 | Confirms errors | Rewritten temporary file for CAMotics. No VM fallback |
| Ctrl+Shift+S | Runs, allows findings | Original editor text to the VM share |

The [tooltip and handlers](../vibe_cnc.py) describe F5 as doing the same
with lint. In a headless button test with a temporary directory and mocked
launch failure, the button passed the raw file to the share adapter.
F5 invoked lint and the quick simulation adapter. No external process or
share was used.

The [bridge](../vibe_cnc/camotics_bridge.py) rewrote `N20 G96 S150` to
`N20 G97 S150`, left `N20G96S150` untouched and rewrote the comment
`(G96 S150)`. It removed the limit from `N10 G50 S2500` but left
`N10G50S2500` intact. The regex operates on raw lines. Changing a command
while retaining S also changes what the number means.

**First change.** Route both CAMotics actions through one tested preparation
function. Give the profile an explicit compatibility decision for the target.
Reject unsupported conversions or label approximations before launch.
Keep VM copy a separate explicit action. This last point changes existing
behaviour and needs a product decision. Cover compact, padded and commented
words, launch failure, cancellation and byte-for-byte VM output with mocks.

### 4. Medium · The plot and lint can disagree about an unset chuck

With `machine: {}` the [window](../vibe_cnc.py) defaults to a face at −5.
For `G00 X10 Z-10` the corresponding parser recorded one collision.
[LintEngine](../vibe_cnc/lint_engine.py) returned no findings for the same
snapshot in snippet mode. Omitting a guessed boundary is deliberate in
[the lint tests](../tests/test_lint_engine.py). The normal template sets a
face explicitly. An unset **diameter** is a separate, supported case.

**First change.** Resolve one machine setup at startup with a distinct
unconfigured state. Show it consistently in the plot, lint and AI results.
Preserve the current restart notice for saved settings until all consumers
can switch together. Test missing face, configured zero and unset diameter.

### 5. Medium · The view owns parsing and assumes mutable parser fields

[The editor adapter](../vibe_cnc/gcode_plotter.py) owns debounce, parser
construction, cache checks and tool invalidation. `set_tools` writes
`source`, `analysis`, `tool_items` and `tools_available` directly.
[Lint](../vibe_cnc/lint_engine.py) separately checks cache identity and
handles parser exceptions. The plot timer has no matching error path.
A second parser returning a valid snapshot alone would be insufficient.

**First change.** Keep the Qt timer and drawing in the widget. Extract
a GUI-free owner of the current analysis, keyed by source, profile, chuck
setup and tool-library revision. Reuse the current snapshot only for that
key. Keep drafts isolated. Test immediate start during debounce, a tool
edit while paused, a failed analysis followed by recovery, and a draft
that cannot replace the editor path.

### 6. Design constraint · Source line and execution step can diverge

[PlaybackIndex](../vibe_cnc/playback.py) bisects a tuple of source lines.
A synthetic move sequence with lines `[1, 3, 2]` gave no indices for line 2
and indices 1 and 2 for line 3. The current parser groups expanded cycle
moves at one call line, which fits the index. A backend with backward jumps
or repeated subprograms may break that assumption. Modal states and stops
are also keyed by line.

Keep the current index for monotonic programs. Require a trace with a
separate execution index and source location before supporting jumps.
Test repeated visits to one line with different tools and stops. Defer this
work if the next dialect does not require it.

## Dependency boundaries

The static import graph of the entry point and package has **57 files,
123 distinct directed edges and no cycles**. This counts module-level
Python import statements, including package initializers and dialogs.
Function-local imports, Qt signals, dynamic imports, tests and evals are
outside this measurement. An acyclic import graph still permits runtime
feedback, for example between plot and playback.

| Module | Direct local imports | Reachable local modules |
|---|---:|---:|
| `vibe_cnc.py` | 22 | 55 |
| `gcode_plotter.py` | 9 | 29 |
| `controls.py` | 7 | 22 |
| `readout.py`, `macro_data.py`, `ai_client.py` individually | 1 | 23 |
| `stock_model.py` | 5 | 5 |
| `playback.py` | 1 | 1 |
| `ir.py` | 0 | 0 |

Only `controls.py` and `gcode_parser.py` directly import `fanuc_*` modules
outside that family. **14 modules import the registry directly and 18
reach it in total.** For example, importing the readout for a formatting
test also loads the registered parser through `DEFAULT_TOOL_FORMAT`.
This is import coupling. It does not construct a parser or read TOML by
itself.

Before adding another profile, move defaults needed by independent
consumers out of the eager registration path or pass them at construction.
Keep the registry as the place that assembles implementations. Verify in a
fresh interpreter that pure formatting and library helpers work without
loading parser implementations. Avoid a package-wide directory move.

### Where another dialect still touches shared code

| Boundary | Remaining assumption | Acceptance test for another profile |
|---|---|---|
| [IR](../vibe_cnc/ir.py) and [plot](../vibe_cnc/gcode_plotter.py) | X diameter, millimetres, X/Z geometry. Stops and collisions include untyped payloads. Straight collision highlighting relies on move identity | Two equivalent inputs produce the same endpoints, arc sweep, collision line and remaining stock |
| [Readout](../vibe_cnc/readout.py) and [DRO](../vibe_cnc/dro_panel.py) | Raw G96, G98, G20, M05 and a fixed set of motion labels | Different spellings of the same speed and feed modes yield the same numbers with profile-specific labels |
| [Registration](../vibe_cnc/controls.py) and [specs](../vibe_cnc/specs.py) | `Profile.macros` names a FANUC type, AI helpers are a module, dialect tables use G and M keys | Test one real alternative including an unsupported capability. Decide the minimal interface from that evidence |
| [AI and verification](../vibe_cnc/verifier.py) | Single fenced program, protected M codes, shop policies and saved prompts. Eval tasks and mutations are FANUC examples | Reject mismatched specs before sending. Test deletion checks with and without cards using profile-specific examples |
| [Export](../vibe_cnc/camotics_bridge.py) | F5 applies FANUC substitutions regardless of profile | Unsupported destinations have an explicit outcome with no launch or implicit copy |

## Proposed data flow

Keep the existing process and the tested geometry. The proposed analysis
owner coordinates parsing and cache validity. The profile supplies the
meaning of controller words. Views consume completed results, including
the limits of what could be simulated.

```mermaid
flowchart TD
    Setup["Startup: control, specs, machine and tools"] --> Session["Editor analysis owner"]
    Editor["Editor text / tool revision / Qt timer"] --> Session
    Session --> Parser["Selected parser"]
    Parser --> Result["Analysis: moves, display state, stops, coverage"]
    Result --> Plot["Plot and stock"]
    Result --> Play["Playback and readout"]
    Result --> Lint["Shared lint + profile rules"]
    Setup --> Draft["Isolated AI draft analysis"]
    Draft --> Lint
    Lint --> Verdict["Findings and incomplete regions"]
    Verdict --> UI["Editor and verification result"]
    Result --> Export["Explicit destination and compatibility check"]
    Verdict --> Export
    Export --> Cam["CAMotics preparation"]
    Export --> VM["Requested VM copy of original text"]
```

## Extraction order

| File at review baseline | Size | Recommendation |
|---|---:|---|
| [Main window](../vibe_cnc.py) | 1,162 lines | First unify simulation export actions, then separate document open/save and recent files. Keep Qt wiring and shortcuts in Main |
| [Plotter](../vibe_cnc/gcode_plotter.py) | 1,004 | Extract analysis ownership first. Separate navigation and hit testing only if independent tests justify it. Keep the rendering cache and redraw logic together |
| [AI client](../vibe_cnc/ai_client.py) | 707 | Defer splitting backend transports until one changes. Preserve common prompt selection and error behaviour |
| [FANUC parser](../vibe_cnc/gcode_parser.py) | 618 | Add coverage and call classification first. The next cohesive extraction is contour-cycle orchestration from `_read_contour_cycle` through `_contour_points` |

## Effort to test a second controller

Planning ranges below are engineering estimates for one developer familiar
with the app. They assume an available dialect reference and independent
fixture programs, a metric X/Z lathe, monotonic execution and compatible
tool geometry. They exclude machine validation and external controller
integration. The phases are incremental.

| Phase | Estimate | Exit condition |
|---|---:|---|
| Current-profile correctness and export decisions | 3–6 days | Findings 1–4 have regression coverage, explicit incomplete results and consistent destination behaviour |
| Shared analysis and display boundary | 3–5 days | Findings 5–6 have an ownership test and a documented ordering constraint. The readout accepts equivalent modal meanings |
| Second-profile proof of concept | 4–8 days | One independent fixture exercises tool selection, rapid, feed, both arc directions, stop and end in the shared view. One invalid fixture demonstrates blocking diagnostics |
| Broader support | Scope after the proof | Catalogue actual cycles, compensation, offsets, macro semantics, AI examples and export targets. Estimate each from real samples |

The third phase establishes feasibility only. A controller with radius
input needs explicit conversion tests. A controller with control flow,
additional axes or materially different compensation needs a fresh estimate.
Choose the actual controller family, software variant and one representative
program before starting that phase. Keep the profile unavailable for normal
use until unsupported operations are visible and tested.

## Verification record

- Local baseline passed 784 GUI-free tests and 1,159 tests with offscreen
  Qt, including the GUI-free tests. Ruff F/E9 passed. See the
  [test commands](../CONTRIBUTING.md#tests).
- Additional probes used the line-4 variants above, omitted chuck settings,
  a synthetic playback index, the bridge's text transformation and a Qt
  window with mocked launch and share adapters. These observations are
  review evidence. The proposed regression tests remain to be implemented.
- No live AI backend, second production parser, external simulator,
  network share or machine was used for the probes. The review does not
  validate a machine program.
