/** Read-only recovery preflight. Never emit the conversation or source content. */
import {readFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {conversationIdentity} from './conversation.mjs';
import {restoreFailedResponse} from './failed-response.mjs';
const directory=resolve(process.argv[2]);
try {
  const read=async path=>JSON.parse(await readFile(path,'utf8'));
  const spec=await read(resolve(directory,'spec.json'));
  const input=await read(resolve(directory,'inputs.json'));
  const system=await readFile(resolve(directory,'system.md'),'utf8');
  const schema=await read(spec.schema);
  const identity=conversationIdentity(spec,system,schema,input.documents);
  const checkpoint=await restoreFailedResponse(directory,identity);
  console.log(JSON.stringify({completed_messages:checkpoint.messages.length,tool_replay:false}));
} catch(error) {
  console.error(error.message);process.exitCode=1;
}
