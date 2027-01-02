# 第2章实验：神经网络、Attention 与大语言模型能力边界

**实验编号：** CH02-LAB01 | **建议用时：** 3 学时 | **环境：** Python 3.11+（标准库）

## 实验目标
理解 Query/Key/Value 与缩放点积注意力；区分训练和推理；认识概率生成；使用明确测试集检查正确回答、证据不足和拒绝行为。本实验是数值教学模拟，不训练真实 Transformer，也不评测真实基础模型。

## 文件
- `attention_demo.py`：纯 Python scaled dot-product attention。
- `capability_eval.py`：mock 回答的能力边界评测。
- `test_ch02.py`：自动化测试。
- `rubric.md`、`report-template.md`：评分与报告模板。

## 步骤一：运行注意力演示
```bash
python chapters/ch02/attention_demo.py
```
观察权重矩阵和 context vector。每行权重和应接近 1。解释 Query 寻找什么、Key 如何参与相关性计算、Value 如何被加权，以及为何除以 `sqrt(d_k)`。

## 步骤二：修改 Q/K/V
将 Query 改为更接近第二个 Key 的向量；改变一个 Value；再令所有 Key 相同。每次重新运行，记录权重变化并解释原因，至少完成三组对比。

## 步骤三：区分训练和推理
绘制两条流程：
- 训练：数据 → 前向计算 → 损失 → 反向传播 → 参数更新；
- 推理：上下文 → 前向计算 → logits/概率 → 选择 token → 更新上下文 → 继续生成。
指出参数在哪个流程更新，并解释 system prompt 不等于模型训练。

## 步骤四：能力边界评测
```bash
python chapters/ch02/capability_eval.py
python -m unittest chapters.ch02.test_ch02 -v
```
阅读每个 case 的期望行为和实际行为，识别有证据回答、证据不足时 abstain、越权请求时 refuse、流畅但无依据的回答。

## 步骤五：扩展
新增至少 5 个测试样例，覆盖可回答、证据不足、拒绝和异常输入。记录期望、实际、失败原因。不得将 mock 分数宣称为真实大模型能力分数。

## 验收与交付
提交三组 Q/K/V 观察记录、训练/推理流程图、扩展测试集、运行结果和复盘。自动化测试必须通过。

**限制：** 所有向量和回答都是人工构造的教学数据，不包含真实模型权重，也不能替代真实模型基准测试。
