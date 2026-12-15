"""Offline td-tools examples (task 0058). TouchDesigner is not required.

Each example builds a small network with ``td_tools.td_mock``, calls the public
API, and checks the result. All files go to one temporary folder that is
deleted at the end. Nothing in the repository is written.

Run from the repository root:

    PYTHONDONTWRITEBYTECODE=1 python3 examples/offline.py

Or import it and call ``run()``; it returns a dict and never raises.

Expected output (checked with Python 3.14 and PyYAML 6.0.3):

    [td_tools.clone_guard] structural sequence work refused: ...   (expected)
    PASS config_state
    ... one PASS line per example ...
    trace: [td_tools.call] BaseEXT.HandleParValueChange(par=Par('Speed'), prev=0.5)
    passed: True (9/9 examples, 0 skipped)

Exit code 0 means every example that ran passed. The config_state example
needs PyYAML (``pip install "td-tools[config]"``). Without it, it prints
``SKIP config_state: PyYAML not installed`` and the summary reads
``passed: True (8/8 examples, 1 skipped)``. The preset example then skips its
state-file check, because preset identity falls back to OP storage.

Scope: td_mock models only what td-tools needs. It does not cook, evaluate
expressions, or run deferred ``run()`` calls. These examples prove the Python
logic, not TouchDesigner runtime behavior. See verify_0058_public_api.py for
the live replay.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
MODE_VAR = "TDTOOLS_EXAMPLE_MODE"


def _import_td_tools():
    """Import td_tools from this checkout's src/ and prove it resolved there."""
    for name in [m for m in sys.modules if m == "td_tools" or m.startswith("td_tools.")]:
        del sys.modules[name]
    sys.path.insert(0, str(SRC))
    try:
        import td_tools
    finally:
        sys.path.remove(str(SRC))
    resolved = Path(td_tools.__file__).resolve()
    if not resolved.is_relative_to(SRC.resolve()):
        raise RuntimeError(f"td_tools resolved outside {SRC}: {resolved}")
    try:
        import td  # noqa: F401
    except ImportError:
        return td_tools
    raise RuntimeError("a 'td' module is importable; run this outside TouchDesigner")


class Checks(dict):
    """Named boolean checks; an example passes when every check is True."""

    def __call__(self, name, condition):
        self[name] = bool(condition)
        return bool(condition)


# --- 1. config.yaml and config.state.yaml -------------------------------------------

def example_config_state(tdt, mock, tmp, check):
    from td_tools import config
    (tmp / "config.yaml").write_text(
        "vars:\n  mode: ${%s}\n"
        "default:\n  presets: {library: presets/default.json}\n"
        "  ops:\n    /project1/player: {par: {Speed: 1.0}}\n"
        "dev:\n  ops:\n    /project1/player: {par: {Speed: 2.5}}\n" % MODE_VAR,
        encoding="utf-8")
    os.environ[MODE_VAR] = "dev"
    merged = config.load_yaml_config(tmp / "config.yaml")
    check("dev section overrides default", merged["ops"]["/project1/player"]["par"]["Speed"] == 2.5)
    check("default section is kept", merged["presets"]["library"] == "presets/default.json")
    check("current_mode reads the env var", config.current_mode() == "dev")
    check("project_config matches load_yaml_config",
          config.project_config()["ops"] == merged["ops"])

    # apply_config writes parameter values through any op() function.
    root = mock.COMP("project1")
    player = root.create("baseCOMP", "player")
    tdt.ParTemplate("Speed", default=1.0, help="Playback speed.").createPar(
        player.appendCustomPage("Settings"))
    config.apply_config(merged, op_fn={"/": root, "/project1/player": player}.get,
                        project=type("P", (), {})(), ui=type("U", (), {})())
    check("apply_config set Speed", player.par.Speed.eval() == 2.5)

    # The state file is beside config.yaml, one section per mode.
    check("state file is beside config.yaml", config.state_path() == tmp / "config.state.yaml")
    wrote = config.set_op_state(player, "last_preset", {"id": "abc", "revision": 1})
    again = config.set_op_state(player, "last_preset", {"id": "abc", "revision": 1})
    check("first write changes the file, same write does not", wrote is True and again is False)
    check("read back in dev", config.get_op_state(player, "last_preset") == {"id": "abc", "revision": 1})
    config.set_project_state("volume", 0.8)
    os.environ.pop(MODE_VAR)
    check("unset env var means mode 'default'", config.current_mode() == "default")
    check("default mode has its own section",
          config.get_op_state(player, "last_preset", "none") == "none"
          and config.get_project_state("volume", mode="dev") == 0.8)
    return {"state_file": (tmp / "config.state.yaml").read_text(encoding="utf-8")}


