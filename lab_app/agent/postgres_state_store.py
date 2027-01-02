"""LAB-005H-05: PostgreSQL-backed tenant state and atomic webhook queue.

Requires psycopg 3. Queue claiming uses SELECT ... FOR UPDATE SKIP LOCKED so
multiple worker processes cannot claim the same event concurrently.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any


class PostgresStateStore:
    def __init__(self, dsn: str, *, connect_timeout: int = 5):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("PostgreSQL DSN is required")
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("Install psycopg[binary] to use PostgresStateStore") from exc
        self._psycopg = psycopg
        self._dict_row = dict_row
        self._dsn = dsn
        self._connect_timeout = connect_timeout
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS state_records (
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    payload_json JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, namespace, record_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS idempotency_records (
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, namespace, idempotency_key),
                    FOREIGN KEY (tenant_id, namespace, record_id)
                      REFERENCES state_records(tenant_id, namespace, record_id)
                      ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_state_namespace_updated
                ON state_records(tenant_id, namespace, updated_at DESC)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_webhook_queue_ready
                ON state_records(tenant_id, updated_at)
                WHERE namespace = 'github_webhook_events'
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS github_delivery_audit (
                    audit_id BIGSERIAL PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    delivery_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    details JSONB NOT NULL DEFAULT '{}'::jsonb
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_github_delivery_audit_tenant_time
                ON github_delivery_audit(tenant_id, created_at DESC)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS github_worker_heartbeats (
                    worker_id TEXT PRIMARY KEY,
                    instance_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    last_seen_at TIMESTAMPTZ NOT NULL,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS distributed_leases (
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    lease_key TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    fencing_token BIGINT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, namespace, lease_key)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_github_worker_heartbeat_seen
                ON github_worker_heartbeats(last_seen_at DESC)
            """)

    def _connect(self):
        return self._psycopg.connect(
            self._dsn, connect_timeout=self._connect_timeout,
            row_factory=self._dict_row)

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
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("state payload exceeds 2 MiB")
        if idempotency_key is not None:
            idempotency_key = self._validate(idempotency_key, "idempotency_key")
        with self._connect() as conn:
            with conn.transaction():
                if idempotency_key:
                    row = conn.execute("""
                        SELECT record_id FROM idempotency_records
                        WHERE tenant_id=%s AND namespace=%s AND idempotency_key=%s
                        FOR UPDATE
                    """, (tenant_id, namespace, idempotency_key)).fetchone()
                    if row and row["record_id"] != record_id:
                        raise ValueError("idempotency key is already bound to another record")
                conn.execute("""
                    INSERT INTO state_records(tenant_id,namespace,record_id,payload_json)
                    VALUES(%s,%s,%s,%s::jsonb)
                    ON CONFLICT(tenant_id,namespace,record_id) DO UPDATE SET
                      payload_json=EXCLUDED.payload_json, updated_at=now()
                """, (tenant_id, namespace, record_id, encoded))
                if idempotency_key:
                    conn.execute("""
                        INSERT INTO idempotency_records
                        (tenant_id,namespace,idempotency_key,record_id)
                        VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING
                    """, (tenant_id, namespace, idempotency_key, record_id))
                    bound = conn.execute("""
                        SELECT record_id FROM idempotency_records
                        WHERE tenant_id=%s AND namespace=%s AND idempotency_key=%s
                    """, (tenant_id, namespace, idempotency_key)).fetchone()
                    if bound is None or bound["record_id"] != record_id:
                        raise ValueError("idempotency key is already bound to another record")
        return {"tenant_id": tenant_id, "namespace": namespace, "record_id": record_id}

    def get(self, *, tenant_id: str, namespace: str, record_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute("""
                SELECT payload_json FROM state_records
                WHERE tenant_id=%s AND namespace=%s AND record_id=%s
            """, (tenant_id, namespace, record_id)).fetchone()
        if row is None:
            raise KeyError("state record not found")
        return row["payload_json"]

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
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("state payload exceeds 2 MiB")
        with self._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    SELECT s.record_id,s.payload_json FROM idempotency_records i
                    JOIN state_records s USING(tenant_id,namespace,record_id)
                    WHERE i.tenant_id=%s AND i.namespace=%s AND i.idempotency_key=%s
                    FOR UPDATE
                """, (tenant_id, namespace, idempotency_key)).fetchone()
                if row:
                    return False, row["payload_json"] if isinstance(
                        row["payload_json"], dict) else json.loads(row["payload_json"])
                conn.execute("""
                    INSERT INTO state_records(tenant_id,namespace,record_id,payload_json)
                    VALUES(%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING
                """, (tenant_id, namespace, record_id, encoded))
                inserted = conn.execute("""
                    INSERT INTO idempotency_records
                    (tenant_id,namespace,idempotency_key,record_id)
                    VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING
                    RETURNING record_id
                """, (tenant_id, namespace, idempotency_key, record_id)).fetchone()
                if not inserted:
                    existing = conn.execute("""
                        SELECT s.payload_json FROM idempotency_records i
                        JOIN state_records s USING(tenant_id,namespace,record_id)
                        WHERE i.tenant_id=%s AND i.namespace=%s AND i.idempotency_key=%s
                    """, (tenant_id, namespace, idempotency_key)).fetchone()
                    if not existing:
                        raise RuntimeError("idempotency claim could not be resolved")
                    value = existing["payload_json"]
                    return False, value if isinstance(value, dict) else json.loads(value)
                return True, payload

    def get_by_idempotency_key(self, *, tenant_id: str, namespace: str,
                               idempotency_key: str) -> tuple[str, dict] | None:
        with self._connect() as conn:
            row = conn.execute("""
                SELECT s.record_id,s.payload_json
                FROM idempotency_records i JOIN state_records s
                USING(tenant_id,namespace,record_id)
                WHERE i.tenant_id=%s AND i.namespace=%s AND i.idempotency_key=%s
            """, (tenant_id, namespace, idempotency_key)).fetchone()
        return None if row is None else (row["record_id"], row["payload_json"])

    def list(self, *, tenant_id: str, namespace: str, limit: int = 100) -> list[dict]:
        if not isinstance(limit, int) or limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT record_id,payload_json FROM state_records
                WHERE tenant_id=%s AND namespace=%s
                ORDER BY updated_at DESC LIMIT %s
            """, (tenant_id, namespace, limit)).fetchall()
        return [{"record_id": r["record_id"], "payload": r["payload_json"]} for r in rows]

    def delete(self, *, tenant_id: str, namespace: str, record_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("""
                DELETE FROM state_records
                WHERE tenant_id=%s AND namespace=%s AND record_id=%s
            """, (tenant_id, namespace, record_id))
            return row.rowcount == 1

    def acquire_lease(self, *, tenant_id: str, namespace: str,
                      lease_key: str, owner_id: str,
                      ttl_seconds: int) -> dict | None:
        tenant_id = self._validate(tenant_id, "tenant_id")
        namespace = self._validate(namespace, "namespace")
        lease_key = self._validate(lease_key, "lease_key")
        owner_id = self._validate(owner_id, "owner_id")
        if type(ttl_seconds) is not int or ttl_seconds < 5 or ttl_seconds > 3600:
            raise ValueError("ttl_seconds must be between 5 and 3600")
        with self._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    INSERT INTO distributed_leases
                    (tenant_id,namespace,lease_key,owner_id,fencing_token,expires_at)
                    VALUES(%s,%s,%s,%s,1,clock_timestamp() + (%s * interval '1 second'))
                    ON CONFLICT(tenant_id,namespace,lease_key) DO UPDATE SET
                      owner_id=EXCLUDED.owner_id,
                      fencing_token=CASE
                        WHEN distributed_leases.owner_id=EXCLUDED.owner_id
                         AND distributed_leases.expires_at>clock_timestamp()
                        THEN distributed_leases.fencing_token
                        ELSE distributed_leases.fencing_token + 1
                      END,
                      expires_at=clock_timestamp() + (%s * interval '1 second'),
                      updated_at=clock_timestamp()
                    WHERE distributed_leases.expires_at<=clock_timestamp()
                       OR distributed_leases.owner_id=EXCLUDED.owner_id
                    RETURNING owner_id,fencing_token,
                              extract(epoch FROM expires_at) AS expires_at
                """, (tenant_id, namespace, lease_key, owner_id,
                      ttl_seconds, ttl_seconds)).fetchone()
                if row is None:
                    return None
                return {"tenant_id": tenant_id, "namespace": namespace,
                        "lease_key": lease_key, "owner_id": row["owner_id"],
                        "fencing_token": row["fencing_token"],
                        "expires_at": float(row["expires_at"])}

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
        with self._connect() as conn:
            row = conn.execute("""
                UPDATE distributed_leases
                SET expires_at=clock_timestamp() + (%s * interval '1 second'),
                    updated_at=clock_timestamp()
                WHERE tenant_id=%s AND namespace=%s AND lease_key=%s
                  AND owner_id=%s AND fencing_token=%s
                  AND expires_at>clock_timestamp()
                RETURNING fencing_token
            """,
                (ttl_seconds, tenant_id, namespace, lease_key,
                 owner_id, fencing_token)).fetchone()
        return row is not None

    def release_lease(self, *, tenant_id: str, namespace: str,
                      lease_key: str, owner_id: str,
                      fencing_token: int) -> bool:
        tenant_id = self._validate(tenant_id, "tenant_id")
        namespace = self._validate(namespace, "namespace")
        lease_key = self._validate(lease_key, "lease_key")
        owner_id = self._validate(owner_id, "owner_id")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("fencing_token must be positive")
        with self._connect() as conn:
            row = conn.execute("""
                UPDATE distributed_leases
                SET expires_at=clock_timestamp(),updated_at=clock_timestamp()
                WHERE tenant_id=%s AND namespace=%s AND lease_key=%s
                  AND owner_id=%s AND fencing_token=%s
                  AND expires_at>clock_timestamp()
                RETURNING fencing_token
            """, (tenant_id, namespace, lease_key, owner_id,
                  fencing_token)).fetchone()
        return row is not None

    def claim_webhook_event(self, *, tenant_id: str, worker_id: str,
                            lease_seconds: int, max_attempts: int) -> dict | None:
        now = datetime.now(timezone.utc)
        with self._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    SELECT record_id,payload_json
                    FROM state_records
                    WHERE tenant_id=%s AND namespace='github_webhook_events'
                      AND (
                        (payload_json->>'status' IN ('queued','retry')
                         AND COALESCE((payload_json->>'available_at')::timestamptz,
                                      '-infinity'::timestamptz) <= %s)
                        OR
                        (payload_json->>'status'='processing'
                         AND COALESCE((payload_json->>'lease_until')::timestamptz,
                                      '-infinity'::timestamptz) <= %s)
                      )
                    ORDER BY created_at ASC
                    LIMIT 1 FOR UPDATE SKIP LOCKED
                """, (tenant_id, now, now)).fetchone()
                if row is None:
                    return None
                event = row["payload_json"]
                if int(event.get("attempts", 0)) >= max_attempts:
                    event["status"] = "dead_letter"
                    event["lease_until"] = None
                else:
                    event["status"] = "processing"
                    event["attempts"] = int(event.get("attempts", 0)) + 1
                    event["worker_id"] = worker_id
                    event["lease_until"] = (now + timedelta(seconds=lease_seconds)).isoformat()
                conn.execute("""
                    UPDATE state_records SET payload_json=%s::jsonb,updated_at=now()
                    WHERE tenant_id=%s AND namespace='github_webhook_events' AND record_id=%s
                """, (json.dumps(event, ensure_ascii=False), tenant_id, row["record_id"]))
                if event["status"] == "dead_letter":
                    return None
                return event

    def finish_webhook_event(self, *, tenant_id: str, delivery_id: str,
                             worker_id: str, status: str, error: str | None,
                             max_attempts: int, max_backoff_seconds: int) -> dict:
        now = datetime.now(timezone.utc)
        with self._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    SELECT payload_json FROM state_records
                    WHERE tenant_id=%s AND namespace='github_webhook_events'
                      AND record_id=%s FOR UPDATE
                """, (tenant_id, delivery_id)).fetchone()
                if row is None:
                    raise KeyError("webhook event not found")
                event = row["payload_json"]
                if event.get("status") != "processing" or event.get("worker_id") != worker_id:
                    raise PermissionError("event lease is not owned by this worker")
                event["status"] = status
                event["last_error"] = error
                event["lease_until"] = None
                if status == "retry":
                    delay = min(2 ** max(0, int(event.get("attempts", 1)) - 1),
                                max_backoff_seconds)
                    event["available_at"] = (now + timedelta(seconds=delay)).isoformat()
                    if int(event.get("attempts", 0)) >= max_attempts:
                        event["status"] = "dead_letter"
                conn.execute("""
                    UPDATE state_records SET payload_json=%s::jsonb,updated_at=now()
                    WHERE tenant_id=%s AND namespace='github_webhook_events' AND record_id=%s
                """, (json.dumps(event, ensure_ascii=False), tenant_id, delivery_id))
                return event

    def renew_worker_leases(self, *, worker_id: str, lease_seconds: int) -> int:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id is required")
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600")
        until = datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
        with self._connect() as conn:
            result = conn.execute("""
                UPDATE state_records
                SET payload_json=jsonb_set(payload_json, '{lease_until}', to_jsonb(%s::text)),
                    updated_at=now()
                WHERE namespace='github_webhook_events'
                  AND payload_json->>'status'='processing'
                  AND payload_json->>'worker_id'=%s
            """, (until.isoformat(), worker_id))
        return result.rowcount

    def prometheus_metrics(self, *, stale_after_seconds: int = 30) -> str:
        if not 5 <= stale_after_seconds <= 3600:
            raise ValueError("stale_after_seconds must be between 5 and 3600")
        lines = [
            "# HELP github_delivery_workers Worker instances by state.",
            "# TYPE github_delivery_workers gauge",
        ]
        with self._connect() as conn:
            workers = conn.execute("""
                SELECT CASE
                    WHEN status='running' AND last_seen_at < now() - (%s * interval '1 second')
                    THEN 'offline' ELSE status END AS effective_status,
                    COUNT(*) AS count
                FROM github_worker_heartbeats GROUP BY effective_status
            """, (stale_after_seconds,)).fetchall()
            queue_rows = conn.execute("""
                SELECT tenant_id,payload_json->>'status' AS status,COUNT(*) AS count
                FROM state_records
                WHERE namespace='github_webhook_events'
                GROUP BY tenant_id,payload_json->>'status'
            """).fetchall()
        for row in workers:
            lines.append(f'github_delivery_workers{{state="{row["effective_status"]}"}} {row["count"]}')
        lines.extend([
            "# HELP github_delivery_queue_events Webhook events by tenant and state.",
            "# TYPE github_delivery_queue_events gauge",
        ])
        for row in queue_rows:
            tenant = str(row["tenant_id"]).replace("\\", "\\\\").replace('"', '\\\"').replace("\n", "")
            status = str(row["status"] or "unknown").replace('"', "")
            lines.append(f'github_delivery_queue_events{{tenant_id="{tenant}",state="{status}"}} {row["count"]}')
        return "\n".join(lines) + "\n"

    def cleanup_processed_events(self, *, older_than_days: int, limit: int = 500) -> int:
        if not 1 <= older_than_days <= 3650:
            raise ValueError("older_than_days must be between 1 and 3650")
        if not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        with self._connect() as conn:
            with conn.transaction():
                rows = conn.execute("""
                    SELECT tenant_id,namespace,record_id FROM state_records
                    WHERE namespace='github_webhook_events'
                      AND payload_json->>'status'='processed'
                      AND updated_at < now() - (%s * interval '1 day')
                    ORDER BY updated_at ASC
                    LIMIT %s FOR UPDATE SKIP LOCKED
                """, (older_than_days, limit)).fetchall()
                for row in rows:
                    conn.execute("""
                        DELETE FROM state_records
                        WHERE tenant_id=%s AND namespace=%s AND record_id=%s
                    """, (row["tenant_id"], row["namespace"], row["record_id"]))
        return len(rows)

    def heartbeat_worker(self, *, worker_id: str, instance_id: str,
                         status: str, metadata: dict | None = None) -> dict:
        if not worker_id or len(worker_id) > 128:
            raise ValueError("worker_id is required and must be <=128 characters")
        if not instance_id or len(instance_id) > 128:
            raise ValueError("instance_id is required and must be <=128 characters")
        if status not in {"running", "stopping", "stopped"}:
            raise ValueError("invalid worker status")
        safe_metadata = metadata or {}
        if not isinstance(safe_metadata, dict):
            raise ValueError("metadata must be an object")
        encoded = json.dumps(safe_metadata, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO github_worker_heartbeats
                    (worker_id,instance_id,status,last_seen_at,metadata)
                VALUES(%s,%s,%s,now(),%s::jsonb)
                ON CONFLICT(worker_id) DO UPDATE SET
                    instance_id=EXCLUDED.instance_id,status=EXCLUDED.status,
                    last_seen_at=now(),metadata=EXCLUDED.metadata
            """, (worker_id, instance_id, status, encoded))
        return {"worker_id": worker_id, "instance_id": instance_id, "status": status}

    def list_worker_heartbeats(self, *, stale_after_seconds: int = 30) -> list[dict]:
        if not 5 <= stale_after_seconds <= 3600:
            raise ValueError("stale_after_seconds must be between 5 and 3600")
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT worker_id,instance_id,status,last_seen_at,metadata,
                    (last_seen_at < now() - (%s * interval '1 second')) AS stale
                FROM github_worker_heartbeats ORDER BY last_seen_at DESC
            """, (stale_after_seconds,)).fetchall()
        return [{
            "worker_id": row["worker_id"], "instance_id": row["instance_id"],
            "status": "offline" if row["stale"] and row["status"] == "running" else row["status"],
            "last_seen_at": row["last_seen_at"].isoformat(),
            "metadata": row["metadata"],
        } for row in rows]

    def list_dead_letter_events(self, *, tenant_id: str, limit: int = 100) -> list[dict]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT record_id,payload_json,created_at,updated_at
                FROM state_records
                WHERE tenant_id=%s AND namespace='github_webhook_events'
                  AND payload_json->>'status'='dead_letter'
                ORDER BY updated_at DESC LIMIT %s
            """, (tenant_id, limit)).fetchall()
        safe_fields = ("delivery_id", "event_name", "status", "attempts",
                       "last_error", "created_at", "replayed_at", "replayed_by")
        result = []
        for row in rows:
            payload = row["payload_json"]
            summary = {key: payload.get(key) for key in safe_fields if key in payload}
            result.append({"delivery_id": row["record_id"], "event": summary,
                           "updated_at": row["updated_at"].isoformat()})
        return result

    def replay_dead_letter_event(self, *, tenant_id: str, delivery_id: str,
                                 approved_by: str, reason: str) -> dict:
        if not isinstance(approved_by, str) or not approved_by.strip():
            raise ValueError("approved_by is required for audited replay")
        if not isinstance(reason, str) or len(reason.strip()) < 8 or len(reason) > 1000:
            raise ValueError("replay reason must contain 8 to 1000 characters")
        with self._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    SELECT payload_json FROM state_records
                    WHERE tenant_id=%s AND namespace='github_webhook_events'
                      AND record_id=%s FOR UPDATE
                """, (tenant_id, delivery_id)).fetchone()
                if row is None:
                    raise KeyError("webhook event not found")
                event = row["payload_json"]
                if event.get("status") != "dead_letter":
                    raise ValueError("only dead-letter events can be replayed")
                previous_attempts = int(event.get("attempts", 0))
                event["status"] = "queued"
                event["attempts"] = 0
                event["available_at"] = datetime.now(timezone.utc).isoformat()
                event["lease_until"] = None
                event["worker_id"] = None
                event["last_error"] = None
                event["replayed_at"] = datetime.now(timezone.utc).isoformat()
                event["replayed_by"] = approved_by.strip()
                event["replay_reason"] = reason.strip()
                conn.execute("""
                    UPDATE state_records SET payload_json=%s::jsonb,updated_at=now()
                    WHERE tenant_id=%s AND namespace='github_webhook_events' AND record_id=%s
                """, (json.dumps(event, ensure_ascii=False), tenant_id, delivery_id))
                conn.execute("""
                    INSERT INTO github_delivery_audit
                        (tenant_id,delivery_id,action,actor_id,reason,details)
                    VALUES(%s,%s,'dead_letter_replay',%s,%s,%s::jsonb)
                """, (tenant_id, delivery_id, approved_by.strip(), reason.strip(),
                      json.dumps({"previous_attempts": previous_attempts})))
        return event

    def list_delivery_audit(self, *, tenant_id: str, limit: int = 100) -> list[dict]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT audit_id,delivery_id,action,actor_id,reason,created_at,details
                FROM github_delivery_audit
                WHERE tenant_id=%s ORDER BY created_at DESC,audit_id DESC LIMIT %s
            """, (tenant_id, limit)).fetchall()
        return [{
            "audit_id": row["audit_id"], "delivery_id": row["delivery_id"],
            "action": row["action"], "actor_id": row["actor_id"],
            "reason": row["reason"], "created_at": row["created_at"].isoformat(),
            "details": row["details"],
        } for row in rows]

    def webhook_queue_metrics(self, *, tenant_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute("""
                SELECT
                  COUNT(*) FILTER (WHERE payload_json->>'status'='queued') AS queued,
                  COUNT(*) FILTER (WHERE payload_json->>'status'='retry') AS retry,
                  COUNT(*) FILTER (WHERE payload_json->>'status'='processing') AS processing,
                  COUNT(*) FILTER (WHERE payload_json->>'status'='dead_letter') AS dead_letter,
                  COUNT(*) FILTER (WHERE payload_json->>'status'='processed') AS processed,
                  MIN(created_at) FILTER (WHERE payload_json->>'status' IN ('queued','retry')) AS oldest_pending_at
                FROM state_records
                WHERE tenant_id=%s AND namespace='github_webhook_events'
            """, (tenant_id,)).fetchone()
        result = dict(row)
        oldest = result.get("oldest_pending_at")
        result["oldest_pending_seconds"] = (
            max(0, (datetime.now(timezone.utc) - oldest).total_seconds()) if oldest else 0
        )
        result.pop("oldest_pending_at", None)
        return {k: int(v or 0) if k != "oldest_pending_seconds" else float(v)
                for k, v in result.items()}


class PostgresGitHubWebhookQueue:
    """Drop-in queue interface backed by atomic PostgreSQL row locking."""
    def __init__(self, state_store: PostgresStateStore, *, max_attempts: int = 8,
                 lease_seconds: int = 60, max_backoff_seconds: int = 900):
        if not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20")
        if not 5 <= lease_seconds <= 600:
            raise ValueError("lease_seconds must be between 5 and 600")
        self.state_store = state_store
        self.max_attempts = max_attempts
        self.lease_seconds = lease_seconds
        self.max_backoff_seconds = max_backoff_seconds

    def claim_next(self, *, tenant_id: str, worker_id: str) -> dict | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id is required")
        return self.state_store.claim_webhook_event(
            tenant_id=tenant_id, worker_id=worker_id,
            lease_seconds=self.lease_seconds, max_attempts=self.max_attempts)

    def acknowledge(self, *, tenant_id: str, delivery_id: str, worker_id: str) -> dict:
        return self.state_store.finish_webhook_event(
            tenant_id=tenant_id, delivery_id=delivery_id, worker_id=worker_id,
            status="processed", error=None, max_attempts=self.max_attempts,
            max_backoff_seconds=self.max_backoff_seconds)

    def retry(self, *, tenant_id: str, delivery_id: str, worker_id: str,
              error: str) -> dict:
        if not isinstance(error, str):
            raise ValueError("error must be text")
        return self.state_store.finish_webhook_event(
            tenant_id=tenant_id, delivery_id=delivery_id, worker_id=worker_id,
            status="retry", error=error[:1000], max_attempts=self.max_attempts,
            max_backoff_seconds=self.max_backoff_seconds)
