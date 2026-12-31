"""Docker daemon lifecycle evidence, independent of the attached CLI process.

The administrator controls the engine/daemon and image allowlist. Container
labels are correlation evidence, not a security boundary against daemon admins.
No cleanup by name, partial ID, broad label search or global prune is allowed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile

from lab_app.agent.process_scope import spawn_scope, execute_scope

PREFIX = "io.mizhike.lab005."
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX32 = re.compile(r"[0-9a-f]{32}")
INSPECT_FORMAT = ('{"id":{{json .Id}},"name":{{json .Name}},'
                  '"labels":{{json .Config.Labels}},"state":{{json .State}}}')


class ContainerEvidenceError(RuntimeError):
    """No safe lifecycle conclusion can be drawn."""


def container_identity(tenant_id, execution_id):
    if not isinstance(tenant_id, str) or not tenant_id or not isinstance(execution_id, str) or not HEX32.fullmatch(execution_id):
        raise ValueError("invalid container execution scope")
    tenant_hash = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()
    return ("lab005-" + tenant_hash[:16] + "-" + execution_id,
            {PREFIX+"managed":"1", PREFIX+"tenant":tenant_hash,
             PREFIX+"execution":execution_id})


class DockerLifecycle:
    def __init__(self, engine, *, tenant_id, execution_id, command_timeout=30):
        self.engine = engine
        self.name, self.labels = container_identity(tenant_id, execution_id)
        self.timeout = command_timeout
        self.config = None
        self.env = None
        self.daemon = None
        self.container_id = None

    def __enter__(self):
        self.config = tempfile.TemporaryDirectory(prefix="lab005-docker-")
        # Do not inherit DOCKER_HOST, contexts, TLS credentials, API keys, etc.
        self.env = {"PATH":os.environ.get("PATH",""), "HOME":self.config.name,
                    "USERPROFILE":self.config.name, "DOCKER_CONFIG":self.config.name}
        return self

    def __exit__(self, *_):
        self.config.cleanup()

    def _control(self, args):
        result = execute_scope(spawn_scope([self.engine, *args], env=self.env, merge_stderr=False),
            kind="container_control", timeout=self.timeout, max_output=128*1024,
            success_status="succeeded", cancelled=lambda:False)
        if result["status"] != "succeeded":
            raise ContainerEvidenceError(f"Docker control {args[0]} did not complete cleanly: {result['status']}")
        return result["output"].strip()

    def _daemon_id(self):
        raw = self._control(["info","--format","{{.ID}}"])
        if not re.fullmatch(r"[a-zA-Z0-9:._-]{8,128}",raw):
            raise ContainerEvidenceError("invalid daemon identity")
        return hashlib.sha256(raw.encode("ascii")).hexdigest()

    def connect(self, expected=None):
        actual = self._daemon_id()
        if expected is not None and actual != expected:
            raise ContainerEvidenceError("Docker daemon identity changed")
        self.daemon = actual
        return actual

    def check_daemon(self):
        if self.daemon is None or self._daemon_id() != self.daemon:
            raise ContainerEvidenceError("Docker daemon identity changed or is unknown")

    def _list(self, filter_value):
        self.check_daemon()
        raw = self._control(["ps","--all","--no-trunc","--filter",filter_value,
                             "--format","{{.ID}}"])
        ids = raw.splitlines() if raw else []
        if len(ids) != len(set(ids)) or any(not HEX64.fullmatch(x) for x in ids):
            raise ContainerEvidenceError("invalid Docker container list")
        return ids

    def by_name(self):
        return self._list("name=^/"+self.name+"$")

    def inspect(self, container_id):
        if not isinstance(container_id,str) or not HEX64.fullmatch(container_id):
            raise ContainerEvidenceError("invalid full container ID")
        self.check_daemon()
        try:
            data = json.loads(self._control(["inspect","--type","container","--format",
                                            INSPECT_FORMAT,container_id]))
            labels, state = data["labels"],data["state"]
            if (data["id"] != container_id or data["name"] != "/"+self.name
                    or not isinstance(labels, dict) or any(labels.get(k)!=v for k,v in self.labels.items())):
                raise ContainerEvidenceError("container identity/labels do not match attempt")
            if (not isinstance(state,dict) or state["Status"] not in
                    ("created","running","paused","restarting","removing","exited","dead")
                    or any(type(state[k]) is not bool for k in
                           ("Running","Paused","Restarting","Dead","OOMKilled"))
                    or type(state["ExitCode"]) is not int or not 0<=state["ExitCode"]<=255
                    or not isinstance(state["Error"],str)):
                raise ContainerEvidenceError("invalid daemon state evidence")
            return state
        except (ValueError, TypeError, KeyError) as exc:
            raise ContainerEvidenceError("invalid Docker inspect evidence") from exc

    @staticmethod
    def inactive(state):
        return (state["Status"] in ("created","exited") and
                not any(state[k] for k in ("Running","Paused","Restarting","Dead")))

    def create(self, args, observe, cancelled):
        self.connect()
        if self.by_name():
            raise ContainerEvidenceError("execution container already exists; inspect orphan")
        observe("container_create_intent", {"name":self.name,"daemon":self.daemon})
        if cancelled():
            raise ContainerEvidenceError("cancelled before container creation")
        self.check_daemon()
        if cancelled():
            raise ContainerEvidenceError("cancelled before container creation")
        options = ["--name",self.name]
        for key,value in self.labels.items():
            options.extend(["--label",key+"="+value])
        # Identity must be returned in full. An ambiguous create leaves an
        # intent in the journal and is never retried or cleaned by name.
        raw = self._control(["create",*options,*args])
        if not HEX64.fullmatch(raw):
            raise ContainerEvidenceError("Docker create did not return a full ID")
        state = self.inspect(raw)
        if state["Status"]!="created" or not self.inactive(state):
            raise ContainerEvidenceError("new container was not observed in created state")
        self.container_id = raw
        observe("container_created", {"container_id":raw,"name":self.name,"daemon":self.daemon})
        return raw

    def attach(self, cancelled):
        state = self.inspect(self.container_id)
        if state["Status"]!="created" or not self.inactive(state) or cancelled():
            raise ContainerEvidenceError("container start no longer authorized")
        return spawn_scope([self.engine,"start","--attach",self.container_id], env=self.env)

    def cleanup(self, result, observe):
        """Inspect exact ID, stop if necessary, remove, independently query absence.

        Even verified abnormal cleanup never authorizes success/retry.
        """
        cid = self.container_id
        if cid is None:
            raise ContainerEvidenceError("no verified container ID")
        state = self.inspect(cid)
        normal = bool(result and result.get("status") in ("passed","failed")
                      and result.get("root_exit_observed") is True
                      and result.get("contained_scope_empty_observed") is True
                      and result.get("scope_had_residual_processes") is False
                      and result.get("output_stream_closed") is True
                      and self.inactive(state) and state["Status"]=="exited"
                      and not state["OOMKilled"] and not state["Error"]
                      and result.get("exit_code")==state["ExitCode"])
        if not self.inactive(state):
            # Do not force-delete a possibly live container. Stop only the
            # exact inspected ID on the same daemon, and re-inspect.
            self.check_daemon()
            try:
                self._control(["stop","--time","2",cid])
            except ContainerEvidenceError:
                pass
            state = self.inspect(cid)
        if not self.inactive(state):
            raise ContainerEvidenceError("container is not verifiably inactive")
        exited = state["Status"]=="exited"
        observe("container_inactive_observed", {"container_id":cid,"daemon":self.daemon,
                    "exited":exited,"exit_code":state["ExitCode"] if exited else None,
                    "normal":normal})
        self.check_daemon()
        # No --force or other container; remove only anonymous volumes
        # associated with this container. Ordinary rm fails if restarted.
        self._control(["rm","--volumes",cid])
        if self._list("id="+cid) or self.by_name():
            raise ContainerEvidenceError("container absence was not observed")
        observe("container_removed", {"container_id":cid,"daemon":self.daemon,
                                      "normal":normal})
        return {"container_id":cid,"container_exit_verified":exited,
                "container_removed_verified":True,"container_normal_exit_verified":normal,
                "container_exit_code":state["ExitCode"] if exited else None}

    def orphan_status(self, *, daemon, known_id=None):
        """Read-only, exact attempt lookup; absence is not release authorization."""
        if not isinstance(daemon,str) or not HEX64.fullmatch(daemon):
            raise ContainerEvidenceError("invalid recorded daemon fingerprint")
        if known_id is not None and (not isinstance(known_id,str) or not HEX64.fullmatch(known_id)):
            raise ContainerEvidenceError("invalid recorded container ID")
        self.connect(expected=daemon)
        ids = self.by_name()
        if not ids:
            if known_id is not None and self._list("id="+known_id):
                raise ContainerEvidenceError("known container still exists with different name")
            return {"status":"absent_observed","container_id":known_id}
        if len(ids)!=1 or (known_id is not None and ids[0]!=known_id):
            raise ContainerEvidenceError("container name/recorded ID conflict")
        state = self.inspect(ids[0])
        return {"status":"container_observed","container_id":ids[0],
                "daemon_state":state["Status"],"running":state["Running"],
                "exit_code":state["ExitCode"] if state["Status"]=="exited" else None}
