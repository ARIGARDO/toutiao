from fastapi import FastAPI
from fastapi.responses import JSONResponse
from routers.ai_v1 import router as ai_v1_router
from routers.health import router as health_router
from routers import ai_chat, news, users, favorite, history
from fastapi.middleware.cors import CORSMiddleware

from utils.exception_handlers import register_exception_handlers

app = FastAPI()

# 注册全局异常处理器
register_exception_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 允许的源，开发阶段允许所有源
    allow_credentials=True,  # 允许携带cookie
    allow_methods=["*"],    # 允许的请求方法
    allow_headers=["*"],  # 允许的请求头
)


@app.middleware('http')
async def retire_legacy_ai(request, call_next):
    """Do not expose the pre-S05 AI proxy even if an old router is mounted."""
    path = request.scope.get('path', '')
    if path == '/api/ai' or path.startswith('/api/ai/'):
        return JSONResponse(status_code=410, content={'detail': '旧 AI 接口已停用'})
    return await call_next(request)

@app.get("/")
async def root():
    return {"message": "Hello World"}


@app.get("/hello/{name}")
async def say_hello(name: str):
    return {"message": f"Hello {name}"}

# 挂载路由
app.include_router(news.router)
app.include_router(users.router)
app.include_router(favorite.router)
app.include_router(history.router)
# S05: legacy unauthenticated proxy remains in the worktree but is not exposed.
# app.include_router(ai_chat.router)

# S05 authenticated model and conversation endpoints.
app.include_router(ai_v1_router)
app.include_router(health_router)
