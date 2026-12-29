# AI Application Developer Lab

与《AI 应用开发工程师基础》第1—15章配套的教学实验仓库，持续建设 AI 应用开发的可运行课程、代码与综合项目。

> 本仓库是教学起点和实验脚手架，不是生产级平台。默认使用 Mock Provider 与本地模拟数据；真实模型、Embedding、向量数据库、MCP SDK 和云部署均作为可选扩展。

## 环境要求
- Python 3.11+
- Git
- 推荐 VS Code / Cursor / OpenCode

## 快速开始
```bash
python -m venv .venv
source .venv/bin/activate
python -m unittest discover -s tests -v
python demos/run_all.py
```

## LAB-002 FastAPI 综合实战
```bash
pip install -r requirements.txt
uvicorn lab_app.api:app --reload --host 127.0.0.1 --port 8000
```
默认仅用于本机教学演示，不能直接暴露公网。

## LAB-003 知识工程
- 可选真实 Embedding / Chroma：`pip install -r requirements-retrieval.txt`
- 可选 PDF / DOCX 解析：`pip install -r requirements-ingestion.txt`
- HashEmbedding 仅为接口教学替身，不是语义模型。

## LAB-003C 持久化知识流水线
```python
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.sqlite_store import SQLiteVectorStore
from lab_app.retrieval.pipeline import KnowledgePipeline

pipeline = KnowledgePipeline(HashEmbedding(), SQLiteVectorStore("./data/knowledge.db"))
result = pipeline.ingest("lesson.md", tenant_id="school-a", document_id="lesson-01", version="1")
print(result)
pipeline.delete("lesson-01", "1", result["chunk_count"])
```
SQLiteVectorStore 是单机教学持久化实现；检索采用全量扫描余弦相似度，不适合大规模生产。生产环境应以 PostgreSQL 等事务数据库保存权威元数据和 ACL，向量索引作为可重建副本。

## LAB-003D 检索评测
```bash
python -m unittest tests.test_retrieval_evaluation -v
```
提供 query-level HitRate@K 和 MRR 教学评测；不是完整的标准 Recall@K/nDCG 评测套件。

## 目录
- `chapters/ch01` ... `chapters/ch15`：章节实验指导
- `common/`：Token 估算、切分、关键词检索、Agent、工作流与评测
- `lab_app/`：Provider、RAG、工具治理、FastAPI 与 retrieval 子模块
- `demos/`：可运行演示
- `tests/`：自动化测试
- `docs/`：实验规范、教师指南、评分量规及 LAB 实验指导

## 实验路线
- LAB-001：Python 工程基础与 AI 应用核心概念
- LAB-002：模型适配、RAG、工具治理与 API 服务
- LAB-003：Embedding 抽象、向量存储、混合检索和知识权限隔离
- LAB-003B：文档导入、解析、切分、版本与删除生命周期
- LAB-003C：SQLite 持久化索引与知识导入流水线
- LAB-003D：检索质量评测与验收
- LAB-004（规划中）：MCP、Agent 工具协议与多 Agent 协作

## 安全边界
1. 模型输出不是身份、授权或业务规则的依据。
2. 身份与租户上下文必须由可信服务端认证层提供，不能信任客户端自报 tenant_id。
3. 私有知识使用 owner_id 与可信认证上下文匹配。
4. 文件导入必须限制大小、校验实际格式、扫描恶意文件并隔离解析资源；示例代码未覆盖全部生产防护。
5. 工具默认 Mock；真实外部副作用必须有权限校验、人工确认和审计。
6. 禁止提交 `.env`、访问令牌、真实个人数据或生产数据导出。
7. 生产部署前必须补齐认证、授权、租户隔离、限流、监控、备份及安全评审。

## 版本
- V1.0：15 章实验目录、标准库演示和教学规范。
- V1.1：LAB-002 Provider、证据优先 RAG、工具白名单/审批、FastAPI 示例和测试。
- V1.2：LAB-003 Embedding 适配、向量存储接口、混合检索、租户/角色过滤与测试。
- V1.3：LAB-003B 文档导入、切分、内容哈希、版本发布和删除 tombstone 教学实现。
- V1.4：LAB-003C SQLite 持久化向量索引、统一导入流水线和删除接口。
- V1.5：LAB-003D 检索质量评测与验收清单。
