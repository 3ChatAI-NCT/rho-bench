import test from 'node:test';
import assert from 'node:assert/strict';
import { Agent } from '@earendil-works/pi-agent-core';
import { AssistantMessageEventStream } from '@earendil-works/pi-ai/utils/event-stream';
import { bufferedStageStream, retryableProviderMessage } from './stream-recovery.mjs';
const model={id:'test',name:'test',api:'openai-completions',provider:'test',contextWindow:10000,maxTokens:1000};
const message=(stopReason,content=[],errorMessage)=>({role:'assistant',content,api:model.api,provider:'test',model:'test',stopReason,errorMessage,timestamp:Date.now(),usage:{input:1,output:1,totalTokens:2,cost:{input:0,output:0,total:0}}});
function stream(m) {const s=new AssistantMessageEventStream();s.push({type:'start',partial:m});s.push(m.stopReason==='error'?{type:'error',reason:'error',error:m}:{type:'done',reason:m.stopReason,message:m});s.end();return s;}
const tool=id=>({type:'toolCall',id,name:'record',arguments:{}});
const options=()=>({log:async()=>{},saveFailure:async()=>{},sleep:async()=>{}});

const wrapped='500: {"message":"An internal error occurred.","type":"server_error","param":"","code":"internal_error"}';
for (const failure of [wrapped,'An internal error occurred.','The upstream connection closed before the response was complete. Please retry later.','The upstream model stopped sending for 60s partway through the response. Please retry later.']) test('Pi preserves tools and context across '+failure,async()=>{
 let requests=0,executions=0;const failed=[],contexts=[],logs=[];
 const agent=new Agent({initialState:{systemPrompt:'test',model,tools:[{name:'record',label:'Record',description:'test',parameters:{type:'object',properties:{}},execute:async()=>{executions++;return {content:[{type:'text',text:'recorded'}]};}}]},getApiKey:()=>'',streamFn:(m,c,o)=>bufferedStageStream(()=>{
   contexts.push(structuredClone(c));requests++;
   if(requests===1)return stream(message('toolUse',[tool('first')]));
   if(requests===2)return stream(message('error',[tool('must-not-run')],failure));
   return stream(message('stop',[{type:'text',text:'finished'}]));
 },{...options(),signal:o.signal,saveFailure:async m=>failed.push(m),log:async e=>logs.push(e)})});
 await agent.prompt('Record once, then finish');
 assert.equal(requests,3);assert.equal(executions,1);assert.equal(failed.length,1);
 assert.deepEqual(contexts[1],contexts[2]);assert(contexts[2].messages.some(m=>m.role==='toolResult'));
 assert.equal(logs.filter(e=>e.type==='provider_stream_retry').length,1);
 assert(!agent.state.errorMessage);
});
test('provider failures stop after two retries and preserve every failure',async()=>{
 for(const failure of ['An internal error occurred.',wrapped]) {
 let calls=0,saved=0;
 const s=await bufferedStageStream(()=>{calls++;return stream(message('error',[],failure));},{...options(),saveFailure:async()=>saved++});
 assert.equal(calls,3);assert.equal(saved,3);assert.equal((await s.result()).stopReason,'error');
 }
});
test('HTTP envelope recognition excludes malformed, semantic, and unrelated server errors',()=>{
 for(const value of [undefined,{},'500: not JSON','500: null','500: {"message":"An internal error occurred."}',wrapped.replace('500:', '400:'),wrapped.replace('internal_error','invalid_request'),wrapped.replace('server_error','content_error'),wrapped.replace('An internal error occurred.','Invalid schema')])assert.equal(retryableProviderMessage(value),false);
});
test('length, content errors, and cancellation never become internal-error retries',async()=>{
 for(const m of [message('length',[tool('partial')]),message('error',[],'Invalid schema')]){
  let calls=0;const s=await bufferedStageStream(()=>{calls++;return stream(m);},options());
  assert.equal(calls,1);assert.equal((await s.result()).stopReason,m.stopReason);
 }
 const abort=new AbortController();abort.abort();let calls=0;
 await assert.rejects(()=>bufferedStageStream(()=>{calls++;return stream(message('stop'));},{...options(),signal:abort.signal}));
 assert.equal(calls,0);
});
