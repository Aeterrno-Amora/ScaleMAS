"""Command line: `scalemas COMMAND ...` (see `scalemas -h`)."""
import argparse, json, os, re, shutil, sys, tomllib
from collections import Counter
from . import agents, server
from .store import MSG_RE, SUBDIR, Reject, Store, find_root, num

HERE = os.path.dirname(os.path.abspath(__file__))


def update_json_mcp(path, entry):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conf = {}
    if os.path.exists(path):
        with open(path) as fh:
            try:
                conf = json.load(fh)
            except ValueError as e:
                raise Reject(f'{path}: {e}')
    conf.setdefault('mcpServers', {})['scalemas'] = entry
    with open(path, 'w') as fh:
        json.dump(conf, fh, indent=2)
        fh.write('\n')


def toml_header(line):
    """Dotted key path of a TOML table header line, or None."""
    if not re.match(r'^\s*\[', line):
        return None
    try:
        d = tomllib.loads(line)
    except ValueError:
        return None
    path = []
    while isinstance(d, dict) and len(d) == 1:
        k, d = next(iter(d.items()))
        path.append(k)
    return tuple(path)


def update_codex_mcp(path, root):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = ''
    if os.path.exists(path):
        with open(path) as fh:
            text = fh.read()
        try:
            tomllib.loads(text)
        except ValueError as e:
            raise Reject(f'{path}: {e}')
    kept, skip = [], False
    for line in text.splitlines(keepends=True):
        if hdr := toml_header(line):
            skip = hdr[:2] == ('mcp_servers', 'scalemas')
        if not skip:
            kept.append(line)
    section = '\n'.join([
        '[mcp_servers.scalemas]',
        f'command = {agents.toml_value(agents.BIN)}',
        f'args = {agents.toml_value(["--project", root, "serve"])}',
        'env_vars = ["SCALEMAS_AGENT", "SCALEMAS_MODEL"]',
        f'tool_timeout_sec = {agents.TOOL_TIMEOUT}',
    ]) + '\n'
    head = ''.join(kept).rstrip()
    updated = (head + '\n\n' if head else '') + section
    try:
        tomllib.loads(updated)
    except ValueError as e:
        raise Reject(f'{path}: cannot add [mcp_servers.scalemas]: {e}')
    with open(path, 'w') as fh:
        fh.write(updated)


def init(root):
    d = os.path.join(root, SUBDIR)
    os.makedirs(d, exist_ok=True)
    for f in ('config.yaml', 'GOAL.md'):
        if not os.path.exists(os.path.join(d, f)):
            shutil.copyfile(os.path.join(HERE, 'templates', f), os.path.join(d, f))
    Store(root)
    base = {'command': agents.BIN, 'args': ['--project', root, 'serve']}
    update_json_mcp(os.path.join(root, '.mcp.json'), dict(
        base, env={'SCALEMAS_AGENT': '${SCALEMAS_AGENT:-human}', 'SCALEMAS_MODEL': '${SCALEMAS_MODEL:-}'}))
    update_codex_mcp(os.path.join(root, '.codex', 'config.toml'), root)
    # No env override: agy does not expand ${...} and passes the CLI environment to stdio servers (also used when
    # the root config takes precedence over a workspace's .agents/mcp_config.json inside a git repository).
    update_json_mcp(os.path.join(root, '.agents', 'mcp_config.json'), dict(base, timeoutSeconds=agents.TOOL_TIMEOUT))
    return '\n'.join([
        f'{d}: config.yaml, GOAL.md (describe the task there before launching agents)',
        f'{root}: MCP configured in .mcp.json (Claude Code), .codex/config.toml (Codex), .agents/mcp_config.json (agy)',
    ])


def launch(st, a):
    presets = []
    for p in a.presets:                         # PRESET*N: N agents of PRESET
        p, _, n = p.partition('*')
        if n and not (n.isdigit() and int(n) > 0):
            raise Reject(f'{p}*{n}: the count must be a positive integer.')
        presets += [p] * int(n or 1)
    if a.name and len(presets) > 1:
        raise Reject('--name needs a single agent.')
    specs = [agents.preset(st, p) for p in presets]
    if any(s['memory'] for s in specs) and not agents.memory_enforced():
        print('warning: this machine cannot enforce the presets\' `memory` limits (no cgroup v2 memory controller '
              'for your systemd user manager); the agents run without them.  See DEV.md#memory-limit.', file=sys.stderr)
    brief = a.brief or ''
    if a.brief_file:
        with open(a.brief_file) as f:
            brief = f.read()
    out = []
    for name, spec in zip([a.name] if a.name else agents.next_names(st, presets), specs):
        rec = dict(spec, name=name, args=spec['args'] + a.extra, brief=brief,
                   mode='loop' if a.loop else 'interactive', rounds=a.rounds)
        out.append(agents.launch(st, rec, dry_run=a.dry_run))
    return '\n'.join(out)


