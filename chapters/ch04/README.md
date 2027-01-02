# 第4章实验：Python 项目工程化

**实验编号：** CH04-LAB01 | **建议用时：** 3–4 学时 | **环境：** Python 3.11+，标准库

## 实验目标
将单文件脚本改造成结构清晰、可测试、可配置的 Python 小型应用，掌握模块边界、数据模型、类型提示、异常处理、日志和单元测试。

## 实验项目
实现一个“课程咨询请求处理器”：接收结构化请求、校验字段、生成可审计答复草稿、读取环境配置、记录请求 ID 和处理结果。不会连接真实模型，也不保存真实个人信息。

## 项目结构
```text
chapters/ch04/
  mini_app/
    __init__.py
    config.py
    errors.py
    models.py
    service.py
    main.py
  test_ch04.py
  rubric.md
  report-template.md
```

## 步骤一：理解模块边界
阅读 `mini_app`。业务规则放 service；配置读取放 config；输入输出结构放 models；领域异常放 errors；main 只负责组装依赖和 CLI 输出。避免循环导入和把所有逻辑写进 main。

## 步骤二：运行应用
```bash
python -m chapters.ch04.mini_app.main
```
预期输出 request_id、合成答复草稿、来源标签和人工复核标志。该答复由确定性模板生成，不是模型生成。

## 步骤三：修改配置
通过环境变量修改 `APP_ENV`、`LOG_LEVEL` 和 `MAX_QUESTION_LENGTH`。尝试非法日志级别和非正数长度，确认应用明确报错。

## 步骤四：观察异常与日志
```bash
python -m unittest chapters.ch04.test_ch04 -v
```
区分输入校验错误和系统配置错误。日志不得包含完整咨询文本、密码、Token 或个人敏感信息。

## 步骤五：扩展
增加一个字段（例如 course_code 的业务规则），同步修改模型、校验、服务、测试和文档。设计正常、边界和异常用例。

## 验收要求
- 模块职责清楚，无循环依赖；
- 公开函数有类型提示和必要 docstring；
- 环境变量可覆盖且有校验；
- 业务错误使用明确异常类型；
- 日志包含 request_id，不泄漏原始问题；
- 至少 3 个正常、2 个边界、2 个异常用例；
- 自动化测试通过。

## 交付物
项目源码、模块依赖图、测试结果、实验报告和代码复盘。说明未来接入真实模型 API 时应使用独立 Provider 适配层，不应将调用直接写入 CLI 或业务模型。
