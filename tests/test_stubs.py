"""Tests for typing stub generation."""

import tempfile
import unittest
from pathlib import Path

from td_tools import td_mock
from td_tools.base import BaseEXT
from td_tools.stubs import (
    TDI_IMPORT,
    StubError,
    annotate_class_source,
    annotation_attributes,
    ensure_typings,
    extension_source,
    inject_class_attributes,
    place_typing,
    plan_class_annotations,
    project_folder,
    stubify_source,
    write_extension_stub,
)

SAMPLE_SOURCE = '''
class SampleExt:
    """Sample extension docstring."""

    def __init__(self, ownerComp):
        """Init docstring."""
        self.ownerComp = ownerComp
        self.count: int = 0
        local_only = 1

    def Promoted(self, value):
        """Promoted method."""
        return value * 2

    def unpromoted(self, value):
        return value + 1

    def _private(self):
        return None
'''


class TestStubifySource(unittest.TestCase):
    def test_bodies_are_stripped_to_docstring_and_pass(self):
        stub = stubify_source(SAMPLE_SOURCE)
        self.assertIn("Sample extension docstring.", stub)
        self.assertIn("Promoted method.", stub)
        self.assertNotIn("value * 2", stub)
        self.assertIn("pass", stub)

    def test_init_keeps_attribute_assignments_only(self):
        stub = stubify_source(SAMPLE_SOURCE)
        self.assertIn("self.ownerComp = ownerComp", stub)
        self.assertIn("self.count: int = 0", stub)
        self.assertNotIn("local_only", stub)

    def test_private_methods_dropped_by_default(self):
        stub = stubify_source(SAMPLE_SOURCE)
        self.assertNotIn("_private", stub)

    def test_include_private_keeps_private_methods(self):
        stub = stubify_source(SAMPLE_SOURCE, include_private=True)
        self.assertIn("_private", stub)

    def test_unpromoted_kept_by_default_and_dropped_on_request(self):
        self.assertIn("unpromoted", stubify_source(SAMPLE_SOURCE))
        stub = stubify_source(SAMPLE_SOURCE, include_unpromoted=False)
        self.assertNotIn("def unpromoted", stub)
        self.assertIn("def __init__", stub)

    def test_invalid_source_raises_syntax_error(self):
        with self.assertRaises(SyntaxError):
            stubify_source("def broken(:")


class TestInjectClassAttributes(unittest.TestCase):
    def test_attributes_added_inside_class(self):
        stub = stubify_source(SAMPLE_SOURCE)
        injected = inject_class_attributes(
            stub, "SampleExt", [("evalSpeed", "float"), ("parSpeed", "Par")]
        )
        self.assertIn("evalSpeed: float", injected)
        self.assertIn("parSpeed: Par", injected)

    def test_unknown_class_returns_source_unchanged(self):
        stub = stubify_source(SAMPLE_SOURCE)
        self.assertEqual(stub, inject_class_attributes(stub, "Missing", [("a", "int")]))

    def test_empty_attributes_returns_source_unchanged(self):
        stub = stubify_source(SAMPLE_SOURCE)
        self.assertEqual(stub, inject_class_attributes(stub, "SampleExt", []))

    def test_existing_annotations_are_not_duplicated(self):
        stub = inject_class_attributes(
            stubify_source(SAMPLE_SOURCE), "SampleExt", [("evalSpeed", "float")]
        )
        again = inject_class_attributes(stub, "SampleExt", [("evalSpeed", "float")])
        self.assertEqual(again.count("evalSpeed: float"), 1)


class TestPlaceTyping(unittest.TestCase):
    def test_writes_stub_and_builtins(self):
        with tempfile.TemporaryDirectory() as folder:
            stub_path = place_typing("class SampleExt: pass", "SampleExt", folder)
            self.assertTrue(stub_path.exists())
            self.assertEqual(
                stub_path,
                Path(folder) / "typings" / "custom_typings" / "td_tools" / "SampleExt.pyi",
            )
            builtins_text = (Path(folder) / "typings" / "__builtins__.pyi").read_text()
            self.assertTrue(builtins_text.startswith(TDI_IMPORT))
            self.assertIn("from custom_typings.td_tools.SampleExt import *", builtins_text)

    def test_repeat_placement_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            place_typing("class SampleExt: pass", "SampleExt", folder)
            place_typing("class SampleExt: pass", "SampleExt", folder)
            builtins_text = (Path(folder) / "typings" / "__builtins__.pyi").read_text()
            self.assertEqual(
                builtins_text.count("from custom_typings.td_tools.SampleExt import *"), 1
            )
            self.assertEqual(builtins_text.count(TDI_IMPORT), 1)

    def test_existing_foreign_namespace_lines_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            typings = Path(folder) / "typings"
            typings.mkdir()
            quickext_line = "from custom_typings.QuickExt.OtherExt import *"
            (typings / "__builtins__.pyi").write_text(f"{TDI_IMPORT}\n{quickext_line}\n")
            place_typing("class SampleExt: pass", "SampleExt", folder)
            builtins_text = (typings / "__builtins__.pyi").read_text()
            self.assertIn(quickext_line, builtins_text)
            self.assertIn("from custom_typings.td_tools.SampleExt import *", builtins_text)

    def test_unchanged_stub_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as folder:
            stub_path = place_typing("class SampleExt: pass", "SampleExt", folder)
            first_mtime = stub_path.stat().st_mtime_ns
            place_typing("class SampleExt: pass", "SampleExt", folder)
            self.assertEqual(stub_path.stat().st_mtime_ns, first_mtime)


