from __future__ import annotations

from io import BytesIO, StringIO
import sqlite3

import pandas as pd
import pytest

from backend.alerts import generate_alerts
from backend.database import (
    get_latest_alerts,
    get_latest_analysis,
    get_latest_subscriptions,
    get_latest_transactions,
    init_db,
    save_analysis,
)
from backend.detector import (
    TransactionDataError,
    detect_possible_duplicates,
    detect_price_increases,
    detect_recurring_payments,
    preprocess_transactions,
)
from backend.salary_analyzer import analyze_salary, calculate_salary_leakage
from backend.app import create_app


@pytest.fixture
def transactions() -> pd.DataFrame:
    return pd.DataFrame(
        [
            ("2025-01-05", "  STREAMING  SERVICE ", -10.0),
            ("2025-02-05", "Streaming Service", -10.0),
            ("2025-03-05", "streaming service", -12.0),
            ("2025-01-31", "ACME PAYROLL", 3000.0),
            ("2025-02-28", "Acme Payroll", 3000.0),
            ("2025-03-31", "ACME PAYROLL", 3100.0),
        ],
        columns=["Date", "Payee", "Amount"],
    )


def _csv_bytes(rows: str | None = None) -> bytes:
    if rows is None:
        rows = (
            "2025-01-05,Streaming Service,-10\n"
            "2025-02-05,Streaming Service,-10\n"
            "2025-03-05,Streaming Service,-12\n"
            "2025-01-31,Acme Payroll,3000\n"
            "2025-02-28,Acme Payroll,3000\n"
            "2025-03-31,Acme Payroll,3100\n"
            "2025-03-05,Streaming Service,-12\n"
        )
    return ("Date,Payee,Amount\n" + rows).encode("utf-8")


@pytest.fixture
def client(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "test.sqlite3"),
            "MAX_CONTENT_LENGTH": 1024,
        }
    )
    return app.test_client()


def test_preprocess_drops_invalid_rows_and_reports_duplicate_evidence() -> None:
    csv_data = StringIO(
        "Date,Payee,Amount\n"
        "2025-01-01,Store,-2.50\n"
        "2025-01-01, store ,-2.50\n"
        "not-a-date,Store,-3\n"
        "2025-01-02,Store,not-money\n"
        "2025-01-03,,5\n"
    )

    result = preprocess_transactions(csv_data)

    assert len(result) == 1
    assert result.iloc[0]["payee"] == "store"
    assert result.iloc[0]["amount"] == -2.5
    assert result.attrs["preprocessing"] == {
        "input_rows": 5,
        "output_rows": 1,
        "invalid_date_rows": 1,
        "missing_payee_rows": 1,
        "invalid_amount_rows": 1,
        "exact_duplicate_rows_removed": 1,
        "discarded_rows": 3,
    }
    assert result.attrs["exact_duplicate_groups"][0]["occurrences"] == 2
    assert len(detect_possible_duplicates(result)) == 1


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (StringIO("Date,Payee\n2025-01-01,Store\n"), "missing required column"),
        (StringIO(""), "Unable to read transaction CSV"),
        (StringIO("Date,Payee,Amount\n"), "no transaction rows"),
        (
            StringIO("Date,Payee,Amount\n2025-01-01,Store,not-money\n"),
            "no valid transactions",
        ),
    ],
)
def test_preprocess_validation_errors(source, message: str) -> None:
    with pytest.raises(TransactionDataError, match=message):
        preprocess_transactions(source)


def test_preprocess_supports_currency_and_parenthesized_amounts() -> None:
    result = preprocess_transactions(
        pd.DataFrame(
            {
                "Date": ["2025-01-01", "2025-01-02"],
                "Payee": ["Store", "Store"],
                "Amount": ["$1,234.50", "(€12.25)"],
            }
        )
    )
    assert result["amount"].tolist() == [1234.5, -12.25]


