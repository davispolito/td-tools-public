---
name: td-tools-nonode
description: React to CHOP, DAT, parameter and keyboard events from a TouchDesigner extension with td-tools NoNodeMixin, without hand-building Execute DATs. Register a Python callback and td-tools creates the Execute DATs and routes each event to the right extension instance. Use when asked to run Python when a CHOP channel changes, a table changes, another operator's parameter changes or a key is pressed.
---

# td-tools: NoNodeMixin event routing

Use this skill to run extension code when something **outside the extension's own parameters** changes: a CHOP channel, a Table DAT, a parameter on another operator, or a keyboard shortcut. You register a callback; td-tools builds and configures the Execute DATs. The result is `ChopNoNodeExample`: a wrapper COMP holding a `controller` whose extension counts changes of a Constant CHOP channel.

## When to use

| Need | Use |
|---|---|
| Custom parameters on the extension's own COMP | `BaseEXT` callbacks (`td-tools-callbacks`), not NoNodeMixin |
| Channels of a CHOP | `RegisterChopExec` |
| Changes to a DAT table | `RegisterDatExec` |
| A parameter on another operator | `RegisterParExec` |
| A keyboard shortcut | `RegisterKeyboardShortcut` |

If the COMP has no extension yet, start with `td-tools-parameters`.

## Requirements

