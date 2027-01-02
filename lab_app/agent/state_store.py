"""LAB-005H: durable, tenant-scoped SQLite state primitives.

Stores application metadata only. Never persist credentials, access tokens, or
raw secret-bearing environment values. Use a dedicated encrypted volume and
database backup policy in production.
"""
from __future__ import annotations

import json
import sqlite3
import time
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class SQLiteStateStore:
    def __init__(self, database_path: str | Path):
        path = Path(database_path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.database_path = str(path)
        self._lock = threading.RLock()
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("""
                CREATE TABLE IF NOT EXISTS state_records (
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (tenant_id, namespace, record_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS idempotency_records (
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (tenant_id, namespace, idempotency_key),
                    FOREIGN KEY (tenant_id, namespace, record_id)
                      REFERENCES state_records(tenant_id, namespace, record_id)
                      ON DELETE CASCADE
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_state_namespace_updated
                ON state_records(tenant_id, namespace, updated_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS distributed_leases (
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    lease_key TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL,
                    expires_at REAL NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (tenant_id, namespace, lease_key)
                )
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
            if db.in_transaction:
                db.commit()
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _validate(value: str, name: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise ValueError(f"{name} must be a non-empty string up to 256 characters")
        return value.strip()

    def put(self, *, tenant_id: str, namespace: str, record_id: str,
            payload: dict[str, Any], idempotency_key: str | None = None) -> dict:
        tenant_id = self._validate(tenant_id, "tenant_id")
        namespace = self._validate(namespace, "namespace")
        record_id = self._validate(record_id, "record_id")
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("state payload exceeds 2 MiB")
        if idempotency_key is not None:
            idempotency_key = self._validate(idempotency_key, "idempotency_key")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if idempotency_key:
                row = db.execute(
                    "SELECT record_id FROM idempotency_records WHERE tenant_id=? AND namespace=? AND idempotency_key=?",
                    (tenant_id, namespace, idempotency_key),
                ).fetchone()
                if row and row["record_id"] != record_id:
                    raise ValueError("idempotency key is already bound to another record")
            db.execute("""
                INSERT INTO state_records(tenant_id,namespace,record_id,payload_json)
                VALUES(?,?,?,?)
                ON CONFLICT(tenant_id,namespace,record_id) DO UPDATE SET
                  payload_json=excluded.payload_json, updated_at=CURRENT_TIMESTAMP
            """, (tenant_id, namespace, record_id, encoded))
            if idempotency_key:
                db.execute("""
                    INSERT OR IGNORE INTO idempotency_records
                    (tenant_id,namespace,idempotency_key,record_id) VALUES(?,?,?,?)
                """, (tenant_id, namespace, idempotency_key, record_id))
        return {"tenant_id": tenant_id, "namespace": namespace, "record_id": record_id}

    def get(self, *, tenant_id: str, namespace: str, record_id: str) -> dict:
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT payload_json FROM state_records WHERE tenant_id=? AND namespace=? AND record_id=?",
                (tenant_id, namespace, record_id),
            ).fetchone()
        if row is None:
            raise KeyError("state record not found")
        return json.loads(row["payload_json"])

    def claim_once(self, *, tenant_id: str, namespace: str,
                   record_id: str, payload: dict[str, Any],
                   idempotency_key: str) -> tuple[bool, dict]:
        """Atomically create an immutable idempotency claim without overwriting a prior claim."""
        tenant_id = self._validate(tenant_id, "tenant_id")
        namespace = self._validate(namespace, "namespace")
        record_id = self._validate(record_id, "record_id")
        idempotency_key = self._validate(idempotency_key, "idempotency_key")
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("state payload exceeds 2 MiB")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT s.payload_json FROM idempotency_records i
                JOIN state_records s USING(tenant_id,namespace,record_id)
                WHERE i.tenant_id=? AND i.namespace=? AND i.idempotency_key=?
            """, (tenant_id, namespace, idempotency_key)).fetchone()
            if row:
                return False, json.loads(row["payload_json"])
            db.execute("""
                INSERT INTO state_records(tenant_id,namespace,record_id,payload_json)
                VALUES(?,?,?,?)
            """, (tenant_id, namespace, record_id, encoded))
            db.execute("""
                INSERT INTO idempotency_records
                (tenant_id,namespace,idempotency_key,record_id) VALUES(?,?,?,?)
            """, (tenant_id, namespace, idempotency_key, record_id))
            return True, payload

    def get_by_idempotency_key(self, *, tenant_id: str, namespace: str,
                               idempotency_key: str) -> tuple[str, dict] | None:
        with self._lock, self._connect() as db:
            row = db.execute("""
                SELECT s.record_id,s.payload_json
                FROM idempotency_records i JOIN state_records s
                USING(tenant_id,namespace,record_id)
                WHERE i.tenant_id=? AND i.namespace=? AND i.idempotency_key=?
            """, (tenant_id, namespace, idempotency_key)).fetchone()
        if row is None:
            return None
        return row["record_id"], json.loads(row["payload_json"])

    def list(self, *, tenant_id: str, namespace: str, limit: int = 100) -> list[dict]:
        if not isinstance(limit, int) or limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._lock, self._connect() as db:
            rows = db.execute("""
                SELECT record_id,payload_json FROM state_records
                WHERE tenant_id=? AND namespace=? ORDER BY updated_at DESC LIMIT ?
            """, (tenant_id, namespace, limit)).fetchall()
        return [{"record_id": row["record_id"], "payload": json.loads(row["payload_json"])}
                for row in rows]

    def acquire_lease(self, *, tenant_id: str, namespace: str,
                      lease_key: str, owner_id: str,
                      ttl_seconds: int) -> dict | None:
        tenant_id = self._validate(tenant_id, "tenant_id")
        namespace = self._validate(namespace, "namespace")
        lease_key = self._validate(lease_key, "lease_key")
        owner_id = self._validate(owner_id, "owner_id")
        if type(ttl_seconds) is not int or ttl_seconds < 5 or ttl_seconds > 3600:
            raise ValueError("ttl_seconds must be between 5 and 3600")
        now = time.time()
        expires = now + ttl_seconds
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT owner_id,fencing_token,expires_at FROM distributed_leases
                WHERE tenant_id=? AND namespace=? AND lease_key=?
            """, (tenant_id, namespace, lease_key)).fetchone()
            if row and row["expires_at"] > now and row["owner_id"] != owner_id:
                return None
            if row and row["expires_at"] > now and row["owner_id"] == owner_id:
                token = row["fencing_token"]
            else:
                token = (row["fencing_token"] if row else 0) + 1
            db.execute("""
                INSERT INTO distributed_leases
                (tenant_id,namespace,lease_key,owner_id,fencing_token,expires_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(tenant_id,namespace,lease_key) DO UPDATE SET
                  owner_id=excluded.owner_id,
                  fencing_token=excluded.fencing_token,
                  expires_at=excluded.expires_at,
                  updated_at=CURRENT_TIMESTAMP
            """, (tenant_id, namespace, lease_key, owner_id, token, expires))
        return {"tenant_id": tenant_id, "namespace": namespace,
                "lease_key": lease_key, "owner_id": owner_id,
                "fencing_token": token, "expires_at": expires}

    def renew_lease(self, *, tenant_id: str, namespace: str,
                    lease_key: str, owner_id: str,
                    fencing_token: int, ttl_seconds: int) -> bool:
        tenant_id = self._validate(tenant_id, "tenant_id")
        namespace = self._validate(namespace, "namespace")
        lease_key = self._validate(lease_key, "lease_key")
        owner_id = self._validate(owner_id, "owner_id")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("fencing_token must be positive")
        if type(ttl_seconds) is not int or ttl_seconds < 5 or ttl_seconds > 3600:
            raise ValueError("ttl_seconds must be between 5 and 3600")
        now = time.time()
        with self._lock, self._connect() as db:
            cursor = db.execute("""
                UPDATE distributed_leases SET expires_at=?,updated_at=CURRENT_TIMESTAMP
                WHERE tenant_id=? AND namespace=? AND lease_key=?
                  AND owner_id=? AND fencing_token=? AND expires_at>?
            """, (now + ttl_seconds, tenant_id, namespace, lease_key,
                  owner_id, fencing_token, now))
        return cursor.rowcount == 1

    def release_lease(self, *, tenant_id: str, namespace: str,
                      lease_key: str, owner_id: str,
                      fencing_token: int) -> bool:
        tenant_id = self._validate(tenant_id, "tenant_id")
        namespace = self._validate(namespace, "namespace")
        lease_key = self._validate(lease_key, "lease_key")
        owner_id = self._validate(owner_id, "owner_id")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("fencing_token must be positive")
        with self._lock, self._connect() as db:
            cursor = db.execute("""
                UPDATE distributed_leases
                SET expires_at=?,updated_at=CURRENT_TIMESTAMP
                WHERE tenant_id=? AND namespace=? AND lease_key=?
                  AND owner_id=? AND fencing_token=? AND expires_at>?
            """, (time.time(), tenant_id, namespace, lease_key,
                  owner_id, fencing_token, time.time()))
        return cursor.rowcount == 1

    def delete(self, *, tenant_id: str, namespace: str, record_id: str) -> bool:
        with self._lock, self._connect() as db:
            cursor = db.execute(
                "DELETE FROM state_records WHERE tenant_id=? AND namespace=? AND record_id=?",
                (tenant_id, namespace, record_id),
            )
            return cursor.rowcount == 1
