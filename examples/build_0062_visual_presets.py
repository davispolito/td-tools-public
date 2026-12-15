"""Build the "Visual presets" example COMP.

What it builds: one Base COMP with Tint, Brightness and Opacity parameters that
drive a Constant TOP named ``swatch``, plus the td_tools Presets page
(PresetMixin). Save two looks, change the controls, recall each look, and the
controls and the swatch return to the saved values.

Files: PresetMixin creates the folder ``presets/visual-looks`` (relative to the
project folder) when the COMP starts. Saving a preset adds JSON files there and,
when PyYAML is installed, writes ``config.state.yaml`` next to ``config.yaml``.
Without PyYAML the current-preset identity is kept in the COMP's storage.

Use, in TouchDesigner (td_tools must be importable). In the Textport, replace
the placeholder path with this file's path:

    exec(open('PATH/TO/build_0062_visual_presets.py').read())
    comp = Build(ui.panes.current.owner)      # builds in the network you are viewing

Build() never saves the project and writes no preset. ExportTox(comp, path)
saves the COMP as a .tox at an explicit path and refuses to overwrite.

The file is self-contained. The extension text is stored inside the COMP, so
the saved .tox has no external DAT files.
"""
import os

SPEC = {
    'id': 'visual_presets',
    'title': 'Visual presets',
    'outcome': 'Save two looks and recall each with its original controls.',
    'comp': 'VisualPresets',
    'extension_dat': 'VisualPresetsExt',
    'extension_class': 'VisualPresetsExt',
    'tox': 'VisualPresets.tox',
    'dependencies': ['td-tools (BaseEXT, PresetMixin, ParTemplate)',
                     'PyYAML optional (td-tools[config]); without it the current preset is kept in COMP storage'],
    'starting_state': 'Tint (0.9, 0.4, 0.1), Brightness 1, Opacity 1. No presets saved.',
    'interaction': [
        'Type "Warm" in Presetname and pulse Save As.',
        'Set Tint to (0.1, 0.4, 0.9) and Brightness to 0.5. Type "Cool" and pulse Save As.',
        'Pick Warm in Preset and pulse Recall. Tint, Brightness and the swatch return to the Warm values.',
        'Pick Cool and pulse Recall. They return to the Cool values.',
    ],
    'reset': 'Recall Warm, or set the three controls back to their defaults.',
    'cleanup': 'Delete the COMP. Delete the folder presets/visual-looks in the project folder '
               'and, if you want, the entry for this COMP in config.state.yaml.',
}

README_TEXT = '''Visual presets (td-tools example)

What it shows
  PresetMixin adds a Presets page. A preset stores the authored state of the
  Look page: Tint, Brightness and Opacity. Recall writes those values back
  and checks them. The "swatch" TOP follows the controls.

Requirements
  td-tools must be importable in this project (TouchDesigner Python
  environment). PyYAML is optional. No other tools, no external DAT files.

Try it
  1. Open the Look page. Leave the defaults. On the Presets page type Warm
     in Presetname and pulse Save As.
  2. On the Look page set Tint to blue, Brightness to 0.5. On the Presets
     page type Cool in Presetname and pulse Save As.
  3. Choose Warm in Preset and pulse Recall. The Look controls and the
     swatch return to the Warm values. Choose Cool and recall it too.
  Presetcurrent shows the current preset name; an asterisk means the
  controls differ from the saved preset.

Where files go
  JSON files in presets/visual-looks next to your project file. The empty
  folder is created when the COMP starts; each Save As adds one file. With
  PyYAML installed, config.state.yaml next to config.yaml remembers the
  current preset. This example never saves your project.

Reset
  Recall Warm, or set Tint, Brightness and Opacity back to their defaults.

Cleanup
  Delete this COMP. Delete the folder presets/visual-looks. Optionally
  remove this COMP's entry from config.state.yaml.

If nothing happens
  Open the Textport. An ImportError for td_tools means the package is not in
  the project environment. Presetstatus shows the last command result.
'''

EXTENSION_SOURCE = '''"""Visual presets: three look controls and a per-COMP preset library."""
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
'''

# (operator type, name, x, y, {parameter: value}) on a 200-unit grid.
NETWORK = [
    ('constantTOP', 'swatch', 0, 0, {'colorr': 0.9, 'colorg': 0.4, 'colorb': 0.1, 'alpha': 1.0}),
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

    Refuses to overwrite. Recall a preset or reset the controls first so the
    saved file holds default values. Presets are files outside the .tox and are
    not part of it.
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
