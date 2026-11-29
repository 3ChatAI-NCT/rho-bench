import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {once} from 'node:events';
import {streamSimple} from '@earendil-works/pi-ai/api/openai-completions';
import {bufferToolArguments} from './tool-argument-buffer.mjs';
const packet=(delta,finish_reason=null)=>({id:'test',object:'chat.completion.chunk',model:'test',choices:[{index:0,delta,finish_reason}]});
const call=(args,index=0)=>({tool_calls:[{index,function:{arguments:args}}]});
async function viaSDK(frames) {
 const server=createServer((req,res)=>{
  req.resume();req.on('end',()=>{
   res.writeHead(200,{'content-type':'text/event-stream'});
   const bytes=Buffer.from(frames.map(x=>'data: '+(typeof x==='string'?x:JSON.stringify(x))+'\r\n\r\n').join(''));
   // Split across UTF8 and SSE framing boundaries over a real HTTP connection.
   for(let i=0;i<bytes.length;i+=137)res.write(bytes.subarray(i,i+137));
   res.end();
  });
 });
 server.listen(0,'127.0.0.1');await once(server,'listening');
 const model={id:'test',name:'test',api:'openai-completions',provider:'test',baseUrl:`http://127.0.0.1:${server.address().port}/v1`,reasoning:false,input:['text'],cost:{input:0,output:0,cacheRead:0,cacheWrite:0},contextWindow:200000,maxTokens:26000};
 try {
  const events=[];const stream=streamSimple(model,{messages:[{role:'user',content:'test',timestamp:Date.now()}]}, {apiKey:'local-test-only',fetch:async(url,options)=>bufferToolArguments(await fetch(url,options))});
  for await(const e of stream)events.push({type:e.type,delta:e.delta});
  return {message:await stream.result(),events};
 } finally {server.close();server.closeAllConnections();await once(server,'close');}
}
test('large tool arguments retain exact values through real HTTP and SDK, parsed once',async()=>{
 const value={slots:Array.from({length:100},(_,i)=>({id:i,text:'含中文、引号"与反斜线\\，客户真实需求。'.repeat(20)}))};
 const args=JSON.stringify(value);const frames=[packet({role:'assistant',tool_calls:[{index:0,id:'c1',type:'function',function:{name:'submit_artifact',arguments:''}}]})];
 for(let i=0;i<args.length;i+=31)frames.push(packet(call(args.slice(i,i+31))));
 frames.push(packet({},'tool_calls'),'[DONE]');
 const {message,events}=await viaSDK(frames);
 assert.equal(message.stopReason,'toolUse');assert.deepEqual(message.content[0].arguments,value);
 const deltas=events.filter(x=>x.type==='toolcall_delta' && x.delta);
 assert.equal(deltas.length,1);assert.equal(deltas[0].delta,args);
});
test('text and final arguments on terminal frame survive with separate tool indexes',async()=>{
 const {message}=await viaSDK([packet({role:'assistant',content:'先查一下',tool_calls:[{index:0,id:'a',type:'function',function:{name:'a',arguments:'{"x":'}},{index:1,id:'b',type:'function',function:{name:'b',arguments:'{"y":'}}]}),packet({tool_calls:[{index:0,function:{arguments:'1}'}},{index:1,function:{arguments:'2}'}}]},'tool_calls'),'[DONE]']);
 assert.equal(message.content.find(x=>x.type==='text').text,'先查一下');
 assert.deepEqual(message.content.filter(x=>x.type==='toolCall').map(x=>x.arguments),[{x:1},{y:2}]);
});
test('malformed complete arguments remain an SDK argument error, not repaired into success',async()=>{
 const {message}=await viaSDK([packet({tool_calls:[{index:0,id:'a',type:'function',function:{name:'a',arguments:'{"x":'}}]}),packet({},'tool_calls'),'[DONE]']);
 assert.ok(message.content[0].argumentsError);
});
test('unfinished argument response remains an error, never a zero-argument call',async()=>{
 const {message}=await viaSDK([packet({tool_calls:[{index:0,id:'a',type:'function',function:{name:'a',arguments:'{"x":'}}]}),'[DONE]']);
 assert.equal(message.stopReason,'error');
});
