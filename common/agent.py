"""受限 Agent loop：仅调用白名单 Mock 工具，带步数上限。"""
from dataclasses import dataclass, field

@dataclass
class AgentResult:
    status: str
    events: list[dict] = field(default_factory=list)
    answer: str = ""

def run_agent(goal: str, tools: dict, plan: list[tuple[str, dict]], max_steps: int = 5) -> AgentResult:
    if max_steps < 1:
        raise ValueError("max_steps must be >= 1")
    events = []
    for index, (name, args) in enumerate(plan[:max_steps], start=1):
        if name not in tools:
            events.append({"step": index, "tool": name, "status": "denied"})
            return AgentResult("blocked", events, "Tool not allowed")
        try:
            value = tools[name](**args)
            events.append({"step": index, "tool": name, "status": "success", "result": str(value)[:200]})
        except Exception as exc:
            events.append({"step": index, "tool": name, "status": "error", "error": type(exc).__name__})
            return AgentResult("failed", events, "Tool execution failed")
    if len(plan) > max_steps:
        return AgentResult("limit_reached", events, "Step limit reached")
    return AgentResult("succeeded", events, f"Completed: {goal}")
