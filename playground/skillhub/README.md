# AgentKit SkillHub

English | [简体中文](README.zh_CN.md)

An open-source AgentKit SkillHub sample consisting of a **web frontend, a lightweight BFF, a companion CLI, and a built-in Agent Skill**. The UI uses a monochrome, minimal black-and-white style: white canvas, hairline separators, and dark primary buttons. All frontend components are implemented inside this repository — no private npm registry or internal component library is required.

![AgentKit SkillHub UI screenshot](docs/screenshot.png)

## Features

- **Skill Square**: Connects to the public FindSkill API (`https://skills.volces.com` by default), with paged search, `SKILL.md` preview, package download, and one-click import into the private library. Falls back to built-in demo data when the API is unreachable.
- **Private Skills**: Grid/list views, search, status filter, and sorting. Create skills from a description, a ZIP upload, or a TOS URL. Edit a skill to create a new version. Deleting a private skill removes all versions and space bindings.
- **Skill Details**: Version switching and description/source views. Private skills show quality-check and security-scan reports; Skill Square entries only show description and usage instructions.
- **Skill Spaces**: Create and delete spaces, publish skills (select → review changes → view receipts), and remove individual bindings. Deleting a space or removing a binding keeps the skill in its library.
- **Favorites**: Filter by square/private source. Mock mode uses per-tab `sessionStorage`. Cloud modes use `localStorage`.
- **Safe Validation & Atomic Install**: The CLI ships with built-in ZIP parsing and strict validation for path traversal, symlinks, UTF-8, and frontmatter, then installs atomically.

## Architecture

![Architecture](docs/architecture.svg)

```text
Browser (React + Vite) ──┐
                         ├──▶ BFF (Node.js http) ──┬──▶ Mock Store (default, in-memory)
CLI + Agent Skill ───────┘                        ├──▶ FindSkill (public API, optional)
                                                   └──▶ AgentKit OpenAPI (explicit opt-in)
```

- The BFF runs in **Mock mode** by default, listens on `127.0.0.1` only, and requires no cloud credentials.
- Mock private skills and spaces are isolated by browser session. Regular tabs share data. Open a private window to try a second session. API clients must retain and resend the `skillhub_mock` cookie. The CLI sees only the built-in private examples.
- Each process keeps up to 128 sessions in memory, evicting the least recently used session first. Data resets after 30 minutes of inactivity or a process restart. Enable sticky sessions when running multiple instances.
- Real cloud reads/writes must be enabled explicitly via `SKILLHUB_MODE`, credentials, and an explicit listen address. Before production deployment, plug enterprise SSO / OIDC / gateway authentication into `server/auth.mjs`.

## Quick Start

