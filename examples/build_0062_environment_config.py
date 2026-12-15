"""Build the "Environment configuration" example COMP.

What it builds: a wrapper Base COMP ``EnvironmentConfigExample`` that holds one
``controller`` Base COMP. The controller uses ``ConfigLoaderEXT`` to read a small
sample file, picks the section named by the ``MODE`` environment variable and
shows the result: the active mode, a label and a level. A ``Note`` parameter is
a setting of your own; a reload, a mode switch and a re-init all leave it alone.

Nothing outside the example changes unless you ask:

- The example reads only its own sample file, never your project's config.yaml.
  The file does not exist until you pulse **Write Sample**, and that never
  overwrites an existing file.
- The ConfigLoaderEXT VS Code page is there, with **VS Code Setup** off.
  **Preview VS Code Setup** runs ``SetupVSCode(dry_run=True)``, which writes
  nothing. Only turning **VS Code Setup** on writes a ``.code-workspace`` file,
  ``typings/`` and extension stubs, and its scope is this wrapper COMP.

The extension builds parameters and a callback package, so it does that in a
deferred ``postInit`` and keeps ``__init__`` inert.

Use, in TouchDesigner (td_tools must be importable, and a td_tools release with
the ConfigLoaderEXT VS Code controls). In the Textport, replace the placeholder
path with this file's path:

    exec(open('examples/build_0062_environment_config.py').read())
    comp = Build(ui.panes.current.owner)      # builds in the network you are viewing

Build() never saves your project and writes no file. It refuses to replace an
existing operator of the same name.

The file is self-contained. The extension text is stored inside the COMP, so
the COMP has no external DAT files.
"""

SPEC = {
    'id': 'environment_config',
    'title': 'Environment configuration',
    'outcome': 'Switch modes and exercise opt-in editor setup without losing settings.',
    'comp': 'EnvironmentConfigExample',
    'owner': 'controller',
    'extension_dat': 'EnvironmentConfigExt',
    'extension_class': 'EnvironmentConfigExt',
    'tox': 'EnvironmentConfigExample.tox',
    'dependencies': ['td-tools (BaseEXT, ConfigLoaderEXT with the VS Code controls, ParTemplate)',
                     'PyYAML (td-tools[config])'],
    'starting_state': 'No sample file. VS Code Setup off. Note "keep me". Mode default, Label empty, Level 0.',
    'interaction': [
        'Pulse Write Sample. The sample file appears next to the project file and loads: '
        'Mode default, Label Default environment, Level 0.25.',
        'Set Note to "my setting". Set MODE=dev in the environment and pulse Reload Config. '
        'Mode dev, Label Dev environment, Level 0.75. Note is unchanged.',
        'Pulse Preview VS Code Setup. Vscodestatus starts with Preview and no file is written.',
    ],
    'reset': 'Unset MODE and pulse Reload Config. Set Note back to "keep me".',
    'cleanup': 'Delete the wrapper COMP. Delete environment-example.yaml next to the project file if you wrote it. '
               'Files VS Code Setup wrote, if you turned it on, stay until you delete them.',
}

SAMPLE_LINES = [
    '# Sample environment configuration for the td-tools example.',
    "# Safe to edit or delete. The example never reads or writes your project's config.yaml.",
    'vars:',
    '  mode: ${MODE}',
    'default:',
    '  example:',
    '    label: Default environment',
    '    level: 0.25',
    'dev:',
    '  example:',
    '    label: Dev environment',
    '    level: 0.75',
    'production:',
    '  example:',
    '    label: Production environment',
    '    level: 1.0',
]
SAMPLE_TEXT = '\n'.join(SAMPLE_LINES) + '\n'
EXTRA_TEXTS = [('SAMPLE_TEXT', SAMPLE_TEXT)]

