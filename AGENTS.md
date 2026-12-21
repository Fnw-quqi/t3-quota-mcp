# 仓库工程规范（`t3-quota-mcp`）

本仓库为**公开开源仓库**（MIT 协议）。所有在本工作区协作的编程智能体（Agent）与贡献者均须遵守本规范，确保全部受控文件、测试、文档与提交记录整洁、可移植且符合开源社区安全标准。

---

## 1. 开源隐私与中立性（硬性规则）

严禁将开发环境、Shell 或宿主机配置中的个人或本机上下文泄漏到任何受控文件（源码、配置模板、文档、注释、提交信息或测试夹具）中：

- **严禁凭证与个人数据**：不得提交 OAuth Token、Cookie、API Key、密码、包含账号身份信息的原始 CLI 配额输出或真实邮箱地址。
- **严禁本机路径与真实用户名**：`pytest` 测试须使用 `tmp_path` 或隔离的临时目录；文档与示例仅可使用明确虚构的占位符，如 `/Users/example/t3-quota-mcp`、`C:\Users\example\t3-quota-mcp`、`~/.config/t3-quota-mcp/...` 与 `user@example.com`。严禁提交任何云同步目录或真实宿主机用户主目录路径。
- **严禁私有中转名称与硬编码代理端口**：示例、测试夹具与适配器逻辑须保持 100% 供应商中立，严禁出现私有中转或代理服务名称，也严禁硬编码代理主机或端口号。
- **公开安全的 Git 身份**：在首次提交/推送或将仓库设为公开前，须确认 `git config user.email` 为公开安全地址（优先使用 GitHub 的 `users.noreply.github.com` 匿名邮箱，可在 GitHub 设置 *Settings -> Emails -> Keep my email addresses private* 中启用）。

---

## 2. 分支、提交与发版卫生

- **保持 `main` 分支整洁可发版**：不要直接在 `main` 上堆积大型、无关或半成品改动。非琐碎变更应使用短期分支，如 `feat/<topic>`、`fix/<topic>`、`docs/<topic>`、`refactor/<topic>` 或 `chore/<topic>`。
- **约定式中文提交**（Conventional Commits）：提交信息遵循 `type(scope): 中文描述` 格式，简洁且作用域明确（如 `feat(adapters): ...`、`fix(server): ...`、`docs: ...`、`test: ...`、`chore: ...`）。
- **作用域与语义化版本纪律**（SemVer）：每次提交或 PR 仅聚焦一项内聚变更。发布新版本时，须同步更新 `pyproject.toml`、CLI `--version` 输出与发行说明中的版本元数据。
- **收尾核查与人工确认提交**：完成修改后检查 `git status --short` 与 `git diff --stat`，确保无残留临时文件或误改内容。除非维护者明确要求，AI 不自动运行 `git commit` 或 `git push`，应在收尾时汇报变动摘要并提供建议的中文提交文案供人工审核。

---

## 3. 验证、语言规范与文档同步（Definition of Done）

- **提交、合并与发版前必跑校验**：
  ```bash
  uv run --extra dev pytest -v
  uv run t3-quota-mcp --version
  ```
  针对真实本地 CLI 与仓外配置进行联调验证时，额外执行 `uv run t3-quota-mcp doctor`（严禁提交任何真实本地配置或输出）。
- **隐私卫兵测试**：始终保持 `tests/test_privacy_guard.py` 全部通过，严禁削弱、绕过或跳过其检查项。
- **中文优先（内外有别）语言规范**：
  - `README.md` 为简体中文主档，同时同步维护英文副档 `README.en.md`；仓内工程文档（`AGENTS.md`、`docs/DESIGN.md`）与源码内部逻辑/防坑注释默认中文优先（保留准确的专业英文技术术语）。
  - Git 提交遵循 `type(scope): 中文描述`（如 `feat(adapters): ...`、`fix(server): ...`、`docs: ...`）。
  - 代码标识符、MCP 协议字段（如 `leftPercent`、`schemaVersion`）、配置键名及 CLI/协议报错信息保持英文，确保跨语言工具链与上游协议的兼容性。
- **同一变更内保持文档同步**：
  - 凡涉及 CLI 命令、配置字段、MCP 工具契约或集成方式调整，必须**同时**更新 `README.md`（简体中文主档）与 `README.en.md`（英文副档）。
  - 在对应版本实际发布至 PyPI 之前，不得将尚未发布的包源安装命令（如 `uvx t3-quota-mcp` 或 `pip install t3-quota-mcp`）作为首选已验证安装方式；应以源码安装（`git clone` + `uv sync --extra dev`）为首推路径。
  - 新增依赖或致谢上游开源工具时同步更新 `THIRD_PARTY_NOTICES.md`，并保持 `docs/DESIGN.md` 与当前架构决策一致。