def select_args(p):
    p.add_argument('names', nargs='*', metavar='NAME', help='agents by name; * matches any characters')
    for s in ('working or running', 'idle', 'waiting', 'interrupted or exited', 'stopped or stopping'):
        p.add_argument('--' + s.split()[0], action='store_true', help=f'{s} agents')
    p.add_argument('--all', action='store_true', help='agents in any state except stopped')


def selected(st, a):
    """The agents a command acts on: those named, in the selected states."""
    classes = {c for c in agents.CLASSES if getattr(a, c)}
    if a.all:
        classes |= set(agents.CLASSES) - {'stopped'}
    if not a.names and not classes:
        raise Reject('Name agents (* matches any characters) or select them by state: --all, --working, --idle, '
                     '--waiting, --stopped, --interrupted.')
    return agents.select(st, a.names, classes)


def table(st, ids):
    return '\n'.join(f'M{i:<4} {st.msgs[i]["time"]} {st.msgs[i]["author"]:<6} w={st.weight(i):.2f} '
                     f'cited={len(st.cited_by.get(i, [])):<3} {st.msgs[i]["subject"][:110]}' for i in ids)


def best(st, n):
    out = ['A rejudge is running: some results are from the old evaluator.'] if st.rejudging() else []
    for t in st.tracks:
        for label, o in st.objectives(t):
            out.append(label + ':')
            for i in st.ordered(t, o)[:n]:
                out.append(f'  M{i:<4} {st.msgs[i]["time"]} {st.msgs[i]["author"]:<6} '
                           + ', '.join(f'{k} {num(v)}' for k, v in st.result(i)['metrics'].items())
                           + f'  {st.msgs[i]["submit"]["path"]}')
    return '\n'.join(out) or 'This project has no evaluator.'


