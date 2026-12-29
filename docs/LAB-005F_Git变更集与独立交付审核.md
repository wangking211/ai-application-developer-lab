# LAB-005F：Git 变更集、交付清单与独立代码审核

**前置实验：LAB-005A 至 LAB-005E｜建议学时：6—8 学时**

## 1. 实验目标

将 Worktree 中的 Git 变更转换为可审查的交付清单，并把代码变更与质量证据绑定。作者与审核人必须分离；质量门禁不通过时不能提交审核或批准合并。

本阶段是只读交付治理模块：不执行 git add、commit、push、创建远程 PR、merge 或 release。

## 2. 交付链路

    Assigned Worktree
      -> Git status + diff snapshot
      -> Change Manifest (base/head/diff hash/files)
      -> Attach LAB-005E quality evidence
      -> Submit for independent review
      -> Reviewer decision
          -> changes_requested
          -> approved_for_merge
      -> LAB-005G: remote PR / protected branch integration

## 3. Change Manifest

`GitDeliveryManager.create_manifest` 生成：
- tenant / project / repository / workspace。
- 任务分支、任务起始 commit、当前 HEAD。
- 变更文件路径与 Git 状态。
- 未跟踪文件的大小和 SHA-256。
- 受限大小的 Diff 摘要与 SHA-256，以及同时绑定未跟踪文件路径、大小和内容哈希的完整 change_set_sha256。
- 可选的质量证据门禁状态。

限制：
- Worktree 必须属于当前租户且处于 active 状态。
- 当前分支必须与 Workspace 分配分支一致。
- 最多 500 个变更文件。
- 单个未跟踪文件最多 2 MiB。
- Diff 最多 1 MiB；Git 输出由 WorkspaceManager 限制。
- 不接受敏感文件、凭据路径、Git 元数据、符号链接和路径穿越。
- Git 外部 diff driver 与 rename 检测关闭。

当前 manifest 与 review record 存在进程内存中，适合教学与单进程演示，不是持久化、不可篡改的审计系统。生产应将 manifest、Diff Artifact、签名/哈希链和审核记录写入持久化存储。

## 4. 质量证据绑定

创建审核提交时可传入 LAB-005E 的 evidence_id：
- evidence 必须属于当前租户。
- evidence 必须对应同一个 workspace。
- 只有 gate_status=passed 才能提交审核。
- 审核记录保存 evidence_id 与 gate 状态。

不传质量证据时允许创建草稿 manifest，但不能获得 approved_for_merge。生产环境应按项目策略强制要求证据，且验证测试证据对应的 commit / diff hash 与本次 manifest 一致。当前实现校验 tenant/workspace 与 gate 状态，尚未实现测试运行时源码快照与 diff hash 的强绑定；因此这是教学阶段门禁，不应直接作为生产合并保护规则。

## 5. 独立审核

`submit_for_review` 创建 awaiting_review 记录。
`decide_review` 支持：
- approved_for_merge
- changes_requested

审核规则：
- 作者不能审核自己的交付。
- 审核决定只允许执行一次。
- 必须提供不同于作者的 reviewer_id。
- 质量门禁不是 passed 时禁止批准。
- 审核拒绝不删除变更，作者应修复后重新生成 manifest 并提交新审核。

## 6. 示例

    from lab_app.agent.git_delivery import GitDeliveryManager

    delivery = GitDeliveryManager(workspace_manager, quality_manager)

    manifest = delivery.create_manifest(
        workspace_id=workspace_id,
        tenant_id=tenant_id,
        quality_evidence_id=evidence_id,
    )

    review = delivery.submit_for_review(
        manifest_id=manifest["manifest_id"],
        tenant_id=tenant_id,
        author_id=authenticated_author_id,
        quality_evidence_id=evidence_id,
    )

    # Reviewer identity must come from authenticated application context.
    result = delivery.decide_review(
        review_id=review["review_id"],
        tenant_id=tenant_id,
        reviewer_id=authenticated_reviewer_id,
        approved=True,
        comment="Reviewed and accepted.",
    )

不要从 Agent prompt 中接受 tenant_id、author_id、reviewer_id 或角色；这些必须由可信应用身份上下文注入。当前基础 manager API 是教学层接口，生产 Web/API 层必须接入真实身份认证和角色授权。

## 7. 测试

    python -m unittest discover -s tests -p 'test_git_delivery.py' -v
    python -m unittest discover -s tests -v

覆盖：
- Diff / branch / base commit / untracked hash。
- 敏感文件与跨租户访问拒绝。
- 质量门禁阻止提交审核。
- 作者不能批准自己的交付。
- 审核拒绝与审核重放保护。
- manifest 生成不执行 commit 或 push。

## 8. 当前未实现与生产化缺口

- 没有远程 Pull Request API。
- 没有真实 GitHub/GitLab reviewer 身份映射。
- 没有 protected branch / CODEOWNERS / required checks 查询。
- 没有把质量报告与同一个 commit/diff hash 做密码学级绑定。
- manifest 和 review 暂存于内存。
- 没有 merge、release 或部署动作。

## 9. 下一阶段 LAB-005G

1. GitHub / GitLab Provider 抽象与最小权限 OAuth/App 安装。
2. 将 manifest 和证据生成远程 PR 描述与附件。
3. 检查 required status checks、branch protection、CODEOWNERS。
4. 获取 PR reviews 和 review threads，关联修复任务。
5. PR 更新后重新计算 diff hash 并重新跑质量门禁。
6. 只有外部平台确认审核通过、检查通过，才请求受控 merge。
7. merge 仍需独立审批；默认禁止自动部署。
