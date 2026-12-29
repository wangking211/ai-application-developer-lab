# LAB-004G：MCP 注册发现与客户端连接池

## 学习目标
理解多个 MCP Server 的注册、受控启动、工具发现、连接复用和显式调用审批。

## 架构
```text
Operator Configuration
        |
   MCPRegistry (allowlisted command / args / cwd)
        |
   MCPClientPool
    |          |
 Server A   Server B
    |          |
 list_tools  list_tools
    \          /
  Tool Metadata (untrusted)
        |
 Application Tool Policy / ToolRouter / Approval
        |
 Explicit call_tool(approved=True)
```

## 当前实现
- MCPRegistry：仅接受管理员配置的 server 定义；命令白名单 python/python3/node/npx；名称、参数、环境变量键校验。
- MCPClientPool：异步 stdio 连接、initialize、list_tools、连接复用和关闭。
- 工具发现只返回元数据，不自动调用。
- call_tool 必须由应用层显式传入 approved=True，并且工具必须来自该 Server 的发现列表。
- 可配置 allowed_roots 限制 Server 工作目录。

## 安装与运行
```bash
pip install -r requirements-mcp.txt
python -m unittest discover -s tests -p 'test_mcp_registry.py' -v
```
连接本地课程 MCP Server 的示例：
```python
import asyncio
from lab_app.mcp.registry import MCPRegistry, MCPServerConfig
from lab_app.mcp.pool import MCPClientPool

async def main():
    registry = MCPRegistry()
    registry.register(MCPServerConfig("course-server", "python", ("-m", "lab_app.mcp.server"), cwd="."))
    pool = MCPClientPool(registry, allowed_roots=(".",))
    try:
        tools = await pool.connect("course-server")
        print([tool["name"] for tool in tools])
        result = await pool.call_tool("course-server", "search_course_catalog", {"keyword":"RAG"}, approved=True)
        print(result)
    finally:
        await pool.close_all()

asyncio.run(main())
```

## 安全边界
- Server 配置属于可信运维配置，不能由 LLM 或用户自由构造。
- 不使用 shell=True，不接受任意命令或 shell 字符串。
- MCP 工具描述、Schema、结果和外部内容均是不可信输入。
- `approved=True` 是教学层显式门槛，不等同于生产授权；生产必须由 ToolRouter 根据认证身份、租户、工具风险和审批记录决定。
- stdio 子进程权限等同于运行本课程的操作系统用户；生产应使用隔离账户/容器、资源限制和网络出口策略。
- 连接池当前为进程内实现，没有重连退避、心跳、并发限流、租户级连接隔离和持久化审计。

## 学生实践
1. 注册两个不同 MCP Server 并比较工具目录。
2. 实现连接断开后的指数退避重连和健康检查。
3. 将发现的 JSON Schema 转为严格参数校验，不信任模型传入字段。
4. 将 call_tool 的 approved 标志替换为 ToolRouter 授权回调，关联 tenant/user/roles。
5. 增加工具调用超时、并发限制、结果大小限制和敏感字段脱敏。
6. 为只读、可写和高风险工具建立不同审批策略。

## 验收
- 未注册、禁用或非白名单命令不能启动。
- 工作目录必须位于显式允许根目录内。
- 可连接 MCP Server 并发现工具。
- 未显式批准不能调用工具。
- 仅可调用当前 Server 已发现的工具。
- 连接能正常关闭；单元测试不需要启动外部服务。

## 生产差距
当前是教学客户端连接池，不是完整 MCP Gateway。需要补充生产级身份传递、租户隔离、策略引擎、ToolRouter 集成、进程沙箱、审计、连接健康管理、速率限制和安全评估。
