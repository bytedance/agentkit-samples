/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { makeZip, validEntries, VALID_SKILL_MD } from './helpers.mjs';

const BIN = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'bin', 'skillhub.mjs');

function runCli(args) {
  return new Promise((resolve) => {
    execFile(process.execPath, [BIN, ...args], { timeout: 15000 }, (error, stdout, stderr) => {
      resolve({ code: error?.code ?? 0, stdout, stderr });
    });
  });
}

async function startFakeServer({
  blocked = false,
  qualityError = false,
  squareVersion = 'latest',
  squareHistory = [],
  squareSearchTotal = 0,
  squareSearchBanned = 0,
  squareOmitTotal = false,
  latestVersionInvalid = false,
} = {}) {
  const zipBuf = makeZip(validEntries('demo-skill/'));
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (/^\/api\/download\/skill-1\/v[0-9]+$/.test(url.pathname)) {
      if (blocked) {
        res.writeHead(403, { 'content-type': 'application/json' });
        res.end(
          JSON.stringify({
            error: { code: 'READONLY_MODE_BLOCKED', message: '当前运行在只读模式，写入接口已被服务端阻断。' },
          }),
        );
        return;
      }
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ SignedUrl: `http://127.0.0.1:${server.address().port}/demo.zip` }));
      return;
    }
    if (url.pathname === '/api/skills/skill-1') {
      const requestedVersion = url.searchParams.get('version') || 'v1';
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(
        JSON.stringify({
          id: 'skill-1',
          name: 'demo-skill',
          version: { version: requestedVersion, skillMd: VALID_SKILL_MD },
          latestVersion: latestVersionInvalid ? '' : 'v1',
          latestVersionInvalid,
          quality: qualityError
            ? { ruleResults: [], error: { code: 'CHECK_EMPTY', message: '未返回规则' } }
            : { ruleResults: [{ name: 'r1', priority: 'P1', passed: true }], error: null },
          security: { status: 'succeeded', neverScanned: false },
        }),
      );
      return;
    }
    if (url.pathname === '/api/skills') {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ items: [], total: 0, allTotal: 0 }));
      return;
    }
    if (url.pathname === '/api/square') {
      res.writeHead(200, { 'content-type': 'application/json' });
      if (squareSearchTotal > 0) {
        const page = Math.max(Number(url.searchParams.get('page') || 1), 1);
        const pageSize = Math.min(Math.max(Number(url.searchParams.get('pageSize') || 24), 1), 48);
        const all = Array.from({ length: squareSearchTotal }, (_, i) => ({
          id: `sq-${i + 1}`,
          name: `skill-${i + 1}`,
          description: 'demo',
          latestVersion: 'v1',
          latestStatus: 'running',
          banned: i < squareSearchBanned,
        }));
        const start = (page - 1) * pageSize;
        const rawPage = all.slice(start, start + pageSize);
        const items = rawPage.filter((x) => !x.banned).map(({ banned: _banned, ...rest }) => rest);
        const hasMore = page * pageSize < all.length;
        const total = squareOmitTotal ? (page - 1) * pageSize + rawPage.length : all.length;
        const payload = {
          items,
          total,
          allTotal: all.length,
          page,
          pageSize,
          hasMore,
          rawCount: rawPage.length,
          totalKnown: !squareOmitTotal,
        };
        if (squareOmitTotal) delete payload.allTotal;
        res.end(JSON.stringify(payload));
        return;
      }
      res.end(
        JSON.stringify({
          items: [
            { id: 'skill-1', name: 'demo-skill', description: 'demo', latestVersion: 'v1', latestStatus: 'running' },
          ],
          total: 1,
          allTotal: 1,
        }),
      );
      return;
    }
    if (url.pathname === '/api/square/skill-1') {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(
        JSON.stringify({
          id: 'skill-1',
          name: 'demo-skill',
          latestVersion: squareVersion,
          detailSource: 'square',
          version: { version: squareVersion },
          versionsInfo: [squareVersion, ...squareHistory].map((version) => ({ version })),
        }),
      );
      return;
    }
    if (url.pathname === '/api/square/skill-1/package') {
      res.writeHead(200, { 'content-type': 'application/zip' });
      res.end(zipBuf);
      return;
    }
    if (url.pathname === '/demo.zip') {
      res.writeHead(200, { 'content-type': 'application/zip' });
      res.end(zipBuf);
      return;
    }
    res.writeHead(404);
    res.end('{}');
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  return { server, url: `http://127.0.0.1:${server.address().port}` };
}

