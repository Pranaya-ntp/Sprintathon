"""Flask application and REST API for LeakLens."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Optional

from flask import Flask, jsonify, request
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

from .alerts import generate_alerts
from .database import (
    get_latest_alerts,
    get_latest_analysis,
    get_latest_subscriptions,
    get_latest_transactions,
    init_db,
    save_analysis,
)
from .detector import (
    TransactionDataError,
    detect_possible_duplicates,
    detect_recurring_payments,
    preprocess_transactions,
)
from .salary_analyzer import analyze_salary, calculate_salary_leakage


DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _response(
    status: str,
    message: str,
    data: Optional[dict[str, Any]] = None,
    *,
    error_code: Optional[str] = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": status, "message": message, "data": data}
    if error_code:
        result["error"] = {"code": error_code}
    return result


def _parse_salary_payees(raw_value: Optional[str]) -> Optional[list[str]]:
    if raw_value is None:
        return None
    value = raw_value.strip()
    if not value:
        return None
    if value.startswith("["):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError as exc:
            raise TransactionDataError(
                "salary_payees must be a comma-separated list or a JSON string array."
            ) from exc
        if not isinstance(decoded, list) or not all(
            isinstance(payee, str) for payee in decoded
        ):
            raise TransactionDataError("salary_payees JSON must be an array of strings.")
        return decoded
    return [payee.strip() for payee in value.split(",") if payee.strip()]


def create_app(test_config: Optional[dict[str, Any]] = None) -> Flask:
    """Create and configure the Flask application."""
    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=os.environ.get(
            "LEAKLENS_DATABASE",
            str(Path(__file__).with_name("leaklens.sqlite3")),
        ),
        CORS_ORIGINS=[
            origin.strip()
            for origin in os.environ.get(
                "LEAKLENS_CORS_ORIGINS",
                "http://localhost:3000,http://127.0.0.1:3000,"
                "http://localhost:5173,http://127.0.0.1:5173",
            ).split(",")
            if origin.strip()
        ],
        MAX_CONTENT_LENGTH=DEFAULT_MAX_UPLOAD_BYTES,
        RECURRING_MIN_INTERVAL_DAYS=25,
        RECURRING_MAX_INTERVAL_DAYS=35,
        HIGH_LEAKAGE_THRESHOLD=30.0,
    )
    if test_config:
        app.config.update(test_config)
    CORS(app, origins=app.config["CORS_ORIGINS"])
    app.logger.setLevel(logging.INFO)
    init_db(app.config["DATABASE"])

    def api_error(message: str, code: str, http_status: int):
        return jsonify(_response("error", message, error_code=code)), http_status

    def latest_analysis_or_error():
        latest = get_latest_analysis(app.config["DATABASE"])
        if latest is None:
            return None, api_error(
                "Upload and analyze a CSV before requesting results.",
                "analysis_not_found",
                404,
            )
        return latest, None

    @app.get("/")
    def index():
        return jsonify(
            _response(
                "success",
                "LeakLens backend is running.",
                {"application": "LeakLens", "api_version": "1.0"},
            )
        )

    @app.get("/health")
    def health():
        get_latest_analysis(app.config["DATABASE"])
        return jsonify(
            _response("success", "Backend and database are healthy.", {"healthy": True})
        )

    @app.post("/analyze")
    def analyze():
        uploaded_file = request.files.get("file")
        if uploaded_file is None:
            return api_error("A CSV file is required in the 'file' field.", "file_required", 400)
        if not uploaded_file.filename:
            return api_error("The uploaded file must have a filename.", "filename_required", 400)
        if Path(uploaded_file.filename).suffix.casefold() != ".csv":
            return api_error("Only .csv files are supported.", "unsupported_file_type", 400)

        try:
            transactions = preprocess_transactions(uploaded_file.stream)
            salary_payees = _parse_salary_payees(request.form.get("salary_payees"))
        except TransactionDataError as exc:
            return api_error(str(exc), "invalid_csv", 400)

        subscriptions = detect_recurring_payments(
            transactions,
            min_interval_days=app.config["RECURRING_MIN_INTERVAL_DAYS"],
            max_interval_days=app.config["RECURRING_MAX_INTERVAL_DAYS"],
        )
        salary = analyze_salary(transactions, salary_payees=salary_payees)
        monthly_recurring_expenses = round(
            sum(float(item["latest_monthly_charge"]) for item in subscriptions), 2
        )
        yearly_recurring_expenses = round(
            sum(float(item["estimated_yearly_cost"]) for item in subscriptions), 2
        )
        leakage = calculate_salary_leakage(
            salary["monthly_salary"],
            monthly_recurring_expenses,
        )
        duplicate_candidates = detect_possible_duplicates(transactions)

        previous_analysis = get_latest_analysis(app.config["DATABASE"])
        previous_subscriptions = (
            [
                str(item["payee"])
                for item in get_latest_subscriptions(app.config["DATABASE"])
            ]
            if previous_analysis is not None
            else None
        )
        alerts = generate_alerts(
            subscriptions,
            leakage,
            duplicate_candidates=duplicate_candidates,
            previous_subscription_payees=previous_subscriptions,
            high_leakage_threshold=app.config["HIGH_LEAKAGE_THRESHOLD"],
        )

        transaction_records = [
            {
                "date": row.date.date().isoformat(),
                "payee": str(row.payee),
                "amount": float(row.amount),
            }
            for row in transactions.itertuples(index=False)
        ]
        analytics = {
            "salary": salary,
            "salary_leakage": leakage,
            "monthly_recurring_expenses": monthly_recurring_expenses,
            "yearly_recurring_expenses": yearly_recurring_expenses,
            "subscription_count": len(subscriptions),
            "transaction_count": len(transactions),
            "debit_transaction_count": int(transactions["amount"].lt(0).sum()),
            "credit_transaction_count": int(transactions["amount"].gt(0).sum()),
            "preprocessing": transactions.attrs.get("preprocessing", {}),
        }
        session = save_analysis(
            analytics,
            subscriptions,
            alerts,
            transaction_records,
            app.config["DATABASE"],
        )
        dates = [record["date"] for record in transaction_records]
        data = {
            **session,
            "transaction_count": len(transaction_records),
            "date_range": {"start": min(dates), "end": max(dates)},
            "preprocessing": analytics["preprocessing"],
            "subscriptions": subscriptions,
            "salary": salary,
            "analytics": leakage
            | {
                "monthly_recurring_expenses": monthly_recurring_expenses,
                "yearly_recurring_expenses": yearly_recurring_expenses,
                "subscription_count": len(subscriptions),
                "debit_transaction_count": analytics["debit_transaction_count"],
                "credit_transaction_count": analytics["credit_transaction_count"],
            },
            "alerts": alerts,
            "timeline": {
                "transactions": transaction_records,
                "upcoming_payments": [
                    {
                        "payee": item["payee"],
                        "amount": item["latest_monthly_charge"],
                        "estimated_date": item["next_payment_estimate"],
                        "is_estimate": True,
                    }
                    for item in subscriptions
                ],
            },
        }
        return jsonify(_response("success", "CSV analysis completed.", data)), 200

    @app.get("/subscriptions")
    def subscriptions():
        latest, error = latest_analysis_or_error()
        if error:
            return error
        return jsonify(
            _response(
                "success",
                "Latest detected recurring payments.",
                {
                    "analysis_id": latest["analysis_id"],
                    "subscriptions": get_latest_subscriptions(app.config["DATABASE"]),
                },
            )
        )

    @app.get("/analytics")
    def analytics():
        latest, error = latest_analysis_or_error()
        if error:
            return error
        return jsonify(
            _response(
                "success",
                "Latest salary and subscription analytics.",
                {
                    "analysis_id": latest["analysis_id"],
                    "created_at": latest["created_at"],
                    **latest["analytics"],
                },
            )
        )

    @app.get("/alerts")
    def alerts():
        latest, error = latest_analysis_or_error()
        if error:
            return error
        return jsonify(
            _response(
                "success",
                "Latest analysis alerts.",
                {
                    "analysis_id": latest["analysis_id"],
                    "alerts": get_latest_alerts(app.config["DATABASE"]),
                },
            )
        )

    @app.get("/timeline")
    def timeline():
        latest, error = latest_analysis_or_error()
        if error:
            return error
        subscriptions_data = get_latest_subscriptions(app.config["DATABASE"])
        upcoming = [
            {
                "payee": item["payee"],
                "amount": item["latest_monthly_charge"],
                "estimated_date": item["next_payment_estimate"],
                "is_estimate": True,
            }
            for item in subscriptions_data
        ]
        return jsonify(
            _response(
                "success",
                "Latest transaction timeline and estimated upcoming payments.",
                {
                    "analysis_id": latest["analysis_id"],
                    "transactions": get_latest_transactions(app.config["DATABASE"]),
                    "upcoming_payments": upcoming,
                },
            )
        )

    @app.errorhandler(HTTPException)
    def handle_http_error(error: HTTPException):
        code = error.name.lower().replace(" ", "_")
        return api_error(error.description, code, error.code or 500)

    @app.errorhandler(Exception)
    def handle_unexpected_error(error: Exception):
        app.logger.exception("Unhandled LeakLens request error: %s", error)
        return api_error(
            "An internal server error occurred.",
            "internal_server_error",
            500,
        )

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)