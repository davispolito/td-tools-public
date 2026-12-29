---
name: td-tools-parameters
description: Create a TouchDesigner extension with the td-tools package. Builds a Base COMP with an extension DAT, a custom parameter page made with ParTemplate, and BaseEXT callbacks that drive an operator from those parameters. Use when asked to add controls or a parameter page to a COMP, start a first td-tools or BaseEXT extension, or make a custom parameter change something in the network.
---

# td-tools: parameters and a first extension

Use this skill to put a td-tools extension on a Base COMP and expose controls as custom parameters. The result is `ParameterController`: its `Gain`, `Offset` and `Invert` parameters drive the `level` channel of a Constant CHOP, and a read-only `Level` parameter shows the result.

## When to use

- The user wants custom parameters on a COMP, a first `BaseEXT` extension, or a control that changes an operator.
- Not for pulses, color groups and callback debugging (`td-tools-callbacks`), presets (`td-tools-presets`), CHOP or DAT events (`td-tools-nonode`), parameter sequences (`td-tools-sequence`) or `config.yaml` (`td-tools-config`).

## Requirements

- td-tools v0.8.2 importable in TouchDesigner. Check in the Textport: `import td_tools; print(td_tools.__file__)`. `importlib.metadata.version('td-tools')` gives the version of an installed package. If it fails, stop and send the user to the [Installation page](https://github.com/davispolito/td-tools-public/wiki/Installation). td-tools is not on PyPI. **Never run `pip`, `uv` or any environment manager yourself.**
- Python 3.11 or newer (TouchDesigner's own). Written for TouchDesigner 2025.33550 on macOS. Windows and other builds are not covered: read parameter names from the live operator and report any difference.
- A way to run Python in the user's TouchDesigner: a tool you were given, or the user pasting your code into the Textport. Nothing else is needed.

## Rules

1. **Keep `__init__` inert.** TouchDesigner can run it while a file loads. Store `self.ownerComp` and plain state only. `onInitTD` schedules `postInit` with `run('args[0].postInit()', self, delayFrames=5)`. `postInit` creates parameters, then calls `BaseEXT.__init__`, then applies state. It is safe to run more than once.
2. **Create parameters with `ParTemplate(...).ensurePar(page)`.** It creates the parameter or refreshes its metadata and never resets a value. Create them before `BaseEXT.__init__` so the `eval`/`par` properties and callbacks exist.
3. **Every parameter gets `default=` and `help=`.** Names start with an uppercase letter, then lowercase letters and digits (`Level`, not `level` or `Level_1`). Read-only status parameters use `readOnly=True`. Start a new group of controls with `startSection = True`.
4. **Read with `.eval()` or the generated `evalX`.** `.val` is only the constant-mode value. Assigning `.val` or `evalX = x` switches the parameter to constant mode and destroys an expression.
5. **Callbacks use naming.** `onPar<Name>(self, val)` runs when that parameter changes; a pulse is `onPar<Name>(self)`. The number of positional arguments picks the payload: `(val)`, `(par, val)` or `(par, val, prev)`. Delivery is on the next frame, so reading the result in the same Textport line sees the old state.
6. **Initialize with `par_callback_on=True, callback_dat_mode='package'`.** Package mode keeps the generated callback operators inside the COMP, so they travel with a saved `.tox`.
7. **Reference operators relatively** (`self.ownerComp.op('output')`), never by absolute path. Null-check children: `op('output')` can be `None` while a component loads.
8. **Wire the extension with relative paths and `initextonstart` on.** Verify a clean start before calling extension methods.
9. **Never overwrite.** Look at the target network first. Stop if the name you would create already exists. Do not delete operators you did not create. Place new operators on a 200-unit grid, left to right. Do not save, close or restart the user's project.

## Workflow

1. **Orient.** `net = ui.panes.current.owner` is the network the user is looking at. List its children.
2. **Wire.** Create the Base COMP, the extension DAT and the extension parameters with the helper below.
3. **Create the target operator** inside the COMP: a Constant CHOP named `output` with channel `level`. Optionally add a Text DAT `README`.
4. **Reinitialize**: `comp.par.reinitextensions.pulse()`. `postInit` runs about five frames later. Calling `comp.ext.ParameterControllerExt.postInit()` yourself is also safe.
5. **Verify.** Change a parameter, let a few frames pass, then read `Snapshot()` and the operator.
6. **Report** which results you saw live and which you could not check.

```python
def wire_extension(net, name, class_name, source):
    """Create a Base COMP whose extension is a Text DAT holding source."""
    if net.op(name) is not None:
        raise RuntimeError(name + ' already exists in ' + net.path)
    comp = net.create(baseCOMP, name)
    dat = comp.create(textDAT, class_name)
    dat.text = source
    comp.par.ext0object = f"op('./{class_name}').module.{class_name}(me)"
    comp.par.ext0name = class_name
    comp.par.ext0promote = True
    comp.par.initextonstart = True
    return comp
```

```python
comp = wire_extension(net, 'ParameterController', 'ParameterControllerExt', SOURCE)   # SOURCE: the extension below
out = comp.create(constantCHOP, 'output')
out.par.name0, out.par.value0 = 'level', 0.5
comp.par.reinitextensions.pulse()
```

### The extension

<!-- extension: ParameterControllerExt -->
```python
"""Parameter controller: custom parameters drive one output channel."""
from td_tools import BaseEXT, ParTemplate

BASE_LEVEL = 0.5


class ParameterControllerExt(BaseEXT):
    def __init__(self, ownerComp):
        # Inert on purpose. TouchDesigner can run this while a file loads, so
        # parameters and callback operators are created later, in postInit.
        self.ownerComp = ownerComp
        self.ApplyCount = 0

    def onInitTD(self):
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self):
        pass

    def postInit(self):
        """Create missing parameters, start callbacks, apply the current values."""
        self._ensureParameters()
        BaseEXT.__init__(self, self.ownerComp, par_callback_on=True,
                         callback_dat_mode='package', defer_ready=False)
        self._apply()

    def _ensureParameters(self):
        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == 'Controller'), None)
        if page is None:
            page = owner.appendCustomPage('Controller')
        ParTemplate(
            'Gain', par_type='Float', label='Gain', default=1.0,
            min=0.0, max=2.0, normMin=0.0, normMax=2.0, clampMin=True, clampMax=True,
            help='Scale applied to the base level 0.5. Level = Gain * 0.5 + Offset.',
        ).ensurePar(page)
        ParTemplate(
            'Offset', par_type='Float', label='Offset', default=0.0,
            min=-1.0, max=1.0, normMin=-1.0, normMax=1.0, clampMin=True, clampMax=True,
            help='Value added after Gain is applied. Range -1 to 1.',
        ).ensurePar(page)
        ParTemplate(
            'Invert', par_type='Toggle', label='Invert', default=False,
            help='When 1, the result is negated after Gain and Offset are applied.',
        ).ensurePar(page)
        reset = ParTemplate(
            'Reset', par_type='Pulse', label='Reset',
            help='Set Gain to 1, Offset to 0 and Invert to 0.',
        ).ensurePar(page)
        reset.startSection = True
        level = ParTemplate(
            'Level', par_type='Float', label='Level', default=0.5, readOnly=True,
            help='Read-only result: the value written to the level channel of the output CHOP.',
        ).ensurePar(page)
        level.startSection = True

    def onParGain(self, val):
        self._apply()

    def onParOffset(self, val):
        self._apply()

    def onParInvert(self, val):
        self._apply()

    def onParReset(self):
        self.evalGain = 1.0
        self.evalOffset = 0.0
        self.evalInvert = 0
        self._apply()

    def _apply(self):
        level = float(self.evalGain) * BASE_LEVEL + float(self.evalOffset)
        if int(self.evalInvert):
            level = -level
        output = self.ownerComp.op('output')
        if output is not None:
            output.par.value0 = level
        self.evalLevel = level
        self.ApplyCount += 1
        return level

    def Snapshot(self):
        """Return the current controls and the computed level as a plain dict."""
        return {
            'gain': float(self.evalGain),
            'offset': float(self.evalOffset),
            'invert': int(self.evalInvert),
            'level': float(self.evalLevel),
        }
```

## What needs live TouchDesigner

Creating operators, wiring the extension, callback delivery, frame timing, and saving or reloading a `.tox`. Without a way to run TouchDesigner Python, write the code and the Textport commands for the user to run, say plainly that **nothing was checked in TouchDesigner**, and do not present expected values as observed.

## Public API used

`BaseEXT` (`par_callback_on`, `callback_dat_mode`, `defer_ready`, `evalX`, `onPar<Name>`), `ParTemplate.ensurePar`. Reference pages: [API-BaseEXT](https://github.com/davispolito/td-tools-public/wiki/API-BaseEXT), [API-Callbacks](https://github.com/davispolito/td-tools-public/wiki/API-Callbacks), [API-Parameters](https://github.com/davispolito/td-tools-public/wiki/API-Parameters), [Guide-Extension-Lifecycle](https://github.com/davispolito/td-tools-public/wiki/Guide-Extension-Lifecycle).
