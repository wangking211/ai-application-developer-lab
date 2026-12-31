"""LAB-005I-03: cross-platform Agent Node bootstrap and foreground runner.

Secrets are stored through the OS credential backend (keyring), never in the
JSON configuration. The process is intended to be supervised by systemd,
Windows Service Wrapper, or launchd.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from lab_app.agent.agent_node_worker import AgentNodeApiClient, AgentNodeWorker
from lab_app.agent.execution_journal import ExecutionJournal, journal_path
from lab_app.agent.coding_agent import AgentCommandConfig, CodingAgentRunner
from lab_app.agent.sandbox import ContainerTestRunner, TestProfile
from lab_app.agent.state_store import SQLiteStateStore
from lab_app.agent.workspace import WorkspaceManager
from lab_app.agent.runtime_discovery import discover_all, discover_runtime
from lab_app.agent.runtime_launch import normalize_version

from lab_app.agent.node_credentials import OSSecretStore, SERVICE_NAME
from lab_app.agent.node_diagnostics import diagnose, process_identity, service_identity_status, startup_evidence


def _load_config(path: str | Path) -> tuple[Path, dict[str, Any]]:
    config_path = Path(path).expanduser().resolve()
    if not config_path.is_file():
        raise FileNotFoundError(f"configuration file not found: {config_path}")
    data = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("configuration root must be an object")
    required = ("server_url", "tenant_id", "runtime_id", "runtime_version",
                "capabilities", "workspace_root", "state_db", "repositories",
                "coding_agent")
    missing = [key for key in required if key not in data]
    if missing:
        raise ValueError("configuration missing required fields: " + ", ".join(missing))
    return config_path, data


def _save_config(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    temporary.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _resolve_runtime_env(coding: dict, secret_store=None) -> dict[str, str]:
    runtime_env = dict(coding.get("extra_env", {}))
    if any(token in str(key).upper() for key in runtime_env
           for token in ("API_KEY", "ACCESS_TOKEN", "REFRESH_TOKEN", "PASSWORD",
                         "SECRET", "PRIVATE_KEY", "CREDENTIAL")):
        raise ValueError("sensitive Runtime values must use coding_agent.secret_env and OS Keyring")
    if any(not isinstance(key, str) or not isinstance(value, str)
           for key, value in runtime_env.items()):
        raise ValueError("coding_agent.extra_env must contain non-secret string values only")
    secret_env = coding.get("secret_env", {})
    if not isinstance(secret_env, dict):
        raise ValueError("coding_agent.secret_env must map environment names to keyring accounts")
    store = secret_store
    for env_name, account_name in secret_env.items():
        if not isinstance(env_name, str) or not isinstance(account_name, str):
            raise ValueError("secret_env entries must be string mappings")
        if store is None:
            store = OSSecretStore()
        runtime_env[env_name] = store.get(account_name)
    return runtime_env


def enroll(config_path: str) -> dict:
    path, config = _load_config(config_path)
    if config.get("node_id"):
        raise ValueError("this configuration is already enrolled; revoke it before re-enrollment")
    # Preflight the secure credential backend before consuming the one-time code.
    store = OSSecretStore()
    code = getpass.getpass("One-time MindOS enrollment code: ").strip()
    if not code:
        raise ValueError("enrollment code is required")
    instance_id = "node-boot-" + uuid.uuid4().hex
    registration = AgentNodeApiClient.enroll(
        base_url=config["server_url"], enrollment_code=code,
        instance_id=instance_id, os_arch=f"{sys.platform}-{os.name}",
        metadata={"agent_version": "lab-agent-node/0.1"})
    node = registration.get("node")
    secret = registration.get("node_secret")
    if not isinstance(node, dict) or not node.get("node_id") or not isinstance(secret, str):
        raise RuntimeError("enrollment response did not contain Node credentials")
    store.set(node["node_id"], secret)
    config["node_id"] = node["node_id"]
    config["instance_id"] = instance_id
    try:
        _save_config(path, config)
    except Exception:
        store.delete(node["node_id"])
        raise RuntimeError(
            "Node enrollment succeeded but local configuration could not be saved; "
            "ask an administrator to revoke the new Node credential before retrying")
    return {"node_id": node["node_id"], "instance_id": instance_id,
            "credential_store": "OS keyring", "secret_written_to_config": False}


def _runtime_template(runtime_id,coding):
    if "argv_template" in coding:
        if not isinstance(coding["argv_template"],list):
            raise ValueError("coding_agent.argv_template must be an array")
        return tuple(coding["argv_template"])
    defaults={"codex":("exec","--json","--sandbox","workspace-write","--","{prompt}"),
              "opencode":("run","--format","json","--","{prompt}")}
    if runtime_id not in defaults:
        raise ValueError("custom runtime requires an administrator-configured argv_template")
    return defaults[runtime_id]


def runtime_probe(config_path):
    """Explicit version probe of the configured entry, without keyring or server."""
    _,config=_load_config(config_path)
    coding=config["coding_agent"]
    runtime_id=config["runtime_id"]
    result=discover_runtime(runtime_id,executable=coding["executable"],
        npm_package_root=coding.get("npm_package_root"),node_executable=coding.get("node_executable")).to_dict()
    result.pop("executable",None)
    expected=normalize_version(runtime_id,config["runtime_version"])
    result["configured_version_matches"]=result["status"]=="detected" and expected==result["version"]
    result["credential_probe"]="not_requested"
    result["task_authorization"]="not_checked"
    return result


def build_worker(config_path: str):
    path, config = _load_config(config_path)
    node_id = config.get("node_id")
    instance_id = config.get("instance_id")
    if not node_id or not instance_id:
        raise ValueError("Node is not enrolled; run the enroll command first")
    secret = OSSecretStore().get(node_id)
    api = AgentNodeApiClient(
        base_url=config["server_url"], node_id=node_id, node_secret=secret,
        timeout_seconds=int(config.get("api_timeout_seconds", 30)))

    local_state_path = Path(config["state_db"]).expanduser()
    workspace_root = Path(config["workspace_root"]).expanduser()
    state = SQLiteStateStore(local_state_path)
    manager = WorkspaceManager(workspace_root, state_store=state)
    for item in config["repositories"]:
        if not isinstance(item, dict):
            raise ValueError("repository entries must be objects")
        manager.register_repository(
            repository_id=item["repository_id"], tenant_id=config["tenant_id"],
            project_id=item["project_id"], local_path=item["local_path"],
            default_branch=item.get("default_branch", "main"))

    coding = config["coding_agent"]
    if normalize_version(config["runtime_id"],config["runtime_version"]) is None:
        raise ValueError("runtime_version must be the exact version reported by the runtime probe")
    runtime_env = _resolve_runtime_env(coding)
    command = AgentCommandConfig(
        agent_id=config["runtime_id"],
        executable=coding["executable"],
        argv_template=_runtime_template(config["runtime_id"],coding),
        expected_version=config["runtime_version"],
        npm_package_root=coding.get("npm_package_root"),
        node_executable=coding.get("node_executable"),
        secret_env_names=tuple(coding.get("secret_env",{})),
        timeout_seconds=int(coding.get("timeout_seconds", 1800)),
        max_output_bytes=int(coding.get("max_output_bytes", 512 * 1024)),
        extra_env=runtime_env,
    )
    coding_runner = CodingAgentRunner(manager, [command])

    sandbox_config = config.get("sandbox")
    sandbox_runner = None
    test_profile_id = None
    capabilities = config["capabilities"]
    if not isinstance(capabilities, list) or any(not isinstance(x, str) for x in capabilities):
        raise ValueError("capabilities must be a list of strings")
    if "test" in capabilities and not sandbox_config:
        raise ValueError("test capability requires an administrator-configured sandbox profile")
    if "review" in capabilities:
        raise ValueError("review capability requires an explicit review_handler integration; remove it until configured")
    if sandbox_config:
        profile = TestProfile(
            profile_id=sandbox_config["profile_id"],
            image=sandbox_config["image"],
            argv=tuple(sandbox_config["argv"]),
            timeout_seconds=int(sandbox_config.get("timeout_seconds", 600)),
            memory_limit=sandbox_config.get("memory_limit", "1g"),
            cpu_limit=sandbox_config.get("cpu_limit", "2"),
            pids_limit=int(sandbox_config.get("pids_limit", 128)),
            tmpfs_size=sandbox_config.get("tmpfs_size", "256m"),
        )
        sandbox_runner = ContainerTestRunner(
            manager, [profile], engine=sandbox_config.get("engine", "docker"))
        test_profile_id = profile.profile_id

    worker = AgentNodeWorker(
        api_client=api, node_id=node_id, instance_id=instance_id,
        tenant_id=config["tenant_id"], runtime_id=config["runtime_id"],
        runtime_version=coding_runner.verified[config["runtime_id"]],
        capabilities=capabilities, workspace_manager=manager,
        coding_runner=coding_runner, sandbox_runner=sandbox_runner,
        test_profile_id=test_profile_id,
        lease_seconds=int(config.get("lease_seconds", 60)),
        poll_wait_seconds=int(config.get("poll_wait_seconds", 10)),
        agent_version=config.get("agent_version", "lab-agent-node/0.1"),
        execution_journal=ExecutionJournal(journal_path(local_state_path),
            tenant_id=config["tenant_id"],node_id=node_id,instance_id=instance_id),
    )
    return worker, manager, state


def maintenance_status(config_path: str, *, require_ledger=False) -> dict:
    """Query the enrolled Node's gate without creating a Worker or SQLite state."""
    _, config = _load_config(config_path)
    return _maintenance_status_for_config(config,require_ledger=require_ledger)