class TestExtensionSource(unittest.TestCase):
    def test_prefers_dat_named_after_class(self):
        comp = td_mock.COMP("owner")
        dat = comp.create("textDAT", "SampleExt")
        dat.text = "class SampleExt: pass"

        sample = type("SampleExt", (), {})()
        self.assertEqual(extension_source(sample, comp), "class SampleExt: pass")

    def test_falls_back_to_module_source(self):
        comp = td_mock.COMP("owner")
        source = extension_source(_StubTestExt(comp), comp)
        self.assertIsNotNone(source)
        self.assertIn("class _StubTestExt", source)


class _StubTestExt(BaseEXT):
    def __init__(self, ownerComp, **kwargs):
        self.ownerComp = ownerComp
        super().__init__(ownerComp, defer_ready=False, **kwargs)

    def Promoted(self):
        """Promoted docstring."""
        return True

    def _secret(self):
        return False


class TestBaseEXTStubs(unittest.TestCase):
    def setUp(self):
        self.comp = td_mock.COMP("stub_owner")
        page = self.comp.appendCustomPage("Settings")
        page.appendPar("Speed", par_type="Float")
        page.appendPar("Count", par_type="Int")
        page.appendPar("Tint", par_type="RGB", size=3)

    def tearDown(self):
        td_mock.project.remove("folder")

    def test_enable_stubs_writes_typings_with_generated_properties(self):
        with tempfile.TemporaryDirectory() as folder:
            td_mock.project.add("folder", folder)
            _StubTestExt(self.comp, enable_stubs=True)

            stub_path = (
                Path(folder) / "typings" / "custom_typings" / "td_tools" / "_StubTestExt.pyi"
            )
            self.assertTrue(stub_path.exists())
            stub_text = stub_path.read_text()
            self.assertIn("evalSpeed: float", stub_text)
            self.assertIn("parSpeed: Par", stub_text)
            self.assertIn("evalCount: int", stub_text)
            self.assertIn("evalGroupTint: list[Any]", stub_text)
            self.assertIn("parGroupTint: ParGroup", stub_text)
            self.assertIn("Promoted docstring.", stub_text)
            self.assertNotIn("def _secret", stub_text)

            builtins_text = (Path(folder) / "typings" / "__builtins__.pyi").read_text()
            self.assertTrue(builtins_text.startswith(TDI_IMPORT))
            self.assertIn("from custom_typings.td_tools._StubTestExt import *", builtins_text)

    def test_generated_stub_preserves_future_import_order(self):
        dat = self.comp.create("textDAT", "_StubTestExt")
        dat.text = '\n'.join([
            '"""An extension module."""',
            'from __future__ import annotations',
            'class _StubTestExt:',
            '    def __init__(self, ownerComp): pass',
        ])
        with tempfile.TemporaryDirectory() as folder:
            td_mock.project.add("folder", folder)
            _StubTestExt(self.comp, enable_stubs=True)
            path = Path(folder) / "typings/custom_typings/td_tools/_StubTestExt.pyi"
            text = path.read_text()
            compile(text, str(path), "exec")
            self.assertLess(text.index("from __future__"), text.index("from tdi import"))
            self.assertIn("evalSpeed: float", text)

    def test_stubs_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            td_mock.project.add("folder", folder)
            _StubTestExt(self.comp)
            self.assertFalse((Path(folder) / "typings").exists())

    def test_no_project_folder_is_a_no_op(self):
        self.assertIsNone(project_folder())
        _StubTestExt(self.comp, enable_stubs=True)


