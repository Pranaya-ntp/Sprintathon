"""CSV preprocessing and recurring payment detection."""

from __future__ import annotations

from io import IOBase
from os import PathLike
import re
from statistics import mean, median
from typing import Any, Union
import unicodedata

import numpy as np
import pandas as pd


REQUIRED_COLUMNS = ("date", "payee", "amount")
DEFAULT_MIN_OCCURRENCES = 3
DEFAULT_MIN_INTERVAL_DAYS = 25
DEFAULT_MAX_INTERVAL_DAYS = 35
EXCLUDED_RECURRING_PAYEE_MARKERS = (
    "refund",
    "reversal",
    "chargeback",
    "cashback",
    "cash back",
    "reimbursement",
    "salary",
    "payroll",
    "interest",
    "transfer",
    "deposit",
)


class TransactionDataError(ValueError):
    """Raised when a transaction file cannot be used for analysis."""


def normalize_payee_name(value: object) -> str:
    """Return a consistent, whitespace-normalized, case-insensitive payee name."""
    if pd.isna(value):
        return ""
    normalized = unicodedata.normalize("NFKC", str(value))
    return re.sub(r"\s+", " ", normalized).strip().casefold()


def _normalize_amounts(values: pd.Series) -> pd.Series:
    text = values.astype("string").str.strip()
    parenthesized = text.str.match(r"^\(.*\)$", na=False)
    normalized = text.str.replace(r"[,\s$€£¥₹]", "", regex=True)
    normalized = normalized.str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    result = pd.to_numeric(normalized, errors="coerce")
    return result.mask(parenthesized & result.gt(0), -result)


def _transaction_records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return [
        {
            "date": row.date.date().isoformat(),
            "payee": str(row.payee),
            "amount": float(row.amount),
        }
        for row in frame.itertuples(index=False)
    ]


def preprocess_transactions(
    source: Union[str, PathLike[str], IOBase, pd.DataFrame],
) -> pd.DataFrame:
    """Load, validate, normalize, and deduplicate transaction data.

    Invalid transaction rows are discarded and counted in ``DataFrame.attrs``.
    Identical normalized transactions are removed, while their details are
    retained in attributes for possible-duplicate alerting.
    """
    try:
        frame = source.copy() if isinstance(source, pd.DataFrame) else pd.read_csv(source)
    except (OSError, UnicodeDecodeError, pd.errors.EmptyDataError, pd.errors.ParserError) as exc:
        raise TransactionDataError(f"Unable to read transaction CSV: {exc}") from exc

    prior_duplicate_groups = list(frame.attrs.get("exact_duplicate_groups", []))
    input_rows = len(frame)
    normalized_columns = [str(column).strip().casefold() for column in frame.columns]
    if len(normalized_columns) != len(set(normalized_columns)):
        raise TransactionDataError("CSV contains duplicate column names.")
    frame.columns = normalized_columns

    missing_columns = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing_columns:
        missing = ", ".join(missing_columns)
        raise TransactionDataError(f"CSV is missing required column(s): {missing}.")
    if frame.empty:
        raise TransactionDataError("CSV contains a header but no transaction rows.")

    frame = frame.loc[:, list(REQUIRED_COLUMNS)].copy()
    original_dates = frame["date"].copy()
    original_payees = frame["payee"].copy()
    original_amounts = frame["amount"].copy()
    frame["date"] = pd.to_datetime(original_dates, errors="coerce")
    frame["payee"] = original_payees.map(normalize_payee_name).astype("string")
    frame["amount"] = _normalize_amounts(original_amounts)
    frame["amount"] = frame["amount"].where(np.isfinite(frame["amount"]))

    invalid_dates = int((original_dates.notna() & frame["date"].isna()).sum())
    missing_payees = int((frame["payee"].isna() | frame["payee"].eq("")).sum())
    invalid_amounts = int((original_amounts.notna() & frame["amount"].isna()).sum())
    valid_rows = frame.dropna(subset=list(REQUIRED_COLUMNS))
    valid_rows = valid_rows.loc[valid_rows["payee"].ne("")]
    duplicate_rows = valid_rows.loc[
        valid_rows.duplicated(subset=list(REQUIRED_COLUMNS), keep=False)
    ]
    duplicate_groups = list(prior_duplicate_groups)
    if not duplicate_rows.empty:
        for _, group in duplicate_rows.groupby(list(REQUIRED_COLUMNS), sort=False):
            duplicate_groups.append(
                {
                    "duplicate_type": "exact",
                    "occurrences": len(group),
                    "transactions": _transaction_records(group),
                }
            )

    cleaned = valid_rows.drop_duplicates(subset=list(REQUIRED_COLUMNS))
    duplicate_count = len(valid_rows) - len(cleaned)
    if cleaned.empty:
        raise TransactionDataError(
            "CSV contains no valid transactions after checking dates, payees, and amounts."
        )

    cleaned = cleaned.sort_values("date", kind="stable").reset_index(drop=True)
    cleaned.attrs["preprocessing"] = {
        "input_rows": input_rows,
        "output_rows": len(cleaned),
        "invalid_date_rows": invalid_dates,
        "missing_payee_rows": missing_payees,
        "invalid_amount_rows": invalid_amounts,
        "exact_duplicate_rows_removed": duplicate_count,
        "discarded_rows": input_rows - len(cleaned) - duplicate_count,
    }
    cleaned.attrs["exact_duplicate_groups"] = duplicate_groups
    return cleaned


