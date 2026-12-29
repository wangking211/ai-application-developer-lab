# LAB-004D：真实模型接入与受控规划

## 学习目标
- 使用统一 ChatModel 接口切换 Mock 与 OpenAI-compatible 服务。
- 通过环境变量管理模型配置，不在代码或仓库保存密钥。
- 让模型提出结构化任务计划，并在执行前进行 schema、角色、依赖校验。
- 理解模型输出是不可信输入，不能直接获得工具权限。

## 环境配置
离线模式无需密钥：
```python
from lab_app.agent.llm import MockChatModel
model = MockChatModel()
```
真实模型模式需设置环境变量：
```bash
export AI_BASE_URL="https://api.openai.com/v1"
export AI_API_KEY="replace-with-your-key"
export AI_MODEL="your-model-name"
```
```python
from lab_app.agent.llm import build_chat_model
model = build_chat_model("openai-compatible")
```
可接入兼容 Chat Completions 协议的服务。不同服务商的兼容程度、JSON 输出能力和限流策略需单独验证。

## 受控规划
`plan_tasks` 将模型输出解析为严格 JSON，仅允许 researcher / analyst / reviewer / writer 四种角色；校验字段、唯一 ID、依赖存在性和角色白名单。规划结果仍需经过任务图循环依赖检查，不能直接作为工具调用。

## 安全要求
- 不将 API Key 写入源代码、Notebook 或提交记录；使用环境变量或密钥管理服务。
- 规划器没有直接执行工具的接口。
- 禁止模型输出任意 Python、Shell、SQL 或文件路径后直接执行。
- 对用户输入和检索内容进行提示注入防护；将外部资料作为不可信数据。
- 真实工具副作用必须经 LAB-004B ToolRouter 授权、审批和审计。
- 对请求设置超时、最大输出长度、预算和速率限制；生产环境还需重试退避和脱敏日志。

## 学生实践
1. 先使用 MockChatModel，完成离线测试。
2. 配置兼容模型服务，验证模型返回文本及 JSON 格式。
3. 让模型生成研究任务图，尝试注入未授权 role 和未知依赖，观察拒绝结果。
4. 加入任务图 DAG 校验，再交给 LAB-004C AgentTeam 执行。
5. 记录模型、请求耗时、输入输出 token 和估算成本（真实 token 统计需使用服务商返回 usage 字段扩展）。

## 验收
- 不配置密钥时 Mock 模式可用。
- 缺少 API Key 或模型名时真实模式明确失败。
- 错误 JSON、非法角色、未知依赖被拒绝。
- 不存在模型输出直接执行 shell 或工具的路径。
- 测试不访问外网，不需要真实 API Key。

## 边界
本实验仅实现最小 Chat Completions 适配和规划输出校验，不等于完整 Agent Runtime。真实模型端到端调用需在配置有效的环境执行；此处不伪称已完成线上模型验证。