def _maintenance_status_for_config(config, *, require_ledger=False):
    import re
    node_id, instance_id = config.get("node_id"), config.get("instance_id")
    if not all(isinstance(value, str) and value.strip() for value in (node_id, instance_id)):
        raise ValueError("Node is not enrolled")
    api = AgentNodeApiClient(
        base_url=config["server_url"], node_id=node_id,
        node_secret=OSSecretStore().get(node_id),
        timeout_seconds=int(config.get("api_timeout_seconds", 30)))
    raw = api.maintenance_status(instance_id=instance_id)
    if not isinstance(raw, dict) or raw.get("node_id") != node_id or raw.get("instance_id") != instance_id:
        raise ValueError("maintenance response identity mismatch")
    gate = raw.get("maintenance_active")
    generation = raw.get("maintenance_id")
    slots, tasks = raw.get("reserved_slots"), raw.get("active_tasks")
    # Older servers omitted this field; modern servers include held ledger rows.
    if require_ledger and "held_reservations" not in raw:
        raise ValueError("server ledger status required")
    held = raw.get("held_reservations", 0)
    if (type(gate) is not bool or
            (gate and (not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation))) or
            (not gate and generation is not None) or
            type(slots) is not int or slots < 0 or type(tasks) is not int or tasks < 0
            or type(held) is not int or held < 0):
        raise ValueError("invalid maintenance status contract")
    drained = gate and slots == 0 and tasks == 0 and held == 0
    if raw.get("drained") is not drained:
        raise ValueError("inconsistent maintenance status")
    # Return a closed schema, never raw server content or credentials.
    return {"schema_version": 1, "kind": "agent_node_maintenance_status",
            "maintenance_active": gate, "maintenance_id": generation,
            "reserved_slots": slots, "active_tasks": tasks, "held_reservations": held, "drained": drained}


