# LAB-004F：RAG + Multi-Agent 知识增强研究团队

## 学习目标
将 LAB-003 知识工程与 LAB-004E 多 Agent 团队连接起来，理解检索权限、证据来源、上下文注入和事实边界。

## 架构
```text
User Request + Trusted RetrievalContext
                 |
          Embedding + Vector Store
                 |
        Tenant / Owner / Role ACL
                 |
        Evidence Context + Sources
                 |
       LLM Planner + AgentTeam
        Research -> Analysis -> Review -> Writer
                 |
       Report + Evidence Manifest + Trace
```

## 快速运行
本实验使用标准库和 InMemoryVectorStore，无需网络和 API Key：
```bash
python -m unittest discover -s tests -p 'test_agent_knowledge_retriever.py' -v
python -m unittest discover -s tests -p 'test_grounded_research.py' -v
```

## 接入方式
```python
from lab_app.agent.knowledge_retriever import AgentKnowledgeRetriever
from lab_app.agent.grounded_research import run_grounded_research
from lab_app.agent.llm import build_chat_model
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.models import RetrievalContext
from lab_app.retrieval.sqlite_store import SQLiteVectorStore

retriever = AgentKnowledgeRetriever(
    HashEmbedding(),
    SQLiteVectorStore("./data/knowledge.db"),
)
actor = RetrievalContext(tenant_id="school-a", user_id="teacher-01", roles=("teacher",))
model = build_chat_model("openai-compatible")
result = run_grounded_research(
    model, "如何设计企业 RAG 知识库？", retriever, actor, limit=5
)
print(result["evidence"])
print(result["outputs"].get("report"))
```
真实模型需设置 AI_BASE_URL、AI_API_KEY、AI_MODEL。生产身份必须由服务端认证层生成，不能由用户请求自行填写。

## 权限规则
- 所有检索结果必须属于当前 tenant_id。
- private 文档仅 owner_id 匹配的用户可读。
- role 文档要求 allowed_roles 与调用者角色有交集。
- tenant / public 文档在本教学实现中仍限制在当前租户内；public 不代表跨租户公开。
- 仅返回 active 文档。
- ACL 在检索结果返回 Agent 前执行；不能依赖模型自行过滤权限。
- 当前向量存储 query API 不支持原生 ACL 过滤，因此教学适配器采用 over-fetch 后服务端过滤。大规模系统应在数据库/向量索引层实现预过滤并测试侧信道与召回影响。

## 证据治理
每个检索片段包含 document_id、source、version、score。当前输出 Evidence Manifest 记录被传入 Agent 的来源，但尚未实现对模型最终报告逐条声明进行自动引用校验；学生需在拓展任务中实现 claim-to-source 映射、引用存在性验证和无证据声明降级。

## MCP 与工具边界
本阶段聚焦 RAG 与证据链，不自动连接 MCP Server，也不执行工具。MCP 工具发现与调用仍通过受控客户端/ToolRouter 设计；所有写操作须经过服务端授权、审批、幂等与审计。不要将任意 MCP 工具描述直接交给模型并自动执行。

## 学生实践
1. 将 InMemoryVectorStore 替换为 SQLiteVectorStore，导入课程资料。
2. 使用真实 SentenceTransformerEmbedding 替代 HashEmbedding，并比较检索效果。
3. 实现 top-k、阈值、混合检索与 rerank 对比实验。
4. 实现逐条 claim 的 source/chunk_id 引用校验。
5. 添加文档版本替换、撤销授权和删除后的检索回归测试。
6. 将 MCP 只读查询工具通过 ToolRouter 暴露给 Research Agent；写工具保持审批。
7. 测量检索延迟、上下文 Token、模型成本与答案 groundedness。

## 验收标准
- 跨租户资料不得进入 Agent 上下文。
- private / role / superseded 文档按规则过滤。
- 每次运行返回 evidence manifest。
- Agent 任务链完整运行并产生 trace。
- 不提供外部工具执行通道。
- 离线测试不需要模型密钥和外网。

## 生产差距
本项目是教学原型：内存/SQLite 检索不适合大规模；当前向量存储接口缺少原生 ACL filter；运行状态和审批不持久化；尚无逐声明事实校验、精确 Token 成本、并行队列与完整 MCP 连接池。上线前必须补齐这些能力并进行安全评审。
