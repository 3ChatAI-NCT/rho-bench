import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,mkdir,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {transportPolicy} from './transport-policy.mjs';
test('operator policy affects only scoped stages, preserves explicit settings and pins bytes',async()=>{
 const root=await mkdtemp(join(tmpdir(),'rho_bench-transport-'));
 try {
  const run=join(root,'run');await mkdir(run);
  const out=join(run,'case-001','owner-0');
  assert.equal(await transportPolicy(root,out,'case-owner'),null);
  await writeFile(join(run,'.stage-transport.json'),JSON.stringify({version:1,stages:{'case-owner':{request_delivery:'nonstream'}}}));
  const value=await transportPolicy(root,out,'case-owner');
  assert.equal(value.request_delivery,'nonstream');assert.equal(value.sha256.length,64);
  assert.equal(await transportPolicy(root,out,'review'),null);
  assert.equal(await transportPolicy(root,out,'case-owner','stream'),null);
  assert.equal(await transportPolicy(root,join(root,'other','owner-0'),'case-owner'),null);
  assert.equal(await transportPolicy(run,join(root,'outside','owner-0'),'case-owner'),null);
  await writeFile(join(run,'.stage-transport.json'),JSON.stringify({version:1,stages:{'case-owner':{request_delivery:'nonstream',model:'other'}}}));
  await assert.rejects(transportPolicy(root,out,'case-owner'),/Invalid stage transport setting/);
 }finally{await rm(root,{recursive:true,force:true});}
});
