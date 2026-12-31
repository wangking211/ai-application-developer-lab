# LAB-005I-03B-03B2A：批准基线与工作区依赖治理

## 问题

过去审核的是研发计划，调度时仍向节点传递可变分支名。同一个 main 在两台
节点上可能不是同一版本。此外，批量入队已经拒绝 coding/test 的多前驱，
单任务入队却允许；在父任务完成后才创建的子任务也可能拿不到其原 Worktree。
历史冲突记录不应被第一个成功的父任务覆盖或领取。

## 新的执行合同

1. 调用 `create_run` 与 `approve_plan`。计划审批本身**不再足以执行**。
2. 管理端通过可信仓库登记调用
   `WorkspaceManager.resolve_repository_baseline(repository_id, tenant_id=..., target_branch=...)`，
   明确展示完整 Git Commit SHA。只解析注册仓库的实际本地分支
   `refs/heads/<branch>`，而不是 HEAD、tag 或 revision 表达式。
3. 独立的同租户 reviewer / project_owner / engineering_lead 确认 SHA，调用
   `approve_execution_baseline(tenant_id, run_id, repository_id, expected_base_commit, reviewer, ...)`。
   审批记录保留在 run 的 plan_json.baseline；不允许重复决定或换仓库，变更基线须新建 run。
4. `schedule_approved_run` 检查基线与审批材料，固化 task payload 的
   `repository_id`、`target_branch`（描述用途）、`base_commit`、`baseline_required=true`。
   之后分支移动不改变计划批准的 commit。调度不能静默选择新 HEAD。
5. Node API 兼容 claim protocol 1/2；旧 protocol 1 不能领取计划内 coding/test。
   新 Worker 使用 protocol 2。节点使用完整 SHA 创建 Worktree，禁止分支 fallback，
   在执行前、重试/继承、正常结束后检查租户、项目、登记仓库、Worktree Git common dir、
   实际 HEAD 与 base_commit。普通未提交编辑允许；未经授权移动 HEAD 被阻止。
6. 完成回调必须提供与任务绑定一致的 workspace_id 和 base_commit_verified。
   服务端验证字段的一致性；这是受信节点的执行观察值，不是硬件签名证明。
   缺失 commit、基线/工作区不一致、旧未审批计划等保持 fail-closed；
   现有 journal/reservation 不作虚假正常退出或自动释放，走人工核对流程。

## 依赖与互斥

- 单条和批量入队均禁止 coding/test 多前驱、重复前驱与子任务提前指定工作区。
  已批准的计划内前驱必须使用同一仓库/基线。单条工作区依赖限制同项目和同 run。
- 父任务完成时只将其 Worktree/Node affinity 绑定到唯一、无冲突的直接子任务。
  单条晚入队锁住父任务以串行化父任务完成，已完成父任务的本地 Worktree 会被继承。
- claim 时额外核对历史任务多前驱、父子 workspace/affinity、仓库基线；
  同一已登记 Node 的同一 Worktree 不能同时领取多个活跃 coding/test 任务。
  注册节点的 registry-row 事务锁是互斥依据；不把 legacy 未登记 queue-only 调用
  当作分布式生产锁。
- review 任务允许聚合多个父任务；这不意味着允许自动合并工作区或代码。
  SoftwareRun refresh 对未领取的无效历史计划/工作区依赖给出显式失败原因。
- 低层手工/legacy 队列任务没有 SoftwareRun 基线标记时保留旧兼容路径，
  不声明它们拥有计划审批保护。应用须通过 planner 生成正式研发任务。

## 部署迁移（先服务端后节点）

1. 排空旧任务并验证维护 gate、reservation 与 journal；有未确认的执行继续隔离。
2. 升级数据库服务/Agent Node API；本阶段复用 plan_json、现有任务表和 affinity，无新增列。
3. 备份并核对在途任务。此前仅批准 plan 的 run 需要补充 Git 基线审批；
   已经入队且无基线的旧任务重新规划，不能把旧工作区追认成已审批状态。
4. 再升级 Worker；新节点使用 v2 claim，旧 v1 可继续领取非计划旧任务。
   旧服务端不接受 v2，不能先升级节点。真实 Git 检查需要支持
   rev-parse --path-format=absolute 的 Git（CI 以当前 Linux Git 验证）。
5. 检查所有执行节点已取得批准 commit 的对象；本阶段不自动 fetch/clone/push/merge。
   缺少对象时先经过 operator 确认并修复，避免自动释放不确定任务。
6. API/应用层应从受信身份上下文生成 reviewer；不相信前端或模型自填角色。
   本阶段提供 planner 方法，尚未改造 MindOS 线上 UI、权限及审批接口。

## 验收

- 真 Git：分支推进后按旧审批 SHA 生成 Worktree；缺失对象、可变 ref、tag、
  其他租户/项目/仓库和 HEAD 漂移拒绝。
- 本地 Worker：前后两个基线校验，旧计划或 HEAD 不一致不启动/不完成。
- PostgreSQL：无基线不得调度、审批身份、错误 SHA/仓库、同一基线下发、
  v1 不可领取、回执证据、fan-in/覆盖/跨 run 拒绝、晚加入工作区绑定。
- 专用双 Worker CI：两个 clone 的 main 分别创建了不同的新 commit，
  真实 Worker 仍在两个 Worktree 的原审批 SHA 中修改文件，真实 Docker 测试，
  重启重试与 journal 仍有效。所有产物未提交/推送，评审保持待处理。
- 本阶段不包含跨节点 patch/bundle 传输、签名、三方合并/冲突 UI、
  PR 提交、真实模型调用或 MindOS 线上联调。后续先建立受审核的不可变成果交换。

