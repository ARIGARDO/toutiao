"""Shanghai calendar windows with distinct publication and event semantics."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo
from pydantic import BaseModel, ConfigDict
from typing import Literal

SHANGHAI = ZoneInfo('Asia/Shanghai')


@dataclass(frozen=True)
class TimeConstraint:
    kind: str  # publication, event, unconstrained, none, clarify
    start: datetime | None = None  # UTC inclusive
    end: datetime | None = None  # UTC exclusive
    source: str = 'rule'


class TimeMeaning(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    meaning: Literal['publication', 'event', 'unclear']


def _midnight(now):
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def parse_time(query, *, now):
    if not isinstance(query, str) or not query.strip():
        raise ValueError('nonblank query required')
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('timezone-aware reference time required')
    local = now.astimezone(SHANGHAI)
    day = _midnight(local)
    # Unsupported comparisons and ranges must never silently become a narrower window.
    if re.search(r'月份\s*\d', query):
        return TimeConstraint('clarify')
    if re.search(r'明天|后天|前天|昨晚|今早|今晚|上午|下午|凌晨|中午|傍晚|晚上|上周|本周|下周|上星期|本星期|下星期|本月|下个月|下月|今年|前年|明年|次年|前几天|近几天|最近几天|月初|月末|以前|以后|之前|之后|以来|截至|上旬|中旬|下旬|季度|上半年|下半年|春季|夏季|秋季|冬季|(?:年|月|日|号)前|(?:年|月|日|号)后|(?:年|月|日|号)\s*(?:至|到)|(?:至|到)\s*\d|\d{1,2}(?:点|时|分)', query):
        return TimeConstraint('clarify')
    query = re.sub(r'(?<!\d)(\d{4})-(\d{1,2})(?![\d-])', r'\1年\2月', query)
    query = re.sub(r'去年\s*(\d{1,2})月', lambda m: f'{local.year - 1}年{m.group(1)}月', query)
    if re.search(r'上个月|上月', query):
        previous = day.replace(day=1) - timedelta(days=1)
        query = re.sub(r'上个月|上月', f'{previous.year}年{previous.month}月', query)
    query = re.sub(r'(\d{1,2}月)份', r'\1', query)
    if re.search(r'\d{1,2}月', query) and not re.search(r'(?<!\d)\d{4}年', query):
        return TimeConstraint('clarify')
    event = bool(re.search(r'事件|发生|事发|事故发生', query))
    publication = bool(re.search(r'发布|发表|报道|刊发|出版', query))
    if event and publication:
        return TimeConstraint('clarify')
    kind = 'event' if event else 'publication'
    start = end = None
    rolling = re.search(r'最近\s*(\d{1,3})\s*(?:个)?小时', query)
    calendar_week = '最近七个自然日' in query or '最近7个自然日' in query
    relative = [bool(rolling), calendar_week, '昨天' in query, '今天' in query]
    has_absolute = bool(re.search(r'(?<!\d)\d{4}年', query))
    if sum(relative) > 1 or (any(relative) and has_absolute):
        return TimeConstraint('clarify')
    if rolling:
        hours = int(rolling.group(1))
        if not 1 <= hours <= 720:
            return TimeConstraint('clarify')
        start, end = local - timedelta(hours=hours), local
    elif calendar_week:
        start, end = day - timedelta(days=6), day + timedelta(days=1)
    elif re.search(r'最近|近期', query) and not event and not has_absolute and not any(relative) and not re.search(r'最近\s*\d', query):
        # A vague recent-news request uses seven calendar days, disclosed to callers.
        start, end = day - timedelta(days=6), day + timedelta(days=1)
        return TimeConstraint('publication', start.astimezone(timezone.utc),
                              end.astimezone(timezone.utc), 'default_recent_seven_days')
    elif '昨天' in query:
        start, end = day - timedelta(days=1), day
    elif '今天' in query:
        start, end = day, day + timedelta(days=1)
    else:
        matches = list(re.finditer(r'(?<!\d)(\d{4})年(?:(\d{1,2})月(?:(\d{1,2})[日号])?)?', query))
        if len(matches) > 1:
            return TimeConstraint('clarify')
        if matches:
            y, m, d = matches[0].groups()
            try:
                year = int(y)
                month = int(m or 1)
                start = datetime(year, month, int(d or 1), tzinfo=SHANGHAI)
                if d:
                    end = start + timedelta(days=1)
                elif m:
                    end = start.replace(year=year + (month == 12), month=1 if month == 12 else month + 1)
                else:
                    end = start.replace(year=year + 1)
            except (ValueError, OverflowError):
                return TimeConstraint('clarify')
        elif re.search(r'\d{4}[-/]\d|前天|上周|本周|上月|今年|去年|最近|小时', query):
            return TimeConstraint('clarify')
    if start is None:
        return TimeConstraint('none')
    return TimeConstraint(kind, start.astimezone(timezone.utc), end.astimezone(timezone.utc))


async def interpret_time(query, *, now, manager=None, model_id=None):
    """For recognized but semantically ambiguous dates, ask the existing structured model.

    The model classifies semantics only; it cannot change rule-derived boundaries.
    If the date semantics are unclear, search without a publication-date filter;
    retain the original date in the query instead of asking for a date already given.
    """
    result = parse_time(query, now=now)
    if result.kind not in {'publication', 'event'}:
        return result
    if re.fullmatch(r'\s*(?:\d{4}年\d{1,2}月份?|\d{4}-\d{1,2}|去年\d{1,2}月份?|上个月|上月)[。？?\s]*', query):
        return result
    if result.source == 'default_recent_seven_days' or re.search(r'发布|发表|报道|刊发|出版|事件|发生|事发', query):
        return result
    if manager is None:
        return TimeConstraint('unconstrained', result.start, result.end, 'semantic_ambiguity')
    try:
        generation = await manager.structured([
            {'role':'system', 'content':'判断问题的日期指新闻发布时间还是正文事件发生时间，不要推断具体日期；无法确定则 unclear。'},
            {'role':'user', 'content':query}], TimeMeaning, model_id=model_id)
        meaning = TimeMeaning.model_validate(generation.structured).meaning
        return TimeConstraint('unconstrained' if meaning == 'unclear' else meaning,
                              result.start, result.end, 'llm_semantics')
    except Exception:
        return TimeConstraint('unconstrained', result.start, result.end, 'llm_failed')
