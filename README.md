# AI Application Developer Lab

与《AI 应用开发工程师基础》第1—15章配套的教学实验仓库，持续建设 AI 应用开发的可运行课程、代码与综合项目。

> 本仓库是教学起点和实验脚手架，不是生产级平台。默认使用 Mock Provider 与本地模拟数据；真实模型、Embedding、向量数据库、MCP SDK 和云部署均作为可选扩展。

## 环境要求
- Python 3.11+
- Git
- 推荐 VS Code / Cursor / OpenCode

## 快速开始（基础实验）
```bash
python -m venv .venv
source .venv/bin/activate
python -m unittest discover -s tests -v
python demos/run_all.py
```

## LAB-002 综合实战（FastAPI）
```bash
pip install -r requirements.txt
uvicorn lab_app.api:app --reload --host 127.0.0.1 --port 8000
```
打开 `http://127.0.0.1:8000/docs`。默认仅用于本机教学演示，不能直接暴露公网。

## LAB-003 知识工程与混合检索
基础实验使用零外部依赖的 HashEmbedding + InMemoryVectorStore：
```bash
python -m unittest tests.test_retrieval -v
```
可选真实 Embedding 与 Chroma：`pip install -r requirements-retrieval.txt`。HashEmbedding 仅用于教学接口演示，不是语义模型；Chroma 适配器也尚未达到生产级持久化与权限治理要求。

## 目录
- `chapters/ch01` ... `chapters/ch15`：章节实验指导
- `common/`：Token 估算、切分、关键词检索、Agent、工作流与评测
- `lab_app/`：Provider、RAG、工具治理、FastAPI 与 retrieval 子模块
- `demos/`：可运行演示
- `tests/`：自动化测试
- `docs/`：实验规范、教师指南、评分量规、LAB-002/003 指南和评测集模板

## 实验路线
- LAB-001：Python 工程基础与 AI 应用核心概念
- LAB-002：模型适配、RAG、工具治理与 API 服务
- LAB-003：Embedding 抽象、向量存储、混合检索和知识权限隔离
- LAB-004（规划中）：MCP、Agent 工具协议与多 Agent 协作

## 安全边界
1. 模型输出不是身份、授权或业务规则的依据。
2. 身份与租户上下文必须由可信服务端认证层提供，不能信任客户端自报 tenant_id。
3. 工具默认 Mock；真实外部副作用必须有权限校验、人工确认和审计。
4. 禁止提交 `.env`、访问令牌、真实个人数据或生产数据导出。
5. 生产部署前必须补齐认证、授权、租户隔离、限流、监控、备份及安全评审。

## 版本
- V1.0：15 章实验目录、标准库演示和教学规范。
- V1.1：LAB-002 Provider、证据优先 RAG、工具白名单/审批、FastAPI 示例和测试。
- V1.2：LAB-003 Embedding 适配、向量存储接口、混合检索、租户/角色过滤与测试。
