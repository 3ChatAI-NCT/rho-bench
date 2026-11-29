import test from 'node:test';
import assert from 'node:assert/strict';
import {batchEvidenceReads, submissionParameters, continuationMessage, authoringToolGuide, lineReadView, boundedSourceView, streamProgressReporter, jsonReadView, sourceView, reviseCandidate, evidenceContext, inspectCandidate, searchEvidence, lookupRecords, projectStageInput, businessReferenceIndex} from './stage.mjs';

test('continuation preserves specific feedback and exposes explicit migrated task boundaries',()=>{
  const feedback={instruction:'Generate exactly 40 additional candidates, not the original 120.',finding:{id:'F1'}};
  const plain=continuationMessage(feedback,{}, {}, {});
  assert.equal(plain.instruction,feedback.instruction);
  assert.ok(plain.harness_instruction);
  assert.equal(plain.current_task,undefined);
  const migrated=continuationMessage(feedback,{target:40},{'new-evidence':{}},{required:['groups'],properties:{groups:{}}},true);
  assert.equal(migrated.instruction,feedback.instruction);
  assert.deepEqual(migrated.current_task.available_documents,['new-evidence']);
  assert.deepEqual(migrated.current_task.authoring_tools.input.fields,['/target']);
  migrated.finding.id='changed';
  assert.equal(feedback.finding.id,'F1');
});

test('stream progress records received events without content and preserves other events',()=>{
  let time=15000;const logs=[];
  const report=streamProgressReporter(event=>logs.push(event),()=>time);
  assert.equal(report({type:'message_start'}),false);
  assert.equal(report({type:'message_update',content:'private streamed text'}),true);
  time+=100;
  report({type:'message_update',content:'more text'});
  assert.equal(logs.length,1);
  time+=15000;
  report({type:'message_update'});
  assert.deepEqual(logs,[{type:'stream_progress',received_update_count:1},
                        {type:'stream_progress',received_update_count:3}]);
  assert.equal(report({type:'tool_execution_end'}),false);
});

test('large repair candidate is retrieved losslessly without duplicating it in initial context',()=>{
  const input={candidate:{world_snapshot:{text:'original'.repeat(4000)},content:{expect:{records:[{path:'/orders',operator:'count',value:1}]}}},quality:{status:'needs_revision',finding:'verify order count'}};
  const original=structuredClone(input), projected=projectStageInput(input);
  assert.equal(projected.input.candidate.read_input_pointer,'/candidate');
  assert.deepEqual(projected.input.quality,input.quality);
  assert.deepEqual(inspectCandidate(input,'/candidate/content/expect'),original.candidate.content.expect);
  assert.deepEqual(input,original);
  assert.ok(JSON.stringify(projected).length<JSON.stringify(input).length/2);
  const small={candidate:{id:'small'}};
  assert.deepEqual(projectStageInput(small).input,small);
});


test('nested historical feedback cannot reintroduce an oversized scene into initial context',()=>{
  const input={quality_feedback:{independent_diagnosis:{candidate:{world:{text:'original evidence '.repeat(8000)}}},finding:'preserve the customer and repair record binding'},previous_draft:{content:{facts:['unchanged']}},'large/key':{text:'x'.repeat(49000)}};
  const original=structuredClone(input), projected=projectStageInput(input);
  assert.ok(projected.deferred_input_paths.includes('/quality_feedback'));
  assert.ok(projected.deferred_input_paths.includes('/large~1key'));
  assert.deepEqual(inspectCandidate(input,'/quality_feedback'),original.quality_feedback);
  assert.deepEqual(inspectCandidate(input,'/large~1key'),original['large/key']);
  assert.deepEqual(projected.input.previous_draft,input.previous_draft);
  assert.deepEqual(input,original);
  assert.ok(JSON.stringify(projected).length<5000);
});

