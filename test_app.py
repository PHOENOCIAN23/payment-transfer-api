"""
Test Suite for Payment Transfer API
====================================
Covers: account CRUD, transfers, idempotency, reversals,
validation, edge cases, and audit logging.
"""

import pytest
import json
import uuid
from app import app, db, Account, Transaction, AuditLog


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def client():
    """Create test client with fresh in-memory database."""
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
    app.config["TESTING"] = True
    app.config["API_KEY"] = "test-key"

    with app.test_client() as client:
        with app.app_context():
            db.create_all()
        yield client
        with app.app_context():
            db.drop_all()


@pytest.fixture
def auth_headers():
    return {"X-API-Key": "test-key", "Content-Type": "application/json"}


@pytest.fixture
def two_accounts(client, auth_headers):
    """Create two funded accounts for transfer tests."""
    acc1 = client.post("/api/v1/accounts", headers=auth_headers,
                       json={"holder_name": "Alice Okoro", "initial_balance": "50000"})
    acc2 = client.post("/api/v1/accounts", headers=auth_headers,
                       json={"holder_name": "Bob Adeyemi", "initial_balance": "30000"})
    return json.loads(acc1.data)["data"], json.loads(acc2.data)["data"]


# =============================================================================
# Health Check
# =============================================================================

class TestHealthCheck:
    def test_health_returns_200(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data["status"] == "healthy"


# =============================================================================
# Authentication
# =============================================================================

class TestAuthentication:
    def test_missing_api_key_returns_401(self, client):
        resp = client.get("/api/v1/accounts")
        assert resp.status_code == 401

    def test_invalid_api_key_returns_401(self, client):
        resp = client.get("/api/v1/accounts", headers={"X-API-Key": "wrong-key"})
        assert resp.status_code == 401

    def test_valid_api_key_succeeds(self, client, auth_headers):
        resp = client.get("/api/v1/accounts", headers=auth_headers)
        assert resp.status_code == 200


# =============================================================================
# Account Tests
# =============================================================================

class TestAccounts:
    def test_create_account(self, client, auth_headers):
        resp = client.post("/api/v1/accounts", headers=auth_headers,
                           json={"holder_name": "Test User", "initial_balance": "1000"})
        assert resp.status_code == 201
        data = json.loads(resp.data)["data"]
        assert data["holder_name"] == "Test User"
        assert data["balance"] == "1000.00"
        assert len(data["account_number"]) == 10

    def test_create_account_zero_balance(self, client, auth_headers):
        resp = client.post("/api/v1/accounts", headers=auth_headers,
                           json={"holder_name": "Zero Balance"})
        assert resp.status_code == 201
        data = json.loads(resp.data)["data"]
        assert data["balance"] == "0.00"

    def test_create_account_missing_name(self, client, auth_headers):
        resp = client.post("/api/v1/accounts", headers=auth_headers, json={})
        assert resp.status_code == 400

    def test_create_account_short_name(self, client, auth_headers):
        resp = client.post("/api/v1/accounts", headers=auth_headers,
                           json={"holder_name": "A"})
        assert resp.status_code == 400

    def test_list_accounts_pagination(self, client, auth_headers):
        # Create 3 accounts
        for i in range(3):
            client.post("/api/v1/accounts", headers=auth_headers,
                        json={"holder_name": f"User {i}"})

        resp = client.get("/api/v1/accounts?page=1&per_page=2", headers=auth_headers)
        data = json.loads(resp.data)
        assert len(data["data"]) == 2
        assert data["meta"]["total"] == 3
        assert data["meta"]["pages"] == 2

    def test_get_account_by_id(self, client, auth_headers):
        create_resp = client.post("/api/v1/accounts", headers=auth_headers,
                                  json={"holder_name": "Fetch Me"})
        account_id = json.loads(create_resp.data)["data"]["id"]

        resp = client.get(f"/api/v1/accounts/{account_id}", headers=auth_headers)
        assert resp.status_code == 200
        assert json.loads(resp.data)["data"]["holder_name"] == "Fetch Me"

    def test_get_nonexistent_account(self, client, auth_headers):
        resp = client.get("/api/v1/accounts/nonexistent-id", headers=auth_headers)
        assert resp.status_code == 404

    def test_get_balance(self, client, auth_headers):
        create_resp = client.post("/api/v1/accounts", headers=auth_headers,
                                  json={"holder_name": "Balance Check", "initial_balance": "5000.50"})
        account_id = json.loads(create_resp.data)["data"]["id"]

        resp = client.get(f"/api/v1/accounts/{account_id}/balance", headers=auth_headers)
        data = json.loads(resp.data)["data"]
        assert data["balance"] == "5000.50"
        assert data["currency"] == "NGN"


# =============================================================================
# Transfer Tests
# =============================================================================

class TestTransfers:
    def test_successful_transfer(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "10000",
            "idempotency_key": str(uuid.uuid4()),
            "description": "Test transfer",
        })
        assert resp.status_code == 201
        data = json.loads(resp.data)["data"]
        assert data["status"] == "completed"
        assert data["amount"] == "10000.00"

        # Verify balances
        src_bal = json.loads(client.get(f"/api/v1/accounts/{src['id']}/balance",
                                        headers=auth_headers).data)["data"]["balance"]
        dst_bal = json.loads(client.get(f"/api/v1/accounts/{dst['id']}/balance",
                                        headers=auth_headers).data)["data"]["balance"]
        assert src_bal == "40000.00"
        assert dst_bal == "40000.00"

    def test_insufficient_funds(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "999999",
            "idempotency_key": str(uuid.uuid4()),
        })
        assert resp.status_code == 422
        data = json.loads(resp.data)["data"]
        assert data["status"] == "failed"

    def test_idempotency_prevents_duplicate(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        key = str(uuid.uuid4())
        payload = {
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "1000",
            "idempotency_key": key,
        }

        resp1 = client.post("/api/v1/transfers", headers=auth_headers, json=payload)
        resp2 = client.post("/api/v1/transfers", headers=auth_headers, json=payload)

        assert resp1.status_code == 201
        assert resp2.status_code == 200  # Idempotent return

        # Balance should only reflect ONE transfer
        src_bal = json.loads(client.get(f"/api/v1/accounts/{src['id']}/balance",
                                        headers=auth_headers).data)["data"]["balance"]
        assert src_bal == "49000.00"

    def test_self_transfer_rejected(self, client, auth_headers, two_accounts):
        src, _ = two_accounts
        resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": src["id"],
            "amount": "100",
            "idempotency_key": str(uuid.uuid4()),
        })
        assert resp.status_code == 400

    def test_negative_amount_rejected(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "-500",
            "idempotency_key": str(uuid.uuid4()),
        })
        assert resp.status_code == 400

    def test_zero_amount_rejected(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "0",
            "idempotency_key": str(uuid.uuid4()),
        })
        assert resp.status_code == 400

    def test_missing_fields_rejected(self, client, auth_headers):
        resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "amount": "100",
        })
        assert resp.status_code == 400
        assert "Missing required fields" in json.loads(resp.data)["message"]

    def test_nonexistent_source_account(self, client, auth_headers, two_accounts):
        _, dst = two_accounts
        resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": "fake-id",
            "destination_account_id": dst["id"],
            "amount": "100",
            "idempotency_key": str(uuid.uuid4()),
        })
        assert resp.status_code == 404

    def test_get_transfer_by_id(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        create_resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "500",
            "idempotency_key": str(uuid.uuid4()),
        })
        txn_id = json.loads(create_resp.data)["data"]["id"]

        resp = client.get(f"/api/v1/transfers/{txn_id}", headers=auth_headers)
        assert resp.status_code == 200

    def test_list_transfers_with_filters(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        # Create a successful and a failed transfer
        client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"], "destination_account_id": dst["id"],
            "amount": "100", "idempotency_key": str(uuid.uuid4()),
        })
        client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"], "destination_account_id": dst["id"],
            "amount": "999999", "idempotency_key": str(uuid.uuid4()),
        })

        # Filter by status
        resp = client.get("/api/v1/transfers?status=completed", headers=auth_headers)
        data = json.loads(resp.data)
        assert all(t["status"] == "completed" for t in data["data"])

        # Filter by account
        resp = client.get(f"/api/v1/transfers?account_id={src['id']}", headers=auth_headers)
        data = json.loads(resp.data)
        assert len(data["data"]) == 2

    def test_decimal_precision(self, client, auth_headers, two_accounts):
        """Ensure money calculations don't lose precision."""
        src, dst = two_accounts
        # Transfer 0.10 three times
        for _ in range(3):
            client.post("/api/v1/transfers", headers=auth_headers, json={
                "source_account_id": src["id"],
                "destination_account_id": dst["id"],
                "amount": "0.10",
                "idempotency_key": str(uuid.uuid4()),
            })

        src_bal = json.loads(client.get(f"/api/v1/accounts/{src['id']}/balance",
                                        headers=auth_headers).data)["data"]["balance"]
        assert src_bal == "49999.70"


