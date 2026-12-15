"""Build the "Dynamic sequence generator" example COMP.

What it builds: one Base COMP with a headerless Table DAT named ``names``, a
parameter sequence ``Item`` (one block per name, with ``Name`` and ``Gain``) and
a child COMP ``generated`` that holds one Constant CHOP per name. Edit the table,
pulse **Sync**, and the sequence blocks and the CHOPs follow, in order. A name
that stays keeps its Gain.

The extension creates parameters, sequence blocks and operators, so it never
does that while it is being constructed or inside a callback. ``__init__`` only
stores the owner. ``onInitTD`` schedules ``postInit`` a few frames later, and
Sync schedules ``applyNames`` one frame later. The sequence changes in one step
and the operators in the next.

Use, in TouchDesigner (td_tools must be importable). In the Textport, replace
the placeholder path with this file's path:

    exec(open('examples/build_0062_dynamic_generator.py').read())
    comp = Build(ui.panes.current.owner)      # builds in the network you are viewing

Build() never saves your project and writes no file. It refuses to replace an
existing operator of the same name.

The file is self-contained. The extension text is stored inside the COMP, so
the COMP has no external DAT files.
"""

SPEC = {
    'id': 'dynamic_generator',
    'title': 'Dynamic sequence generator',
    'outcome': 'A deferred sequence edit updates the generated operators safely.',
    'comp': 'DynamicGenerator',
    'extension_dat': 'DynamicGeneratorExt',
    'extension_class': 'DynamicGeneratorExt',
    'tox': 'DynamicGenerator.tox',
    'dependencies': ['td-tools (BaseEXT, ParTemplate, SeqTemplate, SyncSequenceFromNames)'],
    'starting_state': 'names table: alpha, beta, gamma. Three Item blocks, Gain 1. Three Constant CHOPs in generated.',
    'interaction': [
        'Set Gain of the beta block to 2.5. The item_beta CHOP value follows.',
        'Edit the names table to gamma, beta, delta and pulse Sync. Blocks and CHOPs become gamma, beta, delta; '
        'item_alpha is gone and beta keeps Gain 2.5.',
        'Add a name with a space and a repeated name. They are skipped and Status says so.',
    ],
    'reset': 'Pulse Reset. The table returns to alpha, beta, gamma and every Gain to 1.',
    'cleanup': 'Delete the COMP. Everything it generates is inside it.',
}

DEFAULT_NAMES = ('alpha', 'beta', 'gamma')

# Names the verifier supplies when the extension runs outside TouchDesigner.
OFFLINE_GLOBALS = {'constantCHOP': 'constantCHOP'}

README_TEXT = '''Dynamic sequence generator (td-tools example)

What it shows
  A table of names drives a parameter sequence and one Constant CHOP per name.
  All structural work is deferred: the extension builds parameters a few
  frames after it starts, and Sync applies a table edit one frame after the
  pulse, with the generated callbacks paused while sequence blocks change.

Requirements
  td-tools must be importable in this project (TouchDesigner Python
  environment). Nothing else is needed: no other tools, no external files.

Try it
  1. Open the Generator page. Items shows three blocks: alpha, beta, gamma.
     The "generated" COMP holds item_alpha, item_beta and item_gamma.
  2. Set Gain of the beta block to 2.5. The item_beta CHOP value follows.
  3. Open the "names" Table DAT and change the rows to gamma, beta, delta.
     Pulse Sync. Blocks and CHOPs become gamma, beta, delta. item_alpha is
     removed and beta keeps Gain 2.5.
  4. Add a name that contains a space, and repeat one. Pulse Sync. Both are
     skipped; Status lists what was skipped.
  Names start with a letter and use letters, digits and underscores.

Reset
  Pulse Reset. The table returns to alpha, beta, gamma and every Gain to 1.

Cleanup
  Delete this COMP. Nothing is created outside it.

If nothing happens
  Open the Textport. An ImportError for td_tools means the package is not in
  the project environment. Pulse Re-Init Extensions on the Extensions page if
  the extension did not start. Do not edit the Items blocks by hand; Sync
  rewrites them from the table.
'''

