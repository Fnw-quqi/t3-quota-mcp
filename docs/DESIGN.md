# `t3-quota-mcp` 技术设计文档

> **状态**：v0.1.0 核心研发与本机实测已完成（基于 Phase 0 验证与 v1.0 规格实现）  
> **开源协议**：MIT  
> **运行环境**：Python 3.12+（`uv`）· FastMCP（MCP stdio）  
> **定位**：面向 **T3 Code** 用户（同时兼容 Claude Code、Codex、Cursor 等任意支持 MCP 的客户端）的轻量本地只读配额 MCP 服务。复用现成官方/社区 CLI（`CodexBar` 与谷歌官方 `agy >= 1.5.22`），让 Agent 只读查看 Codex 及多账号 Google Antigravity 的剩余订阅额度——不重复造轮子、不逆向私有接口、不暴露任何账号凭据。

---

## 1. 背景、目标与非目标

### 1.1 背景与痛点
- **T3 Code** 界面（侧边栏 **Usage → Limits** / `/usage-limits`）已能聚合展示各账号订阅额度，但当前内置 MCP 尚未向 Agent 暴露只读配额字段（上游进展见 [pingdotgg/t3code#26439](https://github.com/pingdotgg/t3code/pull/26439)）。
- 在多账号并发编排子代理（如 Codex + 多个 Antigravity 订阅账号）时，Agent 无法预先了解各号剩余余量与重置时间，只能撞上限流后再被动重试或切换。

### 1.2 设计目标（Goals）
1. **不重复造底层轮子**：直接复用经过验证的现成 CLI（`CodexBar`、`agy`），不自行维护各厂商随时变动的上游私有 HTTP 配额接口。
2. **严格只读 & 零凭据泄漏**：仅按白名单返回标准化配额数值（剩余百分比、重置时间、状态）；绝不读取、解析、日志记录或返回任何 OAuth Token、Cookie、API Key 或账号邮箱。
3. **向前兼容 T3 Code 原生结构**：输出按 T3 Code `providerInstanceId` 映射，核心字段对齐 PR #26439 提案格式（`usage.checkedAt` + `usage.windows[]`），未来官方合入后可平滑退役。
4. **单渠道独立可用**：只使用 Codex 或只使用 Antigravity 的用户均可直接运行；未安装或未配置的 CLI 仅标记对应条目错误，不拖垮其他正常账号。
5. **低延迟 & 防限流**：异步并发拉取 + 60 秒内存 TTL 缓存 + 单飞锁（single-flight）并发合并 + 单源 10 秒超时保护。
6. **最小上下文占用**：MCP 侧仅注册 **1 个只读工具**（`get_account_quotas`）；另在终端提供不占 Agent 上下文的 `doctor` 一键自检子命令。

### 1.3 非目标（Non-Goals）
- ❌ 不做账号切换、请求代理或自动任务路由（交由 T3 Code 与用户的编排规则处理）。
- ❌ 不调用未公开的私有云端配额 API（规避风控/封号风险）。
- ❌ 不读取或修改 T3 Code 内部凭据库及系统钥匙串。
- ❌ v1 不自动改写用户的 Agent 技能/调度协议（先以手动查询跑稳，后续按需集成）。

---

## 2. 版本范围（v1 与后续演进）

| 版本 | 覆盖渠道 | 底层适配器 | 说明 |
| :--- | :--- | :--- | :--- |
| **v1.0** | **OpenAI Codex**（ChatGPT 订阅） | `codexbar`（`codexbar usage --provider codex --format json`） | 单 provider 过滤，响应快 |
| **v1.0** | **Google Antigravity**（单账号 / 多账号） | `agy`（`agy --no-server usage --json`） | 借助官方文件凭据隔离开关实现多号独立目录并发查询 |
| **v1.1+** | 可选本地只读 HTTP 状态接口 | `http_readonly` *(预留)* | 仅通过用户仓外配置扩展，源码保持 100% 通用中立 |

---

## 3. 整体架构与数据流

```mermaid
flowchart LR
    Agent["MCP 客户端 (T3 Code / Claude Code / Codex / Cursor)"] -->|"stdio: get_account_quotas()"| MCP["t3-quota-mcp (只读薄壳)"]

    subgraph Core["核心管线"]
        Cache["60s TTL 缓存 + Single-Flight 并发合并锁"]
        Runner["异步并发采集器 (单源超时 10s)"]
        Sanitizer["白名单归一化 & 敏感信息脱敏防线"]
    end

    MCP --> Cache
    Cache -->|"缓存未命中 / force_refresh"| Runner
    Runner -->|"argv 子进程 (stdin=DEVNULL)"| A1["codexbar usage --provider codex --format json"]
    Runner -->|"argv 子进程 xN (独立隔离环境)"| A2["agy --no-server usage --json"]

    A1 --> Sanitizer
    A2 --> Sanitizer
    Sanitizer -->|"脱敏 JSON 快照"| Agent
```

### 执行流程
1. Agent 调用只读工具 `get_account_quotas(instance_ids?, force_refresh?)`。
2. 若 60 秒内存缓存命中且未要求强制刷新，立即返回（`cached: true`）。
3. 缓存未命中或允许刷新（受 10 秒最小刷新冷却防抖保护）时，经 single-flight 锁合并重复并发请求，通过 `asyncio.create_subprocess_exec` 并发拉起目标 CLI 子进程。
4. 各适配器只按**白名单**提取窗口数据，统一换算为「**剩余百分比 `leftPercent`（`0..100`）**」，并将异常映射为安全枚举错误码与脱敏提示。
5. 单一账号失败（未安装 CLI、未登录、超时）仅影响该条目，不影响其余正常账号返回。

---

## 4. MCP 工具契约、诊断命令与配置分离

### 4.1 MCP 工具定义（单工具极简设计）
仅暴露 1 个只读工具，最大程度节省 Agent 上下文：

```json
{
  "name": "get_account_quotas",
  "description": "只读查询已配置 AI 订阅账号的剩余配额百分比与重置时间，按 T3 Code providerInstanceId 映射。",
  "inputSchema": {
    "type": "object",
    "properties": {
      "instance_ids": {
        "type": ["array", "null"],
        "items": { "type": "string" },
        "description": "可选。按 providerInstanceId 列表过滤；省略或传 null 则查询全部已配置账号。"
      },
      "force_refresh": {
        "type": "boolean",
        "default": false,
        "description": "可选。跳过 60 秒缓存强制刷新（仍受 10 秒最小刷新冷却保护）。"
      }
    }
  }
}
```

### 4.2 标准化输出 Schema（向前对齐 T3 Code PR #26439）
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
> **归一化约定**：`leftPercent` 始终代表「**剩余额度百分比（`0..100`）**」。例如 `codexbar` 的 `usedPercent: 16` 转换为 `84`，`agy` 的 `remaining_fraction: 0.939` 转换为 `93.9`，避免不同工具方向混用导致误读。

### 4.3 仓外配置文件（与代码仓严格隔离）
- 仓库内仅提供匿名示例文件 `accounts.example.json`。
- 用户真实配置放在仓库外的 `~/.config/t3-quota-mcp/accounts.json`（可通过 `T3_QUOTA_MCP_CONFIG` 环境变量覆盖），且同样**不存任何密钥**：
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
> **跨机可移植性**：二进制命令默认经 `PATH` 解析（支持在仓外配置中按机器覆写），路径中的 `~` 在运行时动态展开，兼容 macOS 与 Windows。

### 4.4 终端一键自检子命令（`doctor`）
在终端运行 `uv run t3-quota-mcp doctor`，打印直观体检单，帮助零基础用户与首次安装者快速排障（不增加任何 MCP 工具或 Agent 上下文负担）：
- 检查配置文件是否存在且 JSON 格式合法；
- 检查 `codexbar` 与 `agy` 是否已安装及版本是否满足要求（缺失时直接给出官方安装指引）；
- 逐项探活已配置账号（`正常` / `未登录` / `超时` / `CLI 缺失`），并附可直接复制的修复命令。

---

## 5. 适配器工程细节（Phase 0 已实测验证）

### 5.1 Codex 适配器（`codexbar`）
- 执行 `codexbar usage --provider codex --format json`。
- 将 `[0].usage.primary`（5 小时窗口）、`[0].usage.secondary`（周窗口）及 `[0].credits.codexCreditLimit`（月度额度，如有）映射为统一 `windows`，并按白名单提取 `[0].usage.planObservation.rawPlan` 作为可选 `plan` 字段（CLI 不返回档位的渠道可在仓外 `accounts.json` 选填静态 `plan` 标签）。
- 严格丢弃原始输出中的个人信息字段（如 `accountEmail`、`identity`）。

### 5.2 多账号 Antigravity 适配器（`agy`）
当 MCP 作为 Agent 宿主（如 T3 Code）的子进程运行时，为确保多账号稳定并发隔离，每次调用 `agy` 子进程均执行四步已验证的隔离措施：
1. **环境变量白名单构造**：子进程环境严格按安全白名单构造，天然剥离宿主可能注入的变量（如 `GEMINI_HOME`、`ANTIGRAVITY_APP_DATA_DIR`、`ANTIGRAVITY_AGENTAPI_EXE`、`ANTIGRAVITY_SOURCE_METADATA`、`SSH_CONNECTION`、`SSH_CLIENT`、`SSH_TTY`、`BROWSER`），彻底防止串读或干扰宿主实例目录。
2. **按账号文件凭据隔离**：设置 `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` 与 `HOME=<展开后的 profileDir>`（目录权限 `0700`），绕开操作系统全局单钥匙串，使多个账号可安全并存、并发查询互不覆盖。
3. **自动继承系统代理**：当环境未显式设置 `HTTPS_PROXY` / `HTTP_PROXY` 时，调用 Python 跨平台标准库 `urllib.request.getproxies()` 自动读取操作系统代理并注入，同时设置 `NO_PROXY=127.0.0.1,localhost`（不硬编码任何端口号）。
4. **零 Token 非交互探活**：以 `stdin=DEVNULL` 执行 `agy --no-server usage --json`，解析 `command.data.groups[].buckets[]`（`window`、`remaining_fraction`、`reset_time`）。

---

## 6. 安全、隐私与可靠性保障

| 关注点 | 应对措施 |
| :--- | :--- |
| **零凭据泄漏** | 严格白名单构造输出；绝不将子进程原始 `stderr` 或原始 CLI 响应原样透传给 MCP 客户端；附加正则二次脱敏防线拦截 `Bearer`、`ya29.`、`sk-` 及邮箱形态。 |
| **防子进程卡死** | 强制 `stdin=DEVNULL`、`NO_COLOR=1`、禁用 `shell=True`、单源 10 秒硬超时并在超时时清理子进程组。 |
| **防触发限流** | 60 秒 TTL 缓存 + 10 秒最小刷新冷却 + single-flight 并发合并锁。 |
| **开源仓隐私卫生** | 源码、文档、示例配置与测试夹具零个人路径、零真实邮箱、零私有代理名；通过 `tests/test_privacy_guard.py` 自动化卫兵测试持续拦截。 |
| **平滑一键退役** | 待 T3 Code 合入 PR #26439 并开启原生开关后，删除该 MCP 注册项（如 `t3_mcp_server_update(..., server=null)`）即可零残留退出。 |

---

## 7. 仓库目录结构

```text
t3-quota-mcp/
├── AGENTS.md                   # 面向贡献者与编码 Agent 的公开协作与隐私规范
├── LICENSE                     # MIT 开源协议
├── README.md                   # 中文主文档（源码安装、配置、doctor、T3 接入与退役）
├── README.en.md                # 英文文档（同步维护）
├── THIRD_PARTY_NOTICES.md      # 上游工具（CodexBar、agy）声明与致谢
├── pyproject.toml              # 依赖仅 mcp (+ dev: pytest)
├── accounts.example.json       # 匿名占位符示例配置
├── docs/
│   └── DESIGN.md               # 本设计文档（技术规格唯一真源）
├── src/t3_quota_mcp/
│   ├── __init__.py
│   ├── cli.py                  # MCP stdio 启动入口与 `doctor` 诊断子命令
│   ├── server.py               # FastMCP 服务端、`get_account_quotas`、缓存与 single-flight
│   ├── config.py               # 仓外配置读取、`~` 路径展开与校验
│   ├── sanitize.py             # 白名单归一化、错误码映射与敏感信息二次拦截
│   └── adapters/
│       ├── __init__.py
│       ├── base.py             # 公共环境变量净化、系统代理检测与超时子进程执行器
│       ├── codexbar.py         # CodexBar JSON 适配器
│       └── agy.py              # 多账号隔离 `agy usage --json` 适配器
└── tests/
    ├── fixtures/               # 彻底脱敏后的真实 CLI 输出夹具
    ├── test_adapters.py        # 解析、归一化、局部失败、超时与缓存单元测试
    ├── test_doctor.py          # `doctor` 一键自检测试
    └── test_privacy_guard.py   # 仓库通用隐私脱敏卫兵测试
```

---

## 8. 里程碑规划

- **Phase 0 · 前置可行性小实验（已完成）**：实测验证 `CodexBar` JSON 输出、`agy 1.6.1` 多号隔离（`AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`）、宿主环境变量剥离、系统代理自动继承与 4 账号并发查询（总耗时 ~3.3s）。
- **Phase 1 · 核心研发与验证**：初始化开源仓库骨架（`LICENSE`、`AGENTS.md`、`pyproject.toml`、中英 README），实现 MCP 服务端、双适配器、`doctor` 自检、全套 `pytest` 单元测试与隐私卫兵测试。
- **Phase 2 · T3 Code 端到端联调**：配置仓外 `~/.config/t3-quota-mcp/accounts.json`，通过 `t3_mcp_server_update` 挂入 T3 Code，对比实测返回结果与 T3 `/usage-limits` 并完成发版前体检。
- **Phase 3 · 后续按需扩展**：稳定运行后，视实际需求评估是否补充通用 `http_readonly` 适配器或接入编排协议。
