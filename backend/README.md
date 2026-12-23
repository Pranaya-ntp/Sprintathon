# LeakLens backend

LeakLens analyzes a bank statement CSV to find recurring debit patterns,
estimate subscription costs, identify price increases and possible duplicate
charges, and compare recurring expenses with salary credits. A detected
pattern is an estimate based on transaction history; it does not verify an
autopay mandate.

## Setup (Windows PowerShell)

Use Python 3.10 or newer. From the repository root:

```powershell
py -3 -m venv backend\venv
.\backend\venv\Scripts\Activate.ps1
python -m pip install -r backend\requirements.txt
```

Start Flask from the repository root:

```powershell
python -m backend.app
```

The API listens on `http://127.0.0.1:5000`. It creates
`backend\leaklens.sqlite3` on first run. Set `LEAKLENS_DATABASE` to use another
SQLite path. CORS allows the common local React ports (3000 and 5173); set
`LEAKLENS_CORS_ORIGINS` to a comma-separated list of trusted origins when
deploying.

## CSV format and processing

Upload a `.csv` file with case-insensitive `Date`, `Payee`, and `Amount`
columns. Dates must be parseable by pandas. Amounts may be numeric or common
currency strings such as `$1,234.50` and `(€12.25)`. The amount sign convention
is **negative for debit/expense transactions and positive for credits**.

```csv
Date,Payee,Amount
2025-01-05,StreamCo,-10.00
2025-02-05,StreamCo,-10.00
2025-03-05,StreamCo,-12.00
2025-01-31,Example Employer,3000.00
```

Payees are Unicode-normalized, whitespace-normalized, and case-insensitive.
Rows with missing or invalid values are discarded and counted in the
preprocessing report. Exact normalized duplicates are removed from analysis
but retained as duplicate-alert evidence. Transactions near-duplicated by
payee, signed amount, and date (within one day) are only flagged, never
automatically deleted. Files are processed in memory, are limited to 10 MiB,
and are not saved to the uploads folder.

Recurring detection requires at least three consecutive debit transactions
for one normalized payee with every gap between 25 and 35 days by default.
Call `detect_recurring_payments()` directly or adjust
`RECURRING_MIN_INTERVAL_DAYS` and `RECURRING_MAX_INTERVAL_DAYS` in the Flask
app configuration. Stable charges and steadily increasing charges are labeled
probable subscription patterns; changing charges without a stable or
monotonically increasing pattern are labeled recurring payments. These
heuristics cannot reliably distinguish all ordinary purchases from
subscriptions.

Automatic salary detection requires at least three positive transactions for
the same payee at stable monthly or semi-monthly intervals. Refunds, transfers,
and investment credits are excluded. Detected salary remains marked
`potential`; the user can confirm/configure payees by sending the optional
`salary_payees` multipart field as a comma-separated string or JSON string
array, for example `Example Employer` or `["Example Employer"]`.

## REST API

All responses use this envelope:

```json
{
  "status": "success",
  "message": "Description",
  "data": {}
}
```

Errors use `status: "error"`, `data: null`, and an `error.code`. Invalid CSVs
return HTTP 400, an oversized upload returns 413, and result endpoints return
404 until an analysis has completed.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | Backend name and API version |
| GET | `/health` | Flask and SQLite health check |
| POST | `/analyze` | Multipart CSV upload; form file field must be named `file` |
| GET | `/subscriptions` | Latest recurring candidates and cost estimates |
| GET | `/analytics` | Latest salary totals and leakage analytics |
| GET | `/alerts` | Latest price, duplicate, unusual-charge, new-subscription, and leakage alerts |
| GET | `/timeline` | Latest cleaned transactions and estimated upcoming charges |

Example request using `curl.exe`:

```powershell
curl.exe -F "file=@statement.csv" -F "salary_payees=Example Employer" http://127.0.0.1:5000/analyze
```

Example analysis response (amounts and dates are illustrative):

```json
{
  "status": "success",
  "message": "CSV analysis completed.",
  "data": {
    "analysis_id": "generated-session-id",
    "transaction_count": 6,
    "subscriptions": [
      {
        "payee": "streamco",
        "occurrences": 3,
        "interval_days": [31, 28],
        "classification": "probable_subscription",
        "latest_monthly_charge": 12.0,
        "estimated_yearly_cost": 144.0,
        "next_payment_estimate": "2025-04-04",
        "prediction_is_estimate": true
      }
    ],
    "analytics": {
      "monthly_salary": 3000.0,
      "monthly_recurring_expenses": 12.0,
      "remaining_salary": 2988.0,
      "leakage_percentage": 0.4,
      "salary_available": true
    },
    "alerts": []
  }
}
```

The SQLite database stores analysis summaries, detected subscriptions, alerts,
and cleaned transaction dates/payees/amounts so GET endpoints can return the
latest analysis. It does not store the original CSV or bank-account identifiers.
The database is local financial data and is excluded from Git.

## Tests

Tests use synthetic data only. From the repository root:

```powershell
python -m pytest -q -p no:cacheprovider
```