# --- 2. ParTemplate create vs ensure ---------------------------------------------------

def example_partemplate(tdt, mock, tmp, check):
    comp = mock.COMP("player")
    page = comp.appendCustomPage("Settings")
    speed = tdt.ParTemplate("Speed", par_type="Float", label="Speed", default=1.0,
                            min=0.0, max=10.0, clampMin=True, normMin=0.0, normMax=5.0,
                            help="Playback speed. 1.0 is normal speed.")
    created = speed.createPar(page)
    check("createPar returns the new Par", created is comp.par.Speed and created.default == 1.0)
    check("createPar returns None when it exists", speed.createPar(page) is None)

    comp.par.Speed.val = 3.0
    refreshed = tdt.ParTemplate("Speed", par_type="Float", label="Rate", default=1.0,
                                help="Playback rate multiplier.").ensurePar(page)
    check("ensurePar returns the live Par", refreshed is comp.par.Speed)
    check("ensurePar refreshes label and help", refreshed.label == "Rate"
          and refreshed.help == "Playback rate multiplier.")
    check("ensurePar keeps the value", refreshed.eval() == 3.0)

    tint = tdt.ParTemplate("Tint", par_type="RGB", default=(1.0, 0.5, 0.0),
                           help="Tint color.").ensurePar(page)
    check("ensurePar returns a ParGroup for RGB",
          len(tint) == 3 and [p.eval() for p in tint] == [1.0, 0.5, 0.0])
    try:
        tdt.ParTemplate("Speed", par_type="Int", help="Wrong style.").ensurePar(page)
        refused = False
    except ValueError:
        refused = True
    check("an unsafe style change raises before writing", refused and comp.par.Speed.eval() == 3.0)
    return {"pars": [p.name for p in comp.customPars]}


# --- 3. BaseEXT properties and callback dispatch ----------------------------------------

def example_baseext(tdt, mock, tmp, check):
    root = mock.COMP("project1")
    owner = root.create("baseCOMP", "player")
    page = owner.appendCustomPage("Settings")
    tdt.ParTemplate("Speed", default=1.0, help="Playback speed.").createPar(page)
    tdt.ParTemplate("Label", par_type="Str", default="", help="Display text.").createPar(page)
    tdt.ParTemplate("Reset", par_type="Pulse", help="Reset playback.").createPar(page)
    tdt.ParTemplate("Tint", par_type="RGB", default=1.0, help="Tint color.").createPar(page)
    events = []

    class PlayerEXT(tdt.BaseEXT):
        def onParSpeed(self, value):            # named handler: onPar<Name>
            events.append(("speed", value))

        @tdt.on_parameter("Reset")              # decorator: pulse handler
        def reset(self):
            events.append(("reset",))

        @tdt.on_group("Tint")                   # decorator: group handler
        def tint(self, values):
            events.append(("tint", list(values)))

        @tdt.on_value_change                    # fallback for other values
        def other(self, par, value):
            events.append(("other", par.name, value))

    # par_callback_on=False: the mock cannot fire Parameter Execute DATs, so
    # this example calls the Handle* bridge methods those DATs would call.
    ext = PlayerEXT(owner, par_callback_on=False, defer_ready=False)
    check("evalX property reads the value", ext.evalSpeed == 1.0)
    check("parX property returns the Par", ext.parSpeed is owner.par.Speed)
    ext.evalSpeed = 2.0
    check("evalX setter writes the Par", owner.par.Speed.eval() == 2.0)
    check("evalGroupX reads a group", ext.evalGroupTint == [1.0, 1.0, 1.0])
    check("instance is stored on the owner", owner.fetch("td_tools_base_ext") is ext)

    ext.HandleParValueChange(owner.par.Speed, 1.0)
    ext.HandleParPulse(owner.par.Reset)
    owner.par.Label.val = "Intro"
    ext.HandleParValueChange(owner.par.Label, "")
    red = owner.parGroup.Tint[0]
    red.val = 0.25
    ext.HandleParGroupValuesChanged([(red, 1.0)])
    check("each event reached the right handler", events == [
        ("speed", 2.0), ("reset",), ("other", "Label", "Intro"), ("tint", [0.25, 1.0, 1.0])])
    return {"events": events}


