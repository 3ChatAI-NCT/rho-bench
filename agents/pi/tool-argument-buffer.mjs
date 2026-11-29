/** Buffer function arguments at the SSE boundary, before SDK partial-JSON parsing.
 * All argument bytes retain their original order; final SDK validation remains intact.
 * This changes preview timing only. The stage already withholds tool execution until
 * the complete response succeeds. Text, usage, errors and finish reasons pass through.
 */
export function bufferToolArguments(response, {onProgress=()=>{}}={}) {
  if (!response.ok || !response.body || !response.headers.get('content-type')?.includes('text/event-stream')) return response;
  const decoder=new TextDecoder(), encoder=new TextEncoder(), pending=new Map();
  let text='', received=0, last=Date.now(), argumentCharacters=0, argumentFragments=0;
  function frame(raw, controller) {
    const lines=raw.split(/\r?\n/);
    const data=lines.filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trimStart()).join('\n');
    const emit=value=>controller.enqueue(encoder.encode(value+'\n\n'));
    if (!data || data==='[DONE]') { emit(raw); return; }
    let packet;try {packet=JSON.parse(data);} catch {emit(raw);return;}
    if (!Array.isArray(packet.choices)) {emit(raw);return;}
    let changed=false;
    for (const choice of packet.choices) {
      const index=choice.index??0;
      for (const call of choice.delta?.tool_calls??[]) {
        if (typeof call.function?.arguments!=='string') continue;
        const key=JSON.stringify([index,call.index??0]);
        if (!pending.has(key)) pending.set(key,{choice:index,index:call.index??0,parts:[]});
        pending.get(key).parts.push(call.function.arguments);
        argumentCharacters+=call.function.arguments.length;argumentFragments++;
        delete call.function.arguments;
        changed=true;
      }
      if (choice.finish_reason!=null) {
        const calls=[];
        for (const [key,call] of pending) {
          if (call.choice!==index) continue;
          calls.push({index:call.index,function:{arguments:call.parts.join('')}});
          pending.delete(key);
        }
        if (calls.length) {
          // Preserve any metadata/text carried by the terminal delta before arguments.
          const delta=choice.delta;
          if (delta && Object.keys(delta).length) {
            emit('data: '+JSON.stringify({...packet,choices:[{...choice,finish_reason:null}],usage:undefined}));
            choice.delta={};changed=true;
          }
          emit('data: '+JSON.stringify({...packet,choices:[{index,delta:{tool_calls:calls},finish_reason:null}],usage:undefined}));
        }
      }
    }
    emit(changed?'data: '+JSON.stringify(packet):raw);
  }
  const stream=new TransformStream({
    transform(chunk,controller) {
      received+=chunk.byteLength;
      if (Date.now()-last>=15000) {onProgress({type:'argument_buffer_progress',received_bytes:received});last=Date.now();}
      text+=decoder.decode(chunk,{stream:true});
      let match;
      while ((match=/\r?\n\r?\n/.exec(text))) {
        const raw=text.slice(0,match.index);text=text.slice(match.index+match[0].length);
        frame(raw,controller);
      }
    },
    flush(controller) {
      text+=decoder.decode();
      if(text) frame(text,controller);
      onProgress({type:'argument_buffer_complete',received_bytes:received,argument_characters:argumentCharacters,argument_fragments:argumentFragments,unfinished_calls:pending.size});
      // No synthetic finish: a truncated response must remain incomplete.
      if(pending.size) throw new Error('The upstream connection closed before the response was complete. Please retry later.');
    }
  });
  const headers=new Headers(response.headers);headers.delete('content-length');headers.delete('content-encoding');
  return new Response(response.body.pipeThrough(stream),{status:response.status,statusText:response.statusText,headers});
}
