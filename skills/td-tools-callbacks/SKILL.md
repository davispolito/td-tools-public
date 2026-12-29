---
name: td-tools-callbacks
description: Write td-tools BaseEXT parameter callbacks for TouchDesigner. Covers pulse handlers, toggle, integer and RGB color-group handlers, argument counts, the optional callback decorators, and why a callback runs once. Use when asked to react to a pulse button, a toggle, a color or XYZ parameter, or to debug a callback that does not fire, fires twice or gets the wrong argument.
---

# td-tools: parameter callbacks

Use this skill to make a COMP react when one of its custom parameters changes. The result is `CallbackCounter`: a pulse adds `Step` to `Count` once, a toggle can disable it, and an RGB `Tint` updates a swatch and a state table.

## When to use

- The user wants a button, toggle, menu, number or color parameter to run Python.
- A callback does not fire, fires twice, or receives the wrong argument.
- If the COMP has no extension yet, start with `td-tools-parameters`. Sequences have their own hooks in `td-tools-sequence`.

## Requirements

- td-tools v0.8.2 importable in TouchDesigner. Check: `import td_tools; print(td_tools.__file__)`. `importlib.metadata.version('td-tools')` gives the version of an installed package. If it fails, stop and send the user to the [Installation page](https://github.com/davispolito/td-tools-public/wiki/Installation). td-tools is not on PyPI. **Never run `pip`, `uv` or any environment manager yourself.**
- Python 3.11 or newer. Written for TouchDesigner 2025.33550 on macOS. Windows and other builds are not covered: read parameter names from the live operator and report differences.
- A way to run Python in the user's TouchDesigner (a tool you were given, or the user pasting into the Textport).

## How a change reaches your code

1. BaseEXT generates Parameter Execute DATs that watch the owner's custom parameters. They exist only when you initialize with `par_callback_on=True`. Without it nothing is delivered.
2. For one changed parameter BaseEXT calls **at most one** method, first match wins: the sequence member hook, then `onPar<Name>`, then the general `onValueChange` / `onPulse`.
3. A group hook `onParGroup<G>` (RGB, XYZ and other multi-member parameters) runs from the batch callback.
4. TouchDesigner delivers on the next frame. Setting a parameter and reading the result in the same Textport line sees the old state.

## Rules

1. **Keep `__init__` inert and defer setup.** `onInitTD` schedules `postInit` with `run('args[0].postInit()', self, delayFrames=5)`. `postInit` ensures the parameters, calls `BaseEXT.__init__(..., par_callback_on=True, callback_dat_mode='package', defer_ready=False)`, then shows the current state. It is safe to repeat.
2. **Package mode.** `callback_dat_mode='package'` keeps the callback operators inside the COMP so a saved `.tox` carries them.
3. **Method names and argument counts.** BaseEXT passes the largest payload your method accepts, counting positional parameters only:

   | Hook | Declared as | Payloads |
   |---|---|---|
   | Scalar value or pulse | `onPar<Name>` | value: `(val)`, `(par, val)`, `(par, val, prev)`; pulse: `()`, `(par)` |
   | Group | `onParGroup<G>` | `(vals)`, `(group, vals)` |
   | General fallback | `onValueChange` / `onPulse` | `(par)`, `(par, val)`, `(par, val, prev)` / `()`, `(par)` |

   A one-argument `onValueChange` receives the **Par**, not the value. A one-argument `onPar<Name>` receives the value.
4. **Decorators are optional.** `@on_parameter('Name')`, `@on_group('Name')`, `@on_value_change` and `@on_pulse` (imported from `td_tools`) mark any method; BaseEXT adds the conventional alias on the instance. A conventional method of the same name wins. A target that does not exist produces a script warning and no alias, so read `scriptErrors()` after init.
5. **Parameters first.** Create them before `BaseEXT.__init__`, or call `HandleCustomParsChanged()` after adding or filtering them. Nothing watches the schema for you.
6. **No structural changes inside a callback** (sequence blocks, custom parameter pages). Defer them a frame; see `td-tools-sequence`.
7. **Writing a parameter from its own callback** raises another change event. Write other parameters, or guard against re-entry. `evalCount = x` is a write; it leaves expression mode.
8. **Reference operators relatively**, null-check them, and give every parameter `default=` and `help=`. Do not overwrite existing operators, and do not save or restart the user's project.

## Workflow

1. Wire the extension: a Base COMP, a Text DAT named after the class, `ext0object` as `op('./Class').module.Class(me)`, `ext0name`, `ext0promote`, `initextonstart` on. Stop if the COMP name is taken. (The same `wire_extension` helper is in the `td-tools-parameters` skill.)
2. Inside the COMP create a Constant TOP `swatch` and a Table DAT `state`.
3. Add the handlers below, then `comp.par.reinitextensions.pulse()` and wait about six frames.
4. Verify: pulse or change a parameter, wait a few frames, read `Snapshot()`. Compare call counters to prove "once".
5. Report which results were seen live.

### The extension

<!-- extension: CallbackCounterExt -->
```python
"""Callback counter: a pulse, a toggle, an int and a color group."""
import json

from td_tools import BaseEXT, ParTemplate


class CallbackCounterExt(BaseEXT):
    def __init__(self, ownerComp):
        # Inert on purpose. TouchDesigner can run this while a file loads, so
        # parameters and callback operators are created later, in postInit.
        self.ownerComp = ownerComp
        self.IncrementCalls = 0
        self.TintCalls = 0

    def onInitTD(self):
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self):
        pass

    def postInit(self):
        """Create missing parameters, start callbacks, show the current state."""
        self._ensureParameters()
        BaseEXT.__init__(self, self.ownerComp, par_callback_on=True,
                         callback_dat_mode='package', defer_ready=False)
        self._show('ready')

    def _ensureParameters(self):
        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == 'Counter'), None)
        if page is None:
            page = owner.appendCustomPage('Counter')
        ParTemplate(
            'Enabled', par_type='Toggle', label='Enabled', default=True,
            help='When 1, Increment adds Step to Count. When 0, Increment is ignored.',
        ).ensurePar(page)
        ParTemplate(
            'Step', par_type='Int', label='Step', default=1, min=1, max=25,
            normMin=1, normMax=25, clampMin=True, clampMax=True,
            help='Amount added to Count on each Increment pulse.',
        ).ensurePar(page)
        ParTemplate(
            'Increment', par_type='Pulse', label='Increment',
            help='Add Step to Count when Enabled is 1.',
        ).ensurePar(page)
        ParTemplate(
            'Reset', par_type='Pulse', label='Reset',
            help='Set Count to 0.',
        ).ensurePar(page)
        tint = ParTemplate(
            'Tint', par_type='RGB', label='Tint', default=(0.2, 0.5, 0.9),
            help='Color of the swatch TOP. A change updates the swatch and the state table.',
        ).ensurePar(page)
        tint[0].startSection = True
        count = ParTemplate(
            'Count', par_type='Int', label='Count', default=0, min=0, max=999,
            clampMin=True, clampMax=True, readOnly=True,
            help='Read-only counter. Increment adds Step; Reset sets it to 0. Maximum 999.',
        ).ensurePar(page)
        count.startSection = True

    def onParEnabled(self, val):
        self._show('enabled_changed')

    def onParStep(self, val):
        self._show('step_changed')

    def onParIncrement(self):
        self.IncrementCalls += 1
        if int(self.evalEnabled):
            self.evalCount = min(999, int(self.evalCount) + int(self.evalStep))
            self._show('increment')
        else:
            self._show('increment_ignored_disabled')

    def onParReset(self):
        self.evalCount = 0
        self._show('reset')

    def onParGroupTint(self, values):
        self.TintCalls += 1
        self._show('tint_changed')

    def _show(self, event):
        """Write the swatch color and the state table from the current values."""
        tint = [float(v) for v in self.evalGroupTint]
        swatch = self.ownerComp.op('swatch')
        if swatch is not None:
            swatch.par.colorr, swatch.par.colorg, swatch.par.colorb = tint
        state = self.ownerComp.op('state')
        if state is not None:
            state.clear()
            state.appendRow(['key', 'value'])
            state.appendRow(['event', event])
            state.appendRow(['enabled', int(self.evalEnabled)])
            state.appendRow(['step', int(self.evalStep)])
            state.appendRow(['count', int(self.evalCount)])
            state.appendRow(['tint', json.dumps([round(v, 4) for v in tint])])

    def Snapshot(self):
        """Return the current values and callback counts as a plain dict."""
        return {
            'enabled': int(self.evalEnabled),
            'step': int(self.evalStep),
            'count': int(self.evalCount),
            'tint': [float(v) for v in self.evalGroupTint],
            'increment_calls': self.IncrementCalls,
            'tint_calls': self.TintCalls,
        }
```

`evalGroupTint`, `evalCount` and the other `eval...` properties are generated by BaseEXT from the parameter names. They exist after `BaseEXT.__init__` in `postInit`.

## What needs live TouchDesigner

Pulse and group delivery, the "runs once" behavior, frame timing and script errors. Without a way to run TouchDesigner Python, hand the user the commands and label every TouchDesigner result as unchecked.

## Public API used

`BaseEXT`, `ParTemplate.ensurePar`, `on_parameter` / `on_group` / `on_value_change` / `on_pulse`, `HandleCustomParsChanged`. Reference pages: [API-Callbacks](https://github.com/davispolito/td-tools-public/wiki/API-Callbacks), [API-BaseEXT](https://github.com/davispolito/td-tools-public/wiki/API-BaseEXT).
