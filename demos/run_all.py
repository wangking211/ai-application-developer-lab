import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.token_cost import estimate_tokens
from common.chunking import split_text
from common.retrieval import search
from common.agent import run_agent
from common.workflow import execute
from common.metrics import recall_at_k, reciprocal_rank

print("1) Token estimate:", estimate_tokens("AI应用开发工程师"))
print("2) Chunks:", len(split_text("知识工程与RAG检索。" * 40, 80, 10)))
docs = [{"id": "d1", "text": "RAG 检索增强生成结合检索系统与大语言模型"}, {"id": "d2", "text": "Agent 使用工具完成目标任务"}]
print("3) Search:", search("RAG 检索", docs))
tools = {"lookup_course": lambda course_id: f"course={course_id}"}
print("4) Agent:", run_agent("查课程", tools, [("lookup_course", {"course_id": "AI101"})]))
run = execute([("retrieve", lambda _: ["doc-1"]), ("draft", lambda x: "草稿基于" + ",".join(x["retrieve"]))])
print("5) Workflow:", run.status, run.outputs)
print("6) Recall@2:", recall_at_k(["a", "b"], {"b", "c"}, 2))
print("7) MRR:", reciprocal_rank(["x", "b"], {"b"}))
