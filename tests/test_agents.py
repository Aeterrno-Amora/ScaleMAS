"""Agents: prompt rendering, presets and generated CLI configs (the MCP command must really serve; Codex must
accept the overrides), launching into tmux windows, tell/ps/stop, states, and the loop runner, all driven against fake
`claude` / `codex` / `agy` executables and a private tmux server."""
import json, os, shlex, shutil, stat, subprocess, sys, tempfile, time, tomllib, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from scalemas import agents, cli  # noqa: E402
agents.CLAUDE_JSON = os.path.join(tempfile.mkdtemp(), '.claude.json')     # not the user's
from scalemas.store import SUBDIR, Store  # noqa: E402
from test_store import project, read, write  # noqa: E402

# Logs its arguments and environment, prints events like the real CLIs' JSON output, then logs stdin lines.
FAKE = '''#!/usr/bin/env python3
import json, os, sys
def log(x):
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps(x) + "\\n")
log(dict(argv=sys.argv[1:], agent=os.environ.get("SCALEMAS_AGENT"), timeout=os.environ.get("MCP_TOOL_TIMEOUT"),
         proxy=os.environ.get("HTTPS_PROXY"), cwd=os.getcwd()))
if os.path.basename(sys.argv[0]) == "agy":
    print(json.dumps({"event": "init", "conversation_id": "C-9"}))
else:
    print(json.dumps({"type": "thread.started", "thread_id": "T-123"}))
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "did round"}]}}), flush=True)
if os.environ.get("FAKE_TUI"):
    for line in sys.stdin:
        log(dict(typed=line.strip()))
'''


def tool_project(evaluator='  command: python3 eval.py {path}\n  objectives: [min n]\n', agents_yaml=''):
    root = project('workspace: w/{name}\n' + (f'evaluator:\n{evaluator}' if evaluator else '') + agents_yaml)
    write(os.path.join(root, SUBDIR, 'GOAL.md'), '<!-- template comment -->\nFind n. Work in {{workspace}} of {{root}}; keep {{x}}.\n')
    return Store(root)


PRESETS = '''agents:
  fable:
    cli: claude
    args: [--x]
    config: |
      {"model": "fable", "effortLevel": "xhigh"}
  astra:
    cli: codex
    env: {HTTPS_PROXY: "socks5h://127.0.0.1:1080"}
    config: |
      model = "gpt-6.2-astra"
      [shell_environment_policy]
      exclude = ["HTTPS_PROXY"]
      [projects."/tmp/x.y"]
      trust_level = "trusted"
  carbon:
    cli: agy
    args: [--y]
    config: |
      {"model": "Gemini 4 Carbon (High)"}
'''


def serve_publish(srv, cwd, **args):
    """Output of the configured MCP server, started in `cwd`, for one publish_message call."""
    call = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(
        name='publish_message', arguments=dict(subject='s', body='see notes.md', **args)))
    return subprocess.run([srv['command']] + srv['args'], capture_output=True, text=True, cwd=cwd,
                          env=dict(os.environ, **srv['env']), input=json.dumps(call)).stdout


def rec(st, preset, name, **kw):
    return {**agents.preset(st, preset), 'name': name, 'brief': '', 'mode': 'interactive', 'rounds': 0, **kw}


