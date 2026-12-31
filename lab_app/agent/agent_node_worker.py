"""LAB-005I-02: Agent Node HTTPS client and local execution worker.

The worker owns only its local checkout/Worktrees and allowlisted Runtime
runners. Server identity and tenant scope are derived from the enrolled Node
credential; local filesystem paths never leave this process.
"""
from __future__ import annotations

import json
import os
import threading
import time
import re
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


def _validate_base_url(base_url: str) -> str:
    if not isinstance(base_url, str):
        raise ValueError("base_url must be text")
    parsed = urlsplit(base_url)
    local_http = parsed.scheme == "http" and parsed.hostname in {
        "localhost", "127.0.0.1", "::1"
    }
    if (parsed.scheme != "https" and not local_http) or not parsed.netloc:
        raise ValueError("Agent Node API must use HTTPS (HTTP is allowed only for loopback)")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("base_url must not contain credentials, query, or fragment")
    return base_url.rstrip("/")


class NodeApiError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class AgentNodeApiClient:
    def __init__(self, *, base_url: str, node_id: str, node_secret: str,
                 timeout_seconds: int = 30):
        base_url = _validate_base_url(base_url)
        if not isinstance(node_id, str) or not node_id.strip():
            raise ValueError("node_id is required")
        if not isinstance(node_secret, str) or not node_secret.strip():
            raise ValueError("node_secret is required")
        if not 1 <= timeout_seconds <= 120:
            raise ValueError("timeout_seconds must be between 1 and 120")
        self.base_url = base_url
        self.node_id = node_id
        self._node_secret = node_secret
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def enroll(*, base_url: str, enrollment_code: str, instance_id: str,
               os_arch: str | None = None, metadata: dict | None = None,
               timeout_seconds: int = 30) -> dict:
        base_url = _validate_base_url(base_url)
        body = {"enrollment_code": enrollment_code, "instance_id": instance_id,
                "os_arch": os_arch, "metadata": metadata or {}}
        request = Request(
            base_url + "/api/agent-nodes/enroll",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise NodeApiError(exc.code, "Agent Node enrollment request failed") from None
        except URLError:
            raise NodeApiError(503, "Agent Node enrollment service is unavailable") from None

    def _request(self, method: str, path: str, *, body: dict | None = None,
                 params: dict | None = None):
        url = self.base_url + path
        if params:
            url += "?" + urlencode(params)
        data = None if body is None else json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        request = Request(url, data=data, method=method, headers={
            "Authorization": "Bearer " + self._node_secret,
            "X-Agent-Node-ID": self.node_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except HTTPError as exc:
            # Never echo response bodies: they may contain internal diagnostics.
            raise NodeApiError(exc.code, "Agent Node API request was rejected") from None
        except URLError:
            raise NodeApiError(503, "Agent Node API is unavailable") from None

    def activate(self, instance_id: str):
        return self._request("POST", "/api/agent-nodes/instance/activate",
                             body={"instance_id": instance_id})

    def heartbeat(self, *, instance_id: str, agent_version: str,
                  metadata: dict | None = None):
        return self._request("POST", "/api/agent-nodes/heartbeat", body={
            "instance_id": instance_id, "agent_version": agent_version,
            "metadata": metadata or {},
        })

    def report_runtime(self, *, instance_id: str, runtime_id: str,
                       version: str, capabilities: list[str]):
        return self._request("POST", "/api/agent-nodes/runtimes/report", body={
            "instance_id": instance_id, "runtime_id": runtime_id,
            "version": version, "capabilities": capabilities,
        })

    def maintenance_status(self, *, instance_id: str):
        return self._request("GET", "/api/agent-nodes/maintenance",
                             params={"instance_id": instance_id})

    def claim(self, *, instance_id: str, runtime_id: str, wait_seconds: int = 10):
        response = self._request("POST", "/api/agent-nodes/tasks/claim", body={
            "instance_id": instance_id, "runtime_id": runtime_id,
            "wait_seconds": wait_seconds, "execution_protocol": 2 if os.name == "nt" else 3,
        })
        if (not isinstance(response, dict) or "task" not in response
                or (response["task"] is not None and not isinstance(response["task"], dict))):
            raise NodeApiError(502, "Agent Node claim response is invalid")
        return response["task"]

    def assign_workspace(self, *, task_id: str, instance_id: str,
                         fencing_token: int, workspace_id: str, execution_id: str):
        return self._request("POST", f"/api/agent-nodes/tasks/{task_id}/workspace",
                             body={"instance_id": instance_id,
                                   "fencing_token": fencing_token, "execution_id": execution_id,
                                   "workspace_id": workspace_id})

    def start(self, *, task_id: str, instance_id: str, fencing_token: int, execution_id: str):
        return self._request("POST", f"/api/agent-nodes/tasks/{task_id}/start",
                             body={"instance_id": instance_id,
                                   "fencing_token": fencing_token, "execution_id": execution_id})

    def renew(self, *, task_id: str, instance_id: str,
              fencing_token: int, lease_seconds: int, execution_id: str):
        return self._request("POST", f"/api/agent-nodes/tasks/{task_id}/renew",
                             body={"instance_id": instance_id,
                                   "fencing_token": fencing_token, "execution_id": execution_id,
                                   "lease_seconds": lease_seconds})

    def get_task(self, *, task_id: str, instance_id: str, fencing_token: int, execution_id: str):
        return self._request("GET", f"/api/agent-nodes/tasks/{task_id}",
                             params={"instance_id": instance_id,
                                     "fencing_token": fencing_token, "execution_id": execution_id})

    def event(self, *, task_id: str, instance_id: str, fencing_token: int,
              execution_id: str, sequence: int, event_type: str, payload: dict):
        return self._request("POST", f"/api/agent-nodes/tasks/{task_id}/events",
                             body={"instance_id": instance_id,
                                   "fencing_token": fencing_token,
                                   "execution_id": execution_id,
                                   "sequence": sequence, "event_type": event_type,
                                   "payload": payload})

    def complete(self, *, task_id: str, instance_id: str,
                 fencing_token: int, result: dict, execution_id: str, change_package: dict | None = None):
        body = {"instance_id": instance_id, "fencing_token": fencing_token,
                "execution_id": execution_id, "result": result}
        if change_package is not None:
            body["change_package"] = change_package
        return self._request("POST", f"/api/agent-nodes/tasks/{task_id}/complete", body=body)

    def fail(self, *, task_id: str, instance_id: str, fencing_token: int,
             error_code: str, error: str, execution_id: str):
        return self._request("POST", f"/api/agent-nodes/tasks/{task_id}/fail",
                             body={"instance_id": instance_id,
                                   "fencing_token": fencing_token, "execution_id": execution_id,
                                   "error_code": error_code, "error": error[:2000]})

    def acknowledge_cancel(self, *, task_id: str, instance_id: str,
                           fencing_token: int, execution_id: str):
        return self._request("POST", f"/api/agent-nodes/tasks/{task_id}/cancelled",
                             body={"instance_id": instance_id,
                                   "fencing_token": fencing_token, "execution_id": execution_id})


class AgentNodeWorker:
    def __init__(self, *, api_client: AgentNodeApiClient, node_id: str,
                 instance_id: str, tenant_id: str, runtime_id: str,
                 runtime_version: str, capabilities: list[str],
                 workspace_manager, coding_runner, sandbox_runner=None,
                 test_profile_id: str | None = None,
                 review_handler: Callable[[dict], dict] | None = None,
                 lease_seconds: int = 60, poll_wait_seconds: int = 10,
                 agent_version: str = "lab-agent-node/0.1",
                 activate_on_initialize: bool = True, execution_journal=None):
        if not 10 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 10 and 3600")
        if not 0 <= poll_wait_seconds <= 20:
            raise ValueError("poll_wait_seconds must be between 0 and 20")
        self.api = api_client
        self.node_id = node_id
        self.instance_id = instance_id
        self.tenant_id = tenant_id
        self.runtime_id = runtime_id
        self.runtime_version = runtime_version
        self.capabilities = list(capabilities)
        self.workspace_manager = workspace_manager
        self.coding_runner = coding_runner
        self.sandbox_runner = sandbox_runner
        self.test_profile_id = test_profile_id
        self.review_handler = review_handler
        self.lease_seconds = lease_seconds
        self.poll_wait_seconds = poll_wait_seconds
        self.agent_version = agent_version
        self.activate_on_initialize = activate_on_initialize
        self.execution_journal = execution_journal

    def initialize(self):
        if self.activate_on_initialize:
            self.api.activate(self.instance_id)
        self.api.report_runtime(
            instance_id=self.instance_id, runtime_id=self.runtime_id,
            version=self.runtime_version, capabilities=self.capabilities)
        return self.api.heartbeat(
            instance_id=self.instance_id, agent_version=self.agent_version,
            metadata={"runtime_id": self.runtime_id, "runtime_version": self.runtime_version})

    @staticmethod
    def _coding_prompt(task: dict) -> str:
        item = task.get("payload", {}).get("work_item", {})
        title = item.get("title", "Approved development task")
        description = item.get("description", "")
        evidence = item.get("completion_evidence", [])
        return (
            f"Implement the approved work item: {title}\n\n"
            f"Requirements:\n{description}\n\n"
            f"Completion evidence:\n" + "\n".join(f"- {x}" for x in evidence) +
            "\n\nFollow the repository's existing conventions. Run relevant local "
            "checks where available. Do not commit, push, merge, release, or deploy."
        )

    def run_once(self) -> dict | None:
        journal = self.execution_journal
        # Persist intent BEFORE the request; a lost claim response is an
        # unresolved operation even when we do not know its task identity.
        operation = journal.begin_claim() if journal is not None else None
        try:
            task = self.api.claim(
                instance_id=self.instance_id, runtime_id=self.runtime_id,
                wait_seconds=self.poll_wait_seconds)
            if task is None:
                if journal is not None:
                    journal.no_task(operation)
                return None
            if journal is not None:
                journal.bind_claim(operation,task)
        except Exception:
            if journal is None:
                raise
            return {"task_id":None,"status":"claim_uncertain"}
        task_id = task["task_id"]
        fencing = task["fencing_token"]
        task_type = task["task_type"]
        workspace_id = task.get("workspace_id")
        stop_renewal = threading.Event()
        cancel_event = threading.Event()
        cancel_requested = threading.Event()
        lease_lost = threading.Event()
        execution_id = task.get("execution_id")
        if (not isinstance(execution_id, str) or not re.fullmatch(r"[a-f0-9]{32}", execution_id)
                or not isinstance(task.get("reservation_id"), str)
                or not re.fullmatch(r"[a-f0-9]{32}", task["reservation_id"])):
            # An old/malformed server cannot authorize local execution.
            return {"task_id": task_id, "status": "execution_binding_missing"}
        sequence_lock = threading.Lock()
        sequence = 0

        def phase(name, **kwargs):
            if journal is not None:
                journal.advance(operation,name,**kwargs)

        def terminal(action, call, **kwargs):
            phase("terminal_pending",terminal_action=action)
            receipt = call(**kwargs)
            if journal is not None:
                journal.settle(operation,receipt)
            return receipt

        def report_event(event_type: str, payload: dict):
            nonlocal sequence
            with sequence_lock:
                sequence += 1
                current_sequence = sequence
            try:
                if journal is not None:
                    journal.observe(operation,event_type,payload)
                self.api.event(
                    task_id=task_id, instance_id=self.instance_id,
                    fencing_token=fencing, execution_id=execution_id,
                    sequence=current_sequence, event_type=event_type, payload=payload)
            except Exception:
                lease_lost.set()
                cancel_event.set()

        def emit(chunk: str):
            report_event("output", {"text": chunk[:8192]})

        # Validate the binding before any local workspace mutation (a claim
        # response can arrive after the lease expired or cancellation began).
        try:
            state = self.api.renew(
                task_id=task_id, instance_id=self.instance_id, fencing_token=fencing,
                execution_id=execution_id, lease_seconds=self.lease_seconds)
            if state.get("status") == "cancel_requested":
                terminal("cancelled",self.api.acknowledge_cancel,task_id=task_id,
                    instance_id=self.instance_id,fencing_token=fencing,execution_id=execution_id)
                return {"task_id": task_id, "status": "cancelled"}
            if state.get("status") != "claimed":
                return {"task_id": task_id, "status": "execution_binding_invalid"}
        except Exception:
            return {"task_id": task_id, "status": "lease_lost"}

        def renew_loop():
            interval = max(2.0, self.lease_seconds / 3)
            while not stop_renewal.wait(interval):
                try:
                    # Renew while the task is still claimed as well as while
                    # the local Worktree is being provisioned.
                    self.api.renew(
                        task_id=task_id, instance_id=self.instance_id,
                        fencing_token=fencing, execution_id=execution_id, lease_seconds=self.lease_seconds)
                    self.api.heartbeat(
                        instance_id=self.instance_id, agent_version=self.agent_version,
                        metadata={"runtime_id": self.runtime_id,
                                  "runtime_version": self.runtime_version})
                    state = self.api.get_task(
                        task_id=task_id, instance_id=self.instance_id,
                        fencing_token=fencing, execution_id=execution_id)
                    if state.get("status") == "cancel_requested":
                        cancel_requested.set()
                        cancel_event.set()
                        return
                except Exception:
                    lease_lost.set()
                    cancel_event.set()
                    return

        renewer = threading.Thread(target=renew_loop, daemon=True)
        renewer.start()
        try:
            expected_base = None
            if task_type in ("coding", "test"):
                phase("workspace_intent")
                payload = task["payload"]
                # Existing planner rows without an approved baseline must not
                # fall back to a mutable branch on a newer worker.
                if any(key in payload for key in ("baseline_required", "base_commit", "artifact_refs")):
                    from lab_app.agent.workspace import require_commit_sha
                    if payload.get("baseline_required") is not True:
                        raise PermissionError("SoftwareRun execution baseline approval is missing")
                    expected_base = require_commit_sha(payload.get("base_commit"))
                def verify_base():
                    return self.workspace_manager.verify_workspace_baseline(
                        workspace_id, tenant_id=self.tenant_id, project_id=task["project_id"],
                        repository_id=payload["repository_id"], expected_base_commit=expected_base)
                if workspace_id is None:
                    pinned = {"expected_base_commit": expected_base} if expected_base is not None else {}
                    workspace = self.workspace_manager.create_worktree(
                        repository_id=payload["repository_id"],
                        tenant_id=self.tenant_id, project_id=task["project_id"],
                        task_id=task_id, base_ref=expected_base or payload["target_branch"], **pinned)
                    workspace_id = workspace["workspace_id"]
                    if expected_base is not None:
                        verify_base()
                    if cancel_requested.is_set() or lease_lost.is_set():
                        raise PermissionError("task lease or cancellation changed during workspace setup")
                    self.api.assign_workspace(
                        task_id=task_id, instance_id=self.instance_id,
                        fencing_token=fencing, execution_id=execution_id, workspace_id=workspace_id)
                else:
                    if expected_base is not None:
                        verify_base()
                    else:
                        self.workspace_manager._workspace(workspace_id, self.tenant_id)
            if lease_lost.is_set():
                return {"task_id": task_id, "status": "lease_lost"}
            if cancel_requested.is_set():
                terminal("cancelled",self.api.acknowledge_cancel,
                    task_id=task_id, instance_id=self.instance_id,
                    fencing_token=fencing, execution_id=execution_id)
                return {"task_id": task_id, "status": "cancelled"}
            phase("start_intent")
            self.api.start(task_id=task_id, instance_id=self.instance_id,
                           fencing_token=fencing, execution_id=execution_id)

            if cancel_event.is_set():
                return {"task_id": task_id, "status": "lease_lost"}
            phase("runner_intent")
            if task_type == "coding":
                result = self.coding_runner.run(
                    agent_id=self.runtime_id, workspace_id=workspace_id,
                    tenant_id=self.tenant_id, prompt=self._coding_prompt(task),
                    on_output=emit, cancel_event=cancel_event,
                    execution_id=execution_id, process_observer=report_event)
            elif task_type == "test":
                if self.sandbox_runner is None or not self.test_profile_id:
                    raise RuntimeError("sandbox test profile is not configured")
                result = self.sandbox_runner.run(
                    profile_id=self.test_profile_id, workspace_id=workspace_id,
                    tenant_id=self.tenant_id, cancel_event=cancel_event,
                    on_output=emit, execution_id=execution_id, process_observer=report_event)
            elif task_type == "review":
                if self.review_handler is None:
                    raise RuntimeError("review handler is not configured")
                result = self.review_handler(task)
                if not isinstance(result, dict):
                    raise TypeError("review handler must return an object")
            else:
                raise ValueError("unsupported Agent task type")

            if lease_lost.is_set():
                return {"task_id": task_id, "status": "lease_lost"}
            if task_type in ("coding", "test") and (
                    result.get("root_exit_observed") is not True
                    or result.get("contained_scope_empty_observed") is not True
                    or result.get("scope_had_residual_processes") is not False
                    or result.get("output_stream_closed") is not True
                    or (task_type == "test" and (result.get("container_normal_exit_verified") is not True
                        or result.get("container_exit_verified") is not True
                        or result.get("container_removed_verified") is not True))
                    or result.get("status") in ("cancelled", "timed_out", "output_limited", "execution_uncertain")
                    or cancel_requested.is_set()):
                # A root exit alone does not establish descendant/container
                # exit after an abnormal stop. Do not auto-release/retry.
                return {"task_id": task_id, "status": "execution_uncertain"}
            if cancel_requested.is_set():
                terminal("cancelled",self.api.acknowledge_cancel,
                    task_id=task_id, instance_id=self.instance_id,
                    fencing_token=fencing, execution_id=execution_id)
                return {"task_id": task_id, "status": "cancelled"}
            if expected_base is not None:
                # If the agent moved HEAD or the Worktree identity changed, do
                # not release/retry as an ordinary success or ordinary failure.
                result["base_commit_verified"] = verify_base()
                result["workspace_id"] = workspace_id
            successful = result.get("status") in ("succeeded", "passed", "approved")
            if successful:
                exchange = {}
                if task_type == "coding" and task["payload"].get("change_package_required") is True:
                    from lab_app.agent.change_package import capture_change_package
                    exchange["change_package"] = capture_change_package(self.workspace_manager, identity={
                        "tenant_id": self.tenant_id, "project_id": task["project_id"],
                        "run_id": task["run_id"], "repository_id": payload["repository_id"],
                        "base_commit": expected_base, "task_id": task_id, "node_id": self.node_id,
                        "instance_id": self.instance_id, "workspace_id": workspace_id,
                        "execution_id": execution_id, "fencing_token": fencing})
                completed = terminal("complete",self.api.complete,
                    task_id=task_id, instance_id=self.instance_id,
                    fencing_token=fencing, execution_id=execution_id, result=result, **exchange)
                return {"task_id": task_id, "status": completed["status"],
                        "result": result}
            status = result.get("status", "failed")
            failed = terminal("fail",self.api.fail,
                task_id=task_id, instance_id=self.instance_id,
                fencing_token=fencing, execution_id=execution_id, error_code=str(status).upper()[:100],
                error=result.get("error") or "Agent task did not pass")
            return {"task_id": task_id, "status": failed["status"],
                    "result": result}
        except Exception:
            # A transport failure, runner exception or lost terminal response
            # is not proof of process exit. Preserve worktree and reservation;
            # stop renewals and let the existing quarantine process resolve it.
            return {"task_id": task_id, "status":
                    "lease_lost" if lease_lost.is_set() else "execution_uncertain"}
        finally:
            stop_renewal.set()
            renewer.join(timeout=2)

    def run_forever(self, stop_event: threading.Event, *, idle_seconds: float = 1.0):
        if not isinstance(stop_event, threading.Event):
            raise ValueError("stop_event must be a threading.Event")
        if self.execution_journal is not None:
            with self.execution_journal.worker_session():
                return self._poll_loop(stop_event,idle_seconds=idle_seconds)
        return self._poll_loop(stop_event,idle_seconds=idle_seconds)

    def _poll_loop(self, stop_event, *, idle_seconds):
        self.initialize()
        backoff = 1.0
        while not stop_event.is_set():
            try:
                self.api.heartbeat(
                    instance_id=self.instance_id, agent_version=self.agent_version,
                    metadata={"runtime_id": self.runtime_id,
                              "runtime_version": self.runtime_version})
                result = self.run_once()
                backoff = 1.0
                if result is None:
                    stop_event.wait(idle_seconds)
                elif result["status"] in ("lease_lost", "execution_uncertain", "claim_uncertain",
                                          "execution_binding_missing", "execution_binding_invalid"):
                    # Persisted unsettled intent also blocks subsequent CLI
                    # restarts against this protected data directory.
                    stop_event.set()
                    return
            except NodeApiError:
                stop_event.wait(backoff)
                backoff = min(backoff * 2, 30.0)

