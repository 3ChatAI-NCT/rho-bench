/** Bounded retries before a response is delivered; never replay a consumed stream. */
export function retryableConnectionError(error) {
  const codes=new Set(['UND_ERR_CONNECT_TIMEOUT','UND_ERR_HEADERS_TIMEOUT','ECONNRESET','ECONNREFUSED','ETIMEDOUT','EAI_AGAIN','ENETUNREACH','UND_ERR_SOCKET']);
  for(let e=error;e;e=e.cause)if(codes.has(e.code))return true;
  return error instanceof TypeError && error.message==='fetch failed';
}
export async function fetchWithUnavailableRecovery(url, options, {fetch, log, sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms)), retries=2}) {
  for(let attempt=0;;attempt++) {
    options.signal?.throwIfAborted();
    let response;
    try {response=await fetch(url,options);}
    catch(error) {
      if(options.signal?.aborted || !retryableConnectionError(error) || attempt>=retries)throw error;
      await log({type:'http_connection_retry',attempt:attempt+1,error:error.message,cause_code:error.cause?.code||error.code,delay_ms:1000*(attempt+1),preserves_agent_context:true});
      await sleep(1000*(attempt+1));continue;
    }
    if(![502,503,504].includes(response.status)||attempt>=retries)return response;
    const errorBody=await response.text();
    await log({type:'http_unavailable_retry',attempt:attempt+1,status:response.status,error_body:errorBody,delay_ms:1000*(attempt+1),preserves_agent_context:true});
    await sleep(1000*(attempt+1));
  }
}