class Prompt(unittest.TestCase):
    def test_blocks(self):
        st = tool_project()
        p = agents.render_prompt(st, 'a1', dict(brief='Try primes.'))
        self.assertIn(f'Find n. Work in w/a1 of {st.root}; keep {{{{x}}}}.', p)
        self.assertNotIn('template comment', p)
        self.assertIn('6. SUBMIT what you build', p)
        self.assertIn('the best submission for each objective (min n)', p)
        self.assertNotIn('`track`', p)
        self.assertNotIn('unattended', p)
        self.assertIn('# Notes from the human\n\nTry primes.', p)
        self.assertIn('`w/a1`', p)
        self.assertNotIn('{{name', p)
        self.assertNotIn('rejudge_submissions', p)
        p = agents.render_prompt(tool_project('  a:\n    command: x\n    allow_edit: true\n  b:\n    command: y\n    objectives: [max s]\n'),
                                 'a1', dict(mode='loop'))
        self.assertIn('and `track` set to one of "a", "b"', p)
        self.assertIn('(a: pass/fail; b: max s)', p)
        self.assertIn('Only edit the following evaluator without changing the command: a: `x`.', p)
        self.assertIn('rejudge_submissions', p)
        self.assertNotIn('`y`', p)
        self.assertIn('You run unattended, in rounds', p)
        p = agents.render_prompt(tool_project(None), 'a1', {})
        self.assertNotIn('SUBMIT', p)
        self.assertNotIn('Notes from the human', p)
        self.assertNotIn('best submissions', p)


