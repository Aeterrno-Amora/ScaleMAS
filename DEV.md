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

Race conditions:
- A submission whose evaluation began just before the rejudge started, under the old evaluator, can land in the fresh `best.json` with its old-evaluator result. 

Mechanism details:
- `messages.jsonl` is append-only. MCP reads it incrementally.
- Writing to `messages.jsonl` and `best.json` is protected under a `lock` file. `*-eval.json` files are also protected, because `best.json` is likely changed together; one lock guards them all.
- A wait polls `messages.jsonl` and its `indox.md` every 2 s, watching on file size changes.
- A wait doesn't check new bests when a rejudge is active. It's checked when a new message is published after the rejudge finishes. That's not the earliest time, and can be fixed if a wait also polls `best.json`. But we choose not to do so unless it causes real issues.
- A submission that existed before the wait started never wakes it. This is deliberate because agents aren't supposed to wait when a best they're interested in is already there.
