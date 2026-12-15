import unittest

from td_tools.parhelper import ParTemplate, SeqTemplate
from td_tools.td_mock import COMP


class ParTemplateTests(unittest.TestCase):
    def test_par_template_creates_menu_parameter(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")

        par = ParTemplate(
            "Inputselected",
            par_type="Menu",
            label="Input Selected",
            menuNames=["a", "b"],
            default="a",
        ).createPar(page)

        self.assertIs(comp.par.Inputselected, par)
        self.assertTrue(par.isMenu)
        self.assertEqual(par.menuNames, ["a", "b"])
        self.assertEqual(par.menuLabels, ["a", "b"])
        self.assertEqual(par.eval(), "a")

    def test_menu_default_beyond_first_item_sets_initial_value(self):
        # Task 0036: a fresh menu par born via ParTemplate must read back its
        # default immediately, even when the default is not menu index 0.
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")

        par = ParTemplate(
            "Speedmode",
            par_type="Menu",
            menuNames=["original", "constant", "eased"],
            default="constant",
        ).createPar(page)

        self.assertEqual(par.eval(), "constant")
        self.assertEqual(par.default, "constant")

    def test_menu_default_by_index_sets_menu_name(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")

        par = ParTemplate(
            "Mode",
            par_type="Menu",
            menuNames=["a", "b", "c"],
            default=2,
        ).createPar(page)

        self.assertEqual(par.eval(), "c")

    def test_mock_menu_par_ignores_values_outside_menu(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        par = ParTemplate(
            "Mode", par_type="Menu", menuNames=["a", "b"], default="b"
        ).createPar(page)

        par.val = "not_in_menu"
        self.assertEqual(par.eval(), "b")
        par.val = 5
        self.assertEqual(par.eval(), "b")
        par.val = 0
        self.assertEqual(par.eval(), "a")

    def test_menu_create_par_idempotent_preserves_existing_value(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        template_kwargs = dict(
            par_type="Menu", menuNames=["a", "b", "c"], default="b"
        )
        ParTemplate("Mode", **template_kwargs).createPar(page)
        comp.par.Mode.val = "c"

        result = ParTemplate("Mode", **template_kwargs).createPar(page)

        self.assertIsNone(result)
        self.assertEqual(comp.par.Mode.eval(), "c")

    def test_par_template_creates_group_parameter(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")

        group = ParTemplate("Color", par_type="RGB", default=0.25).createPar(page)

        self.assertEqual(group.name, "Color")
        self.assertEqual(group.eval(), [0.25, 0.25, 0.25])
        self.assertIs(comp.parGroup.Color, group)

    def test_par_template_prefers_touchdesigner_append_methods(self):
        calls = []

        class FakePar:
            name = "Gain"
            val = None
            default = None
            min = None
            max = None
            normMin = None
            normMax = None
            clampMin = False
            clampMax = False
            isMenu = False
            menuNames = []
            menuLabels = []

            def __iter__(self):
                raise TypeError

        class FakePage:
            def appendFloat(self, name, label=None, size=1):
                calls.append((name, label, size))
                return FakePar()

        par = ParTemplate("Gain", par_type="Float", label="Gain", size=2, default=0.5).createPar(FakePage())

        self.assertEqual(calls, [("Gain", "Gain", 2)])
        self.assertEqual(par.val, 0.5)


    def test_help_text_applied_to_scalar_parameter(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")

        par = ParTemplate(
            "Speed", par_type="Float", label="Speed", default=1.0, help="Playback speed multiplier."
        ).createPar(page)

        self.assertEqual(par.help, "Playback speed multiplier.")

    def test_help_text_applied_to_group_parameter(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")

        group = ParTemplate(
            "Color", par_type="RGB", default=0.5, help="Tint color for the output."
        ).createPar(page)

        for par in group:
            self.assertEqual(par.help, "Tint color for the output.")

    def test_omitted_help_leaves_parameter_help_unchanged(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")

        par = ParTemplate("Gain", par_type="Float", label="Gain", default=1.0).createPar(page)

        self.assertIsNone(par.help)


    def test_create_par_idempotent_skips_duplicate(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Settings")

        ParTemplate("Speed", par_type="Float", default=1.0).createPar(page)
        result = ParTemplate("Speed", par_type="Float", default=2.0).createPar(page)

        self.assertIsNone(result)
        self.assertEqual(len([p for p in comp.customPars if p.name == "Speed"]), 1)
        self.assertEqual(comp.par.Speed.val, 1.0)  # original value preserved

    def test_comp_type_parameter_created(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Settings")

        par = ParTemplate("Redisinstance", par_type="COMP", label="Redis Instance").createPar(page)

        self.assertIsNotNone(par)
        self.assertIn("Redisinstance", {p.name for p in comp.customPars})

    def test_op_family_types_all_resolve(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Settings")

        for i, par_type in enumerate(["OP", "COMP", "CHOP", "TOP", "SOP", "DAT", "MAT"]):
            name = f"Ref{i}"
            par = ParTemplate(name, par_type=par_type).createPar(page)
            self.assertIsNotNone(par, f"par_type={par_type!r} returned None")
            self.assertIn(name, {p.name for p in comp.customPars})

    def test_create_pars_returns_individual_pars_and_empty_when_existing(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Settings")

        created = ParTemplate("Color", par_type="RGB", default=0.5).createPars(page)
        duplicate = ParTemplate("Color", par_type="RGB", default=1.0).createPars(page)

        self.assertEqual([par.name for par in created], ["Colorx", "Colory", "Colorz"])
        self.assertEqual(duplicate, [])

    def test_sequence_requires_native_append_sequence(self):
        class FakePage:
            def appendPar(self, *args, **kwargs):
                raise AssertionError("generic appendPar fallback must not be used")

        with self.assertRaisesRegex(ValueError, "appendSequence"):
            ParTemplate("Items", par_type="Sequence").createPar(FakePage())

    def test_seq_template_creates_native_sequence_schema(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Items")
        template = SeqTemplate(
            "Item",
            label="Items",
            help="Repeated items.",
            numBlocks=2,
            blocks=[
                ParTemplate("Name", par_type="Str", default="", readOnly=True),
                ParTemplate("Enabled", par_type="Toggle", default=True),
                ParTemplate("Color", par_type="RGB", default=0.25, help="Item color."),
            ],
        )

        header = template.createPar(page)
        sequence = comp.seq.Item

        self.assertIsNotNone(header)
        self.assertEqual(header[0].style, "Sequence")
        self.assertEqual(header[0].help, "Repeated items.")
        self.assertEqual(sequence.blockSize, 3)
        self.assertEqual(sequence.numBlocks, 2)
        self.assertEqual(sequence[0].par.Name.eval(), "")
        self.assertTrue(sequence[0].par.Name.readOnly)
        self.assertTrue(sequence[1].par.Enabled.eval())
        self.assertEqual(sequence[1].parGroup.Color.eval(), [0.25, 0.25, 0.25])
        self.assertEqual(sequence[1].par.Colorx.help, "Item color.")

    def test_seq_template_menu_member_gets_default_value(self):
        # Guards the mock _copy_par ordering: menu fields must land on a new
        # block's par before its default value is applied (task 0036).
        comp = COMP("example")
        page = comp.appendCustomPage("Items")
        SeqTemplate(
            "Item",
            numBlocks=2,
            blocks=[
                ParTemplate("Name", par_type="Str", default=""),
                ParTemplate(
                    "Mode",
                    par_type="Menu",
                    menuNames=["original", "constant", "eased"],
                    default="constant",
                ),
            ],
        ).createPar(page)

        sequence = comp.seq.Item
        for block in sequence:
            self.assertEqual(block.par.Mode.eval(), "constant")
            self.assertEqual(block.par.Mode.menuNames, ["original", "constant", "eased"])

    def test_seq_template_is_idempotent_for_matching_schema(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Items")
        template = SeqTemplate(
            "Item",
            blocks=[ParTemplate("Name", par_type="Str"), ParTemplate("Value", par_type="Float")],
            numBlocks=2,
        )
        template.createPar(page)
        comp.seq.Item[0].par.Value.val = 3.5

        result = template.createPar(page)

        self.assertIsNone(result)
        self.assertEqual(comp.seq.Item.numBlocks, 2)
        self.assertEqual(comp.seq.Item[0].par.Value.eval(), 3.5)

    def test_seq_template_rejects_schema_mismatch(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Items")
        SeqTemplate("Item", blocks=[ParTemplate("Name", par_type="Str")]).createPar(page)

        with self.assertRaisesRegex(ValueError, "schema mismatch"):
            SeqTemplate(
                "Item",
                blocks=[ParTemplate("Name", par_type="Str"), ParTemplate("Value", par_type="Float")],
            ).createPar(page)


if __name__ == "__main__":
    unittest.main()
