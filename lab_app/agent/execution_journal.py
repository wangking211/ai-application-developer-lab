"""Durable local Agent Node execution admission and incident journal.

This is a safety latch, not a process sandbox. Unsettled records are never
auto-cleared by a service restart, PID lookup or lease timeout. The database
and lock must live in the service account's protected persistent data directory.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sqlite3
import stat
import uuid

from lab_app.agent.container_lifecycle import container_identity, HEX64


_CLOSED = ("no_task", "settled", "operator_closed")
_HEX = re.compile(r"[a-f0-9]{32}")
_INCIDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_TRANSITIONS = {
    "claimed": {"workspace_intent", "start_intent", "terminal_pending"},
    "workspace_intent": {"start_intent", "terminal_pending"},
    "start_intent": {"runner_intent"},
    "runner_intent": {"terminal_pending"},
}


class ExecutionJournalBlocked(RuntimeError):
    """The local execution latch or exclusive worker lock prevents admission."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def journal_path(state_db):
    path = Path(state_db).expanduser().resolve()
    return path.with_name(path.name + ".execution-journal.sqlite3")


def _identifier(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError(f"invalid {name}")
    return value


def _hex(value, name):
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def _require_regular(path):
    # The directory is administrator-controlled. Refuse obvious aliases and
    # reparse points; the lock must never be unlinked/replaced while in use.
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise ExecutionJournalBlocked("execution journal/lock must be a regular file")


@contextmanager
def _exclusive_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        _require_regular(path)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0), 0o600)
    locked = False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ExecutionJournalBlocked("execution lock is not regular")
        if os.name == "nt":
            import msvcrt
            # Windows byte-range locking can lock beyond EOF; initialize a
            # single non-secret byte without truncating an existing file.
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\x00")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
        yield
    except OSError as exc:
        if not locked:
            raise ExecutionJournalBlocked("another worker or journal repair holds the execution lock") from exc
        raise
    finally:
        try:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