test('snapshot lookup uses exact typed values, source pointers and allowed files only',()=>{
  const documents={runtime_assets:{content:JSON.stringify({master:{products:[{sku:'A',price:360},{sku:'B',price:320},{sku:'C',price:'360'}]}}),sha256:'fixture'}};
  const found=lookupRecords(documents,'runtime_assets','/master/products','price',360);
  assert.equal(found.total_matches,1);
  assert.equal(found.matches[0].json_pointer,'/master/products/0');
  assert.equal(found.matches[0].record.sku,'A');
  assert.throws(()=>lookupRecords(documents,'private','/master/products','price',360),/visibility/);
  assert.throws(()=>lookupRecords(documents,'runtime_assets','/master','price',360),/JSON array/);
});

test('source view preserves authoritative citation coordinates rather than JSON display lines',()=>{
  const document={id:'doc-1',name:'policy.docx',blocks:[{location:'block:8',text:'First rule'},{location:'block:12/row:3',text:'Second rule'}]};
  const view=sourceView(JSON.stringify(document),2,2);
  assert.deepEqual(view.blocks,[document.blocks[1]]);
  assert.equal(view.document_id,'doc-1');
  assert.equal(sourceView('{"world":1}'),null);
  assert.throws(()=>sourceView(JSON.stringify(document),3,1));
});

test('partial revisions preserve original candidate and require existing array targets',()=>{
  const original={a:[{value:1}], 'x/y':2};
  const revised=reviseCandidate(original,[{op:'set',path:'/a/0/value',value:3},{op:'remove',path:'/x~1y'}]);
  assert.deepEqual(original,{a:[{value:1}],'x/y':2});
  assert.deepEqual(revised,{a:[{value:3}]});
  assert.throws(()=>reviseCandidate(original,[{op:'set',path:'/a/2',value:4}]));
});


test('inspect draft returns current subtree without mutation and exposes available indexes on error',()=>{
  const candidate={findings:[{id:'F1',status:'unknown'}]};
  const finding=inspectCandidate(candidate,'/findings/0');
  finding.status='pass';
  assert.equal(candidate.findings[0].status,'unknown');
  assert.throws(()=>inspectCandidate(candidate,'/findings/F1'),/available keys: \["0"\]/);
  assert.throws(()=>inspectCandidate(undefined),/No candidate/);
});

test('source search respects document visibility and reports truncation without inventing citations',()=>{
  const documents={allowed:{content:JSON.stringify({id:'doc-1',blocks:[{location:'block:3',text:'coupon condition'},{location:'block:9',text:'coupon exception'}]})}};
  const found=searchEvidence(documents,'coupon',undefined,1);
  assert.equal(found.total_matches,2);
  assert.equal(found.truncated,true);
  assert.equal(found.matches[0].location,'block:3');
  assert.throws(()=>searchEvidence(documents,'coupon',['forbidden']),/visibility boundary/);
});

test('only identical successful immutable reads are deduplicated; audit history stays intact',()=>{
  const call=id=>({role:'assistant',content:[{type:'toolCall',id,name:'read_document',arguments:{name:'source'}}]});
  const response=id=>({role:'toolResult',toolName:'read_document',toolCallId:id,isError:false,content:[{type:'text',text:'original evidence'}]});
  const messages=[call('a'),response('a'),call('b'),response('b')];
  const transformed=evidenceContext(messages);
  assert.equal(messages[1].content[0].text,'original evidence');
  assert.match(transformed[1].content[0].text,/later read_document result b/);
  assert.equal(transformed[3].content[0].text,'original evidence');
});



 test('business reference index preserves namespaces and source pointers without choosing bindings',()=>{
 const source={elements:[{id:'R-A',requirement:'rule',evidence:['original']}],branches:[{id:'B-A',title:'branch'}],transitions:[{id:'E-A'}]};
 const docs={business:{content:JSON.stringify(source),sha256:'original-hash'}};
 const index=businessReferenceIndex(docs);
 assert.deepEqual(index.element_ids,[{id:'R-A',json_pointer:'/elements/0',requirement:'rule'}]);
 assert.deepEqual(index.branch_ids,[{id:'B-A',json_pointer:'/branches/0',title:'branch'}]);
 assert.equal(index.file_bytes_sha256,'original-hash');
 assert.equal(index.transition_ids,undefined);
 assert.equal(businessReferenceIndex({}),null);
 assert.deepEqual(JSON.parse(docs.business.content),source);
});