[Try the live demo on veFaaS (Mock mode)](https://sropm4nvmds1gv937lv08.apigateway-cn-beijing.volceapi.com/). Visitors share demo data, so use sample content only.

To run locally, use Node.js ≥ 22 and npm. All dependencies resolve from the public npm registry.

```bash
npm install
npm run build
npm start
```

Open <http://127.0.0.1:4173/>. The default Mock mode reads the public FindSkill API for the Skill Square (with built-in fallback data), while private skills and spaces come from in-memory demo data. All writes stay in process memory.

Development mode (Vite 5173 with `/api` proxied to the BFF on 4173):

```bash
npm start
npm run dev
```

## Runtime Modes

| `SKILLHUB_MODE` | Default | Description |
| --- | --- | --- |
| `mock` | ✅ | Pure Mock demo: no cloud credentials; Skill Square calls the public FindSkill API and falls back to built-in data; private data and spaces are in-memory |
| `readonly` | | Read-only cloud access; non-whitelisted write APIs return `403 READONLY_MODE_BLOCKED` |
| `preview` | | Explicitly enables cloud reads and writes (commonly used for preview deployments) |
| `admin` | | Same cloud read/write capability as `preview`, with an `admin` role label |

> **Security note**: This sample has no real authentication. `x-skillhub-user` is an unverified display name and must not be used for authorization; the effective role is derived only from the server-side `SKILLHUB_MODE`. Do not expose `preview` / `admin` to public or untrusted networks without an authenticating gateway.

## Cloud Credentials

Only public AK/SK and STS AssumeRole are supported. No internal CLI tooling is required.

| `SKILLHUB_CREDENTIAL_MODE` | Trigger | Description |
| --- | --- | --- |
| `static` | Default (non-Mock modes) | Uses an access key pair and an optional session token. See [.env.example](.env.example). |
| `assume-role` | `SKILLHUB_ROLE_TRN` is set or explicitly selected | Uses AK/SK to call STS `AssumeRole` and refreshes temporary credentials automatically |

Example (replace with real values; never commit secrets):

```bash
SKILLHUB_MODE=readonly \
SKILLHUB_ACCESS_KEY=<ak> \
SKILLHUB_SECRET_KEY=<sk> \
SKILLHUB_REGION=cn-beijing \
npm start
```

See [.env.example](.env.example) for all variables:

| Variable | Default | Description |
| --- | --- | --- |
| `SKILLHUB_MODE` | `mock` | `mock` / `readonly` / `preview` / `admin` |
| `HOST` | `127.0.0.1` | Listen address; set explicitly for containers or serverless platforms |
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

1. Build: `npm ci && npm run build`.
2. Run: `npm start`.
3. The default Mock mode listens on `127.0.0.1` only, suitable for local evaluation. For external service:
   - terminate TLS at Nginx / Envoy and integrate enterprise SSO / OIDC authentication at the gateway;
   - for real cloud access, set `SKILLHUB_MODE` and credentials explicitly, and set `HOST` as required by the platform (e.g. `HOST=0.0.0.0` in a container);
   - keep `SKILLHUB_MODE=mock` for public demos to avoid accidental cloud writes;
   - `SKILLHUB_DIST` can point to the build output directory, which the BFF serves directly.
4. This project does not include a real authentication implementation. Add authentication in `server/auth.mjs` or in front of the service before exposing it.

## CLI

```bash
node bin/skillhub.mjs --help
# or after npm link
skillhub --help
```

| Command | Purpose |
| --- | --- |
| `skillhub search [query] [--source all\|square\|private] [--space <id>] [--limit N] [--json]` | Search Skill Square / private library / a specific space |
| `skillhub show <skillId> [--version <v>] [--source square\|private] [--json]` | Show versions, quality/security status, and `SKILL.md` |
| `skillhub install <skillId> [--version <v>] [--source square\|private] [--host claude-code] [--dir <path>] [--as <name>] [--force] [--json]` | Download, validate, and atomically install; `--source square` uses the FindSkill proxy |
| `skillhub validate <zip\|dir> [--json]` | Strict local validation of a skill package |
| `skillhub hosts` | Print installation directories for supported hosts |
| `skillhub config set-url <url>` | Write `~/.config/skillhub/config.json` |

The CLI reads `SKILLHUB_URL` or `~/.config/skillhub/config.json`, defaulting to `http://127.0.0.1:4173`. Supported hosts: Claude Code, Trae, Codex, Cursor, OpenCode.

### Install Validation

- Built-in ZIP parser (`lib/zip.mjs`, `node:zlib` only): validates EOCD / central directory / local headers and CRC32, supports store/deflate only, rejects encryption and ZIP64, and limits archives to 2,000 entries, 20 MB per entry, and 50 MB total.
- Path safety: rejects absolute paths, `..` / `.` segments, backslashes, NUL, duplicate entries, and Unix symlinks.
- Content validation (`lib/skill.mjs`): requires `SKILL.md` at the root or in a single top-level directory, decodes UTF-8 fatally, requires valid `name` and non-empty `description` in frontmatter, requires at least 20 characters of body text, and rejects NUL/invalid UTF-8 in text files.
- Atomic install: writes to a temporary sibling directory and renames it into place; overwriting preserves the old directory until the new one is ready and cleans up on failure.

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

Write APIs are blocked server-side in `readonly` mode; `preview` / `admin` enable reads and writes — add authentication before exposing them.

## Testing

```bash
npm test
npm run typecheck
npm run lint
npm run format
npm run build
```

Tests cover ZIP parsing and path safety, UTF-8 / frontmatter validation, atomic install, CLI subcommands, configuration defaults and mode validation, the Mock data read/write loop, security-report sanitization, and version confirmation logic.

## Project Layout

```text
server/            BFF (Node built-in http), OpenAPI client, credentials, auth and config
src/               React + TypeScript + Vite frontend (including local Select component)
lib/               Shared CLI libraries: zip.mjs / skill.mjs
bin/skillhub.mjs   Companion CLI
skills/skillhub/   Built-in Agent Skill
tests/             node:test suites
docs/              Architecture diagram and screenshot
.github/workflows/ CI
```

## Open Source Governance

- License: [MIT](LICENSE)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)
- Code of Conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- Security Policy: [SECURITY.md](SECURITY.md)
- Contributor License Agreement: [CLA.md](CLA.md) (signed through the ByteDance CLA Assistant check)
- External CI: GitHub Actions runs install, unit tests, typecheck, lint, format check, and build.
