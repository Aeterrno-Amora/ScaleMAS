"""Store: publish rules, citation weight and ranking, evaluator and submissions, project discovery."""
import os, stat, subprocess, sys, tempfile, time, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scalemas import store  # noqa: E402
from scalemas.store import SUBDIR, Reject, Store, find_root  # noqa: E402

store.USER_CONFIG = ''          # tests see the built-in presets and their own, not those in ~/.config/scalemas

# A submission is a file holding digits; it passes if they sum to 10.  Every run is counted in `runs`.
EVAL = '''import json, sys
open("runs", "a").write("x")
s = open(sys.argv[1]).read().strip()
if s == "crash": raise SystemExit(3)
ok = s.isdigit() and sum(map(int, s)) == 10
print("noise")
print(json.dumps(dict(ok=ok, metrics=dict(n=int(s), digits=len(s)) if ok else {}, summary="n = " + s)))
'''


def project(config=''):
    root = os.path.realpath(tempfile.mkdtemp())
    os.makedirs(os.path.join(root, SUBDIR))
    with open(os.path.join(root, SUBDIR, 'config.yaml'), 'w') as f:
        f.write(config)
    with open(os.path.join(root, 'eval.py'), 'w') as f:
        f.write(EVAL)
    return root


def read(path):
    with open(path) as f:
        return f.read()


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)
    return path


class Rules(unittest.TestCase):
    def setUp(self):
        self.root = project()
        self.st = Store(self.root)

    def test_refs_must_exist_and_be_named(self):
        st = self.st
        self.assertEqual(st.publish('I have measured the baseline', 'data 51,579'), 0)
        with self.assertRaisesRegex(Reject, 'M5 do not exist'):
            st.publish('x', 'M5 helped', ['M5'])
        with self.assertRaisesRegex(Reject, 'not named: M0'):
            st.publish('x', 'M01 and M10 are not it', ['M0'])
        with self.assertRaisesRegex(Reject, 'nope.txt do not exist'):
            st.publish('x', 'nope.txt', ['nope.txt'])
        with self.assertRaisesRegex(Reject, 'not named: eval.py'):
            st.publish('x', 'M0', ['M0', 'eval.py'])
        with self.assertRaisesRegex(Reject, 'body has 4,001 characters; the limit is 4,000'):
            st.publish('x', 'y' * 4001)
        i = st.publish('I have read the evaluator', 'eval.py sums the digits; Message0 gave the baseline',
                       ['message0', 'eval.py', 'M0', ''])
        self.assertEqual(st.msgs[i]['refs'], ['M0', 'eval.py'])
        self.assertEqual(len(st.msgs), 2)          # rejected messages wrote nothing
        self.assertEqual(st.chain(1), [0, 1])

    def test_paths_are_stored_relative_to_the_root(self):
        os.environ['SCALEMAS_AGENT'] = 'a1'          # an agent's paths are relative to its workspace, wherever it runs
        try:
            st = Store(self.root)
        finally:
            del os.environ['SCALEMAS_AGENT']
        os.makedirs(ws := os.path.join(self.root, 'agents', 'a1'))
        write(os.path.join(ws, 'notes.md'), '')
        i = st.publish('I have read the evaluator', 'notes.md on eval.py', ['notes.md', os.path.join(self.root, 'eval.py')])
        self.assertEqual((st.msgs[i]['refs'], st.msgs[i]['author']), (['agents/a1/notes.md', 'eval.py'], 'a1'))
        self.assertTrue(st.abstract(i).startswith('M0 (a1, '))
        self.assertTrue(st.show(i).startswith('=== M0 · a1 · '))
        self.assertNotIn('rationale:', st.show(i))
        self.assertTrue(st.brief(i).startswith('M0 (a1) — '))

    def test_weight_and_ranking(self):
        st = self.st
        st.publish('I have tried a date kernel on mutation weights', 'net zero')            # M0
        st.publish('I have tried a date kernel on trims', 'gain 192')                       # M1
        st.publish('I have combined the trims kernel', 'merged; M1 gave it', ['M1'])        # M2
        st.publish('I have checked the trims kernel', 'reproduced M1 again', ['M1'])        # M3
        g = st.cfg['search']['decay']
        self.assertAlmostEqual(st.weight(1), 0.3 * g + 0.3 * (1 - 0.3 * g))
        self.assertEqual(st.weight(0), 0)
        self.assertEqual(st.rank('date kernel mutation weights')[0], 0)   # text match far better: wins
        self.assertEqual(st.rank('date kernel mutation')[:2], [1, 0])     # closer: the cited message wins
        self.assertEqual(st.rank('unrelated words entirely'), [])         # weight never surfaces a non-match
        self.assertIn('referenced by: M3, M2', st.abstract(1))


