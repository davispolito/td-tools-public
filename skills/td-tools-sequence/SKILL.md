---
name: td-tools-sequence
description: Generate and update operators from a TouchDesigner parameter sequence with td-tools, using the safe deferred pattern. Covers SeqTemplate, SyncSequenceFromNames, MonitorSequence, a BaseEXT class marked network_generating = True, postInit-time setup, SuspendCallbacks and the TOX-not-TDN rule for generator controllers. Use when asked for a dynamic list of items, a parameter sequence that creates or removes operators, or when a sequence edit crashes or corrupts blocks.
---

# td-tools: dynamic sequences and generated operators

Use this skill when a COMP keeps a list of items as a native parameter sequence and creates, updates or removes operators to match. Structural sequence work is the riskiest thing td-tools does in TouchDesigner. Follow the safe pattern exactly. The result is `DynamicGenerator`: a `Names` list and an `Apply` pulse fill an `Item` sequence, and one Constant TOP per item appears in a child COMP named `generated`.

## When to use

- A list of names (from a parameter, table, file or the user) must become sequence blocks and generated operators.
- A sequence edit corrupts blocks, crashes TouchDesigner, or loses values when items are reordered.
- If the COMP has no extension yet, start with `td-tools-parameters`. Per-block callbacks are described in `td-tools-callbacks`.

## Requirements

