"""S01 native BM25/multilingual/RRF/date smoke on synthetic data, local server only."""
import argparse
import json
from urllib.parse import urlsplit
from uuid import uuid4

from qdrant_client import QdrantClient, models


def run(url):
    if urlsplit(url).hostname not in {'127.0.0.1', 'localhost', '::1'}:
        raise ValueError('Only a disposable local Qdrant server is allowed')
    collection = 's01_smoke_' + uuid4().hex
    client = QdrantClient(url=url, timeout=20)
    report = {'collection': collection,
              'requests': [], 'results': {}}
    created = False
    def request(operation, **body):
        report['requests'].append({'operation': operation, **body})
    def query(name, **body):
        request('query_points', **{k: v.model_dump(mode='json', exclude_none=True) if hasattr(v,'model_dump') else
                [i.model_dump(mode='json',exclude_none=True) for i in v] if isinstance(v,list) and v and hasattr(v[0],'model_dump') else v
                for k,v in body.items()})
        result=client.query_points(collection, **body)
        report['results'][name]=[{'id':p.id,'score':p.score} for p in result.points]
        return result.points
    try:
        report['server'] = client.info().model_dump(mode='json')
        vectors=models.VectorParams(size=1024,distance=models.Distance.COSINE)
        request('create_collection',vectors_config=vectors.model_dump(mode='json',exclude_none=True))
        client.create_collection(collection,vectors_config=vectors); created=True
        schema=models.TextIndexParams(type=models.TextIndexType.TEXT,tokenizer=models.TokenizerType.MULTILINGUAL,scoring=True)
        request('create_payload_index',field_name='text',field_schema=schema.model_dump(mode='json',exclude_none=True))
        client.create_payload_index(collection,'text',field_schema=schema,wait=True)
        client.create_payload_index(collection,'publish_time',field_schema=models.PayloadSchemaType.DATETIME,wait=True)
        rows=[
            (1,'人工智能 人工智能 人工智能 技术','2024-01-01T00:00:00Z',[1.0,0.0]),
            (2,'人工智能 科技 创新 平台 最新 发展 大模型 产业 项目 市场 企业 服务 应用 数据 系统 经济','2024-01-02T00:00:00Z',[0.8,0.6]),
            (3,'足球比赛 体育 决赛 冠军','2023-12-31T00:00:00Z',[0.0,1.0]),
            (4,'量子计算促进科学研究','2024-01-01T00:00:00Z',[-1.0,0.0]),
        ]
        points=[models.PointStruct(id=i,vector=vec+[0.0]*1022,payload={'text':text,'publish_time':date}) for i,text,date,vec in rows]
        request('upsert',points=[p.model_dump(mode='json') for p in points])
        client.upsert(collection,points=points,wait=True)
        ranked=query('bm25',query=models.TextQuery(text='人工智能'),using='text',limit=10)
        assert [p.id for p in ranked]==[1,2] and ranked[0].score>ranked[1].score>0,'BM25 scoring/ranking failed'
        chinese=query('chinese',query=models.TextQuery(text='量子计算'),using='text',limit=10)
        assert any(p.id==4 for p in chinese),'Non-space Chinese tokenization failed'
        fused_all=query('rrf_unfiltered',prefetch=[models.Prefetch(query=models.TextQuery(text='人工智能'),using='text',limit=10),
                    models.Prefetch(query=[1.0]+[0.0]*1023,limit=10)],
                    query=models.FusionQuery(fusion=models.Fusion.RRF),limit=10)
        assert [p.id for p in fused_all[:2]]==[1,2] and fused_all[0].score>fused_all[1].score>0,'Native RRF ranking failed'
        date_filter=models.Filter(must=[models.FieldCondition(key='publish_time',range=models.DatetimeRange(gte='2024-01-02T00:00:00Z',lt='2024-01-03T00:00:00Z'))])
        filtered=query('date_filter',query=models.TextQuery(text='人工智能'),using='text',query_filter=date_filter,limit=10)
        assert [p.id for p in filtered]==[2],'Datetime filtering failed'
        # Apply the same scope to BOTH prefetch legs; RRF must not reintroduce old dates.
        fused=query('rrf_filtered',prefetch=[models.Prefetch(query=models.TextQuery(text='人工智能'),using='text',filter=date_filter,limit=10),
                    models.Prefetch(query=[1.0]+[0.0]*1023,filter=date_filter,limit=10)],
                    query=models.FusionQuery(fusion=models.Fusion.RRF),query_filter=date_filter,limit=10)
        assert [p.id for p in fused]==[2] and fused[0].score>0,'Native RRF + filtering failed'
        # Inclusive lower/exclusive upper bound at exactly Jan 1 excludes Jan 2.
        boundary=models.Filter(must=[models.FieldCondition(key='publish_time',range=models.DatetimeRange(gte='2024-01-01T00:00:00Z',lt='2024-01-02T00:00:00Z'))])
        edge=query('date_boundary',query=models.TextQuery(text='人工智能'),using='text',query_filter=boundary,limit=10)
        assert [p.id for p in edge]==[1],'Datetime boundary failed'
        report['result']='PASS'
    finally:
        try:
            if created:
                client.delete_collection(collection)
                report['collection_deleted']=not client.collection_exists(collection)
        finally:
            client.close()
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url',default='http://127.0.0.1:16333')
    print(json.dumps(run(parser.parse_args().url),ensure_ascii=False,indent=2))
