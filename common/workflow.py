"""极简可追踪工作流示例。真实系统需持久化状态并实现并发锁。"""
from dataclasses import dataclass, field
from typing import Callable

@dataclass
class WorkflowRun:
    status: str = "created"
    completed: list[str] = field(default_factory=list)
    outputs: dict = field(default_factory=dict)

def execute(steps: list[tuple[str, Callable]], run: WorkflowRun | None = None) -> WorkflowRun:
    run = run or WorkflowRun()
    run.status = "running"
    for name, fn in steps:
        if name in run.completed:
            continue
        try:
            run.outputs[name] = fn(run.outputs)
            run.completed.append(name)
        except Exception:
            run.status = "failed"
            return run
    run.status = "succeeded"
    return run
