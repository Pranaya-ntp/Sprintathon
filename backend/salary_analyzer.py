"""Salary credit detection and recurring-expense leakage calculations."""

from __future__ import annotations

from statistics import median
from typing import Any, Optional, Sequence

import pandas as pd

from .detector import normalize_payee_name, preprocess_transactions


EXCLUDED_CREDIT_MARKERS = (
    "refund",
    "reversal",
    "chargeback",
    "cashback",
    "cash back",
    "reimbursement",
    "transfer",
    "interest",
    "dividend",
)
SALARY_INTERVAL_RANGES = ((25, 35), (12, 16))


def _is_excluded_credit(payee: str) -> bool:
    return any(marker in payee for marker in EXCLUDED_CREDIT_MARKERS)


def _is_regular_credit_group(group: pd.DataFrame) -> bool:
    if len(group) < 3:
        return False
    dates = group["date"].sort_values().tolist()
    intervals = [(dates[index] - dates[index - 1]).days for index in range(1, len(dates))]
    if not any(
        all(lower <= interval <= upper for interval in intervals)
        for lower, upper in SALARY_INTERVAL_RANGES
    ):
        return False

    amounts = group["amount"].abs()
    typical_amount = float(amounts.median())
    return float(amounts.max() - amounts.min()) <= max(1.0, typical_amount * 0.1)


def analyze_salary(
    transactions: pd.DataFrame,
    *,
    salary_payees: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """Detect recurring salary credits or use payees explicitly configured by a user.

    The automatic detector requires at least three regularly spaced positive
    credits with reasonably stable amounts. Credits identified as refunds,
    transfers, or investment income are excluded from automatic detection.
    """
    cleaned = preprocess_transactions(transactions)
    credits = cleaned.loc[cleaned["amount"].gt(0)].copy()
    configured = salary_payees is not None

    if configured:
        selected_payees = {
            normalize_payee_name(payee)
            for payee in salary_payees or []
            if normalize_payee_name(payee)
        }
        salary_rows = credits.loc[credits["payee"].isin(selected_payees)]
        matched_payees = sorted(salary_rows["payee"].unique().tolist())
        detection_method = "user_configured"
    else:
        eligible = credits.loc[
            ~credits["payee"].map(_is_excluded_credit)
        ]
        matched_payees = sorted(
            payee
            for payee, group in eligible.groupby("payee", sort=True)
            if _is_regular_credit_group(group)
        )
        salary_rows = eligible.loc[eligible["payee"].isin(matched_payees)]
        detection_method = "recurring_credit_pattern" if matched_payees else "unavailable"

    if salary_rows.empty:
        monthly_values: dict[str, float] = {}
        missing_months: list[str] = []
        monthly_salary = 0.0
        comparisons: list[dict[str, Any]] = []
    else:
        first_month = cleaned["date"].min().to_period("M")
        last_month = cleaned["date"].max().to_period("M")
        all_months = pd.period_range(first_month, last_month, freq="M")
        salary_months = salary_rows.groupby(salary_rows["date"].dt.to_period("M"))[
            "amount"
        ].sum()
        monthly_values = {
            month.strftime("%Y-%m"): round(float(salary_months.get(month, 0.0)), 2)
            for month in all_months
        }
        observed_month_values = [value for value in monthly_values.values() if value > 0]
        monthly_salary = round(float(median(observed_month_values)), 2)
        missing_months = [
            month for month, value in monthly_values.items() if value == 0
        ]
        comparisons = []
        previous_value: Optional[float] = None
        for month, value in monthly_values.items():
            change_percentage = (
                round(((value - previous_value) / previous_value) * 100, 2)
                if previous_value
                else None
            )
            comparisons.append(
                {
                    "month": month,
                    "salary_amount": value,
                    "change_from_previous_month_percentage": change_percentage,
                }
            )
            previous_value = value

    salary_transactions = [
        {
            "date": row.date.date().isoformat(),
            "payee": str(row.payee),
            "amount": round(float(row.amount), 2),
        }
        for row in salary_rows.sort_values("date").itertuples(index=False)
    ]
    return {
        "salary_payees": matched_payees,
        "detection_method": detection_method,
        "user_confirmed": configured,
        "salary_classification": (
            "confirmed"
            if configured and matched_payees
            else "potential"
            if matched_payees
            else "unavailable"
        ),
        "monthly_salary": monthly_salary,
        "monthly_credits": monthly_values,
        "missing_salary_months": missing_months,
        "month_comparisons": comparisons,
        "salary_transactions": salary_transactions,
        "salary_transaction_count": len(salary_rows),
    }


def calculate_salary_leakage(
    monthly_salary: Optional[float],
    monthly_recurring_expenses: float,
) -> dict[str, Any]:
    """Calculate recurring expenses as a share of monthly salary."""
    recurring_total = round(max(0.0, float(monthly_recurring_expenses)), 2)
    if monthly_salary is None or float(monthly_salary) <= 0:
        return {
            "monthly_salary": 0.0 if monthly_salary is None else round(float(monthly_salary), 2),
            "monthly_recurring_expenses": recurring_total,
            "remaining_salary": None,
            "leakage_percentage": None,
            "salary_available": False,
        }

    salary = round(float(monthly_salary), 2)
    return {
        "monthly_salary": salary,
        "monthly_recurring_expenses": recurring_total,
        "remaining_salary": round(salary - recurring_total, 2),
        "leakage_percentage": round(recurring_total / salary * 100, 2),
        "salary_available": True,
    }