/** Resume only a settled provider failure before any partial response tool runs. */
import {readFile,readdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import {conversationIdentity} from './conversation.mjs';
import {retryableProviderMessage} from './stream-recovery.mjs';

// Explicit fresh-attempt recovery only; does not add automatic transport retries.
export function settledServiceUnavailable(status) {
  if(status.failure_kind || typeof status.error!=='string' || !status.error.startsWith('503: '))return false;
  try {
    const body=JSON.parse(status.error.slice(5));
    return body?.type==='server_error' && body?.code==='service_unavailable'
      && body?.message==='The service is temporarily unavailable. Please retry later.';
  } catch {return false;}
}

export function completedPrefix(events, error, initial=[], allowAborted=false) {
  const messages=[...initial,...events.filter(e=>e.type==='message_end').map(e=>e.message)];
  const failed=messages.pop();
  if(failed?.role!=='assistant'||!(['error',...(allowAborted?['aborted']:[])].includes(failed.stopReason))||failed.errorMessage!==error)
    throw Error('Failed response does not match terminal stage error');
  const pending=new Set();
  for(const message of messages) {
    if(message.role==='assistant') {
      if(['error','aborted'].includes(message.stopReason))throw Error('Earlier incomplete response');
      for(const c of message.content||[])if(c.type==='toolCall')pending.add(c.id);
    }
    if(message.role==='toolResult') {
      if(!pending.delete(message.toolCallId))throw Error('Unmatched tool result');
    }
  }
  if(!messages.length||pending.size)throw Error('Unfinished tool execution cannot be resumed');
  const failedIds=new Set((failed.content||[]).filter(c=>c.type==='toolCall').map(c=>c.id));
  if(events.some(e=>e.type==='tool_execution_start'&&failedIds.has(e.toolCallId)))
    throw Error('Failed response already executed a tool');
  return messages;
}

export async function restoreFailedResponse(directory,identity,modelMigration) {
  const read=async name=>JSON.parse(await readFile(resolve(directory,name),'utf8'));
  const status=await read('status.json');
  const events=(await readFile(resolve(directory,'events.jsonl'),'utf8')).trim().split('\n').map(JSON.parse);
  const connectionTimeout=status.error==='Request timed out.' && !status.failure_kind
    && events.some(e=>e.type==='http_connection_retry' && e.cause_code==='ETIMEDOUT')
    && events.some(e=>e.type==='http_request_failed' && e.error==='fetch failed');
  // A settled provider timeout may be explicitly resumed from its completed
  // prefix. This does not enable automatic timeout retries in the stream loop.
  const settledTimeout=status.error==='The request timed out. Please retry later.' && !status.failure_kind;
  const settledStageTimeout=status.failure_kind==='stage_timeout';
  if(status.status!=='failed'||!(settledStageTimeout||retryableProviderMessage(status.error)||settledTimeout||connectionTimeout||settledServiceUnavailable(status)))
    throw Error('Recovery requires a settled recognized provider failure');
  const spec=await read('spec.json'), input=await read('inputs.json');
  const system=await readFile(resolve(directory,'system.md'),'utf8');
  const schema=JSON.parse(await readFile(spec.schema,'utf8'));
  const sourceIdentity=conversationIdentity(spec,system,schema,input.documents);
  const migrationValid=modelMigration
    && modelMigration.from_model===(spec.model||'gpt-5.6-sol')
    && typeof modelMigration.to_model==='string' && modelMigration.to_model!==modelMigration.from_model
    && typeof modelMigration.reason==='string' && modelMigration.reason.trim()
    && conversationIdentity({...spec,model:modelMigration.to_model},system,schema,input.documents)===identity;
  if(modelMigration&&!migrationValid)throw Error('Invalid model-only failed-response migration');
  if(sourceIdentity!==identity&&!migrationValid)
    throw Error('Failed stage task, model, schema, sources or prompt changed');
  let restored;
  try {restored=await read('failed-response-recovery.json');} catch(error) {if(error.code!=='ENOENT')throw error;}
  if(restored&&restored.identity!==sourceIdentity)throw Error('Recovered base identity changed');
  const messages=completedPrefix(events,status.error,restored?.messages||[],settledStageTimeout);
  let artifact=restored?.artifact;
  for(const event of events)if(event.type==='tool_execution_start'&&event.toolName==='submit_artifact')artifact=event.args;
  const submissions=(await readdir(directory)).filter(n=>/^submission-\d+\.json$/.test(n)).sort((a,b)=>Number(a.match(/\d+/)[0])-Number(b.match(/\d+/)[0]));
  if(submissions.length)artifact=await read(submissions.at(-1));
  return {identity,status:'failed_response_checkpoint',messages,artifact,
    ...(migrationValid?{model_migration:{...modelMigration,source_identity:sourceIdentity,target_identity:identity}}:{}),
    recovery:{directory,error:status.error,completed_messages:messages.length,partial_response_discarded:true,tool_replay:false}};
}