def _journal_for_config(config):
    return ExecutionJournal(journal_path(config["state_db"]),
        tenant_id=config["tenant_id"],node_id=config.get("node_id"),
        instance_id=config.get("instance_id"))


def execution_journal_status(config_path, *, operation_id=None):
    _, config = _load_config(config_path)
    return _journal_for_config(config).status(operation_id=operation_id)


def _execution_container_probe(config, detail, evidence):
    from lab_app.agent.container_lifecycle import DockerLifecycle
    import shutil
    if not evidence.get("daemon"):
        return {"status":"create_intent_unrecorded"}
    sandbox = config.get("sandbox")
    if not isinstance(sandbox,dict):
        raise ValueError("sandbox configuration required")
    engine = shutil.which(sandbox.get("engine","docker"))
    if not engine:
        raise FileNotFoundError("configured engine not present")
    with DockerLifecycle(engine,tenant_id=config["tenant_id"],
                         execution_id=detail["execution_id"]) as life:
        observed = life.orphan_status(daemon=evidence["daemon"],known_id=evidence.get("container_id"))
        return {**observed,"daemon":life.daemon}


def execution_container_status(config_path, *, operation_id):
    """Read only one journal-bound execution on the recorded Docker daemon."""
    _,config = _load_config(config_path)
    detail = _journal_for_config(config).status(operation_id=operation_id)["operation"]
    if not detail or detail["task_type"] != "test":
        raise ValueError("operation is not a bound test attempt")
    result = {"kind":"agent_node_execution_container_status","operation_id":operation_id,
              "read_only":True,"release_authorized":False,"container_mutated":False}
    return {**result,**_execution_container_probe(config,detail,detail.get("container",{}))}