README_TEXT = '''Environment configuration (td-tools example)

What it shows
  ConfigLoaderEXT reads a configuration file and picks the section named by
  the MODE environment variable. This example reads a small sample file and
  shows the active mode, a label and a level. It also carries the opt-in VS
  Code setup page. Your own Note setting survives every reload.

Requirements
  td-tools must be importable in this project (TouchDesigner Python
  environment), in a release that includes the ConfigLoaderEXT VS Code
  controls. PyYAML is needed to read the file (td-tools[config]). No other
  tools, no external DAT files.

Try it
  1. Open the "controller" COMP and its Environment page. Config Status says
     the sample file is missing.
  2. Pulse Write Sample. This creates environment-example.yaml next to your
     project file, or at the path in Sample File. It never overwrites a file
     that exists. The file loads: Active Mode default, Label Default
     environment, Level 0.25.
  3. Type something into Note. Set MODE=dev in the environment before you
     start TouchDesigner, or in the Textport run
         import os; os.environ['MODE'] = 'dev'
     and pulse Reload Config. Active Mode dev, Label Dev environment, Level
     0.75. Note is unchanged. Re-init Extensions keeps Note too.
  4. Open the VS Code page. VS Code Setup is off and nothing is written.
     Pulse Preview VS Code Setup on the Environment page to see what the setup
     would do: the status starts with Preview and no file is written.
  5. Optional: turn VS Code Setup on. That writes a .code-workspace file,
     typings/ and extension stubs for this example only. Turning it off stops
     refreshing and leaves the files where they are.

Your files
  The example never reads or writes your project's config.yaml. The sample
  file only has an "example" section. If you add vars, td or ops sections to
  it, Reload Config applies them to the project, as ConfigLoaderEXT does for
  config.yaml.

Reset
  Remove MODE from the environment, pulse Reload Config and set Note back to
  "keep me".

Cleanup
  Delete this wrapper COMP. Delete environment-example.yaml if you wrote it.
  Files that VS Code Setup wrote, if you turned it on, are not removed.

If nothing happens
  Open the Textport. An ImportError for td_tools or a missing
  Vscodesetup parameter means the installed td-tools has no ConfigLoaderEXT
  VS Code controls. Pulse Re-Init Extensions on the controller if the
  extension did not start.
'''

