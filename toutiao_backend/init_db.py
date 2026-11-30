"""创建本地数据库表：在后端虚拟环境内执行 python init_db.py。"""
import asyncio
from config.db_conf import async_engine
from models import users, news, favorite, history

async def main():
    async with async_engine.begin() as conn:
        for base in (users.Base, news.Base, favorite.Base, history.Base):
            await conn.run_sync(base.metadata.create_all)
    await async_engine.dispose()
    print('数据库表初始化完成')

if __name__ == '__main__':
    asyncio.run(main())