test('large JSON reads expose exact pointers and lossless pages instead of flooding context',()=>{
  const original={'a/b':{id:'one',text:'中文'.repeat(16000)},'x~y':[1,2,3]};
  const directory=jsonReadView(original,'/root');
  assert.equal(directory.view,'directory');
  assert.equal(directory.entries[0].json_pointer,'/root/a~1b');
  assert.equal(directory.entries[1].json_pointer,'/root/x~0y');
  assert.deepEqual(jsonReadView(original['x~y'],'/root/x~0y').value,[1,2,3]);
  let text='',offset=0;
  while(offset!==null){const page=jsonReadView(original,'/root',offset,4096);text+=page.text;offset=page.next_offset;}
  assert.deepEqual(JSON.parse(text),original);
  assert.throws(()=>jsonReadView(original,'',0,12001),/Invalid/);
});

test('invalid parent reports actual indices and preserves the entire candidate atomically',()=>{
  const original={title:'before',obligations:[{id:'O-12',requirement:'retain'},{id:'O-14',requirement:'confirm'}]};
  const snapshot=structuredClone(original);
  assert.throws(()=>reviseCandidate(original,[{op:'set',path:'/title',value:'after'},
    {op:'set',path:'/obligations/13/requirement',value:'wrong'}]),error=>{
    assert.match(error.message,/missing component="13"/);
    assert.match(error.message,/"index":1,"id":"O-14"/);
    assert.match(error.message,/No changes were applied/);
    return true;
  });
  assert.deepEqual(original,snapshot);
  const repaired=reviseCandidate(original,[{op:'set',path:'/obligations/1/requirement',value:'updated'}]);
  assert.equal(repaired.obligations[1].requirement,'updated');
  assert.deepEqual(original,snapshot);
});





test('production payload removes explicit and SDK output caps without changing content',async()=>{
 const {productionPayload}=await import('./stage.mjs');
 const source={model:'test',messages:[{role:'user',content:'same'}],max_tokens:30000,max_completion_tokens:1000,max_output_tokens:2000};
 const result=productionPayload(source);
 assert.deepEqual(result,{model:'test',messages:source.messages,parallel_tool_calls:false});
 assert.equal(source.max_tokens,30000);
});

test('real SDK request omits output limits after payload hook',async()=>{
 const {streamSimple}=await import('@earendil-works/pi-ai/api/openai-completions');
 const {productionPayload}=await import('./stage.mjs');
 let sent;
 const model={id:'test',name:'test',api:'openai-completions',provider:'rho-bench',baseUrl:'https://example.invalid/v1',reasoning:false,input:['text'],cost:{input:0,output:0,cacheRead:0,cacheWrite:0},contextWindow:200000,maxTokens:26000,compat:{supportsDeveloperRole:false,supportsStore:false,supportsUsageInStreaming:false,maxTokensField:'max_tokens'}};
 const stream=streamSimple(model,{messages:[{role:'user',content:'test',timestamp:Date.now()}]}, {apiKey:'test-only',maxTokens:16000,onPayload:productionPayload,fetch:async(url,init)=>{
  sent=JSON.parse(init.body);
  const chunk={id:'test',object:'chat.completion.chunk',created:1,model:'test',choices:[{index:0,delta:{role:'assistant',content:'OK'},finish_reason:null}]};
  const finish={...chunk,choices:[{index:0,delta:{},finish_reason:'stop'}]};
  return new Response('data: '+JSON.stringify(chunk)+'\n\ndata: '+JSON.stringify(finish)+'\n\ndata: [DONE]\n\n',{headers:{'content-type':'text/event-stream'}});
 }});
 const result=await stream.result();
 assert.ok(sent,'SDK must invoke transport');
 for(const key of ['max_tokens','max_completion_tokens','max_output_tokens'])assert.equal(Object.hasOwn(sent,key),false);
 assert.equal(sent.messages[0].content,'test');
 assert.equal(result.stopReason,'stop');
});


