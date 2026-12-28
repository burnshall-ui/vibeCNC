# Vibe CNC architecture and roadmap

This is the project's architecture plan. Where older design notes differ,
follow this document. The implemented profile is **FANUC 0i-TF, G-code
system A**. No second controller has been selected.

Vibe CNC simulates. A person must verify every program before machine use.
See the [safety warning](../README.md) and [model limits](../README.md#the-control-model).
Manual checks, automated tests and model evaluations cannot establish
machine-specific behaviour on the Takisawa.

## How a program reaches the screen

1. [The main window](../vibe_cnc.py) loads the settings, tool and macro
   libraries and control specs. The editor analysis and linter share the
   [chuck setup](../vibe_cnc/chuck.py). Editor changes schedule a parse. Starting
   playback requests the current text immediately. Editing text or tools
   resets playback.
2. [GCodeParser](../vibe_cnc/gcode_parser.py) reads FANUC blocks, follows
   modal state, expands cycles and records a completed `ProgramAnalysis`.
   All moves in a cycle carry the source line of its call.
   [Execution limits](../vibe_cnc/fanuc_support.py) are checked before
   applying the block or expanding a referenced contour. A snapshot with
   `limit` retains all source blocks and only the known execution prefix.
   The limit records both the unsupported source line and the first block
   that cannot be executed. Plot, playback and lint use the same boundary.
3. [Playback](../vibe_cnc/playback.py) indexes moves and tool changes by
   line. Its controller handles stops, cycle steps, seeking and speed.
   Qt drives the timers. The position display and plot share the same
   modal state, including across skipped contour lines.
4. [EditorAnalysis](../vibe_cnc/editor_analysis.py) owns the editor parser, pending
   source and snapshot. [The plotter](../vibe_cnc/gcode_plotter.py) renders it.
   [The linter](../vibe_cnc/lint_engine.py) can reuse it when the text
   and chuck settings match. If an edit is still waiting for the plot,
   lint parses the current text with the editor's tool data. Each generated
   draft gets its own analysis.

Keep simulation decisions in standard-library modules so they run in the
[GUI-free suite](../CONTRIBUTING.md#tests). Qt and Matplotlib handle user
interaction and drawing. The application stays a single desktop process.
The tool and macro libraries live in [JSON files](../tools/). Machine
settings live in `config.yaml`, seeded from the [template](../config.example.yaml).
Keep a single linter and a single settings file. A second set of rules or
an additional job configuration would duplicate the tool library, machine
settings and program header.

## Implemented steps

### A. Diagnostics and generation

[Diagnostic](../vibe_cnc/diagnostics.py) carries a one-based line number,
stable rule ID, severity and message. A token, suggested fix and related
code are optional. Severity follows the consequence.

| Level | Examples | Blocks `lint_clean` |
|---|---|---|
| ERROR | Chuck collision, invalid cycle reference, missing units | Yes |
| WARNING | Unexpected work offset, code after program end | Yes |
| INFO | G76 parameter reminder | No |

- [lint_cycles.py](../vibe_cnc/lint_cycles.py) checks written cycle words,
  including decimal points, ranges and grooving steps. A drawable move
  can still have an invalid word.
- [lint_machine.py](../vibe_cnc/lint_machine.py) checks executed spindle
  state, compensation and clearance. A skipped return move gives no
  clearance credit. Tool changes use the position before indexing.
- The editor always lints a whole program. The generation caller explicitly
  chooses program or snippet. Snippets skip header, spindle start, G50
  before G96, program end, final retract and open compensation at the end.
  Cycle, tool-change and configured chuck checks still run.
- [policies.md](../policies.md) is input to AI review. Executable rules
  come from Python, configuration and cycle cards.

[The verifier](../vibe_cnc/verifier.py) expects one fenced code block.
It lints the draft, then allows up to three corrections in the same
conversation. Repeated findings, an unusable answer or a backend failure
can stop the loop early. The deletion check compares cycle block counts,
distinct T words including offsets, protected M-code counts, unsupported
modes, macro calls by type and literal P number, and the presence of a
program end against the draft. It cannot establish that the call order, arguments or effects are
equivalent. Rejections count against the limit. The verifier
chooses the eligible attempt with the fewest errors, breaking ties by
warning count. The operator chooses what to put in the editor.

[ai_worker.py](../vibe_cnc/ai_worker.py) runs requests off the UI thread.
[assist_format.py](../vibe_cnc/assist_format.py) formats answers, findings
and diffs. [ui_styles.py](../vibe_cnc/ui_styles.py) holds main-window
styling and scaling.

### B. Control specifications

[controls.py](../vibe_cnc/controls.py) resolves `machine.control` at
startup. See [Selecting a controller](../README.md#selecting-a-controller)
for the local YAML setting. Each ID in `_PROFILES` binds a parser type,
required cycle cards, a lint rule class, editor syntax, completion rules,
macro syntax, position display adapter and the AI helpers for that control.
The parser type supplies the tool format used by the rest of the profile. [specs.py](../vibe_cnc/specs.py) loads the matching TOML data.
An unregistered ID, invalid specs or missing required cards stop startup.
The sole implemented profile is [fanuc_0i_tf](../specs/fanuc_0i_tf/).

[LintEngine](../vibe_cnc/lint_engine.py) handles analysis reuse, parse
failures, chuck collisions, deduplication and ordering for every profile.
[FanucRules](../vibe_cnc/fanuc_lint.py) interprets shop policies, applies
source checks even after geometry failure, and runs execution checks on
successful analyses. [EditorSyntax](../vibe_cnc/gcode_text.py) supplies
highlight spans, length-preserving casing and the suffix inserted on Enter.
The Qt editor converts Python indices to UTF-16 offsets and applies the theme.

[FanucCompletion](../vibe_cnc/fanuc_completion.py) selects starters, prefixes,
axis hints, G/M descriptions, tools and macro calls. The Qt adapter supplies
current tool and macro rows and replaces the prefix reported by the same
rules. [FanucTools](../vibe_cnc/fanuc_tools.py) reads the station and formats
the complete call. The table, tool dialog, parser, plot and position display
share that format. Keep the complete word for verification so changing only
the offset remains visible to the deletion check.

[FanucMacros](../vibe_cnc/fanuc_macros.py) defines the call types, number
range and address used by the library, dialog, insertion, completion and
correction checks. [fanuc_assist.py](../vibe_cnc/fanuc_assist.py) supplies
examples, generation defaults, cycle recognition and the deletion check.
The verifier owns the conversation, retry limit and ranking. Check saved
prompt overrides and shop policies when adding a control.

The editor and linter share one `Control`. Each gets a separate parser
when needed. Completion and AI prompts use the same specs. The verifier
uses the editor's linter, and both evals resolve the same profile even
when `--no-cards` omits reference text from prompts. A cached analysis
must match the control ID, source and chuck settings. Untagged or foreign
snapshots can be displayed but must be parsed again before lint.

- [dialect.toml](../specs/fanuc_0i_tf/dialect.toml) supplies code
  descriptions for autocomplete and prompts.
- The [G70–G76 cards](../specs/fanuc_0i_tf/cycles/) describe block forms,
  words, units, ranges, assumptions, sources and executable examples.
  See [G76](../specs/fanuc_0i_tf/cycles/G76.toml) for packed fields.
  [test_specs.py](../tests/test_specs.py) checks every example.
- The cards cite the FANUC 0i-F lathe manual B-64604EN-1/01, section 4.2.
  Keep assumptions unverified until checked on the actual machine.
  Keep manuals out of the repository. Record facts and section references
  in English, with English and German keywords for prompt selection.

[fanuc_blocks.py](../vibe_cnc/fanuc_blocks.py) keeps raw text, executable
text and written words together. The parser and lint checks agree on
comments and padded codes such as `G075`. The original spelling still
matters for decimal points and commented-out signals.
[fanuc_modal.py](../vibe_cnc/fanuc_modal.py) owns modal groups, auxiliary
words, display snapshots and repeated G90/G92/G94 targets. Each parse and
isolated contour read starts with fresh state. [fanuc_cycle_calls.py](../vibe_cnc/fanuc_cycle_calls.py)
decodes G74/G75/G76 setups and cutting blocks. These cycles and ordinary
moves share the X/Z and U/W target calculation on `Block`.
[fanuc_arcs.py](../vibe_cnc/fanuc_arcs.py) resolves signed R and I/K words
into absolute arcs. [fanuc_contours.py](../vibe_cnc/fanuc_contours.py)
indexes N labels and checks G70–G73 references and contour direction.
[fanuc_cycles.py](../vibe_cnc/fanuc_cycles.py) calculates cycle passes.
The parser owns modal state and decides which rows are skipped.
A missing P or Q in a cycle call yields `CYCLE_REFERENCE_MISSING`.
Unknown labels yield `CYCLE_BLOCKS_MISSING`. Without a known contour range,
later rows can remain visible and the resulting path is uncertain.
Fractional labels produce `CYCLE_REFERENCE_INVALID`. A rejected arc
invalidates the contour for cycle expansion so the simulator never uses
its chord as a replacement cut. Oversized G71/G72 calls raise
`ROUGHING_LIMIT` before recording any passes.

### C. Cards in prompts

[spec_context.py](../vibe_cnc/spec_context.py) selects up to three cards
per message. Generation uses explicitly named cycles first, then keywords
when none are named. For example, an M20 thread request selects G76.
Reviews use cycles in executable text. Corrections can add previously
unseen cards named by blocking findings.

[analysis_prompt.py](../vibe_cnc/analysis_prompt.py) builds the review
message for the app and review eval. The three [backends](ai-backends.md)
share this logic. Keep selection deterministic and independent of tool
calling. Measure prompt changes with the [evals](evals.md) before and after
using the same inputs. Keep training and PDF retrieval outside the app.

### D. Program analysis and toolpaths

[ir.py](../vibe_cnc/ir.py) defines the contract. `parse()` returns
`Toolpath`. `analyze()` returns `ProgramAnalysis`, which contains that path
plus source, blocks, modal state, stops, warnings, collisions, program end,
cycle lines, chuck settings and the tool snapshot.

- `Toolpath` holds ordered straight moves and arcs, a separate compensated
  path, tool changes, optional stock and skipped contour lines. Points
  are `(X diameter, Z)` in millimetres. Arc centres are absolute and radii
  are in millimetres. Move purpose describes the operation independently
  of the word that produced it.
- Collisions are diagnostics. [collision.py](../vibe_cnc/collision.py)
  clips paths against the chuck. [compensation.py](../vibe_cnc/compensation.py)
  computes nose offsets. [arc_geometry.py](../vibe_cnc/arc_geometry.py)
  centralizes sweep direction, full circles, sampling and extrema.
- The old dictionary representation survives only in
  [tests/old_paths.py](../tests/old_paths.py). Preserve the independently
  calculated expectations in [test_reference.py](../tests/test_reference.py).

## Rendering and playback

`ToolpathPlotWidget.set_analysis()` accepts a completed snapshot without
constructing a parser. `GCodePlotterWidget` schedules a refresh on the Qt
timer. `EditorAnalysis` reuses a snapshot for the same source, control, chuck
and tool library. Changing tools invalidates the editor snapshot. A failed
parse clears the displayed geometry and can be retried on the same text.
A supplied external snapshot keeps its own tools until editor text takes over.
Reframing reuses the loaded analysis and playback index.

| Module | Responsibility |
|---|---|
| [plot_geometry.py](../vibe_cnc/plot_geometry.py) | View limits, nearest path, work coordinate labels and material profiles |
| [stock_model.py](../vibe_cnc/stock_model.py) | Remaining inner and outer radii along Z after completed moves |
| [plot_stock.py](../vibe_cnc/plot_stock.py) | Blank, hatched section and turned surface |
| [tool_shape.py](../vibe_cnc/tool_shape.py) and [plot_tools.py](../vibe_cnc/plot_tools.py) | Tool outlines, reusable artists and change markers |
| [readout.py](../vibe_cnc/readout.py) | Format the selected profile's `ReadoutState` (station, speed, feed, units and modal labels) |
| [timeline.py](../vibe_cnc/timeline.py) | Playback progress, seeking and speed controls |

The datum shows the active `wcs` label during playback. The overview shows
a single declared label or `X0 Z0` if absent or ambiguous. Coordinates
remain in the programmed frame. Playback uses display intervals. Material
changes when a move completes. The stock model approximates insert clearance
from tool codes and falls back to a square shoulder where necessary. The
chuck check is independent of this display model.

## FANUC dependency inventory

The registry prevents a TOML-only profile from running. Before registering
another parser, review the following dependencies for that control.
Paths are relative to [vibe_cnc/](../vibe_cnc/) unless linked elsewhere.

### Execution and checking

| Area | Current dependency | Check for a second control |
|---|---|---|
| Selection | `controls.py` registers FANUC. [The template](../config.example.yaml) and [main window](../vibe_cnc.py) select it. `dialogs/settings.py` has no controller selector. | Add a profile only when its parser, specs and checks agree. |
| Parser construction | `Control.new_parser` supplies the editor, pending edits and draft checks. A contour uses a separate reader of the same parser type. | Verify parser isolation, tool updates and the control ID on each snapshot. |
| Source and motion | `fanuc_blocks.py` reads comments, words, STOCK, pauses and ends. `fanuc_modal.py` interprets groups and block repeats. `gcode_parser.py` dispatches cycles, non-motion blocks, contour skipping and G41/G42. | Verify source rows, units, diameter conversion, stop precedence, compensation and modal persistence. |
| Cycles and arcs | `fanuc_contours.py`, `fanuc_arcs.py`, `fanuc_cycle_calls.py` and `fanuc_cycles.py` encode P/Q references, R sign, I/K offsets, packed fields, return paths and pass limits. | Test each control against independent geometry fixtures, including failure cases. |
| Lint | `fanuc_lint.py` uses FANUC words, end codes, headers, G50/G96 and G76. `lint_cycles.py` interprets packed fields and G74/G75 blade steps. `lint_machine.py` interprets spindle, compensation, tool changes and reference returns. | Separate configurable shop expectations from execution semantics and test whole programs and snippets. |

### Editor, display and external consumers

| Area | Current dependency | Check for a second control |
|---|---|---|
| Editor | `FANUC_SYNTAX` in `gcode_text.py` recognizes parentheses, semicolons and address words. `fanuc_completion.py` combines spec data with starters, prefixes, axis hints and macro calls. | Test compact blocks, comments, completion and inserted text in each dialect. |
| Tools | `fanuc_tools.py` splits station and two offset digits. The library stores numeric stations and offsets. `tool_data.py` supplies tip orientations to compensation and `stock_model.py`. FANUC lint messages still refer to T words. | Check the selected [tool library](../tools/tools.json), offset syntax and tool-post orientation together. |
| Macros | `fanuc_macros.py` interprets M98/G65 and P numbers from [macros.json](../tools/macros.json). | Check editing, filtering and insertion separately from execution support. |
| Display | `fanuc_readout.py` maps FANUC modal groups and move purposes to `ReadoutState`. The main window labels M01. | Supply a readout adapter and verify speed, feed, station lookup, motion labels and optional stops. |
| AI and verification | `fanuc_assist.py` selects FANUC defaults, reference words, examples and the draft inventory. The shared loop expects a single fenced program and accepts protected M codes from the linter. | Review default and saved prompts, [shop rules](../policies.md), snippet boundaries and deletion checks together. |
| Simulation export | [fanuc_export.py](../vibe_cnc/fanuc_export.py) prepares the preview and describes spindle approximations for confirmation. Both launch paths share one handler. VM copies always use the original text and require explicit action. | Verify each destination independently. These substitutions do not translate an entire dialect. |
| Evaluation | [Review mutations](../evals/review_eval.py), [generation tasks](../evals/generate_eval.py), [programs](../programs/) and [fixtures](../tests/fixtures/) exercise the current profile. | Keep these as FANUC regressions and add independent cases for each new profile. |

### What can stay shared

- `ir.py`, `playback.py` and `timeline.py` depend on ordered moves,
  one-based source lines and normalized stop kinds. A controller that
  repeats or jumps between source rows needs an execution-order review.
- `ToolpathPlotWidget`, `plot_geometry.py`, `plot_stock.py`, `arc_geometry.py`,
  `collision.py` and `compensation.py` use the lathe coordinate convention.
  Normalize units, plane, direction, tool geometry and side before reuse.
  The optional `wcs` field labels the datum only.
- `FANUC_YELLOW` in settings and widgets is a theme key. ISO insert and
  holder parsing in `tool_shape.py` describes tools. Neither chooses a
  parser. Worker scheduling and diagnostic ranking are also shared.

## Next steps

1. **Second controller.** Once selected, implement its parser and profile
   against `ProgramAnalysis` and `Toolpath`. Test its output in the shared
   view. Revisit control selection, modal readout, shop rules, prompt
   selection, the verifier's deletion checks and tool-word formatting.
   Define a common parser interface from the two actual implementations.
2. **Independent generation tasks.** Choose parts that differ from card
   examples. Consider tool calling only if measured results justify it.

### Open questions

- **Cycle timing** needs effective feeds per move, including finishing
  contour feeds, thread lead and measured machine rates.
- **Rapid travel through stock** needs a conservative remaining-material
  model. The display approximations can remove too much material and hide
  an intersection. The initial blank alone would report already-cut areas.
- **Machine-specific checks** need confirmed travel, spindle limits and
  turret clearance. G75 with Z travel and Q0 also needs confirmation.
- A future local manual importer could propose unverified card drafts for
  human review. Keep source manuals out of version control.
