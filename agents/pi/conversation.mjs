/** Integrity-only restoration. The author, not this module, decides review meaning. */
import {readFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {createHash} from 'node:crypto';
export const fingerprint=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex');
export function conversationIdentity(spec, system, schema, documents) {
  return fingerprint({stage:spec.stage,model:spec.model||'gpt-5.6-sol',system,schema,input:spec.input,
    validator:spec.validator||null,documents:Object.fromEntries(Object.entries(documents).map(([k,v])=>[k,v.sha256]))});
}
export function verifyCheckpoint(checkpoint, expectedHash, identity) {
  if(fingerprint(checkpoint)!==expectedHash)throw Error('Conversation checkpoint hash mismatch');
  if(checkpoint.identity!==identity)throw Error('Conversation identity changed; explicit new task required');
  if(!Array.isArray(checkpoint.messages)||!checkpoint.messages.length)throw Error('Missing author conversation');
  if(checkpoint.status!=='submitted')throw Error('Only settled submitted checkpoints may continue');
  return checkpoint;
}
export async function restoreConversation(continuation,identity) {
  const checkpoint=JSON.parse(await readFile(resolve(continuation.directory,'conversation.json'),'utf8'));
  if(!continuation.feedback||typeof continuation.feedback!=='object')throw Error('Continuation requires appended feedback');
  if(continuation.migration){
    const m=continuation.migration;
    if(m.from_identity!==checkpoint.identity || typeof m.reason!=='string' || !m.reason.trim())throw Error('Invalid explicit conversation migration');
    return verifyCheckpoint(checkpoint,continuation.checkpoint_hash,m.from_identity);
  }
  return verifyCheckpoint(checkpoint,continuation.checkpoint_hash,identity);
}
