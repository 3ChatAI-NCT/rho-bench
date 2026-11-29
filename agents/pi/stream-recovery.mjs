import { AssistantMessageEventStream } from '@earendil-works/pi-ai/utils/event-stream';

const recognizedMessages = [
  'An internal error occurred.',
  'The upstream connection closed before the response was complete. Please retry later.',
  'The upstream model stopped sending for 60s partway through the response. Please retry later.',
  'The upstream model stopped sending for 300s partway through the response. Please retry later.',
];
export function retryableProviderMessage(message) {
  if(recognizedMessages.includes(message))return true;
  // The nonstream SDK includes the HTTP status and JSON envelope in its error.
  // Recognize only the observed provider internal-error contract, not arbitrary 500s.
  if(typeof message!=='string'||!message.startsWith('500: '))return false;
  try {
    const body=JSON.parse(message.slice(5));
    return body?.type==='server_error'&&body?.code==='internal_error'
      &&body?.message==='An internal error occurred.';
  } catch {return false;}
}

// Hold one model response until it terminates. Pi cannot execute a tool from a
// failed response, so retrying here preserves completed earlier tool results.
export async function bufferedStageStream(create, {signal, log, saveFailure,
  retries=2, sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms))}) {
  for(let attempt=0;;attempt++) {
    signal?.throwIfAborted();
    const source=create();
    let received=0, last=Date.now();
    for await(const event of source) {
      received++;
      if(Date.now()-last>=15000) {
        await log({type:'buffered_stream_progress',attempt,received_events:received});
        last=Date.now();
      }
    }
    const message=await source.result();
    const failed=message.stopReason==='error';
    if(failed)await saveFailure(message,attempt);
    // Exact observed provider error, not a semantic/content-quality retry.
    const retryable=failed && retryableProviderMessage(message.errorMessage);
    if(retryable && attempt<retries && !signal?.aborted) {
      await log({type:'provider_stream_retry',attempt:attempt+1,
        error:message.errorMessage,preserves_agent_context:true,
        response_delivered:false,tools_executed_from_response:0});
      await sleep(1000*(attempt+1));
      continue;
    }
    if(failed)await log({type:'provider_stream_terminal_failure',retryable,
      error:message.errorMessage,response_delivered:false,tools_executed_from_response:0});
    const result=new AssistantMessageEventStream();
    if(failed || message.stopReason==='aborted')
      result.push({type:'error',reason:message.stopReason,error:message});
    else result.push({type:'done',reason:message.stopReason,message});
    result.end();
    return result;
  }
}