def detect_possible_duplicates(transactions: pd.DataFrame) -> list[dict[str, Any]]:
    """Return exact duplicates removed during preprocessing and near duplicates.

    Near duplicates have the same normalized payee and signed amount on dates
    one day apart. They are reported for review and are never removed here.
    """
    cleaned = preprocess_transactions(transactions)
    candidates = list(cleaned.attrs.get("exact_duplicate_groups", []))

    ordered = cleaned.sort_values(["payee", "amount", "date"], kind="stable")
    for (payee, amount), group in ordered.groupby(["payee", "amount"], sort=False):
        rows = list(group.itertuples(index=False))
        for index in range(1, len(rows)):
            days_apart = (
                rows[index].date.date() - rows[index - 1].date.date()
            ).days
            if 0 < days_apart <= 1:
                candidates.append(
                    {
                        "duplicate_type": "possible",
                        "occurrences": 2,
                        "payee": str(payee),
                        "amount": float(amount),
                        "transactions": _transaction_records(
                            group.iloc[[index - 1, index]]
                        ),
                    }
                )
    return candidates


def _is_excluded_recurring_payee(payee: str) -> bool:
    return any(marker in payee for marker in EXCLUDED_RECURRING_PAYEE_MARKERS)


def detect_recurring_payments(
    transactions: pd.DataFrame,
    *,
    min_occurrences: int = DEFAULT_MIN_OCCURRENCES,
    min_interval_days: int = DEFAULT_MIN_INTERVAL_DAYS,
    max_interval_days: int = DEFAULT_MAX_INTERVAL_DAYS,
) -> list[dict[str, Any]]:
    """Find recurring-looking debit runs at approximately monthly intervals.

    Amounts are treated as debits when negative and credits when positive.
    Only debits are considered; this excludes ordinary salary credits and
    refunds represented as credits. Results are heuristic and do not verify
    an autopay mandate or guarantee that a recurring payment is a subscription.
    """
    if min_occurrences < DEFAULT_MIN_OCCURRENCES:
        raise ValueError("min_occurrences must be at least 3.")
    if min_interval_days < 1 or max_interval_days < min_interval_days:
        raise ValueError("Interval bounds must be positive and ordered.")

    cleaned = preprocess_transactions(transactions)
    debits = cleaned.loc[cleaned["amount"].lt(0)]
    debits = debits.loc[~debits["payee"].map(_is_excluded_recurring_payee)]
    recurring: list[dict[str, Any]] = []

    for payee, group in debits.groupby("payee", sort=True):
        group = group.sort_values("date", kind="stable").reset_index(drop=True)
        dates = group["date"].tolist()
        amounts = [abs(float(amount)) for amount in group["amount"].tolist()]
        run_start = 0

        def append_run(run_end: int) -> None:
            run_dates = dates[run_start : run_end + 1]
            run_amounts = amounts[run_start : run_end + 1]
            if len(run_dates) < min_occurrences:
                return

            intervals = [
                (run_dates[index] - run_dates[index - 1]).days
                for index in range(1, len(run_dates))
            ]
            average_charge = mean(run_amounts)
            stable_tolerance = max(0.01, average_charge * 0.05)
            stable_amount = max(run_amounts) - min(run_amounts) <= stable_tolerance
            monotonic_increase = all(
                current >= previous
                for previous, current in zip(run_amounts, run_amounts[1:])
            )
            payments = [
                {"date": date.date().isoformat(), "amount": amount}
                for date, amount in zip(run_dates, run_amounts)
            ]
            typical_interval = int(round(median(intervals)))
            last_date = run_dates[-1]
            latest_charge = run_amounts[-1]
            recurring.append(
                {
                    "payee": str(payee),
                    "occurrences": len(run_dates),
                    "first_date": run_dates[0].date().isoformat(),
                    "last_date": last_date.date().isoformat(),
                    "interval_days": intervals,
                    "average_interval_days": round(mean(intervals), 1),
                    "median_interval_days": median(intervals),
                    "amounts": run_amounts,
                    "payments": payments,
                    "charge_pattern": "stable" if stable_amount else "changing",
                    "classification": (
                        "probable_subscription"
                        if stable_amount or monotonic_increase
                        else "recurring_payment"
                    ),
                    "latest_monthly_charge": round(latest_charge, 2),
                    "estimated_yearly_cost": round(latest_charge * 12, 2),
                    "average_historical_charge": round(average_charge, 2),
                    "latest_payment_date": last_date.date().isoformat(),
                    "next_payment_estimate": (
                        last_date + pd.Timedelta(days=typical_interval)
                    ).date().isoformat(),
                    "prediction_is_estimate": True,
                }
            )

        for index in range(1, len(dates)):
            interval = (dates[index] - dates[index - 1]).days
            if interval < min_interval_days or interval > max_interval_days:
                append_run(index - 1)
                run_start = index

        append_run(len(dates) - 1)

    return recurring


def detect_price_increases(
    recurring_payments: list[dict[str, Any]],
    *,
    minimum_increase: float = 0.01,
) -> list[dict[str, Any]]:
    """Find increases between consecutive observed debit charges."""
    increases: list[dict[str, Any]] = []
    for subscription in recurring_payments:
        payments = subscription["payments"]
        for previous, current in zip(payments, payments[1:]):
            previous_amount = float(previous["amount"])
            current_amount = float(current["amount"])
            if current_amount - previous_amount < minimum_increase:
                continue
            percent_increase = (
                (current_amount - previous_amount) / previous_amount * 100
                if previous_amount
                else None
            )
            increases.append(
                {
                    "payee": subscription["payee"],
                    "previous_date": previous["date"],
                    "latest_date": current["date"],
                    "previous_amount": previous_amount,
                    "latest_amount": current_amount,
                    "increase_amount": round(current_amount - previous_amount, 2),
                    "increase_percentage": (
                        round(percent_increase, 2)
                        if percent_increase is not None
                        else None
                    ),
                }
            )
    return increases