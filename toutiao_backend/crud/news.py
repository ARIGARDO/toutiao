"""
news.py

author:Arigardo
2026/9/20
"""

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update

from models.news import Category, News


async def get_categories(db: AsyncSession, skip: int = 0, limit: int = 100):
    stmt = select(Category).offset(skip).limit(limit)
    result = await db.execute(stmt)
    return result.scalars().all()

async def get_news_list(
        db: AsyncSession,
        category_id: int,
        skip: int = 0,
        limit: int = 10,
):
    stmt = select(News).where(News.category_id==category_id).offset(skip).limit(limit)
    result = await db.execute(stmt)
    return result.scalars().all()

async def get_news_count(db: AsyncSession, category_id: int):
    stmt = select(func.count(News.id)).where(News.category_id==category_id)
    result = await db.execute(stmt)
    return result.scalar_one()  # 只能有一个结果，否则报错

async def get_news_detail(db: AsyncSession, news_id: int):
    stmt = select(News).where(News.id==news_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()

async def increase_news_views(db: AsyncSession, news_id: int):
    stmt = update(News).where(News.id==news_id).values(views=News.views+1)
    result = await db.execute(stmt)
    await db.commit()
    # 判断数据库是否命中数据
    return result.rowcount > 0

async def get_related_news(db: AsyncSession, news_id: int, category_id: int, limit: int = 5):
    # 浏览量和发布时间排序
    stmt = select(News).where(
        News.category_id==category_id,
        News.id!=news_id
    ).order_by(
        News.views.desc(),  # 默认是升序，desc表示降序
        News.publish_time.desc()
    ).limit(limit)
    result = await db.execute(stmt)
    related_news = result.scalars().all()
    return [{
        "id": news_detail.id,
        "title": news_detail.title,
        "content": news_detail.content,
        "image": news_detail.image,
        "author": news_detail.author,
        "views": news_detail.views
    } for news_detail in related_news]


async def scan_news(db: AsyncSession, after_id: int = 0, limit: int = 100):
    """Stable, side-effect-free keyset pagination across categories."""
    if type(after_id) is not int or after_id < 0:
        raise ValueError("after_id must be a nonnegative integer")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    result = await db.execute(
        select(News).where(News.id > after_id).order_by(News.id).limit(limit)
    )
    return result.scalars().all()


async def get_news_epoch_rows(db: AsyncSession, news_ids):
    """Read TIMESTAMP instants independently of the connection's display time zone."""
    if not isinstance(news_ids, (list, tuple)) or len(news_ids) > 1000:
        raise ValueError("news_ids must contain at most 1000 ids")
    if any(type(value) is not int or value <= 0 for value in news_ids):
        raise ValueError("Invalid news id")
    result = await db.execute(
        select(News, func.unix_timestamp(News.publish_time)).where(News.id.in_(news_ids))
    )
    return result.all()


async def get_category_catalog(db: AsyncSession, *, category_id=None, category_name=None, page=1, page_size=50):
    """Read one category in a deterministic order without changing view counts."""
    if category_id is not None and (type(category_id) is not int or category_id <= 0):
        raise ValueError('invalid category')
    if category_name is not None and (not isinstance(category_name, str) or not category_name.strip() or len(category_name) > 50):
        raise ValueError('invalid category name')
    if type(page) is not int or not 1 <= page <= 1000 or type(page_size) is not int or not 1 <= page_size <= 50:
        raise ValueError('invalid pagination')
    if category_id is None and category_name is None:
        raise ValueError('category is required')
    query = select(Category)
    if category_id is not None: query = query.where(Category.id == category_id)
    if category_name is not None: query = query.where(Category.name == category_name.strip())
    category = (await db.execute(query)).scalar_one_or_none()
    if category is None:
        return None
    total = await db.scalar(select(func.count(News.id)).where(News.category_id == category.id))
    rows = (await db.execute(select(News.id).where(News.category_id == category.id)
        .order_by(News.publish_time.desc(), News.id.desc()).offset((page-1)*page_size).limit(page_size))).scalars().all()
    return {'category_id':category.id, 'name':category.name, 'total':int(total or 0), 'ids':list(rows)}


async def get_category_id_by_name(db: AsyncSession, name: str):
    if not isinstance(name, str) or not name.strip() or len(name) > 50:
        raise ValueError('invalid category name')
    return await db.scalar(select(Category.id).where(Category.name == name.strip()))
