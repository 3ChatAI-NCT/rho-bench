/** Share the Python gate across every process, holding a slot through body EOF. */
import net from 'node:net';
export async function acquireModelSlot(address=process.env.RHO_BENCH_MODEL_GATE, signal) {
  if (!address) return ()=>{};
  signal?.throwIfAborted();
  const [host,port]=address.split(':');
  return await new Promise((resolve,reject)=>{
    const socket=net.createConnection({host,port:Number(port)});
    let settled=false, buffer='';
    const release=()=>{signal?.removeEventListener('abort',abort);socket.destroy();};
    const fail=error=>{if(!settled){settled=true;reject(error);} release();};
    const abort=()=>fail(signal.reason||new Error('Request cancelled'));
    signal?.addEventListener('abort',abort,{once:true});
    socket.once('connect',()=>socket.write('acquire\n'));
    socket.on('error',fail);
    socket.once('close',()=>{if(!settled)fail(new Error('Model gate closed before grant'));});
    socket.on('data',chunk=>{
      buffer+=chunk.toString();
      if(!settled && buffer.includes('\n')) {
        if(buffer!=='granted\n')return fail(new Error('Invalid model gate response'));
        settled=true;resolve(release);
      }
    });
  });
}
export async function gatedFetch(fetcher,url,options) {
  const release=await acquireModelSlot(undefined,options?.signal);
  try {
    const response=await fetcher(url,options);
    if(!response.body){release();return response;}
    const reader=response.body.getReader();
    const body=new ReadableStream({
      async pull(controller){
        try {
          const {done,value}=await reader.read();
          if(done){release();controller.close();}else controller.enqueue(value);
        } catch(error){release();controller.error(error);}
      },
      async cancel(reason){try{await reader.cancel(reason);}finally{release();}}
    });
    return new Response(body,{status:response.status,statusText:response.statusText,headers:response.headers});
  }catch(error){release();throw error;}
}
