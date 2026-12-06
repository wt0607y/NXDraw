import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "nx-iso-drafting", "scripts"))
from nx_title import _shape, _same_value, _values
from types import SimpleNamespace


class TitleTests(unittest.TestCase):
    def test_native_link_rebinding_preserves_cell_and_literal(self):
        def shape(text, row=4):
            return _shape([{"row": row, "col": 7, "formula": text}])

        original = shape("代号 <WID12*0@DB_PART_NO>")
        self.assertEqual(original, shape("代号 <WRef1*0@DB_PART_NO>"))
        self.assertNotEqual(original, shape("代号 <W@DB_PART_NO>"))
        self.assertNotEqual(original, shape("代号 001"))
        self.assertNotEqual(original, shape("代号 <WRef1*0@DB_PART_NO>", 5))
        self.assertNotEqual(original, shape("名称 <WRef1*0@DB_PART_NO>"))

    def test_only_weight_accepts_numeric_display_formatting(self):
        self.assertTrue(_same_value("WEIGHT", "1.25", "1.250"))
        self.assertFalse(_same_value("DB_PART_NO", "001", "1"))

    def test_numeric_weight_uses_native_attribute_conversion(self):
        weight = SimpleNamespace(Title="重量", Type="Real", StringValue="")
        master = SimpleNamespace(GetUserAttributes=lambda:[weight],
                                 GetUserAttributeAsString=lambda key, kind, idx:"1.250")
        self.assertEqual(_values(master)["重量"], ("重量","1.250"))


if __name__ == "__main__":
    unittest.main()
