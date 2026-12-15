"""Build the "Callback counter" example COMP.

What it builds: one Base COMP with a pulse, a toggle, an integer and an RGB
color parameter, a Table DAT named ``state`` and a Constant TOP named
``swatch``. Pulsing Increment adds Step to Count once. Changing Tint changes
the swatch color and the state table.

Use, in TouchDesigner (td_tools must be importable). In the Textport, replace
the placeholder path with this file's path:

    exec(open('PATH/TO/build_0062_counter_color.py').read())
    comp = Build(ui.panes.current.owner)      # builds in the network you are viewing

Build() never saves the project and never writes a file. ExportTox(comp, path)
saves the COMP as a .tox at an explicit path and refuses to overwrite.

The file is self-contained. The extension text is stored inside the COMP, so
the saved .tox has no external DAT files.
"""
import os

SPEC = {
    'id': 'counter_color',
    'title': 'Callback counter',
    'outcome': 'A pulse increments once and a color change updates the display.',
    'comp': 'CallbackCounter',
    'extension_dat': 'CallbackCounterExt',
    'extension_class': 'CallbackCounterExt',
    'tox': 'CallbackCounter.tox',
    'dependencies': ['td-tools (BaseEXT, ParTemplate)'],
    'starting_state': 'Count 0, Step 1, Enabled on, Tint (0.2, 0.5, 0.9).',
    'interaction': [
        'Pulse Increment once. Count reads 1.',
        'Set Step to 5 and pulse Increment. Count reads 6.',
        'Turn Enabled off and pulse Increment. Count stays 6.',
        'Change Tint. The swatch TOP shows the new color and the state table follows.',
    ],
    'reset': 'Pulse Reset. Count 0. Tint and Step keep their values.',
    'cleanup': 'Delete the COMP. It creates nothing outside itself.',
}

README_TEXT = '''Callback counter (td-tools example)

What it shows
  A Pulse parameter and an RGB parameter group call methods on a td_tools
  BaseEXT extension. onParIncrement runs once per pulse. onParGroupTint runs
  once per color change.

Requirements
  td-tools must be importable in this project (TouchDesigner Python
  environment). Nothing else is needed: no other tools, no external files.

Try it
  1. Open the Counter page on this COMP.
  2. Pulse Increment. Count goes from 0 to 1. The "state" table shows it.
  3. Set Step to 5 and pulse Increment again. Count is 6.
  4. Turn Enabled off and pulse Increment. Count stays 6; the state table
     event reads increment_ignored_disabled.
  5. Change Tint. The "swatch" TOP changes color; the state table shows the
     new values.

Reset
  Pulse Reset. Count returns to 0.

Cleanup
  Delete this COMP. It creates nothing outside itself.

If nothing happens
  Open the Textport. An ImportError for td_tools means the package is not in
  the project environment. Pulse Re-Init Extensions on the Extensions page
  if the extension did not start.
'''

EXTENSION_SOURCE = '''"""Callback counter: a pulse, a toggle, an int and a color group."""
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
'''

# (operator type, name, x, y, {parameter: value}) on a 200-unit grid.
NETWORK = [
    ('constantTOP', 'swatch', 0, 0, {'colorr': 0.2, 'colorg': 0.5, 'colorb': 0.9}),
    ('tableDAT', 'state', 400, 0, {}),
]
DOCS = [
    (SPEC['extension_dat'], 0, -400),
    ('README', 400, -400),
]


def _tdType(name):
    """Return the TouchDesigner operator class, or the name itself outside TD."""
    try:
        import td
    except ImportError:
        return name
    return getattr(td, name)


def _freePosition(parent_comp):
    right = 0
    children = parent_comp.children
    for child in (children.values() if isinstance(children, dict) else children):
        right = max(right, int(child.nodeX) + int(getattr(child, 'nodeWidth', 200)))
    return ((right + 399) // 200) * 200, 0


def BuildNetwork(parent_comp, name=None):
    """Create the COMP, its operators and the extension wiring. No frames pass.

    Does not initialize the extension. Call Activate(comp) next, or Build().
    Raises RuntimeError when the name is already taken in parent_comp.
    """
    name = name or SPEC['comp']
    if parent_comp.op(name) is not None:
        raise RuntimeError('%s already exists in %s' % (name, parent_comp.path))
    comp = parent_comp.create(_tdType('baseCOMP'), name)
    comp.nodeX, comp.nodeY = _freePosition(parent_comp)
    for type_name, op_name, x, y, pars in NETWORK:
        node = comp.create(_tdType(type_name), op_name)
        node.nodeX, node.nodeY = x, y
        for par_name, value in pars.items():
            setattr(node.par, par_name, value)
    ext_dat = comp.create(_tdType('textDAT'), SPEC['extension_dat'])
    ext_dat.nodeX, ext_dat.nodeY = DOCS[0][1], DOCS[0][2]
    ext_dat.text = EXTENSION_SOURCE
    readme = comp.create(_tdType('textDAT'), 'README')
    readme.nodeX, readme.nodeY = DOCS[1][1], DOCS[1][2]
    readme.text = README_TEXT
    comp.par.ext0object = "op('./%s').module.%s(me)" % (SPEC['extension_dat'], SPEC['extension_class'])
    comp.par.ext0name = SPEC['extension_class']
    comp.par.ext0promote = True
    comp.par.initextonstart = True
    return comp


def Activate(comp):
    """Initialize the extension and run its setup now. Returns the extension."""
    comp.par.reinitextensions.pulse()
    extension = getattr(comp.ext, SPEC['extension_class'])
    extension.postInit()
    return extension


def Build(parent_comp, name=None):
    """Build and activate the example. Returns the new COMP."""
    comp = BuildNetwork(parent_comp, name)
    Activate(comp)
    return comp


def ExportTox(comp, path):
    """Save comp as a .tox at an explicit path. Returns (path, size in bytes).

    Refuses to overwrite. Reset the example first (pulse Reset) so the saved
    file holds default values.
    """
    path = str(path)
    if not path.lower().endswith('.tox'):
        raise ValueError('path must end in .tox')
    if os.path.exists(path):
        raise FileExistsError(path)
    comp.save(path)
    size = os.path.getsize(path)
    if size <= 0:
        raise RuntimeError('saved file is empty: ' + path)
    return path, size