EXTENSION_TEMPLATE = '''"""Environment configuration: ConfigLoaderEXT reads a sample file and shows the active mode."""
from pathlib import Path

from td_tools import ParTemplate
from td_tools.config import ConfigLoaderEXT

SAMPLE_NAME = 'environment-example.yaml'
SAMPLE_LINES = @@SAMPLE_LINES@@
SAMPLE_TEXT = chr(10).join(SAMPLE_LINES) + chr(10)


class EnvironmentConfigExt(ConfigLoaderEXT):
    # This class builds parameters and BaseEXT's callback package, so none of
    # that may run while the extension is constructed. Setup lives in postInit.
    network_generating = True

    def __init__(self, ownerComp):
        # Inert on purpose. TouchDesigner can run this while a file loads.
        self.ownerComp = ownerComp
        self._started = False

    def onInitTD(self):
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self):
        pass

    def postInit(self):
        """First call: create parameters and start ConfigLoaderEXT. Later calls: reload."""
        if self._started:
            # ConfigLoaderEXT schedules this step itself: BaseEXT init, then Reload.
            ConfigLoaderEXT.postInit(self)
            return
        self._started = True
        self._ensureParameters()
        ConfigLoaderEXT.__init__(self, self.ownerComp, self._samplePath(), vscode_controls=True)

    def _ensureParameters(self):
        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == 'Environment'), None)
        if page is None:
            page = owner.appendCustomPage('Environment')
        ParTemplate(
            'Reloadconfig', par_type='Pulse', label='Reload Config',
            help='Read the sample file again and show the section for the MODE environment variable.',
        ).ensurePar(page)
        ParTemplate(
            'Writesample', par_type='Pulse', label='Write Sample',
            help='Create the sample file if it does not exist. Never overwrites an existing file.',
        ).ensurePar(page)
        ParTemplate(
            'Previewvscode', par_type='Pulse', label='Preview VS Code Setup',
            help='Show what VS Code Setup would change, without writing anything. The result is in Vscodestatus.',
        ).ensurePar(page)
        sample = ParTemplate(
            'Samplefile', par_type='File', label='Sample File', default='',
            help='Path of the sample file. Empty means environment-example.yaml next to the project file. '
                 'The example never reads or writes the project config.yaml.',
        ).ensurePar(page)
        sample.startSection = True
        note = ParTemplate(
            'Note', par_type='Str', label='Note', default='keep me',
            help='A setting of your own. Reload, a mode switch and a re-init never change it.',
        ).ensurePar(page)
        note.startSection = True
        ParTemplate(
            'Activemode', par_type='Str', label='Active Mode', default='', readOnly=True,
            help='Read-only. The mode picked from the MODE environment variable; default when it is unset.',
        ).ensurePar(page)
        ParTemplate(
            'Label', par_type='Str', label='Label', default='', readOnly=True,
            help='Read-only. The example.label setting of the active mode.',
        ).ensurePar(page)
        ParTemplate(
            'Level', par_type='Float', label='Level', default=0.0, readOnly=True,
            help='Read-only. The example.level setting of the active mode.',
        ).ensurePar(page)
        ParTemplate(
            'Configstatus', par_type='Str', label='Config Status', default='', readOnly=True,
            help='Read-only. Whether the sample file was found and loaded.',
        ).ensurePar(page)

    # --- callbacks -------------------------------------------------------------------

    def onParReloadconfig(self):
        self.Reload()

    def onParWritesample(self):
        self.WriteSample()

    def onParPreviewvscode(self):
        self.SetupVSCode(dry_run=True)

    # --- behavior --------------------------------------------------------------------

    def Reload(self):
        """Read the sample file, then show it. VS Code setup refreshes only when it is on."""
        self._config_path = self._samplePath()
        ConfigLoaderEXT.Reload(self)
        self._showConfig()

    def WriteSample(self):
        """Create the sample file if it is missing. Returns True when it wrote one."""
        path = self._samplePath()
        try:
            with open(path, 'x', encoding='utf-8') as handle:
                handle.write(SAMPLE_TEXT)
        except FileExistsError:
            self._show('Configstatus', 'Left %s as it is: it already exists.' % path.name)
            return False
        except OSError as error:
            self._show('Configstatus', 'Could not write %s: %s.' % (path.name, error.strerror))
            return False
        self.Reload()
        self._show('Configstatus', 'Wrote and loaded %s.' % path.name)
        return True

    def _samplePath(self):
        custom = str(self.ownerComp.par.Samplefile.eval()).strip()
        return Path(custom) if custom else Path(project.folder) / SAMPLE_NAME

    def _showConfig(self):
        path = Path(self._config_path)
        if not path.is_file():
            mode, label, level = 'default', '', 0.0
            status = 'No sample file named %s. Pulse Write Sample.' % path.name
        else:
            config = self.Config
            example = config.get('example') or {}
            mode = str(config.get('_mode', ''))
            if not mode or '$' + '{' in mode:
                mode = 'default'
            label = str(example.get('label', ''))
            level = float(example.get('level', 0.0))
            status = 'Loaded %s.' % path.name if config else 'Could not read %s (is PyYAML installed?).' % path.name
        self._show('Activemode', mode)
        self._show('Label', label)
        self._show('Level', level)
        self._show('Configstatus', status)
        table = self.ownerComp.op('settings')
        if table is not None:
            table.clear()
            table.appendRow(['key', 'value'])
            table.appendRow(['mode', mode])
            table.appendRow(['label', label])
            table.appendRow(['level', level])

    def _show(self, name, value):
        getattr(self.ownerComp.par, name).val = value

    def Snapshot(self):
        """Return the shown settings as a plain dict."""
        par = self.ownerComp.par
        return {
            'mode': str(par.Activemode.eval()),
            'label': str(par.Label.eval()),
            'level': float(par.Level.eval()),
            'note': str(par.Note.eval()),
            'vscode_setup': int(par.Vscodesetup.eval()),
        }
'''
EXTENSION_SOURCE = EXTENSION_TEMPLATE.replace('@@SAMPLE_LINES@@', repr(SAMPLE_LINES))

# Operators inside the controller: (type, name, x, y, {parameter: value}).
NETWORK = [
    ('tableDAT', 'settings', 0, 0, {}),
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

    Returns the extension. ConfigLoaderEXT finishes its own setup a frame later.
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

    Refuses to overwrite. Unset MODE, pulse Reload Config and keep VS Code Setup
    off first, so the saved file holds default settings. A VS Code Setup report
    names the project folder, so the stored copy of it is removed before saving.
    """
    import os
    path = str(path)
    wrapper.op(SPEC['owner']).unstore('vscode_setup')
    if not path.lower().endswith('.tox'):
        raise ValueError('path must end in .tox')
    if os.path.exists(path):
        raise FileExistsError(path)
    wrapper.save(path)
    size = os.path.getsize(path)
    if size <= 0:
        raise RuntimeError('saved file is empty: ' + path)
    return path, size
