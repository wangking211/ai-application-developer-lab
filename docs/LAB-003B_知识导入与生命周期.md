# LAB-003B：知识导入、切分、版本与删除

## 本阶段目标
把单纯检索实验扩展为可重复的知识导入流水线：文件读取 → 文本抽取 → 清洗 → Chunk → 元数据 → 索引准备 → 版本发布 → 删除/停用。

## 当前支持
- TXT、Markdown：Python 标准库读取。
- PDF：可选 `pypdf` 文本抽取。
- DOCX：可选 `python-docx` 段落与表格文本抽取。
- Chunk：复用 `common.chunking.split_text`，可设置长度与重叠。
- 元数据：tenant、source、version、access_level、roles、owner、content hash、status。
- 生命周期：教学用 `KnowledgeRegistry` 支持版本 superseded 与删除 tombstone。

## 安装可选解析器
```bash
pip install -r requirements-ingestion.txt
```

## 示例
```python
from lab_app.retrieval.ingestion import ingest_file
from lab_app.retrieval.lifecycle import KnowledgeRegistry

chunks = ingest_file("lesson.md", tenant_id="school-a", document_id="lesson-01", version="1")
registry = KnowledgeRegistry()
registry.publish("lesson-01", "1", chunks)
print(registry.active_chunks("school-a"))
```

## 学生实践任务
1. 使用同一份 Markdown 和 DOCX 资料分别导入，比较文本抽取差异。
2. 调整 chunk_size / overlap，记录 chunk 数量、平均长度与检索效果。
3. 为每份资料增加许可、作者、语言、更新时间和审核状态。
4. 导入 V1 后发布 V2，验证旧版进入 superseded 状态。
5. 删除资料，验证活动清单不再返回该资料。
6. 扩展 PDF 页面号、DOCX 标题层级等来源定位元数据。
7. 对扫描 PDF 给出明确提示：当前 pypdf 仅抽取文本，不包含 OCR。

## 验收与边界
- 不支持的扩展名明确报错；空文件不生成空知识块。
- 每个 chunk 具有稳定 ID、来源、版本和内容哈希。
- 不同租户资料不能混合发布。
- 私有资料通过 owner_id 与认证上下文匹配；不能用 document_id 冒充 owner_id。
- 当前生命周期注册表为内存实现，进程重启后不保留；删除 tombstone 不等同于清除向量数据库、备份、缓存和衍生索引。
- 生产环境需使用事务数据库保存元数据，向量索引更新/删除需有可靠任务队列、幂等处理、重试、审计和一致性校验。

## 安全提示
文件导入属于不可信输入。正式系统还需限制文件大小、检查 MIME 与实际格式、恶意文件扫描、解析超时和资源隔离；校验来源许可；对抽取文本做提示注入防护。不可仅凭文件名判断文件类型。
