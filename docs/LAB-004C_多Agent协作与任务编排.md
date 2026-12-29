# LAB-004C：多 Agent 协作与任务编排

## 学习目标
理解多 Agent 不是多个聊天窗口，而是由任务依赖、角色分工、共享上下文、执行状态和质量检查构成的协作系统。

## 本阶段架构
```text
User Request
    |
Coordinator / Task Graph
    |---- Research Agent
    |          |
    |---- Analysis Agent <--- research output
    |          |
    |---- Review Agent <---- analysis output
    |          |
    +---- Writer Agent <--- research + analysis + review
              |
          Final Report
```

## 当前教学实现
- Agent Registry：注册 Agent 名称、角色、能力和 handler。
- Task Graph：通过 depends_on 描述依赖，执行前检查未知依赖和循环依赖。
- Shared Context：共享用户输入和按 Agent/任务命名空间保存的结果。
- Retry：每个任务可设置最大重试次数。
- Trace：记录任务状态、尝试次数、起止时间和失败类型。
- Failure Propagation：任务失败时停止后续依赖任务。
- Demo：研究、分析、审核、撰写四个 Agent 生成教学研究简报。

## 运行
```bash
python -m unittest discover -s tests -p 'test_agent_team.py' -v
python -c "from lab_app.agent.team_demo import run_demo; r=run_demo(); print(r.status); print(r.outputs.get('report'))"
```

## 学生实践
1. 为团队新增 Fact Checker Agent，要求逐条区分事实、假设和待验证信息。
2. 将固定任务图改为由 Planner 输出 JSON 任务计划，并在执行前校验 schema、依赖和权限。
3. 为 Agent 增加超时、取消和最大总执行时长。
4. 为共享上下文增加大小限制、敏感字段过滤和引用来源。
5. 对比单 Agent 与多 Agent 的质量、延迟和 Token 成本。
6. 将研究 Agent 改为调用 LAB-003 检索器，并保留来源引用。
7. 将所有外部写操作接入 LAB-004B ToolRouter 审批层，不允许 Agent 直接执行副作用。

## 验收标准
- 循环依赖和未知 Agent/依赖在执行前拒绝。
- 任务按依赖顺序执行，失败任务阻断下游。
- 重试次数符合 max_retries。
- 每个任务产生可追踪的状态记录。
- 最终报告明确标识教学模拟内容，不伪装为真实市场研究。

## 边界
当前为同步、内存、确定性 handler 教学原型；不是具备 LLM 自主规划、并行调度、持久化队列或分布式容错的生产级多 Agent 平台。生产环境需持久化任务图与状态、认证上下文、工具权限、预算/超时、事件日志和人工审批。共享上下文不应无差别暴露给所有 Agent，应按任务输入输出做最小化传递。
