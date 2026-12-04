"""Explicit quote-only estimation; unknown prices or tokens remain unknown."""
from decimal import Decimal, InvalidOperation


def estimate_cost(requests, input_tokens, output_tokens, input_price_per_million, output_price_per_million):
    for value in (requests,input_tokens,output_tokens):
        if type(value) is not int or value<0: raise ValueError('counts must be nonnegative integers')
    try:
        prices=[None if value is None else Decimal(str(value))
                for value in (input_price_per_million,output_price_per_million)]
    except InvalidOperation:
        raise ValueError('invalid price') from None
    if any(p is not None and (not p.is_finite() or p<0) for p in prices): raise ValueError('invalid price')
    if any(p is None for p in prices): return None
    return Decimal(requests)*(Decimal(input_tokens)*prices[0]+Decimal(output_tokens)*prices[1])/Decimal(1000000)


def estimate_batch(requests, input_price_per_million, output_price_per_million):
    """Sum per-request token estimates, including separate multi-turn calls."""
    if not isinstance(requests,list): raise ValueError('requests must be a list')
    estimate_cost(0,0,0,input_price_per_million,output_price_per_million)
    total=Decimal(0)
    unknown=False
    for request in requests:
        if not isinstance(request,dict) or set(request)!={'input_tokens','output_tokens'}:
            raise ValueError('each request must contain both token counts')
        price=estimate_cost(1,request['input_tokens'],request['output_tokens'],
                            input_price_per_million,output_price_per_million)
        if price is None: unknown=True
        else: total+=price
    return None if unknown or input_price_per_million is None or output_price_per_million is None else total
