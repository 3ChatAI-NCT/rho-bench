/** Adapt a complete upstream response to the SDK event transport without changing values. */
export async function nonstreamResponse(response, save=async()=>{}) {
  if(!response.ok)return response;
  const body=await response.json();
  await save(body);
  if(!Array.isArray(body.choices)||!body.choices.length)
    throw Error('Nonstream response lacks completion choices');
  const choices=body.choices.map((choice,i)=>{
    if(!choice.message || !choice.finish_reason)
      throw Error('Nonstream response has no complete message/finish reason');
    const delta=structuredClone(choice.message);
    if(delta.tool_calls)delta.tool_calls=delta.tool_calls.map((call,index)=>({...call,index}));
    const {message,...rest}=choice;
    return {...rest,index:choice.index??i,delta};
  });
  const headers=new Headers(response.headers);
  headers.set('content-type','text/event-stream');
  headers.delete('content-length');headers.delete('content-encoding');
  return new Response('data: '+JSON.stringify({...body,object:'chat.completion.chunk',choices})+'\n\ndata: [DONE]\n\n',
    {status:response.status,statusText:response.statusText,headers});
}