test('CLI search returns table and JSON', async () => {
  const { server, url } = await startFakeServer();
  const r = await runCli(['search', 'demo', '--url', url, '--json']);
  server.close();
  assert.equal(r.code, 0, r.stderr);
  const data = JSON.parse(r.stdout);
  assert.equal(data.items[0].id, 'skill-1');
  assert.ok(data.items[0].origin === 'square');
});

test('CLI install downloads, validates and atomically installs zip', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-'));
  const r = await runCli(['install', 'skill-1', '--url', url, '--host', 'claude-code', '--dir', dir, '--json']);
  server.close();
  assert.equal(r.code, 0, r.stderr);
  const data = JSON.parse(r.stdout);
  assert.equal(data.ok, true);
  assert.equal(data.name, 'demo-skill');
  assert.ok(fs.existsSync(path.join(dir, 'demo-skill', 'SKILL.md')));
  assert.ok(fs.existsSync(path.join(dir, 'demo-skill', 'scripts', 'run.md')));
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI install reports readonly-mode block clearly', async () => {
  const { server, url } = await startFakeServer({ blocked: true });
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-'));
  const r = await runCli(['install', 'skill-1', '--url', url, '--dir', dir]);
  server.close();
  assert.equal(r.code, 1);
  assert.match(r.stderr, /只读模式/);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI validate handles zip and rejects traversal', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-validate-'));
  const good = path.join(dir, 'good.zip');
  fs.writeFileSync(good, makeZip(validEntries()));
  const ok = await runCli(['validate', good, '--json']);
  assert.equal(ok.code, 0, ok.stderr);
  assert.equal(JSON.parse(ok.stdout).skill.name, 'demo-skill');
  const bad = path.join(dir, 'bad.zip');
  fs.writeFileSync(bad, makeZip([...validEntries(), { name: '../evil.txt', data: 'x' }]));
  const fail = await runCli(['validate', bad]);
  assert.equal(fail.code, 1);
  assert.match(fail.stderr, /路径穿越|非法/);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI install --source square pulls the FindSkill package route', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-square-'));
  const r = await runCli(['install', 'skill-1', '--source', 'square', '--url', url, '--dir', dir, '--json']);
  server.close();
  assert.equal(r.code, 0, r.stderr);
  const data = JSON.parse(r.stdout);
  assert.equal(data.ok, true);
  assert.equal(data.version, 'latest');
  assert.ok(fs.existsSync(path.join(dir, 'demo-skill', 'SKILL.md')));
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI install rejects unknown square version and malformed/missing version flags', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-ver-'));
  const bad = await runCli(['install', 'skill-1', '--source', 'square', '--version', 'v9', '--url', url, '--dir', dir]);
  assert.equal(bad.code, 1);
  assert.match(bad.stderr, /版本不存在/);
  const malformed = await runCli([
    'install',
    'skill-1',
    '--source',
    'square',
    '--version',
    'v 1',
    '--url',
    url,
    '--dir',
    dir,
  ]);
  assert.equal(malformed.code, 1);
  assert.match(malformed.stderr, /版本号非法/);
  const missing = await runCli(['install', 'skill-1', '--source', 'square', '--version', '--url', url, '--dir', dir]);
  assert.equal(missing.code, 1);
  assert.match(missing.stderr, /缺少值/);
  server.close();
  assert.equal(fs.existsSync(path.join(dir, 'demo-skill')), false);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI show reports quality-check failure and exits non-zero', async () => {
  const { server, url } = await startFakeServer({ qualityError: true });
  const r = await runCli(['show', 'skill-1', '--url', url]);
  const j = await runCli(['show', 'skill-1', '--url', url, '--json']);
  server.close();
  assert.equal(r.code, 1);
  assert.match(r.stdout, /质量检查: 失败/);
  assert.equal(j.code, 1);
  assert.equal(JSON.parse(j.stdout).quality.error.code, 'CHECK_EMPTY');
});

