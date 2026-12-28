# Contributing

Code, comments, commit messages and documentation are in English.

Read the [simulation warning](README.md) before working with programs.
A person must verify every generated or edited program before machine use.
Keep that distinction visible in the UI and documentation.

## Setup

Start in the repository root with Python 3.11 or newer. CI uses Python 3.12.
If you already used a [launcher](README.md#installation), activate the
environment it created. Otherwise create one as follows.

### macOS and Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### Install and start

```bash
python -m pip install -r requirements.txt
python -m pip install ruff
python vibe_cnc.py
```

The app creates a local `config.yaml` on first start. Change
[config.example.yaml](config.example.yaml) only for defaults that should
ship. The tool and macro editors write to tracked JSON files under
[tools/](tools/). Check your diff before committing local library changes.
Programs in `programs/` stay local, except the demo. Put a program that a
test needs under [tests/fixtures/](tests/fixtures/).

## Quick check without an AI backend

- Follow the [first simulation](README.md#first-simulation) to check loading,
  stops, playback and lint. No API key, CAMotics or network share is needed.
- In an unsaved editor buffer, type `G` and press Ctrl+Space. Choose an entry
  with the arrow keys and insert it with Tab. Reopen the list and dismiss
  it with Esc.
- On separate lines try `T`, `M98 P` and `G65 P`. With the shipped libraries
  expect tool numbers with offsets, `P1000` for M98 and `P9001` for G65.
  These suggestions follow the current tool and macro libraries.

## Tests

Run these checks before pushing. The first suite uses the standard library
alone. Keep simulation decisions, geometry, playback indexing, lint and
verification importable without Qt. The second command discovers the entire
suite, including Qt and Matplotlib tests.

```bash
# 1. GUI-free: runs on a bare interpreter, nothing installed
python3 -m unittest tests.test_lint_engine tests.test_gcode_parser \
    tests.test_reference tests.test_arc_geometry tests.test_tool_data \
    tests.test_collision tests.test_macro_data tests.test_gcode_text \
    tests.test_review_eval tests.test_verifier tests.test_generate_eval \
    tests.test_specs tests.test_spec_context tests.test_stock_model \
    tests.test_tool_shape tests.test_readout tests.test_ir tests.test_editor_analysis \
    tests.test_control_contract tests.test_plot_geometry tests.test_playback \
    tests.test_assist_format tests.test_program_file tests.test_corners \
    tests.test_drilling tests.test_material_check tests.test_cutting_data

# 2. Everything, including the Qt tests (needs requirements.txt)
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests

# The lint gate
ruff check --select=F,E9 .
```

In PowerShell, set `$env:QT_QPA_PLATFORM = "offscreen"` before running
`python -m unittest discover -s tests`.

[CI](.github/workflows/ci.yml) lists modules explicitly. Add each new
module to either `core` or `gui`. Keep the command above in sync with
`core`. Local discovery can pass while CI silently omits a new module.
Tests of programs that must be clean read the tool table through
[plain_tools.py](tests/plain_tools.py), so a changed cutting limit breaks none.
The AI tests use test doubles. Live model comparisons are separate
[evals](docs/evals.md).

## Regression tests

- [reference.nc](tests/fixtures/reference.nc) covers both arc directions,
  I/K and R, U/W increments, dwell, roughing and compensation. Preserve the
  hand-calculated lengths in [test_reference.py](tests/test_reference.py).
  Derive expected values from the fixture, independently of parser output.
- Test geometry and playback decisions in `test_plot_geometry.py`,
  `test_arc_geometry.py` or `test_playback.py`. Check actual rendering in
  `test_plot_orientation.py` and integration in `test_main_panel.py`.
- For parser changes, check the [analysis and toolpath contracts](vibe_cnc/ir.py).
  Preserve source line numbers, skipped contour rows and the order of
  moves in a cycle.

## Supporting a G-code

The simulation stops at every G-code it does not know to be safe. Reading
past one used to draw `G53` as a move to the work zero. To add a code:

1. Move it from `UNSUPPORTED` to `SIMULATED` in
   [fanuc_support.py](vibe_cnc/fanuc_support.py), or list it under `NO_EFFECT`
   if it moves nothing and shifts no coordinates.
2. Put its geometry in a module of its own, as
   [fanuc_drilling.py](vibe_cnc/fanuc_drilling.py) does, and name the manual and
   section it follows. Where a machine parameter decides, say so and draw only
   what holds either way.
3. Report what the control refuses, with its alarm number, and draw nothing for
   it. Give the rule a severity in [fanuc_lint.py](vibe_cnc/fanuc_lint.py).
4. Add it to the [dialect](specs/fanuc_0i_tf/dialect.toml), which feeds
   completion and the AI prompts, and to the
   [simulation limits](README.md#simulation-limits).
5. Refuse it in [fanuc_export.py](vibe_cnc/fanuc_export.py) if CAMotics would
   read its words differently.

The [material check](vibe_cnc/material_check.py) reports only what is certain
and stays silent where the material is not known. A change to it must raise no
finding on a sound program.

## Spec files

[The FANUC profile](specs/fanuc_0i_tf/) contains the dialect and G70–G76
cycle cards. Put word formats, units and ranges in the cards. Keep cycle
expansion in Python. Adding a folder alone cannot add controller support.

- Cite the source and section for each supported assumption. Use your own
  words and leave copyrighted manuals and figures out of the repository.
- Keep `verified = false` until a machine check. Record the date and machine
  in `verified_on` for a verified source.
- Every example must lint without findings and produce a cut without parser
  warnings. Check the loader, examples and prompt selection with
  `python -m unittest tests.test_specs tests.test_spec_context`.
- Changes to [policies.md](policies.md) change the review prompt. Implement
  any corresponding automated checks in the linter and test them separately.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/) with
`feat`, `fix`, `perf`, `docs`, `test`, `refactor` or `chore`. Add a scope where it helps,
as in `fix(plot): preserve the cursor position during zoom`. Explain the
reason and any unverified behaviour in the body.

## Reporting a problem

Open an issue with the program (or the smallest part of it that shows the
problem), what the simulator drew or reported, what the control does, and
your operating system and Python version. Remove anything from the program
you may not share.

## License

Contributions are licensed under the Apache License 2.0, like the project.