class Configs(unittest.TestCase):
    def test_presets(self):
        st = tool_project(agents_yaml=PRESETS)
        self.assertEqual(agents.preset(st, 'fable')['model'], 'fable')
        self.assertEqual(agents.preset(st, 'astra')['model'], 'gpt-6.2-astra')
        self.assertEqual(agents.preset(st, 'carbon')['model'], 'Gemini 4 Carbon (High)')
        self.assertEqual(agents.preset(st, 'claude'), dict(preset='claude', cli='claude', args=[], config='', env={},
                                                           model='claude', memory=None))
        with self.assertRaisesRegex(Exception, "Unknown preset 'gemini'; defined: claude, codex, agy, fable, astra, carbon"):
            agents.preset(st, 'gemini')
        bad = tool_project(agents_yaml='agents:\n  b:\n    cli: claude\n    config: "{model: x}"\n')
        with self.assertRaisesRegex(Exception, 'preset b: config is not valid JSON'):
            agents.preset(bad, 'b')
        bad = tool_project(agents_yaml='agents:\n  b:\n    cli: claude\n    memory: lots\n')
        with self.assertRaisesRegex(Exception, "preset b: memory must be a size such as 12G, not 'lots'"):
            agents.preset(bad, 'b')

    def test_memory_scope(self):
        st = tool_project(agents_yaml='agents:\n  big:\n    cli: claude\n    memory: 1.5G\n  small:\n    cli: claude\n    memory: 512MiB\n')
        self.assertEqual(agents.preset(st, 'big')['memory'], 3 * 2**29)
        self.assertEqual(agents.preset(st, 'small')['memory'], 2**29)
        sh = shlex.split(agents.launch(st, rec(st, 'big', 'a1'), dry_run=True))[-1]
        self.assertIn('echo 500 > /proc/self/oom_score_adj; systemd-run --user --scope --collect --quiet --unit '
                      f'{agents.session(st)}-a1.scope -p MemoryHigh={3 * 2**29 * 9 // 10} -p MemoryMax={3 * 2**29} '
                      f'-p MemorySwapMax=0 -p TasksMax={agents.TASKS_MAX} -p OOMPolicy=continue -- claude ', sh)
        self.assertNotIn('systemd-run', agents.launch(st, rec(st, 'claude', 'a2'), dry_run=True))

    def test_claude_files_and_mcp_command(self):
        st = tool_project(agents_yaml=PRESETS)
        r = rec(st, 'fable', 'a1')
        agents.prepare(st, r)
        d = os.path.join(st.dir, 'agents', 'a1')
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(json.loads(read(os.path.join(d, 'settings.json')))['effortLevel'], 'xhigh')
        self.assertNotIn('config', json.loads(read(os.path.join(d, 'agent.json'))))
        cmd = agents.command(st, agents.record(st, 'a1'))
        self.assertEqual(cmd, ['claude', '--mcp-config', os.path.join(d, 'mcp.json'), '--settings',
                               os.path.join(d, 'settings.json'), '--x'])
        srv = json.loads(read(os.path.join(d, 'mcp.json')))['mcpServers']['scalemas']
        self.assertIn('Published as M0.', serve_publish(srv, os.path.join(st.root, 'w', 'a1')))
        st.refresh()
        self.assertEqual((st.msgs[0]['author'], st.msgs[0]['model']), ('a1', 'fable'))

    def test_agy_files_and_command(self):
        st = tool_project(agents_yaml=PRESETS)
        agents.prepare(st, rec(st, 'carbon', 'a3'))
        d, ws = os.path.join(st.dir, 'agents', 'a3'), os.path.join(st.root, 'w', 'a3')
        self.assertEqual(agents.command(st, agents.record(st, 'a3')), ['agy', '--settings', os.path.join(d, 'settings.json'),
                                                                      '--y', '-i'])
        self.assertEqual(agents.command(st, agents.record(st, 'a3'), headless=True, resume='C-1')[-5:],
                         ['--output-format', 'stream-json', '--conversation', 'C-1', '-p'])
        self.assertEqual(json.loads(read(os.path.join(d, 'settings.json'))),
                         {'model': 'Gemini 4 Carbon (High)', 'trustedWorkspaces': [ws]})
        srv = json.loads(read(os.path.join(ws, '.agents', 'mcp_config.json')))['mcpServers']['scalemas']
        self.assertEqual(srv['timeoutSeconds'], agents.TOOL_TIMEOUT)
        write(os.path.join(ws, 'notes.md'), '')
        self.assertIn('Published as M0.', serve_publish(srv, ws, refs=['notes.md']))
        st.refresh()
        self.assertEqual((st.msgs[0]['author'], st.msgs[0]['refs']), ('a3', ['w/a3/notes.md']))

    def test_trust_claude(self):
        st = tool_project()
        write(agents.CLAUDE_JSON, json.dumps({'projects': {'/x': {'hasTrustDialogAccepted': True}}, 'theme': 'dark'}))
        agents.trust_claude(st.root)
        conf = json.loads(read(agents.CLAUDE_JSON))
        self.assertEqual(conf['theme'], 'dark')
        self.assertTrue(conf['projects'][st.root]['hasTrustDialogAccepted'])
        self.assertEqual(stat.S_IMODE(os.stat(agents.CLAUDE_JSON).st_mode), 0o600)
        write(agents.CLAUDE_JSON, json.dumps({'projects': {os.path.dirname(st.root): {'hasTrustDialogAccepted': True}}}))
        agents.trust_claude(st.root)                                # a trusted parent covers it
        self.assertNotIn(st.root, json.loads(read(agents.CLAUDE_JSON))['projects'])

    def test_codex_overrides(self):
        st = tool_project(agents_yaml=PRESETS)
        agents.prepare(st, rec(st, 'astra', 'a2'))
        cmd = agents.command(st, agents.record(st, 'a2'), headless=True, resume='T-1')
        self.assertEqual(cmd[:3], ['codex', 'exec', 'resume'])
        self.assertEqual(cmd[-1], 'T-1')
        self.assertIn('model="gpt-6.2-astra"', cmd)
        self.assertIn('projects={"/tmp/x.y" = {trust_level = "trusted"}}', cmd)
        self.assertIn(f'mcp_servers.scalemas.args=["--project", "{st.root}", "serve"]', cmd)
        if not shutil.which('codex'):
            self.skipTest('codex is not installed')
        opts = agents.command(st, agents.record(st, 'a2'))[1:]
        out = subprocess.run(['codex'] + opts + ['mcp', 'list'], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)            # Codex accepts every override
        self.assertRegex(out.stdout, r'scalemas\s+\S+/bin/scalemas\s+--project \S+ serve\s+SCALEMAS_AGENT=\*+, SCALEMAS_MODEL')

    def test_init_project_mcp(self):
        root = os.path.realpath(tempfile.mkdtemp())
        # Pre-existing configs for other servers/settings are preserved across init runs.
        write(os.path.join(root, '.mcp.json'), json.dumps({'mcpServers': {'other': {'command': 'x'}}}))
        os.makedirs(os.path.join(root, '.agents'))
        write(os.path.join(root, '.agents', 'mcp_config.json'), json.dumps({'mcpServers': {'other': {'command': 'y'}}}))
        os.makedirs(os.path.join(root, '.codex'))
        write(os.path.join(root, '.codex', 'config.toml'),
              '# project settings\nmodel = "gpt-5"\n\n[mcp_servers.scalemas]\ncommand = "old"\n\n'
              '[mcp_servers.other]\ncommand = "z"\n')

        res = subprocess.run([agents.BIN, '--project', root, 'init', '--mcp'], capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)                      # --mcp flag was removed

        out = cli.init(root)
        self.assertIn('.mcp.json', out)
        self.assertIn('.codex/config.toml', out)
        self.assertIn('.agents/mcp_config.json', out)

        claude = json.loads(read(os.path.join(root, '.mcp.json')))
        self.assertEqual(claude['mcpServers']['other'], {'command': 'x'})
        self.assertEqual(claude['mcpServers']['scalemas'], {
            'command': agents.BIN, 'args': ['--project', root, 'serve'],
            'env': {'SCALEMAS_AGENT': '${SCALEMAS_AGENT:-human}', 'SCALEMAS_MODEL': '${SCALEMAS_MODEL:-}'}})

        agy = json.loads(read(os.path.join(root, '.agents', 'mcp_config.json')))
        self.assertEqual(agy['mcpServers']['other'], {'command': 'y'})
        self.assertEqual(agy['mcpServers']['scalemas'], {
            'command': agents.BIN, 'args': ['--project', root, 'serve'], 'timeoutSeconds': agents.TOOL_TIMEOUT})

        codex_text = read(os.path.join(root, '.codex', 'config.toml'))
        self.assertIn('# project settings', codex_text)
        codex = tomllib.loads(codex_text)
        self.assertEqual(codex['model'], 'gpt-5')
        self.assertEqual(codex['mcp_servers']['other'], {'command': 'z'})
        self.assertEqual(codex['mcp_servers']['scalemas'], {
            'command': agents.BIN, 'args': ['--project', root, 'serve'],
            'env_vars': ['SCALEMAS_AGENT', 'SCALEMAS_MODEL'], 'tool_timeout_sec': agents.TOOL_TIMEOUT})

        # Re-running init is idempotent.
        cli.init(root)
        self.assertEqual(read(os.path.join(root, '.codex', 'config.toml')), codex_text)

        # The agy/Codex command actually serves and defaults to author human.
        srv = dict(agy['mcpServers']['scalemas'], env={})
        self.assertIn('Published as M0.', serve_publish(srv, root))
        st = Store(root)
        st.refresh()
        self.assertEqual((st.msgs[0]['author'], st.msgs[0]['model']), ('human', ''))

        if shutil.which('codex'):
            codex_home = tempfile.mkdtemp()
            write(os.path.join(codex_home, 'config.toml'),
                  f'[projects.{json.dumps(root)}]\ntrust_level = "trusted"\n')
            got = subprocess.run(['codex', 'mcp', 'get', 'scalemas', '--json'], cwd=root,
                                 env=dict(os.environ, CODEX_HOME=codex_home), capture_output=True, text=True)
            self.assertEqual(got.returncode, 0, got.stderr)
            info = json.loads(got.stdout)
            self.assertEqual(info['transport']['command'], agents.BIN)
            self.assertEqual(info['transport']['args'], ['--project', root, 'serve'])
            self.assertEqual(info['transport']['env_vars'], ['SCALEMAS_AGENT', 'SCALEMAS_MODEL'])
            self.assertEqual(info['tool_timeout_sec'], agents.TOOL_TIMEOUT)