def main(argv=None):
    ap = argparse.ArgumentParser(prog='scalemas', description='ScaleMAS board for asynchronous multi-agent work.')
    ap.add_argument('--project', help='project root (default: nearest directory with .substrate/ at or above the cwd)')
    sub = ap.add_subparsers(dest='cmd', required=True)

    sub.add_parser('init', help='create .substrate/ and project MCP configs in the current directory')

    sub.add_parser('serve', help='MCP stdio server (used by agent configs)')

    p = sub.add_parser('launch', help='start agents in tmux: e.g. launch fable*2 astra')
    p.add_argument('presets', nargs='+', metavar='PRESET[*N]', help='e.g. fable*2 astra; arguments after -- '
                                                                    'go to the agent CLI')
    p.add_argument('--name', help='agent name (default: the preset name and an index, fable1, fable2, ...)')
    p.add_argument('--brief', help='notes appended to the prompt')
    p.add_argument('--brief-file')
    p.add_argument('--loop', action='store_true', help='unattended: headless rounds instead of the interactive TUI')
    p.add_argument('--rounds', type=int, default=0, help='loop mode: stop after N rounds (0 = until stopped)')
    p.add_argument('--dry-run', action='store_true', help='print the tmux command instead of running it')

    sub.add_parser('ps', help='list agents')

    p = sub.add_parser('resume', help='resume agents from a stop, interruption or crash')
    select_args(p)

    p = sub.add_parser('tell', help='send a message to agents, resuming those not running')
    select_args(p)
    p.add_argument('text')

    p = sub.add_parser('stop', help='stop agents (loop agents finish their current round unless --now)')
    select_args(p)
    p.add_argument('--now', action='store_true')

    p = sub.add_parser('rm', help="delete agents' records, so ScaleMAS forgets them; their workspaces are kept")
    select_args(p)

    p = sub.add_parser('log', help="show an agent's recent activity")
    p.add_argument('name')
    p.add_argument('-n', type=int, default=30)

    sub.add_parser('attach', help="attach to the project's tmux session: attach [NAME] [TMUX OPTIONS], "
                                  "e.g. attach fable1 -CC -r")

    sub.add_parser('stats', help='messages per author; citations within and across agents')

    for c, h in (('tail', 'newest messages'), ('top', 'highest citation weight')):
        p = sub.add_parser(c, help=h + ', with author and weight')
        p.add_argument('n', nargs='?', type=int, default=20)

    p = sub.add_parser('best', help='best submissions per objective')
    p.add_argument('n', nargs='?', type=int, default=10)

    p = sub.add_parser('rejudge', help='re-run editable evaluator(s) on all archived submissions')
    p.add_argument('track', nargs='?')

    p = sub.add_parser('search', help='search the board')
    p.add_argument('words', nargs='+')

    p = sub.add_parser('show', help='show messages')
    p.add_argument('ids', nargs='+')

    p = sub.add_parser('chain', help='evidence chain of a message')
    p.add_argument('id')

    p = sub.add_parser('publish', help='publish a message, optionally with a submission')
    p.add_argument('--subject', required=True)
    p.add_argument('--body', required=True)
    p.add_argument('--ref', action='append', default=[])
    p.add_argument('--submit', help='file or directory to evaluate')
    p.add_argument('--track')

    p = sub.add_parser('import', help='publish each line of a JSONL file {subject, body, refs}')
    p.add_argument('file')

    p = sub.add_parser('_loop')
    p.add_argument('name')

    argv = sys.argv[1:] if argv is None else argv
    extra, i = [], 2 if argv[:1] == ['--project'] else 1 if argv[:1] and argv[0].startswith('--project=') else 0
    cmd = argv[i] if i < len(argv) else None
    if cmd == 'attach':                         # all its arguments are for tmux
        extra, argv = argv[i + 1:], argv[:i + 1]
    elif cmd == 'launch' and '--' in argv:      # arguments for the agent CLI
        extra, argv = argv[argv.index('--') + 1:], argv[:argv.index('--')]
    a = ap.parse_args(argv)
    a.extra = extra

    try:
        if a.cmd == 'init':
            print(init(os.path.realpath(a.project or os.getcwd())))
            return
        root = os.path.realpath(a.project) if a.project else (None if a.cmd == 'serve' else find_root())
        if a.cmd == 'serve':
            return server.serve(root)
        st = Store(root)
        st.refresh()
        if a.cmd == 'launch':
            print(launch(st, a))
        elif a.cmd == '_loop':
            agents.run_loop(st, a.name)
        elif a.cmd == 'ps':
            print(agents.ps(st))
        elif a.cmd in ('resume', 'stop', 'rm', 'tell'):
            out, names = [], selected(st, a)
            if a.cmd == 'rm' and names and any(getattr(a, c) for c in ('all', 'working', 'idle', 'waiting', 'interrupted')):
                print(f'This removes {len(names)} agent{"s" * (len(names) > 1)}: {" ".join(names)}.\n'
                      'Hint: `rm --stopped` removes all stopped agents.')
                try:
                    ok = input('Remove them? [y/N] ').strip().lower() in ('y', 'yes')
                except EOFError:
                    ok = False
                if not ok:
                    return print('Nothing removed.')
            for n in names:
                out.append(agents.resume(st, n) if a.cmd == 'resume' else agents.stop(st, n, a.now)
                           if a.cmd == 'stop' else agents.remove(st, n) if a.cmd == 'rm' else agents.tell(st, n, a.text))
                if out[-1]:
                    print(out[-1], flush=True)
            if not any(out):
                print('nothing to do' if out else 'no agent selected')
        elif a.cmd == 'log':
            print(agents.log(st, a.name, a.n))
        elif a.cmd == 'attach':
            agents.attach(st, a.extra)
        elif a.cmd == 'search':
            print(server.Session(st).search(' '.join(a.words)))
        elif a.cmd == 'show':
            print(server.Session(st).visit(a.ids))
        elif a.cmd == 'tail':
            print(table(st, range(max(0, len(st.msgs) - a.n), len(st.msgs))))
        elif a.cmd == 'top':
            print(table(st, sorted(range(len(st.msgs)), key=lambda i: -st.weight(i))[:a.n]))
        elif a.cmd == 'best':
            print(best(st, a.n))
        elif a.cmd == 'rejudge':
            print(server.Session(st).rejudge(a.track))
        elif a.cmd == 'stats':
            by = Counter(m['author'] for m in st.msgs)
            models = Counter(m['model'] or '-' for m in st.msgs)
            cites = Counter()
            for m in st.msgs:
                for r in m['refs']:
                    if g := MSG_RE.match(r):
                        cites['self' if st.msgs[int(g[1])]['author'] == m['author'] else 'other'] += 1
            print(f'{len(st.msgs)} messages\nby author: {dict(by)}\nby model: {dict(models)}\n'
                  f'citations of own / others\' messages: {cites["self"]} / {cites["other"]}\n'
                  f'passed submissions: { {t or "(single track)": len(st.ordered(t)) for t in st.tracks} }')
        elif a.cmd == 'chain':
            g = MSG_RE.match(a.id) or MSG_RE.match('M' + a.id)
            print(table(st, st.chain(int(g[1]))))
        elif a.cmd == 'publish':
            print(server.Session(st).publish(dict(subject=a.subject, body=a.body, refs=a.ref,
                                                  submit=a.submit, track=a.track)))
        elif a.cmd == 'import':
            with open(a.file) as f:
                for n, line in enumerate(f, 1):
                    if line.strip():
                        m = json.loads(line)
                        body = m['body'] + (f'\n\n{m["rationale"]}' if m.get('rationale') else '')
                        try:
                            print(f'M{st.publish(m["subject"], body, m.get("refs", []))}')
                        except Reject as e:
                            raise Reject(f'line {n}: {e}')
    except Reject as e:
        sys.exit(str(e))