test('CLI square show/install reject historical versions instead of silently serving latest', async () => {
  const { server, url } = await startFakeServer({ squareVersion: 'v2', squareHistory: ['v1'] });
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-square-ver-'));
  const showOld = await runCli(['show', 'skill-1', '--source', 'square', '--version', 'v1', '--url', url]);
  const installOld = await runCli([
    'install',
    'skill-1',
    '--source',
    'square',
    '--version',
    'v1',
    '--url',
    url,
    '--dir',
    dir,
  ]);
  assert.equal(fs.existsSync(path.join(dir, 'demo-skill')), false);
  const installCurrent = await runCli([
    'install',
    'skill-1',
    '--source',
    'square',
    '--version',
    'v2',
    '--url',
    url,
    '--dir',
    dir,
    '--json',
  ]);
  server.close();
  assert.equal(showOld.code, 1);
  assert.match(showOld.stderr, /版本不存在/);
  assert.equal(installOld.code, 1);
  assert.match(installOld.stderr, /版本不存在/);
  assert.equal(installCurrent.code, 0, installCurrent.stderr);
  assert.equal(JSON.parse(installCurrent.stdout).version, 'v2');
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI search rejects invalid source and honors limit beyond one page', async () => {
  const { server, url } = await startFakeServer({ squareSearchTotal: 100 });
  const bad = await runCli(['search', 'demo', '--source', 'other', '--url', url]);
  const many = await runCli(['search', 'demo', '--source', 'square', '--limit', '60', '--url', url, '--json']);
  server.close();
  assert.equal(bad.code, 1);
  assert.match(bad.stderr, /不支持的 source/);
  assert.equal(many.code, 0, many.stderr);
  const data = JSON.parse(many.stdout);
  assert.equal(data.items.length, 60);
  assert.equal(data.items[0].id, 'sq-1');
  assert.equal(data.items[59].id, 'sq-60');
});

test('CLI square search fills limit across pages when banned items reduce visible page size', async () => {
  const { server, url } = await startFakeServer({ squareSearchTotal: 50, squareSearchBanned: 1 });
  const r = await runCli(['search', 'filtered', '--source', 'square', '--limit', '40', '--url', url, '--json']);
  server.close();
  assert.equal(r.code, 0, r.stderr);
  const data = JSON.parse(r.stdout);
  assert.equal(data.items.length, 40);
  assert.equal(data.items[0].id, 'sq-2');
  assert.equal(data.items[39].id, 'sq-41');
});

test('CLI square search still returns full results when upstream omits total', async () => {
  const { server, url } = await startFakeServer({ squareSearchTotal: 25, squareOmitTotal: true });
  const r = await runCli(['search', 'partial', '--source', 'square', '--limit', '40', '--url', url, '--json']);
  server.close();
  assert.equal(r.code, 0, r.stderr);
  const data = JSON.parse(r.stdout);
  assert.equal(data.items.length, 25);
  assert.equal(data.items[24].id, 'sq-25');
});

test('CLI install honors --force=false and does not clobber local notes', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-force-'));
  const first = await runCli(['install', 'skill-1', '--version', 'v1', '--url', url, '--dir', dir, '--json']);
  assert.equal(first.code, 0, first.stderr);
  const notes = path.join(dir, 'demo-skill', 'NOTES.md');
  fs.writeFileSync(notes, 'local notes');
  const noForce = await runCli(['install', 'skill-1', '--version', 'v2', '--force=false', '--url', url, '--dir', dir]);
  assert.equal(noForce.code, 1);
  assert.match(noForce.stderr, /已存在/);
  assert.equal(fs.readFileSync(notes, 'utf8'), 'local notes');
  const forced = await runCli([
    'install',
    'skill-1',
    '--version',
    'v2',
    '--force',
    '--url',
    url,
    '--dir',
    dir,
    '--json',
  ]);
  assert.equal(forced.code, 0, forced.stderr);
  assert.equal(fs.existsSync(notes), false);
  server.close();
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI show/install reject --space and invalid --source instead of silently ignoring them', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-space-'));
  const showSpace = await runCli(['show', 'skill-1', '--space', 'sp-1', '--url', url]);
  const installSpace = await runCli(['install', 'skill-1', '--space', 'sp-1', '--url', url, '--dir', dir]);
  const showSource = await runCli(['show', 'skill-1', '--source', 'other', '--url', url]);
  const installSource = await runCli(['install', 'skill-1', '--source', 'all', '--url', url, '--dir', dir]);
  server.close();
  assert.equal(showSpace.code, 1);
  assert.match(showSpace.stderr, /不支持 --space/);
  assert.equal(installSpace.code, 1);
  assert.match(installSpace.stderr, /不支持 --space/);
  assert.equal(showSource.code, 1);
  assert.match(showSource.stderr, /不支持的 source/);
  assert.equal(installSource.code, 1);
  assert.match(installSource.stderr, /不支持的 source/);
  assert.equal(fs.existsSync(path.join(dir, 'demo-skill')), false);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('CLI install rejects space-separated invalid --force values and extra positional args without overwriting', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-force-space-'));
  try {
    const first = await runCli(['install', 'skill-1', '--version', 'v2', '--url', url, '--dir', dir]);
    assert.equal(first.code, 0, first.stderr);
    const target = path.join(dir, 'demo-skill');
    fs.writeFileSync(path.join(target, 'NOTES.md'), 'keep my notes\n');
    for (const value of ['no', 'flase']) {
      const r = await runCli(['install', 'skill-1', '--version', 'v2', '--force', value, '--url', url, '--dir', dir]);
      assert.equal(r.code, 1, `--force ${value} should be rejected`);
      assert.match(r.stderr, /多余的参数/);
      assert.equal(fs.readFileSync(path.join(target, 'NOTES.md'), 'utf8'), 'keep my notes\n');
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
    await new Promise((resolve) => server.close(resolve));
  }
});

