"""S06 核心只读工具：新闻检索、新闻详情、新闻统计。

- 检索复用 S03 SearchCoordinator，只返回证据与元数据，不在工具内生成回答。
- 详情复用 NewsSource 原始文档读取，不增加浏览量。
- 统计只接受白名单指标与参数化 ORM 聚合，禁止任意 SQL。
- 所有工具接收后端注入的认证/范围上下文，不接受模型指定用户。
"""
import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select

from models.news import Category, News

MAX_SUMMARY = 1200
MAX_DETAIL = 4000
MAX_EVIDENCE = 5


class ToolArgumentError(ValueError):
    def __init__(self, code='invalid_arguments'):
        self.code = code
        super().__init__(code)


class SearchNewsArgs(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=5)


class NewsDetailArgs(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    news_id: int = Field(gt=0)


class NewsStatsArgs(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    metric: Literal['news_count', 'category_count', 'views_total', 'publish_by_month']
    category_id: int | None = Field(default=None, gt=0)
    date_from: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    date_to: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')


@dataclass(frozen=True)
class ToolContext:
    user_id: int
    news_id: int | None = None
    category_id: int | None = None
    mode: str = 'auto'
    publication_scope: object | None = None


@dataclass
class ToolResult:
    status: str
    data: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    summary: str = ''
    error_code: str | None = None


def format_stats_result(metric, data, criteria=None, queried_at=None):
    """Turn structured stats into deterministic user-facing Chinese text."""
    # Never expose raw dicts, None, or internal field names.
    if metric == 'news_count':
        value = int((data or {}).get('count') or 0)
        body = f'知识库共有 {value} 条新闻。'
    elif metric == 'views_total':
        value = int((data or {}).get('views_total') or 0)
        body = f'知识库新闻总浏览量为 {value} 次。'
    elif metric == 'category_count':
        items = (data or {}).get('categories') or []
        parts = [f"{item.get('name') or '未分类'} {int(item.get('count') or 0)} 条" for item in items]
        body = '各分类新闻数量：' + '、'.join(parts) + '。' if parts else '当前没有分类统计数据。'
    elif metric == 'publish_by_month':
        items = (data or {}).get('months') or []
        parts = [f"{item.get('month')} {int(item.get('count') or 0)} 条" for item in items]
        body = '按月发布数量：' + '、'.join(parts) + '。' if parts else '当前没有按月统计数据。'
    else:
        body = '统计结果已生成。'
    scope = criteria or {}
    period = ''
    if scope.get('date_from') or scope.get('date_to'):
        period = f"统计日期：{scope.get('date_from') or '不限'}至{scope.get('date_to') or '不限'}（含首尾日期）。"
    return body + period + '统计范围为知识库收录内容，不代表外部真实总量。'


def _clip(value, limit=MAX_SUMMARY):
    text = value if isinstance(value, str) else str(value)
    return text[:limit]


def _scope(ctx, *, news_id=None, category_id=None):
    """Explicit user scope wins; a model-provided id may not expand or switch it."""
    if ctx.news_id is not None:
        if news_id is not None and news_id != ctx.news_id:
            raise ToolArgumentError('scope_violation')
        return ctx.news_id, None
    if ctx.category_id is not None:
        if category_id is not None and category_id != ctx.category_id:
            raise ToolArgumentError('scope_violation')
        return None, ctx.category_id
    return news_id, category_id


class SearchNewsTool:
    name = 'search_news'
    description = '查找新闻内容、同类型/类似报道或内容汇总时使用。返回原文证据块（新闻ID、标题、发布时间、证据ID、原文片段）；query 应包含上一轮主题与检索目标。'
    args_model = SearchNewsArgs

    def __init__(self, coordinator):
        self.coordinator = coordinator

    async def __call__(self, args: SearchNewsArgs, ctx: ToolContext, *, budget=None, now=None):
        news_id, category_id = _scope(ctx)
        kwargs = {'publication_scope':ctx.publication_scope} if ctx.publication_scope is not None else {}
        result = await self.coordinator.search(
            args.query, now=now or datetime.now(timezone.utc), mode='hybrid_rerank',
            top_k=args.top_k, news_id=news_id, category_id=category_id, rewrite=False, **kwargs)
        status = result.get('status')
        if status == 'ok':
            evidence = []
            for item in (result.get('evidence') or [])[:MAX_EVIDENCE]:
                payload = item.get('payload') or {}
                evidence.append({
                    'id': str(item['id']),
                    'news_id': payload.get('news_id'),
                    'title': payload.get('title'),
                    'publish_time': payload.get('publish_time'),
                    'text': payload.get('text', '')[:600],
                    'clean_start': payload.get('clean_start'),
                    'clean_end': payload.get('clean_end'),
                    'source_revision': payload.get('source_revision'),
                    'index_version': payload.get('index_version'),
                    'source_spans': payload.get('source_spans'),
                })
            summary = '检索到 %d 条证据：%s' % (
                len(evidence), '；'.join('#%s %s' % (e['news_id'], _clip(e['title'], 40)) for e in evidence))
            return ToolResult(status='ok' if evidence else 'no_evidence', evidence=evidence,
                              summary=_clip(summary),
                              data={'count': len(evidence), 'index_version': result.get('index_version'),
                                    'strategy': result.get('strategy')})
        if status == 'out_of_coverage':
            return ToolResult(status='out_of_coverage', error_code='out_of_coverage',
                              summary='指定时间不在新闻索引覆盖范围内',
                              data={'coverage':result.get('coverage'), 'time_source':result.get('time_source')})
        if status == 'no_evidence':
            return ToolResult(status='no_evidence', summary='未检索到相关证据',
                              data={'count': 0, 'index_version': result.get('index_version')})
        code = result.get('reason') or 'search_unavailable'
        return ToolResult(status='error', error_code=code, summary='检索服务不可用')


class NewsDetailTool:
    name = 'news_detail'
    description = '读取指定新闻的完整原文与来源修订，不增加浏览量。news_id 必须是真实新闻 ID。'
    args_model = NewsDetailArgs

    def __init__(self, source, indexer=None):
        self.source = source
        self.indexer = indexer

    async def __call__(self, args: NewsDetailArgs, ctx: ToolContext, *, budget=None, now=None):
        if ctx.news_id is not None and args.news_id != ctx.news_id:
            raise ToolArgumentError('scope_violation')
        if ctx.category_id is not None:
            doc = await self.source.read(args.news_id)
            if doc is not None and doc.category_id != ctx.category_id:
                raise ToolArgumentError('scope_violation')
        doc = await self.source.read(args.news_id)
        if doc is None:
            return ToolResult(status='not_found', error_code='not_found', summary='新闻不存在')
        publication_scope = getattr(ctx, 'publication_scope', None)
        if publication_scope is not None:
            moment = doc.publish_time
            if moment is None or not publication_scope.start <= moment < publication_scope.end:
                raise ToolArgumentError('scope_violation')
        text = doc.clean.text[:MAX_DETAIL]
        evidence = []
        if self.indexer is not None:
            try:
                from qdrant_client import models as qdrant_models
                store = self.indexer.store
                points, _ = await asyncio.to_thread(
                    store.client.scroll, store.collection,
                    scroll_filter=qdrant_models.Filter(must=[
                        qdrant_models.FieldCondition(key='news_id', match=qdrant_models.MatchValue(value=doc.news_id)),
                        qdrant_models.FieldCondition(key='source_revision', match=qdrant_models.MatchValue(value=doc.revision)),
                    ]), limit=20, with_payload=True, with_vectors=False)
                valid = await self.indexer.valid_points(points)
                evidence = [{'id': str(point.id)} for point in valid][:MAX_EVIDENCE]
            except Exception:
                evidence = []
        return ToolResult(status='ok', data={'news_id': doc.news_id, 'title': doc.title,
                                             'publish_time': doc.publish_time.isoformat() if doc.publish_time else None,
                                             'revision': doc.revision, 'text': text,
                                             'truncated': len(doc.clean.text) > MAX_DETAIL},
                          evidence=evidence,
                          summary=_clip('新闻 #%d《%s》：%s' % (doc.news_id, doc.title, text[:200])))


class NewsStatsTool:
    name = 'news_stats'
    description = ('仅在用户明确要求数量、分类分布、浏览量或按时间统计时使用；'
                   '新闻内容/同类新闻汇总不要使用本工具。metric 仅允许 news_count（新闻条数）、'
                   'category_count（分类分布）、views_total（浏览量合计）、publish_by_month（按月发布量）。')
    args_model = NewsStatsArgs

    def __init__(self, sessions):
        self.sessions = sessions

    def _filters(self, args, ctx):
        clauses = []
        _, category_id = _scope(ctx, category_id=args.category_id)
        if category_id is not None:
            clauses.append(News.category_id == category_id)
        if args.date_from is not None:
            clauses.append(News.publish_time >= datetime.combine(date.fromisoformat(args.date_from), datetime.min.time()))
        if args.date_to is not None:
            clauses.append(News.publish_time < datetime.combine(date.fromisoformat(args.date_to), datetime.max.time()))
        _scope(ctx)
        return clauses

    async def __call__(self, args: NewsStatsArgs, ctx: ToolContext, *, budget=None, now=None):
        if ctx.news_id is not None:
            raise ToolArgumentError('scope_violation')
        try:
            parsed_from = date.fromisoformat(args.date_from) if args.date_from else None
            parsed_to = date.fromisoformat(args.date_to) if args.date_to else None
        except ValueError:
            raise ToolArgumentError('invalid_time_range') from None
        if parsed_from and parsed_to and parsed_from > parsed_to:
            raise ToolArgumentError('invalid_time_range')
        clauses = self._filters(args, ctx)
        queried_at = (now or datetime.now(timezone.utc)).isoformat()
        _, scoped_category = _scope(ctx, category_id=args.category_id)
        criteria = {'metric': args.metric, 'category_id': scoped_category,
                    'date_from': args.date_from, 'date_to': args.date_to,
                    'scope': 'knowledge_base_only'}
        async with self.sessions() as session:
            if args.metric == 'news_count':
                value = await session.scalar(select(func.count(News.id)).where(*clauses))
                data = {'count': int(value or 0)}
            elif args.metric == 'views_total':
                value = await session.scalar(select(func.coalesce(func.sum(News.views), 0)).where(*clauses))
                data = {'views_total': int(value or 0)}
            elif args.metric == 'category_count':
                rows = (await session.execute(
                    select(News.category_id, func.count(News.id)).where(*clauses)
                    .group_by(News.category_id).order_by(News.category_id).limit(20))).all()
                names = {row.id: row.name for row in (await session.execute(select(Category))).scalars().all()}
                data = {'categories': [{'category_id': cid, 'name': names.get(cid), 'count': int(count)}
                                       for cid, count in rows]}
            else:
                month = func.date_format(News.publish_time, '%Y-%m')
                rows = (await session.execute(
                    select(month.label('month'), func.count(News.id)).where(*clauses)
                    .group_by(month).order_by(month).limit(60))).all()
                data = {'months': [{'month': m, 'count': int(c)} for m, c in rows]}
        return ToolResult(status='ok', data={'metric': args.metric, 'result': data,
                                             'criteria': criteria, 'queried_at': queried_at,
                                             'note': '仅为知识库收录量，不代表外部真实总量'},
                          summary=_clip(format_stats_result(args.metric, data, criteria, queried_at)))


class ToolRegistry:
    """名称→工具映射；统一参数校验、范围检查与结果长度限制。"""

    def __init__(self):
        self._tools = {}
        self._schema_names = {}

    def register(self, tool):
        if not isinstance(tool.name, str) or not tool.name:
            raise ValueError('tool name required')
        if tool.name in self._tools:
            raise ValueError('duplicate tool')
        self._tools[tool.name] = tool
        self._schema_names[getattr(tool.args_model, '__name__', tool.name)] = tool.name

    def resolve_name(self, name):
        """Map the model-visible structured schema name back to the tool name."""
        if not isinstance(name, str):
            return ''
        return self._schema_names.get(name, name)

    def names(self):
        return tuple(self._tools)

    def specs(self):
        return [tool.args_model for tool in self._tools.values()]

    def describe(self):
        return [{'name': tool.name, 'description': tool.description} for tool in self._tools.values()]

    async def execute(self, name, raw_args, ctx, *, budget=None, now=None):
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(status='rejected', error_code='unknown_tool', summary='未知工具')
        if not isinstance(ctx, ToolContext) or type(ctx.user_id) is not int or ctx.user_id <= 0:
            return ToolResult(status='rejected', error_code='unauthenticated', summary='缺少认证上下文')
        try:
            args = tool.args_model.model_validate(raw_args)
        except ValidationError:
            return ToolResult(status='rejected', error_code='invalid_arguments', summary='工具参数非法')
        try:
            result = await tool(args, ctx, budget=budget, now=now)
        except ToolArgumentError as error:
            return ToolResult(status='rejected', error_code=error.code, summary='范围或参数被拒绝')
        except Exception:
            return ToolResult(status='error', error_code='data_unavailable', summary='工具执行失败')
        if not isinstance(result, ToolResult):
            return ToolResult(status='error', error_code='invalid_tool_result', summary='工具返回非法')
        if len(result.summary or '') > MAX_SUMMARY:
            result.summary = _clip(result.summary)
        return result


def build_default_registry(*, coordinator, source, sessions, indexer=None):
    registry = ToolRegistry()
    registry.register(SearchNewsTool(coordinator))
    registry.register(NewsDetailTool(source, indexer=indexer))
    registry.register(NewsStatsTool(sessions))
    return registry
