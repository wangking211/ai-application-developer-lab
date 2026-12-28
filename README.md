# AI Application Developer Lab

与《AI 应用开发工程师基础》第1—15章配套的教学实验仓库（V1.0）。

> 本仓库是可运行的教学起点和实验脚手架，不是生产级平台。模型、向量数据库、MCP SDK、云部署等外部能力采用适配接口或可选扩展，避免课程被单一供应商锁定。

## 环境要求
- Python 3.11+
- Git
- 推荐使用 VS Code / Cursor / OpenCode
- 基础实验仅使用 Python 标准库；需要 FastAPI、pytest 等扩展时按对应实验说明安装。

## 快速开始
```bash
python -m venv .venv
source .venv/bin/activate
python -m unittest discover -s tests -v
python demos/run_all.py
```

## 目录
- `chapters/ch01` ... `chapters/ch15`：章节目标、步骤、验收和拓展任务
- `common/`：可复用教学代码
- `demos/`：可直接运行的端到端小型示例
- `tests/`：标准库单元测试
- `docs/`：实验规范、评分量规和教师使用建议

## 安全边界
1. 不把模型生成内容直接当作授权依据。
2. 身份信息由服务端认证上下文提供，不能信任模型或客户端自报。
3. 教学工具默认使用 Mock，不连接真实支付、发信、发布或删除接口。
4. 日志避免记录密钥、完整个人信息和不必要的原始提示词。
5. 生产部署前必须进行安全、隐私、许可和成本评估。

## 版本说明
V1.0：15章实验目录、标准库可运行演示、基础测试、教学模板与项目验收规范。
