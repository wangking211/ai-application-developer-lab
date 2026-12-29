# LAB-004A：MCP Server、MCP Client 与安全工具调用

## 学习目标
- 理解 MCP Host、Client、Server、Tools 的关系。
- 使用 MCP SDK 将应用能力暴露为标准工具。
- 使用 stdio transport 完成本地客户端连接。
- 区分只读查询与具有外部副作用的操作。
- 理解工具描述不等于授权，MCP 不自动提供业务身份认证。

## 架构
```text
MCP Host (IDE / Agent)
        |
   MCP Client
        | stdio
   MCP Server
        |
  Tool handlers
   /    |      \
课程查询 课程详情 报名审核请求（仅草稿）
```

## 安装与运行
```bash
pip install -r requirements-mcp.txt
python -m lab_app.mcp.server
```
服务通过 stdio 等待 MCP Host 连接，直接运行后终端保持等待是正常现象。客户端演示：
```bash
python -m lab_app.mcp.client_demo
```

## 本阶段工具
- `search_course_catalog(keyword)`：只读搜索模拟课程目录。
- `get_course_detail(course_id)`：只读读取课程详情。
- `request_course_enrollment(course_id, learner_ref)`：仅返回待人工审核的报名请求，不创建报名、不收费、不写入外部系统。

## 学生实践任务
1. 安装 SDK，启动 Server，使用 MCP Inspector 或课程客户端列出工具。
2. 调用搜索工具，测试空关键词、大小写和不存在课程。
3. 调用详情工具，验证错误输入返回可理解错误。
4. 调用报名请求工具，确认其只生成审批请求，不产生外部副作用。
5. 为工具增加输入长度限制、结构化错误码、审计 trace_id。
6. 将工具清单导出为 JSON，检查名称、描述和参数 schema 是否清晰。
7. 尝试接入第二个 MCP Server，并记录客户端连接与断开过程。

## 验收标准
- MCP Client 能连接 Server 并完成 initialize。
- 能列出 3 个工具并成功调用只读工具。
- 无效课程 ID 得到明确错误。
- 报名请求不会产生真实报名、付款或其他外部副作用。
- 学生能够解释 Host / Client / Server / Tool 的职责。

## 安全与生产边界
- 本实验默认 stdio 本机连接；不要直接将示例服务暴露公网。
- 工具参数和 MCP 调用内容均是不可信输入，必须服务端校验。
- MCP Server 不应自行相信客户端传来的 tenant_id、user_id 或 role；真实身份应来自可信认证上下文。
- 只读工具与写操作分离；写操作需独立授权、人工确认、幂等键和审计。
- 不允许通过工具执行任意 shell、eval、任意文件路径读写或未受控网络请求。
- 上线前需评估 SDK 版本、安全公告、传输认证、权限范围、速率限制和日志脱敏。

## 延伸
LAB-004B 将实现 Agent Tool Router、调用策略、人工审批状态和执行轨迹；LAB-004C 再进入多 Agent 协作。
