# AgentKit SkillHub

English | [简体中文](README.zh_CN.md)

Use the AgentKit SkillHub sample as a template to quickly build your team’s own SkillHub with the core APIs of AgentKit Skill Center. The project includes a frontend, a backend, and a CLI.

## Quick Start

[Open the live demo (Mock mode)](https://sropm4nvmds1gv937lv08.apigateway-cn-beijing.volceapi.com/)

![Search bar and skill cards in Skill Square](docs/screenshot.png)

### Run locally

Install Node.js 22 or later and npm. Run these commands from the directory containing this README.

```bash
npm ci
npm run build
npm start
```

Open <http://127.0.0.1:4173/> to try Mock mode. For frontend development, keep the server running, run `npm run dev` in another terminal, and open <http://127.0.0.1:5173/>.

## Features

- **Skill Square** lets you search by keyword, preview `SKILL.md`, download packages, and import skills into your private library.
- In **Private Skills**, you can write a skill, upload a ZIP file, or import a skill from a TOS URL. Each edit creates a new version. You can review the source, quality checks, and security scans for each version.
- **Skill Spaces** let you group skills by project and publish different versions to different spaces. Removing a skill from a space or deleting a space keeps the original skill in your library. Deleting a private skill removes all its versions from the library and all spaces.
- Save frequently used skills to **Favorites**. Filter them by source to see skills from Skill Square or your private library.
- **The CLI** lets you search, validate, and install skills for Claude Code, Trae, Codex, Cursor, and OpenCode.

## Architecture

```mermaid
flowchart LR
    Web["Web UI"] --> API["Node.js server (BFF)"]
    CLI["CLI / Agent Skill"] --> API
    API -->|Skill Square| FindSkill["FindSkill"]
    API -->|Mock mode| Mock["In-memory session data"]
    API -->|Cloud modes| Cloud["AgentKit OpenAPI"]
```

## Runtime Modes

| `SKILLHUB_MODE` | Private skills and spaces |
| --- | --- |
| `mock` (default) | Read and write sample data in memory without cloud credentials |
| `readonly` | Read cloud data. Write requests return `403 READONLY_MODE_BLOCKED` |
| `preview` | Read and write live cloud data, including publishing and deleting skills |
| `admin` | Same access as `preview`, with the `admin` role label |

> **Securing cloud access**
>
> The server applies `SKILLHUB_MODE` to all users. The sample treats `x-skillhub-user` as an unverified display name. Before sharing a cloud deployment, add authentication and authorization at the gateway or in [server/auth.mjs](server/auth.mjs).

### Mock sessions

Regular tabs in the same browser share private skills and spaces. Open a private window to try a separate session. Favorites are local to each tab in Mock mode and saved in the browser in cloud modes.

API clients must store and resend the `skillhub_mock` cookie. The CLI uses a separate session and sees only the built-in private examples.

## Cloud Credentials

Configure access keys on the server or use STS to obtain temporary credentials.

| `SKILLHUB_CREDENTIAL_MODE` | Trigger | Description |
| --- | --- | --- |
| `static` | Default (non-Mock modes) | Uses `SKILLHUB_ACCESS_KEY` and `SKILLHUB_SECRET_KEY`, with an optional `SKILLHUB_SESSION_TOKEN` |
| `assume-role` | `SKILLHUB_ROLE_TRN` is set or explicitly selected | Uses AK/SK to call STS `AssumeRole` and refreshes temporary credentials automatically |

Set `SKILLHUB_ACCESS_KEY` and `SKILLHUB_SECRET_KEY` in the server environment, then start in read-only mode. Keep credentials out of version control.

```bash
SKILLHUB_MODE=readonly npm start
```

See [.env.example](.env.example) for additional settings.

| Variable | Default | Description |
| --- | --- | --- |
| `SKILLHUB_MODE` | `mock` | `mock` / `readonly` / `preview` / `admin` |
| `HOST` | `127.0.0.1` | Listen address |
| `PORT` | `4173` | Listen port |
| `SKILLHUB_REGION` | `cn-beijing` | Cloud region |
| `SKILLHUB_SERVICE` | `agentkit` | Cloud service name |
| `SKILLHUB_ENDPOINT` | `https://agentkit.cn-beijing.volcengineapi.com` | OpenAPI endpoint |
| `SKILLHUB_API_VERSION` | `2025-10-30` | OpenAPI version |
| `SKILLHUB_FINDSKILL_BASE_URL` | `https://skills.volces.com` | Public FindSkill API base URL |
| `SKILLHUB_DIST` | `dist` | Built frontend asset directory |
| `SKILLHUB_ROLE_TRN` | — | Role TRN for AssumeRole |
| `SKILLHUB_ROLE_SESSION_NAME` | `agentkit-skillhub-sample` | AssumeRole session name |

Cloud credentials stay in BFF process memory only and are never written to the repository, frontend, or logs. Account/role information returned by `/api/meta` is masked.

## Deployment

Run `npm ci` and `npm run build` to build the frontend, then run `npm start`. The server listens on `127.0.0.1:4173` and serves `dist/` by default. For containers or serverless functions, set `HOST` and `PORT` as required by your platform.

- For public demos, use `SKILLHUB_MODE=mock`. Each process keeps up to 128 sessions and evicts the least recently used session at capacity. Enable sticky sessions when running multiple instances.
- For cloud deployments, enable HTTPS and enforce authentication and authorization at the gateway or on the server.

## CLI

With the local server running, search for private skills in another terminal. You can also use the [bundled Agent Skill](skills/skillhub/SKILL.md) to let an agent run the CLI.

```bash
node bin/skillhub.mjs search --source private --limit 5
```

Run `npm link` to use the `skillhub` command directly as shown below.

| Command | Purpose |
| --- | --- |
| `skillhub search [query] [--source all\|square\|private] [--space <id>] [--limit N] [--json]` | Search Skill Square / private library / a specific space |
| `skillhub show <skillId> [--version <v>] [--source square\|private] [--json]` | Show versions, quality/security status, and `SKILL.md` |
| `skillhub install <skillId> [--version <v>] [--source square\|private] [--host claude-code] [--dir <path>] [--as <name>] [--force] [--json]` | Download, validate, and install a skill |
| `skillhub validate <zip\|dir> [--json]` | Strict local validation of a skill package |
| `skillhub hosts` | Print installation directories for supported hosts |
| `skillhub config set-url <url>` | Write `~/.config/skillhub/config.json` |

The CLI reads `SKILLHUB_URL` or `~/.config/skillhub/config.json`, defaulting to `http://127.0.0.1:4173`.

### Install Validation

- ZIP archives can use the store or deflate method and contain up to 2,000 entries, with a 20 MB limit per file and a 50 MB total uncompressed limit. The CLI verifies CRC32 and rejects encrypted archives, ZIP64, unsafe paths, duplicate entries, and symlinks.
- Place `SKILL.md` at the archive root or in a single top-level directory. Use UTF-8, include a valid `name` and a nonempty `description` in the frontmatter, and write at least 20 characters in the body.
- The CLI writes files to a temporary directory before replacing the destination.

## BFF API

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Health check and current mode |
| `GET` | `/api/meta` | Mode, role, credential mode, and stats |
| `GET` | `/api/square` | Skill Square listing (paged/search) |
| `GET` | `/api/square/:id` | Skill Square detail |
| `GET` | `/api/square/:id/package` | Skill Square package download |
| `GET` | `/api/skills` | Private skill listing |
| `GET` | `/api/skills/:id` | Private skill detail (versions, quality, security report) |
| `GET` | `/api/spaces` | Skill space listing |
| `GET` | `/api/spaces/:id` | Skill space detail |
| `POST` | `/api/spaces` | Create a space with `name` and optional `description` and `projectName` |
| `DELETE` | `/api/spaces/:id` | Delete a space and its bindings |
| `DELETE` | `/api/spaces/:spaceId/skills/:skillId?expected_version=v1` | Check the bound version and remove a skill from a space |
| `DELETE` | `/api/skills/:id` | Delete all versions and space bindings of a private skill |
| `POST` | `/api/skills` | Create a skill or import a package |
| `POST` | `/api/skills/:id/versions` | Edit and create a new version |
| `POST` | `/api/publish` | Publish a skill to spaces |
| `POST` | `/api/skills/:id/security/retry` | Retry a security scan |
| `GET` | `/api/download/:id/:version` | Get a download URL |

## Testing

```bash
npm test
npm run typecheck
npm run lint
npm run format
npm run build
```

Tests cover ZIP parsing and path safety, UTF-8 / frontmatter validation, atomic install, CLI subcommands, configuration defaults and mode validation, Mock session isolation and data access, security-report sanitization, and version confirmation logic.

## Project Layout

```text
server/            BFF (Node built-in http), OpenAPI client, credentials, auth and config
src/               React + TypeScript + Vite frontend
lib/               Skill package and version utilities
bin/skillhub.mjs   Companion CLI
skills/skillhub/   Built-in Agent Skill
tests/             node:test suites
docs/              Architecture diagram and screenshot
.github/workflows/ CI
```

## Contributing

[Contributing guide](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Security policy](SECURITY.md) · [Contributor license agreement](CLA.md) · [MIT license](LICENSE)
