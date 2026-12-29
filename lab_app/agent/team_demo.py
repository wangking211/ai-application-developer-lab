"""A deterministic research-and-report multi-agent capstone scenario."""
from lab_app.agent.team import AgentDefinition,AgentTeam,TeamTask

def researcher(task,context):
    question=context["user_input"]
    return {"findings":[f"围绕‘{question}’形成三个研究维度：用户需求、行业机会、实施风险。"],"sources":["课程模拟资料库：企业 AI 应用案例（教学样例）"]}

def analyst(task,context):
    research=task["dependencies"]["research"]
    return {"opportunities":["知识服务产品化","行业工作流智能化","AI 实训与人才培养"],"evidence":research["findings"]}

def reviewer(task,context):
    analysis=task["dependencies"]["analysis"]
    return {"review":"通过教学规则检查；实际业务结论仍需外部证据核验。","checks":["观点包含依据","区分事实与假设","列出实施风险"],"opportunity_count":len(analysis["opportunities"])}

def writer(task,context):
    research=task["dependencies"]["research"]; analysis=task["dependencies"]["analysis"]; review=task["dependencies"]["review"]
    return {"title":"企业 AI 机会研究简报","summary":"基于模拟资料生成的教学报告，不代表真实市场调研结论。",
        "sections":[{"heading":"研究发现","content":research["findings"]},
                    {"heading":"机会方向","content":analysis["opportunities"]},
                    {"heading":"质量检查","content":review["checks"]}]}

def build_demo_team():
    team=AgentTeam()
    team.register(AgentDefinition("researcher","研究员",("research","knowledge"),researcher))
    team.register(AgentDefinition("analyst","分析师",("analysis",),analyst))
    team.register(AgentDefinition("reviewer","审核员",("review",),reviewer))
    team.register(AgentDefinition("writer","报告撰写员",("writing",),writer))
    return team

def run_demo(question: str="教育机构如何应用 AI？"):
    tasks=[TeamTask("research","researcher","收集研究线索"),
           TeamTask("analysis","analyst","分析商业机会",("research",)),
           TeamTask("review","reviewer","检查分析质量",("analysis",)),
           TeamTask("report","writer","撰写研究简报",("research","analysis","review"))]
    return build_demo_team().run(tasks,tenant_id="demo-tenant",user_input=question)