test('CLI square search keeps paging when total is unknown and equals the full page size', async () => {
  const { server, url } = await startFakeServer({ squareSearchTotal: 50, squareOmitTotal: true });
  try {
    const r = await runCli(['search', 'partial', '--source', 'square', '--limit', '60', '--url', url, '--json']);
    assert.equal(r.code, 0, r.stderr);
    const out = JSON.parse(r.stdout);
    assert.equal(out.items.length, 50);
    assert.equal(out.items[49].id, 'sq-50');
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test('CLI rejects non-integer --limit and emits JSON for parse errors when --json is present', async () => {
  const { server, url } = await startFakeServer();
  const badLimit = await runCli(['search', 'demo', '--limit', '1.5', '--url', url]);
  const missingValue = await runCli(['show', 'skill-1', '--version', '--json', '--url', url]);
  server.close();
  assert.equal(badLimit.code, 1);
  assert.match(badLimit.stderr, /正整数/);
  assert.equal(missingValue.code, 1);
  const payload = JSON.parse(missingValue.stdout);
  assert.equal(payload.ok, false);
  assert.match(payload.error, /缺少值/);
});

test('CLI rejects lowercase v locally and refuses default install when latest version is invalid', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-invalid-'));
  const badVersion = await runCli(['install', 'skill-1', '--version', 'v', '--url', url, '--dir', dir]);
  server.close();
  assert.equal(badVersion.code, 1);
  assert.match(badVersion.stderr, /版本号非法/);
  fs.rmSync(dir, { recursive: true, force: true });

  const invalid = await startFakeServer({ latestVersionInvalid: true });
  const dir2 = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-invalid-'));
  const show = await runCli(['show', 'skill-1', '--url', invalid.url]);
  const install = await runCli(['install', 'skill-1', '--url', invalid.url, '--dir', dir2]);
  const explicit = await runCli([
    'install',
    'skill-1',
    '--version',
    'v1',
    '--url',
    invalid.url,
    '--dir',
    dir2,
    '--json',
  ]);
  invalid.server.close();
  assert.equal(show.code, 1);
  assert.match(show.stderr, /无法确定技能最新版本/);
  assert.equal(install.code, 1);
  assert.match(install.stderr, /无法确定技能最新版本/);
  assert.equal(explicit.code, 0, explicit.stderr);
  assert.equal(JSON.parse(explicit.stdout).version, 'v1');
  fs.rmSync(dir2, { recursive: true, force: true });
});

test('CLI rejects unknown options, empty --space and invalid --host with --dir (P2)', async () => {
  const { server, url } = await startFakeServer();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-cli-args-'));
  try {
    const unknown = await runCli(['hosts', '--unknown']);
    assert.equal(unknown.code, 1);
    assert.match(unknown.stderr, /未知选项/);
    const emptySpace = await runCli(['search', 'demo', '--space', '', '--url', url]);
    assert.equal(emptySpace.code, 1);
    assert.match(emptySpace.stderr, /不能为空/);
    const badHost = await runCli(['install', 'skill-1', '--host', 'bogus', '--dir', dir, '--url', url]);
    assert.equal(badHost.code, 1);
    assert.match(badHost.stderr, /不支持的 host/);
    const jsonFalse = await runCli(['show', 'skill-1', '--json', 'false', '--url', url]);
    assert.equal(jsonFalse.code, 0, jsonFalse.stderr);
    assert.doesNotMatch(jsonFalse.stdout.trim(), /^\{/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
    await new Promise((resolve) => server.close(resolve));
  }
});
