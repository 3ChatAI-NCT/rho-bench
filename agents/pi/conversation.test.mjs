import test from 'node:test';
import assert from 'node:assert/strict';
import {fingerprint,conversationIdentity,verifyCheckpoint} from './conversation.mjs';
const spec={stage:'case-owner',model:'deepseek-flash',input:{seed:'A36'}};
const docs={source:{sha256:'abc'}};
const identity=conversationIdentity(spec,'prompt',{},docs);
const cp={identity,status:'submitted',messages:[{role:'user',content:'original'},{role:'assistant',content:'prior decision'}],artifact:{date:'2026-10-21'}};
test('restores exact author transcript and artifact',()=>assert.deepEqual(verifyCheckpoint(cp,fingerprint(cp),identity),cp));
test('rejects tampered history',()=>assert.throws(()=>verifyCheckpoint({...cp,messages:[]},fingerprint(cp),identity),/hash/));
test('rejects silently changed input, model, prompt or evidence',()=>{
 for(const id of [conversationIdentity({...spec,input:{}},'prompt',{},docs),conversationIdentity({...spec,model:'other'},'prompt',{},docs),conversationIdentity(spec,'other',{},docs),conversationIdentity(spec,'prompt',{}, {source:{sha256:'changed'}})])assert.throws(()=>verifyCheckpoint(cp,fingerprint(cp),id),/identity/);
});
test('cannot resume uncommitted turn',()=>{const partial={...cp,status:'running'};assert.throws(()=>verifyCheckpoint(partial,fingerprint(partial),identity),/settled/)});

test('explicit contract migration preserves verified history and rejects tampering',async()=>{
 const {mkdtemp,writeFile,rm}=await import('node:fs/promises');
 const {tmpdir}=await import('node:os');const {join}=await import('node:path');
 const {restoreConversation}=await import('./conversation.mjs');
 const dir=await mkdtemp(join(tmpdir(),'rho-bench-conversation-'));
 try {
  await writeFile(join(dir,'conversation.json'),JSON.stringify(cp));
  const c={directory:dir,checkpoint_hash:fingerprint(cp),feedback:{contract:'upgrade'},migration:{from_identity:identity,reason:'explicit schema upgrade'}};
  assert.deepEqual(await restoreConversation(c,'new-schema-identity'),cp);
  await assert.rejects(restoreConversation({...c,migration:{...c.migration,reason:''}},'new'),/migration/);
  await writeFile(join(dir,'conversation.json'),JSON.stringify({...cp,artifact:{changed:true}}));
  await assert.rejects(restoreConversation(c,'new'),/hash/);
 } finally {await rm(dir,{recursive:true,force:true});}
});
