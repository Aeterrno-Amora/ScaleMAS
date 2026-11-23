"""Agents: prompt rendering, per-agent CLI configuration, launching Claude Code, Codex or the Antigravity CLI
(agy) as windows of the project's tmux session, and the loop runner.

Per agent NAME:
  <workspace>               the agent's working directory (config `workspace`, default agents/NAME); for agy
                            also .agents/mcp_config.json, which gives it the board
  .substrate/agents/NAME/   private (0700): agent.json (launch record), prompt.md, env.sh, the CLI config
                            (Claude: mcp.json, settings.json; Codex: config.toml; agy: settings.json), and at
                            run time inbox.md, waiting (while a search waits), log.jsonl, exit_status, and
                            STOP (left by `scalemas stop`)
The agent runs in window NAME of tmux session `smas-<project>`, on ScaleMAS's own tmux server (`tmux -L scalemas`),
apart from your everyday tmux.  Interactive mode starts the CLI's TUI with the prompt as its first message; loop
mode runs headless rounds (`claude -p` / `codex exec` / `agy -p`), each round resuming the previous one with a short
continue prompt plus anything queued with `scalemas tell`.  `resume` restarts a stopped agent in its conversation;
`remove` deletes .substrate/agents/NAME and keeps the workspace.
"""
import glob, json, os, re, shlex, shutil, subprocess, time, tomllib
from .store import Reject

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(HERE), 'bin', 'scalemas')
TOOL_TIMEOUT = 28 * 3600      # seconds an MCP call may take: a waiting search lasts up to wait_hours
CONTINUE = ('Round {r}. Keep working on the task: search the board for what is new since your last round '
            '(results, best submissions, start and hand-off messages), then take the next most valuable piece '
            'of work. Publish as you go.')
PAUSE = 5          # seconds between successful rounds
TMUX = ['tmux', '-L', 'scalemas']


def session(store):
    return 'smas-' + re.sub(r'[^A-Za-z0-9_-]', '_', os.path.basename(store.root))


def target(store, name):
    return f'={session(store)}:={name}'


def adir(store, name):
    return os.path.join(store.dir, 'agents', name)


def record(store, name):
    with open(os.path.join(adir(store, name), 'agent.json')) as f:
        return json.load(f)


def save_record(store, rec):
    """agent.json: the launch record, without the CLI config (kept in its own file)."""
    with open(os.path.join(adir(store, rec['name']), 'agent.json'), 'w') as f:
        json.dump({k: v for k, v in rec.items() if k != 'config'}, f, indent=1)


def render_prompt(store, name, rec):
    goal_file = os.path.join(store.dir, 'GOAL.md')
    goal = ''
    if os.path.isfile(goal_file):
        with open(goal_file) as f:
            goal = f.read()
    goal = re.sub(r'<!--.*?-->', '', goal, flags=re.S).strip()
    if not goal:
        raise Reject(f'{goal_file} is missing or empty: describe the task there first.')
    tracks = store.tracks
    objectives = '; '.join((f'{t}: ' if t else '') + (', '.join(' '.join(o) for o in s['objectives']) or 'pass/fail')
                           for t, s in tracks.items())
    with open(os.path.join(HERE, 'templates', 'prompt.md')) as f:
        t = f.read()
    brief = rec.get('brief', '').strip()
    names = dict(name=name, root=store.root, workspace=store.disp(store.workspace(name)))
    goal = re.sub(r'\{\{(\w+)\}\}', lambda m: names.get(m[1], m[0]), goal)
    for tag, on in (('evaluator', bool(tracks)), ('tracks', bool(tracks) and '' not in tracks),
                    ('loop', rec.get('mode') == 'loop'), ('brief', bool(brief))):
        t = re.sub(r'\{\{#%s\}\}(.*?)\{\{/%s\}\}' % (tag, tag), lambda m: m[1] if on else '', t, flags=re.S)
    vals = dict(names, goal=goal, brief=brief, objectives=objectives, tracks=', '.join(f'"{x}"' for x in tracks),
                wait_hours=str(store.cfg['search']['wait_hours']))
    return re.sub(r'\{\{(\w+)\}\}', lambda m: vals[m[1]], t)


