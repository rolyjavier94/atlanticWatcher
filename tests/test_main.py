import unittest

import main


class TestStormClassification(unittest.TestCase):
    def test_supports_potential_and_remnant_categories(self):
        self.assertTrue(main.is_supported_active_storm_classification("PTC"))
        self.assertTrue(main.is_supported_active_storm_classification("EX"))
        self.assertTrue(main.is_supported_active_storm_classification("LO"))

    def test_labels_for_nonstandard_categories(self):
        self.assertEqual(main.classify_storm_label("PTC"), "Potential Tropical Cyclone")
        self.assertEqual(main.classify_storm_label("EX"), "Extratropical Cyclone")
        self.assertEqual(main.classify_storm_label("LO"), "Remnant Low")


if __name__ == "__main__":
    unittest.main()
