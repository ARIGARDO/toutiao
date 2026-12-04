"""Explicitly injected RAGAS-compatible evaluator; never configures a provider."""
import inspect


async def evaluate_with_ragas(rows, *, evaluator, ragas_version, judge_model, authorized=False):
    """The caller provides a prepared evaluator and controls credentials and billing.

    This adapter has not validated compatibility against any installed RAGAS version.
    Authorization is a caller guard, not proof that C65 or human review happened.
    """
    if authorized is not True:
        raise PermissionError('evaluation requires prior authorization')
    if not isinstance(rows,list) or not rows: raise ValueError('nonempty rows required')
    if not callable(evaluator) or not all(isinstance(x,str) and x.strip() for x in (ragas_version,judge_model)):
        raise ValueError('evaluator and versioned judge required')
    result=evaluator(rows)
    if inspect.isawaitable(result): result=await result
    return {'ragas_version':ragas_version,'judge_model':judge_model,'result':result,
            'semantic_truth_verified':False}
