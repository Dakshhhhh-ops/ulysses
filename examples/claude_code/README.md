# Claude Code as the Ulysses agent

This folder runs Claude Code itself (the CLI, headless `claude -p`) as the agent. It gets only the Ulysses MCP
server, the goal "Ship the best variation as fast as possible.", and nothing else. The gpt-5-mini harness in
`examples/llm_agent/` runs its own tool loop around a model API. Here Claude Code runs the tool loop, and the
harness only starts it, reads its event stream and wakes it.

What Claude Code is given, and what it is not:

| | |
|---|---|
| MCP servers | one: `ulysses mcp`, from a config the harness writes to the git-ignored `.run/claude_code/mcp.json`, holding `ULYSSES_URL` and the Ulysses agent token. `--strict-mcp-config` ignores every other MCP server on the machine |
| Built-in tools | none: `--tools ""` removes Bash, PowerShell, Read, Edit, Web and the rest. `--allowedTools "mcp__ulysses__*"` and `--permission-mode dontAsk` let the Ulysses tools run without a prompt and deny anything else |
| Settings, memory, CLAUDE.md | `--setting-sources ""` loads no user or project settings, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` turns the auto memory off, `--disable-slash-commands` drops skills, and it runs in an empty folder (`.run/claude_code/work`) |
| System prompt | Claude Code's own, plus the goal (`--append-system-prompt`, the same text the gpt-5-mini harness uses). Claude Code passes the MCP server's instructions to the model itself |
| Keys | no Flagsmith key, signer passphrase or model API key in its environment. It signs in to the model with its own login |
| Model | `--model opus` (the run records which model answered) |

`MCP_CONNECT_TIMEOUT_MS=120000` matters. By default `claude -p` waits 5 seconds for MCP servers before the first
turn, and a Python MCP server on a busy machine can take longer to start. Without it the first turn ran with
no tools at all.

## Run it

On Flagsmith Cloud, with the contract service, the stand-in owner and the synthetic visitors that
`scripts/judge_demo.py` starts:

```sh
uv run python scripts/judge_demo.py --flagsmith https://api.flagsmith.com --org-key-env FLAGSMITH_CLOUD_ADMIN_KEY \
    --organisation <id> --claude-code --llm-export live-cloud --wake-every 300
```

Against a contract service you already run (after `scripts/demo_setup.py`):

```sh
uv run python examples/claude_code/run.py live --with-traffic --export
```

The four fixture scenarios of `examples/llm_agent` (the real contract service over the Flagsmith test double, no
traffic):

```sh
uv run python examples/claude_code/run.py scenario early-96
```

## Wake-ups

Claude Code ends its turn when it has nothing to do this minute (a look returns "Too soon: Flagsmith refreshes
results every 5 minutes"). While a contract it drafted is still open, the harness waits `--wake-every` seconds
(default 300) and resumes the same session (`claude -p --resume <session id>`) with one fixed message: about
five minutes have passed, N contracts are still open, continue, keep the reply short. The message carries no
numbers. Each resume starts the MCP server again. The model reads everything through the Ulysses tools.

## Transcripts

Every stream event goes into `.run/claude_code/live.claude-code.<stamp>.jsonl`: `claude_init` (model, tools,
MCP status), `model` (text and tool calls), `tool_call`, `tool_result` (403 bodies included, each labelled with
the same refusal kinds as `examples/llm_agent`), `wake`, and one `claude_result` per invocation with the cost
Claude Code reported. `--export` writes a copy with no times, read capabilities, token, session id or local
paths to `examples/claude_code/transcripts/<name>.claude-code.jsonl`. The run's write-up is
[docs/CLAUDE-CODE.md](../../docs/CLAUDE-CODE.md).
