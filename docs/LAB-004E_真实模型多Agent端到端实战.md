# LAB-004E：真实模型多 Agent 端到端实战

## 目标
组合 LAB-004C 任务编排与 LAB-004D 模型适配，完成受控的研究、分析、审核和报告生成团队。

## 架构
```text
User Request + Optional Knowledge Context
                 |
          LLM Planner (004D)
                 |
        Plan Schema / Role Allowlist
                 |
           AgentTeam (004C)
       /       |       |       \
 Research   Analyst  Reviewer  Writer
       \       |       |       /
          Structured Report
                 |
        Trace + Time + Evidence Boundary
```

## 运行
离线测试无需 API Key：
```bash
python -m unittest discover -s tests -p 'test_llm_team.py' -v
```

真实模型需配置 AI_BASE_URL、AI_API_KEY、AI_MODEL：
```python
from lab_app.agent.llm import build_chat_model
from lab_app.agent.llm_team import run_llm_research
model = build_chat_model("openai-compatible")
result = run_llm_research(model, "教育机构如何应用 AI？", knowledge_context=[])
print(result["status"], result["outputs"].get("report"))
```

## 当前边界
- Agent 可调用模型进行受控文本推理，但不能直接调用外部工具。
- knowledge_context 由调用方提供；当前未自动连接 RAG，也未执行网络搜索。
- Planner 计划经过角色、字段、依赖校验，并由 AgentTeam 检查 DAG 循环依赖。
- 未提供证据时应明确标记待验证，不得伪造来源。
- 当前为同步内存执行，不含持久化队列、并行调度、精确 Token 统计和真实模型线上验证。

## 学生实践
1. 使用离线测试完成流程。
2. 配置真实兼容模型，比较不同模型的规划质量。
3. 将 LAB-003 检索结果以 source、chunk_id、score 结构传入 knowledge_context。
4. 增加来源引用校验，事实必须引用输入材料中存在的来源。
5. 增加调用预算、输出长度限制、超时、退避重试和脱敏日志。
6. 扩展 Provider usage，统计输入/输出 Token 和估算成本。
7. 外部写操作必须通过 LAB-004B ToolRouter，使用服务端认证上下文；高风险操作必须人工审批。

## 验收标准
- 四个 Agent 按 DAG 完成研究流程。
- 非法 Planner 角色或依赖在执行前拒绝。
- Agent 输出必须是 JSON 对象；格式错误按任务重试并留痕。
- 返回计划、逐任务 trace、总耗时和证据边界说明。
- 未显式接入 ToolRouter 时，Agent 不执行外部副作用。
- 离线测试无需网络或 API Key。
