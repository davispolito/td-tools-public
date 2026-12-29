---
name: td-tools-presets
description: Add per-COMP presets to a TouchDesigner extension with td-tools PresetMixin. Saves a COMP's custom parameter state as named presets in a library folder and recalls each with checks and rollback. Use when asked to save and recall looks, scenes or settings on a COMP, add a Presets page, or fix a preset recall that fails, recalls nothing or reports Modified.
---

# td-tools: presets

Use this skill to give one COMP its own presets: save the current look under a name, change things, then recall the saved look with its original control values. The result is `VisualPresets`: `Tint`, `Brightness` and `Opacity` drive a Constant TOP, and the Presets page saves and recalls them.

## When to use

- The user wants save and recall of a COMP's custom parameters, or a Presets page with Save, Save As and Recall.
- A recall fails, reports `Modified`, or recalls nothing.
- If the COMP has no extension yet, start with `td-tools-parameters`.

## Requirements

- td-tools v0.8.2 importable in TouchDesigner. Check: `import td_tools; print(td_tools.__file__)`. `importlib.metadata.version('td-tools')` gives the version of an installed package. If it fails, stop and send the user to the [Installation page](https://github.com/davispolito/td-tools-public/wiki/Installation). td-tools is not on PyPI. **Never run `pip`, `uv` or any environment manager yourself.**
- Python 3.11 or newer. Written for TouchDesigner 2025.33550 on macOS. Windows and other builds are not covered.
- A way to run Python in the user's TouchDesigner (a tool you were given, or the user pasting into the Textport).
- Optional: PyYAML from the `config` extra (`td-tools[config]`). With it the current preset survives a restart in `config.state.yaml`. Without it the identity stays in COMP storage and `Presetstatus` says so. If it is missing, tell the user; do not install it.

## What it does and does not do

- `PresetMixin` adds a **Presets** page: `Preset`, `Presetname`, `Presetsave`, `Presetsaveas`, `Presetrecall`, `Presetrefresh`, `Presetlibrary`, and read-only `Presetcurrent`, `Presetmodified`, `Presetstatus`. Public methods: `SavePresetAs`, `SavePreset`, `RecallPreset`, `RefreshPresetStatus`, `CapturePreset`.
- It saves the **authored** state of each captured parameter (mode, constant, expression, bind), not the evaluated result.
- Each COMP opts in through its own extension. There is no project-wide controller. td-tools **never creates or deletes operators** for presets.
- Recall checks every participant, writes, verifies, and rolls back every write if anything fails. Rollback restores authored state only; it does not undo callbacks that already ran.

## Rules

1. **Class order matters.** `class VisualPresetsExt(PresetMixin, BaseEXT)`. Call `BaseEXT.__init__` first, then `PresetMixin.__init__`. Listing `BaseEXT` first raises `TypeError`.
2. **Keep `__init__` inert and defer setup.** `onInitTD` schedules `postInit` with `run('args[0].postInit()', self, delayFrames=5)`. `postInit` ensures the parameters, then runs both `__init__` methods, then draws the current look. It is safe to repeat.
3. **Set `presetKind`** to a short lowercase string (`'look'`). A preset recalls only onto an owner of the same kind. Names are unique per kind, ignoring case.
4. **Use `par_callback_on=True, callback_dat_mode='package'`.** Without BaseEXT callbacks the Presets buttons and live `Modified` tracking do nothing, though the public methods still work.
5. **Selecting is not recalling.** Choosing a name in `Preset` does nothing until `Presetrecall` is pulsed or `RecallPreset(name)` is called.
6. **`SavePreset` needs an identity.** After Save As the COMP has a current preset. Before that, `SavePreset` fails and says to use Save As.
7. **A recall can be pending.** `RecallPreset` returns `pending: True` when it waits for frames. Read `Presetstatus`, or use `onPresetRecalled`, for the final result, not the return value.
8. **Redraw in `onPresetRecalled`.** Recall writes parameters like any edit. Update the display there so it is right after a recall.
9. **Adapters need explicit names.** `ParameterAdapter(names=None)` captures every custom parameter, including the Presets page. Pass the names you want.
10. **The library is files.** Location order: the `Presetlibrary` parameter, then `presets.library` in `config.yaml` for the active mode, then a `presets` folder next to the project. `PresetMixin.__init__(owner, library_file='presets/visual-looks')` sets the default for this COMP, relative to the project folder. A folder library holds one JSON file per preset. Tell the user where presets land, and do not delete them without asking.
11. **Never edit `config.state.yaml` by hand.** td-tools writes the current preset there, per mode.
12. **Reference operators relatively**, give every parameter `default=` and `help=`, do not overwrite existing operators, and do not save or restart the user's project.

## Workflow

1. Wire the extension: Base COMP, Text DAT named after the class, `ext0object` as `op('./Class').module.Class(me)`, `ext0name`, `ext0promote`, `initextonstart` on. Stop if the COMP name is taken. (The `wire_extension` helper is in the `td-tools-parameters` skill.)
2. Create a Constant TOP `swatch` inside it, then `comp.par.reinitextensions.pulse()`. Wait about six frames.
3. Save two looks with `SavePresetAs`, change the controls, recall each, and compare.
4. Report where the preset files were written and which results were seen live.

### The extension

<!-- extension: VisualPresetsExt -->
```python
"""Visual presets: three look controls and a per-COMP preset library."""
from td_tools import BaseEXT, ParTemplate, PresetMixin


class VisualPresetsExt(PresetMixin, BaseEXT):
    presetKind = 'look'

    def __init__(self, ownerComp):
        # Inert on purpose. TouchDesigner can run this while a file loads, so
        # parameters and callback operators are created later, in postInit.
        self.ownerComp = ownerComp

    def onInitTD(self):
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self):
        pass

    def postInit(self):
        """Create missing parameters, start callbacks and presets, show the look."""
        self._ensureParameters()
        BaseEXT.__init__(self, self.ownerComp, par_callback_on=True,
                         callback_dat_mode='package', defer_ready=False)
        PresetMixin.__init__(self, self.ownerComp, library_file='presets/visual-looks')
        self._show()

    def _ensureParameters(self):
        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == 'Look'), None)
        if page is None:
            page = owner.appendCustomPage('Look')
        ParTemplate(
            'Tint', par_type='RGB', label='Tint', default=(0.9, 0.4, 0.1),
            help='Base color of the swatch TOP. Saved in a preset.',
        ).ensurePar(page)
        ParTemplate(
            'Brightness', par_type='Float', label='Brightness', default=1.0,
            min=0.0, max=1.0, normMin=0.0, normMax=1.0, clampMin=True, clampMax=True,
            help='Multiplies Tint before it reaches the swatch. 0 is black, 1 is full color.',
        ).ensurePar(page)
        ParTemplate(
            'Opacity', par_type='Float', label='Opacity', default=1.0,
            min=0.0, max=1.0, normMin=0.0, normMax=1.0, clampMin=True, clampMax=True,
            help='Alpha of the swatch TOP. 1 is opaque.',
        ).ensurePar(page)

    def onParBrightness(self, val):
        self._show()

    def onParOpacity(self, val):
        self._show()

    def onParGroupTint(self, values):
        self._show()

    def onPresetRecalled(self, preset_id):
        # Recall writes parameters; draw the result without waiting for callbacks.
        self._show()

    def _show(self):
        """Write the swatch TOP from the Look controls."""
        swatch = self.ownerComp.op('swatch')
        if swatch is None:
            return
        brightness = float(self.evalBrightness)
        red, green, blue = (float(v) * brightness for v in self.evalGroupTint)
        swatch.par.colorr, swatch.par.colorg, swatch.par.colorb = red, green, blue
        swatch.par.alpha = float(self.evalOpacity)

    def Snapshot(self):
        """Return the Look controls as a plain dict."""
        return {
            'tint': [float(v) for v in self.evalGroupTint],
            'brightness': float(self.evalBrightness),
            'opacity': float(self.evalOpacity),
        }
```

## What needs live TouchDesigner

The Presets buttons, `Modified` tracking, deferred recall, files written into the real project folder, and the identity across a restart. Without a way to run TouchDesigner Python, hand over commands and label every TouchDesigner result as unchecked.

## Public API used

`PresetMixin` (`presetKind`, `library_file`, `SavePresetAs`, `RecallPreset`, `RefreshPresetStatus`, `PresetIdentity`, `onPresetRecalled`, the Presets page), `BaseEXT`, `ParTemplate.ensurePar`. Reference pages: [API-PresetMixin](https://github.com/davispolito/td-tools-public/wiki/API-PresetMixin), [API-PresetLibrary](https://github.com/davispolito/td-tools-public/wiki/API-PresetLibrary), [API-Preset-Adapters](https://github.com/davispolito/td-tools-public/wiki/API-Preset-Adapters), [API-Config-State](https://github.com/davispolito/td-tools-public/wiki/API-Config-State).