EXTENSION_SOURCE = '''"""Dynamic sequence generator: a names table drives a sequence and generated CHOPs."""
import re

from td_tools import BaseEXT, ParTemplate, SeqTemplate, SyncSequenceFromNames

_NAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]*$')


class DynamicGeneratorExt(BaseEXT):
    # This class builds parameters, sequence blocks and operators. None of that
    # may run while the extension is constructed or inside a callback, so setup
    # lives in postInit and table edits in applyNames, both scheduled with run().
    network_generating = True
    PREFIX = 'item_'
    DEFAULT_NAMES = ('alpha', 'beta', 'gamma')

    def __init__(self, ownerComp):
        # Inert on purpose. TouchDesigner can run this while a file loads.
        self.ownerComp = ownerComp
        self._applying = False
        self._resetGains = False
        self._skipped = []
        self._names = []

    def onInitTD(self):
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self):
        pass

    def postInit(self):
        """Create missing parameters and start callbacks, then schedule the first sync."""
        self._ensureParameters()
        BaseEXT.__init__(self, self.ownerComp, par_callback_on=True,
                         callback_dat_mode='package', defer_ready=False)
        run('args[0].applyNames()', self, delayFrames=2)

    def _ensureParameters(self):
        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == 'Generator'), None)
        if page is None:
            page = owner.appendCustomPage('Generator')
        ParTemplate(
            'Sync', par_type='Pulse', label='Sync',
            help='Read the names table and make the Item blocks and the generated CHOPs match it. '
                 'Runs one frame after the pulse.',
        ).ensurePar(page)
        ParTemplate(
            'Reset', par_type='Pulse', label='Reset',
            help='Put the names table back to alpha, beta, gamma and every Gain back to 1.',
        ).ensurePar(page)
        count = ParTemplate(
            'Count', par_type='Int', label='Count', default=0, min=0, readOnly=True,
            help='Read-only. Number of names currently generated.',
        ).ensurePar(page)
        count.startSection = True
        ParTemplate(
            'Status', par_type='Str', label='Status', default='', readOnly=True,
            help='Read-only. The names last generated, and any names that were skipped.',
        ).ensurePar(page)
        SeqTemplate(
            'Item', label='Items', numBlocks=1,
            help='One block per name in the names table. Sync rewrites the blocks.',
            blocks=[
                ParTemplate('Name', par_type='Str', default='', readOnly=True,
                            help='Read-only. The name from the table. Sync sets it.'),
                ParTemplate('Gain', par_type='Float', default=1.0, min=0.0, max=10.0,
                            normMin=0.0, normMax=4.0, clampMin=True, clampMax=False,
                            help='Value of the Constant CHOP generated for this name.'),
            ],
        ).createPar(page)

    # --- callbacks -------------------------------------------------------------------

    def onParSync(self):
        # Never change structure inside the callback frame: schedule it.
        run('args[0].applyNames()', self, delayFrames=1)

    def onParReset(self):
        table = self.ownerComp.op('names')
        table.clear()
        for name in self.DEFAULT_NAMES:
            table.appendRow([name])
        self._resetGains = True
        run('args[0].applyNames()', self, delayFrames=1)

    def onSeqItemN(self, index):
        if not self._applying:
            self._pushGains()

    # --- structural work -------------------------------------------------------------

    def applyNames(self):
        """Make the Item blocks match the names table, then schedule the operators."""
        if self._applying:
            return
        self._applying = True
        try:
            names = self._readNames()
            sequence = self.ownerComp.seq.Item
            with self.SuspendCallbacks():
                SyncSequenceFromNames(sequence, names, 'Name')
                if self._resetGains:
                    for block in sequence:
                        self._blockPar(block, 'Gain').val = 1.0
            self._resetGains = False
            self._names = names
        finally:
            self._applying = False
        run('args[0].generateOperators()', self, delayFrames=1)

    def generateOperators(self):
        """Create, move and remove the generated Constant CHOPs to match the names."""
        names = list(self._names)
        generated = self.ownerComp.op('generated')
        if generated is None:
            return
        wanted = [self.PREFIX + name for name in names]
        kids = generated.children
        for child in list(kids.values() if isinstance(kids, dict) else kids):
            if child.name.startswith(self.PREFIX) and child.name not in wanted:
                child.destroy()
        for index, name in enumerate(names):
            node = generated.op(self.PREFIX + name)
            if node is None:
                node = generated.create(constantCHOP, self.PREFIX + name)
                node.par.name0 = 'gain'
            node.nodeX, node.nodeY = 200 * index, 0
        self._pushGains()
        self.evalCount = len(names)
        text = ', '.join(names) if names else 'no names'
        if self._skipped:
            text += ' (skipped: ' + ', '.join(self._skipped) + ')'
        self.evalStatus = text

    def _readNames(self):
        """Valid, unique names from the table. Records what was skipped."""
        names, self._skipped = [], []
        table = self.ownerComp.op('names')
        for row in table.rows():
            text = str(row[0].val).strip() if row else ''
            if not text:
                continue
            if not _NAME.match(text):
                self._skipped.append(repr(text))
            elif text in names:
                self._skipped.append('duplicate ' + text)
            else:
                names.append(text)
        return names

    def _pushGains(self):
        """Write each block's Gain to its CHOP. No structure changes."""
        generated = self.ownerComp.op('generated')
        if generated is None:
            return
        for block in self.ownerComp.seq.Item:
            name = str(self._blockPar(block, 'Name').eval())
            node = generated.op(self.PREFIX + name) if name else None
            if node is not None:
                node.par.value0 = float(self._blockPar(block, 'Gain').eval())

    @staticmethod
    def _blockPar(block, name):
        try:
            return getattr(block.par, name)
        except AttributeError:
            pass
        for par in block.par.values() if hasattr(block.par, 'values') else block.par:
            if par.name.lower().endswith(name.lower()):
                return par
        raise AttributeError(name)

    def Snapshot(self):
        """Return the generated state as a plain dict."""
        blocks = {}
        for block in self.ownerComp.seq.Item:
            name = str(self._blockPar(block, 'Name').eval())
            if name:
                blocks[name] = float(self._blockPar(block, 'Gain').eval())
        return {'count': int(self.evalCount), 'gains': blocks}
'''

# Operators inside the COMP: (type, name, x, y, {parameter: value}).
NETWORK = [
    ('tableDAT', 'names', 0, 0, {}),
    ('baseCOMP', 'generated', 400, 0, {}),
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
    names = comp.op('names')
    names.clear()
    for default in DEFAULT_NAMES:
        names.appendRow([default])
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
    """Initialize the extension and run its setup now. Returns the extension.

    The sequence and operators follow over the next frames, as they do after a
    file load.
    """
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

    Refuses to overwrite. Pulse Reset first so the saved file holds the
    default names.
    """
    import os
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