- td-tools v0.8.2 importable in TouchDesigner. Check: `import td_tools; print(td_tools.__file__)`. `importlib.metadata.version('td-tools')` gives the version of an installed package. If it fails, stop and send the user to the [Installation page](https://github.com/davispolito/td-tools-public/wiki/Installation). td-tools is not on PyPI. **Never run `pip`, `uv` or any environment manager yourself.**
- Python 3.11 or newer. Written for TouchDesigner 2025.33550 on macOS. Windows and other builds are not covered: read parameter names from the live operator and report differences.
- A way to run Python in the user's TouchDesigner (a tool you were given, or the user pasting into the Textport).

## Rules

1. **Keep `__init__` inert and defer setup.** `onInitTD` schedules `postInit` with `run('args[0].postInit()', self, delayFrames=5)`. `postInit` ensures parameters, calls `BaseEXT.__init__(..., par_callback_on=True, callback_dat_mode='package', defer_ready=False)`, then `NoNodeMixin.__init__(self, ownerComp)`, then registers.
2. **Register after every init.** Each `NoNodeMixin.__init__` turns off and clears every generated watcher from the previous init, so a reinit never leaves two. Registrations do not survive a reinit. Registering the same CHOP and channel pattern twice replaces the callback.
3. **Call both `__init__` methods explicitly.** `NoNodeMixin.__init__` does not call `super().__init__()`. With BaseEXT, write `class X(BaseEXT, NoNodeMixin)` and call `BaseEXT.__init__` and `NoNodeMixin.__init__`.
4. **Null-check the watched operator** before registering. If it does not exist yet, registration is skipped silently. Keep a method that registers again.
5. **Callback arguments by count.** Positional parameters only; `self` is not counted. CHOP events: `()`, `(val)`, `(channel, val)`, `(channel, sampleIndex, val)`, `(channel, sampleIndex, val, prev)`. A callback must be a function or bound method. `functools.partial` objects and callable instances fail when the event fires.
6. **Channel patterns** use `fnmatch`: `'level'`, `'rms peak'` (space or comma separated), `'chan*'`, `'*'`.
7. **The helper COMP lives next to the owner, not inside it.** The first `Register*` call creates `<owner>_tdtools_callbacks` in the owner's **parent** network, with a `tdtools_NoNode` module DAT and one Execute DAT per event type. Deregistering turns DATs off but never deletes them. To keep the helper in a saved `.tox` and remove it with one delete, put the owner inside a wrapper Base COMP and treat the wrapper as the unit.
8. **Routing is per owner.** A generated DAT fetches the instance from its own owner's storage, so two COMPs with the same class never receive each other's events.
9. **Main thread only.** Never call `Register*` from a worker thread. Exceptions raised in your callback are not caught.
10. **Reference operators relatively**, give every parameter `default=` and `help=`, do not overwrite existing operators, and do not save or restart the user's project.

## Workflow

1. Create the wrapper Base COMP `ChopNoNodeExample`. Stop if the name is taken.
2. Inside it wire the owner: `controller = wire_extension(wrapper, 'controller', 'ChopControllerExt', SOURCE)`. `wire_extension` creates a Base COMP, a Text DAT named after the class holding `SOURCE`, sets `ext0object` to `op('./Class').module.Class(me)`, `ext0name`, `ext0promote`, and `initextonstart`. (The helper is in the `td-tools-parameters` skill.)
3. Inside `controller` create a Constant CHOP `signal` (`name0='level'`, `value0=0`) and a Table DAT `state`.
4. `controller.par.reinitextensions.pulse()` and wait about six frames. This is the step that registers the callback, because `signal` now exists.
5. Pulse `Reset`, change `signal`, and compare counters before and after.
6. Reinitialize, change the value again, and check it counts exactly once. This catches duplicate or lost registrations.
7. Delete the wrapper. That removes the helper too.

### The extension

<!-- extension: ChopControllerExt -->
```python
"""CHOP-driven controller: BaseEXT for parameters, NoNodeMixin for a CHOP."""
from td_tools import BaseEXT, NoNodeMixin, ParTemplate


class ChopControllerExt(BaseEXT, NoNodeMixin):
    def __init__(self, ownerComp):
        # Inert on purpose. TouchDesigner can run this while a file loads, so
        # parameters and callback operators are created later, in postInit.
        self.ownerComp = ownerComp
        self.LastValue = None

    def onInitTD(self):
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self):
        pass

    def postInit(self):
        """Create parameters, start callbacks, register the CHOP watcher."""
        self._ensureParameters()
        BaseEXT.__init__(self, self.ownerComp, par_callback_on=True,
                         callback_dat_mode='package', defer_ready=False)
        # NoNodeMixin clears every earlier registration here, so a reinit
        # never leaves two watchers behind. Register again after each init.
        NoNodeMixin.__init__(self, self.ownerComp)
        self._registerSignal()
        self._show('ready')

    def _ensureParameters(self):
        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == 'Controls'), None)
        if page is None:
            page = owner.appendCustomPage('Controls')
        ParTemplate(
            'Threshold', par_type='Float', label='Threshold', default=0.5,
            min=0.0, max=1.0, normMin=0.0, normMax=1.0, clampMin=True, clampMax=True,
            help='A signal value at or above this counts as a hit.',
        ).ensurePar(page)
        reset = ParTemplate(
            'Reset', par_type='Pulse', label='Reset',
            help='Set Changes and Hits to 0.',
        ).ensurePar(page)
        reset.startSection = True
        changes = ParTemplate(
            'Changes', par_type='Int', label='Changes', default=0, min=0,
            readOnly=True,
            help='Read-only. Number of value changes received from the signal CHOP.',
        ).ensurePar(page)
        changes.startSection = True
        ParTemplate(
            'Hits', par_type='Int', label='Hits', default=0, min=0, readOnly=True,
            help='Read-only. Number of changes at or above Threshold.',
        ).ensurePar(page)

    def _registerSignal(self):
        signal = self.ownerComp.op('signal')
        self.RegisterChopExec(self.ChopExecType.ValueChange, signal, 'level', self._onSignal)

    def _onSignal(self, channel, sampleIndex, val, prev):
        self.LastValue = float(val)
        self.evalChanges = int(self.evalChanges) + 1
        if float(val) >= float(self.evalThreshold):
            self.evalHits = int(self.evalHits) + 1
        self._show('signal')

    def onParReset(self):
        self.evalChanges = 0
        self.evalHits = 0
        self._show('reset')

    def onParThreshold(self, val):
        self._show('threshold_changed')

    def _show(self, event):
        state = self.ownerComp.op('state')
        if state is None:
            return
        state.clear()
        state.appendRow(['key', 'value'])
        state.appendRow(['event', event])
        state.appendRow(['last', '' if self.LastValue is None else self.LastValue])
        state.appendRow(['changes', int(self.evalChanges)])
        state.appendRow(['hits', int(self.evalHits)])

    def Snapshot(self):
        """Return the counters and the last signal value as a plain dict."""
        return {
            'changes': int(self.evalChanges),
            'hits': int(self.evalHits),
            'threshold': float(self.evalThreshold),
            'last': self.LastValue,
        }
```

`_registerSignal` does not null-check `signal` because `postInit` runs after the wiring in the workflow. If you separate the steps, add `if signal is None: return` and register again once it exists.

## What needs live TouchDesigner

Everything that depends on real CHOP cooking: a value change reaching the callback once and in a frame, the generated Execute DAT configuration, reinit behavior and `.tox` reload. Without a way to run TouchDesigner Python, hand over commands and label every TouchDesigner result as unchecked.

## Public API used

`NoNodeMixin` (`ChopExecType`, `RegisterChopExec`, `DeregisterChopExec`; also `RegisterDatExec`, `RegisterParExec`, `RegisterKeyboardShortcut`), `BaseEXT`, `ParTemplate.ensurePar`. Reference pages: [API-NoNodeMixin](https://github.com/davispolito/td-tools-public/wiki/API-NoNodeMixin), [API-Callbacks](https://github.com/davispolito/td-tools-public/wiki/API-Callbacks).
