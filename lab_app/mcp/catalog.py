"""Deterministic, read-only demo tools exposed through MCP."""
COURSES={
 "AI101":{"title":"AI 应用开发工程师基础","level":"入门","topics":["Python","Prompt","RAG","Agent"]},
 "RAG201":{"title":"企业知识库与 RAG 实战","level":"进阶","topics":["文档解析","Embedding","混合检索","评测"]},
}

def search_courses(keyword: str = "") -> list[dict]:
    keyword=keyword.strip().lower()
    return [{"course_id":key,**value} for key,value in COURSES.items()
            if not keyword or keyword in key.lower() or keyword in value["title"].lower()
            or any(keyword in topic.lower() for topic in value["topics"])]

def get_course(course_id: str) -> dict:
    course=COURSES.get(course_id)
    if course is None: raise ValueError("course not found")
    return {"course_id":course_id,**course}

def request_enrollment(course_id: str, learner_ref: str) -> dict:
    """Return a review request only; does not enroll, charge, or mutate external systems."""
    if course_id not in COURSES: raise ValueError("course not found")
    if not learner_ref.strip(): raise ValueError("learner_ref is required")
    return {"status":"approval_required","course_id":course_id,
            "learner_ref":learner_ref,"message":"请由有权限的工作人员审核；本工具不会直接创建报名或收费。"}
