# 第6章实验：大模型 API 集成与故障治理

**CH06-LAB01 | 5–6 学时 | Python 3.11+ | 默认离线、标准库**

## 学习目标

在第5章课程咨询 API 的基础上，设计一个可切换模型、可验证输出、可限制失败重试的模型调用边界。复用 LAB-004D 的 `ChatMessage` 与 `MockChatModel`，不改变已有 Agent 的字符串返回接口。本章独立适配器增加结构化结果与用量元数据。第7章将进一步管理 Prompt 版本与回归测试。

```text
合成课程问题 → ResilientClient（预算、退避、熔断）
               → Provider（Mock / 兼容 Chat Completions）
               ← Completion（文本、可选用量）
               → JSON 结构校验 → StructuredAnswer + 观测结果
```

| 能力 | MockAdapter | OpenAICompatibleAdapter |
|---|---|---|
| 文本生成 | 固定教学结果 | 由所选模型生成 |
| JSON 结构验证 | 调用方校验 | 调用方校验，不承诺供应商强制 Schema |
| Token 用量 | 固定模拟 100/40 | 响应有合法 usage 才报告 |
| 流式、工具调用 | 不支持 | 本章未实现 |
| 网络 | 不使用 | 只在显式选择实连时访问配置端点 |

## 1. 启动离线示例

在仓库根目录执行：
```bash
python -m chapters.ch06.demo
```
预期输出：model=offline-mock，attempts=1；response 含 Mock 标记；evidence 为空；limitations 包含模拟输出说明。模拟 Token 100/40；以示例输入/输出单价 1/2 每百万 Token 计算得 0.00018（单位为所选货币，非真实价格）。

## 2. 实现接口和结构校验

阅读 `provider.py`，在 `starter/exercise.py` 实现三个 TODO。比较简单文本接口与带用量的 Completion。用 `parse_answer` 测试合法对象、缺字段、额外字段、重复键、非字符串、超长响应。

结构正确不代表内容真实，evidence 字段也不是证据授权或真实性验证。模型输出不直接触发业务动作。

## 3. 故障注入实验

```bash
python -m unittest discover -s tests -p test_ch06_provider.py -v
```

测试使用 Scripted Provider 和 Fake Clock；HTTP 契约用注入式 FakeOpener，不访问网络。默认最多 3 次尝试（含第一次），单次 socket timeout 4 秒，逻辑总预算 10 秒，初始退避 0.5 秒、倍增至上限 3 秒；有效 Retry-After（秒或 HTTP-date）优先，若超出剩余预算则不再等待。缺失或不合法的 Retry-After 回到退避。

| 场景 | 预期 |
|---|---|
| 首次成功 | 1 次调用 |
| 429 + Retry-After=2 | 等待 2 秒（模拟时钟），第二次成功 |
| 503 → 超时 → 成功 | 3 次调用，退避 0.5s、1s |
| 429 + Retry-After=20 | 不等待，不再次调用，BUDGET_EXHAUSTED |
| 401/403 | AUTH_ERROR，立即停止 |
| 不合格 JSON | INVALID_OUTPUT，不盲目重试 |
| 3 次逻辑调用连续耗尽 | 熔断打开，后续 CIRCUIT_OPEN（默认冷却 15s） |
| 冷却结束 | 单次探测；成功关闭熔断，瞬时故障再打开 |
| 无用量 | 显式 None，不假装为零 |

将结果填写到报告，解释为何调用次数与逻辑请求次数不同。改用更小的预算，观察下一次 timeout 如何被裁剪。失败响应的用量通常无法确定，不能声称重试无费用。

## 4. 可选真实 API（教师授权）

默认模式永不读取真实 API 配置。若教师允许，按照 config.env.example 在本机环境变量中配置可信 HTTPS AI_BASE_URL（例如服务商提供的 v1 根路径）、AI_API_KEY、AI_MODEL。不要将密钥写入命令历史、源代码或实验报告，不使用真实个人数据。

```bash
python -m chapters.ch06.demo --provider openai-compatible
```
可能产生费用。必须先核验供应商的 Chat Completions 兼容性、模型可用性与实际费率。若输出不符合 Schema，程序明确失败而不是假造结果。不支持自动降级到 Mock 伪装成真实模型响应。

## 5. 排障与边界

- 401/403：检查授权，不重试；不要打印密钥。
- 429：查看服务商限流，遵守等待时间与本地预算。
- 5xx/超时：有限重试；预算耗尽或熔断后停止。
- TLS / 其他网络错误：停止，管理员核对端点或证书，不关闭 TLS 验证。
- HTTP 重定向禁止，响应体上限 256KiB；端点是可信管理员配置，不可接收用户任意 URL。
- urllib timeout 是 socket 超时，逻辑预算不是硬墙钟取消保证；慢速持续传输可能超时预算后才返回。生产应采用可取消异步客户端、严格端到端 deadline。
- 本章熔断仅单线程、单进程教学；不提供并发/多租户配额、主动令牌桶限流、分布式熔断、抖动、持久化或真实计费。
- 重试生成可能重复计费，不将此策略用于有副作用的工具调用。Token、价格和用量均必须区分合成与实际。
- 本章映射 CH05 课程咨询路由，但不自动接入 CH05 服务，不影响 API 契约；真实集成作为扩展练习。

## 交付与验收

提交学生 scaffold 实现、至少 3 正常/2 边界/2 异常测试、调用证据及报告。参考实现由仓库现有全量 unittest CI 自动发现；教师可用上述专项命令复验。评分见 rubric.md。真实模型访问不是必做，不提交任何密钥、真实学员信息、真实模型账单或未经许可的数据。
