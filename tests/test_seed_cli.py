"""The seed speaks real subprocess stdio to a deterministic fake Codex CLI."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "tests/harness_seeds/goal/harness.py"  # the harness searches' goal seed, a fixture
FAKE = r'''
import json, os, pathlib, sys
root = pathlib.Path(os.environ['FAKE_ROOT'])
(root/'server.pid').write_text(str(os.getpid()))
scenario = os.environ.get('FAKE_SCENARIO', 'success')
if scenario=='cli_usage_error':
 print('error: invalid configuration argument',file=sys.stderr)
 sys.exit(2)
dbpath = root/'server-state.json'
db = json.loads(dbpath.read_text()) if dbpath.exists() else {'starts':0,'turns':[],'goal':None}
db['starts'] += 1
with (root/'argv.jsonl').open('a') as f: f.write(json.dumps(sys.argv[1:])+'\n')
def save(): dbpath.write_text(json.dumps(db))
def emit(x): print(json.dumps(x),flush=True)
def reply(m,result): emit({'id':m['id'],'result':result})
def event(method,**p): emit({'method':method,'params':{'threadId':'root-thread',**p}})
def thread(): return {'id':'root-thread','turns':db['turns'],'status':{'type':'idle'}}
def finish():
 t=db['turns'][-1]
 if scenario=='wait':return
 if scenario=='disconnect' and db['starts']==1:
  bad={'type':'agentMessage','id':'bad','phase':'final_answer','text':'Connection error, not a solution.'}
  event('item/completed',turnId=t['id'],item=bad)
  t.update(status='failed',items=[bad],error={'message':'connection reset','codexErrorInfo':'httpConnectionFailed'})
  save(); event('turn/completed',turn=t); sys.exit(7)
 if scenario=='error_wait' and db['starts']==1:
  # An error Codex does not retry, then its failed turn/completed: stdin must stay open between.
  import select
  error={'message':'stream disconnected','codexErrorInfo':'responseStreamDisconnected'}
  event('error',turnId=t['id'],willRetry=False,error=error)
  ready,_,_=select.select([sys.stdin],[],[],0.5)
  if ready and not sys.stdin.readline():
   (root/'early-eof').write_text('stdin closed before the failed turn ended');sys.exit(0)
  t.update(status='failed',error=error);save();event('turn/completed',turn=t);return
 if scenario=='usage_limit' and db['starts']==1:
  # Codex 0.160.0 saves the goal as usageLimited before the error and the failed turn.
  db['goal']['status']='usageLimited';save();event('thread/goal/updated',goal=db['goal'])
  error={'message':"You've hit your usage limit. Try again later.",'codexErrorInfo':'usageLimitExceeded'}
  event('error',turnId=t['id'],willRetry=False,error=error)
  t.update(status='failed',error=error);save();event('turn/completed',turn=t);return
 if scenario=='continue' and len(db['turns'])==1:
  t.update(status='completed',items=[{'type':'agentMessage','phase':'final_answer','text':'Partial work only.'}])
  save(); event('turn/completed',turn=t); return
 if scenario=='complete_empty' and len(db['turns'])==1:
  t.update(status='completed',items=[])
  db['goal']['status']='complete';save()
  event('thread/goal/updated',goal=db['goal']);event('turn/completed',turn=t);return
 if scenario=='subagent':
  emit({'method':'thread/goal/updated','params':{'threadId':'child','goal':{'status':'complete'}}})
  emit({'method':'turn/completed','params':{'threadId':'child','turn':{'id':'child-turn','status':'completed','items':[{'type':'agentMessage','text':'WRONG CHILD ANSWER'}]}}})
 t.update(status='completed',items=[{'type':'agentMessage','id':'final','phase':'final_answer','text':'Complete rigorous solution.\n'}])
 db['goal']['status']='complete';save()
 if scenario=='lost_final' and db['starts']==1: sys.exit(8)
 event('thread/goal/updated',goal=db['goal'])
 event('item/completed',turnId=t['id'],item=t['items'][0])
 event('turn/completed',turn=t)
for line in sys.stdin:
 m=json.loads(line)
 with (root/'requests.jsonl').open('a') as f: f.write(json.dumps(m)+'\n')
 method=m.get('method');p=m.get('params',{})
 if method=='initialized':continue
 if method=='initialize':reply(m,{'userAgent':'fake-codex/0.160.0'})
 elif method in ('thread/start','thread/resume'):
  if method=='thread/resume': assert p['threadId']=='root-thread'
  save();reply(m,{'thread':thread()})
  if scenario=='pre_goal_disconnect' and db['starts']==1:sys.exit(9)
 elif method=='thread/goal/get':reply(m,{'goal':db['goal']})
 elif method=='thread/goal/set':
  db['goal']={**(db['goal'] or {}),**{k:v for k,v in p.items() if k!='threadId'}};save()
  event('thread/goal/updated',goal=db['goal']);reply(m,{'goal':db['goal']})
  if p.get('status')=='active' and db['turns'] and db['turns'][-1]['status']=='inProgress':finish()
 elif method=='turn/start':
  if scenario=='permanent':
   emit({'id':m['id'],'error':{'code':-32602,'message':'invalid model configuration'}});continue
  t={'id':'turn-'+str(len(db['turns'])+1),'status':'inProgress','items':[]};db['turns'].append(t);save()
  event('turn/started',turn=t)
  if scenario=='early_complete':finish()
  reply(m,{'turn':dict(t)})
 else:emit({'id':m.get('id'),'error':{'code':-32601,'message':'unexpected RPC '+str(method)}})
(root/'clean-exit').write_text('stdin EOF')
'''


class SeedCliTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.work = Path(self.folder.name)
        self.copied = self.work / "foreign" / "harness.py"
        self.copied.parent.mkdir()
        shutil.copyfile(SEED, self.copied)
        self.problem = self.work / "problem.md"
        self.problem.write_text("Prove the supplied theorem, including {all} cases.\n")
        self.output = self.work / "ANSWER.md"
        self.binary = self.work / "fake-codex"
        self.binary.write_text(f"#!{sys.executable}\n" + FAKE)
        self.binary.chmod(0o755)
        self.argv = ["--problem", str(self.problem), "--output", str(self.output),
                     "--model", "fixed-model", "--reasoning-effort", "high",
                     "--agent-threads", "4", "--sub-agents", "true", "--codex", str(self.binary)]
        spec = importlib.util.spec_from_file_location("copied_goal_seed", self.copied)
        self.harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.harness)

    def messages(self):
        return [json.loads(x) for x in (self.work / "requests.jsonl").read_text().splitlines()]

    def run_local(self, scenario):
        sleeps = []
        real_sleep = time.sleep
        def wait(seconds):
            if seconds == 600:
                sleeps.append(seconds)
            else:
                real_sleep(seconds)
        with mock.patch.dict(os.environ, {"FAKE_ROOT": str(self.work), "FAKE_SCENARIO": scenario}), \
             mock.patch.object(self.harness.time, "sleep", side_effect=wait), \
             mock.patch.object(self.harness, "IDLE_SECONDS", 0), \
             contextlib.redirect_stderr(io.StringIO()):
            result = self.harness.main(self.argv)
        return result, sleeps

    def test_copied_file_runs_as_standalone_cli_and_pins_all_fixed_settings(self):
        env = dict(os.environ, FAKE_ROOT=str(self.work), FAKE_SCENARIO="success", PYTHONPATH="")
        result = subprocess.run([sys.executable, "-I", str(self.copied), *self.argv],
                                cwd=self.copied.parent, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "Complete rigorous solution.\n")
        self.assertEqual((self.work / 'clean-exit').read_text(), 'stdin EOF')
        argv = json.loads((self.work / "argv.jsonl").read_text().splitlines()[0])
        self.assertEqual(argv[:2], ["app-server", "--stdio"])
        expected = ['model="fixed-model"', 'model_reasoning_effort="high"',
                    'agents.default_subagent_reasoning_effort="high"', 'agents.enabled=true',
                    'features.goals=true', 'features.multi_agent_v2.enabled=true',
                    'features.multi_agent_v2.max_concurrent_threads_per_session=4',
                    'features.multi_agent_v2.expose_spawn_agent_model_overrides=false']
        for setting in expected:
            self.assertIn(setting, argv)
        # Codex 0.160.0 reads any other agents.* key as an agent role and refuses to start.
        self.assertFalse([x for x in argv if x.startswith('agents.expose_spawn')])
        start = next(x for x in self.messages() if x.get('method') == 'thread/start')['params']
        self.assertEqual(start['model'], 'fixed-model')
        self.assertNotIn('sandbox', start)
        self.assertEqual(start['config']['model_reasoning_effort'], 'high')
        # Persistent goals (thread/goal/*) need the goals feature, as the legacy runner set it.
        self.assertIs(start['config']['features']['goals'], True)
        self.assertEqual(start['config']['features']['multi_agent_v2']['max_concurrent_threads_per_session'], 4)
        self.assertNotIn('expose_spawn_agent_model_overrides', start['config']['agents'])
        turn = next(x for x in self.messages() if x.get('method') == 'turn/start')['params']
        self.assertEqual((turn['model'], turn['effort']), ('fixed-model', 'high'))
        # The streaming deltas are opted out of, as the legacy runner did; the transport's
        # policy accepts exactly that (lifecycle and accounting notifications stay).
        init = next(x for x in self.messages() if x.get('method') == 'initialize')['params']
        self.assertEqual(init['capabilities']['optOutNotificationMethods'], [
            'item/agentMessage/delta', 'item/reasoning/textDelta',
            'item/reasoning/summaryTextDelta', 'item/reasoning/summaryPartAdded',
            'item/commandExecution/outputDelta', 'item/fileChange/outputDelta'])
        from cli_policy import FixedPolicy
        FixedPolicy._capabilities(init['capabilities'])
        self.assertIn('{all}', turn['input'][0]['text'])
        state = json.loads(self.output.with_name('ANSWER.md.state.json').read_text())
        self.assertEqual((state['status'], state['thread_id']), ('complete', 'root-thread'))

    def test_the_evaluators_four_arguments_run_one_agent_without_sub_agents(self):
        # The evaluator passes exactly --problem, --output, --model and --reasoning-effort.
        binary = self.work / 'bin' / 'codex'
        binary.parent.mkdir()
        shutil.copyfile(self.binary, binary)
        binary.chmod(0o755)
        env = dict(os.environ, FAKE_ROOT=str(self.work), FAKE_SCENARIO="success", PYTHONPATH="",
                   PATH=str(binary.parent) + os.pathsep + os.environ.get('PATH', ''))
        result = subprocess.run([sys.executable, "-I", str(self.copied), *self.argv[:8]],
                                cwd=self.copied.parent, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "Complete rigorous solution.\n")
        argv = json.loads((self.work / "argv.jsonl").read_text().splitlines()[0])
        for setting in ('agents.enabled=false', 'agents.max_threads=1', 'features.goals=true',
                        'features.multi_agent_v2.enabled=false',
                        'features.multi_agent_v2.max_concurrent_threads_per_session=1',
                        'features.multi_agent_v2.expose_spawn_agent_model_overrides=false',
                        'agents.default_subagent_model="fixed-model"'):
            self.assertIn(setting, argv)
        self.assertFalse([x for x in argv if x.startswith('agents.expose_spawn')])
        start = next(x for x in self.messages() if x.get('method') == 'thread/start')['params']
        self.assertEqual(start['config']['agents'], {
            'enabled': False, 'max_threads': 1, 'default_subagent_model': 'fixed-model',
            'default_subagent_reasoning_effort': 'high'})

    @unittest.skipIf(os.name == 'nt', 'POSIX process termination contract')
    def test_sigterm_keeps_checkpoint_closes_child_and_publishes_no_answer(self):
        env = dict(os.environ, FAKE_ROOT=str(self.work), FAKE_SCENARIO='wait')
        process = subprocess.Popen([sys.executable, '-I', str(self.copied), *self.argv],
                                   env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            path = self.work / 'server-state.json'
            try:
                ready = bool(json.loads(path.read_text()).get('turns'))
            except (OSError, ValueError):
                ready = False
            if ready:
                break
            time.sleep(.01)
        self.assertTrue(ready, 'fake CLI never started its turn')
        process.terminate()
        _, error = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 130, error)
        self.assertFalse(self.output.exists())
        state = json.loads(self.output.with_name('ANSWER.md.state.json').read_text())
        self.assertEqual(state['thread_id'], 'root-thread')
        self.assertEqual((self.work / 'clean-exit').read_text(), 'stdin EOF')
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.work / 'server.pid').read_text()), 0)

    @unittest.skipIf(os.name == 'nt', 'POSIX process termination contract')
    def test_close_waits_up_to_a_minute_for_a_clean_exit(self):
        # A killed app-server leaves its usage uncertain (the run would not count).
        self.assertEqual(self.harness.CLOSE_SECONDS, 60)
        slow = self.work / 'slow-exit'
        slow.write_text(f"#!{sys.executable}\nimport pathlib, sys, time\nsys.stdin.read()\n"
                        "time.sleep(1)\npathlib.Path(sys.argv[1]).write_text('clean')\n")
        slow.chmod(0o755)
        for seconds, clean in ((5, True), (0.2, False)):
            marker = self.work / f'marker-{seconds}'
            with self.subTest(seconds=seconds), mock.patch.object(self.harness, 'CLOSE_SECONDS', seconds):
                server = self.harness.Server([str(slow), str(marker)], self.work,
                                             self.work / 'events.jsonl', self.work / 'stderr.log')
                server.close()
                self.assertEqual((marker.exists(), server.process.returncode == 0), (clean, clean))

    def test_active_goal_without_automatic_continuation_gets_another_turn(self):
        result, sleeps = self.run_local('continue')
        self.assertEqual(result, 0)
        self.assertEqual(sleeps, [])
        turns = [x for x in self.messages() if x.get('method') == 'turn/start']
        self.assertEqual(len(turns), 2)
        self.assertIn('Continue the existing goal', turns[1]['params']['input'][0]['text'])
        self.assertNotIn('Partial', self.output.read_text())

    def test_connection_failure_keeps_same_thread_and_waits_exactly_ten_minutes(self):
        result, sleeps = self.run_local('disconnect')
        self.assertEqual(result, 0)
        self.assertEqual(sleeps, [600])
        methods = [x.get('method') for x in self.messages()]
        self.assertEqual(methods.count('thread/start'), 1)
        self.assertEqual(methods.count('thread/resume'), 1)
        self.assertEqual(methods.count('turn/start'), 2)
        self.assertEqual(self.output.read_text(), 'Complete rigorous solution.\n')
        self.assertEqual(len((self.work/'argv.jsonl').read_text().splitlines()), 2)

    def test_an_error_waits_for_its_failed_turn_before_codex_is_closed(self):
        # Closing Codex's stdin before the failed turn/completed ends the turn as interrupted, and
        # the thread keeps a note of that for the next request.
        result, sleeps = self.run_local('error_wait')
        self.assertEqual((result, sleeps), (0, [600]))
        self.assertFalse((self.work / 'early-eof').exists())
        self.assertEqual(self.output.read_text(), 'Complete rigorous solution.\n')

    def test_usage_limited_goal_is_retried_and_reset_by_a_new_turn(self):
        # Codex 0.160.0 saves a goal whose turn hit the usage limit as usageLimited. That is a
        # retry (the run's pause comes from the transport), never a Stopped; the next start
        # resets the goal: paused, turn/start, active.
        result, sleeps = self.run_local('usage_limit')
        self.assertEqual((result, sleeps), (0, [600]))
        self.assertEqual(self.output.read_text(), 'Complete rigorous solution.\n')
        methods = [x.get('method') for x in self.messages()]
        resumed = methods[methods.index('thread/resume'):]
        self.assertEqual([m for m in resumed if m in ('thread/goal/get', 'thread/goal/set',
                                                      'turn/start')],
                         ['thread/goal/get', 'thread/goal/set', 'turn/start', 'thread/goal/set'])
        sets = [x['params'].get('status') for x in self.messages()
                if x.get('method') == 'thread/goal/set']
        self.assertEqual(sets[-2:], ['paused', 'active'])
        # A goal at its token budget still stops (budgetLimited).
        with self.assertRaises(self.harness.Stopped):
            goal = self.harness.Goal.__new__(self.harness.Goal)
            goal.state, goal.save = {}, lambda: None
            goal.update_goal({'status': 'budgetLimited'})

    def test_lost_completion_is_recovered_from_persistent_thread_without_repeating_work(self):
        result, sleeps = self.run_local('lost_final')
        self.assertEqual((result, sleeps), (0, [600]))
        methods = [x.get('method') for x in self.messages()]
        self.assertEqual(methods.count('turn/start'), 1)
        self.assertEqual(self.output.read_text(), 'Complete rigorous solution.\n')

    def test_thread_checkpoint_survives_disconnect_before_goal_creation(self):
        result, sleeps = self.run_local('pre_goal_disconnect')
        self.assertEqual((result, sleeps), (0, [600]))
        methods = [x.get('method') for x in self.messages()]
        self.assertEqual(methods.count('thread/start'), 1)
        self.assertEqual(methods.count('thread/resume'), 1)

    def test_failure_does_not_publish_error_as_answer(self):
        result, sleeps = self.run_local('permanent')
        self.assertEqual(result, 1)
        self.assertEqual(sleeps, [])
        self.assertFalse(self.output.exists())

    def test_cli_usage_error_does_not_retry_forever(self):
        result, sleeps = self.run_local('cli_usage_error')
        self.assertEqual((result, sleeps), (1, []))
        self.assertFalse(self.output.exists())

    def test_unexecutable_cli_fails_without_connection_retry(self):
        self.binary.chmod(0o600)
        result, sleeps = self.run_local('success')
        self.assertEqual((result, sleeps), (1, []))
        self.assertFalse(self.output.exists())

    def test_complete_goal_without_answer_is_continued(self):
        result, _ = self.run_local('complete_empty')
        self.assertEqual(result, 0)
        self.assertEqual(sum(x.get('method') == 'turn/start' for x in self.messages()), 2)
        self.assertEqual(self.output.read_text(), 'Complete rigorous solution.\n')

    def test_subagent_completion_cannot_publish_root_answer(self):
        result, _ = self.run_local('subagent')
        self.assertEqual(result, 0)
        self.assertNotIn('CHILD', self.output.read_text())

    def test_completion_events_can_arrive_before_turn_start_response(self):
        result, _ = self.run_local('early_complete')
        self.assertEqual(result, 0)
        self.assertEqual(self.output.read_text(), 'Complete rigorous solution.\n')

    def test_checkpoint_rejects_changed_problem_and_finished_restart_spends_nothing(self):
        self.assertEqual(self.run_local('success')[0], 0)
        before = (self.work/'argv.jsonl').read_text()
        self.assertEqual(self.run_local('success')[0], 0)
        self.assertEqual((self.work/'argv.jsonl').read_text(), before)
        self.problem.write_text('Different task')
        self.assertEqual(self.run_local('success')[0], 1)
        self.assertEqual((self.work/'argv.jsonl').read_text(), before)


if __name__ == '__main__':
    unittest.main()