def next_names(store, presets):
    """Default names: each preset's name with its smallest index not used by an agent or a kept workspace, e.g.
    fable1 fable2 astra1.  A preset name ending in a digit gets a hyphen, gpt5-1."""
    taken = set(os.listdir(os.path.join(store.dir, 'agents')))
    names = []
    for p in presets:
        stem, i = p + '-' * p[-1].isdigit(), 1
        while f'{stem}{i}' in taken or os.path.exists(store.workspace(f'{stem}{i}')):
            i += 1
        taken.add(f'{stem}{i}')
        names.append(f'{stem}{i}')
    return names


def preset(store, name):
    """Launch spec of a preset: cli, args, config (the CLI's own config text), env, model."""
    presets = store.cfg['agents']
    if name not in presets:
        raise Reject(f'Unknown preset {name!r}; defined: {", ".join(presets)} (`agents` in ~/.config/scalemas/'
                     'config.yaml or .substrate/config.yaml).')
    p = presets[name] or {}
    cli, conf = p.get('cli'), p.get('config') or ''
    if cli not in ('claude', 'codex', 'agy'):
        raise Reject(f'preset {name}: cli must be claude, codex or agy, not {cli!r}.')
    try:
        model = (tomllib.loads(conf) if cli == 'codex' else json.loads(conf)).get('model') if conf.strip() else None
    except ValueError as e:
        raise Reject(f'preset {name}: config is not valid {"TOML" if cli == "codex" else "JSON"}: {e}')
    return dict(preset=name, cli=cli, args=[str(x) for x in p.get('args') or []], config=conf,
                env={str(k): str(v) for k, v in (p.get('env') or {}).items()}, model=model or name)


def identity(rec):
    return dict(SCALEMAS_AGENT=rec['name'], SCALEMAS_MODEL=rec['model'])


def server(store, rec):
    """The board's MCP server entry, as in mcp.json / mcp_config.json."""
    return dict(command=BIN, args=['--project', store.root, 'serve'], env=identity(rec))


def prepare(store, rec):
    """Write the agent's files.  rec: name, cli, args, config, env, model, and optionally brief, mode, rounds."""
    name, cli, conf = rec['name'], rec['cli'], rec.get('config', '')
    d, ws = adir(store, name), store.workspace(name)
    prompt = render_prompt(store, name, rec)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)              # the CLI config and env may hold credentials
    os.makedirs(ws, exist_ok=True)
    files = {'prompt.md': prompt,
             'env.sh': ''.join(f'export {k}={shlex.quote(v)}\n' for k, v in {**identity(rec), **rec['env']}.items())}
    if cli == 'claude':
        files['mcp.json'] = json.dumps({'mcpServers': {'scalemas': server(store, rec)}}, indent=1)
    if cli == 'agy':
        # agy has no per-session MCP option; its workspace config, <workspace>/.agents/mcp_config.json, adds the
        # board for this agent alone (https://antigravity.google/docs/mcp/).  Its servers start in the workspace.
        os.makedirs(os.path.join(ws, '.agents'), exist_ok=True)
        with open(os.path.join(ws, '.agents', 'mcp_config.json'), 'w') as fh:
            json.dump({'mcpServers': {'scalemas': dict(server(store, rec), timeoutSeconds=TOOL_TIMEOUT)}}, fh, indent=1)
        # A new workspace would otherwise stop the TUI at agy's trust dialog; --settings are never saved.
        settings = json.loads(conf) if conf.strip() else {}
        settings['trustedWorkspaces'] = settings.get('trustedWorkspaces', []) + [ws]
        files['settings.json'] = json.dumps(settings, indent=1)
    elif conf.strip():
        files['config.toml' if cli == 'codex' else 'settings.json'] = conf
    for f in ('settings.json', 'config.toml'):
        if f not in files and os.path.exists(p := os.path.join(d, f)):
            os.remove(p)
    for f, text in files.items():
        with open(os.path.join(d, f), 'w') as fh:
            fh.write(text)
    save_record(store, rec)