class Fakes(unittest.TestCase):
    """Fake CLIs on PATH and a private tmux server for each test."""

    def setUp(self):
        self.bindir = tempfile.mkdtemp()
        for cli in ('claude', 'codex', 'agy'):
            write(fake := os.path.join(self.bindir, cli), FAKE)
            os.chmod(fake, 0o755)
        self.calls = os.path.join(self.bindir, 'calls')
        self.env = dict(os.environ)
        os.environ.pop('TMUX', None)
        os.environ.update(PATH=self.bindir + os.pathsep + os.environ['PATH'], FAKE_LOG=self.calls,
                          TMUX_TMPDIR=tempfile.mkdtemp())
        agents.PAUSE = 0

    def tearDown(self):
        subprocess.run([*agents.TMUX, 'kill-server'], capture_output=True)
        os.environ.clear()
        os.environ.update(self.env)

    def logged(self, n, timeout=10):
        t = time.time()
        while time.time() - t < timeout:
            lines = read(self.calls).splitlines() if os.path.exists(self.calls) else []
            if len(lines) >= n:
                return [json.loads(x) for x in lines]
            time.sleep(0.2)
        self.fail(f'fewer than {n} log lines: {lines}')


class Windows(Fakes):
    def test_launch_tell_ps_stop(self):
        os.environ['FAKE_TUI'] = '1'
        st = tool_project(agents_yaml=PRESETS)
        names = agents.next_names(st, ['fable', 'astra', 'carbon'])
        self.assertEqual(names, ['fable1', 'astra1', 'carbon1'])
        self.assertIn('started fable1 in window smas-', agents.launch(st, rec(st, 'fable', 'fable1')))
        agents.launch(st, rec(st, 'astra', 'astra1'))
        agents.launch(st, rec(st, 'carbon', 'carbon1'))
        self.assertEqual(agents.windows(st), set(names))
        astra, carbon, fable = sorted(self.logged(3), key=lambda c: c['agent'])
        self.assertTrue(fable['argv'][-1].startswith('You are `fable1`'))
        self.assertEqual(fable['timeout'], str(agents.TOOL_TIMEOUT * 1000))
        self.assertEqual(fable['cwd'], os.path.join(st.root, 'w', 'fable1'))
        self.assertEqual((astra['agent'], astra['proxy']), ('astra1', 'socks5h://127.0.0.1:1080'))
        self.assertEqual(carbon['argv'][-2], '-i')
        self.assertTrue(carbon['argv'][-1].startswith('You are `carbon1`'))
        with self.assertRaisesRegex(Exception, 'fable1 is already running'):
            agents.launch(st, rec(st, 'fable', 'fable1'))
        self.assertEqual(agents.tell(st, 'fable1', 'Look at primes.'), 'fable1: typed into its window')
        self.assertIn({'typed': 'Look at primes.'}, self.logged(4))
        self.assertRegex(agents.ps(st), r'fable1 +fable +fable +interactive +running')
        agents.stop(st, 'fable1')
        self.assertEqual(agents.windows(st), {'astra1', 'carbon1'})
        self.assertRegex(agents.ps(st), r'fable1 .* stopped')
        self.assertEqual(agents.next_names(st, ['fable', 'fable']), ['fable2', 'fable3'])

        # The tmux server dies with the agents; Codex had recorded astra1's session.
        os.environ['CODEX_HOME'] = home = tempfile.mkdtemp()
        os.makedirs(day := os.path.join(home, 'sessions', '2026', '11', '21'))
        write(os.path.join(day, 'rollout-x.jsonl'), json.dumps(dict(
            type='session_meta', payload=dict(id='S-7', cwd=os.path.join(st.root, 'w', 'astra1')))) + '\n')
        subprocess.run([*agents.TMUX, 'kill-server'], check=True)
        self.assertRegex(agents.ps(st), r'astra1 .* interrupted')
        self.assertRegex(agents.ps(st), r'fable1 .* stopped')
        self.assertEqual(agents.select(st, [], {'interrupted'}), ['astra1', 'carbon1'])
        self.assertEqual(agents.stop(st, 'carbon1'), 'carbon1: marked stopped (it was not running)')
        self.assertRegex(agents.ps(st), r'carbon1 .* stopped')
        self.assertEqual(agents.select(st, [], {'interrupted'}), ['astra1'])
        self.assertEqual(agents.select(st, ['*1'], set()), ['astra1', 'carbon1', 'fable1'])
        self.assertEqual(agents.select(st, ['*a*', 'carbon1'], {'stopped'}), ['carbon1', 'fable1'])
        with self.assertRaisesRegex(Exception, r'There is no agent gpt\*'):
            agents.select(st, ['gpt*'], set())
        os.remove(self.calls)
        self.assertIn('resumed astra1 in window', agents.resume(st, 'astra1'))
        self.assertIn(', with the text as its prompt', agents.tell(st, 'carbon1', 'continue'))
        agents.resume(st, 'fable1')
        astra, carbon, fable = sorted(self.logged(3), key=lambda c: c['agent'])
        self.assertEqual((astra['argv'][0], astra['argv'][-1]), ('resume', 'S-7'))    # nothing typed
        self.assertIn('model="gpt-6.2-astra"', astra['argv'])
        self.assertEqual(carbon['argv'][-3:], ['--continue', '-i', 'continue'])
        self.assertEqual(fable['argv'][-1], '--continue')
        self.assertEqual(fable['cwd'], os.path.join(st.root, 'w', 'fable1'))
        self.assertEqual(agents.select(st, [], {'stopped', 'interrupted'}), [])
        self.assertEqual(agents.resume(st, 'astra1'), '')                             # already running
        self.assertEqual(agents.remove(st, 'astra1'), 'astra1: removed; its workspace w/astra1 is kept')
        self.assertEqual(agents.windows(st), {'carbon1', 'fable1'})
        self.assertNotIn('astra1', agents.ps(st))
        self.assertTrue(os.path.isdir(os.path.join(st.root, 'w', 'astra1')))
        self.assertEqual(agents.next_names(st, ['astra']), ['astra2'])

    def test_states_from_hooks_and_markers(self):
        os.environ['FAKE_TUI'] = '1'
        st = tool_project(agents_yaml=PRESETS)
        ws = lambda n: os.path.join(st.root, 'w', n)
        for p in ('fable', 'astra', 'carbon'):
            agents.launch(st, rec(st, p, p + '1'))
        astra = next(c for c in self.logged(3) if c['agent'] == 'astra1')
        state = lambda n: agents.state(st, agents.record(st, n), agents.windows(st))
        hook = lambda cmd: subprocess.run(cmd, shell=True, capture_output=True, text=True, check=True).stdout
        self.assertEqual(state('fable1'), 'running')                        # no hook has run yet

        claude = json.loads(read(os.path.join(st.dir, 'agents', 'fable1', 'settings.json')))
        self.assertEqual(claude['effortLevel'], 'xhigh')                    # the preset's settings are kept
        hook(claude['hooks']['UserPromptSubmit'][0]['hooks'][0]['command'])
        self.assertEqual(state('fable1'), 'working')
        self.assertEqual(claude['hooks']['Notification'][0]['matcher'], 'idle_prompt')
        hook(claude['hooks']['Notification'][0]['hooks'][0]['command'])
        self.assertEqual(state('fable1'), 'idle')
        write(waiting := os.path.join(st.dir, 'agents', 'fable1', 'waiting'), str(os.getpid()))
        self.assertEqual(state('fable1'), 'waiting')
        os.remove(waiting)

        self.assertIn('--dangerously-bypass-hook-trust', astra['argv'])
        codex = tomllib.loads('\n'.join(a for a in astra['argv'] if a.startswith('hooks.')))['hooks']
        hook(codex['UserPromptSubmit'][0]['hooks'][0]['command'])
        self.assertEqual(state('astra1'), 'working')
        hook(codex['Interrupt'][0]['hooks'][0]['command'])
        self.assertEqual(state('astra1'), 'idle')

        agy = json.loads(read(os.path.join(ws('carbon1'), '.agents', 'hooks.json')))['scalemas-activity']
        self.assertEqual(hook(agy['PreInvocation'][0]['command']), '{}\n')   # agy reads the hook's JSON output
        self.assertEqual(state('carbon1'), 'working')

        r = agents.record(st, 'carbon1')                                    # as if carbon1 ran in loop mode
        agents.save_record(st, dict(r, mode='loop'))
        agents.stop(st, 'carbon1')
        self.assertEqual(state('carbon1'), 'stopping')
        self.assertEqual(agents.resume(st, 'carbon1'), 'carbon1: goes on')
        self.assertEqual(state('carbon1'), 'working')
        agents.stop(st, 'carbon1')
        write(os.path.join(st.dir, 'agents', 'carbon1', 'exit_status'), '0\n')     # the loop has ended
        self.assertEqual(state('carbon1'), 'stopped')
        os.remove(os.path.join(st.dir, 'agents', 'carbon1', 'STOP'))
        self.assertEqual(state('carbon1'), 'exited 0')

    def test_attach_sorts_tmux_options_from_attach_flags(self):
        st = tool_project()
        write(fake := os.path.join(self.bindir, 'tmux'), FAKE)     # logs the argv it is run with
        os.chmod(fake, 0o755)
        s = agents.session(st)
        for args, want in [(['-CC'], ['-L', 'scalemas', '-CC', 'attach-session', '-t', f'={s}']),
                           (['fable1', '-r', '-CC', '-T', 'RGB', '-f', 'ignore-size'],
                            ['-L', 'scalemas', '-CC', '-T', 'RGB', 'attach-session', '-t', f'={s}:=fable1', '-r', '-f',
                             'ignore-size'])]:
            subprocess.run([agents.BIN, '--project', st.root, 'attach', *args], check=True, capture_output=True)
            self.assertEqual(self.logged(1)[-1]['argv'], want)
            os.remove(self.calls)