class ExecutionJournal:
    def __init__(self, path, *, tenant_id, node_id, instance_id):
        raw = Path(path).expanduser()
        self.path = raw.parent.resolve() / raw.name
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.tenant_id = _identifier(tenant_id, "tenant_id")
        self.node_id = _identifier(node_id, "node_id")
        self.instance_id = _identifier(instance_id, "instance_id")
        self.session_id = None
        self._session_pid = None

    @contextmanager
    def _db(self, *, readonly=False):
        _require_regular(self.path)
        uri = self.path.as_uri() + ("?mode=ro" if readonly else "?mode=rw")
        db = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if readonly:
                db.execute("PRAGMA query_only=ON")
            else:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("PRAGMA foreign_keys=ON")
            yield db
            if db.in_transaction:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def _initialize(self):
        # Create only while the exclusive worker/repair lock is held. Never
        # overwrite a corrupt/empty existing file or incompatible scope.
        if self.path.exists() or self.path.is_symlink():
            with self._db(readonly=True) as db:
                self._check_scope(db)
            return
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE journal_meta (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                schema_version INTEGER NOT NULL, tenant_id TEXT NOT NULL, node_id TEXT NOT NULL)""")
            db.execute("""CREATE TABLE execution_attempts (
                operation_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, instance_id TEXT NOT NULL,
                phase TEXT NOT NULL CHECK(phase IN ('claim_pending','claimed','workspace_intent',
                    'start_intent','runner_intent','terminal_pending','no_task','settled','operator_closed')),
                task_id TEXT, reservation_id TEXT UNIQUE, execution_id TEXT UNIQUE,
                fencing_token INTEGER, task_type TEXT, root_pid INTEGER, root_kind TEXT,
                root_exit_code INTEGER, root_exit_observed INTEGER NOT NULL DEFAULT 0,
                terminal_action TEXT, terminal_status TEXT, maintenance_id TEXT, evidence_ref TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            db.execute("""CREATE UNIQUE INDEX one_pending_execution ON execution_attempts((1))
                WHERE phase NOT IN ('no_task','settled','operator_closed')""")
            db.execute("""CREATE TABLE execution_history (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_id TEXT NOT NULL REFERENCES execution_attempts(operation_id),
                event TEXT NOT NULL, occurred_at TEXT NOT NULL)""")
            db.execute("INSERT INTO journal_meta VALUES(1,1,?,?)", (self.tenant_id, self.node_id))

    def _check_scope(self, db):
        meta = db.execute("SELECT * FROM journal_meta WHERE singleton=1").fetchone()
        if (meta is None or meta["schema_version"] != 1 or meta["tenant_id"] != self.tenant_id
                or meta["node_id"] != self.node_id):
            raise ExecutionJournalBlocked("journal scope or schema mismatch")

    @staticmethod
    def _pending(db):
        return db.execute("""SELECT * FROM execution_attempts
            WHERE phase NOT IN ('no_task','settled','operator_closed') ORDER BY created_at""").fetchall()

    @staticmethod
    def _history(db, op, event):
        db.execute("INSERT INTO execution_history(operation_id,event,occurred_at) VALUES(?,?,?)",
                   (op,event,_now()))

    @contextmanager
    def worker_session(self):
        if self.session_id is not None:
            raise ExecutionJournalBlocked("execution session is already open")
        with _exclusive_lock(self.lock_path):
            self._initialize()
            with self._db(readonly=True) as db:
                self._check_scope(db)
                if self._pending(db):
                    raise ExecutionJournalBlocked("unsettled execution journal; inspect before restarting")
            self.session_id = uuid.uuid4().hex
            self._session_pid = os.getpid()
            try:
                yield self
            finally:
                self.session_id = None
                self._session_pid = None

    def _require_session(self):
        if self.session_id is None or self._session_pid != os.getpid():
            raise ExecutionJournalBlocked("exclusive execution session required")

    @contextmanager
    def _write(self):
        self._require_session()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_scope(db)
            yield db

    def _owned_pending(self, db, op):
        row = db.execute("SELECT * FROM execution_attempts WHERE operation_id=?", (op,)).fetchone()
        if (row is None or row["session_id"] != self.session_id
                or row["instance_id"] != self.instance_id or row["phase"] in _CLOSED):
            raise ExecutionJournalBlocked("execution operation is not owned by this session")
        return row

    def begin_claim(self):
        op = uuid.uuid4().hex
        with self._write() as db:
            if self._pending(db):
                raise ExecutionJournalBlocked("unsettled execution prevents another claim")
            now = _now()
            db.execute("""INSERT INTO execution_attempts
                (operation_id,session_id,instance_id,phase,created_at,updated_at)
                VALUES(?,?,?,'claim_pending',?,?)""",
                (op,self.session_id,self.instance_id,now,now))
            self._history(db,op,"claim_pending")
        return op

    def no_task(self, op):
        with self._write() as db:
            row = self._owned_pending(db,op)
            if row["phase"] != "claim_pending":
                raise ExecutionJournalBlocked("no-task receipt conflicts with known claim")
            db.execute("UPDATE execution_attempts SET phase='no_task',updated_at=? WHERE operation_id=?",
                       (_now(),op))
            self._history(db,op,"no_task")
            db.execute("""DELETE FROM execution_history WHERE operation_id IN
                (SELECT operation_id FROM execution_attempts WHERE phase='no_task'
                 ORDER BY created_at DESC,operation_id DESC LIMIT -1 OFFSET 100)""")
            db.execute("""DELETE FROM execution_attempts WHERE operation_id IN
                (SELECT operation_id FROM execution_attempts WHERE phase='no_task'
                 ORDER BY created_at DESC,operation_id DESC LIMIT -1 OFFSET 100)""")

    def bind_claim(self, op, task):
        task_id = _identifier(task["task_id"],"task_id")
        reservation_id = _hex(task["reservation_id"],"reservation_id")
        execution_id = _hex(task["execution_id"],"execution_id")
        fencing = task["fencing_token"]
        task_type = task["task_type"]
        if type(fencing) is not int or not 1 <= fencing < 2**63 or task_type not in ("coding","test","review"):
            raise ValueError("invalid claim identity")
        # The versioned server claim must provide the full current scope.
        # Never persist task payload, raw owner or workspace paths.
        for name,expected in (("tenant_id",self.tenant_id),("assigned_node_id",self.node_id),
                              ("lease_instance_id",self.instance_id),("status","claimed"),
                              ("lease_owner_id",f"{self.node_id}:{self.instance_id}")):
            if task.get(name) != expected:
                raise ExecutionJournalBlocked("claim scope mismatch")
        with self._write() as db:
            row = self._owned_pending(db,op)
            if row["phase"] != "claim_pending":
                raise ExecutionJournalBlocked("operation already bound")
            db.execute("""UPDATE execution_attempts SET phase='claimed',task_id=?,reservation_id=?,
                execution_id=?,fencing_token=?,task_type=?,updated_at=? WHERE operation_id=?""",
                (task_id,reservation_id,execution_id,fencing,task_type,_now(),op))
            self._history(db,op,"claimed")

    def advance(self, op, phase, *, terminal_action=None):
        with self._write() as db:
            row = self._owned_pending(db,op)
            if phase not in _TRANSITIONS.get(row["phase"], set()):
                raise ExecutionJournalBlocked("invalid execution phase transition")
            if phase == "terminal_pending":
                if terminal_action not in ("complete","fail","cancelled"):
                    raise ValueError("invalid terminal action")
                if row["task_type"] in ("coding","test") and terminal_action in ("complete","fail"):
                    evidence = db.execute("""SELECT 1 FROM execution_history WHERE operation_id=?
                        AND event IN ('windows_job_object:clean_scope_observed','posix_process_group:clean_scope_observed')""",
                        (op,)).fetchone()
                    if row["phase"] != "runner_intent" or not row["root_exit_observed"] or not evidence:
                        raise ExecutionJournalBlocked("clean scoped process exit observation required before normal submission")
                    if row["task_type"] == "test":
                        container = self._container_history(db,op)
                        if not container.get("removed") or container.get("normal") is not True:
                            raise ExecutionJournalBlocked("verified normal container exit and removal required")
            elif terminal_action is not None:
                raise ValueError("unexpected terminal action")
            db.execute("UPDATE execution_attempts SET phase=?,terminal_action=?,updated_at=? WHERE operation_id=?",
                       (phase,terminal_action,_now(),op))
            self._history(db,op,phase)

    @staticmethod
    def _container_history(db, op):
        """Closed, bounded evidence fields stored in existing append-only history."""
        data = {}
        for entry in db.execute("SELECT event FROM execution_history WHERE operation_id=? ORDER BY sequence",(op,)):
            fields = entry["event"].split("|")
            if fields[0] == "container_create_intent":
                data.update(name=fields[1],daemon=fields[2])
            elif fields[0] == "container_created":
                data["container_id"] = fields[1]
            elif fields[0] == "container_inactive_observed":
                data.update(inactive=True,exited=fields[2]=="exited",
                            exit_code=None if fields[3]=="none" else int(fields[3]),
                            normal=fields[4]=="normal")
            elif fields[0] == "container_removed":
                data["removed"] = True
        return data

    def _observe_container(self, op, event, payload):
        with self._write() as db:
            row = self._owned_pending(db,op)
            if row["phase"] != "runner_intent" or row["task_type"] != "test":
                raise ExecutionJournalBlocked("container observation does not match test attempt")
            state = self._container_history(db,op)
            expected_name,_ = container_identity(self.tenant_id,row["execution_id"])
            daemon = payload.get("daemon")
            cid = payload.get("container_id")
            if not isinstance(daemon,str) or not HEX64.fullmatch(daemon):
                raise ExecutionJournalBlocked("invalid container daemon fingerprint")
            if event == "container_create_intent":
                if state or payload.get("name") != expected_name:
                    raise ExecutionJournalBlocked("container create intent conflicts with attempt")
                self._history(db,op,f"{event}|{expected_name}|{daemon}")
                return
            if (state.get("daemon") != daemon or not isinstance(cid,str) or not HEX64.fullmatch(cid)):
                raise ExecutionJournalBlocked("container observation lacks bound create intent")
            if event == "container_created":
                if state.get("container_id") or payload.get("name") != expected_name:
                    raise ExecutionJournalBlocked("container creation identity conflicts")
                self._history(db,op,f"{event}|{cid}")
                return
            if state.get("container_id") != cid or state.get("removed"):
                raise ExecutionJournalBlocked("container observation ID conflicts")
            normal = payload.get("normal")
            if type(normal) is not bool:
                raise ExecutionJournalBlocked("invalid container outcome")
            if event == "container_inactive_observed":
                exited, code = payload.get("exited"),payload.get("exit_code")
                if (state.get("inactive") or type(exited) is not bool
                        or (exited and (type(code) is not int or not 0<=code<=255))
                        or (not exited and code is not None)):
                    raise ExecutionJournalBlocked("invalid container inactive evidence")
                if normal:
                    clean = db.execute("""SELECT 1 FROM execution_history WHERE operation_id=?
                        AND event IN ('windows_job_object:clean_scope_observed','posix_process_group:clean_scope_observed')""",(op,)).fetchone()
                    if not (exited and row["root_exit_observed"] and row["root_exit_code"]==code and clean):
                        raise ExecutionJournalBlocked("normal container exit does not match clean CLI exit")
                self._history(db,op,f"{event}|{cid}|{'exited' if exited else 'created'}|{code if exited else 'none'}|{'normal' if normal else 'cleanup'}")
            elif event == "container_removed":
                if state.get("inactive") is not True or state.get("normal") is not normal:
                    raise ExecutionJournalBlocked("container remove lacks matching inactive evidence")
                self._history(db,op,f"{event}|{cid}")

    def observe(self, op, event, payload):
        if event in ("container_create_intent","container_created","container_inactive_observed","container_removed"):
            return self._observe_container(op,event,payload)
        if event not in ("process_root_spawned","process_root_exited","process_root_exit_unobserved"):
            return
        pid, kind = payload.get("pid"), payload.get("kind")
        if type(pid) is not int or not 1 <= pid < 2**63:
            raise ValueError("invalid observed process ID")
        with self._write() as db:
            row = self._owned_pending(db,op)
            expected_kind = {"coding":"coding_agent","test":"container_cli"}.get(row["task_type"])
            if row["phase"] != "runner_intent" or kind != expected_kind:
                raise ExecutionJournalBlocked("process observation does not match attempt")
            if event == "process_root_spawned":
                if row["task_type"] == "test" and not self._container_history(db,op).get("container_id"):
                    raise ExecutionJournalBlocked("test CLI spawn requires observed container identity")
                if row["root_pid"] is not None:
                    raise ExecutionJournalBlocked("duplicate process spawn observation")
                db.execute("UPDATE execution_attempts SET root_pid=?,root_kind=?,updated_at=? WHERE operation_id=?",
                           (pid,kind,_now(),op))
            else:
                code = payload.get("exit_code")
                exited = event == "process_root_exited"
                if (row["root_pid"] != pid or row["root_kind"] != kind
                        or row["root_exit_observed"] or payload.get("process_tree_verified") is not False
                        or (exited and (type(code) is not int or not -2**63 <= code < 2**63))
                        or (not exited and code is not None)):
                    raise ExecutionJournalBlocked("process exit observation conflicts with spawn")
                db.execute("UPDATE execution_attempts SET root_exit_observed=?,root_exit_code=?,updated_at=? WHERE operation_id=?",
                           (int(exited),code,_now(),op))
            self._history(db,op,event)
            if event != "process_root_spawned" and "containment_kind" in payload:
                scope = payload["containment_kind"]
                empty = payload.get("contained_scope_empty_observed")
                residual = payload.get("scope_had_residual_processes")
                drained = payload.get("output_stream_closed")
                if (scope not in ("windows_job_object","posix_process_group")
                        or type(empty) is not bool or (residual is not None and type(residual) is not bool)
                        or type(drained) is not bool):
                    raise ExecutionJournalBlocked("invalid process scope evidence")
                if exited and empty and residual is False and drained:
                    outcome = "clean_scope_observed"
                elif residual is True:
                    outcome = "residual_processes_observed"
                else:
                    outcome = "scope_uncertain"
                self._history(db,op,f"{scope}:{outcome}")

    def settle(self, op, receipt):
        with self._write() as db:
            row = self._owned_pending(db,op)
            statuses = {"complete":{"succeeded"},"fail":{"retry_wait","dead_letter","cancelled"},
                        "cancelled":{"cancelled"}}
            if (row["phase"] != "terminal_pending" or not isinstance(receipt,dict)
                    or receipt.get("status") not in statuses.get(row["terminal_action"],set())
                    or any(receipt.get(key) != row[key] for key in
                           ("task_id","reservation_id","execution_id","fencing_token"))):
                raise ExecutionJournalBlocked("terminal receipt identity/status mismatch")
            db.execute("UPDATE execution_attempts SET phase='settled',terminal_status=?,updated_at=? WHERE operation_id=?",
                       (receipt["status"],_now(),op))
            self._history(db,op,"settled")

    def status(self, *, operation_id=None):
        """No credential probe, process kill, database creation or state change."""
        if operation_id is not None:
            _hex(operation_id,"operation_id")
        base = {"schema_version":1,"kind":"agent_node_execution_journal_status",
                "process_tree_verified":False,"release_authorized":False,"read_only":True}
        if not self.path.exists() and not self.path.is_symlink():
            return {**base,"initialized":False,"pending_count":None,"pending":[],"operation":None}
        with self._db(readonly=True) as db:
            db.execute("BEGIN")
            self._check_scope(db)
            pending = self._pending(db)
            detail = None
            if operation_id is not None:
                row = db.execute("SELECT * FROM execution_attempts WHERE operation_id=?",(operation_id,)).fetchone()
                if row is None:
                    raise KeyError("execution journal operation not found")
                detail = dict(row)
                if row["task_type"] == "test":
                    detail["container"] = self._container_history(db,operation_id)
                detail["history"] = [dict(r) for r in db.execute(
                    "SELECT sequence,event,occurred_at FROM execution_history WHERE operation_id=? ORDER BY sequence",
                    (operation_id,)).fetchall()]
            return {**base,"initialized":True,"pending_count":len(pending),
                    "pending":[dict(r) for r in pending],"operation":detail}

    def operator_close(self, *, operation_id, maintenance_id, evidence_ref,
                       confirm_service_disabled_and_stopped, confirm_all_processes_quiesced,
                       confirm_side_effects_reviewed, read_server_status, read_container_status=None):
        """Clear only a local latch after externally attested quiescence and
        exact drained maintenance. Never mutate the server or start a process.
        """
        _hex(operation_id,"operation_id")
        _hex(maintenance_id,"maintenance_id")
        if not isinstance(evidence_ref,str) or not _INCIDENT.fullmatch(evidence_ref):
            raise ValueError("invalid incident reference")
        if (confirm_service_disabled_and_stopped is not True or confirm_all_processes_quiesced is not True
                or confirm_side_effects_reviewed is not True):
            raise ValueError("all operator attestations are required")
        with _exclusive_lock(self.lock_path):
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                self._check_scope(db)
                row = db.execute("SELECT * FROM execution_attempts WHERE operation_id=?",(operation_id,)).fetchone()
                if row is None or row["instance_id"] != self.instance_id:
                    raise ExecutionJournalBlocked("operation or instance mismatch")
                if row["phase"] == "operator_closed":
                    if row["maintenance_id"] != maintenance_id or row["evidence_ref"] != evidence_ref:
                        raise ExecutionJournalBlocked("historical closure identity changed")
                    return {"operation_id":operation_id,"phase":"operator_closed","replayed":True,
                            "operator_attested":True,"process_tree_verified":False,
                            "server_mutated":False,"maintenance_resumed":False}
                if row["phase"] in _CLOSED:
                    raise ExecutionJournalBlocked("operation is already settled")
                remote = read_server_status()
                if (not isinstance(remote,dict) or remote.get("maintenance_id") != maintenance_id
                        or remote.get("maintenance_active") is not True or remote.get("drained") is not True
                        or any(type(remote.get(k)) is not int or remote[k] != 0
                               for k in ("active_tasks","reserved_slots","held_reservations"))):
                    raise ExecutionJournalBlocked("exact drained server maintenance required")
                if row["task_type"] == "test":
                    container = self._container_history(db,operation_id)
                    if container.get("daemon"):
                        if read_container_status is None:
                            raise ExecutionJournalBlocked("same-daemon container absence probe required")
                        observed = read_container_status(dict(row),container)
                        if (not isinstance(observed,dict) or observed.get("status")!="absent_observed"
                                or observed.get("daemon")!=container["daemon"]
                                or observed.get("container_id")!=container.get("container_id")):
                            raise ExecutionJournalBlocked("container absence not observed for exact attempt")
                db.execute("""UPDATE execution_attempts SET phase='operator_closed',maintenance_id=?,
                    evidence_ref=?,updated_at=? WHERE operation_id=?""",
                    (maintenance_id,evidence_ref,_now(),operation_id))
                self._history(db,operation_id,"operator_closed")
                return {"operation_id":operation_id,"phase":"operator_closed","replayed":False,
                        "operator_attested":True,"process_tree_verified":False,
                        "server_mutated":False,"maintenance_resumed":False}
