# Walkthrough: compare two variants (`td-tools-benchmarking`)

Find out whether a change makes a component cheaper, using TouchDesigner's [Perform DAT](https://docs.derivative.ca/Perform_DAT).

- Skill: [`skills/td-tools-benchmarking/SKILL.md`](https://github.com/davispolito/td-tools-public/blob/v0.8.2/skills/td-tools-benchmarking/SKILL.md)
- Runner: [`skills/td-tools-benchmarking/scripts/benchmark.py`](https://github.com/davispolito/td-tools-public/blob/v0.8.2/skills/td-tools-benchmarking/scripts/benchmark.py)
- Previous: [Skill-config](Skill-config)

The runner reports CPU time. It does not measure GPU work.

Agents word and order their work differently each time. Judge the result by *Expected behavior*.

## Install and invoke

```sh
git clone --depth 1 --branch v0.8.2 https://github.com/davispolito/td-tools-public.git
mkdir -p .claude/skills
cp -Rn td-tools-public/skills/td-tools-benchmarking .claude/skills/
```

Use `.agents/skills/` for Codex, Cursor and Gemini CLI. `-n` keeps existing files. The agent finds the skill from its `description`; invoke it with `/td-tools-benchmarking` (Claude Code) or "Use the td-tools-benchmarking skill". Required tool: a way to run Python in your open TouchDesigner. Versions: td-tools v0.8.2, Python 3.11 or newer, TouchDesigner 2025.33550 on macOS. See [Installation](Installation).

## Copyable prompt

```text
/td-tools-benchmarking

In the network I am looking at there is a component named CallbackCounter. Its
extension rewrites the state table on every color change. I want to know what
that costs.

Make a copy named CallbackCounterLean that does not write the state table and is
otherwise the same. Compare the two while Tint changes every frame, with
CallbackCounter as the baseline. The swatch color and Count must match, and both
must handle the same number of color changes.

Do not edit CallbackCounter, do not install anything and do not save my project.
Tell me the verdict, the milliseconds per frame for both, how much the trials
varied, what the result does not tell me, and where the raw files are. Leave the
copy in place and give me the commands to clean up.
```

## Starting state

A saved project with td-tools importable, the timeline playing, and `CallbackCounter` in the network you are viewing. Drag `CallbackCounter.tox` in from the [example download](https://github.com/davispolito/td-tools-public/releases/download/v0.8.2/td-tools-snippets.zip). No operator named `CallbackCounterLean` or `benchmark_recorder` there.

## Build steps

1. `net = ui.panes.current.owner`
2. Run the first snippet in the skill's *Workflow* section. It makes the copy. Wait about ten frames.
3. Run the second snippet. It starts the comparison.
4. Leave TouchDesigner alone for about 25 seconds, then `print(bench.text)`.

## Expected behavior

- While it records, a `benchmark_recorder` [Perform DAT](https://docs.derivative.ca/Perform_DAT) and its callbacks DAT appear in the network. They are gone afterwards.
- `bench.status` ends at `done`, and the report shows no `problem:` line.
- The verdict is `faster`: the copy does less work for the same output. Most of the change is in `script_ms`, because the table is written by the extension.
- Both components have the parameter values they started with.
- `benchmarks/<date-time>` beside the project holds eight `.csv.gz` files, `run.json` and `report.json`.

An example result, from an Apple M6 with TouchDesigner 2025.33550. Your numbers will differ.

```text
candidate compared with baseline: faster
  total_ms   baseline 0.1888 [0.1779 to 0.2512]   candidate 0.1410 [0.1357 to 0.1459]   change -0.0479 (-25%)
  cook_ms    baseline 0.1089 [0.1038 to 0.1805]   candidate 0.0956 [0.0940 to 0.1003]   change -0.0133 (-12%)
  script_ms  baseline 0.0768 [0.0708 to 0.0803]   candidate 0.0450 [0.0418 to 0.0464]   change -0.0318 (-41%)
  CPU ms per frame inside each variant: median [range] of 4 trials with 120 frames. GPU work is not measured.
  TouchDesigner skipped 1 frames during recording. Skipped frames are not in the averages.
```

The saving is consistent but small: 0.05 ms here and 0.02 ms in another run, out of a 16.7 ms frame at 60 frames per second. It covers one color change per frame on this machine. It says nothing about GPU time, other inputs, or the frame rate of a larger project.

## Verify

```python
print(bench.status, bench.result['verdict'], bench.result['problems'])   # done faster []
print([t['label'] for t in bench.result['trials']])     # alternating order
print([t['output'] for t in bench.result['trials']])    # all equal
print(net.op('benchmark_recorder'))                     # None
```

To see how the runner treats a pair without a difference, compare `CallbackCounter` with an unedited copy. The verdict is `no clear difference`.

## Cleanup

```python
net.op('CallbackCounterLean').destroy()
```

Delete the run's folder in `benchmarks` when you no longer need the raw files. Do not save unless you want to keep the result.

## If a tool is missing

| Missing | What the agent should do |
|---|---|
| No way to run Python in TouchDesigner | Give you the commands and ask for the output. No invented numbers. |
| The verdict is `invalid` | Read `problems` and fix the comparison. Do not remove the check. |
| Another Perform DAT is recording | Ask before stopping it. |
