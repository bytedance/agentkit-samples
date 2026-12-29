/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import http from 'node:http';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createMockStore } from '../server/mock.mjs';
import { createMockSessions } from '../server/mock-sessions.mjs';
import { VALID_SKILL_MD } from './helpers.mjs';

async function startServer(t, mode, endpoint = 'http://127.0.0.1:1') {
  const child = spawn(process.execPath, [fileURLToPath(new URL('../server/index.mjs', import.meta.url))], {
    env: {
      HOST: '127.0.0.1',
      PORT: '0',
      SKILLHUB_MODE: mode,
      SKILLHUB_ENDPOINT: endpoint,
      SKILLHUB_FINDSKILL_BASE_URL: 'http://127.0.0.1:1',
      SKILLHUB_ACCESS_KEY: randomUUID(),
      SKILLHUB_SECRET_KEY: randomUUID(),
    },
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  t.after(() => child.kill());
  const [message] = await Promise.race([
    once(child.stdout, 'data'),
    once(child, 'exit').then(() => {
      throw new Error('BFF failed to start');
    }),
  ]);
  const port = message.toString().match(/127\.0\.0\.1:(\d+)/)[1];
  return (path, method = 'GET', body, cookie, headers) =>
    fetch('http://127.0.0.1:' + port + '/api' + path, {
      method,
      headers: { 'content-type': 'application/json', ...(cookie ? { cookie } : {}), ...headers },
      body: body && JSON.stringify(body),
    });
}

test('mock sessions isolate skills, versions, packages, spaces and publishing', async (t) => {
  const request = await startServer(t, 'mock');
  const first = await request('/skills');
  const header = first.headers.get('set-cookie');
  assert.match(header, /HttpOnly/i);
  assert.match(header, /SameSite=Lax/i);
  const cookie = header.split(';')[0];
  const other = (await request('/skills')).headers.get('set-cookie').split(';')[0];
  assert.notEqual(cookie, other);
  const a = (path, method, body) => request(path, method, body, cookie);
  const b = (path) => request(path, 'GET', undefined, other);
  const form = { name: 'Team-1.dev', description: 'QA', projectName: 'demo' };
  const created = await a('/spaces', 'POST', form);
  assert.equal(created.status, 200);
  const { id } = await created.json();
  assert.ok(id);
  const space = '/spaces/' + id;
  assert.equal((await (await a(space)).json()).project, 'demo');
  assert.equal((await a('/spaces', 'POST', form)).status, 409);
  assert.equal((await b(space)).status, 404);
  const skill = await (
    await a('/skills', 'POST', {
      name: 'demo-skill',
      description: 'A demo skill for validating zip installs and CLI flows',
      source: 'write',
      skillMd: VALID_SKILL_MD,
    })
  ).json();
  const skillId = skill.Id ?? skill.id;
  assert.ok(skillId);
  assert.equal((await a('/skills/' + skillId)).status, 200);
  assert.equal((await b('/skills/' + skillId)).status, 404);
  assert.equal((await b('/mock/package/' + skillId + '/v1')).status, 404);
  assert.equal((await a('/mock/package/' + skillId + '/v1')).status, 200);
  const { receipts } = await (
    await a('/publish', 'POST', { pairs: [{ skillId, version: 'v1', spaceId: id, expectedVersion: null }] })
  ).json();
  assert.equal(receipts[0].status, 'success');
  const member = space + '/skills/' + skillId;
  assert.equal((await a(member + '?expected_version=v2', 'DELETE')).status, 409);
  assert.equal((await a(member + '?expected_version=v1', 'DELETE')).status, 200);
  assert.equal((await (await a(space)).json()).skillCount, 0);
  assert.equal((await a('/skills/' + skillId)).status, 200);
  assert.equal((await a('/spaces/space-growth', 'DELETE')).status, 200);
  assert.equal((await a('/spaces/space-growth')).status, 404);
  assert.equal((await b('/spaces/space-growth')).status, 200);
  const weekly = await (await a('/skills/mock-weekly-report')).json();
  assert.deepEqual(
    weekly.spaces.map((s) => s.spaceId),
    ['space-product'],
  );
  assert.equal((await a('/skills/mock-release-notes', 'DELETE')).status, 200);
  assert.equal((await a('/skills/mock-release-notes')).status, 404);
  assert.equal((await a('/mock/package/mock-release-notes/v3')).status, 404);
  assert.equal((await b('/skills/mock-release-notes')).status, 200);
  const spaces = await (await a('/spaces')).json();
  assert.equal(
    spaces.items.some((s) => s.members.some((m) => m.skillId === 'mock-release-notes')),
    false,
  );
});

test('mock cookies are server issued, expire when idle and evict the least recently used session', (t) => {
  let now = 0;
  t.mock.method(Date, 'now', () => now);
  const getSession = createMockSessions({ idleMs: 10, capacity: 2 });
  function visit(cookie) {
    const headers = { 'x-forwarded-proto': 'https', cookie };
    let issued;
    const session = getSession(
      { headers, socket: {} },
      {
        setHeader(name, value) {
          assert.equal(name, 'Set-Cookie');
          assert.match(value, /; Secure/);
          issued = value.split(';')[0];
        },
      },
    );
    return { session, issued };
  }
  const a = visit('skillhub_mock=forged');
  assert.notEqual(a.issued, 'skillhub_mock=forged');
  const b = visit();
  now = 6;
  assert.equal(visit('other=value; ' + a.issued).session, a.session);
  visit();
  assert.equal(visit(a.issued).session, a.session);
  assert.notEqual(visit(b.issued).session, b.session);
  now = 16;
  assert.notEqual(visit(a.issued).session, a.session);
});

test('mock pages cannot use a stale scope to write to another session', async (t) => {
  const request = await startServer(t, 'mock');
  assert.equal((await request('/health')).headers.get('set-cookie'), null);
  const initPath = '/health?session=1';
  const a = await request(initPath);
  const cookie = a.headers.get('set-cookie').split(';')[0];
  const { scope } = await a.json();
  assert.ok(scope && !cookie.includes(scope));
  const same = await request(initPath, 'GET', undefined, cookie, { 'x-skillhub-user': randomUUID() });
  assert.equal((await same.json()).scope, scope);
  const b = await request(initPath);
  const other = b.headers.get('set-cookie').split(';')[0];
  const headers = { 'x-skillhub-mock-scope': scope };
  const path = '/skills/mock-release-notes';
  assert.equal((await request(path, 'DELETE', undefined, other, headers)).status, 409);
  assert.equal((await request(path, 'GET', undefined, other)).status, 200);
  assert.equal((await request(path, 'DELETE', undefined, cookie, headers)).status, 200);
});

test('reimport does not let a stale deletion target a replacement skill', async (t) => {
  const request = await startServer(t, 'mock');
  const first = await request('/skills', 'POST', { squareId: 's-mock-pptx-deck' });
  const cookie = first.headers.get('set-cookie').split(';')[0];
  const { id } = await first.json();
  assert.ok(id);
  const remove = () => request('/skills/' + id, 'DELETE', undefined, cookie);
  assert.equal((await remove()).status, 200);
  const next = await request('/skills', 'POST', { squareId: 's-mock-pptx-deck' }, cookie);
  assert.equal(next.status, 200);
  assert.notEqual((await next.json()).id, id);
  assert.equal((await remove()).status, 404);
});

test('a deleted target space prevents partial skill creation and package import', () => {
  const store = createMockStore();
  const skillSpaces = ['space-product', 'space-growth'];
  store.deleteSpace('space-growth');
  const before = store.meta().stats;
  const members = store.fetchSpaceDetail('space-product').members;
  const stale = { code: 'SPACE_NOT_FOUND' };
  assert.throws(() => store.createSkill({ squareId: 's-mock-pptx-deck', skillSpaces }), stale);
  assert.throws(
    () =>
      store.importSquarePackage({
        squareId: 'remote-demo',
        name: 'demo-skill',
        files: new Map([['SKILL.md', Buffer.from(VALID_SKILL_MD)]]),
        skillSpaces,
      }),
    stale,
  );
  assert.deepEqual(store.meta().stats, before);
  assert.deepEqual(store.fetchSpaceDetail('space-product').members, members);
});

const writes = [
  ['/spaces', 'POST', { name: 'Team_A', description: 'demo', projectName: 'team' }],
  ['/spaces/space-id/skills/skill-id?expected_version=v1', 'DELETE'],
  ['/spaces/space-id', 'DELETE'],
  ['/skills/skill-id', 'DELETE'],
];

test('readonly denies all management routes', async (t) => {
  const request = await startServer(t, 'readonly');
  for (const args of writes) assert.equal((await request(...args)).status, 403);
});

test('space validation and malformed IDs are rejected before writing', async (t) => {
  const request = await startServer(t, 'mock');
  for (const form of [
    { name: '1bad' },
    { name: 'a'.repeat(65) },
    { name: 'Team', description: '中'.repeat(256) },
    { name: 'Team', projectName: 42 },
  ]) {
    assert.equal((await request('/spaces', 'POST', form)).status, 400);
  }
  for (const path of ['/skills/%2F', '/spaces/%', '/spaces/%20', '/spaces/a/skills/b']) {
    assert.equal((await request(path, 'DELETE')).status, 400);
  }
});

test('an earlier list request cannot restore stale cache entries after a deletion', async (t) => {
  const pending = Promise.withResolvers();
  let reads = 0;
  const gateway = http.createServer((req, res) => {
    const action = new URL(req.url, 'http://localhost').searchParams.get('Action');
    if (action === 'ListSkills' && ++reads === 1) pending.resolve(res);
    else res.end(JSON.stringify({ Result: { Items: [], TotalCount: 0 } }));
  });
  gateway.listen(0, '127.0.0.1');
  await once(gateway, 'listening');
  t.after(() => gateway.close());
  const request = await startServer(t, 'admin', 'http://127.0.0.1:' + gateway.address().port);
  const before = request('/skills');
  const slow = await pending.promise;
  const result = await request('/skills/old', 'DELETE');
  slow.end(JSON.stringify({ Result: { Items: [{ Id: 'old' }], TotalCount: 1 } }));
  assert.equal(result.status, 200);
  assert.equal((await (await before).json()).total, 1);
  assert.equal((await (await request('/skills')).json()).total, 0);
  assert.equal(reads, 2);
});

for (const mode of ['preview', 'admin']) {
  test(mode + ' routes management actions through AgentKit and refreshes cached lists', async (t) => {
    const calls = [];
    let version = 'v1';
    const gateway = http.createServer(async (req, res) => {
      const action = new URL(req.url, 'http://localhost').searchParams.get('Action');
      let body = '';
      for await (const chunk of req) body += chunk;
      calls.push([action, JSON.parse(body)]);
      if (action === 'DeleteSkill' && JSON.parse(body).Id === 'denied') {
        res.writeHead(403);
        res.end(JSON.stringify({ ResponseMetadata: { Error: { Code: 'Denied', Message: 'denied' } } }));
        return;
      }
      const result =
        {
          CreateSkillSpace: { Id: 'space-id' },
          ListSkillSpaces: {
            Items: [{ Id: 'space-id', Relations: [{ SkillId: 'skill-id', Version: version }] }],
            TotalCount: 1,
          },
          ListSkills: { Items: [], TotalCount: 0 },
        }[action] || {};
      res.end(JSON.stringify({ Result: result }));
    });
    gateway.listen(0, '127.0.0.1');
    await once(gateway, 'listening');
    t.after(() => gateway.close());
    const request = await startServer(t, mode, 'http://127.0.0.1:' + gateway.address().port);
    await request('/spaces');
    await request('/skills');
    for (const args of writes) {
      const response = await request(...args);
      assert.equal(response.status, 200);
      if (args[1] === 'POST') assert.equal((await response.json()).id, 'space-id');
    }
    assert.deepEqual(
      calls.filter(([action]) => !action.startsWith('List')),
      [
        ['CreateSkillSpace', { Name: 'Team_A', Description: 'demo', ProjectName: 'team' }],
        ['RemoveSkillFromSkillSpace', { SkillId: 'skill-id', SkillSpaceId: 'space-id' }],
        ['DeleteSkillSpace', { Id: 'space-id' }],
        ['DeleteSkill', { Id: 'skill-id' }],
      ],
    );
    calls.length = 0;
    await request('/spaces');
    await request('/skills');
    assert.deepEqual(
      calls.map(([action]) => action),
      ['ListSkillSpaces', 'ListSkills'],
    );
    version = 'v2';
    assert.equal((await request(...writes[1])).status, 409);
    assert.equal(calls.at(-1)[0], 'ListSkillSpaces');
    const spaces = await (await request('/spaces')).json();
    assert.equal(spaces.items[0].members[0].version, 'v2');
    const denied = await request('/skills/denied', 'DELETE');
    assert.equal(denied.status, 403);
    assert.equal((await denied.json()).error.code, 'Denied');
  });
}
