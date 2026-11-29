import test from 'node:test';
import assert from 'node:assert/strict';
import {fetchWithUnavailableRecovery} from './transport.mjs';
test('503 recovery preserves exact body and records failure before retry',async()=>{
 const seen=[],logs=[],delays=[];const options={body:'frozen agent messages and tools'};
 const result=await fetchWithUnavailableRecovery('url',options,{fetch:async(u,o)=>{seen.push(o);return new Response(seen.length===1?'busy':'valid',{status:seen.length===1?503:200})},log:async e=>logs.push(e),sleep:async ms=>delays.push(ms)});
 assert.equal(await result.text(),'valid');assert.equal(seen.length,2);assert.ok(seen.every(x=>x===options));assert.equal(logs[0].error_body,'busy');assert.deepEqual(delays,[1000]);
});
test('persistent 503 is bounded and final failure remains readable',async()=>{
 let calls=0;const logs=[];const r=await fetchWithUnavailableRecovery('url',{}, {fetch:async()=>{calls++;return new Response('busy',{status:503})},log:async e=>logs.push(e),sleep:async()=>{}});
 assert.equal(calls,3);assert.equal(logs.length,2);assert.equal(r.status,503);assert.equal(await r.text(),'busy');
});
test('no replay for validation failure, network exception, or partially consumed successful stream',async()=>{
 for(const status of [400,401,429,500,200]){let calls=0;const r=await fetchWithUnavailableRecovery('url',{}, {fetch:async()=>{calls++;return new Response('body',{status})},log:async()=>{throw Error('unexpected retry')}});assert.equal(calls,1);assert.equal(await r.text(),'body');}
 let calls=0;await assert.rejects(fetchWithUnavailableRecovery('url',{}, {fetch:async()=>{calls++;throw Error('network')},log:async()=>{}}),/network/);assert.equal(calls,1);
});
test('abort stops retry before another request',async()=>{
 const controller=new AbortController();let calls=0;
 await assert.rejects(fetchWithUnavailableRecovery('url',{signal:controller.signal},{fetch:async()=>{calls++;return new Response('busy',{status:503})},log:async()=>{},sleep:async()=>controller.abort()}),{name:'AbortError'});assert.equal(calls,1);
});

test('connection timeout retries exact request and preserves final error after bound',async()=>{
 const opts={body:'same messages including validation feedback'},seen=[],logs=[];
 const error=new TypeError('fetch failed',{cause:Object.assign(new Error('connect timeout'),{code:'UND_ERR_CONNECT_TIMEOUT'})});
 await assert.rejects(fetchWithUnavailableRecovery('url',opts,{fetch:async(u,o)=>{seen.push(o);throw error},log:async e=>logs.push(e),sleep:async()=>{}}),e=>e===error);
 assert.equal(seen.length,3);assert.ok(seen.every(o=>o===opts));assert.equal(logs.length,2);
});
test('transient connection failure recovers without executing tools again',async()=>{
 let n=0;const logs=[];
 const response=await fetchWithUnavailableRecovery('url',{body:'same'},{fetch:async()=>{if(++n===1)throw new TypeError('fetch failed');return new Response('ok')},log:async e=>logs.push(e),sleep:async()=>{}});
 assert.equal(n,2);assert.equal(await response.text(),'ok');assert.equal(logs[0].type,'http_connection_retry');
});
