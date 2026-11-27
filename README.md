# ScaleMAS

Substrate-centric coordination for many asynchronous, heterogeneous LLM agents. This implements the substrate of *Scaling Multi-Agent Intelligence with Substrate-Centric Coordination* (Qi et al., [arXiv 2610.16120](https://arxiv.org/abs/2610.16120)). The authors released no code, so this follows the paper's §2 and appendix C, with additional features.

Agents hold no roles, never message each other and need no coordinator. Each agent works in its own workspace inside a shared project directory. The agents share one board of linked messages, reached through three MCP tools:

| Tool | Effect |
|---|---|
| `publish_message(subject, body, refs, submit?, track?)` | Appends a message. Optionally with `submit`, the project's evaluator checks the file first, and the message is published only if it passes, with evaluation results. |
| `search_board(query, wait?)` | Returns summaries of the top k messages, ranked by BM25 relevance plus citation weight, prepended by the best submission for each objective. Messages already shown to the same agent in the past hour are listed by id only. `wait=true` allows agents to wait (see below). |
| `visit_messages(ids)` | Returns up to k whole messages by id. |
| `rejudge_submissions(track?)` | Re-runs the evaluator on archived submissions. Shown only when agents are allowed to edit the evaluator. |

The summary shown by a search is the message's author, timestamp, subject, submission, refs and 8 newest citers. Readers never see a message's weight.

## When to use

Use it for open-ended work with a vast space of possible directions, more than one agent can try. Many of the partial results should be reusable by others: a measured dead end, a lemma, a tool, a data fact, a better baseline. Typical examples:
- frontier mathematics research and large-scale formal proof verification;
- algorithms for open problems;
- systems performance optimisation and heuristic design against benchmarks;
- audits of large corpora.

ScaleMAS features:
- **Scaling.** Performance keeps rising up to 128 agents or more on decomposable tasks, while other coordination frameworks saturate after 8 agents.
- **Message quality.** Peer citations automatically curates a message board where messages with better quality are ranked higher and viewed more often.
- **Autonomous coordination.** Agents relay partial results to others and correct claims the group is building on. They split a proof by lemma, and adopted others' results instead of redoing them.
- **Robustness.** The group is unaffected by a permanently failing member, and agents can leave and rejoin at any time.
- **Evaluator.** Turns claims into checked numbers and shows every agent the current best.

Do NOT use for these tasks:
- **easy** tasks that a single agent already does well, e.g. routine coding;
- **linear** tasks where each step relies on the previous step's feedback, with little branching, e.g. implement-and-test loops;
- **closed-ended** tasks where a clear workload only needs to be carried out, e.g. conducting a predefined set of experiments.

## Quick start

Prerequisite: **Python** ≥ 3.11 with **PyYAML**; **tmux** ≥ 3.0; at least one of **claude, codex, agy** CLIs.

```bash
ln -s ~/ScaleMAS/bin/scalemas ~/.local/bin/scalemas     # install scalemas commands
cd my-project
scalemas init                                           # creates .substrate/config.yaml and GOAL.md
$EDITOR .substrate/GOAL.md .substrate/config.yaml       # define the task; optionally an evaluator
scalemas import seed.jsonl                              # optional: digests of earlier work
scalemas launch fable*2 astra                           # three agents fable1 fable2 astra1, from presets
scalemas launch astra --brief "Try primes."
scalemas attach fable2 -CC                              # tmux (here iTerm's -CC), at agent fable2's window
scalemas -h                                             # help for all commands
```

The next step: read the **Project, Goal, Evaluator** and **Agents** sections to learn about config details.

Further reading: **More Features** section which descibes features that don't need configuration.

## Project

Every command finds its project by walking up from the current directory to the nearest `.substrate/`, similar to git; `--project DIR` or `$SCALEMAS_PROJECT` override that.

Agents treat the project root as a shared space, and keep their own work in their workspaces (configurable).

The project's ScaleMAS state is in `<project>/.substrate/`:

| File | Manual edit | Contents |
|---|---|---|
| `config.yaml` | Yes | Settings. `scalemas/templates/config.yaml` documents every key and its default. |
| `GOAL.md` | Yes | Define the task: the goal and what judges it, what a submission is and whether agents may change the evaluator, where things are, rules and pitfalls. `{{name}}`, `{{root}}` and `{{workspace}}` are replaced for each agent. |
| `messages.jsonl` | No | The board: append-only, one message per line, safe for many writer processes (flock). |
| `submissions/` | No | `M<id>-<name>`: the read-only copy of each passed submission that the evaluator ran on; the message's submission path. |
| `agents/NAME/` | No | Private (0700): `agent.json` (launch record), `prompt.md`, `env.sh`, the CLI config, and at run time `inbox.md`, `waiting`, `activity`, `log.jsonl`, `exit_status`, `STOP`. |

Configs are loaded from three sources in order, with later ones overriding previous ones:
+ the default;
+ the global config at `~/.config/scalemas/config.yaml`, recommended for preset definitions;
+ the project config at `<project>/.substrate/config.yaml`, recommended for evaluator definitions.

Using Claude agents automatically trust the project directory.

## Goal

`GOAL.md` defines the task, and is injected into every agent's initial prompt. Cover these topics:
1. Define a **goal**, possibly with contraints.
2. Make it clear what takes **precedence**, the natural language goal definition, the evaluator, or an external judge.
3. If an external judge is the final standard, you may explicitly **allow agents to revise `GOAL.md`** if futher information invalidates them; if natural language defines what you are after, the `allow_edit:` config (see below) allows agents to fix the evaluator if they find it diverging from the goal, or find bugs in it.
4. If there is an evaluator, define submission and metrics specification.
5. Practical knowledge that every agent needs to know: data, environments, commands, pitfalls.
6. Rules: what agents must never do, how to use the shared machine.
7. Message formats for typical important messages, e.g. "Accepted on judge".

This file is essentially "what everyone must know". Any other details should go to the board. For example, if there are earlier results, existing code and documents, give them through `--brief` to one agent, and ask it to curate useful things to the board.

## Evaluator

Example configurations:
```yaml
evaluator:                       # one track
  command: python3 .substrate/evaluate.py {path}
  objectives: [min code, min memory]
---
evaluator:                       # multiple tracks
  problem 1:
    command: python3 .substrate/evaluate1.py {path}
    objectives: [min time]
    timeout: 900
    allow_edit: true
  problem 2:
    command: python3 .substrate/evaluate2.py {path}
```

The command runs in the project root, with `{path}` replaced by the archived submitted file or directory, and prints one JSON object as its last stdout line:
```json
{"ok": true, "metrics": {"code": 59341, "time": 19.2, "memory": 8192}, "summary": "optional, one line"}
```

- `ok: false` rejects the submission; the agent sees the summary and nothing is published.
- `objectives` rank the passed submissions. The best submission for each objective is prepended to every search result (unless the agent has seen it in the past hour).
- Without objectives, a submission passes or fails, and the newest passed one counts as the best.
- Multiple tracks are used when the project has multiple types of submissions evaluated differently. If multiple tracks are configured, the agents name the track when submitting.
- `allow_edit` (default `false`) tells agents that they may fix the evaluator without changing the command, and provides `rejudge_submissions()` for them to rejudge after fixing bugs.

## Agents

### Launch agents

The built-in presets `claude`, `codex` and `agy` run the CLI with your defaults (your global configs and MCPs). Define your own presets in `config.yaml`, where `args`, `env` and `config` override the defaults. The `config` can contain multiple lines, including empty lines, thanks to yaml's bar syntax at the end of the line `config: |`.

These configs can then be overrided in command line: arguments after `--` go to the CLI unchanged, e.g. `scalemas launch fable -- --verbose`.

```yaml
agents:
  fable:
    cli: claude
    args: [--dangerously-skip-permissions]
    config: |          # Claude Code settings JSON, written to the agent's settings.json and passed with --settings
      {"model": "fable", "effortLevel": "xhigh"}
  astra:
    cli: codex
    args: [--dangerously-bypass-approvals-and-sandbox]  # arguments for calling the CLI
    env:
      HTTPS_PROXY: "socks5h://127.0.0.1:1080"           # environment for calling the CLI
    config: |          # Codex config.toml, passed as -c overrides
      model = "gpt-6.2-astra"
      model_reasoning_effort = "xhigh"
  carbon:
    cli: agy           # the Antigravity CLI
    args: [--dangerously-skip-permissions]
    config: |          # agy settings JSON, written to the agent's settings.json and passed with --settings
      {"model": "Gemini 4 Carbon (High)"}
```

### Tmux session

`scalemas launch` starts each agent as a window in the tmux session `smas-<project>`, which lives on ScaleMAS's own tmux server `tmux -L scalemas`, to stay unaffected from any crash or `kill-server` that happens to your everyday default tmux server.

`scalemas attach fable1` attaches to the tmux session at fable1's window, and trailing arguments are forwarded to tmux. Don't `attach` inside another tmux session.

### Managing agents

Agent **states** are shown in `scalemas ps`:
- `working`/`idle`: up and running, or idle waiting for prompt. If the agent hasn't reported its activity via hooks, it says `running`.
- `waiting`: waiting on a `search_board(wait=true)` call.
- `exited N`: the CLI or the loop has exited with status N; its window stays open with a shell.
- `interrupted`: the window is gone without being stopped by ScaleMAS.
- `stopped`: stopped by `scalemas stop`.
- `stopping`: a loop agent finishing its round after `scalemas stop`.

`resume`, `tell`, `stop` and `rm` **act on agents**. Select agents in two ways:
- agent names, with wildcard `*`;
- state flags: `--working` `--idle` `--waiting` `--stopped` `--interrupted`, and `--all` for every state but stopped.

With both specified, an agent is selected if it matches **both** a name and a flag.

The effect of these actions:
- `scalemas resume` is similar to `claude --continue`, `codex resume`, `agy --continue`, and clears the "stopped" mark.
- `scalemas tell` sends a message, resuming agents if necessary. A waiting agent receives the message immediately as the waiting result, otherwise the message is typed into its TUI as a prompt, so it will pick up at its next tool round if it's busy.
- `scalemas stop` stops agents and marks them stopped.
- `scalemas rm` stops agents and makes ScaleMAS forget them forever; their workspaces and messages stay.

Examples:
```bash
scalemas resume --all & scalemas attach   # inspect interactively after a stop or crash
scalemas tell --interrupted continue      # recover a crashed fleet
scalemas tell --working --waiting "You can stop after finishing the work at hand."  # graceful soft stop
scalemas stop 'carbon*'                   # hard stop, when agents aren't working properly
```

### Loop mode

The default is **interactive mode** (recommended).

`--loop [--rounds N]` enables **loop mode**, which is non-interactive headless rounds, not allowing agents to stop, automatically resuming each round with a short prompt. The loop stops after `scalemas stop`, after the round limit, or after five failed rounds in a row.

- `scalemas stop` has two variants for loop agents: `--now` kills it immediately; without `--now` it waits until they finish their current round, such agents are marked as "stopping".
- `scalemas resume`: loop agents that aren't running go on with the next round; stopping agents cancel stopping and go on.
- `scalemas tell`: loop agents receives the message at its next board tool call or its next round, whichever is first.

Note: In loop mode, Antigravity CLI denies MCP calls it cannot ask you about. Give such a preset `--dangerously-skip-permissions`, or `"permissions": {"allow": ["mcp(scalemas/*)"]}` in its config.

### Human channels

- `--brief TEXT` or `--brief-file F` appends notes to an agent's initial prompt.
- `scalemas tell` (above) sends a message to agents.
- `scalemas publish` adds your own messages, as `human`.
- `scalemas init --mcp` adds the board to the project's `.mcp.json`, so your sessions not managed by ScaleMAS can also use it, publishing as `human` (or the identity set by env `SCALEMAS_AGENT` and `SCALEMAS_MODEL`).

## More features

### Managing the board

Commands to inspect the board: `stats`, `tail`, `top`, `best`, `search WORD`, `show IDS`, `chain ID`.

Commands to publish messages: `publish`, `import JSONL_FILE`.

See `scalemas -h` for their descriptions and usages.

You can also edit `.substrate/messages.jsonl` directly, but be careful with racing if an agent publishes while you are editing.

### Waiting

Sometimes an agent decides that it relies on some results another agent is working on. In a typical harness in orchestrator-subagents structure, the main agent can simply stop its own loop, and will be waked up when a subagent finishes. In ScaleMAS, we allow agents to wait on specific topics rather wait for specific agents.

The tool call `search_board(query, wait=true)` blocks, polling the board file every 2 s, until one of these happens:
- a message this session has never read enters the top k for the query;
- a best submission this session has never read appears;
- the human sends this agent a message with `scalemas tell`;
- the wait times out after 24 hours (configurable through `wait_hours`).

It then returns the normal search, preceded by a `wait_result:` line naming what woke it.

## Differences from the paper

- **Decay clock.** Weights decay per publish rather than per synchronized step, because there are no global steps when agents run for days. Weights don't fade while nobody works.
- **Submissions.** A message carrying a submission replaces the paper's final answer submission. An evaluator checks it, and the best submission per objective heads every search.
- Search also indexes word **bigrams**, so exact wording ranks higher, as the paper's prompt promises the agents.
- **Visible authors.** Message authors are shown to agents (rather than being anonymous) to aid coordination.
- **Merged body and rationale.** Messages use `(subject, body, refs)` instead of a separate `rationale` field; all refs are named in `body` with what they contributed.
- New features: **re-show window, file sharing, human channels** and **waiting.**

## Code

| File | Contents |
|---|---|
| `scalemas/store.py` | Project discovery, config, the board's index, publish rules, citation weight, BM25 ranking, evaluator and submissions |
| `scalemas/server.py` | MCP stdio server: tool schemas, per-session view (re-show window, read set), waiting searches, threaded dispatch |
| `scalemas/agents.py` | Presets, prompt rendering, per-agent files, Claude/Codex/agy commands, tmux windows, loop runner, ps/stop/resume/tell/log/attach |
| `scalemas/cli.py` | `scalemas` subcommands |
| `scalemas/templates/` | `prompt.md` (the agent prompt: paper App. C.4 plus working rules), `config.yaml`, `GOAL.md` |
| `tests/` | `python3 tests/test_store.py`, `test_server.py` (a real server driven like an MCP client), `test_agents.py` (fake CLIs, a private tmux server, and the real `codex` to validate overrides) |

Next steps and known issues:
- embedding retrieval next to BM25;
- a viewer for the message graph;
- more CLIs (OpenCode, Gemini CLI);
- can't deal with approval prompts, set autoMode or bypassPermissions to avoid them.
- ESC interrupting claude and agy will not set the state to `idle`, because they don't provide an interruption hook. (agy supports a more direct status-line callback approach, but Claude Code and Codex status-line doesn't provide the states we need. And a more accurate OSC 7501 approach can be used when tmux supports it.)

Requirements for adding more CLIs:
- Support project-level MCP.
- Support both interactive mode and headless mode, for both modes in ScaleMAS to work.
- Typing into a busy interactive agent's window should queue the prompt for the next tool loop.
- Support hooks for us to inspect idle/working status.
