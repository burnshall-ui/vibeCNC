# Review and generation evals

Use the [development environment](../CONTRIBUTING.md#setup) and run these
commands from the repository root. The command-line tools use
`config.yaml`, creating it from [the template](../config.example.yaml) if
needed. The unit tests for the eval logic run without the AI client.

## Preview without sending anything

```bash
python -m evals.review_eval programs/O0001_DEMO.nc
python -m evals.generate_eval
python -m evals.generate_eval --tasks thread_m20 --show-prompt
```

With the shipped settings and libraries, the demo gives one original case
and three mutations. The generation preview lists eight tasks. Use
`--help` for fault and task names. `--show-prompt` prints the first user
message locally, which can include program text and tool data.

> [!WARNING]
> **`--run` contacts the configured backend and can incur charges, even if
> the desktop app has `ai.offline: true`.** Without explicit filenames the
> review script reads every `programs/*.nc` file, including ignored local
> programs. Review prompts include the tool library and [shop rules](../policies.md).
> Check the files, destination and planned call count before adding `--run`.

## Review

[review_eval.py](../evals/review_eval.py) uses the same prompt builder and
whole-line truncation as **AI ANALYZE** with no selection. It includes the
original program as a baseline, even if it already has findings. It then
tries one fault at a time on copies. A mutation must add a lint finding
and the changed lines must fit in the text sent for review.

```bash
python -m evals.review_eval programs/O0001_DEMO.nc --faults header_g40,css_g50 --no-clean
python -m evals.review_eval tests/fixtures/reference.nc --show-prompt
```

The scorer looks for the relevant line or block and fault wording in the
same item. It can miss a good answer or credit a weak one. Inspect saved
answers alongside the scores.

## Generation

[generate_eval.py](../evals/generate_eval.py) uses the app's
[draft and correction loop](../vibe_cnc/verifier.py) on English and German
requests for whole programs and snippets. Each task can make one draft call
and up to three correction calls. The summary counts clean drafts, clean
results, corrections and rejected attempts. A result can pass lint while
cutting the wrong diameter.

## Live comparisons and saved results

Choose a [backend and model](ai-backends.md) first. Use the same programs,
tasks, settings and model on both sides of a comparison. Preview the same
command without `--run` first. These examples send requests.

```bash
python -m evals.review_eval programs/O0001_DEMO.nc --run --repeat 3
python -m evals.generate_eval --tasks thread_m20 --run --repeat 3
```

- `--mode` and `--model` override the configured choices for one invocation.
- `--no-cards` omits the cycle cards and dialect sheet from prompts. The
  linter still uses the configured specs. Use separate files for each run.
- `--keep-going` continues after a failed request. Give `--out` a path with
  a directory, such as `_tmp/review_eval/trial.jsonl`. It appends to that
  file. By default, each completed review case or generation task is
  saved under `_tmp/review_eval/` or `_tmp/generate_eval/`. These directories
  are ignored by Git. Saved records may contain sensitive program data.

Replace `run.jsonl` with a saved filename. Both commands work offline.

```bash
python -m evals.review_eval --rescore _tmp/review_eval/run.jsonl
python -m evals.generate_eval --summarize _tmp/generate_eval/run.jsonl
```

## Interpreting earlier results

On 2026-11-21, three repeats with `tencent/hy4-flash` via OpenRouter found
74 of 84 injected faults with cards and 76 of 84 without. First drafts
passed lint in 18 of 24 cases in both runs. The small-radius arc was missed
in both conditions. This comparison showed no measurable benefit for that
model and task set.

Those runs used a larger local program set. The change to face-based
retract checks subsequently reduced eligible mutations from 28 to 25 per
repeat on that set. A fresh checkout ships only [O0001_DEMO.nc](../programs/O0001_DEMO.nc)
under `programs/`. Compare counts only for matching case lists.
On 2026-12-28 the depth of cut in two generation tasks went down to what the
tool table allows, since the linter now reports a deeper one.
Several generation tasks also resemble the cycle-card examples. A model
can reuse those examples, which limits conclusions about unfamiliar parts.
