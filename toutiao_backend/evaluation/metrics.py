"""Deterministic ranking metrics over explicitly labelled items."""
import math


def ranking_metrics(ranked, relevance, k):
    """Precision uses fixed K; unjudged documents are zero, and are counted separately.

    Relevant is grade > 0. Duplicates are removed before K is applied. Recall uses
    all positive labels, so it is labelled recall and is not corpus recall.
    """
    if type(k) is not int or k <= 0:
        raise ValueError('k must be a positive integer')
    if not isinstance(ranked, list) or not isinstance(relevance, dict):
        raise ValueError('invalid ranking or relevance')
    if any(not isinstance(x,str) or not x for x in ranked):
        raise ValueError('ranking identifiers must be nonempty strings')
    if any(not isinstance(x,str) or not x or type(v) is not int or not 0<=v<=3 for x,v in relevance.items()):
        raise ValueError('relevance must contain grades 0..3')
    selected=list(dict.fromkeys(ranked))[:k]
    positives=sum(grade>0 for grade in relevance.values())
    if positives==0:
        return {'status':'no_positive_labels','k':k,'unjudged':sum(x not in relevance for x in selected),
                'precision':None,'recall':None,'mrr':None,'ndcg':None,'hit_rate':None}
    grades=[relevance.get(x,0) for x in selected]
    hits=sum(x>0 for x in grades)
    dcg=sum((2**grade-1)/math.log2(i+2) for i,grade in enumerate(grades))
    ideal=sorted(relevance.values(),reverse=True)[:k]
    idcg=sum((2**grade-1)/math.log2(i+2) for i,grade in enumerate(ideal))
    return {'status':'ok','k':k,'unjudged':sum(x not in relevance for x in selected),
            'precision':hits/k,'recall':hits/positives,
            'mrr':next((1/(i+1) for i,g in enumerate(grades) if g>0),0.0),
            'ndcg':dcg/idcg,'hit_rate':int(hits>0)}
