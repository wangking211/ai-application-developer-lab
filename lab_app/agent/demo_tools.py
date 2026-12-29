"""Safe deterministic tools for LAB-004B exercises."""
def lookup_course(course_id: str) -> dict:
    catalog={"AI101":"AI 应用开发工程师基础","RAG201":"企业知识库与 RAG 实战"}
    if course_id not in catalog: raise ValueError("course not found")
    return {"course_id":course_id,"title":catalog[course_id]}

def draft_course_announcement(course_id: str, message: str) -> dict:
    if not course_id.strip() or not message.strip(): raise ValueError("course_id and message are required")
    return {"status":"draft_created","course_id":course_id,"message":message,"external_publish":False}
