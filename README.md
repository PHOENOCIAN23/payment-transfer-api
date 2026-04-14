# Payment Transfer API

A production-grade REST API for secure account-to-account transfers, built with Flask and SQLAlchemy. Demonstrates financial system reliability patterns including idempotency, atomic transactions, and comprehensive audit logging.

## Features

- **Account Management** — Create accounts, check balances, list with pagination
- **Secure Transfers** — Atomic balance updates with rollback on failure
- **Idempotency** — Duplicate transfer requests safely return the original result
- **Transaction Reversals** — Compensating transactions with proper validation
- **Decimal Precision** — All monetary values stored as integer cents to avoid floating-point errors
- **Audit Logging** — Every action recorded with timestamps and IP addresses
- **API Key Authentication** — Simple but effective request authentication
- **Input Validation** — Amount limits, self-transfer prevention, inactive account checks

## Tech Stack

- **Python 3.10+** / **Flask** — Web framework
- **SQLAlchemy** — ORM with SQLite (swap to PostgreSQL for production)
- **Pytest** — 25+ tests covering all endpoints and edge cases

## Quick Start

```bash
# Clone and set up
git clone https://github.com/yourusername/payment-transfer-api.git
cd payment-transfer-api
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt

# Run the server
python app.py

# Run tests
pytest test_app.py -v
```

## API Reference

All endpoints require the `X-API-Key` header.

### Accounts

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/accounts` | Create account |
| `GET` | `/api/v1/accounts` | List accounts (paginated) |
| `GET` | `/api/v1/accounts/:id` | Get account details |
| `GET` | `/api/v1/accounts/:id/balance` | Get account balance |

### Transfers

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/transfers` | Execute transfer |
| `GET` | `/api/v1/transfers` | List transfers (filterable) |
| `GET` | `/api/v1/transfers/:id` | Get transfer details |
| `POST` | `/api/v1/transfers/:id/reverse` | Reverse a transfer |

### Other

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/health` | Health check |
| `GET` | `/api/v1/audit-logs` | View audit trail |

## Example Usage

```bash
# Create accounts
curl -X POST http://localhost:5000/api/v1/accounts \
  -H "X-API-Key: dev-api-key-change-in-production" \
  -H "Content-Type: application/json" \
  -d '{"holder_name": "Alice Okoro", "initial_balance": "50000"}'

# Make a transfer
curl -X POST http://localhost:5000/api/v1/transfers \
  -H "X-API-Key: dev-api-key-change-in-production" \
  -H "Content-Type: application/json" \
  -d '{
    "source_account_id": "<SOURCE_ID>",
    "destination_account_id": "<DEST_ID>",
    "amount": "15000",
    "idempotency_key": "unique-key-123",
    "description": "Rent payment"
  }'
```

## Design Decisions

- **Integer cents storage**: Balances are stored as `BigInteger` cents (e.g., ₦50,000 = 5000000 cents) to eliminate floating-point rounding errors common in financial applications.
- **Idempotency keys**: Every transfer requires a unique key. Retrying with the same key returns the original result without re-executing — critical for unreliable networks.
- **Ordered locking**: Accounts are fetched in sorted ID order to prevent deadlocks in concurrent environments.
- **Compensating transactions**: Reversals don't delete history — they create inverse operations, preserving the full audit trail.

## Testing

```bash
pytest test_app.py -v
```

The test suite covers:
- Authentication (valid/invalid/missing API keys)
- Account CRUD and validation
- Successful transfers with balance verification
- Insufficient funds handling
- Idempotency (duplicate request protection)
- Self-transfer prevention
- Decimal precision across multiple operations
- Transaction reversals and double-reversal prevention
- Audit log creation

## License

MIT
