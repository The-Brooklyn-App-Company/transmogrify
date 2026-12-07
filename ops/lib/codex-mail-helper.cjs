'use strict';
// Steer transport only: watch, consume, native send (holder approvals: `codex queue`). Never inspect mail/history.
const fs = require('node:fs');
const path = require('node:path');
const {spawnSync} = require('node:child_process');
const crypto = require('node:crypto');
const {AppBridge} = require('./app-bridge.cjs');
const UUID = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
const TEXT_LIMIT = 24 * 1024, FILE_LIMIT = 32 * 1024;
const RING_LIMIT = 2 ** 31 - 1; // Mirrored exactly in mail_adapters.py.
const validRing = n => Number.isSafeInteger(n) && n >= 1 && n <= RING_LIMIT;
const NODE = process.env.AO_MAIL_NODE || process.execPath;
const signature = s => [s.dev,s.ino,s.size,s.mtimeMs,s.ctimeMs].join(':');
const movedSignature = s => [s.dev,s.ino,s.size,s.mtimeMs].join(':');
const emit = (event,outcome,count=0) => process.stdout.write(JSON.stringify({event,outcome,count})+'\n');
const refuse = () => emit('request','refused');
function safeJSON(file, limit) {
  const before=fs.lstatSync(file);
  if (!before.isFile() || before.size>limit) throw Error('metadata-refused');
  const fd=fs.openSync(file,fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK);
  try {
    const opened=fs.fstatSync(fd);
    if(signature(before)!==signature(opened))throw Error('metadata-changed');
    const raw=Buffer.alloc(limit+1),n=fs.readSync(fd,raw,0,raw.length,0);
    if(n>limit || signature(opened)!==signature(fs.fstatSync(fd)) || signature(opened)!==signature(fs.lstatSync(file)))throw Error('metadata-changed');
    return {value:JSON.parse(raw.subarray(0,n)),stat:opened};
  } finally {fs.closeSync(fd);}
}
function route(root) {
  const result=spawnSync('/usr/bin/python3',['-I','-c','import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("mail_lanes",run_name="__main__")',__dirname,'--root',root,'resolve','bridge-codex'],
    {stdio:['ignore','pipe','ignore'],timeout:3000,maxBuffer:16384});
  if(result.status!==0)throw Error('bridge-identity');
  const row=JSON.parse(result.stdout);
  if(row.role!=='bridge'||row.provider!=='codex'||!UUID.test(row.address))throw Error('bridge-identity');
  return row;
}
// Rebuild the only permitted nudge from the current strict routing table.
// This is a cooperative filesystem boundary, not same-UID authentication.
const TARGET = `import json,sys
from pathlib import Path
import mail_config as config
from mail_lanes import read_lanes,resolve
from mail_dispatch import command
from mail_cli import holds
root=Path(sys.argv[2]); address=sys.argv[3]; ring=int(sys.argv[4])
if str(ring)!=sys.argv[4] or not 1<=ring<=2147483647: raise ValueError('ring refused')
rows=read_lanes(config.lanes(root))
matches=[r for r in rows.values() if r['codex_address']==address]
if len(matches)!=1: raise ValueError('target missing')
route=resolve(rows,matches[0]['key'])
if route['role'] not in ('operator','oracle') or route['provider']!='codex' or route['address']!=address or holds(root,route['key'],''):
    raise ValueError('target held or inactive')
print(json.dumps({'address':address,'generation':route['generation'],'ring':ring,'text':'You have mail. Run: '+command(root,route,ring)}))`;
function target(root,address,ring) {
  if(!UUID.test(address)||!validRing(ring))throw Error('request-refused');
  const result=spawnSync('/usr/bin/python3',['-I','-c',`import sys;sys.path.insert(0,sys.argv[1]);${TARGET}`,__dirname,root,address,String(ring)],
    {stdio:['ignore','pipe','ignore'],timeout:3000,maxBuffer:32768});
  if(result.status!==0)throw Error('target-refused');
  const value=JSON.parse(result.stdout);
  if(value.address!==address||!Number.isSafeInteger(value.generation)||value.ring!==ring||typeof value.text!=='string')throw Error('target-refused');
  return value;
}
// Holder approvals: the configured bundled CLI that mail_adapters.CODEX uses for its
// existing `codex queue` calls (AO_MAIL_CODEX_CLI). Holder envelopes only.
const CODEX = process.env.AO_MAIL_CODEX_CLI || 'codex';
const APPROVAL_KEYS = 'action,created_at,date,kind,snapshot,target,text,version';
function approvalGate(root,envelope) {
  // Only the source validator may qualify this envelope. stdout and stderr are
  // discarded: the owner's words never enter helper logs.
  const source=`import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from mail_cli import approval_consume
try:
    approval_consume(Path(sys.argv[2]),json.loads(sys.stdin.buffer.read(32769)))
except Exception:
    sys.exit(2)`;
  const result=spawnSync('/usr/bin/python3',['-I','-B','-c',source,__dirname,root],
    {input:JSON.stringify(envelope),stdio:['pipe','ignore','ignore'],timeout:10000,maxBuffer:1024});
  if(result.status!==0)throw Error('approval-refused');
}
// One queued item on the target thread: `codex queue --thread ID --message TEXT`, no
// other flags (no --resume, exec, model, profile, config or auth). Exit 0 means the
// queue accepted it, not that the thread consumed it or any reviewer admitted it.
// The envelope was consumed before this runs; a timeout or nonzero exit stays unknown.
function queueApproval(address,text) {
  if(!UUID.test(address)||typeof text!=='string'||!text||text.includes('\0')||Buffer.byteLength(text)>TEXT_LIMIT)throw Error('approval-refused');
  const result=spawnSync(CODEX,['queue','--thread',address,'--message',text],{stdio:'ignore',timeout:7000,killSignal:'SIGKILL'});
  if(result.error&&result.error.code==='ENOENT'){const e=Error('queue-unavailable');e.kind='queue-unavailable';throw e;}
  if(result.error||result.status!==0){const e=Error('queue-unknown');e.kind='queue-unknown';throw e;}
}
function approvalRequest(file,stat,v,owner) {
  consume(file,stat); // one-use before any semantic check; never replayed
  const s=v.snapshot;
  if(Object.keys(v).sort().join(',')!==APPROVAL_KEYS||v.kind!=='holder-approval'||!s||typeof s!=='object'||Array.isArray(s)
    ||s.bridge!==owner.address||s.bridge_generation!==owner.generation||s.provider!=='codex'||!UUID.test(s.address)
    ||!Number.isSafeInteger(s.generation)||typeof v.text!=='string'||!v.text||v.text.includes('\0')
    ||Buffer.byteLength(v.text)>TEXT_LIMIT)throw Error('approval-refused');
  return {kind:'holder-approval',address:s.address,generation:s.generation,text:v.text,envelope:v};
}
function metadata(result) {
  const block=result&&result.content&&result.content.find(c=>c.type==='text');
  const data=JSON.parse(block.text),t=data.thread;
  // Root verified includeTurns:false. The tool may still return preview text;
  // select allowed metadata only, never retain/log preview or turn items.
  if(!t||typeof t.id!=='string')throw Error('metadata-identity');
  return {id:t.id,hostId:t.hostId,title:t.title,cwd:t.cwd,status:t.status};
}
function consume(file,stat) {
  const current=fs.lstatSync(file);
  if((!stat.isFile()&&!stat.isSymbolicLink()) || (!current.isFile()&&!current.isSymbolicLink())
    || signature(stat)!==signature(current))throw Error('request-changed');
  // Move first so a replacement at the original name is never unlinked.
  // A raced replacement stays under a scan-eligible name for the next drain.
  const moved=path.join(path.dirname(file),crypto.randomBytes(16).toString('hex')+'.json');
  fs.renameSync(file,moved);
  // Rename updates ctime on some filesystems; inode, size and mtime stay stable.
  const movedStat=fs.lstatSync(moved);
  if((!movedStat.isFile()&&!movedStat.isSymbolicLink())
    || movedSignature(stat)!==movedSignature(movedStat))throw Error('request-changed');
  fs.unlinkSync(moved);
}
function request(file,owner,root) {
  let initial;
  try {
    initial=fs.lstatSync(file);
    const {value:v,stat}=safeJSON(file,FILE_LIMIT);
    if(v&&typeof v==='object'&&!Array.isArray(v)&&v.version===2){initial=null;return approvalRequest(file,stat,v,owner);}
    if(v.version!==1||v.bridge!==owner.address||v.generation!==owner.generation||!UUID.test(v.address)||!validRing(v.ring)
      ||typeof v.text!=='string'||!v.text||v.text.includes('\0')||Buffer.byteLength(v.text)>TEXT_LIMIT)throw Error('request-refused');
    const expected=target(root,v.address,v.ring);
    if(v.text!==expected.text||Buffer.byteLength(expected.text)>TEXT_LIMIT)throw Error('request-refused');
    consume(file,stat); // consume BEFORE native call; no replay on helper restart
    return {address:expected.address,generation:expected.generation,ring:expected.ring,text:expected.text};
  } catch {
    // Dispose only the exact refused snapshot; a changed or moved file remains.
    if(initial)try {consume(file,initial);}catch{}
    throw Error('request-refused');
  }
}
async function sendRequest(root,owner,value,sender,readOwn,{verifyApproval=approvalGate,enqueue=queueApproval}={}) {
  const own=metadata(await readOwn(owner.address));
  if(own.id!==owner.address||own.hostId!=='local'||own.cwd!==owner.home)throw Error('bridge-identity');
  const now=route(root);
  if(now.address!==owner.address||now.generation!==owner.generation||now.home!==owner.home)throw Error('bridge-moved');
  if(value.kind==='holder-approval') {
    verifyApproval(root,value.envelope); // final reread immediately before the enqueue
    await enqueue(value.address,value.text); // never the native inter-thread sender
    return 'queue';
  }
  const expected=target(root,value.address,value.ring);
  if(expected.generation!==value.generation||expected.ring!==value.ring||expected.text!==value.text)throw Error('target-moved');
  await sender(expected.address,expected.text);
  return 'native';
}
async function run(root,{bridgeFactory=opts=>new AppBridge(opts),sendHook=null,queueHook=null}={}) {
  const owner=route(root);
  if(process.env.CODEX_THREAD_ID!==owner.address || !process.env.CODEX_APP_TOOLS_PIPE_PATH)throw Error('bridge-caller');
  const folderResult=spawnSync('/usr/bin/python3',['-I','-c','import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from mail_adapters import helper_folder;print(helper_folder(Path(sys.argv[2]),create=True))',__dirname,root],
    {stdio:['ignore','pipe','ignore'],timeout:3000,maxBuffer:4096});
  if(folderResult.status!==0)throw Error('folder-refused');
  const folder=folderResult.stdout.toString().trim();
  if(!path.isAbsolute(folder))throw Error('folder-refused');
  const lock=path.join(folder,'helper.lock'),heartbeat=path.join(folder,'helper.json');
  const token=crypto.randomUUID(),identity={pid:process.pid,token};
  let lockFD;
  for(let i=0;i<2;i++) {
    try {lockFD=fs.openSync(lock,fs.constants.O_WRONLY|fs.constants.O_CREAT|fs.constants.O_EXCL|fs.constants.O_NOFOLLOW,0o600);break;}
    catch(e) {
      if(e.code!=='EEXIST')throw Error('helper-lock');
      const old=safeJSON(lock,4096);
      if(!Number.isInteger(old.value.pid)||old.value.pid<1)throw Error('helper-lock');
      try {process.kill(old.value.pid,0);throw Error('helper-running');}
      catch(err) {if(err.code!=='ESRCH')throw Error('helper-running');}
      if(signature(old.stat)!==signature(fs.lstatSync(lock)))throw Error('helper-lock');
      fs.unlinkSync(lock);
    }
  }
  if(lockFD===undefined)throw Error('helper-lock');
  fs.writeFileSync(lockFD,JSON.stringify(identity));fs.fsyncSync(lockFD);fs.closeSync(lockFD);
  const bridge=bridgeFactory({callerThread:owner.address,timeoutMs:8000});
  // Capture only identity metadata from the default metadata-only preflight.
  let callerMetadata;
  const readMetadata=bridge.readThread.bind(bridge);
  bridge.readThread=async id=>{const result=await readMetadata(id);if(id===owner.address)callerMetadata=metadata(result);return result;};
  let watcher,timer,stopping=false,draining=false,scheduled=false,count=0;
  const started=new Date().toISOString();
  function ownRoute() {const now=route(root);if(now.address!==owner.address||now.generation!==owner.generation||now.home!==owner.home)throw Error('bridge-moved');}
  function beat() {
    ownRoute();
    const temp=path.join(folder,'.heartbeat-'+token);
    fs.writeFileSync(temp,JSON.stringify({pid:process.pid,bridge:owner.address,generation:owner.generation,root,started,heartbeat:new Date().toISOString()}),{flag:'wx',mode:0o600});
    fs.renameSync(temp,heartbeat);
  }
  let stoppingPromise;
  function stop() {
    if(stoppingPromise)return stoppingPromise;stopping=true;
    if(watcher)watcher.close();if(timer)clearInterval(timer);
    stoppingPromise=bridge.close();return stoppingPromise;
  }
  async function drain() {
    if(stopping||draining)return;draining=true;
    try {
      ownRoute();
      const names=fs.readdirSync(folder);if(names.length>1000)throw Error('transport-scan-limit');
      for(const name of names.filter(n=>/^[0-9a-f]{32}\.json$/.test(n)).sort()) {
        if(stopping)break;
        let value;
        try {value=request(path.join(folder,name),owner,root);}
        catch {refuse();continue;}
        try {
          const via=await sendRequest(root,owner,value,(address,text)=>sendHook?sendHook({address,text}):bridge.send(address,text),id=>bridge.readThread(id),
            {enqueue:(address,text)=>queueHook?queueHook({address,text}):queueApproval(address,text)});
          // Queue accepted is not thread consumption or reviewer admission.
          if(via==='queue')emit('codex-queue','accepted',++count);else emit('native-attempt','returned-zero',++count);
        } catch(e) {
          if(['bridge-identity','bridge-moved','metadata-identity','request-refused','approval-refused','target-moved','target-refused'].includes(e.message))refuse();
          else if(e.kind==='queue-unavailable'||e.kind==='queue-unknown')emit('codex-queue',e.kind==='queue-unavailable'?'unavailable':'unknown',++count);
          else {emit('native-attempt',e.kind==='pipe'?'pipe':e.kind==='explicit'?'explicit':'unknown',++count);if(e.kind==='pipe')await stop();}
        }
      }
    } catch {emit('helper','metadata-refused');await stop();}
    finally {draining=false;}
  }
  try {
    bridge.on('close',()=>{stop();});
    await bridge.start();
    const own=callerMetadata;
    if(own.id!==owner.address||own.hostId!=='local'||own.cwd!==owner.home)throw Error('bridge-identity');
    beat();
    watcher=fs.watch(folder,()=>{if(!scheduled){scheduled=true;setImmediate(()=>{scheduled=false;drain();});}});
    watcher.on('error',()=>{stop();});
    timer=setInterval(()=>{try{beat();}catch{stop();}},30000);
    for(const sig of ['SIGTERM','SIGINT','SIGHUP'])process.once(sig,stop);
    emit('helper','armed');await drain();
    // The bridge/FS watcher owns liveness; do not detach from its caller session.
    await new Promise(resolve=>{const interval=setInterval(()=>{if(stopping){clearInterval(interval);resolve();}},100);});
  } finally {
    await stop();
    try {const value=safeJSON(lock,4096).value;if(value.token===token){fs.unlinkSync(lock);const hb=safeJSON(heartbeat,4096).value;if(hb.pid===process.pid)fs.unlinkSync(heartbeat);}}catch{}
  }
}
async function main(argv) {
  if(argv.length!==2||argv[0]!=='--root')throw Error('usage');
  if(fs.realpathSync(process.execPath)!==fs.realpathSync(NODE))throw Error('runtime-refused');
  const root=fs.realpathSync(argv[1]);await run(root);
}
module.exports={safeJSON,metadata,target,request,sendRequest,approvalGate,queueApproval,run,main,refuse,TEXT_LIMIT,FILE_LIMIT,RING_LIMIT,CODEX};
if(require.main===module)main(process.argv.slice(2)).catch(()=>{emit('helper','refused');process.exitCode=2;});