test('line evidence start without end obeys character budget and is losslessly pageable',()=>{
 const content=Array.from({length:300},(_,i)=>'record '+i+' '+ 'x'.repeat(200)).join('\n');
 const first=lineReadView(content,{start:1,limit:20});
 assert.equal(first.text.length,20);assert.equal(first.end,120);assert.equal(first.next_start,121);
 let text=first.text,offset=first.next_offset;
 while(offset!==null){const page=lineReadView(content,{start:1,offset,limit:12000});text+=page.text;offset=page.next_offset;}
 assert.equal(text,content.split('\n').slice(0,120).map((s,i)=>`${i+1}: ${s}`).join('\n'));
});
test('large source directory keeps authoritative block locations and original pointers',()=>{
 const raw=JSON.stringify({id:'doc-real',name:'policy',blocks:[{location:'section1',text:'a'.repeat(15000)},{location:'section2',text:'small'}]});
 const d=boundedSourceView(raw);assert.equal(d.view,'source_directory');assert.equal(d.blocks[0].json_pointer,'/blocks/0');assert.equal(d.blocks[0].location,'section1');
 assert.equal(boundedSourceView(raw,2,2).blocks[0].text,'small');
});

 test('authoring guide separates input and documents and exposes exact envelope paths',()=>{
 const input={'a/b':1}, docs={business:{content:'original'}}, schema={required:['artifact'],properties:{artifact:{type:'object'}}};
 const guide=authoringToolGuide(input,docs,schema);
 assert.deepEqual(guide.input.fields,['/a~1b']);
 assert.deepEqual(guide.documents.names,['business']);
 assert.equal(guide.revision.case_field_example,'/artifact/judge_rubric');
 assert.equal(guide.schema.tool,'inspect_output_schema');
 assert.equal(authoringToolGuide({}, {}, {}).revision.case_field_example,undefined);
 });

test('deferred submission schema is opt-in and leaves original validation contract intact',()=>{
 const schema={type:'object',properties:{id:{const:'Q003'}},required:['id'],additionalProperties:false};
 const snapshot=structuredClone(schema);
 assert.equal(submissionParameters(schema),schema);
 assert.equal(submissionParameters(schema,'full'),schema);
 assert.deepEqual(submissionParameters(schema,'deferred'),{type:'object',additionalProperties:true});
 assert.deepEqual(schema,snapshot);
 assert.throws(()=>submissionParameters(schema,'unknown'),/Unknown/);
});
test('patch-only mode keeps the first complete draft after validation failure',async()=>{
  const {requireInitialSubmission}=await import('./stage.mjs');
  assert.doesNotThrow(()=>requireInitialSubmission('patch-only',0));
  assert.throws(()=>requireInitialSubmission('patch-only',1),/revise_artifact/);
  assert.doesNotThrow(()=>requireInitialSubmission(undefined,3));
});


test('independent evidence reads start together and preserve each result or explicit error',async()=>{
  const started=[];let resolveFirst;
  const first=new Promise(resolve=>{resolveFirst=resolve;});
  const pending=batchEvidenceReads([{name:'one'},{name:'two'},{name:'outside'}],async args=>{
    started.push(args.name);
    if(args.name==='one')await first;
    if(args.name==='outside')throw Error('Document is outside this stage visibility boundary');
    return {content:[{type:'text',text:JSON.stringify({name:args.name,quote:'exact source'})}]};
  });
  assert.deepEqual(started,['one','two','outside']);resolveFirst();
  const result=await pending;
  assert.equal(result[0].result.content[0].text,JSON.stringify({name:'one',quote:'exact source'}));
  assert.equal(result[1].status,'read');
  assert.equal(result[2].status,'error');assert.match(result[2].error,/visibility/);
  await assert.rejects(()=>batchEvidenceReads(Array(5).fill({name:'one'}),()=>{}),/1..4/);
});
