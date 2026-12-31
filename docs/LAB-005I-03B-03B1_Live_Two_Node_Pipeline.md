# LAB-005I-03B-03B1：独立双 Worker 进程研发链路验收

## 本阶段目标与边界

在同一 Linux CI 主机上，以真实连接和持久化组件验证两个独立 Agent Node 进程，
不将 Mock HTTP 回调、模型接口响应或者成功退出冒充真实业务验收。

- 真实：FastAPI/Uvicorn loopback HTTP、AgentNodeApiClient、PostgreSQL 登记与队列、
  独立 Worker 进程、Worker 生产配置构建逻辑、执行日志/本地 SQLite、Git clone/worktree、
  进程 scope、固定摘要 Docker 容器、任务 DAG 与独立计划审批。
- 替代：两种 CLI 本阶段使用确定性本地编程测试程序，模拟 exec/run 的参数形态，
  真实修改沙箱 Git 文件；临时测试节点凭证仅通过父子进程 stdin 传递，生产 OS Keyring
  在测试 helper 内暂时替代；不修改生产 credential backend。
- 两节点是两个独立 PID、SQLite 数据目录、工作目录与 Git clone，**不是两台机器**。
  测试驱动生产 Worker 的 initialize/run_once，在 journal session 内按步控制；
  不覆盖 systemd/launchd/Windows 服务守护或长时间 run_forever。
- 不调用模型、联网生成代码、使用个人 API key，不部署 MindOS，不提交或推送任务产物。
  不将 CI 测试凭证替代方案用于生产。

## 验收步骤

1. 两节点通过 HTTP 一次性 enrollment，实际启动 Worker、报告运行时。
2. 真实 planner 创建并独立审批两个独立 coding task 的 DAG，运行时能力未批准前禁止领取。
3. 管理员分别批准 coding/test 后，并发发出两个 run_once 控制指令，检查任务实际分配给两个 Node。
4. Codex 形态 fixture 写入文件后正常退出；OpenCode 形态 fixture 首次写 retry marker 并退出 7。
   队列必须记录 retry_wait，释放第一次 reservation，保留该 Worktree 的节点亲和性。
5. 正常停止 OpenCode Worker；Codex Worker 在自己的 Worktree 上执行固定镜像测试。
   等待重试时刻后 Codex 也不能领取 OpenCode 原工作区的任务。
6. 使用原 Node 配置启动新 PID，读取持久化 SQLite/Journals，领取新的 execution/reservation，
   fencing_token 增长、原 Worktree 不变，fixture 仓库文件变更完成，随后真实 Docker 测试通过。
7. 检验两个实际 Worktree 隔离、相同测试基线 commit、原始 checkout 与 main 无更改。
   两次 test 的容器正常退出并已删除，事件序列完整，5 个 reservation 全部释放。
8. 未配置 review_handler，人工评审任务仍处于 queued；严禁伪造 approved 或自动 merge。

## 本地/CI 执行

普通测试集中的本地 fixture 合同测试使用真实 Git 和进程，不要求 PostgreSQL/Docker。
完整验收要求安装 requirements.txt、requirements-test.txt、requirements-github.txt，
配置专用测试 PostgreSQL，Docker 中预拉取摘要固定的 alpine 测试镜像：

```bash
export LAB_TEST_POSTGRES_DSN='<dedicated test PostgreSQL DSN>'
docker pull alpine:3.20
export LAB_MULTI_NODE_TEST_IMAGE="$(docker image inspect alpine:3.20 --format '{{index .RepoDigests 0}}')"
export LAB_MULTI_NODE_REQUIRED=1
python -m unittest discover -s tests -p 'test_live_multi_node_pipeline.py' -v
```

专门的 GitHub Actions job 强制 LAB_MULTI_NODE_REQUIRED=1，缺少 PostgreSQL、Docker 或镜像即失败，
不允许条件跳过冒充成功。测试只在临时 Git 仓库内执行，测试 DB 使用唯一 tenant。
CI 的业务证据标识为 `LIVE_TWO_NODE_EVIDENCE`；必须同时检查 job conclusion。

## 下一阶段风险与证据门槛

- 此次证明两个独立 Worktree，不能证明多父 DAG 的代码自动合并；共享依赖的 fan-in
  需显式 workspace lineage/冲突处置，禁止取第一个完成的父任务作为隐含合并。
- 此次 Git clone 具有共同基线，不能证明生产节点位于同一个不可变 commit；
  需设计审批绑定 SHA 与跨节点一致性检查。
- 真实 CLI 版本/帮助验证已在上一阶段运行，真实授权模型编程、两台真实设备、
  MindOS 线上任务调度以及受控变更审查仍需单独验收。