def execution_journal_resolve(config_path, *, operation_id, maintenance_id, evidence_ref,
                              confirm_service_disabled_and_stopped,
                              confirm_all_processes_quiesced, confirm_side_effects_reviewed):
    _, config = _load_config(config_path)
    return _journal_for_config(config).operator_close(
        operation_id=operation_id,maintenance_id=maintenance_id,evidence_ref=evidence_ref,
        confirm_service_disabled_and_stopped=confirm_service_disabled_and_stopped,
        confirm_all_processes_quiesced=confirm_all_processes_quiesced,
        confirm_side_effects_reviewed=confirm_side_effects_reviewed,
        read_server_status=lambda:_maintenance_status_for_config(config,require_ledger=True),
        read_container_status=lambda row,evidence:_execution_container_probe(config,row,evidence))


def preflight_report(worker, manager) -> dict:
    repositories = []
    warnings = []
    for repository_id in sorted(manager.repositories):
        item = manager.inspect_repository(
            repository_id, tenant_id=worker.tenant_id)
        clean = bool(item["working_tree_clean"])
        repositories.append({
            "repository_id": repository_id,
            "project_id": item["project_id"],
            "default_branch": item["default_branch"],
            "head_commit": item["head_commit"],
            "working_tree_clean": clean,
        })
        if not clean:
            warnings.append(
                f"Repository {repository_id} has local changes; Worktrees start from committed HEAD.")
    if not os.access(manager.root, os.W_OK):
        raise PermissionError("workspace root is not writable by the Agent Node service account")
    agents = worker.coding_runner.list_agents()
    if not agents:
        raise RuntimeError("no coding Runtime is configured")
    journal = getattr(worker,"execution_journal",None)
    journal_summary = None
    if journal is not None:
        status = journal.status()
        journal_summary = {"initialized":status["initialized"],
                           "pending_count":status["pending_count"],
                           "process_tree_verified":False}
        if status["pending_count"]:
            warnings.append("Unsettled execution journal blocks worker activation; inspect before restart.")
    return {
        "node_id": worker.node_id,
        "runtime_id": worker.runtime_id,
        "repositories": repositories,
        "coding_runtimes": agents,
        "workspace_root_writable": True,
        "sandbox_enabled": worker.sandbox_runner is not None,
        "execution_journal": journal_summary,
        "warnings": warnings,
    }


