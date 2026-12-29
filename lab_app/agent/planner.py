"""Constrained planner: model output is parsed and validated before execution."""
import json
from lab_app.agent.llm import ChatMessage,ChatModel

ALLOWED_ROLES={"researcher","analyst","reviewer","writer"}
REQUIRED_FIELDS={"tasks"}

def plan_tasks(model: ChatModel, user_request: str) -> list[dict]:
    prompt=("为用户请求生成 JSON 任务计划。只允许 researcher, analyst, reviewer, writer 四种 role。"
        "输出格式 {\"tasks\":[{\"id\":\"research\",\"role\":\"researcher\",\"instruction\":\"...\",\"depends_on\":[]}] }。"
        "任务必须有唯一 id，依赖只能引用计划中其他任务，不允许工具调用或外部副作用。用户请求："+user_request)
    raw=model.complete([ChatMessage("system","你是任务规划器，只输出 JSON。"),ChatMessage("user",prompt)],temperature=0)
    try: data=json.loads(raw)
    except json.JSONDecodeError as exc: raise ValueError("planner output is not valid JSON") from exc
    if not isinstance(data,dict) or set(data)!=REQUIRED_FIELDS or not isinstance(data["tasks"],list) or not data["tasks"]:
        raise ValueError("planner output schema invalid")
    ids=set()
    for task in data["tasks"]:
        if not isinstance(task,dict) or set(task)!={"id","role","instruction","depends_on"}: raise ValueError("task schema invalid")
        if not all(isinstance(task[k],str) and task[k].strip() for k in ("id","role","instruction")): raise ValueError("task fields must be non-empty strings")
        if task["role"] not in ALLOWED_ROLES: raise ValueError("planner requested a disallowed agent role")
        if task["id"] in ids: raise ValueError("duplicate task id")
        if not isinstance(task["depends_on"],list) or not all(isinstance(x,str) for x in task["depends_on"]): raise ValueError("depends_on must be a string list")
        ids.add(task["id"])
    for task in data["tasks"]:
        if any(dep not in ids for dep in task["depends_on"]): raise ValueError("unknown task dependency")
    return data["tasks"]