# =============================================================================
# Reversal Tests
# =============================================================================

class TestReversals:
    def test_successful_reversal(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        # Create transfer
        create_resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "5000",
            "idempotency_key": str(uuid.uuid4()),
        })
        txn_id = json.loads(create_resp.data)["data"]["id"]

        # Reverse it
        resp = client.post(f"/api/v1/transfers/{txn_id}/reverse", headers=auth_headers)
        assert resp.status_code == 200
        data = json.loads(resp.data)["data"]
        assert data["status"] == "reversed"
        assert data["reversed_at"] is not None

        # Balances should be back to original
        src_bal = json.loads(client.get(f"/api/v1/accounts/{src['id']}/balance",
                                        headers=auth_headers).data)["data"]["balance"]
        dst_bal = json.loads(client.get(f"/api/v1/accounts/{dst['id']}/balance",
                                        headers=auth_headers).data)["data"]["balance"]
        assert src_bal == "50000.00"
        assert dst_bal == "30000.00"

    def test_cannot_reverse_failed_transaction(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        create_resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "999999",
            "idempotency_key": str(uuid.uuid4()),
        })
        txn_id = json.loads(create_resp.data)["data"]["id"]

        resp = client.post(f"/api/v1/transfers/{txn_id}/reverse", headers=auth_headers)
        assert resp.status_code == 400

    def test_cannot_reverse_twice(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        create_resp = client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "1000",
            "idempotency_key": str(uuid.uuid4()),
        })
        txn_id = json.loads(create_resp.data)["data"]["id"]

        client.post(f"/api/v1/transfers/{txn_id}/reverse", headers=auth_headers)
        resp = client.post(f"/api/v1/transfers/{txn_id}/reverse", headers=auth_headers)
        assert resp.status_code == 409


# =============================================================================
# Audit Log Tests
# =============================================================================

class TestAuditLogs:
    def test_account_creation_logged(self, client, auth_headers):
        client.post("/api/v1/accounts", headers=auth_headers,
                     json={"holder_name": "Audit Test"})

        resp = client.get("/api/v1/audit-logs", headers=auth_headers)
        logs = json.loads(resp.data)["data"]
        assert any(log["action"] == "ACCOUNT_CREATED" for log in logs)

    def test_transfer_logged(self, client, auth_headers, two_accounts):
        src, dst = two_accounts
        client.post("/api/v1/transfers", headers=auth_headers, json={
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": "100",
            "idempotency_key": str(uuid.uuid4()),
        })

        resp = client.get("/api/v1/audit-logs", headers=auth_headers)
        logs = json.loads(resp.data)["data"]
        assert any(log["action"] == "TRANSFER_COMPLETED" for log in logs)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
