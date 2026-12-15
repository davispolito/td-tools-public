"""Build the "Parameter controller" example COMP.

What it builds: one Base COMP with custom parameters (Gain, Offset, Invert,
Reset, Level), a Constant CHOP named ``output`` and a BaseEXT extension. A
parameter change updates the ``level`` channel of ``output``.

    level = Gain * 0.5 + Offset          (negated when Invert is 1)

Use, in TouchDesigner (td_tools must be importable; see the Installation
page). In the Textport, replace the placeholder path with this file's path:

    exec(open('PATH/TO/build_0062_parameter_controller.py').read())
    comp = Build(ui.panes.current.owner)

Build() creates the COMP next to the other children of the COMP you pass (here,
the network in the current pane).
It never saves the project and never writes a file. ExportTox(comp, path)
saves the COMP as a .tox at an explicit path and refuses to overwrite.

The file is self-contained: no other module is imported except td_tools, which
the extension imports when TouchDesigner loads it. The extension text is stored
inside the COMP, so the saved .tox has no external DAT files.
"""
import os

SPEC = {
    'id': 'parameter_controller',
    'title': 'Parameter controller',
    'outcome': 'Adjust a control and observe the corresponding output change.',
    'comp': 'ParameterController',
    'extension_dat': 'ParameterControllerExt',
    'extension_class': 'ParameterControllerExt',
    'tox': 'ParameterController.tox',
    'dependencies': ['td-tools (BaseEXT, ParTemplate)'],
    'starting_state': 'Gain 1, Offset 0, Invert off. Level reads 0.5.',
    'interaction': [
        'Set Gain to 2. Level reads 1.0.',
        'Set Offset to 0.25. Level reads 1.25.',
        'Turn Invert on. Level reads -1.25.',
    ],
    'reset': 'Pulse Reset. Gain 1, Offset 0, Invert off, Level 0.5.',
    'cleanup': 'Delete the COMP. It creates nothing outside itself.',
}

README_TEXT = '''Parameter controller (td-tools example)

What it shows
  Custom parameters on this COMP drive one output channel. The extension is a
  td_tools BaseEXT subclass. Its onParGain, onParOffset and onParInvert hooks
  run when you change a parameter.

Requirements
  td-tools must be importable in this project (TouchDesigner Python
  environment). Nothing else is needed: no other tools, no external files.

Try it
  1. Open the Controller page on this COMP.
  2. Set Gain to 2. The Level parameter and the level channel of the
     "output" CHOP change to 1.0.
  3. Set Offset to 0.25, then turn Invert on.
  formula: level = Gain * 0.5 + Offset, negated when Invert is on.

Reset
  Pulse Reset. Gain 1, Offset 0, Invert off.

Cleanup
  Delete this COMP. It creates nothing outside itself.

If nothing happens
  Open the Textport. An ImportError for td_tools means the package is not in
  the project environment. A callback needs the extension to be initialized:
  pulse Re-Init Extensions on the Extensions page.
'''

EXTENSION_SOURCE = '''"""Parameter controller: custom parameters drive one output channel."""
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
'''

# (operator type, name, x, y, {parameter: value}) on a 200-unit grid.
NETWORK = [
    ('constantCHOP', 'output', 0, 0, {'name0': 'level', 'value0': 0.5}),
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
