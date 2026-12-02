"""MCP stdio server, run the way agent configs run it (`bin/scalemas --project ROOT serve`), driven one request at a
time like an MCP client: tools, abstracts and re-show window, best submissions, waiting searches."""
import json, os, subprocess, sys, tempfile, threading, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from scalemas import agents  # noqa: E402
agents.CLAUDE_JSON = os.path.join(tempfile.mkdtemp(), '.claude.json')     # not the user's
from scalemas.store import SUBDIR, Store  # noqa: E402
from test_store import project, write  # noqa: E402

BIN = os.path.join(os.path.dirname(HERE), 'bin', 'scalemas')


class Client:
    """An MCP client of one server process; responses are matched to requests by id."""

    def __init__(self, argv, cwd=None, agent=None):
        env = dict(os.environ)
        env.pop('SCALEMAS_AGENT', None)
        if agent:
            env['SCALEMAS_AGENT'] = agent
        self.p = subprocess.Popen([BIN] + argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=cwd, env=env)
        self.n, self.got, self.cv = 0, {}, threading.Condition()
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.p.stdout:
            d = json.loads(line)
            with self.cv:
                self.got[d['id']] = d.get('result', d.get('error'))
                self.cv.notify_all()

    def send(self, method, params=None, notify=False):
        self.n += 1
        msg = dict(jsonrpc='2.0', method=method, params=params or {}, **({} if notify else dict(id=self.n)))
        self.p.stdin.write(json.dumps(msg) + '\n')
        self.p.stdin.flush()
        return self.n

    def result(self, rid, timeout=20):
        with self.cv:
            assert self.cv.wait_for(lambda: rid in self.got, timeout), f'no response to request {rid}'
            return self.got[rid]

    def request(self, method, params=None):
        return self.result(self.send(method, params))

    def tool(self, name, **args):
        r = self.request('tools/call', dict(name=name, arguments=args))
        return ('ERROR ' if r['isError'] else '') + r['content'][0]['text']

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)
        self.p.stdout.close()


def publish_as(root, agent, subject):
    subprocess.run([BIN, '--project', root, 'publish', '--subject', subject, '--body', 'b'], check=True,
                   capture_output=True, env=dict(os.environ, SCALEMAS_AGENT=agent))