# --- 4. Sequences: schema, keyed sync, monitor, clone guard ------------------------------

class NameTable:
    """A minimal headerless one-column table: what MonitorSequence.update() reads."""

    def __init__(self, keys):
        self.keys = list(keys)

    @property
    def numRows(self):
        return len(self.keys)

    def __getitem__(self, cell):
        return mock_cell(self.keys[cell[0]])


def mock_cell(value):
    from td_tools.td_mock import Cell
    return Cell(value)


def example_sequence(tdt, mock, tmp, check):
    from td_tools.clone_guard import CloneGuardError
    comp = mock.COMP("playlist")
    tdt.SeqTemplate("Item", blocks=[
        tdt.ParTemplate("Name", par_type="Str", default="", readOnly=True, help="Item key."),
        tdt.ParTemplate("Gain", default=1.0, help="Item gain."),
    ], help="Playlist items.").createPar(comp.appendCustomPage("Items"))
    seq = comp.seq.Item
    tdt.SyncSequenceFromNames(seq, ["A", "B", "C"])
    for block, gain in zip(seq, (0.1, 0.2, 0.3)):
        block.par.Gain.val = gain
    report = tdt.SyncSequenceFromNames(seq, ["C", "A", "D"])
    check("sync reports added/removed/moved",
          report == {"added": ["D"], "removed": ["B"], "moved": ["C", "A"], "unchanged": []})
    check("values follow their key", [(b.par.Name.eval(), b.par.Gain.eval()) for b in seq]
          == [("C", 0.3), ("A", 0.1), ("D", 1.0)])

    published = []
    monitor = tdt.MonitorSequence(lambda keys, change: published.append(change))
    table = NameTable(["A", "B"])
    monitor.update(table)
    monitor.update(table)  # same keys: nothing published
    table.keys = ["B", "C"]
    monitor.update(table)
    check("first update is a baseline, idle update is silent",
          len(published) == 2 and published[0]["baseline"] is True)
    check("change lists added, removed and moved keys",
          published[1]["added"] == ["C"] and published[1]["removed"] == ["A"]
          and published[1]["moved"] == [{"key": "B", "from": 1, "to": 0}])

    # td_mock does not maintain COMP.clones; arm a clone by hand.
    clone = mock.COMP("playlist_clone")
    clone.par.add("clone", mock.Par("clone", comp))
    clone.par.add("enablecloning", mock.Par("enablecloning", True))
    comp.clones.append(clone)
    reason = tdt.clone_guard_reason(comp)
    try:
        tdt.SyncSequenceFromNames(seq, ["A"])
        refused = False
    except CloneGuardError:
        refused = True
    check("an armed clone blocks structural sequence work",
          reason is not None and refused and len(seq) == 3)
    return {"report": report, "monitor_change": published[1], "clone_reason": reason}


# --- 5. Presets: PresetMixin save/recall, library, adapters, rollback --------------------

