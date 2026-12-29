import unittest
from io import StringIO

import pandas as pd

from backend.detector import (
    TransactionDataError,
    detect_recurring_payments,
    preprocess_transactions,
)


class PreprocessTransactionsTests(unittest.TestCase):
    def test_normalizes_and_deduplicates_csv_rows(self) -> None:
        csv_data = StringIO(
            " Date , Payee , Amount \n"
            "2025-01-31,  STREAMING   SERVICE ,9.99\n"
            "2025-01-31,streaming service,9.99\n"
            "2025-02-28,STREAMING SERVICE,9.99\n"
            "not-a-date,Streaming Service,9.99\n"
            "2025-03-31,,9.99\n"
        )

        result = preprocess_transactions(csv_data)

        self.assertEqual(list(result.columns), ["date", "payee", "amount"])
        self.assertEqual(len(result), 2)
        self.assertEqual(result["payee"].tolist(), ["streaming service"] * 2)
        self.assertEqual(result["date"].dt.strftime("%Y-%m-%d").tolist(), ["2025-01-31", "2025-02-28"])

    def test_rejects_csv_missing_required_columns(self) -> None:
        with self.assertRaisesRegex(TransactionDataError, "missing required column"):
            preprocess_transactions(pd.DataFrame({"Date": ["2025-01-01"], "Payee": ["Store"]}))


class DetectRecurringPaymentsTests(unittest.TestCase):
    def test_detects_monthly_charges_despite_price_change(self) -> None:
        transactions = pd.DataFrame(
            {
                "Date": ["2025-01-31", "2025-02-28", "2025-03-31"],
                "Payee": ["Streaming Service"] * 3,
                "Amount": [-9.99, -9.99, -11.99],
            }
        )

        result = detect_recurring_payments(transactions)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["payee"], "streaming service")
        self.assertEqual(result[0]["occurrences"], 3)
        self.assertEqual(result[0]["interval_days"], [28, 31])
        self.assertEqual(result[0]["amounts"], [9.99, 9.99, 11.99])

    def test_ignores_fewer_than_three_or_irregular_charges(self) -> None:
        transactions = pd.DataFrame(
            {
                "Date": [
                    "2025-01-01",
                    "2025-02-01",
                    "2025-01-01",
                    "2025-01-01",
                    "2025-04-15",
                ],
                "Payee": ["Two charges", "Two charges", "Irregular", "Irregular", "Irregular"],
                "Amount": [-5.0, -5.0, -4.0, -4.0, -4.0],
            }
        )

        self.assertEqual(detect_recurring_payments(transactions), [])

    def test_does_not_allow_a_threshold_below_three(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least 3"):
            detect_recurring_payments(pd.DataFrame(), min_occurrences=2)


if __name__ == "__main__":
    unittest.main()
