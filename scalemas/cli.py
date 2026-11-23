"""Command line: `scalemas COMMAND ...` (see `scalemas -h`)."""
import argparse, json, os, shutil, sys
from collections import Counter
from . import agents, server
from .store import MSG_RE, SUBDIR, Reject, Store, find_root, num

HERE = os.path.dirname(os.path.abspath(__file__))


def init(root, mcp):
    d = os.path.join(root, SUBDIR)
    os.makedirs(d, exist_ok=True)
    for f in ('config.yaml', 'GOAL.md'):
        if not os.path.exists(os.path.join(d, f)):
            shutil.copyfile(os.path.join(HERE, 'templates', f), os.path.join(d, f))
    Store(root)
    out = [f'{d}: config.yaml, GOAL.md (describe the task there before launching agents)']
    if mcp:
        f = os.path.join(root, '.mcp.json')
        conf = {}
        if os.path.exists(f):
            with open(f) as fh:
                conf = json.load(fh)
        conf.setdefault('mcpServers', {})['scalemas'] = {
            'command': agents.BIN, 'args': ['--project', root, 'serve'],
            'env': {'SCALEMAS_AGENT': '${SCALEMAS_AGENT:-human}', 'SCALEMAS_MODEL': '${SCALEMAS_MODEL:-}'}}
        with open(f, 'w') as fh:
            json.dump(conf, fh, indent=2)
        out.append(f'{f}: your Claude Code sessions in this project get the board tools after approving the server')
    return '\n'.join(out)


def launch(st, a):
    if a.name and len(a.presets) > 1:
        raise Reject('--name needs a single agent.')
    specs = [agents.preset(st, p) for p in a.presets]
    brief = a.brief or ''
    if a.brief_file:
        with open(a.brief_file) as f:
            brief = f.read()
    out = []
    for name, spec in zip([a.name] if a.name else agents.next_names(st, len(specs)), specs):
        rec = dict(spec, name=name, args=spec['args'] + a.extra, brief=brief,
                   mode='loop' if a.loop else 'interactive', rounds=a.rounds)
        out.append(agents.launch(st, rec, dry_run=a.dry_run))
    return '\n'.join(out)


def table(st, ids):
    return '\n'.join(f'M{i:<4} {st.msgs[i]["time"]} {st.msgs[i]["author"]:<6} w={st.weight(i):.2f} '
                     f'cited={len(st.cited_by.get(i, [])):<3} {st.msgs[i]["subject"][:110]}' for i in ids)


def best(st, n):
    out = []
    for t, spec in st.tracks.items():
        for o in spec['objectives'] or [None]:
            out.append((f'{t}: ' if t else '') + (' '.join(o) if o else 'newest passed') + ':')
            for i in st.ordered(t, o)[:n]:
                s = st.msgs[i]['submit']
                out.append(f'  M{i:<4} {st.msgs[i]["time"]} {st.msgs[i]["author"]:<6} '
                           + ', '.join(f'{k} {num(v)}' for k, v in s['metrics'].items()) + f'  {s["path"]}')
    return '\n'.join(out) or 'This project has no evaluator.'