def toml_key(k):
    return k if re.fullmatch(r'[A-Za-z0-9_-]+', k) else json.dumps(k, ensure_ascii=False)


def toml_value(v):
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return '[' + ', '.join(map(toml_value, v)) + ']'
    if isinstance(v, dict):
        return '{' + ', '.join(f'{toml_key(k)} = {toml_value(x)}' for k, x in v.items()) + '}'
    return v.isoformat()            # TOML dates and times


def overrides(conf, prefix=''):
    """Codex `-c key=value` arguments equivalent to a parsed config.toml.  Codex's dotted key paths cannot quote
    a segment, so a table with a non-bare key is passed whole as an inline table."""
    out = []
    for k, v in conf.items():
        if isinstance(v, dict) and v and all(re.fullmatch(r'[A-Za-z0-9_-]+', x) for x in v):
            out += overrides(v, f'{prefix}{k}.')
        else:
            out += ['-c', f'{prefix}{k}={toml_value(v)}']
    return out


def command(store, rec, headless=False, resume=None):
    """argv of the agent's CLI, without the prompt.  The CLI config comes from rec['config'] if present (a launch),
    else from the agent's files.  resume: None for a new conversation; else True (Claude and agy: --continue, the
    newest conversation in the workspace) or a Codex thread or agy conversation id.  An interactive Codex resume
    needs the id.  The prompt goes after the returned argv (for agy, as the value of its last flag)."""
    d = adir(store, rec['name'])
    if rec['cli'] in ('claude', 'agy'):
        cmd = [rec['cli']] + (['--mcp-config', os.path.join(d, 'mcp.json')] if rec['cli'] == 'claude' else [])
        s = os.path.join(d, 'settings.json')
        if rec['cli'] == 'agy' or (rec['config'].strip() if 'config' in rec else os.path.exists(s)):
            cmd += ['--settings', s]
        cmd += rec['args']
        if rec['cli'] == 'agy':
            return cmd + (['--output-format', 'stream-json'] if headless else []) + (
                ['--conversation', resume] if isinstance(resume, str) else ['--continue'] if resume else []) + (
                ['-p'] if headless else ['-i'])
        return cmd + (['-p', '--output-format', 'stream-json', '--verbose'] if headless else []) + (
            ['--continue'] if resume else [])
    if 'config' in rec:
        conf = rec['config']
    elif os.path.exists(c := os.path.join(d, 'config.toml')):
        with open(c) as f:
            conf = f.read()
    else:
        conf = ''
    opts = overrides(tomllib.loads(conf))
    opts += overrides({'mcp_servers': {'scalemas': dict(server(store, rec), tool_timeout_sec=TOOL_TIMEOUT)}})
    opts += rec['args']
    if not headless:
        return ['codex'] + (['resume'] + opts + [resume] if resume else opts)
    if resume:
        return ['codex', 'exec', 'resume'] + opts + ['--json', '--skip-git-repo-check'] + (
            ['--last'] if resume is True else [resume])
    return ['codex', 'exec'] + opts + ['--json', '--skip-git-repo-check']


def codex_session(ws):
    """Id of the newest Codex session started in directory ws, from Codex's session files."""
    files = glob.glob(os.path.join(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'), 'sessions',
                                   '*', '*', '*', 'rollout-*.jsonl'))
    for f in sorted(files, key=os.path.getmtime, reverse=True):
        with open(f) as fh:
            try:
                meta = json.loads(fh.readline())['payload']
            except (ValueError, KeyError):
                continue
        if meta.get('cwd') == ws:
            return meta['id']


def windows(store):
    r = subprocess.run([*TMUX, 'list-windows', '-t', '=' + session(store), '-F', '#{window_name}'],
                       capture_output=True, text=True)
    return set(r.stdout.split()) if r.returncode == 0 else set()


