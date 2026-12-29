---
name: td-tools-config
description: Add environment-aware project configuration to a TouchDesigner project with td-tools ConfigLoaderEXT. Reads one config.yaml with a default section and one section per mode (dev, release), picks the mode from an environment variable, applies it, keeps per-mode state in config.state.yaml, and offers an opt-in, default-off VS Code setup. Use when asked for dev versus release settings, a project config file, a mode switch, per-mode remembered values, or editor setup for a project.
---

# td-tools: environment configuration

Use this skill to give a project one hand-written `config.yaml` whose values change with a mode such as `dev` or `release`, loaded by a `ConfigLoaderEXT` component. td-tools also keeps small per-mode state values in a second file that it writes itself. The result is `EnvironmentConfig`: a Base COMP that loads the file, shows the active mode and values in a table, and remembers one value per mode.

## When to use

- The user wants dev/release (or venue/rehearsal) settings, values from environment variables, or a project-wide settings file.
- The user wants a value remembered per mode (for example the last show), or asks how preset identity is stored.
- The user asks for VS Code setup for the project (see rule 10).
- Not for per-COMP presets themselves (`td-tools-presets`).

## Requirements

- td-tools v0.8.2 importable in TouchDesigner. Check: `import td_tools; print(td_tools.__file__)`. `importlib.metadata.version('td-tools')` gives the version of an installed package. If it fails, stop and send the user to the [Installation page](https://github.com/davispolito/td-tools-public/wiki/Installation). td-tools is not on PyPI. **Never run `pip`, `uv` or any environment manager yourself.**
- Python 3.11 or newer. Written for TouchDesigner 2025.33550 on macOS. Windows and other builds are not covered.
- PyYAML, from the `config` extra (`td-tools[config]`). Check `import yaml` in the Textport. If it is missing, tell the user to add the extra through their environment manager. Do not install it.
- A **saved** project: `config.yaml` lives in the project folder beside the `.toe`.
- A way to run Python in the user's TouchDesigner (a tool you were given, or the user pasting into the Textport).

## The two files

| File | Written by | Content |
|---|---|---|
| `config.yaml` | you or the user; td-tools never writes it | `vars: {mode: ${MODE}}`, a `default:` section, one section per mode |
| `config.state.yaml` | td-tools only; never edit by hand | per mode: `project:` values and `ops: <path>: preset:` identities |

```yaml
vars:
  mode: ${MODE}          # selects the section; usually an environment variable

default:                 # always used
  vars:
    RESX: 1280
    SHOWNAME: Walkthrough

dev:                     # merged over default when the mode is dev
  vars:
    RESX: 1920

release:
  vars:
    RESX: 3840
```

Nested mappings merge key by key with the mode section winning. Lists and scalars are replaced. `${NAME}` is replaced from the environment; an unknown name stays as the literal text.

## Rules

Below, `ext` is short for the extension instance: `ext = comp.ext.EnvironmentConfigExt`. `comp.ext.Config` does not exist.

1. **Never overwrite an existing `config.yaml` or `config.state.yaml`.** Create `config.yaml` only when absent. If one exists, show it to the user and ask before changing it.
2. **Top-level `vars:` only selects the mode.** Put values to apply in `default.vars` or `<mode>.vars`. They are stored on the root operator with `store()` and appear in `ext.Config['vars']`.
3. **Three readers, three answers when `MODE` is unset.** `ext.Mode` is the raw value (`'${MODE}'` or `''`). `ext.CurrentMode()` and the state file use `'default'`. The merged values are the same (`default` only). Use `CurrentMode()` for the real mode name.
4. **Reload is manual and synchronous.** `ext.Reload()` loads and applies. There is no Reload pulse parameter; wire a Parameter Execute DAT yourself if the user wants a button.
5. **A missing PyYAML or missing file fails quietly.** `Reload()` logs a debug message and leaves `ext.Config` as `{}`. Check that `Config` is non-empty, not only that nothing raised.
6. **Wait for the constructor's reloads.** After a start, `postInit` runs about one and five frames later. Read results after at least six frames.
7. **`apply_config` writes with `.val`**, which switches a parameter to constant mode and removes its expression, and each `store()` can trigger recooks. Prefer `vars` plus reading `ext.Config` or `project_config()`. Never write absolute operator paths in `config.yaml`. If you need `ops:`, pass your own `op_fn` to `apply_config`.
8. **Per-mode state.** `ext.SetProjectState(key, value)` and `ext.GetProjectState(key, default)` read and write the active mode's section of `config.state.yaml`. Switching modes switches sections; nothing is lost. `SetOpState` / `GetOpState` do the same per operator.
9. **Cleanup is explicit.** `apply_config` stores the `vars` values on the project root, `op('/')`, not on the network you are in. When undoing the example, remove exactly those keys: `op('/').unstore('RESX', 'SHOWNAME')`.
10. **Editor setup is opt-in and off by default.** `ConfigLoaderEXT` carries the controls `Vscodesetup` (toggle, default off), `Vscoderefresh` (pulse) and `Vscodestatus` (read-only), and the method `SetupVSCode(dry_run=True)`. Do not turn `Vscodesetup` on, and do not change workspace files or global editor settings, unless the user asks. To show what it would do, call `SetupVSCode(dry_run=True)` and read `Vscodestatus`. A dry run writes nothing. Manual setup is described on the [VS Code Setup page](https://github.com/davispolito/td-tools-public/wiki/VS-Code-Setup).
11. **Reference operators relatively.** Do not overwrite existing operators, and do not save or restart the user's project.

## Workflow

1. Confirm the project is saved and PyYAML imports. If `config.yaml` is absent, write it (above). If present, stop and ask.
2. Wire the extension: Base COMP `EnvironmentConfig`, a Text DAT named after the class, `ext0object` as `op('./Class').module.Class(me)`, `ext0name`, `ext0promote`, `initextonstart` on. Stop if the name is taken. (The `wire_extension` helper is in the `td-tools-parameters` skill.) Create a Table DAT `state` inside it.
3. `comp.par.reinitextensions.pulse()`. Wait six or more frames and check `Config` is non-empty.
4. Switch modes by setting `MODE` and calling `Reload()`; read `Mode`, `CurrentMode()` and the values.
5. Store a per-mode value in one mode and show it is absent in another and back after returning.
6. If asked about the editor, show `SetupVSCode(dry_run=True)` only.
7. Report what was seen live, and clean up.

### The extension

<!-- extension: EnvironmentConfigExt -->
```python
"""Environment configuration: config.yaml per mode, with a table showing the result."""
from td_tools import ConfigLoaderEXT


class EnvironmentConfigExt(ConfigLoaderEXT):
    def Reload(self):
        """Load config.yaml for the active mode, apply it, and refresh the state table."""
        super().Reload()
        self.RefreshStateTable()

    def RefreshStateTable(self):
        """Write the active mode, the loaded values and the remembered show to the state table."""
        state = self.ownerComp.op('state')
        if state is None:
            return
        values = self.Config.get('vars', {})
        state.clear()
        state.appendRow(['key', 'value'])
        state.appendRow(['mode', self.CurrentMode()])
        state.appendRow(['raw_mode', self.Mode])
        state.appendRow(['resx', values.get('RESX', '')])
        state.appendRow(['showname', values.get('SHOWNAME', '')])
        state.appendRow(['lastshow', self.GetProjectState('lastshow', '')])

    def Snapshot(self):
        """Return the mode, the loaded vars and the remembered show as a plain dict."""
        return {
            'mode': self.CurrentMode(),
            'raw_mode': self.Mode,
            'vars': dict(self.Config.get('vars', {})),
            'lastshow': self.GetProjectState('lastshow', None),
        }
```

`ConfigLoaderEXT` already schedules its own `postInit`, which calls `Reload()`, so the subclass only adds the table and `Snapshot`. Its `__init__` is not overridden.

## What needs live TouchDesigner

That `project.folder` is the real project folder, `store()` on the root, the constructor's deferred reloads, environment handling inside the TouchDesigner process, and anything about editor setup. Without a way to run TouchDesigner Python, hand over commands and label every TouchDesigner result as unchecked.

## Public API used

`ConfigLoaderEXT` (`Reload`, `Config`, `Mode`, `CurrentMode`, `SetProjectState`, `GetProjectState`, `SetupVSCode`; also `GetOpState`, `SetOpState`, `StatePath`; controls `Vscodesetup`, `Vscoderefresh`, `Vscodestatus`), `td_tools.config.project_config`. Reference pages: [API-Config](https://github.com/davispolito/td-tools-public/wiki/API-Config), [API-Config-State](https://github.com/davispolito/td-tools-public/wiki/API-Config-State), [API-Devtools](https://github.com/davispolito/td-tools-public/wiki/API-Devtools).