class Evaluator(unittest.TestCase):
    def setUp(self):
        self.root = project('evaluator:\n  command: python3 eval.py {path}\n  objectives: [min n]\n')
        self.st = Store(self.root)

    def runs(self):
        p = os.path.join(self.root, 'runs')
        return os.path.getsize(p) if os.path.exists(p) else 0

    def sub(self, text, body='b', refs=()):
        return self.st.publish(f'I have tried {text}', body, refs, submit=write(os.path.join(self.root, f'c{text}.txt'), text))

    def test_submissions(self):
        st = self.st
        with self.assertRaisesRegex(Reject, 'did not pass c12.txt: n = 12'):
            self.sub('12')
        with self.assertRaisesRegex(Reject, r'evaluator failed \(exit 3\)'):
            self.sub('crash')
        with self.assertRaisesRegex(Reject, 'M7 do not exist'):
            self.sub('55', 'b', ['M7'])
        self.assertEqual(self.runs(), 2)                      # refs are checked before evaluating
        self.assertEqual(self.sub('55'), 0)
        self.assertEqual(self.sub('19', 'M0 was 55', ['M0']), 1)
        self.sub('118')
        self.assertEqual(sorted(os.listdir(os.path.join(st.dir, 'submissions'))),
                         ['M0-c55-eval.json', 'M0-c55.txt', 'M1-c19-eval.json', 'M1-c19.txt', 'M2-c118-eval.json', 'M2-c118.txt'])
        self.assertEqual(st.msgs[1]['submit'], dict(path=f'{SUBDIR}/submissions/M1-c19.txt'))
        self.assertEqual(st.result(1), dict(ok=True, metrics=dict(n=19, digits=2), summary='n = 19'))
        self.assertEqual(st.best_state(), dict(rejudging=None, best={'min n': dict(id=1, metrics=dict(n=19, digits=2))}))
        self.assertFalse(os.stat(os.path.join(self.root, st.msgs[1]['submit']['path'])).st_mode & stat.S_IWUSR)
        self.assertEqual(st.bests(), [('min n', 1)])
        self.assertEqual(st.ordered('', ('min', 'n')), [1, 0, 2])
        self.assertIn('[best for min n] I have tried 19\n  submit: .substrate/submissions/M1-c19.txt passed: n 19, digits 2', st.abstract(1, ['min n']))

    def test_objective_needs_its_metric(self):
        st = Store(project('evaluator:\n  command: python3 eval.py {path}\n  objectives: [max score]\n'))
        with self.assertRaisesRegex(Reject, 'reported no number for score'):
            st.publish('s', 'b', submit=write(os.path.join(st.root, 'c.txt'), '55'))
        self.assertEqual(os.listdir(os.path.join(st.dir, 'submissions')), [])   # no copy left behind

    def test_tracks_and_pass_fail(self):
        st = Store(project('evaluator:\n  sums:\n    command: python3 eval.py {path}\n    objectives: [max n]\n'
                           '  any:\n    command: python3 eval.py {path}\n'))
        f = write(os.path.join(st.root, 'c.txt'), '55')
        with self.assertRaisesRegex(Reject, 'needs a track, one of: sums, any'):
            st.publish('s', 'b', submit=f)
        st.publish('s', 'b', submit=f, track='sums')
        st.publish('s', 'b', submit=f, track='any')
        st.publish('s', 'b', submit=write(f, '91'), track='any')
        self.assertEqual(st.bests(), [('sums: max n', 0), ('any: newest passed', 2)])
        self.assertIn('submit: .substrate/submissions/M2-c.txt [any] passed', st.abstract(2))

    def test_timeout_kills_the_evaluator(self):
        st = Store(project('evaluator:\n  command: sleep 60 | sleep 60\n  timeout: 1\n'))
        t = time.time()
        with self.assertRaisesRegex(Reject, 'timed out after 1 s'):
            st.publish('s', 'b', submit=write(os.path.join(st.root, 'c.txt'), '55'))
        self.assertLess(time.time() - t, 10)

    def test_bad_config(self):
        with self.assertRaisesRegex(Reject, 'objective .least n. must read'):
            Store(project('evaluator:\n  command: x\n  objectives: [least n]\n'))

    def test_rejudge(self):
        with self.assertRaisesRegex(Reject, 'allow_edit'):
            self.st.rejudge()
        root = project('evaluator:\n  command: python3 eval.py {path}\n  objectives: [min n]\n  allow_edit: true\n')
        st = Store(root)
        st.publish('try 55', 'b', submit=write(os.path.join(root, 'c55.txt'), '55'))
        st.publish('try 19', 'b', submit=write(os.path.join(root, 'c19.txt'), '19'))
        self.assertEqual(st.bests(), [('min n', 1)])
        # Fix evaluator bug: reject n < 50
        write(os.path.join(root, 'eval.py'),
              'import json, sys\n'
              's = open(sys.argv[1]).read().strip()\n'
              'ok = s.isdigit() and sum(map(int, s)) == 10 and int(s) >= 50\n'
              'print(json.dumps(dict(ok=ok, metrics=dict(n=int(s) + 1) if ok else {}, summary="strict n = " + s)))\n')
        _, res = st.rejudge()
        self.assertEqual([(i, r['ok'], old != r) for i, _, old, r in res], [(0, True, True), (1, False, True)])
        self.assertEqual(st.bests(), [('min n', 0)])
        self.assertEqual(st.result(0)['metrics'], {'n': 56})
        self.assertIn('failed (rejudged)', st.abstract(1))
        self.assertIn('failed (rejudged) — strict n = 19', st.show(1))
        self.assertEqual(Store(root).bests(), [('min n', 0)])         # a fresh Store sees the rejudged state
        self.assertFalse(st.rejudging())
        # Restoring the evaluator brings M1 back on rejudge; a crash or a missing file fails a submission
        write(os.path.join(root, 'eval.py'), EVAL)
        st.publish('try crash', 'b', submit=write(os.path.join(root, 'c3.txt'), '1234'))
        os.chmod(cp := os.path.join(root, st.msgs[2]['submit']['path']), 0o644)
        write(cp, 'crash')
        _, res = st.rejudge()
        self.assertEqual([r['ok'] for *_, r in res], [True, True, False])
        self.assertIn('the evaluator failed (exit 3)', st.result(2)['summary'])
        self.assertEqual(st.bests(), [('min n', 1)])

    def test_rejudging(self):
        """A rejudge clears its tracks' bests and rebuilds them as it goes; one runs at a time."""
        st = Store(project('evaluator:\n  command: python3 eval.py {path}\n  objectives: [min n]\n  allow_edit: true\n'))
        st.publish('try 55', 'b', submit=write(os.path.join(st.root, 'c.txt'), '55'))
        with st.lock():
            st.write_json(st.best_file, dict(rejudging=os.getpid(), best={}))     # this process is rejudging
        self.assertTrue(st.rejudging())
        with self.assertRaisesRegex(Reject, 'already running'):
            st.rejudge()
        st.publish('try 19', 'b', submit=write(os.path.join(st.root, 'c.txt'), '19'))
        self.assertEqual(st.bests(), [('min n', 1)])          # published during the rejudge
        st.publish('try 46', 'b', submit=write(os.path.join(st.root, 'c.txt'), '46'))
        self.assertEqual(st.bests(), [('min n', 1)])
        dead = subprocess.Popen(['true'])
        dead.wait()
        with st.lock():
            st.write_json(st.best_file, dict(rejudging=dead.pid, best={}))
        self.assertFalse(st.rejudging())                      # its process died
        st.rejudge()
        self.assertEqual(st.best_state(), dict(rejudging=None, best={'min n': dict(id=1, metrics=dict(n=19, digits=2))}))

    def test_rejudge_multitrack(self):
        root = project('evaluator:\n  a:\n    command: python3 eval.py {path}\n    allow_edit: true\n'
                       '  b:\n    command: python3 eval.py {path}\n')
        st = Store(root)
        f = write(os.path.join(root, 'c.txt'), '55')
        st.publish('s', 'b', submit=f, track='a')
        st.publish('s', 'b', submit=f, track='b')
        with self.assertRaisesRegex(Reject, "Track 'b' does not allow editing"):
            st.rejudge('b')
        targets, res = st.rejudge()
        self.assertEqual(targets, ['a'])
        self.assertEqual([i for i, *_ in res], [0])


class Discovery(unittest.TestCase):
    def test_find_root_walks_up(self):
        root = project()
        sub = os.path.join(root, 'agents', 'a1')
        os.makedirs(sub)
        self.assertEqual(find_root(sub), root)
        with self.assertRaisesRegex(Reject, 'scalemas init'):
            find_root(tempfile.mkdtemp())


if __name__ == '__main__':
    unittest.main()