def run(config_path: str) -> None:
    identity = process_identity()
    policy = service_identity_status(sys.platform, identity)
    if policy in ("unavailable", "builtin_service_account_refused", "root_refused"):
        print(json.dumps({"schema_version": 1, "kind": "agent_node_startup_refused",
                          "service_identity_policy": policy, "process_identity": identity,
                          "credential_resolution": "not_checked"}), flush=True)
        raise RuntimeError("service identity rejected")
    worker, _, _ = build_worker(config_path)
    # Emitted by the running process, only after build_worker resolved credentials.
    # This is local evidence, not server-side heartbeat or task readiness.
    print(json.dumps(startup_evidence(worker.node_id, worker.instance_id, identity=identity), ensure_ascii=False), flush=True)
    stop = threading.Event()

    def request_stop(_signum, _frame):
        stop.set()

    import signal
    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)
    worker.run_forever(stop)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="mindos-agent-node")
    sub = parser.add_subparsers(dest="command", required=True)
    discover_parser = sub.add_parser("discover", help="detect installed Codex and OpenCode CLIs without running tasks")
    discover_parser.add_argument("--runtime", choices=("codex", "opencode", "all"), default="all")
    probe_parser=sub.add_parser("runtime-probe",help="verify configured CLI version without credentials or tasks")
    probe_parser.add_argument("--config",required=True)
    enroll_parser = sub.add_parser("enroll", help="enroll this machine using a one-time code")
    enroll_parser.add_argument("--config", required=True)
    secret_set_parser = sub.add_parser("secret-set", help="store a Runtime secret in the OS credential store")
    secret_set_parser.add_argument("--account", required=True)
    secret_delete_parser = sub.add_parser("secret-delete", help="delete a Runtime secret from the OS credential store")
    secret_delete_parser.add_argument("--account", required=True)
    run_parser = sub.add_parser("run", help="run the Node worker in the foreground")
    run_parser.add_argument("--config", required=True)
    check_parser = sub.add_parser("check", help="validate local configuration and credentials")
    check_parser.add_argument("--config", required=True)
    diagnose_parser = sub.add_parser("diagnose", help="read-only local diagnostics (does not open SQLite)")
    diagnose_parser.add_argument("--config", required=True)
    diagnose_parser.add_argument("--credentials", action="store_true", help="explicitly probe credentials under this process identity")
    maintenance_parser = sub.add_parser("maintenance-status", help="query the current server-side maintenance gate")
    maintenance_parser.add_argument("--config", required=True)
    maintenance_parser.add_argument("--maintenance-id", help="require this generation to be drained")
    journal_status_parser = sub.add_parser("execution-journal-status",
        help="inspect local persistent execution journal without credentials")
    journal_status_parser.add_argument("--config",required=True)
    journal_status_parser.add_argument("--operation-id")
    container_status_parser = sub.add_parser("execution-container-status",
        help="read-only Docker orphan lookup for a journal-bound test")
    container_status_parser.add_argument("--config",required=True)
    container_status_parser.add_argument("--operation-id",required=True)
    journal_resolve_parser = sub.add_parser("execution-journal-resolve",
        help="explicitly close a local execution latch after verified maintenance")
    journal_resolve_parser.add_argument("--config",required=True)
    journal_resolve_parser.add_argument("--operation-id",required=True)
    journal_resolve_parser.add_argument("--maintenance-id",required=True)
    journal_resolve_parser.add_argument("--evidence-ref",required=True)
    journal_resolve_parser.add_argument("--confirm-service-disabled-and-stopped",action="store_true")
    journal_resolve_parser.add_argument("--confirm-all-processes-quiesced",action="store_true")
    journal_resolve_parser.add_argument("--confirm-side-effects-reviewed",action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "discover":
            runtime_ids = ("codex", "opencode") if args.runtime == "all" else (args.runtime,)
            print(json.dumps(discover_all(runtime_ids), ensure_ascii=False, indent=2))
        elif args.command == "runtime-probe":
            report=runtime_probe(args.config)
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return 0 if report["configured_version_matches"] else 2
        elif args.command == "enroll":
            print(json.dumps(enroll(args.config), ensure_ascii=False, indent=2))
        elif args.command == "secret-set":
            secret = getpass.getpass("Runtime secret (input hidden): ")
            if not secret:
                raise ValueError("secret cannot be empty")
            OSSecretStore().set(args.account, secret)
            print(json.dumps({"account": args.account, "stored": True,
                              "store": "OS keyring", "secret_echoed": False}))
        elif args.command == "secret-delete":
            OSSecretStore().delete(args.account)
            print(json.dumps({"account": args.account, "deleted": True,
                              "store": "OS keyring"}))
        elif args.command == "run":
            run(args.config)
        elif args.command == "diagnose":
            report = diagnose(args.config, probe_credentials=args.credentials)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["local_checks_passed"] else 2
        elif args.command == "maintenance-status":
            report = maintenance_status(args.config)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if args.maintenance_id is not None:
                return 0 if report["drained"] and report["maintenance_id"] == args.maintenance_id else 2
        elif args.command == "execution-journal-status":
            report = execution_journal_status(args.config,operation_id=args.operation_id)
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return 0 if report["initialized"] and report["pending_count"] == 0 else 2
        elif args.command == "execution-container-status":
            report = execution_container_status(args.config,operation_id=args.operation_id)
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return 0 if report["status"]=="absent_observed" else 2
        elif args.command == "execution-journal-resolve":
            report = execution_journal_resolve(args.config,operation_id=args.operation_id,
                maintenance_id=args.maintenance_id,evidence_ref=args.evidence_ref,
                confirm_service_disabled_and_stopped=args.confirm_service_disabled_and_stopped,
                confirm_all_processes_quiesced=args.confirm_all_processes_quiesced,
                confirm_side_effects_reviewed=args.confirm_side_effects_reviewed)
            print(json.dumps(report,ensure_ascii=False,indent=2))
        elif args.command == "check":
            worker, manager, _ = build_worker(args.config)
            report = preflight_report(worker, manager)
            report["workspace_root"] = str(manager.root)
            report["credential_store"] = "OS keyring"
            report["ready"] = not report["warnings"]
            print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if args.command in ("run", "diagnose", "maintenance-status","runtime-probe",
                            "execution-journal-status","execution-journal-resolve","execution-container-status"):
            # Exceptions from OS backends or Runtime config may include sensitive data.
            print(f"Agent Node {args.command} failed: {type(exc).__name__}", file=sys.stderr)
        else:
            print(f"Agent Node error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