def example_presets(tdt, mock, tmp, check):
    from td_tools.presets import TableAdapter
    yaml_ok = _yaml_available()
    root = mock.COMP("project1")
    owner = root.create("baseCOMP", "drum")
    page = owner.appendCustomPage("Settings")
    tdt.ParTemplate("Gain", default=0.5, min=0.0, max=1.0, help="Drum level.").createPar(page)
    tdt.ParTemplate("Label", par_type="Str", default="", help="Drum name.").createPar(page)
    library_file = tmp / "presets" / "drum.json"

    class DrumEXT(tdt.PresetMixin, tdt.BaseEXT):   # PresetMixin must come first
        presetKind = "drum"

        def __init__(self, comp):
            tdt.BaseEXT.__init__(self, comp, par_callback_on=False, defer_ready=False)
            tdt.PresetMixin.__init__(self, comp, library_file=str(library_file))

    ext = DrumEXT(owner)
    owner.par.Gain.val, owner.par.Label.val = 0.25, "soft"
    saved = ext.SavePresetAs("Soft")
    owner.par.Gain.val, owner.par.Label.val = 0.9, "loud"
    recalled = ext.RecallPreset(saved["preset_id"])
    check("save and recall succeed", saved["success"] and recalled["success"]
          and not recalled["pending"])
    check("recall restores values", (owner.par.Gain.eval(), owner.par.Label.eval()) == (0.25, "soft"))
    check("identity is (id, revision 1)", ext.PresetIdentity == (saved["preset_id"], 1))
    if yaml_ok:
        check("identity is in config.state.yaml, not OP storage",
              "drum.json" in (tmp / "config.state.yaml").read_text(encoding="utf-8")
              and owner.fetch(ext.IDENTITY_KEY, None, search=False) is None)

    library = tdt.PresetLibrary(library_file)
    check("library file lists the preset", [e["name"] for e in library.catalog("drum")] == ["Soft"])

    # Adapters on their own: capture, then a journaled transaction and rollback.
    adapter = tdt.ParameterAdapter(["Gain"])
    records = adapter.capture(owner)
    owner.par.Gain.val = 0.7
    txn = adapter.transaction(owner, records)
    txn.preflight()
    txn.begin()
    during = owner.par.Gain.eval()
    txn.rollback()
    check("begin writes the record, rollback restores the prior value",
          during == 0.25 and owner.par.Gain.eval() == 0.7)

    table = owner.create("tableDAT", "steps")
    table.appendRow(["kick", "1"])
    table_records = TableAdapter(["steps"]).capture(owner)
    check("TableAdapter captures rows as JSON",
          json.loads(table_records[0]["constant"]) == [["kick", "1"]])
    return {"save": saved, "recall": recalled, "records": records}


# --- 6. Parameter repair report ------------------------------------------------------------

def example_repair(tdt, mock, tmp, check):
    comp = mock.COMP("scene")
    page = comp.appendCustomPage("Settings")
    tdt.ParTemplate("Speed", default=1.0, help="Speed.").createPar(page)
    tdt.ParTemplate("Size", default=2.0, help="Size.").createPar(page)
    speed = comp.par.Speed
    speed.expr = "op('missing').par.tx"
    speed.mode = mock.ParMode.EXPRESSION

    def failing_eval():  # td_mock does not evaluate expressions; fail like TD would.
        raise AttributeError("'NoneType' object has no attribute 'par'")
    speed.eval = failing_eval

    broken = tdt.inspect_broken_pars(comp)
    check("inspect finds one broken expression",
          [(b.parameter_name, b.reason) for b in broken] == [("Speed", "expression_evaluation_failed")])
    check("inspect does not change the Par", speed.mode is mock.ParMode.EXPRESSION)
    report = tdt.clear_broken_pars(comp)
    check("clear changes only the broken Par",
          [b.parameter_name for b in report.changed] == ["Speed"] and not report.failed)
    check("the broken Par is now constant with no expression",
          speed.mode is mock.ParMode.CONSTANT and speed.expr == "" and speed.val == 1.0)
    check("healthy Pars are reported as skipped",
          any(i.parameter_name == "Size" and i.reason == "inactive_mode" for i in report.skipped))
    return {"changed": [b.__dict__ for b in report.changed]}


# --- 7. Typing stubs and VS Code workspace ---------------------------------------------------

