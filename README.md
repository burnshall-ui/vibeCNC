# Vibe CNC

A desktop simulator and editor for FANUC lathe programs (0i-TF, G-code
system A), with a rule-based checker and optional AI review and generation.

[![CI](https://github.com/burnshall-ui/vibeCNC/actions/workflows/ci.yml/badge.svg)](https://github.com/burnshall-ui/vibeCNC/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

> [!WARNING]
> Vibe CNC simulates; it does not prove a program safe. The collision check,
> the lint rules and the AI review are heuristics, and a language model writes
> plausible G-code that can be wrong about your tools, offsets, chuck and
> stock. Before a program reaches a machine, read every line, check the tool
> table and work offsets on the control, dry-run it well clear of the part,
> and keep a hand on feed hold. The authors accept no liability for crashes,
> scrapped parts or injury.

![Vibe CNC: a turning program in the editor beside the simulation, which shows the insert cutting a roughing pass of G71 on a half section of the shaft, the position display above it and the timeline below; under the editor the program check says that there are no findings](docs/images/vibe-cnc.png)

## Features

- **Editor** with syntax highlighting, find and replace, autocomplete and
  editable tool and macro libraries. After a crash the next start offers
  the changes that were not saved.
- **2D simulation** with a scaled toolpath, tool outlines and block-by-block
  playback. Upcoming moves appear faint and the active move is yellow.
  Each completed cut updates the hatched section above the centre line
  and the turned surface below it.
- **Position display and timeline** showing X and Z, active tool, spindle
  speed, feed and modal codes. Seek within a cycle or play at 0.5×, 1×, 2×
  or 5× speed.
- **FANUC cycles** G70–G76, G83, G84, G90, G92 and G94, plus G32 threading,
  G41/G42 tool nose radius compensation, and chamfers and roundings
  written as `,C` and `,R`.
- **Local lint** for header codes, units, work offset, spindle limits,
  retraction, cycle words, contours, protected M-codes, chuck collisions, and
  depth of cut, feed and cutting speed against the limits in the tool table.
  Findings include a severity, a rule ID and, where available, a suggested fix.
  The list under the editor follows the program while you type. Click
  a finding to go to its line.
- **Optional AI** for program review and code generation. Generated drafts
  go through local lint and up to three rounds of correction.

Nothing the AI writes goes into the editor by itself. *Lint clean* means
there are no errors or warnings. Informational hints may remain.

## Installation

Use Python 3.11 or newer. From a terminal, clone the repository and enter it.

```bash
git clone https://github.com/burnshall-ui/vibeCNC.git
cd vibeCNC
```

Choose one way to start the app from the repository root.

| Platform | Command | Environment |
|---|---|---|
| macOS or Linux | `bash run.sh` | Uses an existing `.venv`, otherwise creates or reuses `venv` |
| Windows | `.\run.bat` | Creates or reuses `venv` with the Python launcher |

The scripts install [requirements.txt](requirements.txt) before starting
the app. For manual installation and a quick check, see
[CONTRIBUTING.md](CONTRIBUTING.md#setup). The [Linux CI job](.github/workflows/ci.yml)
lists the system packages used for offscreen Qt tests on Ubuntu.

The first start creates `config.yaml` from [config.example.yaml](config.example.yaml).
Settings are saved locally. Existing configurations keep their own values.

## First simulation

1. Open [fanuc_stops.nc](tests/fixtures/fanuc_stops.nc) with **Ctrl+O**.
   The `(STOCK D34 L50 Z0.5)` comment defines a 34 mm diameter blank,
   50 mm long, with its front face at Z0.5. `B20` adds the bore of a tube.
   You can inspect the blank
   even before adding moves to a new program.
2. Turn off **SINGLE BLOCK**, turn on **OPT STOP** and press **CYCLE START**.
   With **SINGLE BLOCK** on, each press runs one block and goes past comments.
   Playback pauses at `N110 M01`. Resume to reach `N120 M00`, which always
   pauses. **FEED HOLD** pauses manually. **Esc** resets playback.
3. Try [fanuc_two_diameters.nc](tests/fixtures/fanuc_two_diameters.nc).
   Click or drag on the timeline to inspect a cut. Click a line or an arc
   in the plot to jump to its source. Editing the program or changing the
   tool library resets playback.
4. Delete the `M30` near the end and watch **CHECK** under the editor. Click
   the finding to go to its line, and point at it to see the suggested fix.

These fixtures assume an external turning tool at T01 and have only been
tested in the simulator. The plot uses millimetres, with Z horizontal and
X shown as diameter. During playback the zero marker follows the active work
coordinate label. With no label or several labels in the overview it shows
`X0 Z0`. The simulator does not apply machine work offsets.

## AI assistance

The editor, simulation and linter work without a backend. The template selects
Ollama. Use **Settings → AI → Offline Mode** to disable analysis and generation
requests. See [AI backends](docs/ai-backends.md) for Claude, Ollama and
OpenAI-compatible servers, including connection tests and key handling.

- **AI ANALYZE** lints the entire editor locally. The backend receives the
  selection, or the start of the program up to 8,000 characters on complete
  lines, along with the tool table, [shop rules](policies.md) and control
  reference. Check which data may leave your shop.
- **AI GENERATE** uses the request in the assist box. An empty box sends
  a built-in G71 example request. Tick *Generate a piece of a program*
  only for a fragment. This skips whole-program checks such
  as the header, spindle start and program end. Tool-change clearance and
  chuck checks still apply. The selected profile supplies the generation
  instructions unless you set `ai.generate_prompt`. See [prompt settings](docs/ai-backends.md#what-the-backend-receives).

## Controls

On macOS, use Command for the Ctrl shortcuts shown below.

| Key or gesture | Action |
|---|---|
| Space · F · Esc | Cycle start · feed hold · reset |
| Ctrl+N · Ctrl+O | New program · open |
| Ctrl+S · Ctrl+Alt+S | Save locally · save under another name and continue with that file |
| Ctrl+L | Lint now and write the findings with their fixes to the assist panel |
| Ctrl+J | Fold or open the tools, macros and assist panel |
| Wheel · drag in the plot | Zoom at the pointer · pan |
| Right click · double click in the plot | Half-section and fit menu · fit the view |
| Ctrl+F · Ctrl+H | Find · find and replace |
| Ctrl+Space | Suggest G/M codes, tools after `T` and macros after `M98 P` or `G65 P`. Use ↑/↓ to choose, Enter or Tab to insert, Esc to close |
| Enter · Ctrl+Enter in the assist box | Analyse the editor · generate from the request |
| Ctrl++ · Ctrl+- | Larger · smaller text |
| F5 or CAMOTICS 3D | Lint and request a [CAMotics preview](#camotics-preview) |
| Ctrl+Shift+S | Lint and write the editor contents to the simulation share (`paths.sim_share`), even with findings. Use Ctrl+S separately to save the local file |

### Unsaved changes

Only you write to the program file. Every few seconds the app puts unsaved
changes into a separate copy in `VibeCNC/recovery` in your user data folder
(macOS: `~/Library/Application Support`, Windows: `%LOCALAPPDATA%`, Linux:
`~/.local/share`). Saving, discarding or closing removes the copy. If one is
left after a crash or a power cut, the next start asks whether to restore it.

### CAMotics preview

F5 and the CAMOTICS 3D button run the same checks. A parser failure or a
simulation limit blocks the preview. Other lint errors require confirmation.
The FANUC profile also asks before approximating spindle commands. In the
preview file it removes standalone `G50 S…` limits and changes `G96` to
`G97`, keeping the S number as RPM. **Spindle behaviour differs from the
original.** Ambiguous G50 blocks are refused. This preview is for simulation
only and cannot translate a complete controller dialect.

If CAMotics fails to launch and a VM share is configured, the app asks
before copying the **original editor text** to a timestamped file there.
The default is No. Declining a preview never triggers a copy. Ctrl+Shift+S
remains a separate, explicit copy command.

## Configuration

### Selecting a controller

1. Close Vibe CNC. Open `config.yaml` next to `vibe_cnc.py`. The app creates
   this local file from [config.example.yaml](config.example.yaml) on first
   launch. Later changes to the template leave your local settings intact.
2. Set `control` inside the existing `machine` section. Keep its other keys,
   including the chuck dimensions. There is no selector in the Settings dialog.

   ```yaml
   machine:
     control: fanuc_0i_tf
   ```

3. Save the file and restart the app. The profile selects the parser, lint rules,
   position display adapter, completion rules, tool number format, syntax
   highlighting and specifications used by AI prompts. Review the machine
   limits and shop policies separately when changing setups.

`fanuc_0i_tf` (FANUC 0i-TF, system A) is the only supported ID and the
default if the key is missing or blank. If startup reports an unknown ID,
restore the value above. For missing or invalid cycle cards, check the
[profile files](specs/fanuc_0i_tf/). Adding a folder alone cannot enable
a new controller. See [controller registration](vibe_cnc/controls.py).

### Machine and shop settings

- `machine.chuck_z_limit` locates the chuck face in millimetres. Zero is a
  valid position. With the key omitted or set to `null`, the plot shows no
  chuck zone and the linter skips chuck collisions. Both displays indicate
  the missing measurement. Set it in **Settings → Machine** and restart.
- `machine.chuck_diameter` is the measured outside diameter over the jaws.
  With a configured face and an unset or nonpositive diameter, every
  diameter behind the face counts as blocked.
- `policies` sets the expected header codes, units, work offset and protected
  M-codes. The AI reviewer reads [policies.md](policies.md). The linter reads
  configuration, cycle cards and Python rules. Editing the Markdown alone
  leaves lint results unchanged.

### Tools and offsets

[tools/tools.json](tools/tools.json) supplies the simulation geometry.
In the `fanuc_0i_tf` profile, the tool editor accepts stations 1–999 and
offsets 00–99. These are simulator limits. Check the station and offset
against your control. Double-clicking a row and completing `T05` both insert
`T0512` for station 5 with offset 12. The parser uses station 5 for tool
geometry. The last two digits select the offset in the written call.
Choose speed and feed separately for the operation. The limits of a tool are
what the lint compares them with: `vc_max` in m/min, `f_max` in mm per
revolution (the largest lead of a threading tool), and `ap_max`, the depth of cut
**in diameter**, so 2 mm are 1 mm per side. A limit of 0 is not checked.

A missing `offset` field in an older record defaults to 01. An explicit
zero stays 00. An invalid offset appears as `?` in the table. Correct it
in the tool editor before inserting the tool. Completion skips invalid
calls and stays silent inside comments.

| Tool | Fields used to draw it |
|---|---|
| Turning | ISO holder code in `holder` and insert code at the start of `name`, e.g. `PCLNR2525` and `CNMG1204...` |
| Drill | Diameter in `d_mm` |
| Grooving or parting blade | `width_mm` and a corner reference without a tip number |
| Boring bar | Holder code with the bar's diameter in front, e.g. `A12M-SCLCR06`; `min_bore_mm` for the fit check |
| Threading | Laydown insert and holder codes, e.g. `LT16ERAG60` and `LSASR2525M16` |

Nose radius compensation uses `insert_radius_mm` and the FANUC tip number
`nose_direction`. The table follows the simulator's
[tool-post orientation](vibe_cnc/tool_data.py).

| Tip | Programmed point relative to the radius centre | Typical tool |
|---|---|---|
| 1 · 2 · 3 · 4 | −X+Z · −X−Z · +X−Z · +X+Z | 2 = OD turning, 3 = boring |
| 5 · 6 · 7 · 8 | −X · −Z · +X · +Z | facing and grooving |
| 0 · 9 | on the centre | probe, or no compensation wanted |

Tool-post orientation can differ between machines. Check the convention
against your control. When compensation needs a missing or invalid tip
direction, the simulator falls back to the centre and warns. An explicit
zero is valid.

### Macro calls

The FANUC profile supports inserting `M98 P…` and `G65 P…` from the
[macro library](tools/macros.json). Double-click a row or use Ctrl+Space
after the P address. A legacy record without a call type defaults to
`M98`. Correct unknown types or out-of-range numbers in the macro editor
before inserting them. The simulator does not execute macro bodies.

## The control model

The [FANUC profile](specs/fanuc_0i_tf/) supplies code descriptions for
autocomplete and cycle cards for lint and AI prompts. The cards cite the
FANUC Series 0i-MODEL F lathe manual (B-64604EN-1/01, section 4.2).
They remain `verified = false` pending checks on the actual 0i-TF Plus.

### Simulation limits

- Simulation supports metric X/Z geometry. It stops before the first
  executed block it cannot follow: every G-code that is neither simulated
  nor known to leave the path alone, such as `G20`, `G53`, `G68`,
  boring and side drilling (`G85`–`G89`), calls (`G65`, `M98`, `M198`), macro variables
  and statements (`#100`, `IF`, `GOTO`) and lines given by their angle (`,A45.`).
  Unknown M-codes belong to the machine builder and stop nothing.
  A limit inside a referenced contour stops the entire cycle before its
  first pass. The plot identifies the
  unsupported word and line. **The path, remaining stock and collision
  results cover only the earlier moves.** Lint reports
  `SIMULATION_INCOMPLETE` even for snippets and continues source checks.
  Work coordinate labels do not translate the toolpath into machine coordinates.
- Where the tool stands before the first `G00` that places both X and Z is not known, nor
  after `G28` or `G30`. No path is drawn from there: the tool appears where the program
  sends it. The way to that point is not checked.
- `G83` and `G84` work with R counted from the start level, as G-code system A does. The
  pecks are drawn one after the other: how far the control backs off between
  them is set by machine parameters. Holes beside the centre line are drawn as a path
  and leave the displayed stock unchanged, and the C axis does not show.
  A tap's pitch and size are read from its name, such as `M10x1`, for tools of
  type `thread_form`. CAMotics gets no preview of a program with these cycles.
- Chamfers and roundings at the end of a `G01` move are simulated: `,C1.` and
  `,R2.` between any two straight moves, and `I`, `K` or `R` without the comma
  between a move along X and one along Z. Their sign must match the next
  move. Two forms stop the simulation because their meaning depends on the
  machine: `C` without a comma may be the C axis, and `I` or `K` under G41/G42 a
  compensation direction. CAMotics gets no preview of a program with corner words.
- A G-code missing from G-code system A is reported as `UNKNOWN_G_CODE`, and
  a word that is not one letter and one number, such as `X36..`, `Z--12.` or an
  `X` without a value, as `MALFORMED_WORD`. The simulation stops before both.
- The dashed G41/G42 path joins straight moves on inside corners and outside
  up to a right angle. Sharper outside corners and corners with an arc that
  is not tangent stay open.
- G76 uses straight infeed. G74/G75 bottom relief is omitted. G73 spaces
  passes evenly.
- The simulator skips G71/G72 calls requiring more than 1,000 roughing
  layers before the final contour. It also rejects I/K arcs with zero
  radius or inconsistent endpoint radii and skips cycles using those arcs.
  Run local lint to see errors. These paths are incomplete, so their
  remaining stock and collision results are incomplete too.
- The chuck check uses the configured chuck boundary. It does not model
  turret swing clearance.
- With a `STOCK` comment, rapid moves are checked against the material left by
  then, and shown in red. The check looks at the programmed point, both corners
  of a blade and the full width of a drill, not at the rest of insert and holder.
  It also reports a boring bar that does not fit its bore (the diameter from
  the holder code, `A12M-…`, and the minimum bore in the tool table) and a tap
  without a hole of its size and depth. Where a thread or a tool of unknown
  shape has cut, nothing is reported. **No finding is no proof of a safe program.**
- Depth of cut is measured on that material too, across the feed and held over at
  least 1 mm. Drills, blades and threads have no depth limit. Moves through the
  air are not judged. Without a `STOCK` comment only cycles are checked: their
  feed and speed, and the `U` or `W` of `G71` and `G72`. A tool of unknown shape
  is not checked.
- The material model estimates insert clearance from the tool codes and
  uses a square shoulder when those details are unavailable. Drills use a
  118° point. Radial blades cut their specified width towards the chuck.
  Axial blade travel, blades without a width, form inserts set by tip number,
  thread tools and thread passes leave the displayed stock unchanged.
- The readout shows commanded values. Playback speed is illustrative.
  Effective feed for each cycle move and machine rapid rates are unavailable,
  so the timeline cannot predict machining time.

## Development

- [Contributing and testing](CONTRIBUTING.md)
- [Review and generation evals](docs/evals.md)

## License

Apache License 2.0, see [LICENSE](LICENSE).