class TestEnsureTypings(unittest.TestCase):
    def test_creates_builtins_that_extends_tdi(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(ensure_typings(folder))
            text = (Path(folder) / "typings" / "__builtins__.pyi").read_text()
            self.assertEqual(text, f"{TDI_IMPORT}\n")

    def test_repeat_and_dry_run_do_not_write(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(ensure_typings(folder, dry_run=True))
            self.assertFalse((Path(folder) / "typings").exists())
            ensure_typings(folder)
            path = Path(folder) / "typings" / "__builtins__.pyi"
            before = path.stat().st_mtime_ns
            self.assertFalse(ensure_typings(folder))
            self.assertEqual(path.stat().st_mtime_ns, before)

    def test_existing_content_is_kept_and_tdi_goes_first(self):
        with tempfile.TemporaryDirectory() as folder:
            typings = Path(folder) / "typings"
            typings.mkdir()
            (typings / "__builtins__.pyi").write_text("from custom_typings.QuickExt.A import *\n")
            self.assertTrue(ensure_typings(folder))
            self.assertEqual(
                (typings / "__builtins__.pyi").read_text(),
                f"{TDI_IMPORT}\nfrom custom_typings.QuickExt.A import *\n",
            )


class TestWriteExtensionStub(unittest.TestCase):
    def setUp(self):
        self.comp = td_mock.COMP("stub_owner")
        page = self.comp.appendCustomPage("Settings")
        page.appendPar("Speed", par_type="Float")
        self.ext = _StubTestExt(self.comp)  # enable_stubs stays off

    def test_writes_without_enable_stubs_and_leaves_the_instance_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            result = write_extension_stub(self.ext, folder)
            self.assertTrue(result.changed and result.written)
            self.assertIn("evalSpeed: float", result.path.read_text())
            self.assertFalse(self.ext._stubs_enabled)

    def test_repeat_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            first = write_extension_stub(self.ext, folder)
            mtime = first.path.stat().st_mtime_ns
            again = write_extension_stub(self.ext, folder)
            self.assertFalse(again.changed or again.written)
            self.assertEqual(first.path.stat().st_mtime_ns, mtime)

    def test_dry_run_reports_change_without_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            result = write_extension_stub(self.ext, folder, dry_run=True)
            self.assertTrue(result.changed)
            self.assertFalse(result.written)
            self.assertFalse((Path(folder) / "typings").exists())

    def test_new_parameter_changes_the_stub(self):
        with tempfile.TemporaryDirectory() as folder:
            write_extension_stub(self.ext, folder)
            self.comp.customPages[0].appendPar("Count", par_type="Int")
            result = write_extension_stub(self.ext, folder)
            self.assertTrue(result.changed)
            self.assertIn("evalCount: int", result.path.read_text())

    def test_missing_folder_and_unparsable_source_raise_stub_error(self):
        with self.assertRaisesRegex(StubError, "no project folder"):
            write_extension_stub(self.ext)
        dat = self.comp.create("textDAT", "_StubTestExt")
        dat.text = "def broken(:"
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(StubError, "does not parse"):
                write_extension_stub(self.ext, folder)

    def test_unlocatable_source_raises_stub_error(self):
        ghost = type("Ghost", (), {"__module__": "no_such_module"})()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(StubError, "cannot locate"):
                write_extension_stub(ghost, folder)


AUTHOR_SOURCE = '''"""Module docstring."""
from td_tools import BaseEXT


class SpeedExt(BaseEXT):
    """Controls speed."""

    def __init__(self, ownerComp):
        super().__init__(ownerComp)
'''

ATTRIBUTES = [
    ("evalSpeed", "float"),
    ("parSpeed", "Par"),
    ("evalGroupColor", "list[float]"),
    ("parGroupColor", "ParGroup"),
]


class TestClassAnnotations(unittest.TestCase):
    def test_plan_lists_missing_annotations_and_imports(self):
        plan = plan_class_annotations(AUTHOR_SOURCE, "SpeedExt", ATTRIBUTES)
        self.assertEqual(
            plan.lines,
            ("evalSpeed: float", "parSpeed: Par", "evalGroupColor: list[float]", "parGroupColor: ParGroup"),
        )
        self.assertEqual(
            plan.imports,
            (
                "from __future__ import annotations",
                "from typing import TYPE_CHECKING",
                "if TYPE_CHECKING:\n    from tdi import Par, ParGroup",
            ),
        )
        self.assertTrue(plan.needed)

    def test_existing_declarations_are_never_duplicated_or_replaced(self):
        source = AUTHOR_SOURCE.replace(
            '    """Controls speed."""\n',
            '    """Controls speed."""\n    evalSpeed: int  # author chose int\n    parSpeed = None\n',
        ).replace(
            "    def __init__",
            "    @property\n    def parGroupColor(self):\n        return None\n\n    def __init__",
        )
        plan = plan_class_annotations(source, "SpeedExt", ATTRIBUTES)
        self.assertEqual(plan.lines, ("evalGroupColor: list[float]",))

    def test_imports_already_present_are_not_requested(self):
        source = (
            "from __future__ import annotations\n"
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n    from tdi import Par, ParGroup\n" + AUTHOR_SOURCE
        )
        plan = plan_class_annotations(source, "SpeedExt", ATTRIBUTES)
        self.assertEqual(plan.imports, ())

    def test_nothing_needed_when_every_declaration_exists(self):
        annotated = annotate_class_source(AUTHOR_SOURCE, "SpeedExt", ATTRIBUTES)
        plan = plan_class_annotations(annotated, "SpeedExt", ATTRIBUTES)
        self.assertFalse(plan.needed)
        self.assertEqual(annotate_class_source(annotated, "SpeedExt", ATTRIBUTES), annotated)

    def test_annotate_inserts_after_docstring_and_keeps_everything_else(self):
        annotated = annotate_class_source(AUTHOR_SOURCE, "SpeedExt", ATTRIBUTES)
        self.assertIn(
            '    """Controls speed."""\n\n'
            "    # td-tools: editor-only annotations for BaseEXT generated properties.\n"
            "    evalSpeed: float\n    parSpeed: Par\n"
            "    evalGroupColor: list[float]\n    parGroupColor: ParGroup\n\n"
            "    def __init__",
            annotated,
        )
        compile(annotated, "annotated.py", "exec")
        removed = [line for line in annotated.splitlines() if "td-tools: editor-only" in line
                   or line.strip() in {"evalSpeed: float", "parSpeed: Par", "evalGroupColor: list[float]",
                                       "parGroupColor: ParGroup", ""}]
        kept = [line for line in annotated.splitlines() if line not in removed]
        original = [line for line in AUTHOR_SOURCE.splitlines() if line.strip()]
        self.assertEqual([line for line in kept if line.strip()], original)

    def test_annotate_without_docstring_goes_before_first_member(self):
        source = "class A:\n    @staticmethod\n    def f():\n        pass\n"
        annotated = annotate_class_source(source, "A", [("evalX", "float")])
        self.assertEqual(
            annotated.splitlines()[:3],
            ["class A:", "    # td-tools: editor-only annotations for BaseEXT generated properties.", "    evalX: float"],
        )
        self.assertIn("    @staticmethod\n    def f():", annotated)

    def test_annotate_preserves_crlf(self):
        source = AUTHOR_SOURCE.replace("\n", "\r\n")
        annotated = annotate_class_source(source, "SpeedExt", ATTRIBUTES)
        self.assertNotIn("\n", annotated.replace("\r\n", ""))

    def test_errors(self):
        with self.assertRaises(LookupError):
            plan_class_annotations(AUTHOR_SOURCE, "Other", ATTRIBUTES)
        with self.assertRaises(SyntaxError):
            plan_class_annotations("class A(:", "A", ATTRIBUTES)
        with self.assertRaisesRegex(ValueError, "class line"):
            annotate_class_source("class A: pass\n", "A", [("evalX", "float")])


class _AnnotatedExt(BaseEXT):
    def __init__(self, ownerComp, **kwargs):
        self.ownerComp = ownerComp
        super().__init__(ownerComp, defer_ready=False, **kwargs)


class TestAnnotationAttributes(unittest.TestCase):
    def _comp(self):
        comp = td_mock.COMP("annotated_owner")
        page = comp.appendCustomPage("Settings")
        page.appendPar("Speed", par_type="Float")
        page.appendPar("Tint", par_type="RGB", size=3)
        page.appendPar("Index", par_type="Int")
        return comp

    def test_groups_are_typed_from_their_members(self):
        attributes = dict(annotation_attributes(_AnnotatedExt(self._comp())))
        self.assertEqual(attributes["evalSpeed"], "float")
        self.assertEqual(attributes["parSpeed"], "Par")
        self.assertEqual(attributes["evalGroupTint"], "list[float]")
        self.assertEqual(attributes["parGroupTint"], "ParGroup")

    def test_expose_public_uses_capitalized_names(self):
        attributes = dict(annotation_attributes(_AnnotatedExt(self._comp(), expose_public=True)))
        self.assertEqual(attributes["EvalGroupTint"], "list[float]")
        self.assertIn("EvalSpeed", attributes)

    def test_object_without_base_ext_yields_nothing(self):
        self.assertEqual(annotation_attributes(object()), [])


if __name__ == "__main__":
    unittest.main()
