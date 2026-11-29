import test from 'node:test';
import assert from 'node:assert/strict';
import {completedPrefix,settledServiceUnavailable} from './failed-response.mjs';
const error='The upstream connection closed before the response was complete. Please retry later.';
const end=message=>({type:'message_end',message});
const user={role:'user',content:'original task'};
const call={role:'assistant',stopReason:'toolUse',content:[{type:'toolCall',id:'read-1',name:'read_document',arguments:{name:'source'}}]};
const result={role:'toolResult',toolCallId:'read-1',content:[{type:'text',text:'immutable source'}]};
const failed={role:'assistant',stopReason:'error',errorMessage:error,content:[{type:'toolCall',id:'partial',name:'submit_artifact',arguments:{}}]};
test('recover completed exact context, excluding undelivered failed response',()=>{
  assert.deepEqual(completedPrefix([user,call,result,failed].map(end),error),[user,call,result]);
  assert.deepEqual(completedPrefix([end(failed)],error,[user,call,result]),[user,call,result]);
});
test('do not resume missing results, mismatched failure or executed partial tools',()=>{
  assert.throws(()=>completedPrefix([user,call,failed].map(end),error),/Unfinished tool/);
  assert.throws(()=>completedPrefix([user,call,result,failed].map(end),'other'),/terminal stage error/);
  assert.throws(()=>completedPrefix([...([user,call,result,failed].map(end)),{type:'tool_execution_start',toolCallId:'partial'}],error),/already executed/);
});
test('explicit unavailable recovery recognizes only the observed settled provider contract',()=>{
  const status={status:'failed',error:'503: '+JSON.stringify({message:'The service is temporarily unavailable. Please retry later.',type:'server_error',param:'',code:'service_unavailable'})};
  assert.equal(settledServiceUnavailable(status),true);
  assert.equal(settledServiceUnavailable({...status,failure_kind:'supervisor_lost'}),false);
  assert.equal(settledServiceUnavailable({error:'503: bad gateway'}),false);
  assert.equal(settledServiceUnavailable({error:status.error.replace('503: ','403: ')}),false);
  assert.equal(settledServiceUnavailable({error:status.error.replace('service_unavailable','content_rejected')}),false);
});
test('settled deadline can retain completed reads but never an unfinished tool',()=>{
  const aborted={...failed,stopReason:'aborted',errorMessage:'Request aborted'};
  assert.deepEqual(completedPrefix([user,call,result,aborted].map(end),'Request aborted',[],true),[user,call,result]);
  assert.throws(()=>completedPrefix([user,call,aborted].map(end),'Request aborted',[],true),/Unfinished tool/);
  assert.throws(()=>completedPrefix([user,call,result,aborted].map(end),'Request aborted'),/terminal stage error/);
});
