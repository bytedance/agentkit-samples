# Contributing to AgentKit SkillHub

Thanks for your interest in improving AgentKit SkillHub! Contributions of all sizes are
welcome — bug reports, documentation fixes, UI improvements, and code.

## Development Setup

Requirements: Node.js 22 or newer and npm.

```bash
npm ci
npm test
npm run typecheck
npm run lint
npm run format
npm run build
```

`npm start` starts the BFF in the safe default mode (`mock`, listening on
`127.0.0.1:4173`). For frontend development, run the BFF and Vite in separate
terminals:

```bash
npm start
npm run dev
```

Vite serves <http://127.0.0.1:5173/> and proxies `/api` to port 4173.

## Guidelines

- Keep the default configuration safe: Mock mode on loopback unless real cloud
  access is explicitly configured.
- Never commit secrets, tokens, signed URLs, real account IDs, or customer data.
  Use the built-in synthetic data in `tests/` fixtures.
- Prefer Node.js built-ins over new dependencies. New public npm dependencies
  require a clear reason and must resolve from the public registry.
- Keep the local `Select` implementation dependency-free and accessible
  (keyboard navigation, ARIA roles, disabled states).
- Write tests with `node:test` for behavior changes, especially ZIP parsing,
  path validation, credential handling, and mode enforcement.
- Run `npm test`, `npm run typecheck`, `npm run lint`, `npm run format`, and
  `npm run build` before opening a PR. Use `npm run format:write` to apply
  formatting.

## Pull Requests

1. Fork the repository and create a topic branch from `main` (or `dev` if the
   maintainers designate it as the integration branch).
2. Make focused commits with clear messages, e.g.
   `fix: reject path traversal in ZIP entries`.
3. Ensure the CI workflow passes.
4. Open a pull request describing the problem, the approach, and how you
   verified the change. Link related issues when possible.
5. Sign the [ByteDance Contributor License Agreement](CLA.md) through the CLA
   Assistant check on your pull request. Signing once covers your present and
   future contributions to this project.

## Reporting Security Issues

Please follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

## Code of Conduct

By participating, you agree to follow our [Code of Conduct](CODE_OF_CONDUCT.md).
