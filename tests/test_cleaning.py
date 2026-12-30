import unittest

from route_metrics.cleaning import (
    clean_departure_time,
    is_boardable_stop,
    normalize_date_range,
    parse_stop_sequence,
)


class CleaningTests(unittest.TestCase):
    def test_non_boarding_stop_variants_are_rejected(self):
        self.assertFalse(is_boardable_stop('Конечная (посадки и высадки нет)', ""))
        self.assertFalse(is_boardable_stop('Г. ПУШКИН, АС "ЖЕЛЕЗНОДОРОЖНАЯ УЛ.", ПОСАДКИ/ВЫСАДКИ НЕТ', "0"))
        self.assertFalse(is_boardable_stop("Станция", "1"))
        self.assertTrue(is_boardable_stop('СТ. МЕТРО "ЛАДОЖСКАЯ"', ""))

    def test_stop_sequence_and_time_cleaning(self):
        self.assertEqual(parse_stop_sequence(" 12 "), 12)
        self.assertIsNone(parse_stop_sequence("-1"))
        self.assertIsNone(parse_stop_sequence("abc"))
        self.assertEqual(clean_departure_time("   ", "25:05:00"), 90_300)

    def test_reversed_date_range_normalization(self):
        self.assertEqual(
            normalize_date_range("20261128", "20191230", reverse_invalid_ranges=True),
            ("20191230", "20261128"),
        )
        self.assertEqual(
            normalize_date_range("20261128", "20191230", reverse_invalid_ranges=False),
            ("20261128", "20191230"),
        )


if __name__ == "__main__":
    unittest.main()