def launch(store, rec, dry_run=False):
    """Start a new agent in its tmux window.  rec: as for prepare.  dry_run: write nothing, return the command."""
    name = rec['name']
    if name in windows(store):
        raise Reject(f'{name} is already running (tmux window {session(store)}:{name}).')
    rec = dict(rec, started=time.strftime('%Y-%m-%d %H:%M'), mode=rec.get('mode') or 'interactive')
    if dry_run:
        render_prompt(store, name, rec)          # validates GOAL.md and the workspace
    else:
        prepare(store, rec)
    return start(store, rec, dry_run=dry_run)


def agent_names(store):
    """Agents with a launch record, fable2 before fable10."""
    return sorted((n for n in os.listdir(os.path.join(store.dir, 'agents'))
                   if os.path.exists(os.path.join(adir(store, n), 'agent.json'))),
                  key=lambda n: [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', n)])


def stopped(store, name):
    """Whether `scalemas stop` marked the agent, which `resume --all` then leaves alone."""
    return os.path.exists(os.path.join(adir(store, name), 'STOP'))


def resumable(store):
    """Agents that `resume --all` restarts: not stopped, and with no window or an exited CLI."""
    live = windows(store)
    return [n for n in agent_names(store) if not stopped(store, n)
            and (n not in live or os.path.exists(os.path.join(adir(store, n), 'exit_status')))]


def resume(store, name):
    """Restart an agent in its conversation, in a new window: an interactive agent's CLI reopens the conversation
    with the prompt "continue"; a loop agent goes on with its next round."""
    rec, d = record(store, name), adir(store, name)
    if name in windows(store):
        if not os.path.exists(os.path.join(d, 'exit_status')):
            raise Reject(f'{name} is running.')
        subprocess.run([*TMUX, 'kill-window', '-t', target(store, name)], capture_output=True)
    conv = True
    if rec['cli'] == 'codex' and rec['mode'] != 'loop':
        conv = codex_session(store.workspace(name))
        if not conv:
            raise Reject(f'{name}: no Codex session found for {store.workspace(name)}.')
    return start(store, rec, conv)


def start(store, rec, resume=None, dry_run=False):
    """Run the agent's CLI (or its loop) in a new window, the session's first window starting the session."""
    name, d = rec['name'], adir(store, rec['name'])
    if not dry_run:
        for f in ('STOP', 'exit_status', 'waiting'):
            if os.path.exists(p := os.path.join(d, f)):
                os.remove(p)
    q = shlex.quote
    sh = f'. {q(os.path.join(d, "env.sh"))}; '
    if rec['cli'] == 'claude':
        sh += f'export MCP_TOOL_TIMEOUT={TOOL_TIMEOUT * 1000}; '
    if rec['mode'] == 'loop':
        sh += shlex.join([BIN, '--project', store.root, '_loop', name])
    elif resume:
        sh += shlex.join(command(store, rec, resume=resume) + ['continue'])
    else:
        sh += shlex.join(command(store, rec)) + f' "$(cat {q(os.path.join(d, "prompt.md"))})"'
    sh += f'; echo $? > {q(os.path.join(d, "exit_status"))}; echo "[agent exited]"; exec bash'  # keep the window and any error
    s, ws = session(store), store.workspace(name)
    exists = subprocess.run([*TMUX, 'has-session', '-t', '=' + s], capture_output=True).returncode == 0
    argv = TMUX + (['new-window', '-d', '-t', f'={s}:'] if exists else ['new-session', '-d', '-s', s]) + [
        '-n', name, '-c', ws, sh]
    if dry_run:
        return shlex.join(argv)
    subprocess.run(argv, check=True)
    return (f'{"resumed" if resume else "started"} {name} in window {s}:{name} of tmux -L scalemas: '
            f'{rec["preset"]} ({rec["mode"]}), workspace {store.disp(ws)}')


def run_loop(store, name):
    """Loop mode, run inside the agent's window: headless rounds until a STOP file appears (the agent's or
    .substrate/STOP), the round limit is reached, or five rounds in a row fail."""
    from .server import take_inbox
    rec, d = record(store, name), adir(store, name)
    log = os.path.join(d, 'log.jsonl')
    r, fails = rec.get('round', 0), 0
    while not any(os.path.exists(f) for f in (os.path.join(d, 'STOP'), os.path.join(store.dir, 'STOP'))):
        if rec.get('rounds') and r >= rec['rounds']:
            break
        r += 1
        if r == 1:
            with open(os.path.join(d, 'prompt.md')) as f:
                prompt = f.read()
        else:
            prompt = CONTINUE.format(r=r)
            if note := take_inbox(d):
                prompt += '\n\nMessage from the human running this project:\n' + note
        resume = None if r == 1 else (rec.get('thread') or True)
        start = os.path.getsize(log) if os.path.exists(log) else 0
        print(f'[{time.strftime("%H:%M:%S")}] round {r} starts', flush=True)
        with open(log, 'a') as f:
            code = subprocess.run(command(store, rec, headless=True, resume=resume) + [prompt], cwd=store.workspace(name),
                                  stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT).returncode
        print(f'[{time.strftime("%H:%M:%S")}] round {r} ended with status {code}', flush=True)
        if rec['cli'] != 'claude' and not rec.get('thread'):
            with open(log) as f:
                f.seek(start)
                rec['thread'] = next((m[1] for m in re.finditer(r'"(?:thread|conversation)_id"\s*:\s*"([^"]+)"',
                                                                f.read())), None)
        rec['round'] = r
        save_record(store, rec)
        fails = fails + 1 if code else 0
        if fails >= 5:
            print('five failed rounds in a row; stopping', flush=True)
            break
        time.sleep(min(600, 30 * 2 ** fails) if fails else PAUSE)


def waiting(store, name):
    """Whether one of the agent's searches is waiting (its server wrote the marker and is still alive)."""
    try:
        with open(os.path.join(adir(store, name), 'waiting')) as f:
            os.kill(int(f.read()), 0)
        return True
    except (OSError, ValueError):
        return False


def stop(store, name, now=False):
    """Mark the agent stopped and end it: a loop agent after its current round unless now, others at once."""
    if not os.path.isdir(adir(store, name)):
        raise Reject(f'There is no agent {name}.')
    open(os.path.join(adir(store, name), 'STOP'), 'w').close()     # also ends a loop
    if name not in windows(store):
        return f'{name}: marked stopped (it was not running)'
    if record(store, name).get('mode') == 'loop' and not now:
        return f'{name}: will stop after its current round'
    subprocess.run([*TMUX, 'kill-window', '-t', target(store, name)], capture_output=True)
    return f'{name}: stopped'


def remove(store, name):
    """Stop the agent and delete its files under .substrate/agents, so that ps and resume no longer know it.  Its
    workspace stays."""
    d = adir(store, name)
    if not os.path.isdir(d):
        raise Reject(f'There is no agent {name}.')
    subprocess.run([*TMUX, 'kill-window', '-t', target(store, name)], capture_output=True)
    shutil.rmtree(d)
    return f'{name}: removed; its workspace {store.disp(store.workspace(name))} is kept'


def tell(store, name, text):
    """Loop agents get the text with their next round, or at once if a search is waiting; so do interactive
    agents whose search is waiting.  Other interactive agents get it typed into their TUI."""
    if record(store, name).get('mode') == 'loop' or waiting(store, name):
        with open(os.path.join(adir(store, name), 'inbox.md'), 'a') as f:
            f.write(text.strip() + '\n')
        return f'{name}: ' + ('delivered to its waiting search' if waiting(store, name) else 'queued for its next round')
    t = target(store, name)
    subprocess.run([*TMUX, 'send-keys', '-t', t, '-l', text], check=True)
    time.sleep(0.5)
    subprocess.run([*TMUX, 'send-keys', '-t', t, 'Enter'], check=True)
    return f'{name}: typed into its window'


def attach(store, args):
    """Replace this process with a tmux client of the project's session; inside another server's pane, a nested
    one.  args: [NAME] [OPTIONS]; NAME selects the agent's window.  tmux's own options that matter for a client,
    -C/-CC, -u, -2, -v and -T FEATURES, go before its command; the others are attach-session's, such as -r
    (read-only) or -d (detach other clients), and go after it."""
    t = '=' + session(store)
    if args and not args[0].startswith('-'):
        t = target(store, args.pop(0))
    opts, flags = [], []
    while args:
        a = args.pop(0)
        if re.fullmatch(r'-[2Cuv]+|-T.*', a):
            opts += [a] + ([args.pop(0)] if a == '-T' and args else [])
        else:
            flags.append(a)
    os.execvp('tmux', [*TMUX, *opts, 'attach-session', '-t', t, *flags])


def ps(store):
    store.refresh()
    by, last = {}, {}
    for m in store.msgs:
        by[m['author']] = by.get(m['author'], 0) + 1
        last[m['author']] = m['time']
    rows, live = [], windows(store)
    for name in agent_names(store):
        rec = record(store, name)
        state = 'running' if name in live else 'stopped' if stopped(store, name) else 'interrupted'
        if state == 'running' and os.path.exists(f := os.path.join(adir(store, name), 'exit_status')):
            with open(f) as fh:
                state = f'exited {fh.read().strip()}, shell open'
        elif state == 'running' and waiting(store, name):
            state = 'running, waiting'
        rows.append([name, rec['preset'], rec['model'], rec['mode'], state, f'round {rec.get("round", "-")}',
                     f'msgs {by.get(name, 0)}', f'last {last.get(name, "-")}', f'started {rec["started"]}'])
    width = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))] if rows else []
    return '\n'.join('  '.join(c.ljust(w) for c, w in zip(r, width)).rstrip() for r in rows) or 'no agents'