def example_stubs_workspace(tdt, mock, tmp, check):
    from td_tools import devtools, stubs
    project = tmp / "show"
    project.mkdir()
    source = "class PlayerEXT:\n    def Play(self, speed: float) -> None:\n        print(speed)\n"
    stub = stubs.inject_class_attributes(tdt.stubify_source(source), "PlayerEXT",
                                         [("evalSpeed", stubs.eval_type_for_style("Float"))])
    path = tdt.place_typing(stub, "PlayerEXT", project)
    mtime = path.stat().st_mtime_ns
    tdt.place_typing(stub, "PlayerEXT", project)
    builtins = (project / "typings" / "__builtins__.pyi").read_text(encoding="utf-8")
    check("stub keeps signatures, drops bodies, adds evalSpeed",
          "def Play(self, speed: float) -> None:" in path.read_text() and "print" not in path.read_text()
          and "evalSpeed: float" in path.read_text())
    check("__builtins__.pyi extends tdi and imports the stub",
          builtins.splitlines()[0] == "from tdi import *"
          and "from custom_typings.td_tools.PlayerEXT import *" in builtins)
    check("unchanged stub is not rewritten", path.stat().st_mtime_ns == mtime)

    workspace = project / "show.code-workspace"
    workspace.write_text(json.dumps({"folders": [{"path": "."}],
                                     "settings": {"editor.tabSize": 4}}), encoding="utf-8")
    preview = devtools.write_workspace(project, python_path="/opt/td/python3",
                                       extra_paths=[tmp / "site-packages"], dry_run=True)
    check("dry run reports a diff and writes nothing",
          preview.changed and not preview.written and preview.diff
          and json.loads(workspace.read_text())["settings"] == {"editor.tabSize": 4})
    first = devtools.write_workspace(project, python_path="/opt/td/python3",
                                     extra_paths=[tmp / "site-packages"])
    second = devtools.write_workspace(project, python_path="/opt/td/python3",
                                      extra_paths=[tmp / "site-packages"])
    settings = json.loads(workspace.read_text())["settings"]
    check("write merges td-tools keys and keeps user settings",
          first.written and settings["editor.tabSize"] == 4
          and settings["python.analysis.stubPath"] == (project.resolve() / "typings").as_posix()
          and settings["python.defaultInterpreterPath"] == "/opt/td/python3")
    check("second write is a no-op", not second.changed and not second.written)
    return {"workspace_settings": settings, "stub": path.read_text()}


# --- 8. BaseEXT.EnableStubs writes evalX/parX declarations -----------------------------------

STUBBED_SOURCE = """from td_tools import BaseEXT


class StubbedEXT(BaseEXT):
    def Play(self) -> None:
        pass
"""


def example_baseext_stubs(tdt, mock, tmp, check):
    owner = mock.COMP("player")
    tdt.ParTemplate("Speed", default=1.0, help="Speed.").createPar(owner.appendCustomPage("Settings"))
    # BaseEXT finds the source in a DAT named after the class, as in TouchDesigner.
    owner.create("textDAT", "StubbedEXT").text = STUBBED_SOURCE
    namespace = {}
    exec(STUBBED_SOURCE, namespace)
    ext = namespace["StubbedEXT"](owner, par_callback_on=False, defer_ready=False)
    ext.EnableStubs()  # writes under td_mock.project.folder (the temp folder)
    text = (tmp / "typings" / "custom_typings" / "td_tools" / "StubbedEXT.pyi").read_text()
    check("stub declares evalSpeed and parSpeed", "evalSpeed: float" in text and "parSpeed: Par" in text)
    check("stub keeps the extension's own methods", "def Play(self) -> None:" in text)
    return {"stub": text}


# --- 9. Public call tracing ---------------------------------------------------------------------

