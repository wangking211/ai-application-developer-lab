# 第3章实验：Token、上下文预算与模型成本选择

**实验编号：** CH03-LAB01 | **建议用时：** 2–3 学时 | **环境：** Python 3.11+（标准库）

## 实验目标
区分字符数、估算 Token 和真实 tokenizer 计数；为 system/history/retrieval/output 预留预算；识别上下文超限；估算输入输出成本；明确所有估算假设。

## 文件
- `budget_planner.py`：上下文预算和成本估算。
- `pricing_scenarios.json`：合成价格和业务场景。
- `test_ch03.py`：边界与异常测试。
- `rubric.md`、`report-template.md`：评分和报告模板。

## 步骤一：理解估算边界
仓库 `common/token_cost.py` 已有简单字符比例估算。本实验不重复造“精确 tokenizer”。真实项目应使用目标模型/Provider 对应 tokenizer 或官方 usage。中文、英文、代码、JSON、图片和工具调用开销不同，字符比例法只适合预算初筛。

## 步骤二：运行预算规划器
```bash
python chapters/ch03/budget_planner.py
```
观察 context window、system/history/retrieval/output、安全余量、输入 Token 估算和超限建议。

## 步骤三：修改预算
修改 JSON 中的 context_window、各部分字符数、max_output_tokens、safety_margin_tokens，至少构造一组预算充足和一组超限的情形，记录压缩建议。

## 步骤四：估算成本
`调用成本 = 输入Token/1,000,000 × 输入单价 + 输出Token/1,000,000 × 输出单价`。乘以日调用量和运行天数得到周期估算。说明是否计入缓存、重试、多模态、工具调用、税费和汇率。

## 步骤五：模型选型
至少比较两个模型假设，比较上下文窗口、质量证据、延迟、数据部署要求、工具能力、单次/月度成本和降级策略。样例价格均为虚构教学数字，必须用已核实的实际报价替换后才能用于业务预算。

## 步骤六：测试
```bash
python -m unittest chapters.ch03.test_ch03 -v
```
额外覆盖空输入、负价格、输出预留超过窗口、刚好达到预算上限等情况。

## 交付与验收
提交预算充足/超限计算记录、模型选型矩阵、成本假设、压缩/降级策略、测试结果和报告。字符比例估算不是官方 tokenizer，也不能替代账单数据。