def test_detect_recurring_payments_and_estimated_costs(transactions) -> None:
    recurring = detect_recurring_payments(preprocess_transactions(transactions))

    assert len(recurring) == 1
    item = recurring[0]
    assert item["payee"] == "streaming service"
    assert item["interval_days"] == [31, 28]
    assert item["amounts"] == [10.0, 10.0, 12.0]
    assert item["latest_monthly_charge"] == 12.0
    assert item["estimated_yearly_cost"] == 144.0
    assert item["average_historical_charge"] == pytest.approx(10.67, abs=0.01)
    assert item["next_payment_estimate"] == "2025-04-04"
    assert item["prediction_is_estimate"] is True
    assert item["classification"] == "probable_subscription"


def test_recurring_detector_excludes_credits_and_nonmonthly_payments() -> None:
    data = pd.DataFrame(
        [
            ("2025-01-01", "Refund Service", 10),
            ("2025-02-01", "Refund Service", 10),
            ("2025-03-01", "Refund Service", 10),
            ("2025-01-01", "One Off Store", -5),
            ("2025-01-03", "One Off Store", -5),
            ("2025-01-10", "One Off Store", -5),
        ],
        columns=["Date", "Payee", "Amount"],
    )
    assert detect_recurring_payments(data) == []


def test_price_increase_detection_and_alert() -> None:
    recurring = detect_recurring_payments(
        pd.DataFrame(
            [
                ("2025-01-01", "Streaming", -10),
                ("2025-02-01", "Streaming", -10),
                ("2025-03-01", "Streaming", -12),
            ],
            columns=["Date", "Payee", "Amount"],
        )
    )
    increases = detect_price_increases(recurring)
    assert len(increases) == 1
    assert increases[0]["previous_amount"] == 10
    assert increases[0]["latest_amount"] == 12
    assert increases[0]["increase_percentage"] == 20
    alerts = generate_alerts(recurring, calculate_salary_leakage(100, 40))
    assert {alert["alert_type"] for alert in alerts} == {
        "price_increase",
        "unusual_recurring_amount",
        "high_recurring_expense_percentage",
    }


def test_new_subscription_alert_requires_prior_analysis(transactions) -> None:
    recurring = detect_recurring_payments(transactions)
    leakage = calculate_salary_leakage(3000, 12)
    first_analysis_alerts = generate_alerts(recurring, leakage)
    assert "new_subscription" not in {
        alert["alert_type"] for alert in first_analysis_alerts
    }

    next_analysis_alerts = generate_alerts(
        recurring,
        leakage,
        previous_subscription_payees=["another service"],
    )
    assert "new_subscription" in {
        alert["alert_type"] for alert in next_analysis_alerts
    }


def test_salary_detection_configuration_and_missing_months() -> None:
    data = pd.DataFrame(
        [
            ("2025-01-31", "Employer", 3000),
            ("2025-02-28", "Employer", 3000),
            ("2025-04-01", "Employer", 3200),
            ("2025-01-15", "Refund", 200),
        ],
        columns=["Date", "Payee", "Amount"],
    )
    automatic = analyze_salary(data)
    assert automatic["salary_payees"] == ["employer"]
    assert automatic["monthly_salary"] == 3000
    assert automatic["missing_salary_months"] == ["2025-03"]
    assert automatic["detection_method"] == "recurring_credit_pattern"

    configured = analyze_salary(data, salary_payees=["Employer"])
    assert configured["user_confirmed"] is True
    assert configured["salary_payees"] == ["employer"]


def test_salary_leakage_handles_missing_or_zero_salary() -> None:
    no_salary = calculate_salary_leakage(0, 100)
    assert no_salary["leakage_percentage"] is None
    assert no_salary["remaining_salary"] is None
    valid_salary = calculate_salary_leakage(2000, 500)
    assert valid_salary["leakage_percentage"] == 25
    assert valid_salary["remaining_salary"] == 1500


def test_duplicate_candidates_are_reported_but_not_removed() -> None:
    data = pd.DataFrame(
        [
            ("2025-01-01", "Store", -5),
            ("2025-01-02", "Store", -5),
            ("2025-02-01", "Other", -2),
        ],
        columns=["Date", "Payee", "Amount"],
    )
    cleaned = preprocess_transactions(data)
    assert len(cleaned) == 3
    candidates = detect_possible_duplicates(cleaned)
    assert candidates[0]["duplicate_type"] == "possible"
    assert candidates[0]["occurrences"] == 2