---

## 4. 项目专属工程与安全不变量

- **运行环境与跨平台兼容**：基于 Python `>= 3.12`，使用 `uv` 管理依赖，构建于官方 `mcp` Python SDK（基于 stdio 的 `FastMCP`），支持 Linux、macOS 与 Windows 跨平台运行（见 `.github/workflows/ci.yml`）。路径中的 `~` 须在运行时动态展开，避免任何仅限 POSIX 的隐式假设。
- **严格只读的单工具 MCP 接口面**：
  - 仅暴露单一工具 `get_account_quotas(instance_ids?, force_refresh?)`，返回 `schemaVersion: "1.0"` 及归一化至 `0..100` 的 `leftPercent` 额度窗口结构，前向兼容 `T3 Code PR #26439`。
  - 本地排障与自检逻辑归口至 CLI `doctor` 子命令，避免膨胀 Agent 的工具上下文。
  - 严禁新增任何切换账号、代理模型请求、修改凭证或消耗重置额度的工具与副作用行为。
- **仓外配置分离与零凭证接触**：
  - 真实用户配置存放于仓库外部的 `~/.config/t3-quota-mcp/accounts.json`（可通过环境变量 `T3_QUOTA_MCP_CONFIG` 覆盖）；仓库内仅跟踪匿名模板 `accounts.example.json`。
  - 严禁读取、解析、记录日志或返回 OAuth Token、Cookie、API Key、账号邮箱、T3 Code 内部存储或操作系统钥匙串条目。
- **子进程隔离、系统代理继承与输出脱敏**：
  - 调用外部 CLI 一律使用参数数组方式（`asyncio.create_subprocess_exec`），严禁使用 `shell=True`；统一配置 `stdin=DEVNULL`、`NO_COLOR=1` 及单账号超时控制（`perAccountTimeoutSec`，默认 `10` 秒），超时后干净终止挂起子进程。
  - 基于显式白名单构造子进程环境变量，剥离宿主注入变量（包括 `GEMINI_HOME`、`ANTIGRAVITY_APP_DATA_DIR`、`ANTIGRAVITY_AGENTAPI_EXE`、`ANTIGRAVITY_SOURCE_METADATA`、`SSH_CONNECTION`、`SSH_CLIENT`、`SSH_TTY`、`BROWSER`）。
  - 通过 `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` 与按账号隔离的 `HOME=<profileDir>` 实现多账号 `agy` 调用隔离。
  - 当 `HTTP_PROXY`/`HTTPS_PROXY` 未显式设置时，通过 Python 标准库 `urllib.request.getproxies()` 自动继承操作系统代理配置（同时设置 `NO_PROXY=127.0.0.1,localhost`），不得硬编码任何代理主机或端口。
  - 严格基于白名单字段构造 MCP 返回体；严禁向 MCP 客户端透传原始 CLI `stderr` 或原始 CLI 响应载荷；保留针对 Token 与邮箱模式的二次正则脱敏防线。
- **缓存与故障隔离**：
  - 保留 60 秒内存 TTL 缓存（`cacheTtlSec`）、10 秒最小刷新冷却期（`minRefreshIntervalSec`）、并发单飞（single-flight）请求去重以及按账号粒度的故障隔离，确保单个异常账号不会拖垮健康账号的查询结果。

---

## 5. 上线与发版前检查清单

在将仓库切换为公开、打版本标签或发布软件包之前，逐项核验：

1. **仓库整洁与 CI 全绿**：工作区无未提交残留，目标改动已合入 `main`，且 Linux、macOS、Windows 三平台 CI 全部通过。
2. **历史与内容安全审计**：对工作区文件与完整 Git 提交历史完成扫描，确认无凭证密钥、本机路径、私有中转/代理名称或个人提交邮箱（任何 Git 历史改写都必须在仓库由私有转为公开**之前**完成）。
3. **版本信息对齐**：`pyproject.toml`、`uv run t3-quota-mcp --version` 与 `README` / 发行说明中的版本号完全一致。
4. **测试与隐私卫兵通过**：`uv run --extra dev pytest -v`（含 `tests/test_privacy_guard.py`）全部通过。
5. **仓库治理与安全防护**：已配置 GitHub 仓库简介、Topics、MIT 许可证与 Release 说明，并启用 Secret scanning、Push protection 与 Dependabot alerts。
