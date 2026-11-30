"""
news

author:Arigardo
2026/9/20
"""


from fastapi import APIRouter,Query,Depends,HTTPException
from sqlalchemy.ext.asyncio import AsyncSession


from crud import news, news_cache
from config.db_conf import get_db

# 创建 APIRouter 实例
router = APIRouter(prefix="/api/news", tags=["news"])

# 接口实现流程
# 1. 模块化路由 API接口规范文档
# 2. 定义模型类 数据库表（数据库设计文档）
# 3. 在crud文件里创建文件，封装操作数据库的方法
# 4. 在路由处理函数里面调用 crud 封装好的方法，响应结果


@router.get("/categories")
async def get_categories(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    # 先获取数据库里面新闻分类数据,定义模型类，封装查询数据的方法
    categories = await news_cache.get_categories(db,skip=skip, limit=limit)

    return {
        "code": 200,
        "message": "获取新闻分类成功",
        "data": categories
    }

@router.get("/list")
async def get_news_list(
        category_iD: int = Query(..., alias="categoryId"),
        page: int = 1,
        page_size: int = Query(10, le=100, alias="pageSize"),
        db: AsyncSession = Depends(get_db),
):
    offset = (page - 1) * page_size
    news_list = await news_cache.get_news_list(db,category_iD,offset,page_size)
    total_count = await news.get_news_count(db,category_iD)
    has_more = (offset + len(news_list)) < total_count
    return {
        "code": 200,
        "message": "success",
        "data": {
            "list": news_list,
            "total": total_count,
            "hasMore": has_more,
        }
    }

@router.get("/detail")
async def get_news_detail(news_id: int = Query(..., alias="id"),db: AsyncSession = Depends(get_db)):
    news_detail = await news.get_news_detail(db,news_id)
    if not news_detail:
        raise HTTPException(status_code=404,detail="新闻不存在")

    views_result = await news.increase_news_views(db,news_detail.id)
    if not views_result:
        raise HTTPException(status_code=404,detail="新闻不存在")

    related_news = await news.get_related_news(db,news_detail.id,news_detail.category_id)
    return {
        "code": 200,
        "message": "success",
        "data": {
            "id": news_detail.id,
            "title":news_detail.title,
            "content":news_detail.content,
            "image":news_detail.image,
            "author":news_detail.author,
            "views":news_detail.views,
            "publish_time":news_detail.publish_time,
            "relatedNews":related_news
        }
    }



