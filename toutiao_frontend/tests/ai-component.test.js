import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse, compileScript } from '@vue/compiler-sfc';
import { ref, computed, watch, nextTick, reactive } from 'vue';

function deferred() {
  let resolve, reject;
  const promise = new Promise((a,b) => { resolve=a; reject=b; });
  return { promise, resolve, reject };
}
function component(aiRequest, streamChat = async () => {}) {
  const source=readFileSync(new URL('../src/views/AIChat.vue', import.meta.url),'utf8');
  const {descriptor}=parse(source);
  let code=compileScript(descriptor,{id:'test'}).content;
  code=code.replace(/^import .*;\s*$/gm,'').replace('export default {','return {');
  const hooks={};
  const user=reactive({token:'token-1'});
  const deps={ref,computed,watch,nextTick, onMounted:fn=>hooks.mount=fn,
    onBeforeUnmount:fn=>hooks.unmount=fn,onActivated:fn=>hooks.activate=fn,onDeactivated:fn=>hooks.deactivate=fn,
    useRoute:()=>({query:{}}),useRouter:()=>({push:()=>{}}),showToast:()=>{},
    showConfirmDialog:async()=>{},TabBar:{},useUserStore:()=>user,aiRequest,streamChat};
  const names=Object.keys(deps);
  const definition=Function(...names,code)(...names.map(name=>deps[name]));
  return {state:definition.setup({}, {expose:()=>{}}),hooks,user};
}

test('late history from old selection cannot replace current session', async () => {
  const a=deferred(), b=deferred();
  const {state}=component(path => path.endsWith('/a') ? a.promise : b.promise);
  state.conversationId.value='a'; const first=state.loadHistory();
  state.conversationId.value='b'; const second=state.loadHistory();
  b.resolve({messages:[{content:'B'}]}); await second;
  a.resolve({messages:[{content:'A'}]}); await first;
  assert.equal(state.messages.value[0].content,'B');
});

test('leaving during delayed creation prevents generation', async () => {
  const models=deferred(); let streams=0;
  const {state,hooks}=component(path => path==='/models' ? models.promise : Promise.resolve({conversations:[]}),
    async () => { streams++; });
  const operation=state.run('test');
  assert.equal(state.isLoading.value,true);
  hooks.deactivate();
  models.resolve({models:[{id:'agnes-flash'}]});
  await operation;
  assert.equal(streams,0);
  assert.equal(state.isLoading.value,false);
});

test('identity change clears history and fences old responses', async () => {
  const old=deferred();
  const {state,user}=component(path => path==='/conversations' ? Promise.resolve({conversations:[]}) : old.promise);
  state.conversationId.value='a';
  const loading=state.loadHistory();
  user.token='token-2'; await nextTick();
  old.resolve({messages:[{content:'private old user content'}]}); await loading;
  assert.equal(state.conversationId.value,'');
  assert.deepEqual(state.messages.value,[]);
});

test('history arriving after send starts cannot erase new message', async () => {
  const history=deferred(), running=deferred(); let streams=0;
  const {state}=component(() => history.promise, () => { streams++; return running.promise; });
  state.conversationId.value='session';
  const loading=state.loadHistory();
  const sending=state.run('new question');
  assert.equal(streams,1);
  history.resolve({messages:[{content:'old'}]}); await loading;
  assert.equal(state.messages.value[0].content,'new question');
  running.resolve(); await sending;
});

test('delete in flight blocks send', async () => {
  const deletion=deferred(); let streams=0;
  const {state}=component((path,token,options) => options?.method==='DELETE' ? deletion.promise : Promise.resolve({conversations:[]}),
    async () => { streams++; });
  state.conversationId.value='session';
  const deleting=state.deleteConversation();
  await Promise.resolve();
  assert.equal(state.isLoading.value,true);
  await state.run('new question');
  assert.equal(streams,0);
  deletion.resolve(null); await deleting;
});

test('unknown delete outcome clears selected session', async () => {
  const deletion=deferred(); let submitted=false;
  const {state}=component((path,token,options) => {
    if (options?.method==='DELETE') { submitted=true; return deletion.promise; }
    return Promise.resolve({conversations:[]});
  });
  state.conversationId.value='session';
  state.messages.value=[{content:'old'}];
  const deleting=state.deleteConversation();
  await Promise.resolve();
  assert.equal(submitted,true);
  deletion.reject(new Error('response lost')); await deleting;
  assert.equal(state.conversationId.value,'');
  assert.deepEqual(state.messages.value,[]);
});

test('agent mode sends mode and renders tool events without reasoning', async () => {
  let observed = null, captured = null, stateRef = null;
  const { state } = component(
    path => Promise.resolve({ conversations: [], messages: [] }),
    async (conversationId, token, key, request, onEvent) => {
      observed = request;
      onEvent('route', { route: 'agent', source: 'requested_mode', reason: 'x' });
      onEvent('tool_start', { tool: 'search_news', args: { query: 'q' } });
      onEvent('tool_result', { tool: 'search_news', status: 'ok', summary: '检索到 1 条证据' });
      onEvent('done', { duplicate: false, result: { status: 'complete', answer: '回答 [E1]',
        citations: [], route: 'agent', budget: { elapsed_seconds: 1.2 }, tool_trace: [{ tool: 'search_news' }] } });
      const message = stateRef.messages.value[stateRef.messages.value.length - 1];
      captured = { route: message.route, tools: message.tools.map(t => ({ tool: t.tool, status: t.status })),
                   elapsed: message.elapsed };
    });
  stateRef = state;
  state.conversationId.value = 'session';
  state.mode.value = 'agent';
  await state.run('对比两篇报道');
  assert.equal(observed.mode, 'agent');
  assert.equal(captured.route, 'agent');
  assert.deepEqual(captured.tools, [{ tool: 'search_news', status: 'ok' }]);
  assert.equal(captured.elapsed, 1.2);
});

test('default mode is auto', async () => {
  let observed = null;
  const { state } = component(
    path => Promise.resolve({ conversations: [] }),
    async (conversationId, token, key, request) => { observed = request; });
  state.conversationId.value = 'session';
  await state.run('简单问题');
  assert.equal(observed.mode, 'auto');
});
