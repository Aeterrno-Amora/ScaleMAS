"""MCP stdio server exposing a project's board to one agent: newline-delimited JSON-RPC 2.0 on stdin/stdout.
Each agent session starts its own server process; all of them share the project's files.  Tool calls run in
threads, so a search that waits for news never blocks the agent's other calls."""
import json, os, re, sys, threading, time
from collections import defaultdict
from .store import DEFAULTS, MSG_RE, Reject, Store, find_root, num

POLL = 2          # seconds between checks of a waiting search


def tools(cfg, tracks):
    k, lim, hours = cfg['search']['k'], cfg['message'], cfg['search']['wait_hours']
    pub = dict(
        subject=dict(type='string', description='The work done, in the words someone about to do the same work would search for.'),
        body=dict(type='string', description='What the work produced: results with their baselines, commands, '
                                             'paths, so it can be built on without redoing it. Name each ref and what it contributed.'),
        refs=dict(type='array', items=dict(type='string'),
                  description='Earlier messages ("M12") and files or directories (paths relative to the project root '
                              'or your workspace) this work builds on or changed. Every ref should be named in the body.'))
    if tracks:
        pub['submit'] = dict(type='string', description='A file or directory to evaluate (path relative to the project '
                             'root or your workspace). The message is published with the results only if it passes; '
                             "otherwise you get the evaluator's feedback and nothing is written.")
        if '' not in tracks:
            pub['track'] = dict(type='string', enum=list(tracks), description='Evaluator track of the submission.')
    out = [
        dict(name='publish_message',
             description='Append a message recording work you have done to the shared board. Rejected (nothing '
                         'written) if a ref does not exist or is not named in the body. Limits: subject '
                         f'{lim["subject_chars"]}, body {lim["body_chars"]} '
                         'characters; put long content in files and reference them.',
             inputSchema=dict(type='object', required=['subject', 'body'], properties=pub)),
        dict(name='search_board',
             description=f'Find messages by wording: up to {k} message summaries (author, time, subject, {"submission, " if tracks else ""}'
                         'refs, citers), ranked by text relevance and by how much later work builds on them'
                         f'{", after the best submissions" if tracks else ""}. Messages shown to you in the past '
                         f'{cfg["search"]["reshow_minutes"]} minutes are listed by id only.',
             inputSchema=dict(type='object', required=['query'], properties=dict(
                 query=dict(type='string', description='The exact, specific words of what you need.'),
                 wait=dict(type='boolean', description=f'Wait (up to {hours} h) until a message you have never read enters the '
                           f'top {k} for this query{", or a submission published while you wait becomes a best" if tracks else ""}.')))),
        dict(name='visit_messages',
             description=f'Read up to {k} whole messages whose ids you know (from refs, citers or search results).',
             inputSchema=dict(type='object', required=['ids'], properties=dict(
                 ids=dict(type='array', items=dict(type='string'), description='Message ids, e.g. ["M12", "M3"].')))),
    ]
    if editable := [t for t, s in tracks.items() if s.get('allow_edit')]:
        rejudge = {}
        if '' not in tracks:
            rejudge['track'] = dict(type='string', enum=editable, description='Optional track to rejudge; omit to rejudge all editable tracks.')
        out.append(
            dict(name='rejudge_submissions',
                description='Re-run the evaluator on all archived submissions, replacing their results. Takes as long '
                            'as evaluating them all; meanwhile searches show the best among those already rejudged.',
                inputSchema=dict(type='object', properties=rejudge))
        )
    return out


