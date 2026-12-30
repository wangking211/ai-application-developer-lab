"""LAB-005I-01B: tenant-scoped Agent Node enrollment and runtime registry.

Enrollment codes and node credentials are high-entropy, single-use/rotatable
secrets. Only hashes are persisted. Agent-reported capabilities are untrusted
until explicitly approved by a platform administrator.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone


def _utcnow():
    return datetime.now(timezone.utc)


class PostgresAgentNodeRegistry:
    def __init__(self, state_store):
        if not callable(getattr(state_store, "_connect", None)):
            raise TypeError("a PostgreSQL state store is required")
        self.store = state_store
        with self.store._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_node_enrollments (
                    enrollment_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    code_hash TEXT NOT NULL UNIQUE,
                    created_by TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    expires_at TIMESTAMPTZ NOT NULL,
                    consumed_at TIMESTAMPTZ,
                    revoked_at TIMESTAMPTZ,
                    node_id TEXT,
                    max_concurrency INTEGER NOT NULL DEFAULT 1
                )
            """)
            conn.execute("""
                ALTER TABLE agent_node_enrollments
                ADD COLUMN IF NOT EXISTS max_concurrency INTEGER NOT NULL DEFAULT 1
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_node_enrollments_tenant
                ON agent_node_enrollments(tenant_id,created_at DESC)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_nodes (
                    node_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    enrollment_id TEXT NOT NULL UNIQUE
                      REFERENCES agent_node_enrollments(enrollment_id),
                    display_name TEXT NOT NULL,
                    credential_hash TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'registered',
                    instance_id TEXT,
                    max_concurrency INTEGER NOT NULL DEFAULT 1,
                    current_concurrency INTEGER NOT NULL DEFAULT 0,
                    os_arch TEXT,
                    agent_version TEXT,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    registered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    last_heartbeat_at TIMESTAMPTZ,
                    revoked_at TIMESTAMPTZ
                )
            """)
            # Maintenance is independent of online/heartbeat status and survives
            # process restarts. A generation ID fences stale resume requests.
            conn.execute("""
                ALTER TABLE agent_nodes
                  ADD COLUMN IF NOT EXISTS maintenance_id TEXT,
                  ADD COLUMN IF NOT EXISTS maintenance_requested_at TIMESTAMPTZ,
                  ADD COLUMN IF NOT EXISTS maintenance_requested_by TEXT
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_nodes_tenant_status
                ON agent_nodes(tenant_id,status,last_heartbeat_at DESC)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_node_runtimes (
                    runtime_record_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    node_id TEXT NOT NULL REFERENCES agent_nodes(node_id) ON DELETE CASCADE,
                    runtime_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    reported_capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
                    approved BOOLEAN NOT NULL DEFAULT FALSE,
                    approved_version TEXT,
                    approved_capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
                    reported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    approved_at TIMESTAMPTZ,
                    approved_by TEXT,
                    UNIQUE(node_id,runtime_id)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_node_runtimes_tenant_approved
                ON agent_node_runtimes(tenant_id,node_id,approved)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_node_registry_audit (
                    audit_id BIGSERIAL PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    node_id TEXT,
                    enrollment_id TEXT,
                    action TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    details JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_node_audit_tenant_time
                ON agent_node_registry_audit(tenant_id,created_at DESC)
            """)

    @staticmethod
    def _required(value, name, limit=256):
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"{name} must be a non-empty string up to {limit} characters")
        return value.strip()

    @staticmethod
    def _json(value, name, limit=8192):
        try:
            encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be valid JSON") from exc
        if len(encoded.encode("utf-8")) > limit:
            raise ValueError(f"{name} exceeds {limit} bytes")
        return encoded

    @staticmethod
    def _hash(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    @staticmethod
    def _public_node(row):
        if row is None:
            return None
        data = dict(row)
        data.pop("credential_hash", None)
        return data

    @staticmethod
    def _audit(conn, *, tenant_id, action, actor_id,
               node_id=None, enrollment_id=None, details=None):
        conn.execute("""
            INSERT INTO agent_node_registry_audit
              (tenant_id,node_id,enrollment_id,action,actor_id,details)
            VALUES(%s,%s,%s,%s,%s,%s::jsonb)
        """, (tenant_id, node_id, enrollment_id, action, actor_id,
              json.dumps(details or {}, ensure_ascii=False)))

    def create_enrollment(self, *, tenant_id: str, display_name: str,
                          created_by: str, ttl_seconds: int = 600,
                          max_concurrency: int = 2) -> dict:
        tenant_id = self._required(tenant_id, "tenant_id")
        display_name = self._required(display_name, "display_name", 120)
        created_by = self._required(created_by, "created_by")
        if not isinstance(ttl_seconds, int) or not 60 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds must be between 60 and 3600")
        if not isinstance(max_concurrency, int) or not 1 <= max_concurrency <= 32:
            raise ValueError("max_concurrency must be between 1 and 32")
        enrollment_id = uuid.uuid4().hex
        code = secrets.token_urlsafe(32)
        expires_at = _utcnow() + timedelta(seconds=ttl_seconds)
        with self.store._connect() as conn:
            with conn.transaction():
                conn.execute("""
                    INSERT INTO agent_node_enrollments
                    (enrollment_id,tenant_id,display_name,code_hash,created_by,expires_at)
                    VALUES(%s,%s,%s,%s,%s,%s)
                """, (enrollment_id, tenant_id, display_name, self._hash(code),
                      created_by, expires_at))
                self._audit(conn, tenant_id=tenant_id, action="enrollment_created",
                            actor_id=created_by, enrollment_id=enrollment_id,
                            details={"ttl_seconds": ttl_seconds,
                                     "max_concurrency": max_concurrency})
                conn.execute("""
                    UPDATE agent_node_enrollments SET max_concurrency=%s
                    WHERE enrollment_id=%s
                """, (max_concurrency, enrollment_id))
        return {"enrollment_id": enrollment_id, "enrollment_code": code,
                "expires_at": expires_at.isoformat(), "max_concurrency": max_concurrency}

    def consume_enrollment(self, *, enrollment_code: str, instance_id: str,
                           os_arch: str | None = None,
                           metadata: dict | None = None) -> dict:
        enrollment_code = self._required(enrollment_code, "enrollment_code", 256)
        instance_id = self._required(instance_id, "instance_id")
        if os_arch is not None:
            os_arch = self._required(os_arch, "os_arch", 120)
        metadata = metadata or {}
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        metadata_json = self._json(metadata, "metadata", 8192)
        code_hash = self._hash(enrollment_code)
        node_secret = secrets.token_urlsafe(48)
        node_id = "node-" + uuid.uuid4().hex
        with self.store._connect() as conn:
            with conn.transaction():
                enrollment = conn.execute("""
                    SELECT * FROM agent_node_enrollments
                    WHERE code_hash=%s FOR UPDATE
                """, (code_hash,)).fetchone()
                if (enrollment is None or enrollment["consumed_at"] is not None
                        or enrollment["revoked_at"] is not None
                        or enrollment["expires_at"] <= _utcnow()):
                    raise PermissionError("enrollment code is invalid, expired, or already used")
                conn.execute("""
                    INSERT INTO agent_nodes
                    (node_id,tenant_id,enrollment_id,display_name,credential_hash,
                     status,instance_id,max_concurrency,os_arch,metadata,last_heartbeat_at)
                    VALUES(%s,%s,%s,%s,%s,'online',%s,%s,%s,%s::jsonb,now())
                """, (node_id, enrollment["tenant_id"], enrollment["enrollment_id"],
                      enrollment["display_name"], self._hash(node_secret), instance_id,
                      enrollment["max_concurrency"], os_arch, metadata_json))
                conn.execute("""
                    UPDATE agent_node_enrollments SET consumed_at=now(),node_id=%s
                    WHERE enrollment_id=%s
                """, (node_id, enrollment["enrollment_id"]))
                self._audit(conn, tenant_id=enrollment["tenant_id"],
                            action="node_enrolled", actor_id="node-enrollment",
                            node_id=node_id, enrollment_id=enrollment["enrollment_id"])
                row = conn.execute(
                    "SELECT * FROM agent_nodes WHERE node_id=%s", (node_id,)).fetchone()
        return {"node": self._public_node(row), "node_secret": node_secret}

    def authenticate_node(self, *, node_id: str, node_secret: str) -> dict:
        node_id = self._required(node_id, "node_id")
        node_secret = self._required(node_secret, "node_secret", 256)
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_nodes WHERE node_id=%s", (node_id,)).fetchone()
        if row is None or row["status"] == "disabled" or row["revoked_at"] is not None:
            raise PermissionError("Agent Node is not active")
        if not hmac.compare_digest(row["credential_hash"], self._hash(node_secret)):
            raise PermissionError("Agent Node credential is invalid")
        return self._public_node(row)

    @staticmethod
    def _has_active_tasks(conn, *, tenant_id, node_id):
        # Registry can be used without the Agent task queue in standalone
        # enrollment deployments. If the table exists, it is authoritative.
        if conn.execute("SELECT to_regclass('agent_tasks') AS tasks").fetchone()["tasks"] is None:
            return False
        return conn.execute("""
            SELECT EXISTS(SELECT 1 FROM agent_tasks
                WHERE tenant_id=%s AND assigned_node_id=%s
                  AND status IN ('claimed','running','cancel_requested')) AS active
        """, (tenant_id, node_id)).fetchone()["active"]

    @staticmethod
    def _held_reservations(conn, *, tenant_id, node_id):
        if conn.execute("SELECT to_regclass('agent_task_reservations') AS ledger").fetchone()["ledger"] is None:
            return 0
        return conn.execute("""
            SELECT count(*) AS held FROM agent_task_reservations
            WHERE tenant_id=%s AND node_id=%s AND released_at IS NULL
        """, (tenant_id, node_id)).fetchone()["held"]

    @staticmethod
    def _active_task_count(conn, *, tenant_id, node_id):
        if conn.execute("SELECT to_regclass('agent_tasks') AS tasks").fetchone()["tasks"] is None:
            return 0
        return conn.execute("""
            SELECT count(*) AS active FROM agent_tasks
            WHERE tenant_id=%s AND assigned_node_id=%s
              AND status IN ('claimed','running','cancel_requested')
        """, (tenant_id, node_id)).fetchone()["active"]

    def activate_instance(self, *, node_id: str, node_secret: str,
                          instance_id: str) -> dict:
        node = self.authenticate_node(node_id=node_id, node_secret=node_secret)
        instance_id = self._required(instance_id, "instance_id")
        with self.store._connect() as conn:
            with conn.transaction():
                # Lock registry first (same order as admitted claim). Never
                # rotate a Node away from unresolved assignments or slots.
                current = conn.execute("""
                    SELECT * FROM agent_nodes WHERE node_id=%s AND tenant_id=%s
                      AND revoked_at IS NULL AND status <> 'disabled' FOR UPDATE
                """, (node_id, node["tenant_id"])).fetchone()
                if current is None:
                    raise PermissionError("Node activation refused during revocation")
                rotating = current["instance_id"] != instance_id
                # Even same-instance startup may be a service restart (or a
                # copied config). Do not activate before all reservations and
                # assignments have been resolved, regardless of gate state.
                if (current["current_concurrency"] != 0
                        or self._has_active_tasks(conn, tenant_id=node["tenant_id"], node_id=node_id)
                        or self._held_reservations(conn, tenant_id=node["tenant_id"], node_id=node_id)
                        or (rotating and current["maintenance_id"] is not None)):
                    raise PermissionError("Node activation refused while assignments, reservations or maintenance remain")
                row = conn.execute("""
                    UPDATE agent_nodes SET instance_id=%s,status='online',last_heartbeat_at=now()
                    WHERE node_id=%s AND tenant_id=%s RETURNING *
                """, (instance_id, node_id, node["tenant_id"])).fetchone()
                self._audit(conn, tenant_id=node["tenant_id"], action="node_instance_activated",
                            actor_id=node_id, node_id=node_id,
                            details={"instance_id": instance_id})
        return self._public_node(row)

    def heartbeat(self, *, node_id: str, node_secret: str, instance_id: str,
                  current_concurrency: int | None = None, agent_version: str | None = None,
                  metadata: dict | None = None) -> dict:
        """Heartbeat may report load but cannot overwrite server-owned reservations."""
        node = self.authenticate_node(node_id=node_id, node_secret=node_secret)
        instance_id = self._required(instance_id, "instance_id")
        if node["instance_id"] != instance_id:
            raise PermissionError("Node instance is stale; activate the current instance first")
        if current_concurrency is not None and (
                not isinstance(current_concurrency, int)
                or not 0 <= current_concurrency <= node["max_concurrency"]):
            raise ValueError("current_concurrency exceeds the registered limit")
        if agent_version is not None:
            agent_version = self._required(agent_version, "agent_version", 100)
        metadata = metadata or {}
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        encoded = self._json(metadata, "metadata", 8192)
        with self.store._connect() as conn:
            row = conn.execute("""
                UPDATE agent_nodes SET status='online',
                  agent_version=COALESCE(%s,agent_version),metadata=%s::jsonb,
                  last_heartbeat_at=now()
                WHERE node_id=%s AND tenant_id=%s AND instance_id=%s
                  AND revoked_at IS NULL RETURNING *
            """, (agent_version, encoded, node_id,
                  node["tenant_id"], instance_id)).fetchone()
        if row is None:
            raise PermissionError("Node instance changed or node was revoked")
        return self._public_node(row)

    def reserve_slot(self, *, node_id: str, node_secret: str,
                     instance_id: str) -> bool:
        """Legacy unbound reservation; new Agent Node API must use atomic claim."""
        node = self.authenticate_node(node_id=node_id, node_secret=node_secret)
        if node["instance_id"] != instance_id:
            raise PermissionError("Node instance is stale")
        with self.store._connect() as conn:
            row = conn.execute("""
                UPDATE agent_nodes SET current_concurrency=current_concurrency+1
                WHERE node_id=%s AND tenant_id=%s AND instance_id=%s
                  AND status='online' AND revoked_at IS NULL AND maintenance_id IS NULL
                  AND current_concurrency < max_concurrency
                RETURNING current_concurrency,max_concurrency
            """, (node_id, node["tenant_id"], instance_id)).fetchone()
        return row is not None

    def release_slot(self, *, node_id: str, node_secret: str,
                     instance_id: str) -> int:
        """Legacy unbound release; cannot consume any active-task/ledger slot.

        New API never calls this counter-only compatibility method. It cannot
        identify which historic unbound poll created a residual slot.
        """
        node = self.authenticate_node(node_id=node_id, node_secret=node_secret)
        if node["instance_id"] != instance_id:
            raise PermissionError("Node instance is stale")
        with self.store._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    SELECT * FROM agent_nodes WHERE node_id=%s AND tenant_id=%s
                      AND instance_id=%s AND revoked_at IS NULL FOR UPDATE
                """, (node_id, node["tenant_id"], instance_id)).fetchone()
                if row is None:
                    raise PermissionError("Node instance changed")
                # Counter-only callers do not know which reservation they
                # release. During managed execution refuse any such decrement,
                # even if there is a historic surplus.
                if self._held_reservations(conn, tenant_id=node["tenant_id"], node_id=node_id):
                    return row["current_concurrency"]
                floor = self._active_task_count(conn, tenant_id=node["tenant_id"], node_id=node_id)
                if row["current_concurrency"] <= floor:
                    return row["current_concurrency"]
                changed = conn.execute("""
                    UPDATE agent_nodes SET current_concurrency=current_concurrency-1
                    WHERE tenant_id=%s AND node_id=%s RETURNING current_concurrency
                """, (node["tenant_id"], node_id)).fetchone()
                return changed["current_concurrency"]

    @staticmethod
    def _maintenance_view(row) -> dict:
        return {
            "node_id": row["node_id"], "instance_id": row["instance_id"],
            "maintenance_id": row["maintenance_id"],
            "maintenance_active": row["maintenance_id"] is not None,
            "reserved_slots": row["current_concurrency"],
        }

    def begin_maintenance(self, *, tenant_id: str, node_id: str, instance_id: str,
                          requested_by: str) -> dict:
        """Fence new slot reservations; existing reservations remain counted."""
        requested_by = self._required(requested_by, "requested_by")
        instance_id = self._required(instance_id, "instance_id")
        with self.store._connect() as conn:
            with conn.transaction():
                # Same row lock as reserve_slot. Repeated requests reuse the
                # existing generation rather than clearing/replacing it.
                row = conn.execute("""
                    SELECT * FROM agent_nodes
                    WHERE tenant_id=%s AND node_id=%s AND revoked_at IS NULL
                      AND status <> 'disabled' AND instance_id=%s FOR UPDATE
                """, (tenant_id, node_id, instance_id)).fetchone()
                if row is None:
                    raise KeyError("active Node instance not found")
                if row["maintenance_id"] is None:
                    row = conn.execute("""
                        UPDATE agent_nodes SET maintenance_id=%s,
                            maintenance_requested_at=now(),maintenance_requested_by=%s
                        WHERE tenant_id=%s AND node_id=%s RETURNING *
                    """, (uuid.uuid4().hex, requested_by, tenant_id, node_id)).fetchone()
                    self._audit(conn, tenant_id=tenant_id, node_id=node_id,
                                actor_id=requested_by, action="node_maintenance_started",
                                details={"maintenance_id": row["maintenance_id"],
                                         "instance_id": instance_id})
                return self._maintenance_view(row)

    def maintenance_status(self, *, tenant_id: str, node_id: str,
                           instance_id: str) -> dict:
        with self.store._connect() as conn:
            row = conn.execute("""
                SELECT * FROM agent_nodes WHERE tenant_id=%s AND node_id=%s
                  AND instance_id=%s AND revoked_at IS NULL AND status <> 'disabled'
            """, (tenant_id, node_id, instance_id)).fetchone()
        if row is None:
            raise KeyError("active Node instance not found")
        return self._maintenance_view(row)

    def node_maintenance_status(self, *, node_id: str, node_secret: str,
                                instance_id: str) -> dict:
        node = self.authenticate_node(node_id=node_id, node_secret=node_secret)
        if node["instance_id"] != instance_id:
            raise PermissionError("Node instance is stale")
        # Re-read so an admin update after authentication is observed.
        return self.maintenance_status(tenant_id=node["tenant_id"], node_id=node_id,
                                       instance_id=instance_id)

    def end_maintenance(self, *, tenant_id: str, node_id: str, instance_id: str,
                        maintenance_id: str, resumed_by: str) -> dict:
        """Only the current drained generation may be released."""
        resumed_by = self._required(resumed_by, "resumed_by")
        maintenance_id = self._required(maintenance_id, "maintenance_id")
        with self.store._connect() as conn:
            with conn.transaction():
                # Recheck both counters under the same registry lock as
                # admitted claim, not only the API's earlier drain snapshot.
                current = conn.execute("""
                    SELECT * FROM agent_nodes
                    WHERE tenant_id=%s AND node_id=%s AND instance_id=%s
                      AND maintenance_id=%s AND revoked_at IS NULL AND status <> 'disabled'
                    FOR UPDATE
                """, (tenant_id, node_id, instance_id, maintenance_id)).fetchone()
                if (current is None or current["current_concurrency"] != 0
                        or self._has_active_tasks(conn, tenant_id=tenant_id, node_id=node_id)
                        or self._held_reservations(conn, tenant_id=tenant_id, node_id=node_id)):
                    raise ValueError("maintenance generation changed or unresolved assignments/reservations remain")
                row = conn.execute("""
                    UPDATE agent_nodes SET maintenance_id=NULL,
                        maintenance_requested_at=NULL,maintenance_requested_by=NULL
                    WHERE tenant_id=%s AND node_id=%s RETURNING *
                """, (tenant_id, node_id)).fetchone()
                self._audit(conn, tenant_id=tenant_id, node_id=node_id,
                            actor_id=resumed_by, action="node_maintenance_ended",
                            details={"maintenance_id": maintenance_id, "instance_id": instance_id})
                return self._maintenance_view(row)

    def report_runtime(self, *, node_id: str, node_secret: str, instance_id: str,
                       runtime_id: str, version: str,
                       capabilities: list[str]) -> dict:
        node = self.authenticate_node(node_id=node_id, node_secret=node_secret)
        if node["instance_id"] != instance_id:
            raise PermissionError("Node instance is stale")
        runtime_id = self._required(runtime_id, "runtime_id", 120)
        version = self._required(version, "version", 100)
        if (not isinstance(capabilities, list) or len(capabilities) > 100
                or any(not isinstance(x, str) or not x.strip() for x in capabilities)):
            raise ValueError("capabilities must be a list of up to 100 non-empty strings")
        caps = sorted(set(x.strip() for x in capabilities))
        caps_json = self._json(caps, "capabilities", 8192)
        record_id = uuid.uuid4().hex
        with self.store._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    INSERT INTO agent_node_runtimes
                    (runtime_record_id,tenant_id,node_id,runtime_id,version,reported_capabilities)
                    VALUES(%s,%s,%s,%s,%s,%s::jsonb)
                    ON CONFLICT(node_id,runtime_id) DO UPDATE SET
                      tenant_id=EXCLUDED.tenant_id,
                      approved=CASE
                        WHEN agent_node_runtimes.version=EXCLUDED.version
                         AND agent_node_runtimes.reported_capabilities=EXCLUDED.reported_capabilities
                        THEN agent_node_runtimes.approved ELSE FALSE END,
                      approved_version=CASE
                        WHEN agent_node_runtimes.version=EXCLUDED.version
                         AND agent_node_runtimes.reported_capabilities=EXCLUDED.reported_capabilities
                        THEN agent_node_runtimes.approved_version ELSE NULL END,
                      approved_capabilities=CASE
                        WHEN agent_node_runtimes.version=EXCLUDED.version
                         AND agent_node_runtimes.reported_capabilities=EXCLUDED.reported_capabilities
                        THEN agent_node_runtimes.approved_capabilities ELSE '[]'::jsonb END,
                      approved_by=CASE
                        WHEN agent_node_runtimes.version=EXCLUDED.version
                         AND agent_node_runtimes.reported_capabilities=EXCLUDED.reported_capabilities
                        THEN agent_node_runtimes.approved_by ELSE NULL END,
                      approved_at=CASE
                        WHEN agent_node_runtimes.version=EXCLUDED.version
                         AND agent_node_runtimes.reported_capabilities=EXCLUDED.reported_capabilities
                        THEN agent_node_runtimes.approved_at ELSE NULL END,
                      version=EXCLUDED.version,
                      reported_capabilities=EXCLUDED.reported_capabilities,
                      reported_at=now()
                    RETURNING *
                """, (record_id, node["tenant_id"], node_id, runtime_id,
                      version, caps_json)).fetchone()
        return dict(row)

    def approve_runtime(self, *, tenant_id: str, node_id: str, runtime_id: str,
                        approved_capabilities: list[str], approved_by: str) -> dict:
        tenant_id = self._required(tenant_id, "tenant_id")
        node_id = self._required(node_id, "node_id")
        runtime_id = self._required(runtime_id, "runtime_id", 120)
        approved_by = self._required(approved_by, "approved_by")
        if (not isinstance(approved_capabilities, list)
                or any(not isinstance(x, str) or not x.strip() for x in approved_capabilities)):
            raise ValueError("approved_capabilities must be a list of non-empty strings")
        approved = sorted(set(x.strip() for x in approved_capabilities))
        with self.store._connect() as conn:
            with conn.transaction():
                runtime = conn.execute("""
                    SELECT * FROM agent_node_runtimes
                    WHERE tenant_id=%s AND node_id=%s AND runtime_id=%s FOR UPDATE
                """, (tenant_id, node_id, runtime_id)).fetchone()
                if runtime is None:
                    raise KeyError("reported Agent Runtime not found")
                reported = set(runtime["reported_capabilities"])
                if not set(approved).issubset(reported):
                    raise ValueError("approved capabilities must be reported by the runtime")
                row = conn.execute("""
                    UPDATE agent_node_runtimes SET approved=TRUE,
                      approved_version=version,approved_capabilities=%s::jsonb,
                      approved_by=%s,approved_at=now()
                    WHERE runtime_record_id=%s RETURNING *
                """, (self._json(approved, "approved_capabilities"), approved_by,
                      runtime["runtime_record_id"])).fetchone()
                self._audit(conn, tenant_id=tenant_id, action="runtime_approved",
                            actor_id=approved_by, node_id=node_id,
                            details={"runtime_id": runtime_id, "version": runtime["version"],
                                     "approved_capabilities": approved})
        return dict(row)

    def list_approved_runtimes(self, *, tenant_id: str, node_id: str | None = None) -> list[dict]:
        with self.store._connect() as conn:
            if node_id:
                rows = conn.execute("""
                    SELECT * FROM agent_node_runtimes
                    WHERE tenant_id=%s AND node_id=%s AND approved=TRUE
                      AND approved_version=version
                    ORDER BY runtime_id
                """, (tenant_id, node_id)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT * FROM agent_node_runtimes
                    WHERE tenant_id=%s AND approved=TRUE AND approved_version=version
                    ORDER BY node_id,runtime_id
                """, (tenant_id,)).fetchall()
        return [dict(row) for row in rows]

    def list_nodes(self, *, tenant_id: str, limit: int = 100) -> list[dict]:
        if not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self.store._connect() as conn:
            rows = conn.execute("""
                SELECT * FROM agent_nodes WHERE tenant_id=%s
                ORDER BY registered_at DESC LIMIT %s
            """, (tenant_id, limit)).fetchall()
        return [self._public_node(row) for row in rows]

    def revoke_node(self, *, tenant_id: str, node_id: str, revoked_by: str,
                    reason: str) -> dict:
        revoked_by = self._required(revoked_by, "revoked_by")
        reason = self._required(reason, "reason", 1000)
        with self.store._connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                    UPDATE agent_nodes SET status='disabled',revoked_at=now()
                    WHERE tenant_id=%s AND node_id=%s AND revoked_at IS NULL
                    RETURNING *
                """, (tenant_id, node_id)).fetchone()
                if row is None:
                    raise KeyError("active Node not found")
                conn.execute("""
                    UPDATE agent_node_runtimes SET approved=FALSE,
                      approved_capabilities='[]'::jsonb
                    WHERE tenant_id=%s AND node_id=%s
                """, (tenant_id, node_id))
                self._audit(conn, tenant_id=tenant_id, action="node_revoked",
                            actor_id=revoked_by, node_id=node_id,
                            details={"reason": reason})
        return self._public_node(row)