def example_tracing(tdt, mock, tmp, check):
    from td_tools import call_debug
    owner = mock.COMP("player")
    tdt.ParTemplate("Speed", default=1.0, help="Speed.").createPar(owner.appendCustomPage("Settings"))
    ext = tdt.BaseEXT(owner, par_callback_on=False, defer_ready=False)
    lines = []
    previous_sink = call_debug._debug_sink
    try:
        call_debug._set_debug_sink(lines.append)
        ext.SetCallDebug(True)                       # trace this instance only
        ext.HandleParValueChange(owner.par.Speed, 0.5)
        tdt.ParTemplate("Other", help="Not traced.")  # global tracing is off
    finally:
        ext.SetCallDebug(None)
        call_debug._set_debug_sink(previous_sink)
    check("instance trace recorded the call",
          any(line.startswith("[td_tools.call] BaseEXT.HandleParValueChange(par=Par('Speed')")
              for line in lines))
    check("calls outside the target are not traced", not any("ParTemplate" in line for line in lines))
    check("tracing is off afterwards", not tdt.is_call_debug_enabled(target=ext))
    return {"trace": lines}


EXAMPLES = [
    ("config_state", example_config_state, True),
    ("partemplate", example_partemplate, False),
    ("baseext_dispatch", example_baseext, False),
    ("sequence_monitor_clone_guard", example_sequence, False),
    ("presets_adapters", example_presets, False),
    ("parameter_repair", example_repair, False),
    ("stubs_workspace", example_stubs_workspace, False),
    ("baseext_stubs", example_baseext_stubs, False),
    ("tracing", example_tracing, False),
]


def _yaml_available():
    try:
        import yaml  # noqa: F401
    except ImportError:
        return False
    return True


def run():
    """Run every example; return {'passed': bool, 'examples': {...}}."""
    tdt = _import_td_tools()
    from td_tools import td_mock as mock
    yaml_ok = _yaml_available()
    saved_folder = mock.project.__dict__.get("folder")
    saved_mode = os.environ.get(MODE_VAR)
    results = {}
    for name, func, needs_yaml in EXAMPLES:
        if needs_yaml and not yaml_ok:
            results[name] = {"status": "skipped", "reason": "PyYAML not installed"}
            continue
        tmp = Path(tempfile.mkdtemp(prefix=f"td-tools-0058-{name}-"))
        mock.project.folder = str(tmp)  # config state and BaseEXT stubs resolve here
        checks = Checks()
        try:
            details = func(tdt, mock, tmp, checks)
            status = "passed" if checks and all(checks.values()) else "failed"
            results[name] = {"status": status, "checks": dict(checks), "details": details}
        except Exception:
            results[name] = {"status": "failed", "checks": dict(checks),
                             "error": traceback.format_exc()}
        finally:
            from td_tools import config
            config._clear_caches()
            shutil.rmtree(tmp, ignore_errors=True)
    if saved_folder is None:
        mock.project.__dict__.pop("folder", None)
    else:
        mock.project.folder = saved_folder
    if saved_mode is None:
        os.environ.pop(MODE_VAR, None)
    else:
        os.environ[MODE_VAR] = saved_mode
    failed = [n for n, r in results.items() if r["status"] == "failed"]
    skipped = [n for n, r in results.items() if r["status"] == "skipped"]
    return {"passed": not failed, "failed": failed, "skipped": skipped,
            "yaml_available": yaml_ok, "module": tdt.__file__,
            "python": sys.version.split()[0], "examples": results}


def main():
    result = run()
    for name, item in result["examples"].items():
        if item["status"] == "skipped":
            print(f"SKIP {name}: {item['reason']}")
            continue
        print(f"{'PASS' if item['status'] == 'passed' else 'FAIL'} {name}")
        for check_name, ok in item.get("checks", {}).items():
            if not ok:
                print(f"    failed check: {check_name}")
        if "error" in item:
            print(item["error"])
    trace = result["examples"].get("tracing", {}).get("details", {}).get("trace", [])
    if trace:
        print(f"trace: {trace[0]}")
    ran = len(result["examples"]) - len(result["skipped"])
    print(f"passed: {result['passed']} ({ran - len(result['failed'])}/{ran} examples, "
          f"{len(result['skipped'])} skipped)")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
