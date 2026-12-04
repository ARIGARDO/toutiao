"""
db_conf
数据库引擎、会话工厂与依赖项

数据库凭据统一从环境变量读取（项目根目录 .env 文件），
严禁在代码中硬编码账号密码。请复制 .env.example 为 .env 后填写真实值。

author:Arigardo
2026/9/20
"""
import os
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession, create_async_engine

# 加载项目根目录下的 .env（如文件不存在则回退到系统环境变量）
load_dotenv()


def _get_bool(key: str, default: bool = False) -> bool:
    """将环境变量中的布尔值字符串转换为 bool"""
    return os.getenv(key, str(default)).strip().lower() in ("true", "1", "yes", "on")


# ---------- 数据库连接参数 ----------
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "3306")
DB_USER = os.getenv("DB_USER", "root")
# 密码可能包含 @ / : / / 等特殊字符，需转义后再拼进 URL
DB_PASSWORD = quote_plus(os.getenv("DB_PASSWORD", ""))
DB_NAME = os.getenv("DB_NAME", "news_app")
DB_CHARSET = os.getenv("DB_CHARSET", "utf8mb4")

# ---------- 应用运行参数 ----------
# 开发模式：输出 SQL 日志；生产环境请在 .env 中设为 False
DEBUG = _get_bool("APP_DEBUG", True)

# 数据库 URL（异步驱动：aiomysql）
ASYNC_DATABASE_URL = (
    f"mysql+aiomysql://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}?charset={DB_CHARSET}"
)

# 创建异步引擎
async_engine = create_async_engine(
    ASYNC_DATABASE_URL,
    echo=DEBUG,          # 开发模式下输出 SQL 日志
    hide_parameters=True, # 会话消息、令牌等参数不得写入 SQL 日志
    pool_size=10,        # 连接池中保持的持久连接数
    max_overflow=20,     # 连接池允许创建的额外连接数
)

# 创建异步会话工厂
AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False
)


# 依赖项，用于获取数据库会话，注入
async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