class Server(unittest.TestCase):
    def test_tools_publish_search_visit(self):
        root = project('evaluator:\n  command: python3 eval.py {path}\n  objectives: [min n]\n')
        c = Client(['--project', root, 'serve'])
        self.assertEqual(c.request('initialize', dict(protocolVersion='2025-06-18'))['protocolVersion'], '2025-06-18')
        c.send('notifications/initialized', notify=True)
        tools = {t['name']: t for t in c.request('tools/list')['tools']}
        self.assertEqual(list(tools), ['publish_message', 'search_board', 'visit_messages'])
        self.assertIn('submit', tools['publish_message']['inputSchema']['properties'])
        self.assertNotIn('track', tools['publish_message']['inputSchema']['properties'])
        self.assertEqual(c.tool('publish_message', subject='I have tested MCP', body='ok'), 'Published as M0.')
        self.assertIn('Not found: M9', c.tool('visit_messages', ids=['M0', 'M9']))
        self.assertTrue(c.tool('publish_message', subject='x', body='y', refs=['M9']).startswith('ERROR'))
        write(os.path.join(root, 'c.txt'), '19')
        out = c.tool('publish_message', subject='I have tested a submission', body='b', submit='c.txt')
        self.assertIn('Published as M1. submit: .substrate/submissions/M1-c.txt passed: n 19, digits 2 — n = 19\nBest for min n: M1 (this one)', out)
        self.assertEqual(c.request('bogus')['code'], -32601)
        c.close()

        c = Client(['--project', root, 'serve'])                  # a new session has seen nothing
        out = c.tool('search_board', query='tested')
        self.assertIn('Best submissions:\nM1 (human, ', out)
        self.assertIn('[best for min n] I have tested a submission\n  submit: .substrate/submissions/M1-c.txt passed', out)
        self.assertIn('1 of 2 matching messages:\nM0 (human, ', out)
        self.assertNotIn('body', out)                              # abstracts only
        self.assertTrue(c.tool('visit_messages', ids=['M0']).startswith('=== M0 · human · '))
        out = c.tool('search_board', query='tested')               # shown recently: ids only
        self.assertIn('Still best, shown to you recently: M1 for min n', out)
        self.assertIn('All 2 matching messages were shown to you in the past 120 minutes: M0, M1', out)
        c.close()

    def test_tracks_and_missing_project(self):
        root = project('evaluator:\n  a:\n    command: x\n  b:\n    command: y\n')
        c = Client(['--project', root, 'serve'])
        props = c.request('tools/list')['tools'][0]['inputSchema']['properties']
        self.assertEqual(props['track']['enum'], ['a', 'b'])
        c.close()
        os.makedirs(ws := os.path.join(project(), 'agents', 'a1'))
        c = Client(['serve'], cwd=ws)                               # the project is found from the cwd
        self.assertEqual(c.tool('publish_message', subject='s', body='b'), 'Published as M0.')
        c.close()
        c = Client(['serve'], cwd=tempfile.mkdtemp())
        self.assertNotIn('submit', c.request('tools/list')['tools'][0]['inputSchema']['properties'])
        self.assertIn('scalemas init', c.tool('publish_message', subject='s', body='b'))
        c.close()

    def test_wait(self):
        root = project('evaluator:\n  command: python3 eval.py {path}\n  objectives: [min n]\n')
        st = Store(root)
        os.makedirs(os.path.join(st.dir, 'agents', 'a1'))
        agents.save_record(st, dict(name='a1', mode='interactive'))
        publish_as(root, 'a2', 'I have found primes')
        c = Client(['--project', root, 'serve'], agent='a1')
        self.assertIn('wait_result: M0 is new to you among the top 8', c.tool('search_board', query='primes', wait=True))

        rid = c.send('tools/call', dict(name='search_board', arguments=dict(query='primes', wait=True)))
        time.sleep(1)
        self.assertNotIn(rid, c.got)                               # M0 was read: nothing new yet
        publish_as(root, 'a1', 'I have found more primes')         # the agent's own message does not count
        publish_as(root, 'a2', 'I have measured trees')            # not among the results for this query
        time.sleep(3)
        self.assertNotIn(rid, c.got)
        publish_as(root, 'a2', 'I have proved primes are infinite')
        out = c.result(rid)['content'][0]['text']
        self.assertTrue(out.startswith('wait_result: M3 is new to you among the top 8 for your query.'), out)

        rid = c.send('tools/call', dict(name='search_board', arguments=dict(query='primes', wait=True)))
        time.sleep(1)
        self.assertTrue(agents.waiting(st, 'a1'))
        self.assertEqual(agents.tell(st, 'a1', 'Look at trees.'), 'a1: delivered to its waiting search')
        self.assertIn('wait_result: a message from the human running this project:\nLook at trees.',
                      c.result(rid)['content'][0]['text'])
        self.assertFalse(agents.waiting(st, 'a1'))
        write(os.path.join(st.dir, 'agents', 'a1', 'inbox.md'), 'Look at roots.')   # queued for a busy agent
        self.assertTrue(c.tool('visit_messages', ids=['M0']).endswith(
            '\n\nMessage from the human running this project:\nLook at roots.'))
        self.assertNotIn('roots', c.tool('visit_messages', ids=['M0']))              # delivered once

        rid = c.send('tools/call', dict(name='search_board', arguments=dict(query='primes', wait=True)))
        time.sleep(1)
        c.send('notifications/cancelled', dict(requestId=rid), notify=True)
        self.assertIn('[board: 4 messages]', c.tool('search_board', query='trees'))   # other calls are not blocked
        time.sleep(3)
        self.assertNotIn(rid, c.got)                               # a cancelled request gets no response

        write(os.path.join(root, 'c.txt'), '19')
        rid = c.send('tools/call', dict(name='search_board', arguments=dict(query='primes', wait=True)))
        subprocess.run([BIN, '--project', root, 'publish', '--subject', 'I have built a candidate', '--body', 'b',
                        '--submit', 'c.txt'], cwd=root, check=True, capture_output=True, env=dict(os.environ, SCALEMAS_AGENT='a2'))
        self.assertIn('wait_result: M4 is a new best submission (min n).', c.result(rid)['content'][0]['text'])

        with st.lock():                     # as a rejudge by this test process starts: bests cleared
            st.write_json(st.best_file, dict(rejudging=os.getpid(), best={}))
        self.assertIn('Best submissions (rejudging): none rejudged yet.', c.tool('search_board', query='candidate'))
        write(os.path.join(root, 'c.txt'), '1234')
        rid = c.send('tools/call', dict(name='search_board', arguments=dict(query='primes', wait=True)))
        subprocess.run([BIN, '--project', root, 'publish', '--subject', 'I have built a better candidate', '--body', 'b',
                        '--submit', 'c.txt'], cwd=root, check=True, capture_output=True, env=dict(os.environ, SCALEMAS_AGENT='a2'))
        time.sleep(3)
        self.assertNotIn(rid, c.got)                               # bests do not wake during a rejudge
        self.assertIn('Best submissions (rejudging):\nM5 ', subprocess.run(
            [BIN, '--project', root, 'search', 'candidate'], check=True, capture_output=True, text=True).stdout)
        with st.lock():
            st.write_json(st.best_file, dict(st.best_state(), rejudging=None))
        time.sleep(3)
        self.assertNotIn(rid, c.got)                               # nor does the rejudge finishing
        publish_as(root, 'a2', 'I have measured roots')          # the next check finds M5
        self.assertIn('wait_result: M5 is a new best submission (min n).', c.result(rid)['content'][0]['text'])

        c.send('tools/call', dict(name='search_board', arguments=dict(query='primes', wait=True)))
        t = time.time()
        c.close()                                                  # the client leaving ends the wait
        self.assertLess(time.time() - t, 5)

    def test_wait_times_out(self):
        root = project('search:\n  wait_hours: 0.0005\n')
        c = Client(['--project', root, 'serve'])
        self.assertIn('wait_result: nothing new in 0.0005 h', c.tool('search_board', query='primes', wait=True))
        c.close()

    def test_rejudge_tool(self):
        root = project('evaluator:\n  a:\n    command: python3 eval.py {path}\n    objectives: [min n]\n    allow_edit: true\n'
                       '  b:\n    command: python3 eval.py {path}\n')
        c = Client(['--project', root, 'serve'])
        tools = {t['name']: t for t in c.request('tools/list')['tools']}
        self.assertIn('rejudge_submissions', tools)
        self.assertEqual(tools['rejudge_submissions']['inputSchema']['properties']['track']['enum'], ['a'])
        write(os.path.join(root, 'c19.txt'), '19')
        write(os.path.join(root, 'c55.txt'), '55')
        c.tool('publish_message', subject='try 55', body='b', submit='c55.txt', track='a')
        c.tool('publish_message', subject='try 19', body='b', submit='c19.txt', track='a')
        write(os.path.join(root, 'eval.py'),
              'import json, sys\n'
              's = open(sys.argv[1]).read().strip()\n'
              'ok = s.isdigit() and sum(map(int, s)) == 10 and int(s) >= 50\n'
              'print(json.dumps(dict(ok=ok, metrics=dict(n=int(s)) if ok else {}, summary="strict")))\n')
        out = c.tool('rejudge_submissions')
        self.assertIn('Rejudged 2 submissions (1 passed, 1 failed, 0 unchanged):', out)
        self.assertIn('M1 [a]: failed — strict', out)
        self.assertIn('Best for a: min n: M0 (n 55)', out)
        self.assertTrue(c.tool('rejudge_submissions', track='b').startswith('ERROR'))
        c.close()


if __name__ == '__main__':
    unittest.main()
