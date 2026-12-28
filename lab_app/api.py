"""Optional FastAPI adapter. Demo-only: bind to localhost; add real auth before exposure."""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from lab_app.service import AssistantService

app = FastAPI(title="AI Application Developer Lab", version="0.2.0")
service = AssistantService(documents=[
    {"id": "course-101", "text": "AI 应用开发课程包含 Prompt、RAG、Agent、工具调用与评测。"},
    {"id": "safety-101", "text": "生产环境必须执行身份认证、授权、速率限制和敏感数据保护。"},
])

class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)

@app.get("/health")
def health():
    return {"status": "ok", "mode": "demo"}

@app.post("/api/chat")
def chat(body: ChatRequest):
    try:
        return service.chat(body.question)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
