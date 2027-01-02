# 第5章实验：数据处理、HTTP 与 API

**实验编号：** CH05-LAB01 | **建议用时：** 4–5 学时 | **环境：** Python 3.11+、FastAPI、Uvicorn

## 实验目标
从业务需求定义 REST API 契约，理解 HTTP 方法与状态码、请求/响应模型、输入校验、分页、统一错误结构、请求追踪和 OpenAPI 文档。

## 项目场景
实现“课程咨询 API”。使用内存数据和合成内容，不连接真实模型、不保存真实学员信息，也不执行退款等真实业务操作。

## 项目结构
```text
chapters/ch05/
  api/ (main.py, models.py, service.py)
  test_ch05.py
  openapi-example.yaml
  rubric.md
  report-template.md
```

## 步骤一：启动 API
```bash
uvicorn chapters.ch05.api.main:app --reload
```
打开 `http://127.0.0.1:8000/docs` 查看 Swagger UI，或访问 `/openapi.json` 获取机器可读契约。

## 步骤二：创建咨询
```bash
curl -X POST http://127.0.0.1:8000/api/v1/consultations \
  -H "Content-Type: application/json" \
  -H "X-Request-ID: demo-001" \
  -d '{"question":"请介绍 AI 应用开发工程师课程","course_code":"AI-APP-101"}'
``
观察 201 状态码、响应结构和 `X-Request-ID`。相同 X-Request-ID 可以用于多个请求的链路追踪；若需要防止重复创建，应使用 Idempotency-Key。

## 步骤三：分页查询
```bash
curl "http://127.0.0.1:8000/api/v1/consultations?page=1&page_size=10"
``
尝试 page=0、page_size=101，观察参数校验错误。分页响应包含 items、page、page_size、total 和 total_pages。

## 步骤四：检查错误契约
尝试空问题、超长问题、缺少字段、重复 Idempotency-Key 和非法 Idempotency-Key。错误响应统一包含 `error.code`、`error.message`、`error.details`、`request_id`。不要向客户端暴露堆栈、SQL、密钥或内部路径。

## 步骤五：请求追踪
不传 X-Request-ID，服务端生成 ID；传入符合格式的 ID，则在响应头和响应体中回传。X-Request-ID 只负责链路追踪，不用于业务去重。Idempotency-Key 用于创建操作幂等控制。非法或过长 ID 应被替换为服务端生成值。日志只记录 ID、路由、状态码和耗时，不记录请求正文。

## 步骤六：自动化测试
```bash
python -m unittest chapters.ch05.test_ch05 -v
```

## 交付物
API 源码和 OpenAPI 契约；成功、边界、异常测试；curl 请求样例；实验报告，解释 HTTP 状态码、分页策略、错误契约、请求追踪和安全边界。

## 验收要求
- 创建接口返回 201，查询接口返回 200；
- 输入校验失败返回 422，重复 Idempotency-Key 返回 409；
- 分页参数边界明确且返回总量；
- 每个响应都包含 request_id；
- 错误结构稳定，不泄漏内部异常；
- OpenAPI 文档可访问；
- 测试可在无外部服务、无密钥环境中复现。

## 延伸任务
将内存仓储替换为 Repository 接口和 SQLite/PostgreSQL 实现；保持 API 契约不变。不要在路由函数中直接编写 SQL 或模型 Provider 调用。
