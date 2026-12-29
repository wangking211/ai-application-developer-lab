# LAB-003D：知识检索验收与评测

## 目标
用固定评测集验证检索质量和访问控制，而不是仅凭演示问答判断系统可用。

## 当前评测指标
- Recall@K：前 K 条结果中是否至少命中一个相关文档（本教学实现按 query-level hit rate 统计）。
- MRR：第一个相关文档排名倒数的平均值。
- ACL 验收：跨租户、角色和 owner 的负向测试必须零泄漏。

## 评测用例格式
```python
cases = [{
  "query_id": "q1", "tenant_id": "school-a", "user_id": "student-1",
  "roles": ["student"], "query": "RAG 是什么？",
  "relevant_document_ids": ["rag-intro"]
}]
```

## 运行
```bash
python -m unittest discover -s tests -v
```

## 完整验收清单
1. 文件：TXT/MD 正常导入；PDF/DOCX 在安装可选依赖后可解析；空文件和不支持格式明确失败。
2. 切分：chunk ID 稳定，长度与 overlap 参数有效，内容哈希可追踪。
3. 持久化：新建 SQLiteVectorStore 实例后仍可读取已写入资料。
4. 更新：相同文档的新版本有独立 chunk ID；发布切换逻辑仍需在 LAB-003E 完成原子化。
5. 删除：指定版本 chunk 从活动索引中删除；同步检查缓存、备份及衍生数据的策略。
6. ACL：跨 tenant、未授权 role、非 owner 均不得返回知识正文或引用。
7. 检索：固定数据集统计 Recall@K 与 MRR；对比 dense_weight 和不同 chunk_size。
8. 可观测性：记录 ingestion 阶段耗时、失败原因、chunk 数和索引操作结果。

## 当前边界
当前 SQLite 适配器为教学级全量扫描，HashEmbedding 非语义向量。`Recall@K` 的当前实现是 query-level hit rate，尚不是标准的相关文档召回率（relevant retrieved / all relevant）。生产评测还应增加 nDCG、Precision@K、faithfulness、citation correctness、拒答率、权限违规率、延迟和成本。
