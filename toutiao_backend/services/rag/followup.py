"""Conservative recovery of a pending ambiguous month from durable conversation history."""
import re

_MONTH = re.compile(r'(?<!\d)(1[0-2]|[1-9])月(?:份)?')
_DATE = re.compile(r'^\s*(?:(\d{4})年\s*(?:(1[0-2]|[1-9])月(?:份)?)?|(\d{4})-(0?[1-9]|1[0-2]))[。？?\s]*$')


def candidates(question, messages):
    match = _MONTH.search(question)
    if not match or re.search(r'\d{4}年', question):
        return []
    month = int(match.group(1))
    years = set()
    # Candidate years are meaningful only for the immediately preceding monthly report.
    if not messages or messages[-1].get('role') != 'assistant' or not messages[-1].get('content', '').startswith('按月发布数量：'):
        return []
    for message in messages[-1:]:
        for year, found_month in re.findall(r'(?<!\d)(\d{4})[-年](1[0-2]|0?[1-9])(?!\d)(?:月)?', message.get('content', '')):
            if int(found_month) == month:
                years.add(int(year))
    return [f'{year}年{month}月' for year in sorted(years)]


def restore(question, messages):
    """Resume only an immediately preceding persisted month-clarification exchange."""
    match = _DATE.fullmatch(question)
    short = re.fullmatch(r'\s*(\d{2})年\s*(?:(1[0-2]|[1-9])月(?:份)?)?[。？?\s]*', question)
    if (not match and not short) or len(messages) < 2:
        return question
    clarification, original = messages[-1], messages[-2]
    if (clarification.get('role') != 'assistant' or original.get('role') != 'user'
            or not clarification.get('content', '').startswith('请确认具体月份：')):
        return question
    prior = original.get('content', '')
    month_match = _MONTH.search(prior)
    if not month_match:
        return question
    if short:
        matching = [int(y) for y in re.findall(r'(?<!\d)(\d{4})年', clarification['content'])
                    if y[-2:] == short.group(1)]
        if len(set(matching)) != 1:
            return question
        year = matching[0]
        month = int(short.group(2) or month_match.group(1))
    else:
        year = int(match.group(1) or match.group(3))
        month = int(match.group(2) or match.group(4) or month_match.group(1))
    if month != int(month_match.group(1)):
        return question
    return prior[:month_match.start()] + f'{year}年{month}月' + prior[month_match.end():]
