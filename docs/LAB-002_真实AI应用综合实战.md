# LAB-002：真实 AI 应用综合实战

## 目标
在 LAB-001 的 Python 基础实验之上，构建可测试、可扩展的 AI 助理服务。课程采用 Mock Provider 和本地资料作为默认运行模式，避免学生必须购买模型 API 或云资源。

## 当前代码模块
- `lab_app/providers.py`：模型 Provider 协议与 Mock 实现。
- `lab_app/rag.py`：证据优先的 RAG 编排，返回引用 ID；无命中时拒答。
- `lab_app/tools.py`：工具白名单、服务端执行与人工审批门槛。
- `lab_app/service.py`：应用服务组合层。
- `lab_app/api.py`：可选 FastAPI HTTP 接口。

## 本地运行
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
uvicorn lab_app.api:app --reload --host 127.0.0.1 --port 8000
```
访问 `http://127.0.0.1:8000/docs` 查看 API 文档。

## 实验任务
1. 替换 MockProvider：实现一个真实模型适配器，密钥仅从环境变量读取，禁止提交 `.env`。
2. 将关键词检索替换为 Embedding + 向量库，并保留统一 Retriever 接口。
3. 为文档增加 tenant_id、source、version、access_level 元数据；检索前先执行服务端权限过滤。
4. 为工具增加 JSON Schema、超时、幂等键、审计事件和人工审批状态。
5. 增加请求 ID、结构化日志、限流、超时和成本预算。
6. 编写离线评测集，分别评估检索命中、答案忠实度、拒答、安全拦截和延迟。
7. 容器化部署并演练健康检查、配置注入、备份与回滚。

## 验收标准
- Mock 模式在无外部网络和无 API Key 情况下可运行。
- RAG 输出可追溯引用；无证据时不编造来源。
- 未登记工具无法调用；需审批工具在未审批时必须拒绝。
- 测试覆盖空输入、无命中、未知工具、审批缺失和正常路径。
- 任何真实外部副作用（发布、发信、支付、删除、写入业务系统）必须有独立授权、二次确认和审计记录。
- 不得将示例 API 直接暴露到公网；真实部署前补齐认证、授权、租户隔离、速率限制、监控和安全评审。

## 交付物
代码、架构图、API 契约、测试报告、评测数据集、部署手册和安全检查表。

## 教学建议
建议 2—3 人一组，分为应用/API、知识检索、Agent/工具治理三个角色，最后由每位成员进行代码讲解与安全场景演示。
