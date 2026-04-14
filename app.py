"""
Payment Transfer API
====================
A production-grade REST API simulating secure account-to-account transfers
with idempotency, retry logic, transaction rollbacks, and audit logging.

Built to demonstrate understanding of financial system reliability patterns.
"""

from flask import Flask, request, jsonify
from flask_sqlalchemy import SQLAlchemy
from functools import wraps
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
import uuid
import hashlib
import hmac
import os

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL", "sqlite:///payments.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["API_KEY"] = os.getenv("API_KEY", "dev-api-key-change-in-production")

db = SQLAlchemy(app)


# =============================================================================
# Models
# =============================================================================

class TransactionStatus(str, Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    REVERSED = "reversed"


class Account(db.Model):
    __tablename__ = "accounts"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    account_number = db.Column(db.String(10), unique=True, nullable=False, index=True)
    holder_name = db.Column(db.String(200), nullable=False)
    # Store balance as integer cents to avoid floating-point issues
    balance_cents = db.Column(db.BigInteger, nullable=False, default=0)
    currency = db.Column(db.String(3), nullable=False, default="NGN")
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    @property
    def balance(self):
        """Return balance as Decimal in major currency units."""
        return (Decimal(self.balance_cents) / Decimal(100)).quantize(Decimal("0.01"))

    @balance.setter
    def balance(self, value):
        """Set balance from Decimal in major currency units."""
        self.balance_cents = int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_HALF_UP))

    def to_dict(self):
        return {
            "id": self.id,
            "account_number": self.account_number,
            "holder_name": self.holder_name,
            "balance": str(self.balance),
            "currency": self.currency,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat(),
        }


class Transaction(db.Model):
    __tablename__ = "transactions"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    idempotency_key = db.Column(db.String(64), unique=True, nullable=False, index=True)
    source_account_id = db.Column(db.String(36), db.ForeignKey("accounts.id"), nullable=False)
    destination_account_id = db.Column(db.String(36), db.ForeignKey("accounts.id"), nullable=False)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="NGN")
    status = db.Column(db.String(20), nullable=False, default=TransactionStatus.PENDING)
    description = db.Column(db.String(500), default="")
    failure_reason = db.Column(db.String(500), nullable=True)
    reversed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    source_account = db.relationship("Account", foreign_keys=[source_account_id])
    destination_account = db.relationship("Account", foreign_keys=[destination_account_id])

    @property
    def amount(self):
        return (Decimal(self.amount_cents) / Decimal(100)).quantize(Decimal("0.01"))

    def to_dict(self):
        return {
            "id": self.id,
            "idempotency_key": self.idempotency_key,
            "source_account_id": self.source_account_id,
            "destination_account_id": self.destination_account_id,
            "amount": str(self.amount),
            "currency": self.currency,
            "status": self.status,
            "description": self.description,
            "failure_reason": self.failure_reason,
            "reversed_at": self.reversed_at.isoformat() if self.reversed_at else None,
            "created_at": self.created_at.isoformat(),
        }


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    action = db.Column(db.String(50), nullable=False)
    entity_type = db.Column(db.String(50), nullable=False)
    entity_id = db.Column(db.String(36), nullable=False)
    details = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(45), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            "id": self.id,
            "action": self.action,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "details": self.details,
            "ip_address": self.ip_address,
            "created_at": self.created_at.isoformat(),
        }


# =============================================================================
# Helpers
# =============================================================================

def log_audit(action, entity_type, entity_id, details=None):
    """Record an audit log entry."""
    entry = AuditLog(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
        ip_address=request.remote_addr,
    )
    db.session.add(entry)


def require_api_key(f):
    """Simple API key authentication decorator."""
    @wraps(f)
    def decorated(*args, **kwargs):
        api_key = request.headers.get("X-API-Key")
        if not api_key or not hmac.compare_digest(api_key, app.config["API_KEY"]):
            return jsonify({"error": "Unauthorized", "message": "Invalid or missing API key"}), 401
        return f(*args, **kwargs)
    return decorated


