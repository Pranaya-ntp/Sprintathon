"""Alert generation for recurring transactions and salary leakage."""

from __future__ import annotations

from statistics import median
from typing import Any, Optional, Sequence

from .detector import detect_price_increases


def generate_alerts(
    recurring_payments: list[dict[str, Any]],
    salary_leakage: dict[str, Any],
    *,
    duplicate_candidates: Optional[list[dict[str, Any]]] = None,
    previous_subscription_payees: Optional[Sequence[str]] = None,
    unusual_amount_threshold: float = 20.0,
    high_leakage_threshold: float = 30.0,
) -> list[dict[str, Any]]:
    """Create structured alerts from the current analysis.

    Newly detected subscription alerts are emitted only when a previous
    analysis exists for comparison.
    """
    alerts: list[dict[str, Any]] = []

    for increase in detect_price_increases(recurring_payments):
        percentage = increase["increase_percentage"]
        alerts.append(
            {
                "alert_type": "price_increase",
                "payee": increase["payee"],
                "description": (
                    f"{increase['payee']} increased from "
                    f"{increase['previous_amount']:.2f} to {increase['latest_amount']:.2f} "
                    f"({percentage:.2f}% increase)."
                    if percentage is not None
                    else f"{increase['payee']} increased its recurring charge."
                ),
                "values": increase,
            }
        )

    for candidate in duplicate_candidates or []:
        transactions = candidate["transactions"]
        alerts.append(
            {
                "alert_type": "possible_duplicate",
                "payee": candidate.get("payee")
                or transactions[0]["payee"],
                "description": (
                    f"{candidate['occurrences']} matching transactions for "
                    f"{transactions[0]['payee']} may be duplicates; review before acting."
                ),
                "values": candidate,
            }
        )

    previous_payees = (
        {payee.casefold() for payee in previous_subscription_payees}
        if previous_subscription_payees is not None
        else None
    )
    for subscription in recurring_payments:
        amounts = subscription["amounts"]
        if len(amounts) >= 3:
            median_baseline = median(float(amount) for amount in amounts[:-1])
            latest_amount = float(amounts[-1])
            if median_baseline > 0 and abs(latest_amount - median_baseline) / median_baseline * 100 >= unusual_amount_threshold:
                alerts.append(
                    {
                        "alert_type": "unusual_recurring_amount",
                        "payee": subscription["payee"],
                        "description": (
                            f"The latest recurring charge for {subscription['payee']} "
                            "differs substantially from its prior charges."
                        ),
                        "values": {
                            "previous_median_amount": median_baseline,
                            "latest_amount": latest_amount,
                            "change_percentage": round(
                                (latest_amount - median_baseline) / median_baseline * 100,
                                2,
                            ),
                            "latest_payment_date": subscription["latest_payment_date"],
                        },
                    }
                )

        if (
            previous_payees is not None
            and subscription["classification"] == "probable_subscription"
            and subscription["payee"].casefold() not in previous_payees
        ):
            alerts.append(
                {
                    "alert_type": "new_subscription",
                    "payee": subscription["payee"],
                    "description": (
                        f"{subscription['payee']} now has a probable monthly "
                        "subscription-like payment pattern."
                    ),
                    "values": {
                        "latest_monthly_charge": subscription["latest_monthly_charge"],
                        "first_payment_date": subscription["first_date"],
                        "occurrences": subscription["occurrences"],
                    },
                }
            )

    leakage_percentage = salary_leakage.get("leakage_percentage")
    if (
        leakage_percentage is not None
        and leakage_percentage >= high_leakage_threshold
    ):
        alerts.append(
            {
                "alert_type": "high_recurring_expense_percentage",
                "payee": "all recurring payments",
                "description": (
                    f"Recurring payments consume {leakage_percentage:.2f}% "
                    "of the estimated monthly salary."
                ),
                "values": {
                    "leakage_percentage": leakage_percentage,
                    "monthly_salary": salary_leakage["monthly_salary"],
                    "monthly_recurring_expenses": salary_leakage[
                        "monthly_recurring_expenses"
                    ],
                    "threshold_percentage": high_leakage_threshold,
                },
            }
        )

    return alerts