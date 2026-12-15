# CustomParHelper: Removed (Migration and History)

## Status

`td_tools.custom_par_helper` and the `CustomParHelper` export were **removed**
from the public package. This is a breaking change. There is no compatibility facade and no
fallback import.

After the removal:

- `import td_tools.custom_par_helper` raises `ModuleNotFoundError`.
- `from td_tools import CustomParHelper` raises `ImportError`.
- `td_tools.__all__` does not list `CustomParHelper`.
- Call tracing has no `CustomParHelper` registrations.

`tests/test_custom_par_helper_removed.py` guards these points.

Use native `BaseEXT` (`td_tools.base`) instead. The rest of this page explains
how to migrate and records the old contract for reference.

## Migrating to BaseEXT

`CustomParHelper` was a static helper. `BaseEXT` is a base class. Subclass it and
call its constructor instead of `CustomParHelper.Init(...)`.

Before (removed):

```python
from td_tools.custom_par_helper import CustomParHelper

class MyExt:
    def __init__(self, ownerComp):
        self.ownerComp = ownerComp
        CustomParHelper.Init(self, ownerComp, enable_callbacks=True)
```

After:

```python
from td_tools.base import BaseEXT

class MyExt(BaseEXT):
    def __init__(self, ownerComp):
        self.ownerComp = ownerComp
        super().__init__(ownerComp, par_callback_on=True, callback_dat_mode='package')
```

### Option mapping

| `CustomParHelper.Init(...)` | `BaseEXT.__init__(...)` |
|---|---|
| `extension_self` | not needed; the subclass instance is `self` |
| `ownerComp` | first positional argument (`myop`) |
| `enable_callbacks` | `par_callback_on` |
| `enable_properties`, `enable_parGroups`, `enable_seq`, `expose_public` | same names |
| `par_properties`, `par_callbacks` | same names |
| `except_properties`, `except_sequences`, `except_callbacks`, `except_pages` | same names |
| `general_callback_enable` | same name |
| `enable_stubs` | same name; `EnableStubs()`, `DisableStubs()`, `UpdateStubs()` are instance methods |

`BaseEXT` adds options that had no CustomParHelper equivalent:
`callback_dat_mode` (`"sibling"` default, or `"package"`), `defer_ready`, and
`direct_extension_callbacks`. See [BaseEXT callback routing](../wiki/API-BaseEXT.md).

### What stays the same

- Property names: `evalX`, `parX`, `evalGroupX`, `parGroupX`, or the capitalized
  forms with `expose_public=True`.
- Callback method names: `onParX`, `onParGroupX`, `onSeqNameN`,
  `onSeqNameNParameter`, `onValueChange`, `onPulse` (capitalized with
  `expose_public=True`).
- Arity-aware dispatch: handlers may declare fewer arguments.
- Specific handlers win over the general `onValueChange`/`onPulse`.
- The default excluded pages: `Version Ctrl`, `About`, `Info`.

### What changes

- **State is per owner COMP.** BaseEXT stores the instance with
  `ownerComp.store("td_tools_base_ext", self)`. CustomParHelper kept one
  class-level `EXT_SELF`/`EXT_OWNERCOMP`, so the latest `Init` call replaced
  every earlier one in the same TD session.
- **Generated DAT names and location.** CustomParHelper created
  `tdtools_extParExec`, `tdtools_extParGroupExec` and `tdtools_extSeqParExec`
  directly inside the owner COMP. BaseEXT creates `extParExec`,
  `extParGroupExec` and `extSeqParExec` inside a generated helper:
  `{owner}_tdtools_callbacks` next to the owner (sibling mode) or
  `tdtools_callbacks` inside the owner (package mode).
- **Bridge methods.** CustomParHelper's static `OnValueChange(comp, par, prev)`,
  `OnPulse(comp, par)`, `OnValuesChanged(changes)` and
  `OnSeqValuesChanged(changes)` are replaced by instance methods:
  `HandleParValueChange`, `HandleParPulse`, `HandleParValuesChanged`,
  `HandleParGroupValuesChanged` and `HandleSeqValuesChanged`.
- **Export tags.** BaseEXT tags its generated helper COMPs `tdxn_exclude` and
  its generated script DATs `tdxn_exclude:dat_content` (task 0044).
  CustomParHelper's DATs were untagged.

### Old generated DATs in existing projects

A project saved while CustomParHelper was in use still contains the three
`tdtools_ext*Exec` DATs inside each owner COMP. Their scripts import the removed
module, so they raise `ModuleNotFoundError` when they fire. BaseEXT does not
remove or disable these DATs. Migrate each owner:

1. Set the old DATs inactive (or delete them) before or during the first
   BaseEXT init, so they are not a second callback source.
2. Initialize BaseEXT with `par_callback_on=True`.
3. Re-run the owner's smoke test and save.

## Historical contract (removed)

This section records what CustomParHelper did. It is not current behavior.

- `CustomParHelper.Init(...)` accepted the option surface in the mapping table
  above. It stored the extension and owner COMP on class-level state, installed
  properties, and enabled or disabled generated callback DATs.
- Properties and callbacks used the names listed under "What stays the same".
- With `enable_callbacks=True`, it created `tdtools_extParExec`,
  `tdtools_extParGroupExec` and `tdtools_extSeqParExec` inside the owner COMP at
  `(0, -200)`, `(200, -200)` and `(400, -200)`, and configured `active`,
  `op`/`ops`, `valuechange`, `pulse` and `valueschanged`.
- The generated scripts imported `td_tools.custom_par_helper` inside each
  callback and called the static `OnValueChange`, `OnPulse`, `OnValuesChanged`
  and `OnSeqValuesChanged` methods.
- `enable_stubs=True` ran plain stubification through `td_tools.stubs`, without
  BaseEXT's generated-property injection.
- It began as the FunctionStore compatibility spec for the first phase of
  td-tools. BaseEXT replaced it as the primary API before its removal.
