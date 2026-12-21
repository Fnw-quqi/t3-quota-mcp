# Third-Party Notices

`t3-quota-mcp` integrates with external command-line tools installed separately by the user and depends on open-source Python packages. This repository does **not** bundle or redistribute external CLI binaries, account credentials, or raw upstream account payloads.

## External CLIs (Not Redistributed)

- **[CodexBar](https://github.com/steipete/CodexBar)** — MIT License. Optional external CLI installed separately by the user to query OpenAI Codex subscription usage; invoked as a read-only subprocess and not redistributed here.
- **[Google Antigravity CLI (`agy`)](https://antigravity.google/docs/cli/reference/)** — Subject to Google's applicable terms and license. Optional external CLI (`>= 1.5.22`) installed separately by the user to query Google Antigravity subscription usage; invoked as a read-only subprocess and not redistributed here.

## Python Dependencies

- **[Model Context Protocol Python SDK (`mcp`)](https://github.com/modelcontextprotocol/python-sdk)** — MIT License. Runtime dependency providing the FastMCP stdio server implementation.
- **[pytest](https://github.com/pytest-dev/pytest)** — MIT License. Development and testing dependency (`dev` extra).
