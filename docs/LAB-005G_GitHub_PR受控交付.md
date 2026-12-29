# LAB-005G：GitHub PR 交付接入与受控草稿 PR

**前置实验：LAB-005A 至 LAB-005F｜建议学时：4—6 学时**

## 1. 实验目标

将 LAB-005F 已审核的 Change Manifest 安全地交接给 GitHub Pull Request。当前阶段只创建 Draft PR，不 push、不 merge、不启用 auto-merge、不发布、不部署。

## 2. 交付前置条件

必须同时满足：
1. manifest 属于当前 tenant。
2. LAB-005F review 属于该 manifest，且状态为 `approved_for_merge`。
3. review 绑定 LAB-005E evidence，质量门禁为 `passed`。
4. evidence 与 manifest 属于同一个 workspace。
5. manifest repository_id 与指定 GitHub repository 完全一致。
6. GitHub 上任务分支已经由受控 Git transport 推送。
7. 远端 head SHA 与审核 manifest 的 head_commit 完全一致。
8. base/head compare 状态为 ahead，且 ahead_by 至少为 1、behind_by 为 0。
9. 比较结果未标记 too_large。

任一条件不满足，阻止 PR 创建。空 PR、远端分支漂移、base 已前进、审核状态变化均要求重新生成 manifest、测试证据和审核记录。

## 3. 核心模块

文件：`lab_app/agent/github_handoff.py`

`GitProvider` 是提供方契约，包含：
- `resolve_ref(repository, ref)`
- `compare(repository, base, head)`
- `create_pull_request(..., draft=True)`

`GitHubHandoffManager` 完成：
- 验证租户、仓库、manifest、review 和 quality evidence。
- 验证远程 head SHA 与本地审核快照一致。
- 验证 base/head 比较结果。
- 在 PR 描述中写入 manifest ID、change_set SHA-256、diff SHA-256、base/head commit、quality evidence 与 review ID。
- 仅创建 Draft PR。
- 同一 tenant + manifest 在当前进程中幂等，避免重复创建。
- 按 tenant 隔离 handoff 查询。

## 4. 安全边界

- 该模块不执行 Git push；远程分支必须事先由可信 Git transport 推送。
- 不执行 merge、enable auto-merge、release 或 deploy。
- Provider 由可信应用代码注入，不能由 Agent prompt 任意选择。
- tenant、author、reviewer、角色必须来自认证上下文。
- 当前 handoff 幂等索引仍是内存状态。生产需用数据库唯一约束（tenant_id, manifest_id）和 PR 创建前后的恢复状态，防止“GitHub 已创建 PR、应用在写入记录前崩溃”造成重复创建。
- 真实 Provider 应使用 GitHub App installation token，最小化 repository permissions；禁止把个人 PAT 或组织管理员 token 暴露给 Coding Agent。

## 5. 重要限制

本阶段尚未实现真实的 GitHub App token 生命周期、Git push transport、PR 状态同步、branch protection / required checks 查询、review thread 同步和 webhook。GitProvider 是可测试的适配契约，测试使用 FakeProvider；不能将 FakeProvider 测试结果误认为已完成真实 GitHub 线上 PR 创建。

## 6. 测试

    python -m unittest discover -s tests -p 'test_github_handoff.py' -v
    python -m unittest discover -s tests -v

覆盖：
- 已审核且质量通过后创建 Draft PR。
- 幂等防止重复 PR。
- 远端 head SHA 不一致阻断。
- base 分支前进阻断。
- 空 PR 阻断。
- 未批准审核阻断。
- 跨租户 handoff 查询拒绝。

## 7. 下一阶段 LAB-005H

1. GitHub App installation 配置与最小权限授权。
2. 远程分支 push transport，仍需独立高风险审批。
3. PR 元数据、checks、reviews、review threads 同步。
4. PR 新提交触发新 manifest 与质量证据。
5. Required checks、CODEOWNERS 与 branch protection 读取。
6. Webhook 签名验证、重放防护、幂等事件处理。
7. 人工审批后才允许调用 merge API；当前不开放自动合并。