def log(store, name, n=30):
    """The agent's recent activity: the tmux window for interactive agents, parsed JSON events for loop agents."""
    if record(store, name).get('mode') != 'loop':
        return subprocess.run([*TMUX, 'capture-pane', '-p', '-S', f'-{n * 4}', '-t', target(store, name)],
                              capture_output=True, text=True).stdout
    out = []
    with open(os.path.join(adir(store, name), 'log.jsonl'), errors='replace') as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                out.append(line.rstrip()[:300])
                continue
            out += describe(e)
    return '\n'.join(out[-n:])


def describe(e):
    """One-line summaries of a Claude stream-json, Codex --json or agy stream-json event."""
    if e.get('type') == 'assistant':
        res = []
        for c in e.get('message', {}).get('content', []):
            if c.get('type') == 'text' and c['text'].strip():
                res.append('text: ' + c['text'].strip().replace('\n', ' ')[:300])
            elif c.get('type') == 'tool_use':
                res.append(f'tool: {c["name"]} {json.dumps(c.get("input", {}), ensure_ascii=False)[:200]}')
        return res
    if e.get('type') == 'result':
        return [f'result: {e.get("subtype", "")} turns {e.get("num_turns", "?")} cost {e.get("total_cost_usd", "?")}']
    if e.get('event') == 'result':
        r = e.get('result', {})
        out = [f'result: {r.get("status", "")} tokens {r.get("usage", {}).get("total_tokens", "?")} {r.get("error") or ""}'.rstrip()]
        return ([f'text: {r["response"].strip().replace(chr(10), " ")[:300]}'] if r.get('response') else []) + out
    if e.get('event') == 'step_update' and e['step_update'].get('state') == 'DONE' and e['step_update'].get('step_type') == 'tool':
        u = e['step_update']
        p = u.get('tool_info', {}).get('parameters', {})
        return [f'tool: {p.get("ToolName") or u.get("tool_name")} {json.dumps(p.get("Arguments", p), ensure_ascii=False)[:200]}']
    it = e.get('item')
    if isinstance(it, dict) and e.get('type') == 'item.completed':
        body = it.get('text') or it.get('command') or it.get('tool') or json.dumps(it, ensure_ascii=False)
        return [f'{it.get("type", "item")}: {str(body).replace(chr(10), " ")[:300]}']
    return []
