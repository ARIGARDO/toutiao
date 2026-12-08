"""Controlled-model integration with a disposable MySQL database and real agent graph."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4
from datetime import datetime
from zoneinfo import ZoneInfo
import pymysql
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from config.db_conf import async_engine
from models.users import Base, User
from services.agent.service import AgentService
from services.agent.tools import NewsStatsArgs, ToolRegistry, ToolResult
from services.conversations.store import ConversationStore
from services.memory import MemoryService
from services.rag.query_analysis import QueryUnderstanding
from services.rag.generation import AnswerDraft
from services.rag.temporal import TimeMeaning
from services.rag.search import SearchCoordinator
from services.answer import AnswerService
from services.llm import Generation
from tests.test_agent_graph import FakeIndexer, FakeSearchTool

ROOT=Path(__file__).resolve().parents[2]
NOW=datetime(2026,12,8,tzinfo=ZoneInfo('Asia/Shanghai'))

class Stats:
    name='news_stats'; description='统计'; args_model=NewsStatsArgs
    async def __call__(self,args,ctx,*,budget=None,now=None):
        data = {'months':[{'month':'2023-08','count':216}]} if args.metric == 'publish_by_month' else {'count':42}
        return ToolResult(status='ok',data={'metric':args.metric,'result':data},summary='统计')

class ControlledManager:
    def __init__(self,plans,decisions):
        self.plans=list(plans); self.decisions=list(decisions); self.prompts=[]
        self.settings=SimpleNamespace(select=lambda _:SimpleNamespace(id='test',capabilities=SimpleNamespace(
            context_window=32768,tools=True),max_output_tokens=1024))
    async def structured(self,messages,schema,model_id=None):
        self.prompts.append(messages)
        obj=(self.plans.pop(0) if schema is QueryUnderstanding else
             TimeMeaning(meaning='unclear') if schema is TimeMeaning else
             AnswerDraft(status='complete',answer='最大坝高247米 [E1]'))
        return SimpleNamespace(structured=obj,usage={'input_tokens':20,'output_tokens':10},usage_source='actual',finish_reason='stop')
    async def tool_call(self,messages,tools,model_id=None):
        return Generation('test','id','',{'input_tokens':20,'output_tokens':10,'total_tokens':30},'actual',None,tuple(self.decisions.pop(0)))

def p(**kwargs):
    data={'question':'完整任务','route':'agent','action':'new','objectives':['查询'],'pending':[],
          'clarification':'','can_execute':True}; data.update(kwargs); return QueryUnderstanding(**data)

@unittest.skipUnless(os.getenv('S04_MYSQL_TESTS')=='1','disposable MySQL database required')
class UnderstandingE2E(unittest.IsolatedAsyncioTestCase):
    async def test_clarify_refresh_resume_and_topic_switch(self):
        name='s04_semantic_'+uuid4().hex[:12]
        creds=dotenv_values(ROOT/'.env')
        conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=creds['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as cursor: cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=creds['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        try:
            async with engine.begin() as db: await db.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add_all([User(id=1,username='fixture1',password='test',phone='1'),User(id=2,username='fixture2',password='test',phone='2')])
            store=ConversationStore(sessions); cid=await store.create(1,'测试','test'); separate=await store.create(1,'独立','test')
            plans=[p(question='介绍8月新闻',pending=['年份'],clarification='请选择年份',can_execute=False),
                   p(question='介绍2023年8月新闻',action='continue'),
                   p(question='知识库有多少条新闻',route='stats',stats_metric='news_count',action='new'),
                   p(question='取消',route='stats',stats_metric='publish_by_month',action='cancel',can_execute=False),
                   p(question='按月统计一下新闻发布量',route='stats',stats_metric='publish_by_month',action='new'),
                   p(question='梳理2024年全国两会的主要议程时间线',route='rag',action='new')]
            manager=ControlledManager(plans,[[{'name':'search_news','args':{'query':'坝高'}}],[]])
            service=AgentService.__new__(AgentService); service.sessions=sessions; service.model_id='test'
            service.manager=service.answer_manager=manager; service.store=store; service.memory=MemoryService(sessions,manager)
            service.search=SimpleNamespace(retrieval=SimpleNamespace(validator=FakeIndexer()))
            service.registry=ToolRegistry(); service.registry.register(FakeSearchTool()); service.registry.register(Stats())
            service.agent_step_delay=0; service._authenticate=AsyncMock(return_value=User(id=1))
            service._category_names=AsyncMock(return_value=['科技','体育'])
            first=await service.answer('token',cid,{'question':'介绍8月新闻'},now=NOW)
            self.assertEqual(first['status'],'clarification_required')
            self.assertEqual((await MemoryService(sessions,manager).snapshot(1,cid))['pending_task']['pending'],['年份'])
            self.assertIsNone((await service.memory.snapshot(1,separate))['pending_task'])
            with self.assertRaises(LookupError): await service.memory.snapshot(2,cid)
            second=await service.answer('token',cid,{'question':'23年'},now=NOW)
            self.assertEqual(second['status'],'complete'); self.assertIn('247',second['answer'])
            self.assertIn('pending_task',manager.prompts[1][-1]['content'])
            self.assertIsNone((await service.memory.snapshot(1,cid))['pending_task'])
            third=await service.answer('token',cid,{'question':'换个话题，新闻有多少条？'},now=NOW)
            self.assertIn('42 条新闻',third['answer'])
            history=await store.history(1,cid)
            self.assertEqual([row[2] for row in history],['user','assistant']*3)
            self.assertEqual(history[2][3],'23年')
            wrong=await service.answer('token',separate,{'question':'按月统计一下新闻发布量'},now=NOW)
            self.assertNotIn('取消',wrong['answer']); self.assertIn('216 条',wrong['answer'])
            retrieval=SimpleNamespace(validator=FakeIndexer(),search=AsyncMock(return_value={'status':'no_evidence','evidence':[]}))
            coordinator=SearchCoordinator(retrieval,manager=manager)
            coordinator.coverage=AsyncMock(return_value=(datetime(2020,1,1,tzinfo=ZoneInfo('UTC')),
                                                          datetime(2025,1,1,tzinfo=ZoneInfo('UTC'))))
            service.search=coordinator
            service.answer_service=AnswerService(sessions,manager,coordinator)
            service.answer_service._authenticate=AsyncMock(return_value=User(id=1))
            timeline=await service.answer('token',separate,{'question':'梳理2024年全国两会的主要议程时间线'},now=NOW)
            self.assertEqual(timeline['status'],'no_evidence')
            self.assertEqual(timeline['retrieval']['time_kind'],'unconstrained')
            self.assertIn('2024年',retrieval.search.await_args.args[0])
            self.assertIsNone(retrieval.search.await_args.kwargs['criteria'])
        finally:
            await engine.dispose()
            with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            conn.close()
