# LAB-005E：测试证据分析、质量门禁与有界自动修复规划

**前置实验：LAB-005A 至 LAB-005D｜建议学时：6—8 学时**

## 1. 实验目标

本阶段将测试结果转化为可追溯的质量证据，并基于失败证据生成受预算约束的修复提案。重点是建立可靠的质量门禁，而不是让模型无限循环修改代码。

交付：
- JUnit XML 解析与测试用例级证据。
- Cobertura XML 行覆盖率解析。
- 失败类别初步诊断。
- 可配置质量阈值。
- 租户隔离的质量证据查询。
- 有次数上限的修复提案。
- 提案与原始测试报告 SHA-256 关联。
- ToolRouter 受控提案入口。

## 2. 质量流水线

    LAB-005C Coding Agent writes code
        -> LAB-005D approved test profile runs
        -> JUnit / Cobertura report artifacts
        -> LAB-005E QualityManager ingests evidence
        -> Quality gate: passed or blocked
        -> Failure diagnostics
        -> Bounded repair proposal
        -> Human / engineering lead reviews proposal
        -> LAB-005C approved coding Agent executes repair
        -> LAB-005D reruns the approved test profile
        -> New evidence and quality gate decision

重要：当前阶段生成修复提案，不直接启动 CodingAgentRunner。真实代码修改仍需走 LAB-005C 的独立高风险审批；测试执行仍需走 LAB-005D 的独立高风险审批。

## 3. JUnit 测试证据

`parse_junit_report(xml_text)` 支持 JUnit `testsuite` 和 `testsuites` 根节点，识别：
- passed
- failure
- error
- skipped

每个用例保存 classname、name、状态、耗时、失败消息和受限详情。报告限制 2 MiB、最多 10,000 个测试用例、单条失败文本最多 4 KiB。拒绝 DTD / ENTITY 声明，避免解析不可信 XML 时引入外部实体风险。

## 4. 覆盖率证据

`parse_coverage_xml(xml_text)` 当前支持 Cobertura 风格的根节点属性：
- lines-covered
- lines-valid

计算行覆盖率 = lines-covered / lines-valid。若质量阈值要求覆盖率但没有提供报告，门禁阻断，而不是默认当作 100%。

其他覆盖率格式需要后续通过独立适配器支持，不能直接假设 JaCoCo、LCOV 与 Cobertura 格式相同。

## 5. 失败诊断

当前诊断器使用确定性规则，将失败初步分类为：
- assertion_or_behavior
- dependency_or_import
- timeout_or_performance
- authorization_or_permissions
- environment_or_service_dependency
- unclassified

这不是 LLM 根因分析，也不能仅凭文本分类就自动改代码。诊断结果只作为修复任务上下文，必须结合源码、测试契约和开发者审核。

## 6. 质量门禁

示例：

    from lab_app.agent.quality import QualityThresholds

    thresholds = QualityThresholds(
        min_pass_rate=1.0,
        min_line_coverage=0.80,
        max_failures=0,
        max_errors=0,
        max_skipped=0,
    )

质量门禁支持：
- 最低通过率。
- 最低行覆盖率。
- 最大失败数。
- 最大错误数。
- 最大跳过数。

默认要求全部通过且无失败/错误；覆盖率阈值默认不启用。每个项目应由项目负责人定义适合自身技术栈的门禁，不能盲目套用统一覆盖率数字。

## 7. 修复提案与预算

`QualityManager.create_repair_proposal` 仅对 blocked 的证据生成提案：
- 记录原始 evidence_id、JUnit 报告 SHA-256 与可选 Cobertura 报告 SHA-256。
- 列出失败测试和诊断建议。
- 默认最多 3 次提案，管理员可配置 0—5 次。
- 超过预算后拒绝继续创建。
- 不允许为了通过测试而简单删除/弱化测试或权限检查。
- 提案绑定 tenant 与 workspace；工具入口还会验证 workspace registry 归属。

修复预算按 tenant + workspace + repair_cycle_id 计数。同一修复周期的每次重测应继续传入相同 repair_cycle_id；新需求或经负责人确认的新修复周期应使用新的 ID。默认 repair_cycle_id 等于 test_run_id。当前预算保存在 manager 进程内存中，进程重启会丢失；生产系统应将 cycle、预算和审计记录持久化，并由项目/任务维度显式开启新 cycle。

## 8. 工具接入

`build_quality_tool_router` 注册 `quality_create_repair_proposal`：
- engineering_lead / test_engineer 可提交。
- 只允许 registry 中已分配的租户。
- 证据必须属于当前租户，且对应 workspace 必须在 registry。
- 工具只创建提案，不执行代码修改、测试、Git push 或合并。

质量证据的写入当前由可信应用服务调用 `QualityManager.ingest`。不要将其直接暴露为可由 LLM 任意传入报告内容和租户 ID 的公共 API；生产 API 必须从已认证执行记录、租户上下文和受控 Artifact 存储中读取证据。

## 9. 测试

    python -m unittest discover -s tests -p 'test_quality.py' -v
    python -m unittest discover -s tests -v

覆盖：
- JUnit 解析、失败分类。
- Cobertura 覆盖率与门禁。
- 缺失覆盖率时阻断。
- XML 格式、DTD/ENTITY、报告大小和用例数限制。
- 修复提案次数预算。
- 跨租户证据访问拒绝。
- 仅允许已登记 workspace 的修复提案。

## 10. 当前明确未完成

- 尚未接入真实 LLM 根因分析；当前是可解释的规则分类。
- 尚未自动计算 Git Diff 摘要或将 diff hash 绑定证据。
- 尚未接入静态扫描、依赖漏洞扫描和 Secret scanning 结果。
- 尚未实现持久化证据库、修复 cycle、预算与审计日志。
- 尚未实现自动派发修复 Agent；提案需经人工审核后再走 LAB-005C。
- 尚未实现自动 PR / Merge；合并属于 LAB-005F，必须单独审批。

## 11. 下一阶段 LAB-005F

Git 分支、变更集和交付门禁：
1. 每个任务使用独立分支或 Worktree。
2. 生成 diff manifest、文件清单和变更摘要。
3. 将 commit / diff hash 与测试证据绑定。
4. 自动生成 PR 描述与验收证据清单。
5. 检查目标分支是否变化并执行冲突检测。
6. Reviewer 独立审批；作者/执行 Agent 不得批准自己的变更。
7. 只有质量门禁通过且人工批准后才允许合并。
8. 禁止自动 push 到 protected branch，禁止自动发布生产环境。
