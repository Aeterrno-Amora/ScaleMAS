## Code

| File | Contents |
|---|---|
| `scalemas/store.py` | Project discovery, config, the board's index, publish rules, citation weight, BM25 ranking, evaluator and submissions |
| `scalemas/server.py` | MCP stdio server: tool schemas, per-session view (re-show window, read set), waiting searches, threaded dispatch |
| `scalemas/agents.py` | Presets, prompt rendering, per-agent files, Claude/Codex/agy commands, tmux windows, loop runner, ps/stop/resume/tell/log/attach |
| `scalemas/cli.py` | `scalemas` subcommands |
| `scalemas/templates/` | `prompt.md` (the agent prompt: paper App. C.4 plus working rules), `config.yaml`, `GOAL.md` |
| `tests/` | `python3 tests/test_store.py`, `test_server.py` (a real server driven like an MCP client), `test_agents.py` (fake CLIs, a private tmux server, and the real `codex` to validate overrides) |

## Next steps and known issues

- embedding retrieval next to BM25;
- a viewer for the message graph;
- more CLIs (OpenCode, Gemini CLI);
- can't deal with approval prompts, set autoMode or bypassPermissions to avoid them.
- ESC interrupting claude and agy will not set the state to `idle`, because they don't provide an interruption hook. (agy supports a more direct status-line callback approach, but Claude Code and Codex status-line doesn't provide the states we need.)
- Use OSC 7501 instead of hooks to detect idle/working state after tmux supports it.
- Every model has its own habits. For example, Astra tends to write more messages and stop early; Fable is slow but steady; Neon likes exclamation and congratulates every progress. It can be beneficial to tailor the prompt for each model. But I don't intend to do so, since models update frequently.

## Requirements for adding CLIs

- Support project-level MCP.
- Support both interactive mode and headless mode, for both modes in ScaleMAS to work.
- Typing into a busy interactive agent's window should queue the prompt for the next tool loop.
- Support hooks for us to inspect idle/working status.

## Trivia

This section documents theoretically possible bugs that are unlikely in normal usage, designs that may make certain things hard, and obscure reasons behind some design choices.

### Race conditions

- A submission whose evaluation began just before the rejudge started, under the old evaluator, can land in the fresh `best.json` with its old-evaluator result. 

### Core mechanisms

- `messages.jsonl` is append-only. MCP reads it incrementally.
- Writing to `messages.jsonl` and `best.json` is protected under a `lock` file. `*-eval.json` files are also protected, because `best.json` is likely changed together; one lock guards them all.
- A wait polls `messages.jsonl` and its `indox.md` every 2 s, watching on file size changes.
- A wait doesn't check new bests when a rejudge is active. It's checked when a new message is published after the rejudge finishes. That's not the earliest time, and can be fixed if a wait also polls `best.json`. But we choose not to do so unless it causes real issues.
- A submission that existed before the wait started never wakes it. This is deliberate because agents aren't supposed to wait when a best they're interested in is already there.

### Memory limit

Requirements:
- **Linger**: `loginctl show-user $USER -p Linger` should be yes. If not, enable once with `loginctl enable-linger`.
- **cgroup v2**: If `stat -fc %T /sys/fs/cgroup` prints `tmpfs` instead of `cgroup2fs`, the machine boots with cgroup v1 (e.g. `systemd.unified_cgroup_hierarchy=0` in `/proc/cmdline`), and per-user memory limits are impossible without root.

| | Mechanism | Root | Linger | cgroup v2 |
|---|---|---|---|---|
| Primary limit | systemd-run | ✗ | ✓ | ✓ |
| Secondary backstop | oom_score_adj | ✗ | ✗ | ✗ |
| Last safety net | systemd-oomd | ✓ | ✗ | ✓ (and PSI) |

Check that the primary limit really kills:
```bash
systemd-run --user --scope -p MemoryMax=200M -p MemorySwapMax=0 -- python3 -c 'bytearray(600 * 2**20)'
# expected: "Killed", exit status 137
```

Details on the primary and secondary guard: each agent's CLI runs in its own systemd user scope `smas-<project>-<name>.scope`, covering its MCP server and anything it calls or executes. These limits are put on the scope:
- `MemoryMax`: configured by the `memory:` key in the preset. Above it, the kernel kills the highest-memory process inside the scope, usually the runaway command. The agent sees "Killed" and goes on.
- `MemoryHigh`: 90% of `MemoryMax`. Above it, the kernel reclaims memory and slows the agent down before killing anything.
- `MemorySwapMax=0`: without this, a runaway allocation fills the swap and slows the whole machine for minutes instead of being killed.
- `TasksMax=4096`: limits fork bombs.
- `OOMPolicy=continue`: kill one process rather than stop the whole scope.
- Agents with a limit also get `oom_score_adj` 500.
- Stopping, removing or restarting an agent kills what is left in its scope.

The limit is saved when an agent is launched, and `resume` keeps it; changing a preset only affects agents launched afterwards. Check actual usage with `systemctl --user show smas-<project>-<name>.scope -p MemoryPeak`, or live with `systemd-cgtop --user`.

Do not use `ulimit -v`: Node (Claude Code), the JVM and torch reserve far more virtual memory than they use, so they fail at startup.
