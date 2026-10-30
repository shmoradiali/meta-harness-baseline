"""Real subprocess transport with fake Codex; no inference or external network calls."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import time
from unittest.mock import patch

import cli_episode
import cli_observer
import runtime
from cli_policy import FixedPolicy
from test_runtime import Folder, codex_student
from test_seed_cli import FAKE as SEED_FAKE, SEED


METER = r'''
def meter():
 import datetime
 thread='root-thread'
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 usage={'input_tokens':100,'cached_input_tokens':20,'cache_write_input_tokens':0,
        'output_tokens':30,'reasoning_output_tokens':10}
 home=pathlib.Path(os.environ['CODEX_HOME'])
 path=home/'sessions'/'2026'/'10'/'14'/'rollout-test-root-thread.jsonl'
 path.parent.mkdir(parents=True,exist_ok=True)
 rows=[{'type':'session_meta','payload':{'id':thread}},
       {'type':'turn_context','payload':{'model':'fake-codex','effort':'max'}},
       {'type':'token_usage_record','payload':{'thread_id':thread,'turn_id':'turn-1',
          'root_turn_id':'turn-1','response_id':'response-1','usage':usage}},
       {'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':usage}}}]
 with path.open('a') as stream:
  for row in rows: stream.write(json.dumps({'timestamp':stamp,**row})+'\n')
 return usage
'''

# METER for a thread that one process start after another works in: each start answers one
# response of its own and the lifetime counter grows, as Codex 0.160.0 saves them. FAKE_EFFORT:
# the turn_context's effort; FAKE_NO_ROLLOUT: the first start reports its usage live only.
RESUMED_METER = r'''
def meter():
 import datetime
 thread='root-thread';turn=db['turns'][-1]['id'];n=db['starts']
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 usage={'input_tokens':100,'cached_input_tokens':20,'cache_write_input_tokens':0,
        'output_tokens':30,'reasoning_output_tokens':10}
 if os.environ.get('FAKE_NO_ROLLOUT') and n==1:
  live={'inputTokens':100,'cachedInputTokens':20,'cacheWriteInputTokens':0,'outputTokens':30,
        'reasoningOutputTokens':10,'totalTokens':130}
  event('thread/tokenUsage/updated',turnId=turn,tokenUsage={'total':live,'last':live})
  return usage
 home=pathlib.Path(os.environ['CODEX_HOME'])
 path=home/'sessions'/'2026'/'10'/'14'/'rollout-test-root-thread.jsonl'
 path.parent.mkdir(parents=True,exist_ok=True)
 rows=[{'type':'session_meta','payload':{'id':thread}},
       {'type':'turn_context','payload':{'model':'fake-codex','effort':os.environ.get('FAKE_EFFORT','max')}},
       {'type':'token_usage_record','payload':{'thread_id':thread,'turn_id':turn,
          'root_turn_id':turn,'response_id':'response-'+str(n),'usage':usage}},
       {'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':
          {k:v*n for k,v in usage.items()}}}}]
 with path.open('a') as stream:
  for row in rows: stream.write(json.dumps({'timestamp':stamp,**row})+'\n')
 return usage
'''

FAKE_EXEC = r'''
import json,os,pathlib,sys,time
''' + METER + r'''
home=pathlib.Path(os.environ['CODEX_HOME'])
argv=sys.argv[1:]
(home/'seen-argv.json').write_text(json.dumps(argv))
text=sys.stdin.read()
print(json.dumps({'type':'thread.started','thread_id':'root-thread'}),flush=True)
print(json.dumps({'type':'turn.started'}),flush=True)
usage=meter()
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Complete proof.'}}),flush=True)
print(json.dumps({'type':'turn.completed','usage':usage}),flush=True)
if os.environ.get('FAKE_SLEEP'):time.sleep(30)
for index,arg in enumerate(argv):
 if arg in ('-o','--output-last-message'):pathlib.Path(argv[index+1]).write_text('CLI file answer')
'''

HARNESS = '''
HARNESS_API = "codex-cli-v1"
import argparse,json,pathlib,subprocess
p=argparse.ArgumentParser()
p.add_argument('--problem');p.add_argument('--output');p.add_argument('--model')
p.add_argument('--reasoning-effort');p.add_argument('--agent-threads');p.add_argument('--sub-agents')
a=p.parse_args()
{setup}
result=subprocess.run({command},input="Solve",text=True,capture_output=True)
if result.returncode: raise RuntimeError(result.stderr)
{finish}
'''

# An app-server whose root turn spawns a sub-agent (child-thread), which spawns its own
# (grand-thread, seen only in its rollout), as Codex 0.160.0 reports and saves them. The child
# also sends the client an approval request. FAKE_CHILD_MODEL/EFFORT: the sub-agents' turn_context.
FAKE_CHILD_SERVER = r'''
import datetime,json,os,pathlib,sys,threading,time
home=pathlib.Path(os.environ['CODEX_HOME'])
(home/'seen-argv.json').write_text(json.dumps(sys.argv[1:]))
lock=threading.Lock();answered=threading.Event();fixed={}
def emit(message):
 with lock: print(json.dumps(message),flush=True)
def save(name,value):
 with (home/name).open('a') as stream: stream.write(json.dumps(value)+'\n')
def rollout(thread,kind,payload):
 folder=home/'sessions'/time.strftime('%Y/%m/%d');folder.mkdir(parents=True,exist_ok=True)
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 with (folder/('rollout-test-'+thread+'.jsonl')).open('a') as stream:
  stream.write(json.dumps({'timestamp':stamp,'type':kind,'payload':payload})+'\n')
def usage(inp,cached,out,reasoning):
 return {'input_tokens':inp,'cached_input_tokens':cached,'cache_write_input_tokens':0,
         'output_tokens':out,'reasoning_output_tokens':reasoning}
def camel(u):
 return {'inputTokens':u['input_tokens'],'cachedInputTokens':u['cached_input_tokens'],
         'cacheWriteInputTokens':0,'outputTokens':u['output_tokens'],
         'reasoningOutputTokens':u['reasoning_output_tokens'],'totalTokens':u['input_tokens']+u['output_tokens']}
def saved_turn(thread,turn,amount,model,effort,parent=None):
 if parent:
  spawn={'parent_thread_id':parent,'depth':1,'agent_path':'/root/'+thread}
  rollout(thread,'session_meta',{'id':thread,'parent_thread_id':parent,
                                 'source':{'subagent':{'thread_spawn':spawn}}})
 rollout(thread,'turn_context',{'turn_id':turn,'model':model,'effort':effort})
 rollout(thread,'event_msg',{'type':'task_started','turn_id':turn})
 rollout(thread,'token_usage_record',{'thread_id':thread,'turn_id':turn,'root_turn_id':'turn-1',
                                      'response_id':thread+'-response','usage':amount})
 rollout(thread,'event_msg',{'type':'task_complete','turn_id':turn})
ROOT=usage(100,20,30,10);CHILD=usage(50,0,5,2);GRAND=usage(7,1,3,1)
def work():
 model,effort=fixed['model'],fixed['effort']
 child_model=os.environ.get('FAKE_CHILD_MODEL',model);child_effort=os.environ.get('FAKE_CHILD_EFFORT',effort)
 root={'threadId':'root-thread','turnId':'turn-1'};child={'threadId':'child-thread','turnId':'child-turn'}
 emit({'method':'turn/started','params':{'threadId':'root-thread','turn':{'id':'turn-1','status':'inProgress','items':[]}}})
 source={'subAgent':{'thread_spawn':{'parent_thread_id':'root-thread','depth':1}}}
 started=json.loads(os.environ.get('FAKE_CHILD_STARTED','{}'))  # e.g. its reasoningEffort
 emit({'method':'thread/started','params':{'thread':{'id':'child-thread','source':source,**started}}})
 spawned={'type':'subAgentActivity','kind':'started','agentThreadId':'child-thread','agentPath':'/root/helper'}
 for method in ('item/started','item/completed'):emit({'method':method,'params':{**root,'item':spawned}})
 emit({'method':'turn/started','params':{'threadId':'child-thread','turn':{'id':'child-turn','status':'inProgress','items':[]}}})
 emit({'id':'srv-1','method':'item/commandExecution/requestApproval','params':{**child,'itemId':'cmd-1','command':'true'}})
 answered.wait(10)
 saved_turn('child-thread','child-turn',CHILD,child_model,child_effort,parent='root-thread')
 saved_turn('grand-thread','grand-turn',GRAND,child_model,child_effort,parent='child-thread')
 emit({'method':'item/completed','params':{**child,'item':{'type':'agentMessage','text':'CHILD NOTES'}}})
 emit({'method':'thread/tokenUsage/updated','params':{**child,'tokenUsage':{'total':camel(CHILD),'last':camel(CHILD)}}})
 emit({'method':'turn/completed','params':{'threadId':'child-thread','turn':{'id':'child-turn','status':'completed','items':[]}}})
 emit({'method':'item/completed','params':{**root,'item':{**spawned,'kind':'completed'}}})
 saved_turn('root-thread','turn-1',ROOT,model,effort)
 emit({'method':'thread/tokenUsage/updated','params':{**root,'tokenUsage':{'total':camel(ROOT),'last':camel(ROOT)}}})
 emit({'method':'item/completed','params':{**root,'item':{'type':'agentMessage','text':'Complete proof.'}}})
 emit({'method':'turn/completed','params':{'threadId':'root-thread','turn':{'id':'turn-1','status':'completed','items':[]}}})
worker=None
for line in sys.stdin:
 m=json.loads(line);save('requests.jsonl',m)
 if 'method' not in m:
  if m.get('id')=='srv-1':answered.set()
  continue
 method,p=m['method'],m.get('params') or {}
 if method=='initialized':continue
 if method=='initialize':emit({'id':m['id'],'result':{'userAgent':'fake'}})
 elif method=='thread/start':
  fixed.update(model=p['model'],effort=p['config']['model_reasoning_effort'])
  rollout('root-thread','session_meta',{'id':'root-thread'})
  emit({'id':m['id'],'result':{'thread':{'id':'root-thread'},'model':p['model']}})
 elif method=='turn/start':
  emit({'id':m['id'],'result':{'turn':{'id':'turn-1','status':'inProgress','items':[]}}})
  worker=threading.Thread(target=work);worker.start()
 else:emit({'id':m['id'],'error':{'code':-32601,'message':'unexpected '+method}})
if worker:worker.join()
'''

# An exec whose first process meets the account's usage limit after one answered request: Codex
# reports it (turn.failed, and the rollout's task_complete) and exits by itself. Later starts
# answer normally, each in a thread of its own.
FAKE_LIMIT_EXEC = r'''
import datetime,json,os,pathlib,sys
home=pathlib.Path(os.environ['CODEX_HOME']);sys.stdin.read()
counter=home/'starts.json';n=json.loads(counter.read_text())+1 if counter.exists() else 1
counter.write_text(json.dumps(n));thread=f'thread-{n}'
usage={'input_tokens':100,'cached_input_tokens':20,'cache_write_input_tokens':0,
       'output_tokens':30,'reasoning_output_tokens':10}
print(json.dumps({'type':'thread.started','thread_id':thread}),flush=True)
print(json.dumps({'type':'turn.started'}),flush=True)
stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
path=home/'sessions'/'2026'/'10'/'14'/f'rollout-test-{thread}.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
rows=[{'type':'session_meta','payload':{'id':thread}},
      {'type':'turn_context','payload':{'model':'fake-codex','effort':'max'}},
      {'type':'token_usage_record','payload':{'thread_id':thread,'turn_id':'turn-1',
         'root_turn_id':'turn-1','response_id':f'{thread}-1','usage':usage}}]
limit={'message':"You've hit your usage limit. Try again later."}
if n==1: rows.append({'type':'event_msg','payload':{'type':'task_complete','turn_id':'turn-1','error':limit}})
with path.open('a') as stream:
 for row in rows: stream.write(json.dumps({'timestamp':stamp,**row})+'\n')
if n==1:
 print(json.dumps({'type':'turn.failed','error':limit}),flush=True);sys.exit(1)
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Complete proof.'}}),flush=True)
print(json.dumps({'type':'turn.completed','usage':usage}),flush=True)
'''

# Codex 0.160.0's messages in the order its records show them (runs/cost-opt-20261013,
# problem_19 c2, call-001): a persistent thread whose session file is written at thread/start,
# goal objects, one response per process start. FAKE_SCENARIO, for the first start only:
# stream_failure (it gives up on a stream: five reconnects, a fallback warning, the goal blocked,
# systemError, the error with willRetry false, the rollout's failed task_complete, the failed
# turn), permanent_failure (the same with badRequest), usage_limit (the goal usageLimited first),
# wait_first (the turn stays before its first response). FAKE_NO_ROLLOUT: the first start
# saves no rows for its response.
REAL_SERVER = r'''
import datetime,json,os,pathlib,sys
home=pathlib.Path(os.environ['CODEX_HOME']);scenario=os.environ.get('FAKE_SCENARIO','success')
dbpath=home/'server-state.json'
db=json.loads(dbpath.read_text()) if dbpath.exists() else {'starts':0,'turns':[],'goal':None,'responses':0}
db['starts']+=1;first=db['starts']==1
THREAD='00000000-0000-7000-8000-0000000fa11d'
rollout=home/'sessions'/'2026'/'10'/'14'/('rollout-2026-10-14T19-13-13-'+THREAD+'.jsonl')
USAGE={'input_tokens':100,'cached_input_tokens':20,'cache_write_input_tokens':0,'output_tokens':30,
       'reasoning_output_tokens':10}
FAILURES={'stream_failure':('stream disconnected before completion: An error occurred while '
                            'processing your request.','other','other','blocked'),
          'permanent_failure':('Invalid request.','badRequest','bad_request','blocked'),
          'usage_limit':("You've hit your usage limit. Try again later.",'usageLimitExceeded',
                         'usage_limit_exceeded','usageLimited')}
def save(): dbpath.write_text(json.dumps(db))
def emit(x): print(json.dumps(x),flush=True)
def note(method,**p): emit({'method':method,'params':{'threadId':THREAD,**p}})
def rows(*items):
 rollout.parent.mkdir(parents=True,exist_ok=True)
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 with rollout.open('a') as f:
  for row in items: f.write(json.dumps({'timestamp':stamp,**row})+'\n')
def goal(): return {'threadId':THREAD,'tokenBudget':None,'tokensUsed':100*db['responses'],**db['goal']}
def camel(u): return {'inputTokens':u['input_tokens'],'cachedInputTokens':u['cached_input_tokens'],
                      'cacheWriteInputTokens':0,'outputTokens':u['output_tokens'],
                      'reasoningOutputTokens':u['reasoning_output_tokens'],
                      'totalTokens':u['input_tokens']+u['output_tokens']}
def run(t):
 turn=t['id'];failing=FAILURES.get(scenario) if first else None
 rows({'type':'turn_context','payload':{'model':'fake-codex','effort':'max'}},
      {'type':'event_msg','payload':{'type':'task_started','turn_id':turn}})
 if first and scenario=='wait_first': return
 if failing and scenario=='stream_failure':
  for n in range(1,6):
   note('error',turnId=turn,willRetry=True,error={'message':'Reconnecting... %d/5'%n,
        'codexErrorInfo':{'responseStreamDisconnected':{'httpStatusCode':None}}})
  note('warning',message='Falling back from WebSockets to HTTPS transport.')
 db['responses']+=1;n=db['responses'];total={k:v*n for k,v in USAGE.items()}
 if not (first and os.environ.get('FAKE_NO_ROLLOUT')):
  rows({'type':'token_usage_record','payload':{'thread_id':THREAD,'turn_id':turn,'root_turn_id':turn,
        'response_id':'response-%d'%n,'usage':USAGE}},
       {'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':total}}})
 note('thread/tokenUsage/updated',turnId=turn,tokenUsage={'total':camel(total),'last':camel(USAGE)})
 if failing:
  message,info,saved,status=failing
  db['goal']['status']=status;save();note('thread/goal/updated',turnId=turn,goal=goal())
  note('thread/status/changed',status={'type':'systemError'})
  error={'message':message,'codexErrorInfo':info,'additionalDetails':None}
  note('error',turnId=turn,willRetry=False,error=error)
  rows({'type':'event_msg','payload':{'type':'task_complete','turn_id':turn,'last_agent_message':None,
        'error':{'message':message,'codex_error_info':saved}}})
  t.update(status='failed',error=error);save();note('turn/completed',turn=t)
  return
 db['goal']['status']='complete';save();note('thread/goal/updated',turnId=turn,goal=goal())
 final={'type':'agentMessage','id':'final-%d'%n,'phase':'final_answer','text':'Complete rigorous solution.\n'}
 note('item/completed',turnId=turn,item=final)
 rows({'type':'event_msg','payload':{'type':'task_complete','turn_id':turn,'last_agent_message':final['text']}})
 t.update(status='completed',items=[final]);save();note('turn/completed',turn=t)
pending=None
for line in sys.stdin:
 m=json.loads(line);method=m.get('method');p=m.get('params') or {}
 with (home/'requests.jsonl').open('a') as f: f.write(json.dumps(m)+'\n')
 if 'method' not in m or method=='initialized': continue
 if method=='initialize': emit({'id':m['id'],'result':{'userAgent':'fake/0.160.0'}})
 elif method in ('thread/start','thread/resume'):
  if method=='thread/start': rows({'type':'session_meta','payload':{'id':THREAD}})
  for t in db['turns']:
   if t['status']=='inProgress': t['status']='interrupted'
  save()
  thread={'id':THREAD,'status':{'type':'idle'},'model':'fake-codex','reasoningEffort':'max',
          'turns':db['turns'] if method=='thread/resume' else []}
  emit({'id':m['id'],'result':{'thread':thread,'model':p.get('model'),
        'reasoningEffort':(p.get('config') or {}).get('model_reasoning_effort')}})
  if method=='thread/start': emit({'method':'thread/started','params':{'thread':thread}})
 elif method=='thread/goal/get': emit({'id':m['id'],'result':{'goal':goal() if db['goal'] else None}})
 elif method=='thread/goal/set':
  db['goal']={**(db['goal'] or {}),**{k:v for k,v in p.items() if k in ('objective','status') and v}}
  save();emit({'id':m['id'],'result':{'goal':goal()}});note('thread/goal/updated',goal=goal())
  if p.get('status')=='active' and pending: t,pending=pending,None;run(t)
 elif method=='turn/start':
  t={'id':'turn-%d'%(len(db['turns'])+1),'status':'inProgress','items':[],'error':None}
  db['turns'].append(t);save()
  emit({'id':m['id'],'result':{'turn':dict(t)}});note('turn/started',turn=dict(t));pending=t
 else: emit({'id':m.get('id'),'error':{'code':-32601,'message':'unexpected '+str(method)}})
'''

def _replaced(text, old, new):
    assert old in text, old
    return text.replace(old, new)


# REAL_SERVER as Codex 0.160.0 really behaves (offline probe of the real binary): a new thread's
# session file appears only with its first goal/set, and thread/resume of a thread without one
# answers -32600 "no rollout found". FAKE_SCENARIO lazy_pause: the first start's first goal/set
# waits 8 s before it is applied, the window a pause can hit.
LAZY_SERVER = _replaced(REAL_SERVER,
    " elif method in ('thread/start','thread/resume'):\n"
    "  if method=='thread/start': rows({'type':'session_meta','payload':{'id':THREAD}})\n",
    " elif method=='thread/resume' and not rollout.exists():\n"
    "  emit({'id':m['id'],'error':{'code':-32600,'message':'no rollout found for thread id '+THREAD}})\n"
    " elif method in ('thread/start','thread/resume'):\n")
LAZY_SERVER = _replaced(LAZY_SERVER,
    " elif method=='thread/goal/set':\n",
    " elif method=='thread/goal/set':\n"
    "  if first and scenario=='lazy_pause' and not rollout.exists(): __import__('time').sleep(8)\n"
    "  if not rollout.exists(): rows({'type':'session_meta','payload':{'id':THREAD}})\n")

# The shipped seed, its 600 s retry wait shortened; RETRYING_SEED also retries what the seed
# calls permanent (a harness that recovers anyway).
FAST_SEED = SEED.read_text().replace('RETRY_SECONDS = 600', 'RETRY_SECONDS = 1')
RETRYING_SEED = FAST_SEED.replace('        return Stopped(message)\n    return Retryable(message)',
                                  '        return Retryable(message)\n    return Retryable(message)')

# An exec per process start, each in a thread of its own (Codex 0.160.0 exec: the turn names no
# id; the rollout does). FAKE_SCENARIO for the first start: stream_failure (one answered request,
# then reconnects, the error and turn.failed, the rollout's failed task_complete, exit 1),
# wait_first (stopped before its first response: session_meta, turn_context, task_started).
EXEC_STARTS = r'''
import datetime,json,os,pathlib,sys,time
home=pathlib.Path(os.environ['CODEX_HOME']);sys.stdin.read()
scenario=os.environ.get('FAKE_SCENARIO','success')
counter=home/'starts.json';n=json.loads(counter.read_text())+1 if counter.exists() else 1
counter.write_text(json.dumps(n));thread=f'thread-{n}';first=n==1
usage={'input_tokens':100,'cached_input_tokens':20,'cache_write_input_tokens':0,
       'output_tokens':30,'reasoning_output_tokens':10}
path=home/'sessions'/'2026'/'10'/'14'/f'rollout-test-{thread}.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
def save(*rows):
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 with path.open('a') as stream:
  for row in rows: stream.write(json.dumps({'timestamp':stamp,**row})+'\n')
def say(**event): print(json.dumps(event),flush=True)
say(type='thread.started',thread_id=thread);say(type='turn.started')
save({'type':'session_meta','payload':{'id':thread}},
     {'type':'turn_context','payload':{'model':'fake-codex','effort':'max'}},
     {'type':'event_msg','payload':{'type':'task_started','turn_id':'turn-1'}})
if first and scenario=='wait_first':
 (home/'first-in-flight').touch();time.sleep(60)
save({'type':'token_usage_record','payload':{'thread_id':thread,'turn_id':'turn-1',
        'root_turn_id':'turn-1','response_id':f'{thread}-1','usage':usage}},
     {'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':usage}}})
if first and scenario=='stream_failure':
 message='stream disconnected before completion: An error occurred while processing your request.'
 for k in range(1,6): say(type='error',message=f'Reconnecting... {k}/5 (stream disconnected)')
 save({'type':'event_msg','payload':{'type':'task_complete','turn_id':'turn-1',
       'error':{'message':message,'codex_error_info':os.environ.get('FAKE_CODE','other')}}})
 say(type='error',message=message);say(type='turn.failed',error={'message':message});sys.exit(1)
save({'type':'event_msg','payload':{'type':'task_complete','turn_id':'turn-1'}})
say(type='item.completed',item={'type':'agent_message','text':'Complete proof.'})
say(type='turn.completed',usage=usage)
'''

# An exec turn of FAKE_RESPONSES model responses (FAKE_RESUMED when it resumes the thread),
# FAKE_EVERY seconds apart, each saved as Codex 0.160.0 saves it: its request record, then its
# counter (the thread's running total and the response's own counts). One thread, which a resume
# goes on with from its last saved counter; turn.completed has the thread's total.
FAKE_LIVE_EXEC = r'''
import datetime,json,os,pathlib,sys,time
home=pathlib.Path(os.environ['CODEX_HOME']);sys.stdin.read();resume='resume' in sys.argv
thread,turn='live-thread',f'turn-{os.getpid()}'
usage={'input_tokens':100,'cached_input_tokens':20,'cache_write_input_tokens':0,
       'output_tokens':30,'reasoning_output_tokens':10}
path=home/'sessions'/'2026'/'10'/'14'/f'rollout-test-{thread}.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
total=dict.fromkeys(usage,0)
for line in path.read_text().splitlines() if resume else []:
 payload=json.loads(line)['payload']
 if payload.get('type')=='token_count': total=payload['info']['total_token_usage']
def save(*rows):
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 with path.open('a') as stream:
  for row in rows: stream.write(json.dumps({'timestamp':stamp,**row})+'\n')
def say(**event): print(json.dumps(event),flush=True)
say(type='thread.started',thread_id=thread);say(type='turn.started')
if not resume: save({'type':'session_meta','payload':{'id':thread}})
save({'type':'turn_context','payload':{'model':'fake-codex','effort':'max'}},
     {'type':'event_msg','payload':{'type':'task_started','turn_id':turn}})
for n in range(int(os.environ['FAKE_RESUMED' if resume else 'FAKE_RESPONSES'])):
 time.sleep(float(os.environ['FAKE_EVERY']))
 total={key:total[key]+usage[key] for key in usage}
 save({'type':'token_usage_record','payload':{'thread_id':thread,'turn_id':turn,'root_turn_id':turn,
       'response_id':f'{turn}-{n}','usage':usage}},
      {'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':total,
       'last_token_usage':usage}}})
save({'type':'event_msg','payload':{'type':'task_complete','turn_id':turn}})
say(type='item.completed',item={'type':'agent_message','text':'Complete proof.'})
say(type='turn.completed',usage=total)
'''
# The harness for it: a new thread, then (RESUME) a second turn that resumes it.
RESUME = ('["codex","exec","resume","--json","live-thread","-"]',
          'subprocess.run(["codex","exec","--json","-"],input="Solve",text=True,check=True,capture_output=True)')

# One exec turn of one response on live-thread (100 input tokens), or with `exec fork live-thread`
# one on a new thread forked from it (200), as Codex 0.160.0 forks: the new thread's running total
# starts at its source's last saved counter, in its counter and in turn.completed.
FAKE_FORK_EXEC = r'''
import datetime,json,os,pathlib,sys
home=pathlib.Path(os.environ['CODEX_HOME']);sys.stdin.read();fork='fork' in sys.argv
thread,turn=(f'fork-{os.getpid()}' if fork else 'live-thread'),f'turn-{os.getpid()}'
usage={'input_tokens':200 if fork else 100,'cached_input_tokens':20,'cache_write_input_tokens':0,
       'output_tokens':30,'reasoning_output_tokens':10}
folder=home/'sessions'/'2026'/'10'/'14';folder.mkdir(parents=True,exist_ok=True)
total=dict.fromkeys(usage,0)
for line in (folder/'rollout-test-live-thread.jsonl').read_text().splitlines() if fork else []:
 payload=json.loads(line)['payload']
 if payload.get('type')=='token_count': total=payload['info']['total_token_usage']
total={key:total[key]+usage[key] for key in usage}
def save(*rows):
 stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
 with (folder/f'rollout-test-{thread}.jsonl').open('a') as stream:
  for row in rows: stream.write(json.dumps({'timestamp':stamp,**row})+'\n')
def say(**event): print(json.dumps(event),flush=True)
say(type='thread.started',thread_id=thread);say(type='turn.started')
save({'type':'session_meta','payload':{'id':thread}},
     {'type':'turn_context','payload':{'model':'fake-codex','effort':'max'}},
     {'type':'event_msg','payload':{'type':'task_started','turn_id':turn}},
     {'type':'token_usage_record','payload':{'thread_id':thread,'turn_id':turn,'root_turn_id':turn,
      'response_id':f'{turn}-0','usage':usage}},
     {'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':total,
      'last_token_usage':usage}}},
     {'type':'event_msg','payload':{'type':'task_complete','turn_id':turn}})
say(type='item.completed',item={'type':'agent_message','text':'Complete proof.'})
say(type='turn.completed',usage=total)
'''

# A harness that opens a thread and closes the app-server without asking for any model work,
# then writes an answer that no model wrote.
ZERO_WORK_HARNESS = r'''
HARNESS_API = "codex-cli-v1"
import argparse,json,pathlib,subprocess
p=argparse.ArgumentParser()
for name in ('--problem','--output','--model','--reasoning-effort'): p.add_argument(name,required=True)
a=p.parse_args()
server=subprocess.Popen(['codex','app-server','--stdio'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
def send(message): server.stdin.write(json.dumps(message)+'\n'); server.stdin.flush()
def until(number):
    for line in server.stdout:
        if json.loads(line).get('id')==number: return
send({'id':1,'method':'initialize','params':{'clientInfo':{'name':'zero','version':'1'},
      'capabilities':{'experimentalApi':True}}})
until(1)
send({'method':'initialized'})
send({'id':2,'method':'thread/start','params':{'model':a.model}})
until(2)
server.stdin.close();server.wait(timeout=30)
pathlib.Path(a.output).write_text('An answer that no model wrote.')
'''

# A harness that turns sub-agents on (its own choice) and answers server requests negatively.
APP_HARNESS = r'''
HARNESS_API = "codex-cli-v1"
import argparse,json,pathlib,subprocess
p=argparse.ArgumentParser()
for name in ('--problem','--output','--model','--reasoning-effort'): p.add_argument(name,required=True)
a=p.parse_args()
server=subprocess.Popen(['codex','app-server','--stdio','-c','agents.enabled=true',
    '-c','features.multi_agent_v2.enabled=true',
    '-c','features.multi_agent_v2.max_concurrent_threads_per_session=3'],
    stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
def send(message): server.stdin.write(json.dumps(message)+'\n'); server.stdin.flush()
answer=[]
def until(check):
    for line in server.stdout:
        message=json.loads(line)
        if 'method' in message and 'id' in message:
            send({'id':message['id'],'error':{'code':-32601,'message':'Unattended client'}})
        elif check(message): return message
    raise RuntimeError('app-server ended early')
def root_done(message):
    params=message.get('params') or {}
    if params.get('threadId')!=root: return False
    item=params.get('item') or {}
    if message.get('method')=='item/completed' and item.get('type')=='agentMessage': answer.append(item['text'])
    return message.get('method')=='turn/completed'
send({'id':1,'method':'initialize','params':{'clientInfo':{'name':'child-test','version':'1'},
      'capabilities':{'experimentalApi':True}}})
until(lambda m:m.get('id')==1)
send({'method':'initialized'})
send({'id':2,'method':'thread/start','params':{'model':a.model,'config':{'agents':{'max_threads':2}}}})
root=until(lambda m:m.get('id')==2)['result']['thread']['id']
send({'id':3,'method':'turn/start','params':{'threadId':root,'input':[{'type':'text','text':'Solve'}]}})
until(root_done)
server.stdin.close();server.wait(timeout=30)
if server.returncode or not answer: raise RuntimeError('no answer')
pathlib.Path(a.output).write_text(answer[-1])
'''


class CliFolder(Folder):
    def setUp(self):
        super().setUp()
        runtime.INTERRUPT.clear()
        self.addCleanup(runtime.INTERRUPT.clear)
        resolve=cli_episode.cli_environment.resolve
        def test_resolve(model,**options):
            if model.get('model')=='fake-codex': options['allow_test_script']=True
            return resolve(model,**options)
        patched=patch.object(cli_episode.cli_environment,'resolve',side_effect=test_resolve)
        patched.start();self.addCleanup(patched.stop)


class CliEpisodeTests(CliFolder):
    def fake(self, source=FAKE_EXEC, **environment):
        executable=self.file('fake-bin/fake-codex',f'#!{sys.executable}\n'+textwrap.dedent(source))
        executable.chmod(0o755)
        model=codex_student()
        model.update(command=[str(executable)],env={'CODEX_HOME':str(self.root/'fake-auth'),**environment},
                     agent_threads=1,sub_agents=False)
        return model

    def candidate(self, command='["codex","exec","--json","-"]', setup='',
                  finish='pathlib.Path(a.output).write_text("Complete proof.")'):
        return HARNESS.format(command=command,setup=setup,finish=finish)

    def test_actual_exec_subprocess_is_observed_and_profiled(self):
        result=self.harness(self.candidate(),[self.fake(CUSTOM_PROVIDER_CREDENTIAL='private-test-value')],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['calls'],1)
        self.assertEqual(result['usage']['fake-codex']['input'],100)
        self.assertEqual(result['usage']['fake-codex']['reasoning'],10)
        observer=json.loads(self.solver('call-001','observer.json').read_text())
        self.assertFalse(observer['partial'],observer)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete proof.')
        for filename in ('launch.json','call-001/launch.json','call-001/request.json'):
            self.assertNotIn('private-test-value',self.solver(filename).read_text())
        # The candidate's own --json is not given again: Codex 0.160.0 refuses a repeated one.
        launch=json.loads(self.solver('call-001','launch.json').read_text())
        self.assertEqual(launch['command'].count('--json'),1)
        self.assertEqual(launch['route'],{'provider':'openai','openai_base_url':None,'from':'built-in'})

    def test_the_harness_gets_only_selected_public_account_metadata(self):
        selected = {'slug': 'fake-codex', 'context_window': 120000, 'max_context_window': 240000,
                    'effective_context_window_percent': 90}
        catalog = self.file('fake-auth/models_cache.json', json.dumps({'models': [
            {'slug': 'other-model', 'context_window': 999},
            {**selected, 'model_messages': {'instructions_template': 'private-account-prompt'},
             'http_headers': {'Authorization': 'private-account-secret'}}]}))
        finish = ('import os\npathlib.Path(a.output).write_text('
                  'pathlib.Path(os.environ["MH_MODEL_CATALOG"]).read_text())')
        with patch.object(runtime, 'api_catalog', return_value=catalog):
            result = self.harness(self.candidate(finish=finish), [self.fake()], sandbox=False)
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(json.loads(self.solver('proof.md').read_text()), {'models': [selected]})

    def test_a_resumed_episode_keeps_its_model_metadata_snapshot(self):
        model = self.fake()
        source = self.file('bundle/harness.py', 'HARNESS_API="codex-cli-v1"\n')
        catalog = self.file('fake-auth/models_cache.json', json.dumps({'models': [
            {'slug': 'fake-codex', 'context_window': 120000}]}))
        with patch.object(runtime, 'api_catalog', return_value=catalog):
            episode = cli_episode.CliEpisode(source, 'Problem', [model], {}, self.root / 'solver',
                sandbox_root=self.root / 'sandbox', sandbox=False)
            episode.directory.mkdir()
            episode.prepare()
            first = episode.model_catalog.read_bytes()
            catalog.write_text(json.dumps({'models': [{'slug': 'fake-codex', 'context_window': 999}]}))
            episode.prepare()
        self.assertEqual(episode.model_catalog.read_bytes(), first)
        self.assertEqual(json.loads(first)['models'][0]['context_window'], 120000)

    def test_the_transports_requests_are_kept_beside_the_work_folder(self):
        # The shim's request files name host paths (its cwd); the model's commands see the work
        # folder (as /work under work_mount), so the requests are kept beside it, writable by the
        # harness alone (review of 2026-10-21).
        finish=('import os\npathlib.Path(a.output).write_text(json.dumps({"listing":sorted(os.listdir(".")),'
                '"requests":os.environ["MH_CLI_REQUESTS"],"work":os.getcwd()}))')
        result=self.harness(self.candidate(finish=finish),[self.fake()],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        seen=json.loads(self.solver('proof.md').read_text())
        self.assertNotIn('.mh-cli-requests',seen['listing'])
        requests,work=Path(seen['requests']),Path(seen['work'])
        self.assertEqual(requests.name,'cli-requests')
        self.assertEqual(requests.parent,work.parent)  # the episode's folder, beside the work folder
        self.assertEqual(result['calls'],1)
        # An episode of an earlier build kept them in the work folder: a resume removes them.
        source=self.file('bundle/harness.py','HARNESS_API="codex-cli-v1"\n')
        episode=cli_episode.CliEpisode(source,'Problem',[codex_student()],{},self.root/'solver-002',
                                      sandbox_root=self.root/'sandbox',sandbox=False)
        episode.directory.mkdir();episode.prepare()
        old=episode.work/'.mh-cli-requests'/('0'*32)
        old.mkdir(parents=True);(old/'request.json').write_text('{"cwd":"/host/path"}')
        (episode.request_root/('1'*32)).mkdir()
        episode.prepare()
        self.assertFalse((episode.work/'.mh-cli-requests').exists())
        self.assertEqual(list(episode.request_root.iterdir()),[])
        # The model's commands are granted nothing that holds them.
        granted=[Path(key) for key in episode.base_entries() if not key.startswith(':')]
        self.assertEqual([path for path in granted if path==episode.request_root
                          or path in episode.request_root.parents],[])

    def test_a_catalog_past_the_feature_gates_is_refused_before_native_cli_launch(self):
        # model_catalog_json is the harness's, but not the tools the policy's gates decide.
        setup=('pathlib.Path("catalog.json").write_text(json.dumps({"models":[{"slug":"gpt-6.1-sol",'
               '"experimental_supported_tools":["request_user_input_async"]}]}))')
        command='["codex","exec","-c","model_catalog_json=catalog.json","--json","-"]'
        result=self.harness(self.candidate(command,setup=setup),[self.fake()],sandbox=False)
        self.assertEqual(result['status'],'candidate_error',result)
        self.assertIn('experimental_supported_tools is controlled by the launcher',result['error'])
        self.assertFalse(self.solver('call-001','launch.json').exists())  # no Codex started

    def test_candidate_model_override_is_rejected_before_native_cli_launch(self):
        result=self.harness(self.candidate('["codex","exec","--model","other","-"]'),
                            [self.fake()],sandbox=False)
        self.assertEqual(result['status'],'candidate_error',result)
        self.assertIn('fixed',result['error'])
        self.assertEqual(result['calls'],0)

    def test_uncertain_usage_cannot_be_reported_as_success(self):
        fake=FAKE_EXEC.replace('usage=meter()',"usage={'input_tokens':100,'output_tokens':30}")
        result=self.harness(self.candidate(),[self.fake(fake)],sandbox=False)
        # An uncertainty that is the evaluator's own is not the harness's failure: the answer is
        # judged, its usage kept, and its profile says the measurement is uncertain, so the
        # evaluation never counts it as a success (a pass is discarded, a wrong answer scores 0).
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['usage']['fake-codex']['input'],100)
        self.assertTrue(result['profile']['usage_may_be_missing'])

    def test_real_account_error_pauses_instead_of_becoming_retry_or_success(self):
        fake=FAKE_EXEC.replace('usage=meter()',"print(json.dumps({'type':'error','message':'usage_limit_reached'}),flush=True);time.sleep(30)\nusage=meter()")
        result=self.harness(self.candidate(),[self.fake(fake)],sandbox=False)
        self.assertEqual(result['status'],'paused',result)
        self.assertEqual(runtime.INTERRUPT.reason()['kind'],'usage_limit')

    def test_signed_out_stderr_pauses_a_still_running_cli(self):
        fake=FAKE_EXEC.replace('usage=meter()',"print('ERROR Run codex login',file=sys.stderr,flush=True);time.sleep(30)\nusage=meter()")
        result=self.harness(self.candidate(),[self.fake(fake)],sandbox=False)
        self.assertEqual(result['status'],'paused',result)
        self.assertIn('signed out',runtime.INTERRUPT.reason()['detail'])

    def test_answer_without_any_cli_call_is_rejected(self):
        source='''HARNESS_API="codex-cli-v1"
import pathlib,sys
pathlib.Path(sys.argv[sys.argv.index('--output')+1]).write_text('Invented answer')
'''
        result=self.harness(source,[self.fake()],sandbox=False)
        self.assertEqual(result['status'],'candidate_error',result)
        self.assertIn('No independently observed',result['error'])

    def test_output_and_instruction_snapshots_use_effective_cli_cwd(self):
        setup='pathlib.Path("inner").mkdir(); pathlib.Path("inner/instructions.md").write_text("Rigor")'
        command=repr(['codex','exec','-C','inner','-cmodel_instructions_file="instructions.md"','-o','answer.txt','-'])
        finish='pathlib.Path(a.output).write_text(pathlib.Path("inner/answer.txt").read_text())'
        result=self.harness(self.candidate(command,setup,finish),[self.fake()],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(self.solver('proof.md').read_text(),'CLI file answer')
        self.assertEqual(len(list(self.solver('call-001','cli-inputs').iterdir())),1)
        launch=json.loads(self.solver('call-001','launch.json').read_text())
        self.assertTrue(launch['cwd'].endswith('/work/inner'))

    def test_token_budget_stops_the_live_cli_and_retains_observed_usage(self):
        started=time.monotonic()
        result=self.harness(self.candidate(),[self.fake(FAKE_SLEEP='1')],sandbox=False,problem_token_limit=50)
        self.assertEqual(result['status'],'limit',result)
        self.assertEqual(result['limit'],'tokens')
        self.assertEqual(result['usage']['fake-codex']['input'],100)
        self.assertLess(time.monotonic()-started,10)

    # exec reports usage only when its turn ends: the evaluator reads the counters Codex saves
    # after each response meanwhile. One response of FAKE_LIVE_EXEC weighs 232 tokens.
    def live(self, **environment):
        return self.fake(FAKE_LIVE_EXEC,**{'FAKE_RESPONSES':'2','FAKE_RESUMED':'0',
                                           'FAKE_EVERY':'0.05',**environment})

    def answered(self, call):
        """The responses of a call's own (each counted once)."""
        return len(json.loads(self.solver(call,'observer.json').read_text())['threads'][0]['response_ids'])

    def test_token_limit_stops_a_long_exec_turn_mid_turn(self):
        started=time.monotonic()
        result=self.harness(self.candidate(),[self.live(FAKE_RESPONSES='40',FAKE_EVERY='0.2')],
                            sandbox=False,problem_token_limit=600)
        self.assertEqual((result['status'],result['limit']),('limit','tokens'),result)
        self.assertLess(time.monotonic()-started,6)  # the whole turn takes 8 s
        answered=self.answered('call-001')
        self.assertTrue(3<=answered<40,answered)
        # Every response the rollout holds, once: the live figures never counted more.
        self.assertEqual(result['usage']['fake-codex']['input'],100*answered)
        call=json.loads(self.solver('state.json').read_text())['calls'][0]
        usage=json.loads(self.solver('call-001','usage.json').read_text())[0]
        self.assertEqual(call['usage'],{key:value for key,value in runtime.token_breakdown(
            {'input':usage['input_tokens'],'cached':usage['cached_input_tokens'],
             'output':usage['output_tokens'],'reasoning':usage['reasoning_output_tokens']}).items()
            if key!='total'})

    def test_live_metered_exec_and_its_resume_count_each_response_once(self):
        live=[]
        poll=cli_observer.Observer.poll
        def watched(observer):
            poll(observer)
            if observer._last_published:
                live.append((observer.directory.name,observer._last_published['input']))
        with patch.object(cli_episode,'METER_SECONDS',.02),patch.object(cli_observer.Observer,'poll',watched):
            result=self.harness(self.candidate(RESUME[0],setup=RESUME[1]),
                                [self.live(FAKE_RESPONSES='3',FAKE_RESUMED='4',FAKE_EVERY='0.3')],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual([self.answered('call-001'),self.answered('call-002')],[3,4])
        # Each call's live figures grow from its own first response (the resumed one's from the
        # thread's earlier total: its turn.completed has all 7), one response at a time.
        for call,count in (('call-001',3),('call-002',4)):
            figures=sorted({value for name,value in live if name==call})
            self.assertGreater(len(figures),1,live)
            self.assertEqual(figures[0],100,live)
            self.assertTrue(set(figures)<={100*n for n in range(1,count+1)},live)
        calls=json.loads(self.solver('state.json').read_text())['calls']
        self.assertEqual([c['usage']['fresh_input'] for c in calls],[3*80,4*80])
        self.assertEqual(result['usage']['fake-codex']['input'],700)
        for call in ('call-001','call-002'):
            self.assertFalse(json.loads(self.solver(call,'observer.json').read_text())['partial'])
        self.assertTrue(result['profile']['reported_usage_reconciled'],result['profile'])
        self.assertFalse(result['profile']['usage_may_be_missing'],result['profile'])

    def test_token_limit_stops_a_resumed_exec_turn_only_for_its_own_responses(self):
        # The cap (just under 5 responses) stops the resumed turn at its third response: the
        # thread's earlier 2 responses are not spent again.
        with patch.object(cli_episode,'METER_SECONDS',.02):
            result=self.harness(self.candidate(RESUME[0],setup=RESUME[1]),
                                [self.live(FAKE_RESPONSES='2',FAKE_RESUMED='30',FAKE_EVERY='0.4')],
                                sandbox=False,problem_token_limit=5*232-50)
        self.assertEqual((result['status'],result['limit']),('limit','tokens'),result)
        answered=self.answered('call-002')
        self.assertIn(answered,(3,4))
        self.assertEqual(result['usage']['fake-codex']['input'],100*(2+answered))

    def test_an_exec_fork_counts_only_its_own_responses(self):
        # `exec fork live-thread` starts a thread whose running total goes on from its source's
        # (100 input tokens): its own response (200) alone is its spending, live and at its end.
        # Until 2026-10-21 it was metered from zero: 100+300, and its call uncertain.
        live=[]
        poll=cli_observer.Observer.poll
        def watched(observer):
            poll(observer)
            if observer._last_published:
                live.append((observer.directory.name,observer._last_published['input']))
        fork=('["codex","exec","fork","live-thread","--json","-"]',
              'subprocess.run(["codex","exec","--json","-"],input="Solve",text=True,check=True,capture_output=True)')
        with patch.object(cli_episode,'METER_SECONDS',.02),patch.object(cli_observer.Observer,'poll',watched):
            result=self.harness(self.candidate(*fork),[self.fake(FAKE_FORK_EXEC)],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['usage']['fake-codex']['input'],100+200)
        calls=json.loads(self.solver('state.json').read_text())['calls']
        self.assertEqual([c['usage']['fresh_input'] for c in calls],[100-20,200-20])
        for call in ('call-001','call-002'):
            self.assertFalse(json.loads(self.solver(call,'observer.json').read_text())['partial'])
        self.assertTrue({value for name,value in live if name=='call-002'}<={200},live)
        self.assertFalse(result['profile']['usage_may_be_missing'],result['profile'])

    def test_app_server_processes_are_not_polled(self):
        transports=[]
        poll=cli_observer.Observer.poll
        def watched(observer):
            transports.append(observer.transport);poll(observer)
        with patch.object(cli_observer.Observer,'poll',watched):
            result=self.harness(APP_HARNESS,[self.fake(FAKE_CHILD_SERVER)],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['usage']['fake-codex']['input'],100+50+7)
        self.assertEqual(transports,[])

    def test_standalone_goal_seed_uses_app_server_and_observed_rollouts(self):
        source=SEED_FAKE.replace("root = pathlib.Path(os.environ['FAKE_ROOT'])",
                                 "root = pathlib.Path(os.environ['CODEX_HOME'])")
        source=source.replace('def finish():',METER+'\ndef finish():\n meter()')
        result=self.harness(SEED.read_text(),[self.fake(source)],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete rigorous solution.\n')
        self.assertEqual(result['usage']['fake-codex']['input'],100)
        messages=[json.loads(line) for line in self.solver('call-001','rpc-input.jsonl').read_text().splitlines()]
        start=next(m['params'] for m in messages if m.get('method')=='thread/start')
        self.assertEqual(start['permissions'],runtime.BASE_PROFILE)
        self.assertEqual(start['config']['model_reasoning_effort'],'max')
        self.assertFalse(start['config']['features']['multi_agent'])
        # The seed sets no compaction: its thread gets the model's compact_tokens, as forwarded.
        self.assertEqual(start['config']['model_auto_compact_token_limit'],150000)
        # Nor the run's other -c defaults: in the thread's config, and after `app-server` on the
        # command line, where Codex keeps them (before it, it dropped them).
        self.assertEqual((start['config']['model_reasoning_summary'],start['config']['web_search'],
                          start['config']['personality'],start['config']['tools']['update_plan']['enabled']),
                         ('auto','live','none',False))
        launch=json.loads(self.solver('call-001','launch.json').read_text())['command']
        self.assertLess(launch.index('app-server'),launch.index('-c'))
        self.assertIn('model_reasoning_summary="auto"',launch)
        self.assertEqual(json.loads(self.solver('call-001','process.json').read_text())['returncode'],0)

    def seed_fake(self, meter=RESUMED_METER):
        source=SEED_FAKE.replace("root = pathlib.Path(os.environ['FAKE_ROOT'])",
                                 "root = pathlib.Path(os.environ['CODEX_HOME'])")
        return source.replace('def finish():',meter+'\ndef finish():\n meter()')

    def pause_when(self, ready):
        """Request the run's pause once ready(work, home) holds (at the latest after 10 s)."""
        import threading
        saved={}
        def watch():
            deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                try:
                    state=json.loads(self.solver('state.json').read_text())
                    work=Path(state['work']);home=work.parent/'codex-home'
                    if ready(work,home):
                        saved.update(work=work,home=home)
                        break
                except (OSError,ValueError,KeyError): pass
                time.sleep(.02)
            runtime.INTERRUPT.request('user','Offline pause/resume regression')
        worker=threading.Thread(target=watch);worker.start()
        return worker,saved

    def paused_then_resumed(self, model, ready, between=None, **second):
        """A paused first run, then Continue (resume=True) with the fake's environment updated;
        between(saved) runs while the episode is paused."""
        worker,saved=self.pause_when(ready)
        first=self.harness(SEED.read_text(),[model],sandbox=False)
        worker.join(2)
        self.assertEqual(first['status'],'paused',first)
        self.assertTrue(saved)
        if between: between(saved)
        pause=runtime.INTERRUPT.reason()
        runtime.INTERRUPT.clear()
        model['env'].update(second)
        return saved,pause,self.harness(SEED.read_text(),[model],sandbox=False,resume=True)

    @staticmethod
    def turn_in_flight(work, home):
        # (the goal seed's checkpoint is beside its output, in the harness-only folder io/)
        return bool(list(home.glob('sessions/*/*/*/*.jsonl'))) and (work.parent/'io'/'ANSWER.md.state.json').exists()

    def test_episode_pause_resume_reuses_private_home_and_counts_only_new_responses(self):
        model=self.fake(self.seed_fake(),FAKE_SCENARIO='wait')
        def kept(saved):
            self.assertTrue(saved['home'].is_dir())
            self.assertEqual(json.loads((saved['work'].parent/'io'/'ANSWER.md.state.json').read_text())['thread_id'],
                             'root-thread')
        saved,pause,second=self.paused_then_resumed(model,self.turn_in_flight,kept,FAKE_SCENARIO='success')
        # The resumed run counts: the pause cut call-001 short, and its rollout accounts for
        # every response up to the stop; each call's own response counts once.
        self.assertEqual(second['status'],'ok',second)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete rigorous solution.\n')
        self.assertEqual(second['calls'],2)
        self.assertEqual(second['usage']['fake-codex']['input'],200)
        self.assertEqual(second['resumed'],[{key:pause[key] for key in ('kind','detail','at')}])
        profile=second['profile']
        self.assertTrue(profile['ok'] and profile['complete'] and profile['reported_usage_reconciled'],profile)
        self.assertFalse(profile['usage_may_be_missing'],profile)  # the YAML's measurement_valid
        self.assertEqual((profile['pause_stopped_calls'],profile['requests']),(1,2))
        self.assertIn("Stopped by the run's pause: call-001.",self.solver('token_profile.md').read_text())
        first_call=json.loads(self.solver('call-001','observer.json').read_text())
        self.assertEqual((first_call['partial'],first_call['errors']),(False,[]),first_call)
        self.assertEqual({key:first_call['stopped_by_pause'][key] for key in ('kind','detail','at')},
                         {key:pause[key] for key in ('kind','detail','at')})
        self.assertIn('root-thread: unfinished turn may have unreported usage',first_call['stop_effects'])
        self.assertTrue(any(effect.startswith('CLI exited with code') for effect in first_call['stop_effects']))
        self.assertEqual(json.loads(self.solver('call-001','error.json').read_text())['type'],'Interruption')
        state=json.loads(self.solver('state.json').read_text())
        self.assertEqual([(c['dir'],c['state'],(c.get('stopped_by_pause') or {}).get('kind')) for c in state['calls']],
                         [('call-001','paused','user'),('call-002','done',None)])
        self.assertEqual([c['usage']['fresh_input'] for c in state['calls']],[80,80])
        second_requests=[json.loads(line) for line in self.solver('call-002','rpc-input.jsonl').read_text().splitlines()]
        opened=next(m for m in second_requests if m.get('method') in ('thread/start','thread/resume'))
        self.assertEqual(opened['method'],'thread/resume')
        self.assertEqual(opened['params']['threadId'],'root-thread')
        self.assertEqual(opened['params']['model'],'fake-codex')
        self.assertEqual(opened['params']['config']['model_reasoning_effort'],'max')
        self.assertEqual(opened['params']['config']['model_auto_compact_token_limit'],150000)
        self.assertEqual(opened['params']['config']['model_reasoning_summary'],'auto')
        self.assertEqual(Path(state['work']),saved['work'])
        ids=[]
        for call in ('call-001','call-002'):
            report=json.loads(self.solver(call,'observer.json').read_text())
            ids += [identity for item in report['threads'] for identity in item['response_ids']]
        self.assertEqual(sorted(ids),['response-1','response-2'])

    def test_pause_after_the_goal_completed_reopens_the_thread_without_model_work(self):
        # The seed's lost-completion path: the pause stops the process after the goal and its
        # turn completed (the final notifications never came). Continue reopens the thread and
        # reads the answer: a process with no model-work request and a certain zero.
        source=self.seed_fake().replace("if scenario=='lost_final' and db['starts']==1: sys.exit(8)",
            "if scenario=='lost_final' and db['starts']==1: __import__('time').sleep(60)")
        self.assertIn("__import__('time').sleep(60)",source)
        model=self.fake(source,FAKE_SCENARIO='lost_final')
        def completed(work, home):
            goal=json.loads((home/'server-state.json').read_text()).get('goal') or {}
            return goal.get('status')=='complete'
        _,_,second=self.paused_then_resumed(model,completed)
        self.assertEqual(second['status'],'ok',second)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete rigorous solution.\n')
        self.assertEqual(second['usage']['fake-codex']['input'],100)
        methods=[json.loads(line).get('method') for line in
                 self.solver('call-002','rpc-input.jsonl').read_text().splitlines()]
        self.assertNotIn('turn/start',methods)
        self.assertIn('thread/resume',methods)
        reopened=json.loads(self.solver('call-002','observer.json').read_text())
        self.assertEqual((reopened['partial'],reopened['model_work'],reopened['errors']),(False,False,[]))
        self.assertNotIn('stopped_by_pause',reopened)
        profile=second['profile']
        self.assertFalse(profile['usage_may_be_missing'],profile)
        self.assertEqual(profile['pause_stopped_calls'],1)

    def test_resumed_run_still_fails_for_a_partial_the_pause_does_not_explain(self):
        model=self.fake(self.seed_fake(),FAKE_SCENARIO='wait')
        _,_,second=self.paused_then_resumed(model,self.turn_in_flight,FAKE_SCENARIO='success',
                                            FAKE_EFFORT='low')
        self.assertEqual(second['status'],'candidate_error',second)
        self.assertIn('usage coverage is incomplete',second['error'])
        self.assertEqual(second['usage']['fake-codex']['input'],200)  # all usage is kept
        self.assertTrue(second['profile']['usage_may_be_missing'])
        first_call=json.loads(self.solver('call-001','observer.json').read_text())
        self.assertFalse(first_call['partial'],first_call)
        resumed=json.loads(self.solver('call-002','observer.json').read_text())
        self.assertIn('root-thread: observed effort differs from fixed effort',resumed['errors'])

    def test_pause_stopped_call_without_rollout_coverage_fails_closed(self):
        model=self.fake(self.seed_fake(),FAKE_SCENARIO='wait',FAKE_NO_ROLLOUT='1')
        def reported(work, home):
            return 'thread/tokenUsage/updated' in self.solver('call-001','raw-events.jsonl').read_text()
        _,_,second=self.paused_then_resumed(model,reported,FAKE_SCENARIO='success')
        self.assertEqual(second['status'],'candidate_error',second)
        self.assertIn('usage coverage is incomplete',second['error'])
        first_call=json.loads(self.solver('call-001','observer.json').read_text())
        self.assertTrue(first_call['partial'])
        self.assertEqual(first_call['stopped_by_pause']['kind'],'user')
        self.assertIn('root-thread: no request-level rollout coverage',first_call['errors'])
        self.assertGreaterEqual(second['usage']['fake-codex']['input'],100)  # observed usage kept
        self.assertTrue(second['profile']['usage_may_be_missing'])
        self.assertEqual(second['profile']['pause_stopped_calls'],0)

    def test_usage_limit_pause_resumes_into_a_counted_run(self):
        # The account's refusal caused the pause and generated nothing: after Continue the
        # refused call counts as stopped by that pause, with its answered request counted once.
        model=self.fake(FAKE_LIMIT_EXEC)
        first=self.harness(self.candidate(),[model],sandbox=False)
        self.assertEqual(first['status'],'paused',first)
        self.assertEqual(runtime.INTERRUPT.reason()['kind'],'usage_limit')
        runtime.INTERRUPT.clear()
        second=self.harness(self.candidate(),[model],sandbox=False,resume=True)
        self.assertEqual(second['status'],'ok',second)
        self.assertEqual(second['usage']['fake-codex']['input'],200)
        refused=json.loads(self.solver('call-001','observer.json').read_text())
        self.assertEqual((refused['partial'],refused['errors']),(False,[]),refused)
        self.assertEqual(refused['stopped_by_pause']['kind'],'usage_limit')
        self.assertIn("exec: the account refused the request (You've hit your usage limit. Try "
                      "again later.)",refused['stop_effects'])
        # Exit code 1 when it ended by itself first, -9 when the pause stopped it first.
        self.assertTrue([e for e in refused['stop_effects'] if e.startswith('CLI exited with code')])
        profile=second['profile']
        self.assertFalse(profile['usage_may_be_missing'],profile)
        self.assertEqual((profile['pause_stopped_calls'],profile['requests']),(1,2))

    def observed(self, call):
        return json.loads(self.solver(call,'observer.json').read_text())

    @staticmethod
    def measurement_valid(profile):  # workflow.costopt-top10.yaml's rule
        return bool(profile.get('ok') and profile.get('complete')
                    and profile.get('reported_usage_reconciled')
                    and not profile.get('usage_may_be_missing'))

    def test_turn_codex_gave_up_on_then_the_seed_retried_counts_once(self):
        # The real sequence; the seed retries the same thread (its wait shortened) and completes.
        self.assertNotEqual(FAST_SEED,SEED.read_text())
        result=self.harness(FAST_SEED,[self.fake(REAL_SERVER,FAKE_SCENARIO='stream_failure')],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete rigorous solution.\n')
        self.assertEqual(result['calls'],2)
        self.assertEqual(result['usage']['fake-codex']['input'],200)  # response-1 and response-2, once
        failed,resumed=self.observed('call-001'),self.observed('call-002')
        self.assertEqual((failed['partial'],failed['errors']),(False,[]),failed)
        self.assertEqual([(f['turn'],f['message'].split(':')[0]) for f in failed['provider_failures']],
                         [('turn-1','stream disconnected before completion')])
        self.assertIn('00000000-0000-7000-8000-0000000fa11d: turn did not complete successfully',
                      failed['provider_effects'])
        self.assertEqual(len(failed['retries']),5)
        self.assertEqual((resumed['partial'],resumed['provider_failures']),(False,[]))
        ids=sorted(i for call in (failed,resumed) for t in call['threads'] for i in t['response_ids'])
        self.assertEqual(ids,['response-1','response-2'])
        profile=result['profile']
        self.assertTrue(self.measurement_valid(profile),profile)
        self.assertEqual((profile['provider_failed_turns'],profile['retries'],profile['requests'],
                          profile['pause_stopped_calls']),(1,5,2,0))
        page=self.solver('token_profile.md').read_text()
        self.assertIn('Turns Codex gave up on for a transient provider error: call-001: '
                      '00000000-0000-7000-8000-0000000fa11d/turn-1.',page)

    def test_a_failed_turn_the_rule_calls_permanent_or_uncovered_still_fails_the_run(self):
        self.assertNotEqual(RETRYING_SEED,FAST_SEED)
        for number,(source,environment,error) in enumerate((
                (RETRYING_SEED,{'FAKE_SCENARIO':'permanent_failure'},
                 '00000000-0000-7000-8000-0000000fa11d: turn did not complete successfully'),
                (FAST_SEED,{'FAKE_SCENARIO':'stream_failure','FAKE_NO_ROLLOUT':'1'},
                 '00000000-0000-7000-8000-0000000fa11d: live usage exceeds persisted request coverage')),1):
            with self.subTest(environment=environment):
                name=f'solver-{number:03d}'
                result=self.harness(source,[self.fake(REAL_SERVER,**environment)],sandbox=False,name=name)
                # A turn the provider refused for good may be the harness's request: its failure.
                # So is a gap in the records with a failed turn Codex names only "other" (this
                # fake's stream failure; the real Codex names one responseStreamDisconnected, a
                # provider code, and then the answer is judged: see
                # test_a_record_gap_with_a_transient_codex_does_not_name_stays_the_harnesss).
                self.assertEqual(result['status'],'candidate_error',result)
                self.assertIn('usage coverage is incomplete',result['error'])
                self.assertEqual(result['calls'],2)  # the harness recovered all the same
                self.assertGreaterEqual(result['usage']['fake-codex']['input'],200)  # all usage kept
                self.assertTrue(result['profile']['usage_may_be_missing'])
                self.assertEqual(result['profile']['provider_failed_turns'],0)
                failed=json.loads(self.solver('call-001','observer.json',name=name).read_text())
                self.assertTrue(failed['partial'])
                self.assertIn(error,failed['errors'])

    def test_exec_turn_codex_gave_up_on_then_the_harness_retried_counts(self):
        setup="first=subprocess.run(['codex','exec','--json','-'],input='Solve',text=True,capture_output=True)"
        result=self.harness(self.candidate(setup=setup),[self.fake(EXEC_STARTS,FAKE_SCENARIO='stream_failure')],
                            sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['usage']['fake-codex']['input'],200)
        failed=self.observed('call-001')
        self.assertEqual((failed['partial'],failed['errors']),(False,[]),failed)
        self.assertEqual([(f['thread'],f['turn']) for f in failed['provider_failures']],[('thread-1','turn-1')])
        self.assertIn('CLI exited with code 1; server usage may be unreported',failed['provider_effects'])
        state=json.loads(self.solver('state.json').read_text())
        self.assertEqual([c['state'] for c in state['calls']],['failed','done'])
        profile=result['profile']
        self.assertTrue(self.measurement_valid(profile),profile)
        self.assertEqual((profile['provider_failed_turns'],profile['retries']),(1,5))

    def test_a_harness_that_recovers_from_a_provider_failure_and_then_fails_is_not_discarded(self):
        # Real transport, the exec stand-in: its first start fails with a code Codex names as the
        # provider's (server_overloaded in the session file), the next one completes.
        fake=lambda: self.fake(EXEC_STARTS,FAKE_SCENARIO='stream_failure',FAKE_CODE='server_overloaded')  # noqa: E731
        failed=self.harness(self.candidate(),[fake()],sandbox=False)
        self.assertEqual(failed['status'],'discarded',failed)  # the run ended in it
        self.assertEqual(self.observed('call-001')['provider_failures'][0]['codes'],['serverOverloaded'])
        # Each episode has a Codex home of its own: here too the first start fails.
        setup="first=subprocess.run(['codex','exec','--json','-'],input='Solve',text=True,capture_output=True)"
        result=self.harness(self.candidate(setup=setup,finish='raise RuntimeError("nothing worth returning")'),
                            [fake()],sandbox=False,name='solver-002')
        self.assertEqual(result['status'],'candidate_error',result)
        self.assertIn('nothing worth returning',result['error'])
        later=json.loads(self.solver('call-002','observer.json',name='solver-002').read_text())
        self.assertIsNotNone(later['last_completed_at'])

    def test_usage_limit_pause_then_continue_resets_the_usage_limited_goal(self):
        # Codex 0.160.0 saves the goal as usageLimited; Continue resumes the thread, and the
        # shipped seed resets the goal with a new turn instead of stopping.
        model=self.fake(REAL_SERVER,FAKE_SCENARIO='usage_limit')
        first=self.harness(SEED.read_text(),[model],sandbox=False)
        self.assertEqual(first['status'],'paused',first)
        self.assertEqual(runtime.INTERRUPT.reason()['kind'],'usage_limit')
        runtime.INTERRUPT.clear()
        model['env'].update(FAKE_SCENARIO='success')
        second=self.harness(SEED.read_text(),[model],sandbox=False,resume=True)
        self.assertEqual(second['status'],'ok',second)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete rigorous solution.\n')
        methods=[json.loads(line).get('method') for line in
                 self.solver('call-002','rpc-input.jsonl').read_text().splitlines()]
        self.assertEqual([m for m in methods if m],['initialize','initialized','thread/resume',
            'thread/goal/get','thread/goal/set','turn/start','thread/goal/set'])
        limited=self.observed('call-001')
        self.assertEqual((limited['partial'],limited['stopped_by_pause']['kind']),(False,'usage_limit'))
        self.assertTrue(self.measurement_valid(second['profile']),second['profile'])
        self.assertEqual(second['usage']['fake-codex']['input'],200)

    def test_pause_before_the_first_response_then_continue_counts(self):
        # The session file exists from thread/start; Codex saves its first counter only with the
        # first response. A resumed thread then starts from a certain zero.
        model=self.fake(REAL_SERVER,FAKE_SCENARIO='wait_first')
        def started(work,home):
            return (work.parent/'io'/'ANSWER.md.state.json').exists() and '"task_started"' in ''.join(
                path.read_text() for path in home.glob('sessions/*/*/*/*.jsonl'))
        _,pause,second=self.paused_then_resumed(model,started,FAKE_SCENARIO='success')
        self.assertEqual(second['status'],'ok',second)
        self.assertEqual(second['usage']['fake-codex']['input'],100)
        stopped,resumed=self.observed('call-001'),self.observed('call-002')
        self.assertEqual((stopped['partial'],stopped['stopped_by_pause']['kind']),(False,'user'))
        self.assertEqual((resumed['partial'],resumed['errors']),(False,[]),resumed)
        profile=second['profile']
        self.assertTrue(self.measurement_valid(profile),profile)
        self.assertEqual((profile['pause_stopped_calls'],profile['requests']),(1,1))

    def test_pause_before_codex_writes_a_new_threads_session_file_then_continue_counts(self):
        # A pause between thread/start and the first goal/set leaves a thread Codex never wrote
        # and that spent nothing: the seed keeps its id out of the checkpoint, the stopped call
        # is a certain zero, and Continue opens a new thread instead of a failing resume.
        model=self.fake(LAZY_SERVER,FAKE_SCENARIO='lazy_pause')
        def before_file(work,home):
            requests=home/'requests.jsonl'
            return (requests.exists() and 'thread/goal/set' in requests.read_text()
                    and not list(home.glob('sessions/*/*/*/*.jsonl')))
        _,pause,second=self.paused_then_resumed(model,before_file,FAKE_SCENARIO='success')
        self.assertEqual(second['status'],'ok',second)
        stopped,resumed=self.observed('call-001'),self.observed('call-002')
        self.assertEqual((stopped['partial'],stopped['errors']),(False,[]),stopped)
        self.assertEqual((resumed['partial'],resumed['errors']),(False,[]),resumed)
        sent=[json.loads(line) for line in self.solver('call-002','rpc-input.jsonl').read_text().splitlines()]
        self.assertEqual([m['method'] for m in sent if m.get('method') in ('thread/start','thread/resume')],
                         ['thread/start'])
        self.assertTrue(self.measurement_valid(second['profile']),second['profile'])

    def test_pause_before_codex_writes_a_new_threads_session_file_then_a_new_thread_counts(self):
        # As the real Codex does, the next start's thread/start gives a new id (round 2 of
        # cost-opt-top8-20261015: 02_steiner_lower-c1, 15-c2, 17-c3): no session file ever covers
        # the stopped thread, whose certified observer saw no model work and no response. It is a
        # certain zero, so the run's measurement stays valid (not the 10M cap).
        server=_replaced(LAZY_SERVER,"THREAD='00000000-0000-7000-8000-0000000fa11d'\n",
            "THREAD='00000000-0000-7000-8000-0000000fa11d' if first else "
            "'00000000-0000-7000-8000-0000000fa11e'\n")
        model=self.fake(server,FAKE_SCENARIO='lazy_pause')
        def before_file(work,home):
            requests=home/'requests.jsonl'
            return (requests.exists() and 'thread/goal/set' in requests.read_text()
                    and not list(home.glob('sessions/*/*/*/*.jsonl')))
        _,_,second=self.paused_then_resumed(model,before_file,FAKE_SCENARIO='success')
        self.assertEqual(second['status'],'ok',second)
        stopped=self.observed('call-001')
        self.assertEqual((stopped['partial'],stopped['model_work'],
                          stopped['threads'][0]['response_ids']),(False,False,[]),stopped)
        self.assertNotIn('fa11d',''.join(path.name for path in self.root.rglob('rollout*.jsonl')))
        profile=json.loads(self.solver('token_profile.json').read_text())
        rows={row['call']:row for row in profile['calls']}
        stopped_row=rows['call-001/00000000-0000-7000-8000-0000000fa11d']
        self.assertEqual((stopped_row['source'],stopped_row['tokens']['weighted']),('none',0.0))
        self.assertEqual(rows['call-002/00000000-0000-7000-8000-0000000fa11e']['source'],'rollout')
        self.assertTrue(self.measurement_valid(second['profile']),second['profile'])
        self.assertEqual(second['profile']['pause_stopped_calls'],1)

    def test_exec_pause_before_the_first_response_then_continue_counts(self):
        # Each exec has a thread of its own: the paused one's session file holds no request.
        model=self.fake(EXEC_STARTS,FAKE_SCENARIO='wait_first')
        worker,_=self.pause_when(lambda work,home:(home/'first-in-flight').exists())
        first=self.harness(self.candidate(),[model],sandbox=False)
        worker.join(2)
        self.assertEqual(first['status'],'paused',first)
        runtime.INTERRUPT.clear()
        second=self.harness(self.candidate(),[model],sandbox=False,resume=True)
        self.assertEqual(second['status'],'ok',second)
        profile=second['profile']
        self.assertTrue(self.measurement_valid(profile),profile)
        self.assertEqual((profile['sources'],profile['requests'],profile['pause_stopped_calls']),
                         ({'rollout':2},1,1))

    def test_sub_agent_reporting_another_effort_stops_its_cli_at_once(self):
        started=time.monotonic()
        result=self.harness(APP_HARNESS,[self.fake(FAKE_CHILD_SERVER,
            FAKE_CHILD_STARTED=json.dumps({'parentThreadId':'root-thread','reasoningEffort':'low'}))],
            sandbox=False)
        self.assertEqual(result['status'],'candidate_error',result)
        mismatch="child-thread: sub-agent reported reasoningEffort 'low', not the fixed 'max'"
        self.assertIn(mismatch,result['error'])
        self.assertLess(time.monotonic()-started,8)  # the fake would wait 10 s for an answer
        report=self.observed('call-001')
        self.assertTrue(report['partial'])
        self.assertIn(mismatch,report['errors'])
        # Stopped before the child's approval request and its turn: nothing reached the server.
        forwarded=[json.loads(line) for line in self.solver('call-001','rpc-input.jsonl').read_text().splitlines()]
        self.assertFalse([m for m in forwarded if m.get('id')=='srv-1'])
        self.assertFalse(self.solver('call-001','threads','child-thread','rollout.jsonl').exists())

    def test_certain_zero_calls_alone_cannot_make_a_run_count(self):
        result=self.harness(ZERO_WORK_HARNESS,[self.fake(FAKE_CHILD_SERVER)],sandbox=False)
        self.assertEqual(result['status'],'candidate_error',result)
        self.assertIn('No independently observed paid Codex CLI call',result['error'])
        report=json.loads(self.solver('call-001','observer.json').read_text())
        self.assertEqual((report['partial'],report['model_work']),(False,False))

    def test_harness_chosen_sub_agents_are_metered_with_their_root(self):
        result=self.harness(APP_HARNESS,[self.fake(FAKE_CHILD_SERVER)],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['calls'],1)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete proof.')
        # Root, its sub-agent (notified) and the sub-agent's own sub-agent (rollout only).
        self.assertEqual(result['usage']['fake-codex']['input'],100+50+7)
        self.assertEqual(result['usage']['fake-codex']['reasoning'],10+2+1)
        observer=json.loads(self.solver('call-001','observer.json').read_text())
        self.assertFalse(observer['partial'],observer)
        self.assertFalse(result['profile']['usage_may_be_missing'],result['profile'])
        self.assertEqual(result['profile']['requests'],3)
        parents={thread['id']:thread['parent'] for thread in observer['threads']}
        self.assertEqual(parents,{'root-thread':None,'child-thread':'root-thread',
                                  'grand-thread':'child-thread'})
        # The child's approval request reached the candidate, whose refusal reached the server.
        requests=[json.loads(line) for line in self.solver('call-001','rpc-input.jsonl').read_text().splitlines()]
        self.assertIn({'id':'srv-1','error':{'code':-32601,'message':'Unattended client'}},requests)
        # The run's defaults come first, the candidate's own choices after them, pins last.
        argv=json.loads(self.solver('call-001','launch.json').read_text())['command']
        values=[argv[i+1] for i,arg in enumerate(argv) if arg=='-c']
        self.assertLess(argv.index('agents.enabled=false'),argv.index('agents.enabled=true'))
        self.assertEqual([v for v in values if v.startswith('agents.enabled=')],
                         ['agents.enabled=false','agents.enabled=true'])
        self.assertEqual([v for v in values if v.startswith('features.multi_agent_v2.max_concurrent')][-1],
                         'features.multi_agent_v2.max_concurrent_threads_per_session=3')
        for pin in ('agents.default_subagent_model="fake-codex"',
                    'agents.default_subagent_reasoning_effort="max"','features.multi_agent=false',
                    'features.multi_agent_v2.expose_spawn_agent_model_overrides=false'):
            self.assertGreater(len(values)-values[::-1].index(pin),values.index('agents.enabled=true'))
        self.assertFalse(any(v.startswith('agents.expose_spawn') for v in values))
        start=next(m['params'] for m in requests if m.get('method')=='thread/start')
        self.assertEqual(start['config']['agents'],{'enabled':True,'max_threads':2,
            'default_subagent_reasoning_effort':'max','default_subagent_model':'fake-codex'})
        self.assertEqual(start['config']['features']['multi_agent_v2'],{'enabled':True,
            'max_concurrent_threads_per_session':3,'expose_spawn_agent_model_overrides':False})
        self.assertFalse(start['config']['features']['multi_agent'])
        request=json.loads(self.solver('call-001','request.json').read_text())
        self.assertEqual(request['fixed_parameters'],{'model':'fake-codex','reasoning_effort':'max'})
        self.assertEqual(request['agent_settings'],{'agents.enabled':True,
            'features.multi_agent_v2.enabled':True,
            'features.multi_agent_v2.max_concurrent_threads_per_session':3})

    def test_sub_agent_with_another_model_or_effort_still_fails_the_run(self):
        for number,(name,value,error) in enumerate((
                ('FAKE_CHILD_EFFORT','low','child-thread: observed effort differs from fixed effort'),
                ('FAKE_CHILD_MODEL','other','child-thread: observed model differs from fixed model')),2):
            with self.subTest(name=name):
                result=self.harness(APP_HARNESS,[self.fake(FAKE_CHILD_SERVER,**{name:value})],
                                    sandbox=False,name=f'solver-{number:03d}')
                self.assertEqual(result['status'],'candidate_error',result)
                self.assertIn('usage coverage is incomplete',result['error'])
                self.assertEqual(result['usage']['fake-codex']['input'],157)  # all usage is kept
                observer=json.loads(self.solver('call-001','observer.json',
                                                name=f'solver-{number:03d}').read_text())
                self.assertTrue(observer['partial'])
                self.assertIn(error,observer['errors'])

    def native_sandbox(self):
        """Skip unless `codex sandbox` works here; the test's folder moves to runs/, which unlike
        /private/tmp is not implicitly writable on macOS."""
        if not runtime.sandbox_available():self.skipTest('Codex sandbox unavailable')
        native=cli_episode.cli_environment.resolve({'command':['codex']})
        preflight=subprocess.run([*native.command,'sandbox','--','/usr/bin/true'],
                                  capture_output=True,text=True)
        if preflight.returncode and 'sandbox_apply: Operation not permitted' in preflight.stderr:
            self.skipTest('Enclosing managed sandbox denies native sandbox_apply (exit '+str(preflight.returncode)+')')
        self.assertEqual(preflight.returncode,0,preflight.stderr)
        import tempfile
        runs=runtime.ROOT/'runs';runs.mkdir(exist_ok=True)
        own=Path(tempfile.mkdtemp(prefix='test-cli-episode-',dir=runs)).resolve()
        self.addCleanup(shutil.rmtree,own,True)
        self.root=own

    def test_a_child_may_write_to_the_stdout_it_inherited(self):
        # The control channel (ready, done) is a copy of the harness's stdout that no child
        # inherits, and fd 1 is stderr: what a program the harness starts writes to the stdout it
        # inherited, or the harness itself to fd 1, lands in harness.log. Until 2026-10-22 it
        # broke the protocol, and the run failed.
        setup=('import os\nsubprocess.run(["sh","-c","echo child-wrote-to-stdout"],check=True)\n'
               'os.write(1,b"harness-wrote-to-fd-1\\n")\nprint("harness-printed")')
        result=self.harness(self.candidate(setup=setup),[self.fake()],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(self.solver('proof.md').read_text(),'Complete proof.')
        log=self.solver('harness.log').read_text()
        for text in ('child-wrote-to-stdout','harness-wrote-to-fd-1','harness-printed'):
            self.assertIn(text,log)

    def tool_root(self):
        """A models.<base>.tool_roots folder whose bin/ holds mh-test-tool."""
        tool=self.file('toolchain/bin/mh-test-tool','#!/bin/sh\necho toolchain-ran\n')
        tool.chmod(0o755)
        return tool.parent.parent

    TOOL_SETUP='import os\ntool=subprocess.run(["mh-test-tool"],capture_output=True,text=True,check=True).stdout'
    TOOL_FINISH='pathlib.Path(a.output).write_text(json.dumps({"tool":tool,"path":os.environ["PATH"]}))'

    def test_the_harness_runs_a_tool_from_the_tool_roots(self):
        # models.<base>.tool_roots: the harness may run the model's toolchain itself, each root's
        # bin/ on its PATH right after cli-bin (its codex).
        tools=self.tool_root()
        model={**self.fake(),'tool_roots':[str(tools)]}
        result=self.harness(self.candidate(setup=self.TOOL_SETUP,finish=self.TOOL_FINISH),[model],sandbox=False)
        self.assertEqual(result['status'],'ok',result)
        seen=json.loads(self.solver('proof.md').read_text())
        self.assertEqual(seen['tool'],'toolchain-ran\n')
        path=seen['path'].split(os.pathsep)
        self.assertEqual((Path(path[0]).name,path[1]),('cli-bin',str(tools/'bin')))

    def test_a_sandboxed_harness_reads_the_tool_roots(self):
        # In mh_harness the harness reads the tool roots (outside them a sandboxed harness reads
        # only the system's minimum, its bundle and its transport), so it can run the toolchain.
        self.native_sandbox()
        tools=self.tool_root()
        model={**self.fake(),'tool_roots':[str(tools)]}
        result=self.harness(self.candidate(setup=self.TOOL_SETUP,finish=self.TOOL_FINISH),[model],sandbox=True)
        if result['status']!='ok':
            self.fail(str(result)+'\n'+self.solver('harness.log').read_text())
        self.assertEqual(result['sandbox'],'codex')
        self.assertEqual(json.loads(self.solver('proof.md').read_text())['tool'],'toolchain-ran\n')

    def test_real_harness_sandbox_launches_the_fake_cli_in_no_outer_sandbox(self):
        # The harness in mh_harness; the CLI it asks for outside any outer profile (macOS refuses
        # a nested sandbox_apply), still with the instruction snapshot (cli-inputs) and -o
        # (cli-outputs) of its call, its private home, and the inner profile for its commands.
        self.native_sandbox()
        setup='pathlib.Path("inner").mkdir(); pathlib.Path("inner/instructions.md").write_text("Rigor")'
        command=repr(['codex','exec','-C','inner','-cmodel_instructions_file="instructions.md"','-o','answer.txt','-'])
        finish='pathlib.Path(a.output).write_text(pathlib.Path("inner/answer.txt").read_text())'
        result=self.harness(self.candidate(command,setup,finish),[self.fake()],sandbox=True)
        if result['status']!='ok':
            self.fail(str(result)+'\n'+self.solver('harness.log').read_text())
        self.assertEqual(result['sandbox'],'codex')
        self.assertEqual(self.solver('proof.md').read_text(),'CLI file answer')
        self.assertEqual(len(list(self.solver('call-001','cli-inputs').iterdir())),1)
        harness=json.loads(self.solver('launch.json').read_text())['command']
        at=harness.index('sandbox');self.assertEqual(harness[at:at+3],['sandbox','-P','mh_harness'])
        launch=json.loads(self.solver('call-001','launch.json').read_text())['command']
        self.assertEqual(launch[0],str(self.root/'fake-bin'/'fake-codex'))
        self.assertNotIn('sandbox',launch);self.assertNotIn('mh_cli_transport',' '.join(launch))
        self.assertIn('default_permissions="mh_base_model"',launch)


class SandboxLauncherTests(Folder):
    def test_a_pinned_native_codex_launches_the_harness_sandbox_whatever_path_names(self):
        # models.base_model.command names the native Codex (the live YAML, 2026-10-16), and a web
        # UI started from a plain shell has a zsh wrapper first on PATH, which the resolver refuses.
        # Until then the launcher was PATH's codex: every round-2 item failed at cli_episode.py:246.
        native=self.file('release/bin/codex','')
        native.write_bytes(b'\xcf\xfa\xed\xfe'+b'stand-in, never run');native.chmod(0o755)
        wrapper=self.file('local-bin/codex','#!/bin/zsh\nset -eu\nexport CODEX_HOME=/nowhere\n'
                          f'exec {native} --no-daemon "$@"\n')
        wrapper.chmod(0o755)
        source=self.file('bundle/harness.py','HARNESS_API="codex-cli-v1"\n')
        model={**codex_student(),'command':[str(native)],'env':{'CODEX_HOME':str(self.root/'auth')}}
        with patch.dict(os.environ,{'PATH':f'{wrapper.parent}{os.pathsep}/usr/bin:/bin'}):
            self.assertTrue(runtime.sandbox_available())  # PATH has a codex: the wrapper
            episode=cli_episode.CliEpisode(source,'Problem',[model],{},self.root/'solver-001',
                                          sandbox_root=self.root/'sandbox',sandbox=True)
        self.assertTrue(episode.sandbox)
        self.assertEqual(episode.cli_environment.command,[str(native),'--no-daemon'])
        self.assertEqual(episode.sandbox_command,[str(native),'--no-daemon'])


class BoundaryTests(CliFolder):
    def episode(self):
        source=self.file('bundle/harness.py','HARNESS_API="codex-cli-v1"\n')
        episode=cli_episode.CliEpisode(source,'Problem',[codex_student()],{},self.root/'solver',
                                      sandbox_root=self.root/'sandbox',sandbox=False)
        episode.directory.mkdir()
        episode.prepare()
        return episode

    def test_the_runs_fixed_settings_are_pinned_on_every_process_and_thread(self):
        # models.<name>.fixed_settings (the matharena workflow: no hosted web search and no shell):
        # set after the candidate's own flags and pinned in every thread's config, also when the
        # candidate never names them (Codex's own default is a shell); another value is refused.
        source=self.file('bundle/harness.py','HARNESS_API="codex-cli-v1"\n')
        model={**codex_student(),'web_search':'disabled',
               'fixed_settings':{'web_search':'disabled','features.shell_tool':False}}
        episode=cli_episode.CliEpisode(source,'Problem',[model],{},self.root/'solver',
                                      sandbox_root=self.root/'sandbox',sandbox=False)
        episode.directory.mkdir();episode.prepare()
        directory=self.root/'call';directory.mkdir()
        for argv in (['app-server','--stdio','-c','model_verbosity="low"'],
                     ['exec','-c','model_verbosity="low"','-']):
            with self.subTest(argv=argv):
                command,_=episode.command(argv,episode.work,directory)
                values=[command[i+1] for i,arg in enumerate(command) if arg=='-c']
                for flag in ('web_search="disabled"','features.shell_tool=false'):
                    self.assertGreater(len(values)-1-values[::-1].index(flag),
                                       values.index('model_verbosity="low"'))
        for method,params in (('thread/start',{'config':{'features':{'goals':True}}}),
                              ('thread/resume',{'threadId':'root-thread'}),
                              ('thread/fork',{'threadId':'root-thread','config':{'web_search':'disabled'}})):
            with self.subTest(method=method):
                config=episode.rpc_isolation({'id':1,'method':method,'params':params})['params']['config']
                self.assertEqual((config['web_search'],config['features']['shell_tool']),('disabled',False))
        for argv in (['exec','-c','web_search="live"','-'],['app-server','--stdio','--enable','shell_tool']):
            with self.subTest(argv=argv),self.assertRaises(ValueError):
                episode.command(argv,episode.work,directory)

    def test_a_fixed_compact_limit_wins_over_compact_tokens(self):
        source=self.file('bundle/harness.py','HARNESS_API="codex-cli-v1"\n')
        model={**codex_student(),'compact_tokens':150000,
               'fixed_settings':{'model_auto_compact_token_limit':100000}}
        episode=cli_episode.CliEpisode(source,'Problem',[model],{},self.root/'solver',
                                      sandbox_root=self.root/'sandbox',sandbox=False)
        episode.directory.mkdir();episode.prepare()
        directory=self.root/'call';directory.mkdir()
        command,settings=episode.command(['exec','-'],episode.work,directory)
        values={command[i+1] for i,arg in enumerate(command)
                if arg=='-c' and command[i+1].startswith('model_auto_compact_token_limit=')}
        self.assertEqual((values,settings['model_auto_compact_token_limit']),
                         ({'model_auto_compact_token_limit=100000'},100000))
        config=episode.rpc_isolation({'id':1,'method':'thread/start','params':{}})['params']['config']
        self.assertEqual(config['model_auto_compact_token_limit'],100000)

    def test_a_whole_table_cannot_drop_a_default_the_harness_may_not_set(self):
        # A runner.codex_settings entry the policy refuses from a harness (here a made-up
        # skills.bundled.prefetch) is pinned after its flags and in every thread's config: a whole
        # table the harness may give (skills={...}; Codex then replaces every default under it)
        # cannot drop it.
        trims={**runtime.CODEX_TRIMS,'skills.bundled.prefetch':False}
        with patch.object(runtime,'CODEX_TRIMS',trims):
            episode=self.episode()
            self.assertEqual(episode.unsettable_trims(),{'skills.bundled.prefetch':False})
            directory=self.root/'call';directory.mkdir()
            command,_=episode.command(['exec','-c','skills={include_instructions=false}','-'],
                                      episode.work,directory)
            values=[command[i+1] for i,arg in enumerate(command) if arg=='-c']
            self.assertGreater(len(values)-1-values[::-1].index('skills.bundled.prefetch=false'),
                               values.index('skills={include_instructions=false}'))
            for method,params in (('thread/start',{'config':{'skills':{'include_instructions':False}}}),
                                  ('thread/resume',{'threadId':'root-thread',
                                                    'config':{'skills':{'include_instructions':False}}})):
                with self.subTest(method=method):
                    config=episode.rpc_isolation({'id':1,'method':method,'params':params})['params']['config']
                    self.assertIs(config['skills']['bundled']['prefetch'],False)

    def test_codexs_texts_and_tools_are_the_harnesss_own(self):
        # Decision 1 (2026-10-22): Codex's permissions, collaboration-mode and environment texts,
        # its sleep and request_user_input tools, the login shell and the shell snapshot are the
        # harness's choice. Even a run whose runner.codex_settings still had the five keys as
        # defaults pins none of them: the harness's own values reach Codex, through -c, --enable
        # and a thread's config alike.
        five={'include_permissions_instructions':False,'include_collaboration_mode_instructions':False,
              'include_environment_context':False,'features.sleep_tool':False,
              'tools.experimental_request_user_input.enabled':False}
        with patch.object(runtime,'CODEX_TRIMS',{**runtime.CODEX_TRIMS,**five}):
            episode=self.episode()
            self.assertEqual(episode.unsettable_trims(),{})
            directory=self.root/'call';directory.mkdir()
            own=['include_permissions_instructions=true','include_collaboration_mode_instructions=true',
                 'include_environment_context=true','tools.experimental_request_user_input.enabled=true',
                 'allow_login_shell=true']
            argv=['exec',*[word for flag in own for word in ('-c',flag)],
                  '--enable','sleep_tool','--enable','shell_snapshot','-']
            command,_=episode.command(argv,episode.work,directory)
            values=[command[i+1] for i,arg in enumerate(command) if arg=='-c']
            for flag in own:  # the last -c of each key is the harness's
                with self.subTest(flag=flag):
                    key=flag.split('=')[0]
                    self.assertEqual([value for value in values if value.split('=')[0]==key][-1],flag)
            toggles=[command[i:i+2] for i,arg in enumerate(command) if arg in ('--enable','--disable')]
            self.assertEqual(toggles,[['--enable','sleep_tool'],['--enable','shell_snapshot']])
            self.assertNotIn('features.shell_snapshot=false',values)
            asked={'include_permissions_instructions':True,'include_collaboration_mode_instructions':True,
                   'include_environment_context':True,'allow_login_shell':True,
                   'features':{'sleep_tool':True,'shell_snapshot':True},
                   'tools':{'experimental_request_user_input':{'enabled':True}}}
            for method,params in (('thread/start',{'config':asked}),
                                  ('thread/resume',{'threadId':'root-thread','config':asked})):
                with self.subTest(method=method):
                    config=episode.rpc_isolation({'id':1,'method':method,'params':params})['params']['config']
                    self.assertEqual((config['include_permissions_instructions'],
                                      config['include_collaboration_mode_instructions'],
                                      config['include_environment_context'],config['allow_login_shell'],
                                      config['features']['sleep_tool'],config['features']['shell_snapshot'],
                                      config['tools']['experimental_request_user_input']['enabled']),
                                     (True,)*7)

    def test_a_threads_empty_base_instructions_reach_codex(self):
        # The matharena seed sends MathArena's message with no base instructions of Codex's own
        # (baseInstructions ""): the transport passes the field on, on every thread operation.
        episode=self.episode()
        policy=FixedPolicy(episode.model)
        policy.validate_argv(['app-server','--stdio'],episode.work,episode.work)  # binds the CLI's cwd
        for method,extra in (('thread/start',{'ephemeral':False}),
                             ('thread/resume',{'threadId':'root-thread','excludeTurns':False}),
                             ('thread/fork',{'threadId':'root-thread','lastTurnId':'turn-1'})):
            with self.subTest(method=method):
                message=policy.validate_rpc({'id':1,'method':method,'params':{'model':'fake-codex',
                    'config':{},'cwd':str(episode.work),'approvalPolicy':'never','baseInstructions':'',**extra}})
                params=episode.rpc_isolation(message,policy=policy)['params']
                self.assertEqual(params['baseInstructions'],'')
                for key,value in extra.items(): self.assertEqual(params[key],value)

    def test_harness_gets_exactly_the_four_arguments(self):
        import ast
        episode=self.episode()
        text=(episode.episode/'boot.py').read_text()
        settings=json.loads(ast.literal_eval(text.split('settings=json.loads(',1)[1].split(')\n',1)[0]))
        # The problem and the output are in the harness-only folder beside the work folder.
        self.assertEqual(episode.io,episode.episode/'io')
        self.assertEqual(settings['argv'],['--problem',str(episode.io/'problem.md'),
            '--output',str(episode.io/'ANSWER.md'),'--model','fake-codex','--reasoning-effort','max'])
        self.assertEqual(settings['output'],str(episode.io/'ANSWER.md'))
        self.assertFalse((episode.work/'problem.md').exists())
        fixed=json.loads((episode.directory/'fixed-model.json').read_text())
        self.assertEqual(fixed,{'model':'fake-codex','reasoning_effort':'max'})

    def test_trusted_flags_precede_double_dash_and_prompt_is_not_a_transport(self):
        episode=self.episode()
        directory=self.root/'call';directory.mkdir()
        command,_=episode.command(['exec','--','app-server'],episode.work,directory)
        boundary=command.index('--')
        self.assertEqual(command[boundary+1:],['app-server'])
        self.assertIn('--ignore-rules',command[:boundary])
        self.assertNotIn('--ignore-user-config',command)
        self.assertIn('default_permissions="mh_base_model"',command[:boundary])

    def test_both_transports_carry_the_inner_profile_in_no_outer_sandbox(self):
        import tomllib
        episode=self.episode()
        episode.sandbox,episode.sandbox_command=True,['/opt/codex/bin/codex']  # as with an OS sandbox
        directory=self.root/'call';directory.mkdir()
        for transport,argv in (('exec',['exec','--json','-']),('app-server',['app-server','--stdio'])):
            with self.subTest(transport=transport):
                command,settings=episode.command(argv,episode.work,directory,transport=transport)
                native=episode.cli_environment.command
                # The CLI itself, unwrapped, its subcommand before every -c flag.
                self.assertEqual(command[:len(native)+2],[*native,argv[0],'-c'])
                self.assertNotIn('sandbox -P mh_cli_transport',' '.join(command))
                self.assertNotIn('mh_cli_transport',' '.join(command))
                self.assertNotIn('sandbox',command)
                values=[command[i+1] for i,arg in enumerate(command) if arg=='-c']
                self.assertEqual(values[-1],'default_permissions="mh_base_model"')
                self.assertFalse([v for v in values if v.startswith('permissions.mh_base_model.network')])
                table=next(v for v in values if v.startswith('permissions.mh_base_model.filesystem='))
                table=tomllib.loads('table='+table.split('=',1)[1])['table']
                self.assertEqual((table[str(episode.work.resolve())],table[str(episode.temp.resolve())]),
                                 ('write','write'))
                self.assertEqual((table[':minimal'],table[':slash_tmp']),('read','deny'))
                self.assertFalse([path for path,mode in table.items()
                                  if mode=='write' and path not in (str(episode.work.resolve()),
                                                                    str(episode.temp.resolve()))])
                # The compaction default stays on the command line too (exec reads only that).
                self.assertIn('model_auto_compact_token_limit=150000',values)
                self.assertEqual(settings['model_auto_compact_token_limit'],150000)
        # runner.cli_transport_sandbox: true (run.py check warns) wraps the CLI again.
        with patch.object(runtime,'CLI_TRANSPORT_SANDBOX',True):
            command,_=episode.command(['exec','-'],episode.work,directory,transport='exec')
        self.assertEqual(command[:4],['/opt/codex/bin/codex','sandbox','-P','mh_cli_transport'])
        self.assertIn('default_permissions="mh_base_model"',command)

    def test_the_steps_network_opens_the_models_commands_and_the_harness(self):
        # The solver step's `network` (the user's choice, 2026-10-17): the base profile and the
        # harness's mh_harness both get network; without it (the default), neither does.
        for network in (True,False):
            with self.subTest(network=network):
                source=self.file(f'bundle-{network}/harness.py','HARNESS_API="codex-cli-v1"\n')
                episode=cli_episode.CliEpisode(source,'Problem',[codex_student()],{},
                    self.root/f'solver-{network}',sandbox_root=self.root/'sandbox',sandbox=False,
                    network=network)
                episode.directory.mkdir();episode.prepare()
                directory=self.root/f'call-{network}';directory.mkdir()
                command,_=episode.command(['exec','-'],episode.work,directory,transport='exec')
                values=[command[i+1] for i,arg in enumerate(command) if arg=='-c']
                self.assertEqual('permissions.mh_base_model.network={enabled=true}' in values,network)
                self.assertEqual(values[-1],'default_permissions="mh_base_model"')
                # With network, the resolver's file where its link leads (Ubuntu: /run/systemd/...).
                import tomllib
                table=next(v for v in values if v.startswith('permissions.mh_base_model.filesystem='))
                table=tomllib.loads('table='+table.split('=',1)[1])['table']
                if Path('/etc/resolv.conf').exists():
                    self.assertEqual(os.path.realpath('/etc/resolv.conf') in table,network)
                # The harness's own `codex sandbox` (a stand-in launcher: nothing is started).
                episode.sandbox,episode.sandbox_command=True,['/opt/codex/bin/codex']
                with patch.object(subprocess,'Popen',side_effect=OSError('not started')):
                    with self.assertRaises(OSError):
                        episode.launch()
                launch=json.loads((episode.directory/'launch.json').read_text())['command']
                self.assertEqual(launch[:4],['/opt/codex/bin/codex','sandbox','-P','mh_harness'])
                self.assertEqual('permissions.mh_harness.network={enabled=true}' in launch,network)

    def test_thread_operations_get_the_compaction_default_before_their_own_config(self):
        episode=self.episode()
        for method in ('thread/start','thread/resume','thread/fork'):
            params={} if method=='thread/start' else {'threadId':'root-thread'}
            with self.subTest(method=method):
                config=episode.rpc_isolation({'id':1,'method':method,'params':params})['params']['config']
                self.assertEqual(config['model_auto_compact_token_limit'],150000)
                own={**params,'config':{'model_auto_compact_token_limit':90000}}
                config=episode.rpc_isolation({'id':2,'method':method,'params':own})['params']['config']
                self.assertEqual(config['model_auto_compact_token_limit'],90000)  # the candidate's wins
        self.assertNotIn('config',episode.rpc_isolation({'id':3,'method':'turn/start',
            'params':{'threadId':'root-thread'}})['params'])
        # The process's own -c value is its threads' default, as its agent choices are.
        policy=FixedPolicy(episode.model)
        policy.validate_argv(['app-server','--stdio','-c','model_auto_compact_token_limit=120000'],
                             episode.work,episode.work)
        message=policy.validate_rpc({'id':4,'method':'thread/start','params':{}})
        config=episode.rpc_isolation(message,policy=policy)['params']['config']
        self.assertEqual(config['model_auto_compact_token_limit'],120000)
        for value in (-1,'150000',1.5):  # cli_policy validates the candidate's own value
            with self.subTest(value=value),self.assertRaises(ValueError):
                policy.validate_rpc({'id':5,'method':'thread/start','params':{
                    'config':{'model_auto_compact_token_limit':value}}})
        # A model without compact_tokens: no default anywhere.
        del episode.model['compact_tokens']
        config=episode.rpc_isolation({'id':6,'method':'thread/start','params':{}})['params']['config']
        self.assertNotIn('model_auto_compact_token_limit',config)
        _,settings=episode.command(['exec','-'],episode.work,self.root,transport='exec')
        self.assertNotIn('model_auto_compact_token_limit',settings)

    def test_every_config_flag_follows_the_subcommand(self):
        # Codex 0.160.0 keeps the -c flags of the last command level that has any, so all go
        # after the subcommand: the run's defaults, the candidate's (also those before it), the
        # fixed and isolation ones.
        episode=self.episode()
        directory=self.root/'call';directory.mkdir()
        for argv,last in ((['-c','personality="pragmatic"','exec','-c','model_verbosity="low"','-'],'exec'),
                          (['exec','-c','personality="pragmatic"','resume','root-thread','-'],'resume'),
                          (['-c','personality="pragmatic"','app-server','--stdio'],'app-server')):
            with self.subTest(argv=argv):
                command,_=episode.command(argv,episode.work,directory)
                self.assertNotIn('-c',command[:command.index(last)])
                values=[command[i+1] for i,arg in enumerate(command) if arg=='-c']
                self.assertLess(values.index('personality="none"'),values.index('personality="pragmatic"'))
                self.assertLess(values.index('personality="pragmatic"'),
                                values.index('default_permissions="mh_base_model"'))
                self.assertEqual([t for t in command if t in argv and t!='-c' and '=' not in t],
                                 [t for t in argv if t!='-c' and '=' not in t])  # in their order

    def test_threads_start_from_the_process_settings_then_their_own_config(self):
        episode=self.episode()
        for method in ('thread/start','thread/resume','thread/fork'):
            params={} if method=='thread/start' else {'threadId':'root-thread'}
            with self.subTest(method=method):
                config=episode.rpc_isolation({'id':1,'method':method,'params':params})['params']['config']
                # The run's -c defaults (a thread's own config replaces whole tables of them).
                self.assertEqual((config['model_reasoning_summary'],config['web_search'],
                                  config['personality'],config['tools']['update_plan']['enabled']),
                                 ('auto','live','none',False))
                self.assertFalse(config['features']['hooks'])
        # The process's -c choices come next (a table given whole replaces the keys under it), a
        # file setting excepted; the thread's own config after them.
        policy=FixedPolicy(episode.model)
        policy.validate_argv(['app-server','--stdio','-c','model_reasoning_summary="none"',
            '-c','web_search="disabled"','-c','personality="pragmatic"','-c','model_verbosity="low"',
            '-c','tools={web_search={context_size="low"}}','-c','model_instructions_file="rules.md"'],
            episode.work,episode.work)
        message=policy.validate_rpc({'id':2,'method':'thread/start','params':{'config':{'web_search':'cached'}}})
        config=episode.rpc_isolation(message,policy=policy)['params']['config']
        self.assertEqual((config['model_reasoning_summary'],config['web_search'],config['personality'],
                          config['model_verbosity']),('none','cached','pragmatic','low'))
        self.assertEqual(config['tools'],{'web_search':{'context_size':'low'}})
        self.assertNotIn('model_instructions_file',config)
        # A protected table stays the transport's whole, whatever runner.codex_settings sets in it.
        trims={**runtime.CODEX_TRIMS,'shell_environment_policy.ignore_default_excludes':False,
               'mcp_servers.extra.command':'extra-server'}
        with patch.object(runtime,'CODEX_TRIMS',trims):
            config=episode.rpc_isolation({'id':3,'method':'thread/start','params':{}})['params']['config']
        self.assertEqual(config['shell_environment_policy'],episode.security_settings()['shell_environment_policy'])
        self.assertEqual(config['mcp_servers'],{})
        self.assertEqual(config['personality'],'none')

    def test_resume_parser_identifies_only_the_session_positional(self):
        policy=FixedPolicy({'model':'fake-codex','effort':'max'})
        self.root.mkdir(exist_ok=True)
        policy.validate_argv(['exec','resume','-c','model_reasoning_effort=max','root-thread','Continue'],
                             self.root,self.root)
        self.assertEqual(policy.session_id,'root-thread')
        with self.assertRaises(ValueError):
            policy.validate_argv(['exec','resume','--last'],self.root,self.root)

    def test_copy_outputs_never_truncates_a_hardlink_or_follows_a_symlink(self):
        episode=self.episode()
        source=self.file('output.txt','New')
        secret=self.file('secret.txt','Keep')
        target=episode.work/'answer.txt'
        os.link(secret,target)
        with self.assertRaises(ValueError):episode.copy_outputs([(source,target)])
        self.assertEqual(secret.read_text(),'Keep')
        target.unlink();target.symlink_to(secret)
        with self.assertRaises(ValueError):episode.copy_outputs([(source,target)])
        self.assertEqual(secret.read_text(),'Keep')

    def test_safe_read_rejects_symlinks_hardlinks_and_fifos(self):
        episode=self.episode()
        original=self.file('secret.txt','Secret')
        for kind in ('symlink','hardlink','fifo'):
            path=episode.work/kind
            if kind=='symlink':path.symlink_to(original)
            elif kind=='hardlink':os.link(original,path)
            else:os.mkfifo(path)
            with self.subTest(kind=kind),self.assertRaises((OSError,ValueError)):
                cli_episode.safe_read(path,episode.work)

    def test_rpc_pins_nested_model_agent_and_permission_settings(self):
        episode=self.episode()
        message={'id':1,'method':'thread/resume','params':{'threadId':'root-thread',
          'config':{'features':{'goals':True,'shell_tool':False},'agents':{'enabled':False},
                    'developer_instructions':'Improve','personality':'friendly',
                    'tools.update_plan.enabled':True,'web_search':'live'}}}
        result=episode.rpc_isolation(message)['params']
        self.assertEqual(result['model'],'fake-codex')
        self.assertEqual(result['config']['developer_instructions'],'Improve')
        self.assertTrue(result['config']['features']['goals'])
        self.assertFalse(result['config']['features']['hooks'])
        self.assertEqual(result['config']['agents']['default_subagent_reasoning_effort'],'max')
        self.assertEqual(result['approvalPolicy'],'never')
        self.assertEqual(result['config']['personality'],'friendly')
        self.assertTrue(result['config']['tools']['update_plan']['enabled'])
        self.assertEqual(result['config']['web_search'],'live')
        self.assertFalse(result['config']['features']['shell_tool'])
        environment=result['config']['shell_environment_policy']
        self.assertEqual(environment['inherit'],'none')
        self.assertEqual(environment['set']['HOME'],str(episode.work))
        self.assertNotIn('OPENAI_API_KEY',environment['set'])
        # The run's defaults apply where the candidate chose nothing.
        self.assertEqual(result['config']['features']['multi_agent_v2'],{'enabled':False,
            'max_concurrent_threads_per_session':1,'expose_spawn_agent_model_overrides':False})

    def test_thread_agent_settings_follow_process_choices_then_thread_config_then_pins(self):
        episode=self.episode()
        policy=FixedPolicy(episode.model)
        policy.validate_argv(['app-server','--stdio','-c','features.multi_agent_v2.enabled=true',
                              '-c','features.multi_agent_v2.max_concurrent_threads_per_session=5'],
                             episode.work,episode.work)
        message=policy.validate_rpc({'id':1,'method':'thread/start','params':{'config':{
            'agents':{'enabled':True,'max_threads':3,'default_subagent_model':'fake-codex'},
            'features.multi_agent_v2.max_concurrent_threads_per_session':4}}})
        config=episode.rpc_isolation(message,policy=policy)['params']['config']
        self.assertEqual(config['agents'],{'enabled':True,'max_threads':3,
            'default_subagent_model':'fake-codex','default_subagent_reasoning_effort':'max'})
        self.assertEqual(config['features']['multi_agent_v2'],{'enabled':True,
            'max_concurrent_threads_per_session':4,'expose_spawn_agent_model_overrides':False})
        self.assertFalse(config['features']['multi_agent'])
        # Without its own config a thread inherits the process's -c choices, not the defaults.
        message=policy.validate_rpc({'id':2,'method':'thread/resume','params':{'threadId':'root'}})
        config=episode.rpc_isolation(message,policy=policy)['params']['config']
        self.assertEqual((config['agents']['enabled'],config['features']['multi_agent_v2']['enabled'],
                          config['features']['multi_agent_v2']['max_concurrent_threads_per_session']),
                         (False,True,5))

    def test_exec_agent_choices_follow_the_defaults_and_precede_the_pins(self):
        episode=self.episode()
        directory=self.root/'call';directory.mkdir()
        argv=['exec','-c','agents.enabled=true','-c','features.multi_agent_v2.enabled=true',
              '-c','features.multi_agent_v2.max_concurrent_threads_per_session=6','-']
        command,settings=episode.command(argv,episode.work,directory)
        self.assertEqual((settings['agents.enabled'],settings['features.multi_agent_v2.enabled']),(False,False))
        values=[command[i+1] for i,arg in enumerate(command) if arg=='-c']
        candidate=values.index('features.multi_agent_v2.max_concurrent_threads_per_session=6')
        self.assertLess(values.index('agents.enabled=false'),values.index('agents.enabled=true'))
        for key in ('agents.enabled','features.multi_agent_v2.enabled',
                    'features.multi_agent_v2.max_concurrent_threads_per_session'):
            self.assertFalse([v for v in values[candidate+1:] if v.startswith(key+'=')],key)
        for pin in ('agents.default_subagent_model="fake-codex"','agents.default_subagent_reasoning_effort="max"',
                    'features.multi_agent=false','features.multi_agent_v2.expose_spawn_agent_model_overrides=false'):
            self.assertIn(pin,values[candidate+1:])
        self.assertFalse([v for v in values if v.startswith('agents.expose_spawn')])

    def test_one_root_per_process_prevents_app_server_concurrency_bypass(self):
        session=cli_episode.RootSession()
        start={'id':1,'method':'thread/start','params':{}}
        session.request(start)
        with self.assertRaises(ValueError): session.request(start)
        with self.assertRaises(ValueError):
            session.request({'id':2,'method':'turn/start','params':{'threadId':'unopened'}})
        session.reply(start,{'id':1,'result':{'thread':{'id':'root'}}})
        session.request({'id':2,'method':'turn/start','params':{'threadId':'root'}})
        for method in ('thread/resume','thread/fork','thread/goal/set','turn/start'):
            with self.subTest(method=method),self.assertRaises(ValueError):
                session.request({'id':3,'method':method,'params':{'threadId':'other'}})

    def test_fork_binds_new_thread_and_resume_cannot_switch_identity(self):
        session=cli_episode.RootSession()
        fork={'id':1,'method':'thread/fork','params':{'threadId':'old'}}
        session.request(fork)
        session.reply(fork,{'id':1,'result':{'thread':{'id':'new'}}})
        self.assertEqual(session.thread,'new')
        session=cli_episode.RootSession()
        resume={'id':1,'method':'thread/resume','params':{'threadId':'old'}}
        session.request(resume)
        with self.assertRaises(ValueError):
            session.reply(resume,{'id':1,'result':{'thread':{'id':'different'}}})

    def test_rpc_relative_instruction_paths_follow_thread_cwd(self):
        episode=self.episode()
        inner=episode.work/'inner';inner.mkdir()
        (inner/'instructions.md').write_text('Context')
        policy=FixedPolicy(episode.model)
        policy.validate_argv(['app-server','--stdio'],episode.work,episode.work)
        message=policy.validate_rpc({'id':1,'method':'thread/start','params':{
            'cwd':'inner','config':{'model_instructions_file':'instructions.md'}}})
        directory=self.root/'call';directory.mkdir()
        snapshot=episode.snapshot_rpc(message,episode.work,directory)
        self.assertEqual(Path(snapshot['params']['config']['model_instructions_file']).read_text(),'Context')

    def test_native_cli_accepts_constructed_exec_and_app_server_arguments(self):
        if not shutil.which('codex'): self.skipTest('No native Codex available')
        episode=self.episode()
        native=cli_episode.cli_environment.resolve({'command':['codex']})
        episode.cli_environment=native
        directory=self.root/'native-help';directory.mkdir()
        for transport,args in (('exec',['exec','--help']),('app-server',['app-server','--stdio','--help'])):
            command,_=episode.command(args,episode.work,directory,transport=transport)
            result=subprocess.run(command,cwd=episode.work,env=runtime.child_environment(),
                                  capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('Usage:',result.stdout)

    def test_native_config_parser_keeps_fixed_security_after_candidate_tables(self):
        if not shutil.which('codex'): self.skipTest('No native Codex available')
        from appserver import AppServer
        episode=self.episode()
        episode.cli_environment=cli_episode.cli_environment.resolve({'command':['codex']})
        directory=self.root/'native-config';directory.mkdir()
        argv=['app-server','--stdio','-cfeatures={goals=true,shell_tool=false}',
              '-cagents={enabled=false}','-cweb_search="live"','-cagents.max_threads=2',
              '-cfeatures.multi_agent_v2.max_concurrent_threads_per_session=3']
        command,_=episode.command(argv,episode.work,directory,transport='app-server')
        server=AppServer(command,cwd=episode.work,
            env={**runtime.child_environment(),'CODEX_HOME':str(episode.home)},
            stderr_path=directory/'stderr.txt')
        try:
            server.request('initialize',{'clientInfo':{'name':'policy-test','version':'1'},
                'capabilities':{'experimentalApi':True}},timeout=10)
            server.notify('initialized')
            config=server.request('config/read',{'includeLayers':False,'cwd':str(episode.work)},timeout=10)['config']
            self.assertEqual(config['model'],'fake-codex')
            self.assertEqual(config['model_reasoning_effort'],'max')
            self.assertFalse(config['features']['hooks'])
            self.assertFalse(config['features']['shell_tool'])
            self.assertTrue(config['features']['goals'])
            self.assertEqual(config['web_search'],'live')
            # The candidate's thread caps (agents.max_threads is Codex's alias of
            # agents.max_concurrent_threads_per_session); the sub-agents' model and effort stay fixed.
            self.assertEqual(config['features']['multi_agent_v2']['max_concurrent_threads_per_session'],3)
            self.assertEqual(config['agents']['max_concurrent_threads_per_session'],2)
            self.assertFalse(config['agents']['enabled'])
            self.assertFalse(config['features']['multi_agent'])
            self.assertFalse(config['features']['multi_agent_v2']['expose_spawn_agent_model_overrides'])
            self.assertEqual(config['agents']['default_subagent_model'],'fake-codex')
            self.assertEqual(config['agents']['default_subagent_reasoning_effort'],'max')
            self.assertEqual(config['shell_environment_policy']['inherit'],'none')
            self.assertEqual(config['default_permissions'],runtime.BASE_PROFILE)
            # The run's defaults reach the process too; before the subcommand Codex dropped them.
            self.assertEqual((config['personality'],config['model_reasoning_summary'],
                              config['model_auto_compact_token_limit'],config['history']['persistence'],
                              config['check_for_update_on_startup']),('none','auto',150000,'none',False))
        finally: server.close()

    def test_native_config_keeps_the_runs_fixed_settings_after_candidate_tables(self):
        # The shipped workflow: its runner.codex_settings and its base model's fixed_settings (no
        # web search, the only one since 2026-10-22) as Codex itself resolves them after a
        # harness's whole tables. The login shell, the shell snapshot, the sleep tool and Codex's
        # texts are the harness's own either way: off as the seed sets them, or on. No model is
        # called, and a closed proxy keeps the CLI off the network.
        if not shutil.which('codex'): self.skipTest('No native Codex available')
        import workflow
        from appserver import AppServer
        shipped=workflow.load(Path(runtime.ROOT)/'workflows'/'workflow.yaml')[0]
        trims=dict(shipped.runner['codex_settings'])
        # The harness searches' base model (the code search has none): no web search, fixed.
        base={'web_search':'disabled','fixed_settings':{'web_search':'disabled'}}
        model={**codex_student(),'web_search':base['web_search'],'fixed_settings':base['fixed_settings']}
        source=self.file('bundle/harness.py','HARNESS_API="codex-cli-v1"\n')
        texts=('include_permissions_instructions','include_collaboration_mode_instructions',
               'include_environment_context')
        closed='http://127.0.0.1:9'
        for chosen in (False,True):
            word,toggle=('true','--enable') if chosen else ('false','--disable')
            argv=['app-server','--stdio','-cfeatures={goals=true}','-ctools={update_plan={enabled=false}}',
                  '-c',f'allow_login_shell={word}',toggle,'shell_snapshot',toggle,'sleep_tool',
                  *[part for key in texts for part in ('-c',f'{key}={word}')]]
            with self.subTest(chosen=chosen),patch.object(runtime,'CODEX_TRIMS',trims):
                episode=cli_episode.CliEpisode(source,'Problem',[model],{},self.root/f'solver-{word}',
                                              sandbox_root=self.root/f'sandbox-{word}',sandbox=False)
                episode.directory.mkdir();episode.prepare()
                episode.cli_environment=cli_episode.cli_environment.resolve({'command':['codex']})
                directory=self.root/f'native-config-{word}';directory.mkdir()
                command,_=episode.command(argv,episode.work,directory,transport='app-server')
                server=AppServer(command,cwd=episode.work,
                    env={**runtime.child_environment(),'CODEX_HOME':str(episode.home),'HTTPS_PROXY':closed,
                         'HTTP_PROXY':closed,'ALL_PROXY':closed,'NO_PROXY':''},
                    stderr_path=directory/'stderr.txt')
                try:
                    server.request('initialize',{'clientInfo':{'name':'policy-test','version':'1'},
                        'capabilities':{'experimentalApi':True}},timeout=10)
                    server.notify('initialized')
                    config=server.request('config/read',{'includeLayers':False,'cwd':str(episode.work)},
                                          timeout=10)['config']
                    self.assertEqual(config['web_search'],'disabled')
                    self.assertIs(config['features']['goals'],True)  # the harness's own choices
                    self.assertIs(config['allow_login_shell'],chosen)
                    self.assertIs(config['features']['shell_snapshot'],chosen)
                    self.assertIs(config['features']['sleep_tool'],chosen)  # (config/read shows no tools.experimental_*)
                    for key in texts:
                        self.assertIs(config[key],chosen,key)
                finally: server.close()

    def test_resolved_server_model_mismatch_is_rejected(self):
        policy=FixedPolicy({'model':'fixed','effort':'max'})
        for result in ({'model':'different'},{'reasoningEffort':'low'},{'modelProvider':'other'},
                       {'activePermissionProfile':':workspace'},{'approvalPolicy':'on-request'}):
            with self.subTest(result=result),self.assertRaises(ValueError):
                cli_episode.CliEpisode.check_reply({'method':'thread/start'},{'result':result},policy)
        cli_episode.CliEpisode.check_reply({'method':'thread/start'},{'result':{
            'activePermissionProfile':{'id':runtime.BASE_PROFILE,'extends':None}}},policy)

    def test_failure_wait_detection_ignores_model_text(self):
        folder=self.root/'call';folder.mkdir()
        path=folder/'raw-events.jsonl'
        path.write_text(json.dumps({'type':'item.completed','item':{'text':'error: connection reset'}}))
        self.assertFalse(cli_episode.connection_failure(folder,0))
        path.write_text(json.dumps({'method':'turn/completed','params':{
            'turn':{'status':'failed','error':{'message':'connection reset'}}}}))
        self.assertTrue(cli_episode.connection_failure(folder,7))
        generated={'type':'item.completed','item':{'text':'usage_limit_reached; run codex login'}}
        self.assertIsNone(cli_episode.account_failure(cli_episode.actual_error_words(generated)))
        actual={'method':'error','params':{'error':{'message':'Run codex login'}}}
        self.assertIn('signed out',cli_episode.account_failure(cli_episode.actual_error_words(actual)))

    def test_retry_interval_stops_counting_as_pause_at_its_deadline(self):
        episode=self.episode()
        episode.launched_at=time.monotonic()
        with patch.object(runtime,'RETRY_DELAYS',(0.03,)):
            episode.begin_retry_wait(1)
        thread=__import__('threading').Thread(target=episode.serve_cli)
        thread.start()
        time.sleep(.09)
        episode.stop.set();thread.join(1)
        self.assertFalse(episode.cli_waiting)
        self.assertLess(episode.waited_seconds(),.08)

    def test_a_pause_stop_counts_only_after_a_pause_the_episode_recorded(self):
        import types
        episode=self.episode()
        episode.ready=True;episode.process=types.SimpleNamespace(returncode=0)
        episode.outcome={'status':'ok','proof':'Proof.'}
        pause={'kind':'user','detail':'you paused the run','at':'2026-10-14T18:00:00+00:00'}
        call=episode.directory/'call-001';call.mkdir()
        runtime.write_json(call/'observer.json',{'version':1,'partial':False,'errors':[],'threads':[],
            'stopped_by_pause':{**pause,'stopped_at':1.0},'stop_effects':['CLI exited with code -9']})
        episode.journal={1:{'number':1,'dir':'call-001','model':'fake-codex','state':'paused',
                            'usage':{'fresh_input':10},'stopped_by_pause':pause}}
        # A call a pause stopped that this episode did not record: its measurement cannot be
        # certified, and nothing in it is the harness's doing, so the run is discarded.
        for resumed,status in (([],'discarded'),([{**pause,'at':'2026-10-14T18:00:01+00:00'}],
                               'discarded'),([pause],'ok')):
            with self.subTest(resumed=resumed):
                episode.resumed=resumed  # restore() fills it from state.json's recorded pauses
                self.assertEqual(episode.ending()[0],status)
        episode.journal[1]['usage']={}
        self.assertEqual(episode.ending(),('candidate_error','No independently observed paid Codex '
                                           'CLI call; unmetered answers are not accepted'))

    def test_only_a_provider_failure_codex_names_discards_a_failed_run(self):
        # An exec turn failure carries a bare message, whatever caused it: a harness that provokes
        # one and then fails stays a candidate_error (review of e3a7b10). Codex's own provider
        # code (responseStreamDisconnected) discards it.
        import types
        episode=self.episode()
        episode.ready=True;episode.process=types.SimpleNamespace(returncode=0)
        episode.outcome={'status':'error','error':'The harness raised'}
        call=episode.directory/'call-001';call.mkdir()
        episode.journal={1:{'number':1,'dir':'call-001','model':'fake-codex','state':'done','usage':{'fresh_input':10}}}
        at='2026-10-21T10:00:00.000+00:00'
        for codes,status in (([],'candidate_error'),(['responseStreamDisconnected'],'discarded')):
            with self.subTest(codes=codes):
                runtime.write_json(call/'observer.json',{'version':1,'partial':False,'errors':[],'threads':[],
                    'provider_failures':[{'thread':'t','turn':'exec','message':'stream error','codes':codes,'at':at}]})
                self.assertEqual(episode.ending()[0],status)
        # an uncertainty that is not the evaluator's own keeps the failure the harness's
        runtime.write_json(call/'observer.json',{'version':1,'partial':True,'errors':['t: the harness interrupted a turn'],
            'threads':[],'provider_failures':[{'thread':'t','turn':'x','message':'m','codes':['responseStreamDisconnected'],'at':at}]})
        self.assertEqual(episode.ending()[0],'candidate_error')

    def test_a_provider_failure_discards_a_failed_run_only_when_the_run_ended_in_it(self):
        # A harness that went on after a provider failure and then failed failed by itself: else
        # a harness could drop every run that ever met one from the averages by failing on
        # purpose when it goes badly (review of 2026-10-21). Discarded only when the call that
        # ended last ended in it and no turn of any call completed after the run's last one.
        import types
        episode=self.episode()
        episode.ready=True;episode.process=types.SimpleNamespace(returncode=0)
        episode.outcome={'status':'error','error':'The harness raised'}
        def at(second): return f'2026-10-21T10:00:{second:02d}.000+00:00'
        def failure(second): return {'thread':'t','turn':'u','message':'m','codes':['serverOverloaded'],'at':at(second)}
        def call(failures=(),completed=None,ended=None):
            return {'version':1,'partial':False,'errors':[],'threads':[],'provider_failures':list(failures),
                    'last_completed_at':None if completed is None else at(completed),
                    'ended_at':None if ended is None else at(ended)}
        cases=(
            ('it failed straight away',[call([failure(5)],ended=6)],'discarded'),
            ('a turn completed before the failure',[call([failure(5)],completed=3,ended=6)],'discarded'),
            ('it went on and a turn completed',[call([failure(5)],ended=6),call(completed=9,ended=10)],'candidate_error'),
            ('a turn completed after it in the same call',[call([failure(5)],completed=7,ended=8)],'candidate_error'),
            ('its last call failed otherwise',[call([failure(5)],ended=6),call(ended=10)],'candidate_error'),
            ('the provider kept failing',[call([failure(5)],ended=6),call([failure(9)],ended=10)],'discarded'),
            ('another call completed a turn after the last failure',
             [call(completed=9,ended=10),call([failure(8)],ended=12)],'candidate_error'),
            ('records of an earlier build: the last call by number',[call([failure(5)]),call([failure(9)])],'discarded'),
        )
        for name,calls,status in cases:
            with self.subTest(name):
                episode.journal={}
                for number,observed in enumerate(calls,1):
                    folder=episode.directory/f'call-{number:03d}';folder.mkdir(exist_ok=True)
                    runtime.write_json(folder/'observer.json',observed)
                    episode.journal[number]={'number':number,'dir':folder.name,'model':'fake-codex',
                                             'state':'failed','usage':{'fresh_input':10}}
                self.assertEqual(episode.ending()[0],status)

    def test_a_record_gap_with_a_transient_codex_does_not_name_stays_the_harnesss(self):
        # A gap in the request records ("live usage exceeds persisted request coverage") that
        # comes with a failed turn Codex does not name as the provider's ("other", a bare
        # message) may be a throwaway call the harness made fail: the run is its failure, not a
        # discard (review of 18aaf99). With a provider code, or no failed turn, the gap is the
        # evaluator's: the answered run is judged, its measurement flagged.
        import types
        episode=self.episode()
        episode.ready=True;episode.process=types.SimpleNamespace(returncode=0)
        episode.outcome={'status':'ok','proof':'Proof.'}
        call=episode.directory/'call-001';call.mkdir()
        episode.journal={1:{'number':1,'dir':'call-001','model':'fake-codex','state':'done','usage':{'fresh_input':10}}}
        gap='t: live usage exceeds persisted request coverage'
        for failures,status in (([{'thread':'t','turn':'u','message':'m','codes':['other']}],'candidate_error'),
                                ([{'thread':'t','turn':'u','message':'m','codes':[]}],'candidate_error'),
                                ([{'thread':'t','turn':'u','message':'m','codes':['responseStreamDisconnected']}],'ok'),
                                ([],'ok')):
            with self.subTest(failures=failures):
                runtime.write_json(call/'observer.json',{'version':1,'partial':True,'errors':[gap],'threads':[],
                                                         'provider_failures':failures})
                self.assertEqual(episode.ending()[0],status)

    def test_a_call_that_ends_after_the_pause_was_recorded_keeps_it_recorded(self):
        episode=self.episode()
        pause={'kind':'usage_limit','detail':'limit','at':'2026-10-14T18:00:00+00:00'}
        episode.save_state('paused',pause)
        episode.save_state()  # a CLI call's end_call, after record_pause
        state=json.loads((episode.directory/'state.json').read_text())
        self.assertEqual((state['status'],state['pause']),('paused',pause))
        self.assertEqual(cli_episode.CLI_FINISH_SECONDS,300)

    def test_last_observed_usage_cannot_escape_the_budget_after_candidate_done(self):
        episode=self.episode()
        episode.token_limit=100
        episode.spent={1:150}
        episode.outcome={'status':'ok','proof':'Early answer'}
        status,_=episode.ending()
        self.assertEqual(status,'limit')
        self.assertEqual(episode.limit_hit['used'],150)


# A harness for the token cap's grace: one exec turn (FAKE_LIVE_EXEC on live-thread), then, once
# the evaluator's limit file (MH_LIMIT_FILE) is there, {grace}. What it saw goes into its output:
# its working folder's listing at its start, its problem, its own folder (the output's), how often
# it started (a marker in that folder, which a pause keeps) and the limit file.
GRACE_HARNESS = '''
HARNESS_API = "codex-cli-v1"
import argparse,json,os,pathlib,subprocess,sys,time
p=argparse.ArgumentParser()
p.add_argument('--problem');p.add_argument('--output');p.add_argument('--model')
p.add_argument('--reasoning-effort')
a=p.parse_args()
limit=pathlib.Path(os.environ.get('MH_LIMIT_FILE') or '/nonexistent/limit.json')
own=pathlib.Path(a.output).parent
seen={'listing':sorted(os.listdir('.')),'problem':pathlib.Path(a.problem).read_text(),
      'own':str(own),'work':os.getcwd(),'limit_file':os.environ.get('MH_LIMIT_FILE'),'starts':1}
marker=own/'starts.json'
if marker.exists(): seen['starts']=json.loads(marker.read_text())['starts']+1
marker.write_text(json.dumps({'starts':seen['starts']}))
if not limit.exists():
    seen['first']=subprocess.run(["codex","exec","--json","-"],input="Solve",text=True,
                                 capture_output=True).returncode
if not limit.exists():
    sys.exit(3)  # no grace: the run is over
told=json.loads(limit.read_text())
seen['limit']=told
{grace}
'''
GRACE_ANSWER = '''seen['grace']=subprocess.run(["codex","exec","resume","--json","live-thread","-"],
                             input=told['message'],text=True,capture_output=True).returncode
pathlib.Path(a.output).write_text(json.dumps(seen))'''


class GraceHelpers(CliFolder):
    # CliEpisodeTests' helpers, without its tests.
    fake = CliEpisodeTests.fake
    candidate = CliEpisodeTests.candidate
    live = CliEpisodeTests.live
    answered = CliEpisodeTests.answered
    pause_when = CliEpisodeTests.pause_when


class CapGraceTests(GraceHelpers):
    """limits.cap_grace_seconds (MathArena's grace at its dollar cap): at the token cap the Codex
    calls that run are stopped, the harness is not, and it gets the grace (at most its time left)
    to give its answer, told by the limit file at MH_LIMIT_FILE; an answer in time is a normal
    result, none is the limit; the time limit has no grace; 0 keeps the stop at once."""

    MESSAGE = 'Within {cost_limit_grace_minutes} minutes, by {cost_limit_deadline_at}.\n'

    def grace_run(self, grace=GRACE_ANSWER, seconds=30, **settings):
        environment = {'FAKE_RESPONSES': '40', 'FAKE_EVERY': '0.2', 'FAKE_RESUMED': '2',
                       **settings.pop('environment', {})}
        with patch.object(cli_episode, 'METER_SECONDS', .02):
            return self.harness(GRACE_HARNESS.replace('{grace}', grace),
                                [self.live(**environment)], sandbox=False,
                                problem_token_limit=settings.pop('problem_token_limit', 600),
                                cap_grace_seconds=seconds, cap_grace_message=self.MESSAGE,
                                **settings)

    def test_an_answer_in_the_grace_is_a_normal_result(self):
        started = time.monotonic()
        result = self.grace_run()
        self.assertEqual(result['status'], 'ok', result)
        self.assertLess(time.monotonic() - started, 15)  # the first turn alone takes 8 s
        grace = result['grace']
        self.assertEqual((grace['outcome'], grace['limit'], grace['limit_value'], grace['seconds']),
                         ('answered', 'tokens', 600, 30))
        self.assertGreaterEqual(grace['tokens_at_cap'], 600)
        # The harness was told: the limit file in its own folder, MathArena's message filled in.
        seen = json.loads(self.solver('proof.md').read_text())
        told = seen['limit']
        self.assertEqual(seen['limit_file'], str(Path(seen['own']) / 'limit.json'))
        self.assertEqual((told['limit'], told['limit_value'], told['grace_seconds']), ('tokens', 600, 30))
        self.assertEqual(told['message'], f"Within 0.5 minutes, by {told['deadline']}.\n")
        self.assertRegex(told['deadline'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$')
        self.assertEqual(json.loads(self.solver('io', 'limit.json').read_text()), told)
        self.assertNotEqual(seen['first'], 0)  # the evaluator stopped its first call
        self.assertEqual(seen['grace'], 0)
        # The call that ran at the cap was stopped as a pause stops one, and certified up to the
        # stop; the grace's call was metered too, and the cap did not stop it again.
        calls = json.loads(self.solver('state.json').read_text())['calls']
        self.assertEqual([call['state'] for call in calls], ['stopped', 'done'])
        self.assertEqual(calls[0]['stopped_by_cap']['kind'], 'token_cap')
        observed = json.loads(self.solver('call-001', 'observer.json').read_text())
        self.assertEqual((observed['partial'], observed['stopped_by_pause']['kind']), (False, 'token_cap'))
        self.assertEqual(self.answered('call-002'), 2)
        self.assertGreater(result['tokens']['weighted'], grace['tokens_at_cap'])
        self.assertEqual(result['profile']['pause_stopped_calls'], 1)

    def test_the_harness_only_folder(self):
        # The harness gets its problem and its output in io/ beside the work folder, which starts
        # empty; the records keep both folders.
        result = self.grace_run()
        self.assertEqual(result['status'], 'ok', result)
        seen = json.loads(self.solver('proof.md').read_text())
        self.assertEqual(seen['listing'], [])
        self.assertEqual(seen['problem'], 'Prove that 1 + 1 = 2.')
        own, work = Path(seen['own']), Path(seen['work'])
        self.assertEqual((own.name, work.name, own.parent), ('io', 'work', work.parent))
        self.assertEqual(self.solver('io', 'problem.md').read_text(), 'Prove that 1 + 1 = 2.')
        self.assertEqual(self.solver('io', 'ANSWER.md').read_text(), self.solver('proof.md').read_text())
        self.assertTrue(self.solver('io', 'starts.json').is_file())
        self.assertFalse(self.solver('work', 'problem.md').exists())
        self.assertFalse(self.solver('work', 'ANSWER.md').exists())

    def test_no_answer_in_the_grace_is_the_limit(self):
        for grace, outcome, seconds in (('sys.exit(1)', 'failed', 30),
                                        ('pathlib.Path(a.output).write_text(" ")', 'failed', 30),
                                        ('time.sleep(30)', 'deadline', 1)):
            with self.subTest(grace=grace):
                for path in list(self.root.iterdir()):
                    if path.name.startswith(('solver', 'sandbox')): shutil.rmtree(path)
                started = time.monotonic()
                result = self.grace_run(grace, seconds=seconds)
                self.assertEqual((result['status'], result['limit']), ('limit', 'tokens'), result)
                self.assertEqual(result['grace']['outcome'], outcome)
                self.assertLess(time.monotonic() - started, 20)

    def test_the_time_limit_has_no_grace(self):
        result = self.grace_run(problem_token_limit=0, problem_timeout_seconds=2)
        self.assertEqual((result['status'], result['limit']), ('limit', 'time'), result)
        self.assertNotIn('grace', result)
        self.assertFalse(self.solver('io', 'limit.json').exists())

    def test_without_a_grace_the_cap_stops_the_run_at_once(self):
        result = self.grace_run(seconds=0)
        self.assertEqual((result['status'], result['limit']), ('limit', 'tokens'), result)
        self.assertNotIn('grace', result)
        self.assertFalse(self.solver('io', 'limit.json').exists())
        launch = json.loads(self.solver('launch.json').read_text())
        self.assertEqual(launch['limits']['problem_token_limit'], 600)

    def test_a_pause_in_the_grace_goes_on_in_it(self):
        # A pause during the grace's call; Continue starts the harness again (its own folder kept),
        # with what is left of the grace and the limit file written again; its answer counts.
        worker, saved = self.pause_when(lambda work, home: (work.parent / 'io' / 'limit.json').exists())
        first = self.grace_run(environment={'FAKE_RESUMED': '40'})
        worker.join(2)
        self.assertEqual(first['status'], 'paused', first)
        state = json.loads(self.solver('state.json').read_text())
        self.assertEqual(state['status'], 'paused')
        self.assertLess(state['grace']['spent_seconds'], 30)
        runtime.INTERRUPT.clear()
        second = self.grace_run(resume=True)
        self.assertEqual(second['status'], 'ok', second)
        self.assertEqual(second['grace']['outcome'], 'answered')
        self.assertEqual(second['grace']['reached_at'], state['grace']['reached_at'])
        seen = json.loads(self.solver('proof.md').read_text())
        self.assertEqual(seen['starts'], 2)  # the harness-only folder survived the pause
        self.assertNotIn('first', seen)  # the restart went on in the grace at once
        self.assertLess(seen['limit']['grace_seconds'], 30)
        self.assertEqual(seen['limit']['message'],
                         f"Within {seen['limit']['grace_seconds'] / 60:g} minutes, by {seen['limit']['deadline']}.\n")


# A fake exec whose first FAKE_FAILURES processes (counted in FAKE_ROOT) report one of Codex's
# reconnects mid-turn (FAKE_FAILURE: its words) and then answer late; the others answer at once.
FAKE_FLAKY_EXEC = r'''
import json,os,pathlib,sys,time
''' + METER + r'''
root=pathlib.Path(os.environ['FAKE_ROOT']);root.mkdir(parents=True,exist_ok=True)
count=root/'starts';number=int(count.read_text())+1 if count.exists() else 1
count.write_text(str(number));sys.stdin.read()
print(json.dumps({'type':'thread.started','thread_id':'root-thread'}),flush=True)
print(json.dumps({'type':'turn.started'}),flush=True)
usage=meter()
if number<=int(os.environ.get('FAKE_FAILURES','0')):
 print(json.dumps({'type':'error','message':os.environ.get('FAKE_FAILURE',
   'Reconnecting... 1/5 (stream disconnected before completion: idle timeout waiting for websocket)')}),flush=True)
 time.sleep(float(os.environ.get('FAKE_LATE','30')))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Complete proof.'}}),flush=True)
print(json.dumps({'type':'turn.completed','usage':usage}),flush=True)
'''

RESTART_FILE = """\
version: 2
folders: {run: runs/main}
models:
  base_model: {backend: codex, command: [FAKE], model: fake-codex, effort: max, web_search: disabled,
               reasoning_summary: auto, env: ENV}
limits: {problem_timeout_seconds: 60, problem_token_limit: 0, max_parallel_calls: 2}
flows:
  main: {records: folders.run, start: evaluate, nodes: {evaluate: {steps: [solver], next: end}}}
steps:
  solver: {kind: run_harness, api: codex-cli-v1, harness: '"HARNESS"', problem: '"Prove it."',
           models: [base_model], limits: limits}
runner: {sandbox: false, restart_on_model_failure: RESTART, max_model_failure_restarts: MAXIMUM,
         retries: {waits_seconds: [0.05]}}
"""


class ModelFailureRestartTests(GraceHelpers):
    """runner.restart_on_model_failure: a failed model request (here a Codex reconnect) stops the
    run at once and the step runs it again from scratch as a new try, which is scored as any;
    past max_model_failure_restarts the run is discarded; off, the harness sees the failure."""

    def step(self, restart=True, maximum=5, **environment):
        import steps
        import workflow
        from types import SimpleNamespace
        fake = self.fake(FAKE_FLAKY_EXEC, FAKE_ROOT=str(self.root / 'fake-state'), **environment)
        harness = self.root / 'harness'
        harness.mkdir(exist_ok=True)
        (harness / 'harness.py').write_text(textwrap.dedent(self.candidate()))
        path = self.root / 'workflow.yaml'
        path.write_text(RESTART_FILE.replace('FAKE', fake['command'][0]).replace('ENV', json.dumps(fake['env']))
                        .replace('HARNESS', str(harness)).replace('RESTART', json.dumps(restart))
                        .replace('MAXIMUM', str(maximum)))
        loaded, notes = workflow.load(path)
        self.assertEqual([note.text for note in [*notes, *workflow.check(loaded)]
                          if 'runner.' in note.text and 'runner.sandbox' not in note.text], [])
        records = self.root / 'records'
        context = steps.Context(workflow=loaded, flow='main', records=records,
                                place=SimpleNamespace(folder=records / 'solver', round=None),
                                names={}, outputs={}, step_name='solver')
        started = time.monotonic()
        outputs = steps.run_harness(loaded.steps['solver'], context)
        return outputs, records / 'solver', time.monotonic() - started

    def test_a_failed_model_request_restarts_the_run_from_scratch(self):
        outputs, folder, seconds = self.step(FAKE_FAILURES='1')
        self.assertEqual(outputs['status'], 'ok', outputs)
        self.assertLess(seconds, 20)  # stopped at once, not after the fake's 30 s
        self.assertEqual(outputs['output'], 'Complete proof.')
        self.assertEqual(Path(outputs['folder']).name, 'solver-002')
        self.assertEqual((outputs['restarts'], outputs['model_failures']), (1, 1))
        (reason,) = outputs['restart_reasons']
        self.assertEqual(reason['try'], 'solver-001')
        self.assertIn('Reconnecting... 1/5', reason['error'])
        self.assertEqual(outputs['wasted_tokens'], reason['tokens_weighted'])
        # The stopped try stays beside the new one, which started from nothing of it.
        stopped = json.loads((folder / 'solver-001' / 'result.json').read_text())
        self.assertEqual(stopped['status'], 'model_failure')
        self.assertEqual(stopped['model_failure']['call'], 'call-001')
        first = json.loads((folder / 'solver-001' / 'launch.json').read_text())
        second = json.loads((folder / 'solver-002' / 'launch.json').read_text())
        self.assertNotEqual(first['episode'], second['episode'])  # fresh work, io and Codex home
        self.assertEqual(json.loads((folder / 'solver-002' / 'state.json').read_text())['calls'][0]['dir'],
                         'call-001')
        self.assertTrue((folder / 'solver-001' / 'io' / 'problem.md').is_file())

    def test_restarts_run_out_and_the_run_is_discarded(self):
        outputs, folder, _ = self.step(maximum=1, FAKE_FAILURES='9')
        self.assertEqual(outputs['status'], 'discarded', outputs)
        self.assertIn('model failure, no restart left (2 tries)', outputs['error'])
        self.assertEqual((outputs['restarts'], outputs['model_failures']), (1, 2))
        self.assertEqual(sorted(path.name for path in folder.iterdir() if path.name.startswith('solver-')),
                         ['solver-001', 'solver-002'])

    def test_off_the_harness_sees_the_failure(self):
        outputs, folder, _ = self.step(restart=False, FAKE_FAILURES='1', FAKE_LATE='0.2')
        self.assertEqual(outputs['status'], 'ok', outputs)
        self.assertEqual((outputs['restarts'], outputs['model_failures']), (0, 0))
        self.assertEqual(Path(outputs['folder']).name, 'solver-001')

    def test_what_counts_as_a_failed_model_request(self):
        for words in ('Reconnecting... 2/5 (stream disconnected before completion: x)',
                      'Selected model is at capacity. Please try a different model.',
                      'unexpected status 503 Service Unavailable: busy',
                      'exceeded retry limit, last status: 429 Too Many Requests',
                      '{"message": "x", "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 502}}}',
                      'request timed out'):
            with self.subTest(words=words):
                self.assertEqual(cli_episode.model_failure_words([words]), words)
        # The account's (a pause instead), the request's own, and paths are not.
        for words in ("You've hit your usage limit. Try again later.", 'Run codex login',
                      "Codex ran out of room in the model's context window.",
                      'unexpected status 400 Bad Request: invalid input',
                      'Error: cannot read /work/overloaded/notes.md'):
            with self.subTest(words=words):
                self.assertIsNone(cli_episode.model_failure_words([words]))
