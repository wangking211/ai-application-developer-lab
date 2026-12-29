# LAB-003C：持久化索引与知识流水线

## 本阶段交付
- `SQLiteVectorStore`：标准库 SQLite 持久化教学向量库，重启后可恢复文档正文、向量和 ACL 元数据。
- `KnowledgePipeline`：将文件导入、Chunk、Embedding、索引写入串成一条可调用流水线，并支持按文档版本删除索引。
- 自动化测试：验证跨实例持久化、ACL 元数据恢复、租户隔离和删除行为。

## 快速开始
```python
from lab_app.retrieval.embeddings import HashEmbedding
from lab_app.retrieval.sqlite_store import SQLiteVectorStore
from lab_app.retrieval.pipeline import KnowledgePipeline

pipeline = KnowledgePipeline(HashEmbedding(), SQLiteVectorStore("./data/knowledge.db"))
result = pipeline.ingest("lesson.md", tenant_id="school-a", document_id="lesson-01", version="1")
print(result)
# 删除该版本：使用返回的 chunk_count
pipeline.delete("lesson-01", "1", result["chunk_count"])
```

## 实验任务
1. 关闭进程后重新创建 SQLiteVectorStore，验证数据恢复。
2. 发布 V2 前先导入新版本，比较新旧版本检索结果；设计原子切换，避免更新窗口中旧新版本混杂。
3. 实现知识库级别 ACL，并验证服务端认证上下文不能由客户端伪造。
4. 为大文件增加异步任务表、状态机、幂等键和失败重试。
5. 统计导入耗时、chunk 数量、embedding 耗时、索引耗时与失败原因。
6. 设计删除核验流程，检查主索引、缓存、备份和衍生索引的删除状态。

## 验收标准
- SQLite 存储重启后能恢复向量、正文和权限元数据。
- 更新已有 ID 采用 upsert，不产生重复行。
- 不同租户的检索结果严格隔离。
- 删除指定版本后，该版本不再出现在活动检索结果中。
- 解析失败不得产生半成品索引；索引失败应记录失败并允许安全重试。

## 教学实现边界
SQLiteVectorStore 用于单机教学与原型验证，不是高并发向量数据库；当前检索是全量扫描后计算余弦相似度，数据量大时性能会下降。HashEmbedding 不是语义模型。生产系统建议将 PostgreSQL 保存为权威元数据与权限来源，向量数据库只保存可重建的检索索引；索引写入、删除和版本切换应通过持久化任务队列与 outbox/event 机制保证一致性。删除应有审计与备份保留策略。
