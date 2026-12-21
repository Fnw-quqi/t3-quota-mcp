# t3-quota-mcp

[中文](./README.md) | **English**

A lightweight local **read-only** stdio MCP server for **T3 Code** (also compatible with Claude Code, Codex, Cursor, and any MCP client). It wraps existing CLIs ([CodexBar](https://github.com/steipete/CodexBar) and the official [Google Antigravity CLI (`agy`)](https://antigravity.google/docs/cli/reference/)) so orchestrator agents can inspect remaining subscription quotas and reset times for **OpenAI Codex** and single/multi-account **Google Antigravity** before dispatching tasks.

- **Motivation**: Bridges the gap while native quota reporting in T3 Code is in progress (tracked upstream in [pingdotgg/t3code#26439](https://github.com/pingdotgg/t3code/pull/26439)). Its normalized payload aligns forward-compatibly with PR #26439 (`usage.checkedAt` + `usage.windows[]`) for clean, zero-residue retirement once native support ships.
- **Technical specification**: See [docs/DESIGN.md](./docs/DESIGN.md).

---

## Key Features & Guarantees

- **Minimal read-only surface**: Exposes only **1** read-only MCP tool (`get_account_quotas`) to minimize agent context overhead. Never proxies model requests, switches accounts, mutates login state, or spends reset/paid credits.
- **Zero reinvention, zero credential access**: Invokes `codexbar` and `agy` as read-only subprocesses. Never reverse-engineers private cloud APIs, and never reads, logs, or returns OAuth tokens, cookies, API keys, OS keychains, or account emails.
- **Strict isolation & automatic OS proxy inheritance**: Builds subprocess environments from an explicit allowlist (stripping host-injected variables), isolates multi-account `agy` profiles via per-account directories, and automatically inherits OS system proxies through Python's standard library (zero hardcoded proxy ports).
- **Low latency & rate-limit safety**: Concurrent async polling + **60s** in-memory TTL cache + **10s** minimum refresh cooldown + **single-flight** concurrency deduplication + **10s** per-account timeout. One failing account never breaks healthy accounts.
- **Single-channel friendly**: Works cleanly if you only use Codex or only use Antigravity; missing CLIs report a safe per-account error without affecting other entries.

### Supported Adapters & Normalized Windows

All quotas are normalized to **remaining percentage `leftPercent` (`0..100`)**:

| Adapter | Provider | Underlying Command | Returned Windows |
| :--- | :--- | :--- | :--- |
| `codexbar` | OpenAI Codex (ChatGPT subscription) | `codexbar usage --provider codex --format json` | `5-hour`, `Weekly`, and `Monthly credits` (`pool: "credits"`, when reported by `codexbar`) |
| `agy` | Google Antigravity (single / multi-account) | `agy --no-server usage --json` | `5-hour` and `Weekly` across both `gemini` and `claude-gpt` pools |

---

## Prerequisites

- **Python 3.12+** and **[uv](https://docs.astral.sh/uv/)**
- **[CodexBar](https://github.com/steipete/CodexBar)** CLI (optional; required only for Codex accounts)
- Official **[Google Antigravity CLI (`agy >= 1.5.22`)](https://antigravity.google/docs/cli/reference/)** (optional; required only for Antigravity accounts)

---

## Quick Start

### 1. Install from Source

> `v0.1.0` is not yet published on PyPI. Clone from source and run via `uv`.

```bash
git clone https://github.com/Fnw-quqi/t3-quota-mcp.git
cd t3-quota-mcp
uv sync --extra dev
uv run t3-quota-mcp --version
```

### 2. Initialize Multi-Account Antigravity Profiles (If Using `agy`)

`t3-quota-mcp` does not log in, switch accounts, or read token files for you. To query multiple Antigravity accounts concurrently without colliding on the global OS keychain, create an isolated `0700` directory per account and log in with `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`:

```bash
mkdir -p -m 700 ~/.config/t3-quota-mcp/agy-profiles/account-1
HOME=~/.config/t3-quota-mcp/agy-profiles/account-1 \
  AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 \
  agy --no-server login

mkdir -p -m 700 ~/.config/t3-quota-mcp/agy-profiles/account-2
HOME=~/.config/t3-quota-mcp/agy-profiles/account-2 \
  AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 \
  agy --no-server login
```

> **Note**: Mapping profile directories to `providerInstanceId` values is local configuration—verify that each isolated directory is signed into the exact account matching its T3 Code instance ID.

### 3. Create Out-of-Repo Configuration

Real account mappings live strictly outside the repository at `~/.config/t3-quota-mcp/accounts.json` (overridable via `T3_QUOTA_MCP_CONFIG`). Copy the anonymous template [`./accounts.example.json`](./accounts.example.json) and edit it for your setup:

```bash
mkdir -p ~/.config/t3-quota-mcp
cp accounts.example.json ~/.config/t3-quota-mcp/accounts.json
```

Example configuration (never store emails, tokens, or passwords here):

```json
{
  "cacheTtlSec": 60,
  "minRefreshIntervalSec": 10,
  "perAccountTimeoutSec": 10,
  "binaries": {
    "codexbar": "codexbar",
    "agy": "agy"
  },
  "accounts": [
    {
      "providerInstanceId": "codex",
      "displayName": "Codex",
      "adapter": "codexbar",
      "provider": "codex"
    },
    {
      "providerInstanceId": "antigravity",
      "displayName": "account-1",
      "adapter": "agy",
      "plan": "AI Pro",
      "profileDir": "~/.config/t3-quota-mcp/agy-profiles/account-1"
    },
    {
      "providerInstanceId": "antigravity_2",
      "displayName": "account-2",
      "adapter": "agy",
      "plan": "AI Ultra",
      "profileDir": "~/.config/t3-quota-mcp/agy-profiles/account-2"
    }
  ]
}
```

Configuration reference:

- `cacheTtlSec` (default `60`): In-memory snapshot TTL in seconds.
- `minRefreshIntervalSec` (default `10`): Minimum cooldown in seconds between consecutive live refresh attempts (applies to both `force_refresh=true` and retries after failures; must not exceed `cacheTtlSec`).
- `perAccountTimeoutSec` (default `10`): Per-account subprocess timeout in seconds.
- `binaries`: Executable names or absolute paths for `codexbar` and `agy`. GUI-launched apps like T3 Code may inherit a narrower `PATH`; specify explicit binary paths in your out-of-repo config if needed.
- `accounts[]`:
  - `providerInstanceId`: Instance ID mapped to T3 Code.
  - `displayName`: Anonymous display label.
  - `adapter`: `codexbar` or `agy`.
  - `provider`: Optional for `codexbar`, defaults to `"codex"`.
  - `plan`: Optional static subscription tier label (e.g., `"AI Pro"`, `"AI Ultra"`). `codexbar` automatically detects the live tier (e.g., `"team"`) when reported by the CLI; adapters whose CLI does not report tier (such as `agy`) fall back to this configured label.
  - `profileDir`: Required for `agy`; `~` is expanded dynamically at runtime.

### 4. Run Local Diagnostics (`doctor`)

Before registering the server in an MCP client, verify your setup from the terminal (consumes zero MCP tool context):

```bash
uv run t3-quota-mcp doctor
# Or specify a custom config path:
uv run t3-quota-mcp doctor --config /Users/example/.config/t3-quota-mcp/accounts.json
```

`doctor` validates config JSON, checks `codexbar` and `agy` availability/versions, probes each configured account, and prints actionable fix commands if anything is missing or signed out.

---

## Registering in MCP Clients

The stdio MCP server command is:

```bash
uv run --directory /Users/example/t3-quota-mcp t3-quota-mcp
```

### T3 Code

In T3 Code **Settings -> Tools / MCP Servers**, add a local stdio MCP server (recommended: enable on a single test environment first):

- **Command**: `uv` (or the absolute path returned by `command -v uv` if your GUI `PATH` excludes `uv`)
- **Args**: `--directory`, `/Users/example/t3-quota-mcp`, `run`, `t3-quota-mcp`
- **Env (optional)**: Set `T3_QUOTA_MCP_CONFIG` if using a non-default config file location

Save and start a new thread to activate the tool.

### Generic MCP stdio Clients (Claude Code, Codex, Cursor, etc.)

```json
{
  "mcpServers": {
    "t3-quota-mcp": {
      "command": "uv",
      "args": [
        "--directory",
        "/Users/example/t3-quota-mcp",
        "run",
        "t3-quota-mcp"
      ]
    }
  }
}
```

---

## MCP Tool Contract & Output Example

The server registers a single read-only tool: `get_account_quotas(instance_ids?, force_refresh?)`

- `instance_ids` (optional `string[]`): Filter results to specific `providerInstanceId` entries; omit to query all configured accounts.
- `force_refresh` (optional `boolean`, default `false`): Bypass the 60s cache (still subject to the 10s minimum refresh cooldown).

Example JSON response:

```json
{
  "schemaVersion": "1.0",
  "generatedAt": "2026-12-20T03:20:00Z",
  "cacheTtlSec": 60,
  "accounts": [
    {
      "providerInstanceId": "codex",
      "displayName": "Codex",
      "adapter": "codexbar",
      "plan": "team",
      "status": "ok",
      "cached": false,
      "usage": {
        "checkedAt": "2026-12-20T03:19:59Z",
        "windows": [
          { "label": "5-hour", "pool": "default", "leftPercent": 84, "resetsAt": "2026-12-20T06:00:00Z" },
          { "label": "Weekly", "pool": "default", "leftPercent": 62, "resetsAt": "2026-12-25T00:00:00Z" },
          { "label": "Monthly credits", "pool": "credits", "leftPercent": 86, "resetsAt": "2027-01-01T00:00:00Z" }
        ]
      }
    },
    {
      "providerInstanceId": "antigravity",
      "displayName": "account-1",
      "adapter": "agy",
      "plan": "AI Pro",
      "status": "ok",
      "cached": false,
      "usage": {
        "checkedAt": "2026-12-20T03:19:59Z",
        "windows": [
          { "label": "5-hour", "pool": "gemini", "leftPercent": 70.4, "resetsAt": "2026-12-20T05:45:12Z" },
          { "label": "Weekly", "pool": "gemini", "leftPercent": 93.9, "resetsAt": "2026-12-27T02:29:26Z" },
          { "label": "5-hour", "pool": "claude-gpt", "leftPercent": 100.0, "resetsAt": null },
          { "label": "Weekly", "pool": "claude-gpt", "leftPercent": 100.0, "resetsAt": null }
        ]
      }
    }
  ]
}
```

If an individual account fails (missing CLI, signed out, timeout, or parse error), its entry reports a non-`"ok"` `status` (such as `"stale"` or `"unknown"`) with a sanitized `error` code string (such as `"timeout"` or `"cli_failed"`) while all other healthy accounts still return normally.

### Optional: Orchestrator Agent Prompt Snippet

> Before assigning work to a subagent account, call `get_account_quotas`. Prefer an account only when the relevant model quota window is fresh and shows clear remaining capacity (`leftPercent`). Treat missing, stale, or errored accounts as unknown (neither 0% nor available), and never invoke actions that switch accounts or spend reset credits.

---

## Security & Privacy Boundaries

- **Strict whitelisted output**: Raw CLI `stderr` and raw upstream payloads are never forwarded to MCP clients; a secondary regex redaction pass blocks `Bearer`, `ya29.`, `sk-`, and email-shaped strings.
- **Safe subprocess execution**: Invokes CLIs via argv arrays (never `shell=True`) with `stdin=DEVNULL`, `NO_COLOR=1`, hard timeout cleanup, allowlisted environment variables, and automatic OS proxy inheritance (`NO_PROXY=127.0.0.1,localhost`).
- **Out-of-repo configuration**: Real user configs live outside the repo at `~/.config/t3-quota-mcp/accounts.json`, backed by an automated privacy guard test suite.

---

## Development & Testing

```bash
uv run --extra dev pytest -v
```

Offline tests cover adapter parsing, normalization, caching/cooldown/single-flight behavior, partial failures, timeouts, `doctor` diagnostics, and repository privacy guards using sanitized synthetic fixtures (never touching real logins). Passing offline tests does not replace verifying your local CLIs and profile mappings with `uv run t3-quota-mcp doctor`.

---

## Clean Retirement (Once T3 Code PR #26439 Lands)

When [pingdotgg/t3code#26439](https://github.com/pingdotgg/t3code/pull/26439) is merged and native quota visibility is enabled in T3 Code, uninstall cleanly in two steps:

1. Remove the `t3-quota-mcp` entry from T3 Code MCP settings (or call `t3_mcp_server_update` with `server: null`).
2. Optionally delete your local clone and `~/.config/t3-quota-mcp/`.

---

## Related Files & Licensing

- Technical design: [docs/DESIGN.md](./docs/DESIGN.md)
- Anonymous config template: [accounts.example.json](./accounts.example.json)
- Third-party notices: [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)
- License: [MIT License](./LICENSE)