class Loop(Fakes):
    def run_loop(self, preset, rounds, inbox=None):
        st = tool_project(agents_yaml=PRESETS)
        agents.prepare(st, rec(st, preset, 'a1', mode='loop', rounds=rounds))
        if inbox:
            write(os.path.join(st.dir, 'agents', 'a1', 'inbox.md'), inbox)
        agents.run_loop(st, 'a1')
        return st, [c['argv'] for c in self.logged(rounds)]

    def test_claude_rounds_continue_and_inbox(self):
        st, calls = self.run_loop('fable', 3, inbox='Look at primes.')
        self.assertEqual(len(calls), 3)
        self.assertNotIn('--continue', calls[0])
        self.assertIn('Find n.', calls[0][-1])
        self.assertIn('You run unattended, in rounds', calls[0][-1])
        self.assertIn('--continue', calls[1])
        self.assertIn('--settings', calls[1])
        self.assertTrue(calls[1][-1].startswith('Round 2.'))
        self.assertIn('Message from the human running this project:\nLook at primes.', calls[1][-1])
        self.assertNotIn('primes', calls[2][-1])                     # the inbox is delivered once
        self.assertEqual(agents.record(st, 'a1')['round'], 3)
        self.assertIn('text: did round', agents.log(st, 'a1'))

    def test_codex_resumes_its_thread(self):
        st, calls = self.run_loop('astra', 2)
        self.assertEqual(calls[0][0], 'exec')
        self.assertIn('model="gpt-6.2-astra"', calls[1])
        self.assertEqual(calls[1][:2], ['exec', 'resume'])
        self.assertEqual(calls[1][-2], 'T-123')

    def test_agy_resumes_its_conversation(self):
        st, calls = self.run_loop('carbon', 2)
        self.assertEqual(calls[0][-2], '-p')
        self.assertEqual(calls[1][-4:-1], ['--conversation', 'C-9', '-p'])

    def test_stop_file_ends_the_loop(self):
        st = tool_project()
        agents.prepare(st, rec(st, 'claude', 'a1', mode='loop'))
        agents.stop(st, 'a1')
        agents.run_loop(st, 'a1')                                    # returns without running a round
        self.assertNotIn('round', agents.record(st, 'a1'))


if __name__ == '__main__':
    unittest.main()