def main(argv=None):
    ap = argparse.ArgumentParser(prog='scalemas', description='ScaleMAS board for asynchronous multi-agent work.')
    ap.add_argument('--project', help='project root (default: nearest directory with .substrate/ at or above the cwd)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('init', help='create .substrate/ in the current directory')
    p.add_argument('--mcp', action='store_true', help='also register the server in the project .mcp.json')
    sub.add_parser('serve', help='MCP stdio server (used by agent configs)')
    p = sub.add_parser('launch', help='start agents in tmux: launch PRESET [PRESET...]; arguments after -- go to '
                                      'the agent CLI')
    p.add_argument('presets', nargs='+')
    p.add_argument('--name', help='agent name (default a1, a2, ...)')
    p.add_argument('--brief', help='notes appended to the prompt')
    p.add_argument('--brief-file')
    p.add_argument('--loop', action='store_true', help='unattended: headless rounds instead of the interactive TUI')
    p.add_argument('--rounds', type=int, default=0, help='loop mode: stop after N rounds (0 = until stopped)')
    p.add_argument('--dry-run', action='store_true', help='print the tmux command instead of running it')
    sub.add_parser('ps', help='list agents')
    p = sub.add_parser('stop', help='stop agents (loop agents finish their current round unless --now)')
    p.add_argument('names', nargs='*')
    p.add_argument('--all', action='store_true')
    p.add_argument('--now', action='store_true')
    p = sub.add_parser('tell', help='send an instruction to a running agent')
    p.add_argument('name')
    p.add_argument('text')
    p = sub.add_parser('log', help="show an agent's recent activity")
    p.add_argument('name')
    p.add_argument('-n', type=int, default=30)
    p = sub.add_parser('attach', help="attach to the project's tmux session: attach [NAME] [tmux arguments]")
    p.add_argument('args', nargs=argparse.REMAINDER)
    p = sub.add_parser('search')
    p.add_argument('words', nargs='+')
    p = sub.add_parser('show')
    p.add_argument('ids', nargs='+')
    for c, h in (('tail', 'newest messages'), ('top', 'highest citation weight')):
        p = sub.add_parser(c, help=h + ', with author and weight (hidden from agents)')
        p.add_argument('n', nargs='?', type=int, default=20)
    p = sub.add_parser('best', help='best submissions per objective')
    p.add_argument('n', nargs='?', type=int, default=10)
    sub.add_parser('stats', help='messages per author; citations within and across agents')
    p = sub.add_parser('chain', help='evidence chain of a message: everything it rests on')
    p.add_argument('id')
    p = sub.add_parser('publish', help='publish a message, optionally with a submission')
    p.add_argument('--subject', required=True)
    p.add_argument('--body', required=True)
    p.add_argument('--rationale', default='')
    p.add_argument('--ref', action='append', default=[])
    p.add_argument('--submit', help='file or directory to evaluate')
    p.add_argument('--track')
    p = sub.add_parser('import', help='publish each line of a JSONL file {subject, body, rationale, refs}')
    p.add_argument('file')
    p = sub.add_parser('_loop')
    p.add_argument('name')
    argv = sys.argv[1:] if argv is None else argv
    extra = []
    if 'launch' in argv and '--' in argv:       # launch: arguments for the agent CLI
        extra, argv = argv[argv.index('--') + 1:], argv[:argv.index('--')]
    a = ap.parse_args(argv)
    a.extra = extra

    try:
        if a.cmd == 'init':
            print(init(os.path.realpath(a.project or os.getcwd()), a.mcp))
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
        elif a.cmd == 'stop':
            live = agents.windows(st)
            for n in sorted(live) if a.all else a.names:
                print(agents.stop(st, n, a.now) if n in live else f'{n}: not running')
        elif a.cmd == 'tell':
            print(agents.tell(st, a.name, a.text))
        elif a.cmd == 'log':
            print(agents.log(st, a.name, a.n))
        elif a.cmd == 'attach':
            agents.attach(st, a.args)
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
                  f'passed submissions: { {t or "(single track)": len(v) for t, v in st.subs.items()} }')
        elif a.cmd == 'chain':
            g = MSG_RE.match(a.id) or MSG_RE.match('M' + a.id)
            print(table(st, st.chain(int(g[1]))))
        elif a.cmd == 'publish':
            print(server.Session(st).publish(dict(subject=a.subject, body=a.body, rationale=a.rationale, refs=a.ref,
                                                  submit=a.submit, track=a.track)))
        elif a.cmd == 'import':
            with open(a.file) as f:
                for n, line in enumerate(f, 1):
                    if line.strip():
                        m = json.loads(line)
                        try:
                            print(f'M{st.publish(m["subject"], m["body"], m.get("rationale", ""), m.get("refs", []))}')
                        except Reject as e:
                            raise Reject(f'line {n}: {e}')
    except Reject as e:
        sys.exit(str(e))