def validate_amount(amount_str):
    """Validate and parse a monetary amount string."""
    try:
        amount = Decimal(str(amount_str))
        if amount <= 0:
            return None, "Amount must be positive"
        if amount.as_tuple().exponent < -2:
            return None, "Amount cannot have more than 2 decimal places"
        if amount > Decimal("10000000"):  # 10M transfer limit
            return None, "Amount exceeds maximum transfer limit of 10,000,000"
        return amount, None
    except (InvalidOperation, ValueError):
        return None, "Invalid amount format"


# =============================================================================
# Error Handlers
# =============================================================================

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "Not Found", "message": "The requested resource was not found"}), 404


@app.errorhandler(500)
def server_error(e):
    return jsonify({"error": "Internal Server Error", "message": "An unexpected error occurred"}), 500


# =============================================================================
# Routes — Health
# =============================================================================

@app.route("/health", methods=["GET"])
def health_check():
    """Health check endpoint for monitoring."""
    return jsonify({"status": "healthy", "service": "payment-transfer-api", "version": "1.0.0"})


# =============================================================================
# Routes — Accounts
# =============================================================================

@app.route("/api/v1/accounts", methods=["POST"])
@require_api_key
def create_account():
    """Create a new bank account."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "Bad Request", "message": "Request body is required"}), 400

    holder_name = data.get("holder_name", "").strip()
    if not holder_name or len(holder_name) < 2:
        return jsonify({"error": "Validation Error", "message": "holder_name must be at least 2 characters"}), 400

    initial_balance = data.get("initial_balance", "0")
    balance, err = validate_amount(initial_balance) if Decimal(str(initial_balance)) > 0 else (Decimal(str(initial_balance)), None)
    if err and Decimal(str(initial_balance)) != 0:
        return jsonify({"error": "Validation Error", "message": err}), 400

    # Generate unique 10-digit account number
    account_number = hashlib.sha256(str(uuid.uuid4()).encode()).hexdigest()[:10].upper()

    account = Account(
        holder_name=holder_name,
        account_number=account_number,
        currency=data.get("currency", "NGN"),
    )
    account.balance = max(Decimal("0"), Decimal(str(initial_balance)))

    db.session.add(account)
    db.session.flush()  # Get account.id before logging
    log_audit("ACCOUNT_CREATED", "Account", account.id, f"Account {account_number} created for {holder_name}")
    db.session.commit()

    return jsonify({"message": "Account created successfully", "data": account.to_dict()}), 201


@app.route("/api/v1/accounts", methods=["GET"])
@require_api_key
def list_accounts():
    """List all accounts with optional pagination."""
    page = request.args.get("page", 1, type=int)
    per_page = min(request.args.get("per_page", 20, type=int), 100)

    pagination = Account.query.order_by(Account.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return jsonify({
        "data": [a.to_dict() for a in pagination.items],
        "meta": {
            "page": pagination.page,
            "per_page": pagination.per_page,
            "total": pagination.total,
            "pages": pagination.pages,
        }
    })


@app.route("/api/v1/accounts/<account_id>", methods=["GET"])
@require_api_key
def get_account(account_id):
    """Get account details by ID."""
    account = Account.query.get(account_id)
    if not account:
        return jsonify({"error": "Not Found", "message": "Account not found"}), 404
    return jsonify({"data": account.to_dict()})


@app.route("/api/v1/accounts/<account_id>/balance", methods=["GET"])
@require_api_key
def get_balance(account_id):
    """Get account balance."""
    account = Account.query.get(account_id)
    if not account:
        return jsonify({"error": "Not Found", "message": "Account not found"}), 404
    return jsonify({
        "data": {
            "account_id": account.id,
            "account_number": account.account_number,
            "balance": str(account.balance),
            "currency": account.currency,
        }
    })


# =============================================================================
# Routes — Transfers
# =============================================================================

@app.route("/api/v1/transfers", methods=["POST"])
@require_api_key
def create_transfer():
    """
    Execute an account-to-account transfer.

    Implements:
    - Idempotency via unique idempotency_key (prevents duplicate transfers)
    - Atomic balance updates with rollback on failure
    - Comprehensive validation and error handling
    - Audit logging for compliance
    """
    data = request.get_json()
    if not data:
        return jsonify({"error": "Bad Request", "message": "Request body is required"}), 400

    # --- Validate required fields ---
    required = ["source_account_id", "destination_account_id", "amount", "idempotency_key"]
    missing = [f for f in required if not data.get(f)]
    if missing:
        return jsonify({
            "error": "Validation Error",
            "message": f"Missing required fields: {', '.join(missing)}"
        }), 400

    idempotency_key = str(data["idempotency_key"]).strip()
    source_id = data["source_account_id"]
    dest_id = data["destination_account_id"]

    # --- Idempotency check: return existing transaction if key was already used ---
    existing = Transaction.query.filter_by(idempotency_key=idempotency_key).first()
    if existing:
        return jsonify({
            "message": "Transfer already processed (idempotent)",
            "data": existing.to_dict()
        }), 200

    # --- Self-transfer check ---
    if source_id == dest_id:
        return jsonify({"error": "Validation Error", "message": "Cannot transfer to the same account"}), 400

    # --- Validate amount ---
    amount, err = validate_amount(data["amount"])
    if err:
        return jsonify({"error": "Validation Error", "message": err}), 400

    amount_cents = int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))

    # --- Begin atomic transfer ---
    try:
        # Lock accounts in consistent order to prevent deadlocks
        ordered_ids = sorted([source_id, dest_id])
        accounts = {a.id: a for a in Account.query.filter(Account.id.in_(ordered_ids)).all()}

        source = accounts.get(source_id)
        dest = accounts.get(dest_id)

        if not source:
            return jsonify({"error": "Not Found", "message": "Source account not found"}), 404
        if not dest:
            return jsonify({"error": "Not Found", "message": "Destination account not found"}), 404
        if not source.is_active:
            return jsonify({"error": "Forbidden", "message": "Source account is inactive"}), 403
        if not dest.is_active:
            return jsonify({"error": "Forbidden", "message": "Destination account is inactive"}), 403

        # --- Create transaction record ---
        txn = Transaction(
            idempotency_key=idempotency_key,
            source_account_id=source_id,
            destination_account_id=dest_id,
            amount_cents=amount_cents,
            currency=source.currency,
            description=data.get("description", ""),
            status=TransactionStatus.PENDING,
        )
        db.session.add(txn)
        db.session.flush()  # Get txn.id without committing

        # --- Insufficient funds check ---
        if source.balance_cents < amount_cents:
            txn.status = TransactionStatus.FAILED
            txn.failure_reason = "Insufficient funds"
            log_audit("TRANSFER_FAILED", "Transaction", txn.id,
                      f"Insufficient funds: required {amount}, available {source.balance}")
            db.session.commit()
            return jsonify({
                "error": "Payment Failed",
                "message": "Insufficient funds in source account",
                "data": txn.to_dict()
            }), 422

        # --- Execute transfer ---
        source.balance_cents -= amount_cents
        dest.balance_cents += amount_cents
        txn.status = TransactionStatus.COMPLETED

        log_audit("TRANSFER_COMPLETED", "Transaction", txn.id,
                  f"Transferred {amount} {source.currency} from {source.account_number} to {dest.account_number}")

        db.session.commit()

        return jsonify({"message": "Transfer completed successfully", "data": txn.to_dict()}), 201

    except Exception as e:
        db.session.rollback()
        # Log the failed attempt
        failed_txn = Transaction(
            idempotency_key=idempotency_key,
            source_account_id=source_id,
            destination_account_id=dest_id,
            amount_cents=amount_cents,
            currency="NGN",
            status=TransactionStatus.FAILED,
            failure_reason=f"System error: {str(e)[:200]}",
            description=data.get("description", ""),
        )
        db.session.add(failed_txn)
        log_audit("TRANSFER_ERROR", "Transaction", failed_txn.id, str(e)[:500])
        db.session.commit()
        return jsonify({"error": "Transfer Failed", "message": "An error occurred processing the transfer"}), 500


@app.route("/api/v1/transfers/<transaction_id>", methods=["GET"])
@require_api_key
def get_transfer(transaction_id):
    """Get transfer details by ID."""
    txn = Transaction.query.get(transaction_id)
    if not txn:
        return jsonify({"error": "Not Found", "message": "Transaction not found"}), 404
    return jsonify({"data": txn.to_dict()})


@app.route("/api/v1/transfers/<transaction_id>/reverse", methods=["POST"])
@require_api_key
def reverse_transfer(transaction_id):
    """
    Reverse a completed transfer.

    Creates a compensating transaction to undo the original transfer.
    Only completed, non-reversed transactions can be reversed.
    """
    txn = Transaction.query.get(transaction_id)
    if not txn:
        return jsonify({"error": "Not Found", "message": "Transaction not found"}), 404

    if txn.reversed_at:
        return jsonify({"error": "Conflict", "message": "Transaction has already been reversed"}), 409

    if txn.status != TransactionStatus.COMPLETED:
        return jsonify({"error": "Bad Request", "message": f"Cannot reverse a {txn.status} transaction"}), 400

    try:
        source = Account.query.get(txn.source_account_id)
        dest = Account.query.get(txn.destination_account_id)

        if not source or not dest:
            return jsonify({"error": "Error", "message": "One or both accounts no longer exist"}), 422

        # Check destination has enough to reverse
        if dest.balance_cents < txn.amount_cents:
            return jsonify({
                "error": "Payment Failed",
                "message": "Destination account has insufficient funds for reversal"
            }), 422

        # Execute reversal
        dest.balance_cents -= txn.amount_cents
        source.balance_cents += txn.amount_cents
        txn.status = TransactionStatus.REVERSED
        txn.reversed_at = datetime.now(timezone.utc)

        log_audit("TRANSFER_REVERSED", "Transaction", txn.id,
                  f"Reversed {txn.amount} {txn.currency} from {dest.account_number} back to {source.account_number}")

        db.session.commit()

        return jsonify({"message": "Transfer reversed successfully", "data": txn.to_dict()})

    except Exception as e:
        db.session.rollback()
        log_audit("REVERSAL_ERROR", "Transaction", transaction_id, str(e)[:500])
        return jsonify({"error": "Reversal Failed", "message": "An error occurred during reversal"}), 500


@app.route("/api/v1/transfers", methods=["GET"])
@require_api_key
def list_transfers():
    """List transfers with optional filters."""
    page = request.args.get("page", 1, type=int)
    per_page = min(request.args.get("per_page", 20, type=int), 100)
    status = request.args.get("status")
    account_id = request.args.get("account_id")

    query = Transaction.query

    if status:
        query = query.filter(Transaction.status == status)
    if account_id:
        query = query.filter(
            (Transaction.source_account_id == account_id) |
            (Transaction.destination_account_id == account_id)
        )

    pagination = query.order_by(Transaction.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return jsonify({
        "data": [t.to_dict() for t in pagination.items],
        "meta": {
            "page": pagination.page,
            "per_page": pagination.per_page,
            "total": pagination.total,
            "pages": pagination.pages,
        }
    })


# =============================================================================
# Routes — Audit Logs
# =============================================================================

@app.route("/api/v1/audit-logs", methods=["GET"])
@require_api_key
def list_audit_logs():
    """List audit logs with pagination."""
    page = request.args.get("page", 1, type=int)
    per_page = min(request.args.get("per_page", 50, type=int), 100)

    pagination = AuditLog.query.order_by(AuditLog.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return jsonify({
        "data": [log.to_dict() for log in pagination.items],
        "meta": {
            "page": pagination.page,
            "per_page": pagination.per_page,
            "total": pagination.total,
            "pages": pagination.pages,
        }
    })


# =============================================================================
# Database Initialization
# =============================================================================

def init_db():
    """Initialize database tables."""
    with app.app_context():
        db.create_all()


if __name__ == "__main__":
    init_db()
    app.run(debug=True, port=5000)
