import unittest

from app.paper_engine import evaluate_contract, last_digit


class PaperEngineTests(unittest.TestCase):
    def test_last_digit_uses_decimal_precision(self):
        self.assertEqual(last_digit("123.456", 3), 6)
        self.assertEqual(last_digit("123.450", 3), 0)

    def test_digit_over_and_under(self):
        self.assertEqual(evaluate_contract("DIGITOVER", "1", "123.456", target_digit=5, pip_size=3)["outcome"], "WIN")
        self.assertEqual(evaluate_contract("DIGITUNDER", "1", "123.454", target_digit=5, pip_size=3)["outcome"], "WIN")

    def test_digit_match_and_differs(self):
        self.assertEqual(evaluate_contract("DIGITMATCH", "1", "123.456", target_digit=6, pip_size=3)["outcome"], "WIN")
        self.assertEqual(evaluate_contract("DIGITDIFF", "1", "123.456", target_digit=5, pip_size=3)["outcome"], "WIN")

    def test_call_and_put_compare_expiry_to_entry(self):
        self.assertEqual(evaluate_contract("CALL", "100", "101")["outcome"], "WIN")
        self.assertEqual(evaluate_contract("PUT", "100", "99")["outcome"], "WIN")
        self.assertEqual(evaluate_contract("CALL", "100", "100")["outcome"], "LOSS")

    def test_unsupported_direction_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "no direction configured"):
            evaluate_contract("UPORDOWN", "100", "101")

    def test_invalid_precision_rejected(self):
        with self.assertRaises(ValueError):
            last_digit("100.1", 12)


if __name__ == "__main__":
    unittest.main()