class Session:
    """One agent's view of the board.  It remembers when each message was last shown (searches leave out
    messages shown within reshow_minutes) and treats every message ever shown, or written by this agent, as
    read (for waiting searches)."""

    def __init__(self, store):
        self.st = store
        self.me = store.me
        self.shown = {}                 # id -> time last shown
        self.adir = os.path.join(store.dir, 'agents', self.me)

    def fresh(self, i):
        return time.time() - self.shown.get(i, float('-inf')) >= self.st.cfg['search']['reshow_minutes'] * 60

    def unread(self, i):
        return i not in self.shown and self.st.msgs[i]['author'] != self.me

    def mark(self, ids):
        now = time.time()
        for i in ids:
            self.shown[i] = now

    def best_lines(self, tracks, this=None):
        """'Best for LABEL: M<id> (metric value)' for the objectives of the tracks."""
        st, out = self.st, []
        if st.rejudging():
            out.append('A rejudge is running: these are the best among the submissions rejudged so far.')
        labels = {label for t in tracks for label, _ in st.objectives(t)}
        for label, j in st.bests():
            if label in labels:
                val = st.result(j)['metrics'].get(metric := label.rsplit(' ', 1)[-1])
                out.append(f'Best for {label}: M{j}' + (' (this one)' if j == this else f' ({metric} {num(val)})' if val is not None else ''))
        return out

    def publish(self, a):
        st = self.st
        i = st.publish(a.get('subject'), a.get('body'), a.get('refs'), a.get('submit'), a.get('track'))
        self.mark([i])
        if 'submit' not in st.msgs[i]:
            return f'Published as M{i}.'
        return '\n'.join([f'Published as M{i}. {st.submit_line(i, summary=True)}']
                         + self.best_lines([st.msgs[i]['submit'].get('track', '')], i))

    def search(self, query, wait=False, cancelled=None):
        """Search text, preceded by a wait_result line if wait; None if the wait was cancelled."""
        st, k = self.st, self.st.cfg['search']['k']
        out = []
        if wait:
            if (note := self.wait(query, cancelled or threading.Event())) is None:
                return None
            out.append(note)
        best = defaultdict(list)
        for label, i in st.bests():
            best[i].append(label)
        tag = ' (rejudging)' if st.rejudging() else ''
        pinned = [i for i in best if self.fresh(i)]
        ranked = st.rank(query)
        res, skipped = [], []
        for i in ranked:
            if len(res) == k:
                break
            if i not in pinned:
                (res if self.fresh(i) else skipped).append(i)
        out.append(st.header())
        if pinned:
            out.append(f'Best submissions{tag}:\n' + '\n'.join(st.abstract(i, best[i]) for i in pinned))
        elif tag and not best:
            out.append(f'Best submissions{tag}: none rejudged yet.')
        if seen := [i for i in best if i not in pinned]:
            out.append(f'Still best{tag}, shown to you recently: ' + '; '.join(f'M{i} for {", ".join(best[i])}' for i in seen))
        recent = f'shown to you in the past {st.cfg["search"]["reshow_minutes"]} minutes'
        if res:
            line = f'{len(res)} of {len(ranked)} matching messages'
            if skipped:
                line += f' (also matching, {recent}: {", ".join(f"M{i}" for i in skipped)})'
            out.append(line + ':\n' + '\n'.join(st.abstract(i) for i in res))
        elif ranked:
            out.append(f'All {len(ranked)} matching messages were {recent}: '
                       + ', '.join(f'M{i}' for i in ranked[:3 * k]) + (' …' if len(ranked) > 3 * k else ''))
        else:
            out.append('No message matches.')
        self.mark(res + pinned)
        return '\n\n'.join(out)

    def wait(self, query, cancelled):
        """Block until an unread message is among the top k for the query, a submission published since the wait
        began leads an objective, or the human sends this agent a message (scalemas tell); the wait_result line, or
        None if cancelled.  Only a change of messages.jsonl triggers a check of the board.  Bests are not checked
        during a rejudge, when they are partial; a submission published meanwhile is caught at the next check
        after it.  An old submission becoming the best through a rejudge does not wake anyone."""
        st, k, hours = self.st, self.st.cfg['search']['k'], self.st.cfg['search']['wait_hours']
        deadline, stamp = time.time() + hours * 3600, None
        st.refresh()
        start = len(st.msgs)
        marker = os.path.join(self.adir, 'waiting')
        if os.path.isdir(self.adir):
            with open(marker, 'w') as f:
                f.write(str(os.getpid()))
        try:
            while True:
                if (cur := st.stamp()) != stamp:
                    stamp = cur
                    if new := [i for i in st.rank(query)[:k] if self.unread(i)]:
                        return f'wait_result: M{new[0]} is new to you among the top {k} for your query.'
                    for label, i in st.bests() if not st.rejudging() else ():
                        if i >= start and self.unread(i):
                            return f'wait_result: M{i} is a new best submission ({label}).'
                if note := take_inbox(self.adir):
                    return f'wait_result: a message from the human running this project:\n{note}'
                if time.time() >= deadline:
                    return (f'wait_result: nothing new in {hours} h: no unread message entered the top {k} for your '
                            'query and no new best submission appeared.')
                if cancelled.wait(POLL):
                    return None
        finally:
            if os.path.exists(marker):
                os.remove(marker)

    def visit(self, ids):
        st, k = self.st, self.st.cfg['search']['k']
        st.refresh()
        ids = [ids] if isinstance(ids, (str, int)) else ids or []
        out, missing, found = [], [], []
        for x in ids[:k]:
            g = MSG_RE.match(str(x).strip()) or re.match(r'^(\d+)$', str(x).strip())
            if g and int(g[1]) < len(st.msgs):
                found.append(int(g[1]))
                out.append(st.show(int(g[1])))
            else:
                missing.append(str(x))
        if missing:
            out.append(f'Not found: {", ".join(missing)} (the board has M0..M{len(st.msgs) - 1}).')
        if len(ids) > k:
            out.append(f'Only the first {k} ids were visited.')
        self.mark(found)
        return '\n\n'.join(out)

    def rejudge(self, track=None):
        st = self.st
        targets, evaluated = st.rejudge(track)
        if not evaluated:
            return 'No submissions to rejudge.'
        passed = sum(1 for *_, r in evaluated if r['ok'])
        changed = [e for e in evaluated if e[2] != e[3]]
        out = [f'Rejudged {len(evaluated)} submission{"s" * (len(evaluated) != 1)} ({passed} passed, '
               f'{len(evaluated) - passed} failed, {len(evaluated) - len(changed)} unchanged)' + (':' if changed else '.')]
        for i, t, _, r in changed:
            met = ', '.join(f'{k} {num(v)}' for k, v in r['metrics'].items())
            out.append(f'  M{i}{f" [{t}]" if t else ""}: ' + (f'passed{": " + met if met else ""}' if r['ok'] else 'failed')
                       + (f' — {r["summary"]}' if r.get('summary') else ''))
        return '\n'.join(out + self.best_lines(targets))


