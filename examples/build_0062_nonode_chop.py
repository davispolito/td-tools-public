"""Build the "CHOP-driven NoNodeMixin" example COMP.

What it builds: a wrapper Base COMP ``ChopNoNodeExample`` that holds one
controller Base COMP. The controller has a Constant CHOP named ``signal``
(channel ``level``), a Table DAT named ``state`` and an extension that mixes
BaseEXT and NoNodeMixin. A change of the ``level`` channel calls the extension
once. NoNodeMixin builds its Execute DAT helper in the controller's parent, so
the wrapper keeps that helper inside the saved .tox and one delete removes it.

Use, in TouchDesigner (td_tools must be importable). In the Textport, replace
the placeholder path with this file's path:

    exec(open('PATH/TO/build_0062_nonode_chop.py').read())
    comp = Build(ui.panes.current.owner)      # builds in the network you are viewing

Build() never saves the project and never writes a file. ExportTox(comp, path)
saves the wrapper as a .tox at an explicit path and refuses to overwrite.

The file is self-contained. The extension text is stored inside the COMP, so
the saved .tox has no external DAT files.
"""
import os

SPEC = {
    'id': 'nonode_chop',
    'title': 'CHOP-driven NoNodeMixin controller',
    'outcome': 'A CHOP change reaches the intended owner once, including after reinit.',
    'comp': 'ChopNoNodeExample',
    'owner': 'controller',
    'extension_dat': 'ChopControllerExt',
    'extension_class': 'ChopControllerExt',
    'tox': 'ChopNoNodeExample.tox',
    'dependencies': ['td-tools (BaseEXT, NoNodeMixin, ParTemplate)'],
    'starting_state': 'signal level 0, Threshold 0.5, Changes 0, Hits 0.',
    'interaction': [
        'Set the Value 0 parameter of the signal CHOP to 0.8. Changes reads 1 and Hits reads 1.',
        'Set it to 0.2. Changes reads 2 and Hits stays 1.',
        'Pulse Re-Init Extensions on the controller, then set the value to 0.9. Changes grows by exactly 1.',
    ],
    'reset': 'Pulse Reset on the controller. Changes and Hits return to 0.',
    'cleanup': 'Delete the wrapper COMP. The Execute DAT helper lives inside it.',
}

README_TEXT = '''CHOP-driven NoNodeMixin controller (td-tools example)

What it shows
  NoNodeMixin watches a CHOP channel without hand-built Execute DATs. You
  register a Python method; td-tools creates the CHOP Execute DAT for you.
  The "controller" COMP owns the extension (BaseEXT + NoNodeMixin).

Requirements
  td-tools must be importable in this project (TouchDesigner Python
  environment). Nothing else is needed: no other tools, no external files.

Try it
  1. Open the "controller" COMP and its Controls page.
  2. Select the "signal" Constant CHOP and set Value 0 to 0.8. On the
     controller, Changes reads 1 and Hits reads 1 (0.8 is at or above
     Threshold).
  3. Set Value 0 to 0.2. Changes reads 2; Hits stays 1.
  4. Pulse Re-Init Extensions on the controller's Extensions page, wait a
     moment, then set Value 0 to 0.9. Changes grows by exactly 1: the old
     registration is gone and the new one is the only one.

Where the helper lives
  NoNodeMixin creates "controller_tdtools_callbacks" next to the controller,
  inside this wrapper COMP. Do not edit it. It is rebuilt on every init.

Reset
  Pulse Reset on the controller.

Cleanup
  Delete this wrapper COMP. Nothing is created outside it.

If nothing happens
  Open the Textport. An ImportError for td_tools means the package is not in
  the project environment. Pulse Re-Init Extensions on the controller if the
  extension did not start.
'''

EXTENSION_SOURCE = '''"""CHOP-driven controller: BaseEXT for parameters, NoNodeMixin for a CHOP."""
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
'''

# Operators inside the controller: (type, name, x, y, {parameter: value}).
NETWORK = [
    ('constantCHOP', 'signal', 0, 0, {'name0': 'level', 'value0': 0.0}),
    ('tableDAT', 'state', 400, 0, {}),
]
DOCS = [
    (SPEC['extension_dat'], 0, -400),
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
    """Create the wrapper, the controller, its operators and extension wiring.

    No frames pass. Does not initialize the extension. Call Activate(wrapper)
    next, or Build(). Raises RuntimeError when the name is already taken.
    """
    name = name or SPEC['comp']
    if parent_comp.op(name) is not None:
        raise RuntimeError('%s already exists in %s' % (name, parent_comp.path))
    wrapper = parent_comp.create(_tdType('baseCOMP'), name)
    wrapper.nodeX, wrapper.nodeY = _freePosition(parent_comp)
    readme = wrapper.create(_tdType('textDAT'), 'README')
    readme.nodeX, readme.nodeY = 400, 0
    readme.text = README_TEXT
    comp = wrapper.create(_tdType('baseCOMP'), SPEC['owner'])
    comp.nodeX, comp.nodeY = 0, 0
    for type_name, op_name, x, y, pars in NETWORK:
        node = comp.create(_tdType(type_name), op_name)
        node.nodeX, node.nodeY = x, y
        for par_name, value in pars.items():
            setattr(node.par, par_name, value)
    ext_dat = comp.create(_tdType('textDAT'), SPEC['extension_dat'])
    ext_dat.nodeX, ext_dat.nodeY = DOCS[0][1], DOCS[0][2]
    ext_dat.text = EXTENSION_SOURCE
    comp.par.ext0object = "op('./%s').module.%s(me)" % (SPEC['extension_dat'], SPEC['extension_class'])
    comp.par.ext0name = SPEC['extension_class']
    comp.par.ext0promote = True
    comp.par.initextonstart = True
    return wrapper


def Activate(wrapper):
    """Initialize the controller's extension and run its setup now.

    Returns the extension. NoNodeMixin builds its helper inside the wrapper.
    """
    comp = wrapper.op(SPEC['owner'])
    comp.par.reinitextensions.pulse()
    extension = getattr(comp.ext, SPEC['extension_class'])
    extension.postInit()
    return extension


def Build(parent_comp, name=None):
    """Build and activate the example. Returns the wrapper COMP."""
    wrapper = BuildNetwork(parent_comp, name)
    Activate(wrapper)
    return wrapper


def ExportTox(wrapper, path):
    """Save the wrapper as a .tox at an explicit path. Returns (path, size).

    Refuses to overwrite. Pulse Reset on the controller first so the saved file
    holds zero counters.
    """
    path = str(path)
    if not path.lower().endswith('.tox'):
        raise ValueError('path must end in .tox')
    if os.path.exists(path):
        raise FileExistsError(path)
    wrapper.save(path)
    size = os.path.getsize(path)
    if size <= 0:
        raise RuntimeError('saved file is empty: ' + path)
    return path, size
