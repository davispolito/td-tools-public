import unittest

from td_tools.td_mock import COMP


class TDMockTests(unittest.TestCase):
    def test_comp_custom_page_registers_parameters(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        par = page.appendPar("Enabled", par_type="Toggle")
        par.val = True

        self.assertIs(comp.customPages["Controls"], page)
        self.assertIs(comp.par.Enabled, par)
        self.assertTrue(comp.par.Enabled.eval())
        self.assertEqual(comp.parGroup.Enabled.eval(), [True])

    def test_sequence_supports_blocks_and_preserves_unmodified_identity(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Items")
        page.appendSequence("Item")
        page.appendStr("Name")
        page.appendFloat("Value")
        comp.seq.Item.blockSize = 2
        first_name = comp.seq.Item[0].par.Name
        first_name.val = "first"

        added = comp.seq.Item.insertBlock(0)
        comp.seq.Item.moveBlock(added, 1)

        self.assertEqual(comp.seq.Item.numBlocks, 2)
        self.assertIs(comp.seq.Item[0].par.Name, first_name)
        self.assertEqual(comp.seq.Item[0].par.Name.eval(), "first")
        self.assertEqual(added.par.Value.default, None)
        comp.seq.Item.destroyBlock(1)
        self.assertEqual(comp.seq.Item.numBlocks, 1)

    def test_sequence_rejects_zero_blocks(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Items")
        page.appendSequence("Item")

        with self.assertRaisesRegex(ValueError, "Minimum size"):
            comp.seq.Item.numBlocks = 0


if __name__ == "__main__":
    unittest.main()
