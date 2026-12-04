from fastapi import FastAPI
from routers.ai_v1 import router as ai_v1_router
from routers import news, users, favorite, history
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

# S05 authenticated model and conversation endpoints.
app.include_router(ai_v1_router)
