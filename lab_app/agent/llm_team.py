"""LLM-backed multi-agent research workflow for LAB-004E.
Agents cannot execute tools; side effects remain behind LAB-004B ToolRouter.
"""
import json
from time import perf_counter
from lab_app.agent.llm import ChatMessage, ChatModel
from lab_app.agent.planner import plan_tasks
from lab_app.agent.team import AgentDefinition, AgentTeam, TeamTask

ROLE_PROMPTS = {
    "researcher": "你是研究员。依据提供材料提取发现，区分事实、假设和待验证项，不得编造来源。",
    "analyst": "你是商业分析师。分析机会、客户价值、风险和验证路径；无证据内容标记为假设。",
    "reviewer": "你是独立审核员。检查证据充分性、事实与假设区分、逻辑漏洞和风险。",
    "writer": "你是报告撰写员。形成结构化中文报告，明确证据边界和下一步验证行动。",
}

def _json_completion(model: ChatModel, role: str, instruction: str, payload: dict) -> dict:
    messages = [
        ChatMessage("system", ROLE_PROMPTS[role] + " 仅输出合法 JSON 对象。"),
        ChatMessage("user", json.dumps({"instruction": instruction, "input": payload}, ensure_ascii=False)),
    ]
    raw = model.complete(messages, temperature=0.2)
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{role} returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise ValueError(f"{role} must return a JSON object")
    return result

def run_llm_research(model: ChatModel, user_request: str, *, tenant_id: str = "demo-tenant",
                     knowledge_context: list[dict] | None = None, max_retries: int = 1) -> dict:
    """Plan and execute a bounded LLM research team."""
    if not user_request.strip():
        raise ValueError("user_request is required")
    started = perf_counter()
    plan = plan_tasks(model, user_request)
    team = AgentTeam()
    for role in ROLE_PROMPTS:
        def handler(task, context, agent_role=role):
            payload = {
                "user_request": context["user_input"],
                "knowledge_context": context.get("knowledge_context", []),
                "dependencies": task["dependencies"],
            }
            return _json_completion(model, agent_role, task["instruction"], payload)
        team.register(AgentDefinition(role, role, (role,), handler))
    tasks = [
        TeamTask(item["id"], item["role"], item["instruction"],
                 tuple(item["depends_on"]), max_retries)
        for item in plan
    ]
    run = team.run(tasks, tenant_id=tenant_id, user_input=user_request,
                   initial_context={"knowledge_context": knowledge_context or []})
    return {
        "run_id": run.run_id, "status": run.status, "plan": plan, "outputs": run.outputs,
        "traces": [trace.__dict__ for trace in run.traces],
        "elapsed_seconds": round(perf_counter() - started, 4),
        "model_execution": "llm-backed", "tool_execution_enabled": False,
        "evidence_note": "仅使用调用方提供的知识材料；未执行互联网检索或外部事实核验。",
    }
