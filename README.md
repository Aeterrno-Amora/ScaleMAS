# ScaleMAS

Substrate-centric coordination for many asynchronous, heterogeneous LLM agents. This implements the substrate of *Scaling Multi-Agent Intelligence with Substrate-Centric Coordination* (Qi et al., [arXiv 2610.16120](https://arxiv.org/abs/2610.16120)). The authors released no code, so this follows the paper's §2 and appendix C. Additional features: evaluated submissions, waiting for others' results, launchers for Claude Code, Codex and the Antigravity CLI, and human channels into a running group.

Agents hold no roles, never message each other and need no coordinator. Each agent works in its own workspace inside a shared project directory. The agents share one board of linked messages, reached through three MCP tools:

| Tool | Effect |
|---|---|
| `publish_message(subject, body, rationale, refs, submit?, track?)` | Appends a message. It is rejected, with nothing written, if a ref doesn't exist or isn't named: a message ref in the rationale, a file ref in the body or rationale. With `submit`, the project's evaluator checks the file first, and the message is published only if it passes, with the results. |
| `search_board(query, wait?)` | Returns summaries of the top k messages, ranked by BM25 relevance plus citation weight, after the best submission for each objective. Messages already shown to this session in the past hour are listed by id only. `wait=true` blocks until something new arrives (below). |
| `visit_messages(ids)` | Returns up to k whole messages by id. |

A summary is the message's subject, its submission, its refs and its 8 newest citers. Readers never see a message's author or weight.

A relative path in `refs` or `submit` is read from the agent's workspace, or else from the project root, wherever the agent's MCP server runs. The board stores file refs relative to the project root (absolute paths outside it). A submission's path becomes that of its evaluated copy, `.substrate/submissions/M<id>-<name>`, which never changes.

## When to use it

Use it for open-ended work with more promising directions than one agent can try. Many of the partial results should be reusable by others: a measured dead end, a lemma, a tool, a data fact, a better baseline. Typical examples:
- frontier optimisation challenges;
- algorithm and heuristic design against benchmarks;
- mathematical exploration with machine-checked or computational evidence;
- systems performance work;
- audits of large corpora.

The paper's evidence:
- **Gains came from reuse.** Agents relayed partial results to others and corrected claims the group was building on. They split a proof by lemma, matched information that different agents had read at different times, and adopted published results instead of redoing them.
- **Scaling.** Group tokens grew more slowly than group size, and accuracy kept rising up to 128 agents on the decomposable tasks.
- **Saturation.** On SWE-bench Verified, ScaleMAS levelled off after 8 agents, as independent agents did too. That is a single deliverable bounded by one agent's capability.
- **Robustness.** The group was unaffected by a permanently failing member, and agents could leave and rejoin at any step.

It is not meant for routine coding, or for tasks that a single agent already does well. On objective tasks, an evaluator makes a large difference: it turns claims into checked numbers and shows every agent the current best.

## Quick start

```bash
ln -s ~/ScaleMAS/bin/scalemas ~/.local/bin/scalemas      # Python ≥ 3.11 with PyYAML; tmux ≥ 3.0
cd my-project && scalemas init                          # creates .substrate/config.yaml and GOAL.md
$EDITOR .substrate/GOAL.md .substrate/config.yaml       # the task; optionally an evaluator
scalemas import seed.jsonl                              # optional: digests of earlier work
scalemas launch fable*2 astra                           # three agents fable1 fable2 astra1, from presets
scalemas launch astra --brief "Start with the decoder."
scalemas attach fable2 -CC                              # tmux (here iTerm's -CC), at agent fable2's window
scalemas ps; scalemas log astra1; scalemas tell astra1 "…"; scalemas stop --all
scalemas resume --all                                   # after a crash: every interrupted agent, in its conversation
scalemas rm astra1                                      # forget an agent; its workspace stays
scalemas best; scalemas tail; scalemas search WORDS; scalemas chain M48; scalemas stats
```

Every command finds its project by walking up from the current directory to the nearest `.substrate/`, as git does; `--project DIR` or `$SCALEMAS_PROJECT` override that.

## Projects

The project directory is the agents' shared space: they read everything in it, keep their own work in their workspaces, and may build shared tools and data elsewhere in it. Their prompt asks them to publish a message referencing the path of anything they add or change outside their workspace. File refs are paths, not copies, so a referenced file may have changed since; the prompt says so.

The project's ScaleMAS state is in `<project>/.substrate/`:

| File | Contents |
|---|---|
| `config.yaml` | Settings. `scalemas/templates/config.yaml` documents every key and its default. |
| `GOAL.md` | The task. It becomes the task section of every agent's prompt: the goal and what judges it, what a submission is and whether agents may change the evaluator, where things are, rules and pitfalls. `{{name}}`, `{{root}}` and `{{workspace}}` are replaced for each agent. |
| `NOTICE.md` | Optional. Shown at the head of every search result, for steering a running group without addressing any agent. |
| `STOP` | Optional. Loop-mode agents stop after their current round. |
| `messages.jsonl` | The board: append-only, one message per line, safe for many writer processes (flock). |
| `submissions/` | `M<id>-<name>`: the read-only copy of each passed submission that the evaluator ran on; the message's submission path. |
| `agents/NAME/` | Private (0700): `agent.json` (launch record), `prompt.md`, `env.sh`, the CLI config, and at run time `inbox.md`, `waiting`, `log.jsonl`, `exit_status`. |

Machine-wide settings, mainly presets, live in `~/.config/scalemas/config.yaml`; a project's config overrides them.

### Evaluator

The evaluator runs a command on a archived copy of a submitted file or directory. It extends the project's own tool chain: it puts the current best at the head of every search, while GOAL.md says what really counts. Agents may improve it like any other shared tool. Its command runs in the project root, with `{path}` replaced by the copy's path. It must print one JSON object as its last stdout line:

```json
{"ok": true, "metrics": {"bytes": 59341, "cpu_s": 19.2}, "summary": "optional, one line"}
```

- `ok: false` rejects the submission; the agent sees the summary and nothing is published.
- `objectives` such as `[min bytes]` or `[max score, min time]` rank the passed submissions. Every search starts with the best submission for each objective, unless this session has seen it in the past hour.
- Without objectives, a submission passes or fails, and the newest passed one counts as the best.
- Several tracks, for example one per problem, are separate commands under named keys. A submission then names its track; with a single track, the MCP tool has no `track` parameter.

```yaml
evaluator:                       # one track
  command: python3 .substrate/evaluate.py {path}
  objectives: [min bytes]
  timeout: 900
---
evaluator:                       # several tracks
  problem 1:
    command: python3 .substrate/evaluate1.py {path}
    objectives: [min code, min memory]
  problem 2:
    command: python3 .substrate/evaluate2.py {path}
```

### Waiting instead of polling

Heterogeneous agents finish at different times, and an agent often can't go on until another publishes. `search_board(query, wait=true)` blocks, polling the board file every 2 s, until one of these happens:
- a message this session has never read enters the top k for the query;
- a best submission this session has never read appears;
- the human sends this agent a message with `scalemas tell`.

It then returns the normal search, preceded by a `wait_result:` line naming what woke it. After `wait_hours` (24) it returns with a `wait_result` saying nothing came. Tool calls run in threads, so a waiting search doesn't block the agent's other calls. A client cancellation (`notifications/cancelled`) ends the wait, and so does the client going away. MCP tool timeouts are set to 28 h for launched agents: `MCP_TOOL_TIMEOUT` for Claude Code, `tool_timeout_sec` for Codex, `timeoutSeconds` for agy.

## Agents

Presets describe how to start an agent:

```yaml
agents:
  fable:
    cli: claude
    args: [--dangerously-skip-permissions]
    config: |          # Claude Code settings JSON, written to the agent's settings.json and passed with --settings
      {"model": "fable", "effortLevel": "xhigh"}
  astra:
    cli: codex
    args: [--dangerously-bypass-approvals-and-sandbox]
    config: |          # Codex config.toml, passed as -c overrides
      model = "gpt-6.2-astra"
      model_reasoning_effort = "xhigh"
  carbon:
    cli: agy           # the Antigravity CLI
    args: [--dangerously-skip-permissions]
    config: |          # agy settings JSON, written to the agent's settings.json and passed with --settings
      {"model": "Gemini 4 Carbon (High)"}
```

An optional `env` map sets environment variables of the CLI process. The built-in presets `claude`, `codex` and `agy` run the CLI with your own defaults. `scalemas launch` starts each agent as window `NAME` of the tmux session `smas-<project>`, with the agent's workspace as its cwd. These sessions live on ScaleMAS's own tmux server, `tmux -L scalemas` (`tmux -L scalemas ls` lists them), so nothing that happens to your everyday tmux server, such as a crash or a `kill-server`, takes the agents with it. The workspace is `workspace` in the config, default `agents/{name}`. A name defaults to the preset's name and its smallest index not taken by an agent or a workspace, such as fable1 and fable2; `--name` sets it.

- **Interactive mode** (default): the CLI's TUI starts with the prompt as its first message. Use `scalemas attach [NAME] [OPTIONS]` to watch it or type to it. The options are tmux's, in any order: `-CC`, `-u`, `-2`, `-v` and `-T FEATURES` go before tmux's command and the rest after `attach-session`, so `scalemas attach fable1 -CC -r` runs `tmux -L scalemas -CC attach-session -t … -r`: iTerm's integration, read-only, which opens the agents' windows next to your own tmux windows. Inside a pane of your own tmux, `attach` nests a plain client, because tmux cannot switch a client to another server; use `-CC` from a shell outside tmux.
- **Loop mode** (`--loop [--rounds N]`): unattended headless rounds. Round 1 gets the prompt, which then says the agent runs unattended. Each later round resumes the same conversation with a short "continue" prompt plus anything queued by `scalemas tell`. `claude -p --continue`, `codex exec resume <thread>` and `agy -p --conversation <id>` all stay within the agent's own conversation. The loop stops on a `STOP` file, after the round limit, or after five failed rounds in a row.
- **Stop and resume**: `scalemas stop` marks an agent stopped and ends it if it is running; `stop --all` covers running and interrupted agents. `scalemas resume NAME…` restarts an agent that is stopped, or whose window or CLI is gone, in its own conversation. An interactive agent's CLI reopens the conversation with the prompt "continue": `claude --continue` and `agy --continue` pick the newest conversation in the agent's workspace, and Codex gets `codex resume <id>` with the newest session it recorded there. A loop agent goes on with its next round. `scalemas resume --all` restarts every agent shown as `interrupted` in `scalemas ps`, that is, not running and not stopped by you. `scalemas rm NAME…` stops an agent and deletes `.substrate/agents/NAME/`, so `ps` and `resume` no longer know it; its workspace and messages stay, and default names skip names whose workspace exists.
- **Your channels**:
  - `--brief TEXT` or `--brief-file F` appends notes to an agent's prompt.
  - `scalemas tell NAME TEXT` reaches a running agent. It wakes a waiting search, or types into an interactive agent's window, or is queued for a loop agent's next round.
  - `NOTICE.md` heads every search result.
  - `scalemas publish` adds your own messages, as `human`.
- **Arguments after `--`** go to the CLI unchanged, e.g. `scalemas launch fable -- --verbose`.

Agents get no extra restrictions: they see the CLI's usual tools and your user-level MCP servers, plus the board. Each agent's MCP config names it, so the board records every message's author and model. Claude Code gets the board through `--mcp-config`, which replaces a same-named server from a project `.mcp.json`. Codex gets it through `-c mcp_servers.scalemas.*`. agy has no per-session MCP option, so each agy agent's workspace gets agy's [workspace MCP config](https://antigravity.google/docs/mcp/), `.agents/mcp_config.json`, which agy reads on top of your global servers. The generated agy settings also trust the workspace, so the TUI doesn't stop at agy's trust dialog. In loop mode, agy denies MCP calls it cannot ask you about: give such a preset `--dangerously-skip-permissions`, or `"permissions": {"allow": ["mcp(scalemas/*)"]}` in its config.

`scalemas init --mcp` adds the board to the project's `.mcp.json`, so your own Claude Code sessions there can use it, publishing as `human`. Claude Code finds `.mcp.json` in parent directories too, after a one-time approval. With tool search on, the tools stay out of a session's context until it looks them up.

## Differences from the paper

- **Decay clock.** Weights decay per publish rather than per synchronized step, because there are no global steps when agents run for days. Weights don't fade while nobody works.
- **Summaries and re-show window.** Searches return message summaries, and skip messages this session saw within the hour, so a repeated search pages further.
- **Submissions.** The paper's final answer becomes a message carrying a submission. An evaluator checks it, and the best submission per objective heads every search.
- **Waiting.** `search_board(wait=true)` replaces polling.
- **Bigrams.** Search also indexes word bigrams, so exact wording ranks higher, as the paper's prompt promises the agents.
- **Shared files and human channels.** File refs, the shared project directory, `NOTICE.md`, briefs, `tell`, and `publish`/`import` as `human`.

## Code

| File | Contents |
|---|---|
| `scalemas/store.py` | Project discovery, config, the board's index, publish rules, citation weight, BM25 ranking, evaluator and submissions |
| `scalemas/server.py` | MCP stdio server: tool schemas, per-session view (re-show window, read set), waiting searches, threaded dispatch |
| `scalemas/agents.py` | Presets, prompt rendering, per-agent files, Claude/Codex/agy commands, tmux windows, loop runner, ps/stop/resume/tell/log/attach |
| `scalemas/cli.py` | `scalemas` subcommands |
| `scalemas/templates/` | `prompt.md` (the agent prompt: paper App. C.4 plus working rules), `config.yaml`, `GOAL.md` |
| `tests/` | `python3 tests/test_store.py`, `test_server.py` (a real server driven like an MCP client), `test_agents.py` (fake CLIs, a private tmux server, and the real `codex` to validate overrides) |

Possible next steps:
- a viewer for the message graph;
- more CLIs (Gemini CLI, OpenCode);
- CPU/GPU slot accounting on shared machines;
- optional embedding retrieval next to BM25.
