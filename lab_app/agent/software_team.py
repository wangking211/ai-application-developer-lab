"""LAB-005A: an offline-first AI software delivery team.

This stage produces reviewable engineering artifacts. It deliberately does not
clone repositories, edit source files, run shell commands, or publish releases.
Real workspace and coding-agent execution are introduced in later LAB-005 stages.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import uuid
from typing import Any

from lab_app.agent.team import AgentDefinition, AgentTeam, TeamTask


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


def _string_list(value: Any, name: str, *, required: bool = False) -> list[str]:
    if value is None and not required:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be a list of strings")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{name} must contain non-empty strings")
        result.append(item.strip())
    if required and not result:
        raise ValueError(f"{name} must contain at least one item")
    return result


@dataclass(frozen=True)
class SoftwareProjectRequest:
    """Trusted request envelope supplied by the application, not by an Agent."""

    project_id: str
    tenant_id: str
    requester_id: str
    title: str
    goal: str
    scope_in: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    scope_out: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    repository_url: str | None = None
    target_branch: str = "main"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SoftwareProjectRequest":
        if not isinstance(data, dict):
            raise ValueError("request must be an object")
        allowed = {
            "project_id", "tenant_id", "requester_id", "title", "goal",
            "scope_in", "acceptance_criteria", "scope_out", "constraints",
            "repository_url", "target_branch",
        }
        unknown = set(data) - allowed
        if unknown:
            raise ValueError("unsupported request fields: " + ", ".join(sorted(unknown)))
        repository_url = data.get("repository_url")
        if repository_url is not None:
            repository_url = _required_text(repository_url, "repository_url")
            if not repository_url.startswith(("https://", "ssh://", "git@")):
                raise ValueError("repository_url must use an approved Git transport")
        return cls(
            project_id=_required_text(data.get("project_id"), "project_id"),
            tenant_id=_required_text(data.get("tenant_id"), "tenant_id"),
            requester_id=_required_text(data.get("requester_id"), "requester_id"),
            title=_required_text(data.get("title"), "title"),
            goal=_required_text(data.get("goal"), "goal"),
            scope_in=tuple(_string_list(data.get("scope_in"), "scope_in", required=True)),
            acceptance_criteria=tuple(_string_list(
                data.get("acceptance_criteria"), "acceptance_criteria", required=True)),
            scope_out=tuple(_string_list(data.get("scope_out"), "scope_out")),
            constraints=tuple(_string_list(data.get("constraints"), "constraints")),
            repository_url=repository_url,
            target_branch=_required_text(data.get("target_branch", "main"), "target_branch"),
        )


@dataclass
class SoftwareArtifact:
    artifact_id: str
    run_id: str
    project_id: str
    tenant_id: str
    artifact_type: str
    title: str
    status: str
    content: dict[str, Any]
    content_sha256: str
    created_at: str = field(default_factory=_now)

    @classmethod
    def create(cls, *, run_id: str, request: SoftwareProjectRequest,
               artifact_type: str, title: str, content: dict[str, Any]) -> "SoftwareArtifact":
        canonical = json.dumps(content, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False)
        return cls(
            artifact_id=uuid.uuid4().hex,
            run_id=run_id,
            project_id=request.project_id,
            tenant_id=request.tenant_id,
            artifact_type=artifact_type,
            title=title,
            status="draft",
            content=content,
            content_sha256=sha256(canonical.encode("utf-8")).hexdigest(),
        )


@dataclass
class SoftwareReviewGate:
    run_id: str
    tenant_id: str
    requester_id: str
    status: str = "pending"
    reviewer_id: str | None = None
    decision: str | None = None
    comment: str = ""
    decided_at: str | None = None

    def decide(self, reviewer: dict[str, Any], *, approved: bool, comment: str = "") -> dict:
        if self.status != "pending":
            raise ValueError("review gate has already been decided")
        if not isinstance(reviewer, dict):
            raise PermissionError("trusted reviewer context required")
        reviewer_id = _required_text(reviewer.get("user_id"), "reviewer.user_id")
        tenant_id = _required_text(reviewer.get("tenant_id"), "reviewer.tenant_id")
        roles = reviewer.get("roles", ())
        if tenant_id != self.tenant_id:
            raise PermissionError("reviewer belongs to another tenant")
        if reviewer_id == self.requester_id:
            raise PermissionError("requester cannot approve their own delivery")
        if not isinstance(roles, (list, tuple)) or not (
            {"reviewer", "project_owner", "engineering_lead"} & set(roles)
        ):
            raise PermissionError("reviewer role required")
        if not isinstance(comment, str):
            raise ValueError("review comment must be text")
        self.status = "approved" if approved else "rejected"
        self.reviewer_id = reviewer_id
        self.decision = "approve" if approved else "reject"
        self.comment = comment.strip()[:2000]
        self.decided_at = _now()
        return asdict(self)


def _product_manager(task: dict, context: dict) -> dict:
    req = context["software_request"]
    return {
        "problem_statement": req["goal"],
        "scope_in": req["scope_in"],
        "scope_out": req["scope_out"],
        "acceptance_criteria": req["acceptance_criteria"],
        "constraints": req["constraints"],
        "clarifications_required": [],
        "assumptions": ["本阶段只形成研发方案与审核材料，不执行代码修改。"],
    }


def _architect(task: dict, context: dict) -> dict:
    requirements = task["dependencies"]["requirements"]
    return {
        "architecture_summary": "按职责分层、接口契约优先、最小改动和可测试性组织实现。",
        "components": [
            {"name": "application", "responsibility": "业务入口、请求校验与身份上下文"},
            {"name": "domain", "responsibility": "核心业务规则与领域模型"},
            {"name": "infrastructure", "responsibility": "外部系统、持久化与适配器"},
            {"name": "tests", "responsibility": "单元、集成、回归与安全测试"},
        ],
        "interfaces_to_confirm": ["输入/输出契约", "错误语义", "权限边界", "数据生命周期"],
        "constraints": requirements["constraints"],
        "architecture_decisions": [
            "优先复用仓库现有能力，避免重复建设。",
            "不在 Agent 提示词或模型输出中注入可信身份与授权。",
            "外部副作用必须通过受治理工具入口，并保留人工审核。",
        ],
        "open_questions": ["现有仓库目录、框架与测试命令需在 005B 仓库基线检查中确认。"],
    }


def _developer(task: dict, context: dict) -> dict:
    req = task["dependencies"]["requirements"]
    architecture = task["dependencies"]["architecture"]
    work_items = []
    for index, criterion in enumerate(req["acceptance_criteria"], start=1):
        work_items.append({
            "work_item_id": f"DEV-{index:03d}",
            "title": f"实现验收项 {index}",
            "description": criterion,
            "component": architecture["components"][index % len(architecture["components"])]["name"],
            "depends_on": [],
            "completion_evidence": ["代码变更说明", "相关自动化测试", "运行结果"],
            "status": "planned",
        })
    return {
        "implementation_strategy": "先建立可验证的最小垂直切片，再按验收标准迭代。",
        "work_items": work_items,
        "coding_standards": [
            "遵循仓库现有风格和依赖，不无故引入新框架。",
            "小步提交；每项变更关联需求与测试。",
            "禁止提交密钥、真实个人数据和生产数据。",
            "不得绕过 ToolRouter 执行未经授权的工具或外部副作用。",
        ],
        "execution_boundary": "本阶段仅生成计划，不读取或修改仓库文件，不执行命令。",
    }


def _tester(task: dict, context: dict) -> dict:
    req = task["dependencies"]["requirements"]
    plan = task["dependencies"]["implementation"]
    cases = []
    for index, criterion in enumerate(req["acceptance_criteria"], start=1):
        cases.append({
            "test_id": f"QA-{index:03d}",
            "covers": criterion,
            "level": "integration",
            "steps": ["准备满足前置条件的数据", "执行对应业务流程", "检查结果与副作用"],
            "expected": "满足该验收标准，且无越权或非预期副作用。",
            "evidence": ["测试命令", "测试输出", "关联工作项"],
        })
    return {
        "test_strategy": ["单元测试", "集成测试", "回归测试", "权限与安全负向测试"],
        "test_cases": cases,
        "negative_tests": [
            "缺少身份上下文时拒绝执行。",
            "跨租户访问必须失败。",
            "未审批的高风险操作不得产生外部副作用。",
            "重复请求不得重复执行非幂等操作。",
        ],
        "coverage_note": f"已为 {len(plan['work_items'])} 个计划工作项建立验收测试映射。",
    }


def _reviewer(task: dict, context: dict) -> dict:
    req = task["dependencies"]["requirements"]
    implementation = task["dependencies"]["implementation"]
    tests = task["dependencies"]["test_plan"]
    checks = {
        "acceptance_criteria_present": bool(req["acceptance_criteria"]),
        "scope_defined": bool(req["scope_in"]),
        "implementation_items_mapped": len(implementation["work_items"]) >= len(req["acceptance_criteria"]),
        "test_cases_mapped": len(tests["test_cases"]) >= len(req["acceptance_criteria"]),
        "security_negative_tests_present": bool(tests["negative_tests"]),
        "no_code_execution_claimed": "不读取或修改" in implementation["execution_boundary"],
    }
    return {
        "status": "passed" if all(checks.values()) else "needs_changes",
        "checks": checks,
        "blocking_findings": [] if all(checks.values()) else [
            key for key, passed in checks.items() if not passed
        ],
        "human_review_required": True,
        "review_note": "自动检查只验证交付结构完整性，不替代资深工程师对技术正确性和风险的判断。",
    }


def _delivery(task: dict, context: dict) -> dict:
    review = task["dependencies"]["review"]
    return {
        "delivery_status": "ready_for_human_review" if review["status"] == "passed" else "blocked",
        "included_artifacts": [
            "requirements", "architecture", "implementation_plan", "test_plan", "review_report"
        ],
        "release_authorized": False,
        "merge_authorized": False,
        "deployment_authorized": False,
        "next_stage": "LAB-005B: repository baseline, isolated workspace and governed file operations",
    }


def build_software_team() -> AgentTeam:
    """Create the fixed, allowlisted LAB-005A software team."""
    team = AgentTeam()
    team.register(AgentDefinition("product_manager", "AI 产品经理",
                                  ("requirements", "acceptance"), _product_manager))
    team.register(AgentDefinition("architect", "AI 软件架构师",
                                  ("architecture", "interfaces"), _architect))
    team.register(AgentDefinition("developer", "AI 开发工程师",
                                  ("implementation_planning",), _developer))
    team.register(AgentDefinition("tester", "AI 测试工程师",
                                  ("test_design", "security_testing"), _tester))
    team.register(AgentDefinition("reviewer", "AI 质量审核员",
                                  ("quality_review",), _reviewer))
    team.register(AgentDefinition("delivery_manager", "AI 交付经理",
                                  ("delivery_manifest",), _delivery))
    return team


def run_software_team(request: SoftwareProjectRequest | dict[str, Any]) -> dict[str, Any]:
    """Run the offline software team and return immutable-by-convention artifacts."""
    if isinstance(request, dict):
        request = SoftwareProjectRequest.from_dict(request)
    if not isinstance(request, SoftwareProjectRequest):
        raise ValueError("SoftwareProjectRequest is required")
    req = asdict(request)
    team = build_software_team()
    tasks = [
        TeamTask("requirements", "product_manager", "整理需求边界与验收标准"),
        TeamTask("architecture", "architect", "形成架构方案与接口边界", ("requirements",)),
        TeamTask("implementation", "developer", "拆分可执行研发工作项", ("requirements", "architecture")),
        TeamTask("test_plan", "tester", "形成测试与安全验证计划",
                 ("requirements", "architecture", "implementation")),
        TeamTask("review", "reviewer", "检查研发方案完整性与风险",
                 ("requirements", "architecture", "implementation", "test_plan")),
        TeamTask("delivery", "delivery_manager", "生成待人工审核的交付清单", ("review",)),
    ]
    run = team.run(tasks, tenant_id=request.tenant_id, user_input=request.title,
                   initial_context={"software_request": req})
    if run.status != "succeeded":
        return {"run_id": run.run_id, "status": run.status, "outputs": run.outputs,
                "traces": [asdict(item) for item in run.traces], "artifacts": []}
    artifact_specs = [
        ("requirements", "需求与验收标准", "requirements"),
        ("architecture", "软件架构设计", "architecture"),
        ("implementation_plan", "开发工作分解", "implementation"),
        ("test_plan", "测试与安全验证计划", "test_plan"),
        ("review_report", "研发方案质量审核", "review"),
        ("delivery_manifest", "交付清单与发布门禁", "delivery"),
    ]
    artifacts = [
        SoftwareArtifact.create(run_id=run.run_id, request=request,
                                 artifact_type=kind, title=title,
                                 content=run.outputs[output_key])
        for kind, title, output_key in artifact_specs
    ]
    gate = SoftwareReviewGate(run.run_id, request.tenant_id, request.requester_id)
    return {
        "run_id": run.run_id,
        "project_id": request.project_id,
        "tenant_id": request.tenant_id,
        "status": run.status,
        "team": [{"name": item.name, "role": item.role, "capabilities": list(item.capabilities)}
                 for item in team.agents.values()],
        "artifacts": [asdict(item) for item in artifacts],
        "review_gate": asdict(gate),
        "traces": [asdict(item) for item in run.traces],
        "delivery": run.outputs["delivery"],
        "execution_boundary": {
            "repository_access": False,
            "file_changes": False,
            "shell_execution": False,
            "external_tools": False,
            "merge_release_deploy": False,
        },
    }


def verify_artifact_integrity(artifact: dict[str, Any]) -> bool:
    """Verify that an Artifact's current JSON content matches its stored digest."""
    if not isinstance(artifact, dict) or not isinstance(artifact.get("content"), dict):
        return False
    digest = artifact.get("content_sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        return False
    try:
        canonical = json.dumps(artifact["content"], ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return False
    return sha256(canonical.encode("utf-8")).hexdigest() == digest


def decide_software_delivery(result: dict[str, Any], reviewer: dict[str, Any], *,
                             approved: bool, comment: str = "") -> dict[str, Any]:
    """Apply a same-tenant, independent human decision to an intact delivery."""
    if not isinstance(result, dict) or not isinstance(result.get("review_gate"), dict):
        raise ValueError("software team result with review_gate is required")
    gate_data = result["review_gate"]
    gate = SoftwareReviewGate(**gate_data)
    artifacts = result.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError("delivery artifacts are required")
    # Validate the entire package before mutating the review state.
    for artifact in artifacts:
        if (not isinstance(artifact, dict)
                or artifact.get("tenant_id") != gate.tenant_id
                or artifact.get("run_id") != gate.run_id
                or not verify_artifact_integrity(artifact)):
            raise ValueError("artifact ownership or content integrity check failed")
    if not isinstance(result.get("delivery"), dict):
        raise ValueError("delivery manifest is required")
    decision = gate.decide(reviewer, approved=approved, comment=comment)
    result["review_gate"] = decision
    target_status = "approved" if approved else "rejected"
    for artifact in artifacts:
        artifact["status"] = target_status
    result["delivery"]["delivery_status"] = (
        "approved_for_next_stage" if approved else "rejected"
    )
    # Approval is only for the next engineering stage, never a release or deployment.
    result["delivery"]["release_authorized"] = False
    result["delivery"]["merge_authorized"] = False
    result["delivery"]["deployment_authorized"] = False
    return {"review_gate": decision, "delivery": result["delivery"],
            "artifact_status": target_status}


def build_software_tool_router(deliveries: dict[str, dict]):
    """Build governed, tenant-scoped LAB-005A actions over known deliveries.

    The high-risk workspace action only records an intent; actual workspace
    creation is intentionally deferred to LAB-005B.
    """
    from lab_app.agent.tool_router import ToolDefinition, ToolRouter

    if not isinstance(deliveries, dict) or not deliveries:
        raise ValueError("deliveries must contain at least one registered delivery")
    allowed_tenants = tuple(sorted({
        item.get("tenant_id") for item in deliveries.values()
        if isinstance(item, dict) and isinstance(item.get("tenant_id"), str)
        and item.get("tenant_id")
    }))
    if not allowed_tenants:
        raise ValueError("deliveries have no valid tenant assignments")
    router = ToolRouter(max_calls_per_actor=20)

    def get_delivery_status(actor, run_id: str):
        delivery = deliveries.get(run_id)
        if delivery is None or delivery.get("tenant_id") != actor.tenant_id:
            raise PermissionError("delivery is not available to this tenant")
        gate = delivery.get("review_gate", {})
        return {
            "run_id": run_id,
            "project_id": delivery.get("project_id"),
            "review_status": gate.get("status"),
            "delivery_status": delivery.get("delivery", {}).get("delivery_status"),
        }

    def request_workspace_initialization(actor, run_id: str):
        delivery = deliveries.get(run_id)
        if delivery is None or delivery.get("tenant_id") != actor.tenant_id:
            raise PermissionError("delivery is not available to this tenant")
        if delivery.get("review_gate", {}).get("status") != "approved":
            raise PermissionError("human delivery review must be approved first")
        return {
            "intent": "initialize_isolated_workspace",
            "run_id": run_id,
            "project_id": delivery.get("project_id"),
            "requested_by": actor.user_id,
            "side_effects_executed": False,
            "next_stage": "LAB-005B",
        }

    router.register(ToolDefinition(
        "get_software_delivery_status",
        "Read the current tenant's software delivery status",
        get_delivery_status, {"run_id": str}, with_actor=True,
        allow_idempotency=False, allowed_tenants=allowed_tenants,
    ))
    router.register(ToolDefinition(
        "request_workspace_initialization",
        "Request an isolated workspace for an approved software delivery",
        request_workspace_initialization, {"run_id": str},
        required_roles=("engineering_lead",), risk_level="high",
        with_actor=True, allow_idempotency=False, allowed_tenants=allowed_tenants,
    ))
    return router