def test_database_initialization_and_round_trip(tmp_path) -> None:
    database_path = tmp_path / "fresh" / "analysis.sqlite3"
    init_db(database_path)
    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {"analysis_sessions", "subscriptions", "alerts", "transactions"} <= tables

    session = save_analysis(
        {"monthly_salary": 1000},
        [{"payee": "service", "latest_monthly_charge": 10}],
        [{"alert_type": "test", "payee": "service", "description": "test"}],
        [{"date": "2025-01-01", "payee": "service", "amount": -10}],
        database_path,
    )
    assert get_latest_analysis(database_path)["analysis_id"] == session["analysis_id"]
    assert get_latest_subscriptions(database_path)[0]["payee"] == "service"
    assert get_latest_alerts(database_path)[0]["alert_type"] == "test"
    assert get_latest_transactions(database_path)[0]["amount"] == -10


def test_root_health_and_get_endpoints_require_analysis(client) -> None:
    assert client.get("/").status_code == 200
    assert client.get("/health").get_json()["data"]["healthy"] is True
    for path in ("/subscriptions", "/analytics", "/alerts", "/timeline"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.get_json()["status"] == "error"


def test_upload_runs_full_analysis_and_get_endpoints(client) -> None:
    response = client.post(
        "/analyze",
        data={"file": (BytesIO(_csv_bytes()), "statement.CSV")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    result = response.get_json()
    assert result["status"] == "success"
    assert result["data"]["analytics"]["monthly_salary"] == 3000
    assert result["data"]["analytics"]["monthly_recurring_expenses"] == 12
    assert result["data"]["analytics"]["yearly_recurring_expenses"] == 144
    assert result["data"]["preprocessing"]["exact_duplicate_rows_removed"] == 1
    assert "price_increase" in {
        alert["alert_type"] for alert in result["data"]["alerts"]
    }
    assert "possible_duplicate" in {
        alert["alert_type"] for alert in result["data"]["alerts"]
    }

    for path in ("/subscriptions", "/analytics", "/alerts", "/timeline"):
        get_response = client.get(path)
        assert get_response.status_code == 200
        assert get_response.get_json()["status"] == "success"
    timeline = client.get("/timeline").get_json()["data"]
    assert timeline["transactions"]
    assert timeline["upcoming_payments"][0]["is_estimate"] is True


def test_upload_can_confirm_salary_payee_and_cors(client) -> None:
    response = client.post(
        "/analyze",
        data={
            "salary_payees": "Acme Payroll",
            "file": (BytesIO(_csv_bytes()), "statement.csv"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert response.get_json()["data"]["salary"]["user_confirmed"] is True
    cors_response = client.get(
        "/health",
        headers={"Origin": "http://localhost:5173"},
    )
    assert cors_response.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"


@pytest.mark.parametrize(
    ("filename", "content", "expected_status", "error_code"),
    [
        ("statement.txt", _csv_bytes(), 400, "unsupported_file_type"),
        ("statement.csv", b"", 400, "invalid_csv"),
        (
            "statement.csv",
            b"Date,Payee\n2025-01-01,Store\n",
            400,
            "invalid_csv",
        ),
        (
            "statement.csv",
            b"Date,Payee,Amount\n2025-01-01,Store,-1,extra\n",
            400,
            "invalid_csv",
        ),
    ],
)
def test_upload_validation_errors(client, filename, content, expected_status, error_code):
    response = client.post(
        "/analyze",
        data={"file": (BytesIO(content), filename)},
        content_type="multipart/form-data",
    )
    assert response.status_code == expected_status
    assert response.get_json()["error"]["code"] == error_code


def test_upload_requires_file_and_respects_size_limit(client) -> None:
    assert client.post("/analyze").get_json()["error"]["code"] == "file_required"
    too_large = client.post(
        "/analyze",
        data={"file": (BytesIO(b"x" * 2048), "large.csv")},
        content_type="multipart/form-data",
    )
    assert too_large.status_code == 413
    assert too_large.get_json()["status"] == "error"
