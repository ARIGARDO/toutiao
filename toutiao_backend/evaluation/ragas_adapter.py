"""Explicitly injected RAGAS-compatible evaluator; never configures a provider."""
import inspect
import importlib.util


def ragas_dependency_status():
    """Check availability without importing RAGAS or creating an evaluator."""
    return 'available_unverified' if importlib.util.find_spec('ragas') else 'not_installed'


def prepare_ragas_samples(rows, *, dataset_factory=None):
    """Map reviewed results to RAGAS field names, preserving skipped row IDs.

    This is an offline transformation. An optional injected factory can test the
    integration shape; its caller must ensure the factory performs no I/O.
    """
    if not isinstance(rows,list) or not rows:
        raise ValueError('nonempty rows required')
    samples=[]; sample_ids=[]; skipped=[]; seen=set()
    for row in rows:
        if not isinstance(row,dict): raise ValueError('invalid row')
        identifier=row.get('id')
        if not isinstance(identifier,str) or not identifier.strip() or identifier in seen:
            raise ValueError('unique nonempty id required')
        seen.add(identifier)
        status=row.get('status')
        if status not in {'ok','error','timeout','missing'}: raise ValueError('invalid status')
        if status!='ok':
            skipped.append({'id':identifier,'reason':status}); continue
        if type(row.get('answerable')) is not bool: raise ValueError('answerable must be boolean')
        if not row['answerable']:
            skipped.append({'id':identifier,'reason':'unanswerable'}); continue
        question=row.get('question'); response=row.get('response'); reference=row.get('reference_answer')
        contexts=row.get('retrieved_contexts')
        if (not all(isinstance(value,str) and value.strip() for value in (question,response,reference))
                or not isinstance(contexts,list) or not contexts
                or any(not isinstance(value,str) or not value.strip() for value in contexts)):
            raise ValueError('answerable rows require question, answer, reference and contexts')
        samples.append({'user_input':question,'retrieved_contexts':contexts[:],
                        'response':response,'reference':reference})
        sample_ids.append(identifier)
    if dataset_factory is not None and not callable(dataset_factory):
        raise ValueError('dataset factory must be callable')
    dataset=dataset_factory(samples) if dataset_factory is not None else None
    return {'samples':samples,'sample_ids':sample_ids,
            'skipped':skipped,'dataset':dataset}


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
