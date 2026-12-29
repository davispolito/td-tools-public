---
name: td-tools-benchmarking
description: Compare the CPU cost of two TouchDesigner component variants with the Perform DAT, using the bundled td-tools runner. Covers fair variants, warmup, alternating trials, output checks, raw files and careful conclusions. Use when asked whether a change to an extension, callback or network made it faster or slower, or how much something costs per frame. Not for GPU timing.
---

# td-tools: compare two variants

Use this skill to answer one question: does variant B cost more or less CPU time per frame than variant A, for the same work? The bundled runner, `benchmark.py` in this skill's `scripts` folder, records both with TouchDesigner's Perform DAT and refuses a verdict when they are not comparable.

## When to use

- The user changed an extension, a callback or operators and wants to know the cost.
- The user asks which of two ways to build something is cheaper.
- Not for GPU work, frame drops of a whole show, or correctness. **The numbers are CPU timings. TOP and shader work on the GPU is not measured.** Tell the user this when a variant contains TOPs.

## Requirements

- TouchDesigner with the timeline playing. Written for 2025.33550 on macOS. Windows and other builds are not covered.
- td-tools v0.8.2 only if the variants use it. The runner itself needs nothing beyond TouchDesigner. **Never run `pip`, `uv` or any environment manager yourself.**
- A way to run Python in the user's TouchDesigner (a tool you were given, or the user pasting into the Textport).

## Rules

1. **State the question first**: what differs, what input drives it, which number decides.
2. **Change one thing.** Copy the component, edit the copy, and leave the original alone. If two things differ, the result does not say which one mattered.
3. **Same input, same output, same work.** `read` returns the outputs that must match. `count` returns a running total of callbacks or cooks. Different values give the verdict `invalid`. Do not remove a check to get a verdict: say what differs.
4. **Make the work happen.** Operators cook only when something asks for them. Drive the parameters that matter, and in `drive` read the output if nothing else demands it.
5. **Leave TouchDesigner alone while it records.** No other scripts, saves, or open parameter dialogs. Check `bench.status` once every few seconds at most.
6. **Accept "no clear difference".** Do not rerun until a wanted answer appears. For a small effect, raise `pairs` or `frames` once, and report both runs.
7. **Do not add recordings to the user's project.** The runner deletes its recorder and restores the custom parameters. Delete the copy you made. Do not save the project.

## Workflow

1. Prepare the variants in the same network. To compare an edited copy:

```python
net = ui.panes.current.owner
original = net.op('CallbackCounter')
if net.op('CallbackCounterLean') is not None:
    raise RuntimeError('CallbackCounterLean already exists')
lean = net.copy(original, name='CallbackCounterLean')
lean.nodeX, lean.nodeY = original.nodeX, original.nodeY - 200
source = lean.op('CallbackCounterExt')
line = "        state = self.ownerComp.op('state')\n"
assert source.text.count(line) == 1
source.text = source.text.replace(line, "        state = None\n")
lean.par.reinitextensions.pulse()        # wait about ten frames
```

2. Start the comparison. Use the path where this skill is installed.

```python
exec(open(project.folder + '/.claude/skills/td-tools-benchmarking/scripts/benchmark.py').read())

def drive(comp, i):                      # one input change per frame
    comp.par.Tintr = (i % 10) / 10

def read(comp):                          # outputs that must match
    s = comp.op('swatch').par
    return [s.colorr.eval(), s.colorg.eval(), s.colorb.eval(), comp.par.Count.eval()]

def count(comp):                         # work done so far
    return comp.ext.CallbackCounterExt.TintCalls

bench = Start(net, {'baseline': original, 'candidate': lean}, drive, read, count)
```

3. Wait. The default of 4 pairs with 120 frames takes about 25 seconds at 60 frames per second. Then `print(bench.status, bench.error)` and `print(bench.text)`. `Cancel()` stops early and restores everything.

4. Report the verdict with the medians, ranges, the number of trials, what was changed, and the folder with the raw files.

To compare a setting on one COMP, name the same COMP twice and pass `select`:

```python
bench = Start(net, {'off': comp, 'on': comp}, drive, read, select=lambda label: setattr(comp.par, 'Smooth', label == 'on'))
```

## How a run works

- Each trial restores the starting parameters, then runs 30 warmup frames, 15 idle frames, the recording, and 15 frames for late callbacks. Four frames are cut from each end of the recording.
- The order alternates (A B, B A, A B, B A), so slow drift affects both variants.
- Only operators inside the variant count. `total_ms` is cook plus script time. The runner checks in every trial that recorded times do not overlap, and gives no verdict if they do.

## Reading the result

| Verdict | Meaning |
|---|---|
| `slower`, `faster` | The candidate's trials all lie outside the baseline's range, and the medians differ by at least 5 percent and 0.005 ms. |
| `no clear difference` | The trials overlap or the change is too small. It does not prove the cost is equal. |
| `not enough trials` | Fewer than three pairs. |
| `invalid` | `problems` lists why: different outputs, different work, missing frames, nothing recorded. |

- Quote milliseconds per frame before percentages. An 18 percent saving on 0.14 ms is 0.025 ms of a 16.7 ms frame.
- The result holds for this input, machine and TouchDesigner build. Do not turn it into a frame rate claim.
- `cook_ms` and `script_ms` show where the change happened. `bench.result['trials'][0]['top']` lists the most expensive operators.
- Recording has a cost of its own. It is the same for both variants.

## Files

Each run writes a new folder `benchmarks/<date-time>` beside the project: one compressed CSV per trial with every Perform DAT row, `run.json` and `report.json`. `Report(folder)` recalculates the result, also in plain Python outside TouchDesigner.

## What needs live TouchDesigner

Everything except `Report(folder)`. Without a way to run TouchDesigner Python, give the user the commands and do not guess at numbers.
