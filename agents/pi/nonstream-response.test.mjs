import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {once} from 'node:events';
import {streamSimple} from '@earendil-works/pi-ai/api/openai-completions';
import {nonstreamResponse} from './nonstream-response.mjs';
import {bufferToolArguments} from './tool-argument-buffer.mjs';

test('real HTTP nonstream response preserves text, tool values and usage through production SDK',async()=>{
 const args={text:'完整中文"与\\路径',array:[1,null,false]};let request,saved;
 const server=createServer((req,res)=>{let raw='';req.on('data',x=>raw+=x);req.on('end',()=>{
  request=JSON.parse(raw);res.writeHead(200,{'content-type':'application/json'});
  res.end(JSON.stringify({id:'completion1',object:'chat.completion',model:'test',choices:[{index:0,message:{role:'assistant',content:'核对后提交',tool_calls:[{id:'call1',type:'function',function:{name:'submit_artifact',arguments:JSON.stringify(args)}}]},finish_reason:'tool_calls'}],usage:{prompt_tokens:15,completion_tokens:20,total_tokens:35}}));
 });});
 server.listen(0,'127.0.0.1');await once(server,'listening');
 const model={id:'test',name:'test',api:'openai-completions',provider:'test',baseUrl:`http://127.0.0.1:${server.address().port}/v1`,reasoning:false,input:['text'],cost:{input:0,output:0,cacheRead:0,cacheWrite:0},contextWindow:200000,maxTokens:26000};
 try{
  const stream=streamSimple(model,{messages:[{role:'user',content:'test',timestamp:1}]},{apiKey:'local-only',fetch:async(url,options)=>{
   const body=JSON.parse(options.body);body.stream=false;delete body.stream_options;
   return bufferToolArguments(await nonstreamResponse(await fetch(url,{...options,body:JSON.stringify(body)}),async value=>{saved=value;}));
  }});
  for await(const event of stream){}
  const message=await stream.result();assert.equal(request.stream,false);assert.equal(message.stopReason,'toolUse');
  assert.deepEqual(message.content.find(x=>x.type==='toolCall').arguments,args);
  assert.equal(message.content.find(x=>x.type==='text').text,'核对后提交');assert.equal(message.usage.totalTokens,35);
  assert.equal(saved.choices[0].message.tool_calls[0].function.arguments,JSON.stringify(args));
 }finally{server.close();server.closeAllConnections();await once(server,'close');}
});
test('HTTP errors and missing completion remain failures',async()=>{
 const response=new Response('{"error":"upstream unavailable"}',{status:503});assert.equal(await nonstreamResponse(response),response);
 await assert.rejects(()=>nonstreamResponse(Response.json({choices:[{message:{role:'assistant',content:'partial'}}]})),/finish reason/);
});
