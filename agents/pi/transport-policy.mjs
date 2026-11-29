/** Operator-owned transport settings for newly started stages; no task/schema changes. */
import {readFile} from 'node:fs/promises';
import {resolve,dirname,relative,isAbsolute} from 'node:path';
import {createHash} from 'node:crypto';
export async function transportPolicy(root, output, stage, explicitDelivery) {
  if(explicitDelivery!==undefined)return null;
  root=resolve(root);let directory=resolve(output);
  const inside=relative(root,directory);
  if(inside==='..'||inside.startsWith('../')||isAbsolute(inside))return null;
  while(true) {
    const path=resolve(directory,'.stage-transport.json');let raw;
    try {raw=await readFile(path,'utf8');}catch(error){if(error.code!=='ENOENT')throw error;}
    if(raw!==undefined) {
      const policy=JSON.parse(raw);
      if(policy.version!==1||!policy.stages||Object.keys(policy).some(k=>!['version','stages'].includes(k)))throw Error('Invalid stage transport policy: '+path);
      const setting=policy.stages[stage];
      if(setting!==undefined) {
        if(!setting||Object.keys(setting).some(k=>k!=='request_delivery')||!['stream','nonstream'].includes(setting.request_delivery))throw Error('Invalid stage transport setting: '+path);
        return {request_delivery:setting.request_delivery,path,sha256:createHash('sha256').update(raw).digest('hex')};
      }
    }
    if(directory===root)return null;
    directory=dirname(directory);
  }
}