def take_inbox(adir):
    """Text queued for an agent by `scalemas tell`, consumed once; '' if none."""
    f = os.path.join(adir, 'inbox.md')
    if not os.path.isfile(f):
        return ''
    os.replace(f, taken := f + '.taken')
    with open(taken) as fh:
        text = fh.read().strip()
    os.remove(taken)
    return text


def call(sess, name, a, cancelled=None):
    """Text result of one tool call (None if cancelled), followed by any text queued with `scalemas tell`;
    raises Reject for rule violations."""
    if name == 'publish_message':
        out = sess.publish(a)
    elif name == 'search_board':
        out = sess.search(str(a.get('query', '')), bool(a.get('wait')), cancelled)
    elif name == 'visit_messages':
        out = sess.visit(a.get('ids'))
    elif name == 'rejudge_submissions':
        out = sess.rejudge(a.get('track'))
    else:
        raise Reject(f'Unknown tool {name}.')
    if out is not None and (note := take_inbox(sess.adir)):
        out += '\n\nMessage from the human running this project:\n' + note
    return out


def serve(root=None):
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        sess, err = Session(Store(root or find_root())), None
    except Reject as e:          # report on every call instead of failing the MCP handshake
        sess, err = None, str(e)
    out_lock, calls = threading.Lock(), {}      # request id -> (thread, cancel event)

    def send(obj):
        with out_lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\n')
            sys.stdout.flush()

    def run(rid, name, args, cancelled):
        try:
            if err:
                raise Reject(err)
            text, bad = call(sess, name, args, cancelled), False
        except Reject as e:
            text, bad = str(e), True
        except Exception as e:   # report to the agent; the server keeps running
            print(f'scalemas: {name}: {e!r}', file=sys.stderr)
            text, bad = f'Internal error: {e!r}', True
        calls.pop(rid, None)
        if text is not None:
            send(dict(jsonrpc='2.0', id=rid, result=dict(content=[dict(type='text', text=text)], isError=bad)))

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except ValueError:
            send(dict(jsonrpc='2.0', id=None, error=dict(code=-32700, message='Parse error')))
            continue
        rid, method, params = req.get('id'), req.get('method'), req.get('params') or {}
        if method == 'notifications/cancelled' and params.get('requestId') in calls:
            calls[params['requestId']][1].set()
        if rid is None:
            continue                 # notification
        if method == 'tools/call':
            ev = threading.Event()
            th = threading.Thread(target=run, args=(rid, params.get('name'), params.get('arguments') or {}, ev), daemon=True)
            calls[rid] = (th, ev)
            th.start()
            continue
        if method == 'initialize':
            res = dict(protocolVersion=params.get('protocolVersion', '2025-06-18'), capabilities=dict(tools={}),
                       serverInfo=dict(name='scalemas', version='2'))
        elif method == 'ping':
            res = {}
        elif method == 'tools/list':
            res = dict(tools=tools(sess.st.cfg, sess.st.tracks) if sess else tools(DEFAULTS, {}))
        else:
            send(dict(jsonrpc='2.0', id=rid, error=dict(code=-32601, message=f'Unknown method {method}')))
            continue
        send(dict(jsonrpc='2.0', id=rid, result=res))
    for th, ev in list(calls.values()):         # the client has gone: end waits, let submissions finish
        ev.set()
        th.join()