- td-tools v0.8.2 importable in TouchDesigner. Check: `import td_tools; print(td_tools.__file__)`. `importlib.metadata.version('td-tools')` gives the version of an installed package. If it fails, stop and send the user to the [Installation page](https://github.com/davispolito/td-tools-public/wiki/Installation). td-tools is not on PyPI. **Never run `pip`, `uv` or any environment manager yourself.**
- Python 3.11 or newer. Written for TouchDesigner 2025.33550 on macOS. Windows and other builds are not covered: read parameter names from the live operator and report differences.
- A way to run Python in the user's TouchDesigner (a tool you were given, or the user pasting into the Textport).

## The safe pattern (hard rules)

1. **Mark the class with `network_generating = True`.** This class attribute states that the extension creates or synchronizes sequences or operators. Use it on every extension that does. It does not replace rules 2 to 4.
2. **No structural work in `__init__`.** Do not create or sync a sequence while the extension initializes. In `__init__` store `self.ownerComp` and plain state only.
3. **Defer setup to `postInit`.** `onInitTD` schedules it: `run('args[0].postInit()', self, delayFrames=5)`. `postInit` creates the sequence with `SeqTemplate(...).createPar(page)` (create-only, safe to repeat), then calls `BaseEXT.__init__`. Until it has run, BaseEXT methods such as `SuspendCallbacks()` do not work, so keep a ready flag and queue early requests.
4. **Never change sequence structure inside a parameter callback.** Defer with `run(..., delayFrames=1)`. A pulse handler only calls `SetItems`, which schedules the edit.
5. **Wrap every structural change in `with self.SuspendCallbacks():`.** `SyncSequenceFromNames` does not suspend callbacks for you.
6. **Persist generator controllers as `.tox` with `initextonstart` on. Never TDN-externalize a controller whose extension creates or syncs its own sequence.** Block corruption and a TouchDesigner crash occur; excluding generated children does not fix it.
7. **Do not stack live steps.** Do not initialize, change sequence structure, inspect recursively and save in one burst. An agent must not save, close or restart the user's project. Hand persistence checks (save, reopen) to the user.
8. **Never use `destroyCustomPars()`** as a setup or migration strategy.
9. **Clones.** `SyncSequenceFromNames(..., clone_guard=True)` (the default) raises `CloneGuardError` and changes nothing when the owner is, or has, an armed clone. Do not pass `clone_guard=False` without the user's explicit decision.
10. **Moving blocks copies member values and writes them back as constants.** Expressions and binds on members of a moved block can be lost. Remove binds and references to blocks that will be removed or reindexed; use `pre_destroy=(block, key)`.
11. **Keys are stable strings; an index is not identity.** Reference operators relatively. Give every parameter `default=` and `help=`. Do not overwrite existing operators.

## Workflow

1. Wire the extension: Base COMP `DynamicGenerator`, a Text DAT named after the class, `ext0object` as `op('./Class').module.Class(me)`, `ext0name`, `ext0promote`, `initextonstart` on. Stop if the name is taken. (The `wire_extension` helper is in the `td-tools-parameters` skill.) Inside it create a Base COMP named `generated`.
2. `comp.par.reinitextensions.pulse()`. Wait about ten frames: `postInit` runs after five, then schedules the first sync a frame later.
3. Change `Names`, pulse `Apply`, and wait a few frames per change.
4. Reconcile by key, as the extension does: create what is missing, destroy what is gone, set per-item values.
5. Verify block names, generated operator names and preserved values after a reorder.
6. Stop before saving. Report which results were seen live.

### The extension

<!-- extension: DynamicGeneratorExt -->
```python
"""Dynamic generator: an Item sequence drives one Constant TOP per item."""
import re

from td_tools import BaseEXT, ParTemplate, SeqTemplate, SyncSequenceFromNames


class DynamicGeneratorExt(BaseEXT):
    network_generating = True

    def __init__(self, ownerComp):
        # Inert on purpose: no sequence, parameter or operator work while a file loads.
        self.ownerComp = ownerComp
        self._ready = False
        self._pending = None
        self.ApplyCount = 0
        self.LastReport = {}

    def onInitTD(self):
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self):
        pass

    def postInit(self):
        """Create the sequence and parameters, start callbacks, then sync the first items."""
        self._ensureParameters()
        BaseEXT.__init__(self, self.ownerComp, par_callback_on=True,
                         callback_dat_mode='package', defer_ready=False)
        self._ready = True
        names, self._pending = self._pending, None
        self.SetItems(names if names is not None else self._namesFromPar())

    def _ensureParameters(self):
        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == 'Items'), None)
        if page is None:
            page = owner.appendCustomPage('Items')
        ParTemplate(
            'Names', par_type='Str', label='Names', default='kick,snare,hat',
            help='Comma-separated item names. Pulse Apply to make the sequence match.',
        ).ensurePar(page)
        ParTemplate(
            'Apply', par_type='Pulse', label='Apply',
            help='Make the Item sequence and the generated TOPs match Names.',
        ).ensurePar(page)
        SeqTemplate('Item', label='Items', help='One block per generated item.', blocks=[
            ParTemplate('Name', par_type='Str', default='', readOnly=True,
                        help='Stable key of the item. Written from Names.'),
            ParTemplate('Gain', par_type='Float', default=1.0, min=0.0, max=1.0,
                        help='Gray level of the generated swatch, 0 to 1.'),
        ]).createPar(page)

    def _namesFromPar(self):
        return [name.strip() for name in str(self.evalNames).split(',') if name.strip()]

    def SetItems(self, names):
        """Make the sequence match names. The edit runs a frame later, so this is safe anywhere."""
        names = [str(name) for name in names]
        if not self._ready:
            self._pending = names
            return
        run('args[0]._applyItems(args[1])', self, names, delayFrames=1)

    def onParApply(self):
        self.SetItems(self._namesFromPar())

    def onSeqItemNGain(self, idx, val):
        self._rebuild()

    def _applyItems(self, names):
        with self.SuspendCallbacks():
            self.LastReport = SyncSequenceFromNames(self.ownerComp.seq.Item, names)
        self._rebuild()

    def _rebuild(self):
        """Create, update and remove one Constant TOP per block, keyed by Name."""
        bank = self.ownerComp.op('generated')
        if bank is None:
            return
        wanted = {}
        for block in self.ownerComp.seq.Item:
            key = str(block.par.Name.eval())
            if key:
                wanted['item_' + re.sub(r'\W', '_', key)] = float(block.par.Gain.eval())
        for child in list(bank.children):
            if child.name.startswith('item_') and child.name not in wanted:
                child.destroy()
        for name, gain in wanted.items():
            swatch = bank.op(name) or bank.create(constantTOP, name)
            for channel in ('colorr', 'colorg', 'colorb'):
                getattr(swatch.par, channel).val = gain
        self.ApplyCount += 1

    def Snapshot(self):
        """Return the block names, their gains and the generated operator names."""
        bank = self.ownerComp.op('generated')
        return {
            'items': [str(block.par.Name.eval()) for block in self.ownerComp.seq.Item],
            'gains': [float(block.par.Gain.eval()) for block in self.ownerComp.seq.Item],
            'generated': sorted(child.name for child in bank.children) if bank is not None else [],
        }
```

`constantTOP` is a TouchDesigner global in an extension DAT. `MonitorSequence` is the tool for watching a name table that feeds `SetItems`; see [API-Sequences](https://github.com/davispolito/td-tools-public/wiki/API-Sequences).

## What needs live TouchDesigner

Sequence creation and block operations on a real COMP, callback suspension, generated operator creation, `onInitTD` timing, and every persistence case (saving a `.tox` and reopening it). Without a way to run TouchDesigner Python, hand over commands and label every TouchDesigner result as unchecked. Do not attempt structural sequence work as pasted Textport lines in a burst.

## Public API used

`SeqTemplate`, `SyncSequenceFromNames` (`pre_destroy`, `clone_guard`), `BaseEXT` (`network_generating`, `SuspendCallbacks`, sequence hook `onSeq<S>N<member>`), `MonitorSequence`. Reference pages: [API-Sequences](https://github.com/davispolito/td-tools-public/wiki/API-Sequences), [API-Parameters](https://github.com/davispolito/td-tools-public/wiki/API-Parameters), [API-Clone-Guards](https://github.com/davispolito/td-tools-public/wiki/API-Clone-Guards), [Guide-Extension-Lifecycle](https://github.com/davispolito/td-tools-public/wiki/Guide-Extension-Lifecycle).
