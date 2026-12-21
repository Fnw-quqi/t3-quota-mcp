# t3-quota-mcp

**中文** | [English](./README.en.md)

一个面向 **T3 Code**（同时兼容 Claude Code、Codex、Cursor 等任意 MCP 客户端）的轻量级本地**只读** stdio MCP 服务。它直接复用现成 CLI（[CodexBar](https://github.com/steipete/CodexBar) 与谷歌官方 [Antigravity CLI (`agy`)](https://antigravity.google/docs/cli/reference/)），让编排 Agent 在派发任务前只读查看 **OpenAI Codex** 及单账号/多账号 **Google Antigravity** 的剩余订阅额度与重置时间。

- **定位**：在 T3 Code 原生配额 MCP 能力合入前（上游跟踪见 [pingdotgg/t3code#26439](https://github.com/pingdotgg/t3code/pull/26439)）提供零侵入过渡方案；输出结构向前对齐 PR #26439 的 `usage.checkedAt` + `usage.windows[]` 约定，官方合入后可零残留退役。
- **技术规格**：详见 [设计文档](./docs/DESIGN.md)。

---

## 核心特性与设计保障

- **单工具极简只读**：MCP 侧仅注册 1 个只读工具 `get_account_quotas`，最小化 Agent 上下文占用；不代理模型请求、不切换账号、不修改登录状态、不消耗任何重置/付费额度。
- **不造底层轮子，零凭据接触**：直接通过只读子进程调用 `codexbar` 与 `agy`，不逆向私有 HTTP 接口，不读取、解析、记录或返回 OAuth Token、Cookie、API Key、系统钥匙串或账号邮箱。
- **严格隔离与自动继承系统代理**：子进程采用环境变量白名单构造（剥离宿主注入的隔离干扰变量），按账号隔离 `agy` 文件凭据目录，并通过 Python 标准库自动继承操作系统代理（不硬编码任何代理端口）。
- **低延迟与防限流**：异步并发拉取 + **60 秒**内存 TTL 缓存 + **10 秒**最小刷新冷却防抖 + **Single-Flight** 并发合并锁 + 单账号 **10 秒**超时保护；单一账号异常不影响其余健康账号返回。
- **单渠道独立可用**：只使用 Codex 或只使用 Antigravity 均可直接运行，缺失的 CLI 仅在对应条目上报安全错误状态。

### 支持的适配器与标准化窗口

所有额度统一换算为「**剩余百分比 `leftPercent`（`0..100`）**」：

| 适配器 | 渠道 | 底层命令 | 返回窗口 |
| :--- | :--- | :--- | :--- |
| `codexbar` | OpenAI Codex（ChatGPT 订阅） | `codexbar usage --provider codex --format json` | `5-hour`、`Weekly`，以及 `Monthly credits`（`pool: "credits"`，`codexbar` 返回时提供） |
| `agy` | Google Antigravity（单账号/多账号） | `agy --no-server usage --json` | 覆盖 `gemini` 与 `claude-gpt` 两个额度池的 `5-hour` 与 `Weekly` |

---

## 前置条件

- **Python 3.12+** 与 **[uv](https://docs.astral.sh/uv/)**
- **[CodexBar](https://github.com/steipete/CodexBar)** CLI（可选，仅查询 Codex 账号时需要）
- **谷歌官方 [Antigravity CLI (`agy >= 1.5.22`)](https://antigravity.google/docs/cli/reference/)**（可选，仅查询 Antigravity 账号时需要）

---

## 快速开始

### 1. 源码安装

> 当前版本（`v0.1.0`）尚未发布至 PyPI，请通过源码克隆并使用 `uv` 运行。

```bash
git clone https://github.com/Fnw-quqi/t3-quota-mcp.git
cd t3-quota-mcp
uv sync --extra dev
uv run t3-quota-mcp --version
```

### 2. 初始化多账号 Antigravity Profile（如使用 `agy`）

`t3-quota-mcp` 不会替你登录、切换账号或读取凭据文件。若需同时查询多个 Antigravity 账号，请为每个账号建立独立的 `0700` 目录，并通过 `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` 将登录态隔离到各自目录（绕开操作系统全局单钥匙串）：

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

> **提示**：目录与 `providerInstanceId` 的映射属于本地配置，请自行确认每个独立目录所登录的账号与 T3 Code 中的实例 ID 一一对应。

### 3. 创建仓外配置文件

真实账号映射严格存放在代码仓之外，默认路径为 `~/.config/t3-quota-mcp/accounts.json`（可通过环境变量 `T3_QUOTA_MCP_CONFIG` 覆盖）。请从匿名模板 [`./accounts.example.json`](./accounts.example.json) 复制并按需修改：

```bash
mkdir -p ~/.config/t3-quota-mcp
cp accounts.example.json ~/.config/t3-quota-mcp/accounts.json
```

配置示例（不要在配置文件中存放任何邮箱、Token 或密码）：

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

核心字段说明：

- `cacheTtlSec`（默认 `60`）：内存快照缓存秒数。
- `minRefreshIntervalSec`（默认 `10`）：相邻两次实时刷新之间的最小冷却秒数（同时保护 `force_refresh=true` 与失败后重试，且不得大于 `cacheTtlSec`）。
- `perAccountTimeoutSec`（默认 `10`）：单个账号 CLI 探活超时秒数。
- `binaries`：外部 CLI 命令名或绝对路径（`codexbar`、`agy`）。由图形界面启动的 T3 Code 可能拥有精简 `PATH`，如遇找不到命令，可在仓外配置中填入绝对路径。
- `accounts[]`：
  - `providerInstanceId`：映射到 T3 Code 的实例 ID。
  - `displayName`：匿名展示别名。
  - `adapter`：`codexbar` 或 `agy`。
  - `provider`：仅 `codexbar` 可选，默认 `"codex"`。
  - `plan`：可选的订阅档位静态标签（如 `"AI Pro"`、`"AI Ultra"`）。`codexbar` 会优先自动从 CLI 读取实时档位（如 `"team"`）；`agy` 等 CLI 不返回档位的渠道可通过此字段标注并透传给 Agent。
  - `profileDir`：仅 `agy` 必填，支持运行时自动展开 `~`。

### 4. 运行本地一键自检（`doctor`）

在接入 MCP 客户端前，先在终端运行 `doctor`（不占用任何 Agent 上下文）：

```bash
uv run t3-quota-mcp doctor
# 指定自定义配置路径：
uv run t3-quota-mcp doctor --config /Users/example/.config/t3-quota-mcp/accounts.json
```

`doctor` 会检查配置文件语法、`codexbar`/`agy` 安装与版本，并逐一探活已配置账号，输出清晰状态与可复制的修复建议。

---

## 接入 MCP 客户端

MCP stdio 启动命令为：

```bash
uv run --directory /Users/example/t3-quota-mcp t3-quota-mcp
```

### 在 T3 Code 中接入

在 T3 Code 的 **Settings → Tools / MCP Servers** 中新增本地 stdio MCP 服务（也可在测试环境先行启用）：

- **Command**：`uv`（若 GUI 环境 `PATH` 不含 `uv`，可填写终端 `command -v uv` 输出的绝对路径）
- **Args**：`--directory`、`/Users/example/t3-quota-mcp`、`run`、`t3-quota-mcp`
- **Env（可选）**：如需自定义配置路径，设置 `T3_QUOTA_MCP_CONFIG`

保存后新开会话即可使用。

### 通用 MCP stdio 客户端（Claude Code / Codex / Cursor 等）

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

## MCP 工具契约与输出示例

服务仅暴露 1 个只读工具：`get_account_quotas(instance_ids?, force_refresh?)`

- `instance_ids`（可选 `string[]`）：按 `providerInstanceId` 过滤；省略时返回全部已配置账号。
- `force_refresh`（可选 `boolean`，默认 `false`）：跳过 60 秒缓存强制刷新（仍受 10 秒最小刷新冷却保护）。

返回 JSON 示例：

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

当单个账号异常（未安装 CLI、未登录、超时或解析失败）时，该条目会带有非 `"ok"` 的 `status`（如 `"stale"` 或 `"unknown"`）及脱敏后的 `error` 错误码字符串（如 `"timeout"`、`"cli_failed"`），其余正常账号仍照常返回。

### 可选：编排 Agent 提示词片段

> 在为子代理选择账号前，先调用 `get_account_quotas` 查看实时余量。仅当目标模型对应的额度窗口为最新数据且 `leftPercent` 明确充足时，才优先分配给该账号；若某账号返回错误、数据缺失或身份不明确，将其视为未知状态（不要当作 0% 或默认可用），且绝不调用任何切换账号或消耗重置额度的操作。

---

## 安全与隐私边界

- **严格白名单构造输出**：绝不将子进程原始 `stderr` 或原始 CLI 响应原样透传给 MCP 客户端，并附加正则二次脱敏防线拦截 `Bearer`、`ya29.`、`sk-` 及邮箱形态字符串。
- **安全子进程执行**：始终以 `argv` 数组拉起子进程（禁用 `shell=True`），强制 `stdin=DEVNULL`、`NO_COLOR=1` 与硬超时清理；采用白名单环境变量并自动继承 OS 系统代理（设置 `NO_PROXY=127.0.0.1,localhost`）。
- **配置与凭据零入仓**：真实配置仅保存在仓外 `~/.config/t3-quota-mcp/accounts.json`，仓库内置自动化隐私卫兵测试持续拦截敏感信息。

---

## 开发与测试

```bash
uv run --extra dev pytest -v
```

离线单元测试覆盖适配器解析、归一化、缓存/冷却/单飞锁、局部失败、超时、`doctor` 自检以及仓库隐私卫兵检查，全部使用脱敏合成夹具，不触碰真实登录态。上线接入前请务必使用 `uv run t3-quota-mcp doctor` 验证本机 CLI 与真实 profile 映射。

---

## 平滑退役（待 T3 Code PR #26439 合入后）

当 [pingdotgg/t3code#26439](https://github.com/pingdotgg/t3code/pull/26439) 合入主线且你在 T3 Code 中启用原生配额上报后，只需两步即可零残留退出：

1. 在 T3 Code 设置中移除 `t3-quota-mcp` MCP 服务注册项（或调用 `t3_mcp_server_update` 将其置为 `null`）。
2. 如不再需要，直接删除本地仓库目录与 `~/.config/t3-quota-mcp/` 即可。

---

## 相关文档与开源声明

- 技术设计文档：[DESIGN.md](./docs/DESIGN.md)
- 匿名配置模板：[accounts.example.json](./accounts.example.json)
- 第三方依赖声明：[THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)
- 开源协议：[MIT License](./LICENSE)
