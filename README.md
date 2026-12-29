# td-tools

Python helpers for TouchDesigner extensions. Use `BaseEXT` for custom parameter
properties and callbacks, `ParTemplate` for parameter schemas, and the other
modules for sequences, configuration, presets, and development tools.

[Wiki](https://github.com/davispolito/td-tools-public/wiki) ·
[Local documentation](wiki/Home.md) · [API index](wiki/API-Coverage.md)

## Requirements

- Python 3.11 or later.
- TouchDesigner for native operator, parameter, and callback behavior.
- PyYAML for YAML configuration (`config` extra).
- VS Code with Python and Pylance for editor completion.

The core package uses the standard library and can be imported outside
TouchDesigner. Its offline mock supports testing; it does not run TouchDesigner.

## Install

For the latest tagged release, add this line to your project's declared
requirements and let `tdPyEnvManager` sync its environment:

```text
td-tools @ git+https://github.com/davispolito/td-tools-public.git@v0.8.2
```

For YAML config support:

```text
td-tools[config] @ git+https://github.com/davispolito/td-tools-public.git@v0.8.2
```

For upgrades from CustomParHelper, see the [migration guide](docs/custom-par-helper-contract.md).

## A small extension

Add this class as a TouchDesigner extension on a COMP that has a custom Float
parameter named `Speed`:

```python
from td_tools import BaseEXT

class SpeedExt(BaseEXT):
    def __init__(self, ownerComp):
        super().__init__(ownerComp, par_callback_on=True)

    def onParSpeed(self, value):
        debug('Speed changed to', value)
```

`self.evalSpeed` reads the value; `self.parSpeed` returns the TD parameter.
The generated callback DATs call `onParSpeed` when the value changes.
For parameter creation, groups, pulses, lifecycle, and teardown, start with
[BaseEXT](wiki/API-BaseEXT.md) and [Parameters](wiki/API-Parameters.md).

## VS Code completion

Completion has three parts: TouchDesigner's TDI library, installed td-tools
annotations, and generated stubs for your extension's custom parameter
properties. In TouchDesigner's Textport, `app.pythonExecutable` gives the
interpreter path to select in VS Code.

With this checkout installed, preview a workspace setup:

```sh
python -m td_tools.devtools /path/to/project --python /path/from/app.pythonExecutable --dry-run
```

Remove `--dry-run` to write the workspace. Add `--extra-path` for the side
environment's `site-packages` when needed. On an extension, `EnableStubs()` or
`enable_stubs=True` generates its property types. See the
[VS Code setup guide](wiki/VS-Code-Setup.md) for exact steps, refresh behavior,
workspace merge limits, and platform verification.

## Reference and examples

- [Full API reference](wiki/API-Coverage.md): functions, methods, properties,
  decorators, hooks, return values, and side effects.
- [Extension lifecycle](wiki/Guide-Extension-Lifecycle.md): initialization,
  reinitialization, and safe structural edits.
- [Examples](wiki/Examples.md): downloadable components, builders and offline examples.
- [CustomParHelper migration](docs/custom-par-helper-contract.md): breaking change
  and the native BaseEXT replacement.

## Development

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests
```

## Attribution and license

Original code is [MIT licensed](LICENSE). Third-party work retains its notices;
see [third-party notices](docs/third-party-notices.md).

`ParTemplate`, callback patterns, and `NoNodeMixin` are informed by
[FunctionStore tools](https://github.com/function-store/FNSTools). The typing
workflow credits Stubser by AlphaMoonbase.berlin and FunctionStore's QuickExt.
The config concept is based on
[Volvox Labs' TouchDesigner video](https://www.youtube.com/watch?v=k_1iM8GEbvk).
