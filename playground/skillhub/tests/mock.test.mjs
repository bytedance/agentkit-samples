/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { loadConfig } from '../server/config.mjs';
import { authenticate } from '../server/auth.mjs';
import { createMockStore } from '../server/mock.mjs';
import { readZip } from '../lib/zip.mjs';
import { parseFrontmatter, validateSkillFiles } from '../lib/skill.mjs';
import { makeZip, validEntries } from './helpers.mjs';

test('mock mode config requires no cloud credentials and is writable', () => {
  const cfg = loadConfig({ SKILLHUB_MODE: 'mock' });
  assert.equal(cfg.mode, 'mock');
  assert.equal(cfg.cloud.credentialMode, 'mock');
  assert.equal(loadConfig({}).mode, 'mock');
  assert.equal(cfg.host, '127.0.0.1');
  const user = authenticate({ headers: {} }, cfg);
  assert.equal(user.role, 'mock');
  assert.equal(user.canWrite, true);
  assert.equal(user.canDownload, true);
});

test('mock store exposes square, private and space demo data without credentials', () => {
  const store = createMockStore();
  const meta = store.meta();
  assert.deepEqual(meta.stats, { square: 12, private: 8, spaces: 4 });

  const pptx = store.fetchSquare({ q: 'pptx' });
  assert.equal(pptx.total, 1);
  assert.equal(pptx.items[0].name, 'pptx-deck-designer');
  assert.equal(pptx.items[0].downloads, 18420);
  const all = store.fetchSquare({ page: 1, pageSize: 5 });
  assert.equal(all.total, 12);
  assert.equal(all.items.length, 5);
  assert.equal(all.hasMore, true);

  const squareDetail = store.fetchSquareDetail('s-mock-pptx-deck');
  assert.equal(squareDetail.detailSource, 'square');
  assert.equal(squareDetail.version.version, 'v2.4.0');
  assert.equal(squareDetail.quality.unavailable, true);
  assert.equal(squareDetail.security.unavailable, true);
  assert.match(squareDetail.version.skillMd, /pptx-deck-designer/);

  const squareZip = store.fetchSquarePackage('s-mock-pptx-deck');
  const squareFiles = readZip(squareZip);
  assert.ok(squareFiles.has('SKILL.md'));
  assert.ok(squareFiles.has('references/guide.md'));
  validateSkillFiles(squareFiles);

  const priv = store.fetchPrivate({});
  assert.equal(priv.allTotal, 8);
  assert.ok(priv.items.some((item) => item.id === 'mock-release-notes'));
  const filtered = store.fetchPrivate({ q: '周报' });
  assert.equal(filtered.total, 1);
  assert.equal(filtered.items[0].id, 'mock-weekly-report');

  const spaces = store.fetchSpaces({});
  assert.equal(spaces.total, 4);
  const product = store.fetchSpaceDetail('space-product');
  assert.equal(product.skillCount, 3);
  assert.ok(product.members.some((member) => member.skillId === 'mock-release-notes' && member.version === 'v3'));
});

test('mock skill detail returns versions, quality, security and bound spaces', () => {
  const store = createMockStore();
  const detail = store.fetchSkillDetail('mock-release-notes');
  assert.equal(detail.detailSource, 'private');
  assert.equal(detail.version.version, 'v3');
  assert.deepEqual(detail.versions, ['v3', 'v2', 'v1']);
  assert.equal(detail.versionsInfo.length, 3);
  assert.equal(detail.quality.unavailable, false);
  assert.ok(detail.quality.ruleResults.length >= 4);
  assert.equal(detail.security.status, 'succeeded');
  assert.equal(detail.security.report.Total, 0);
  assert.equal(detail.spaces.length, 2);
  assert.ok(detail.spaces.some((space) => space.spaceId === 'space-ops' && space.version === 'v2'));

  const old = store.fetchSkillDetail('mock-release-notes', 'v2');
  assert.equal(old.version.version, 'v2');
  assert.notEqual(old.version.skillMd, detail.version.skillMd);

  const audit = store.fetchSkillDetail('mock-dependency-audit');
  assert.equal(audit.security.report.Total, 1);
  assert.equal(audit.security.report.Data.length, 1);
  assert.equal(audit.quality.ruleResults.filter((rule) => !rule.passed).length, 1);
  const issue = JSON.parse(audit.security.report.Data[0]);
  assert.equal(issue.data.vul_code[0].file_path, 'scripts/audit.sh');

  const meeting = store.fetchSkillDetail('mock-meeting-minutes');
  assert.equal(meeting.security.neverScanned, true);
  assert.equal(meeting.security.status, 'never_scanned');

  assert.throws(
    () => store.fetchSkillDetail('mock-release-notes', 'v9'),
    (error) => error.status === 404 && error.code === 'VERSION_NOT_FOUND',
  );
});

test('mock publish enforces expectedVersion and updates bindings', () => {
  const store = createMockStore();
  const first = store.publish({
    pairs: [{ skillId: 'mock-release-notes', version: 'v3', spaceId: 'space-growth', expectedVersion: null }],
  });
  assert.deepEqual(first, [
    { spaceId: 'space-growth', skillId: 'mock-release-notes', version: 'v3', status: 'success' },
  ]);
  assert.equal(
    store.fetchSpaceDetail('space-growth').members.find((m) => m.skillId === 'mock-release-notes').version,
    'v3',
  );

  const stale = store.publish({
    pairs: [{ skillId: 'mock-release-notes', version: 'v2', spaceId: 'space-growth', expectedVersion: null }],
  });
  assert.equal(stale[0].status, 'failed');
  assert.match(stale[0].message, /空间当前绑定已变化/);
  assert.equal(
    store.fetchSpaceDetail('space-growth').members.find((m) => m.skillId === 'mock-release-notes').version,
    'v3',
  );

  const mixed = store.publish({
    pairs: [
      { skillId: 'mock-release-notes', version: 'bad version!', spaceId: 'space-growth' },
      { skillId: 'missing-skill', version: 'v1', spaceId: 'space-growth' },
    ],
  });
  assert.equal(mixed.length, 2);
  assert.equal(mixed[0].status, 'failed');
  assert.equal(mixed[1].status, 'failed');
});

test('mock create, update, retry and download work entirely in memory', () => {
  const store = createMockStore();
  const created = store.createSkill({
    name: 'demo-mock-skill',
    description: '用于验证 Mock 写入流程的技能',
    source: 'write',
    skillMd:
      '---\nname: demo-mock-skill\ndescription: 用于验证 Mock 写入流程的技能\n---\n\n# Demo Mock Skill\n\n这是用于验证创建与更新流程的正文内容。\n',
    skillSpaces: ['space-ops'],
  });
  assert.equal(created.Id, 'mock-demo-mock-skill');
  assert.equal(store.fetchPrivate({ q: 'demo-mock-skill' }).total, 1);
  const createdDetail = store.fetchSkillDetail(created.Id);
  assert.equal(createdDetail.version.version, 'v1');
  assert.equal(createdDetail.spaces[0].spaceId, 'space-ops');
  assert.equal(store.fetchSpaceDetail('space-ops').members.find((m) => m.skillId === created.Id).version, 'v1');

  const updated = store.updateSkill(created.Id, {
    description: '更新后的 Mock 技能描述',
    source: 'write',
    skillMd:
      '---\nname: demo-mock-skill\ndescription: 更新后的 Mock 技能描述\n---\n\n# Demo Mock Skill\n\n这是更新后的正文内容，用于验证生成新版本。\n',
    baseVersion: 'v1',
    skillSpaces: ['space-ops'],
  });
  assert.equal(updated.version, 'v2');
  assert.equal(updated.unchanged, false);
  assert.deepEqual(updated.publishedTo, ['space-ops']);
  const updatedDetail = store.fetchSkillDetail(created.Id);
  assert.equal(updatedDetail.version.version, 'v2');
  assert.equal(updatedDetail.version.description, '更新后的 Mock 技能描述');
  assert.equal(store.fetchSpaceDetail('space-ops').members.find((m) => m.skillId === created.Id).version, 'v2');

  const same = store.updateSkill(created.Id, {
    description: '更新后的 Mock 技能描述',
    source: 'write',
    skillMd: updatedDetail.version.skillMd,
    baseVersion: 'v2',
    skillSpaces: [],
  });
  assert.equal(same.unchanged, true);
  assert.equal(same.version, 'v2');

  const download = store.downloadUrl(created.Id, 'v2', 'http://127.0.0.1:4173');
  assert.equal(download.SignedUrl, 'http://127.0.0.1:4173/api/mock/package/mock-demo-mock-skill/v2');
  const zip = store.fetchPrivatePackage(created.Id, 'v2');
  const files = readZip(zip);
  assert.match(files.get('SKILL.md').toString('utf8'), /更新后的正文内容/);
  validateSkillFiles(files);

  assert.equal(store.retrySecurity('mock-meeting-minutes', 'v2').Success, true);
  assert.equal(store.fetchSkillDetail('mock-meeting-minutes').security.status, 'succeeded');
  assert.equal(store.fetchSkillDetail('mock-meeting-minutes').security.neverScanned, false);
});

test('mock import from square is idempotent and zip create validates packages', () => {
  const store = createMockStore();
  const first = store.createSkill({ squareId: 's-mock-pptx-deck', skillSpaces: ['space-growth'] });
  assert.equal(first.Id, 'mock-pptx-deck-designer');
  assert.equal(first.name, 'pptx-deck-designer');
  assert.equal(store.fetchSkillDetail(first.Id).spaces[0].spaceId, 'space-growth');
  const second = store.createSkill({ squareId: 's-mock-pptx-deck' });
  assert.equal(second.Id, first.Id);
  assert.equal(store.fetchPrivate({ q: 'pptx-deck-designer' }).total, 1);

  const zip = makeZip(validEntries('zip-demo/'));
  const created = store.createSkill({
    name: 'zip-demo',
    description: '从 ZIP 创建的 Mock 技能',
    source: 'zip',
    zipBase64: zip.toString('base64'),
  });
  assert.equal(created.Id, 'mock-zip-demo');
  const detail = store.fetchSkillDetail(created.Id);
  assert.ok(detail.version.skillMd.includes('zip-demo'));
  assert.ok(detail.filesCount >= 2);
  const packageFiles = readZip(store.fetchPrivatePackage(created.Id, 'v1'));
  assert.ok(packageFiles.has('zip-demo/SKILL.md'));
  assert.ok(packageFiles.has('zip-demo/scripts/run.md'));
});

test('mock publish rejects legacy payloads, conflicting duplicate pairs and non-latest versions', () => {
  const store = createMockStore();
  assert.throws(
    () => store.publish({ skills: [{ skillId: 'mock-release-notes', version: 'v3' }], spaces: ['space-growth'] }),
    (error) => error.status === 400 && error.code === 'BAD_REQUEST',
  );
  const missingExpected = store.publish({
    pairs: [{ skillId: 'mock-release-notes', version: 'v3', spaceId: 'space-growth' }],
  });
  assert.equal(missingExpected[0].status, 'failed');
  assert.match(missingExpected[0].message, /expectedVersion/);

  const conflict = store.publish({
    pairs: [
      { skillId: 'mock-release-notes', version: 'v3', spaceId: 'space-growth', expectedVersion: null },
      { skillId: 'mock-release-notes', version: 'v2', spaceId: 'space-growth', expectedVersion: null },
    ],
  });
  assert.equal(conflict.length, 2);
  assert.ok(conflict.every((item) => item.status === 'failed' && /重复/.test(item.message)));
  assert.equal(
    store.fetchSpaceDetail('space-growth').members.some((m) => m.skillId === 'mock-release-notes'),
    false,
  );

  const downgrade = store.publish({
    pairs: [{ skillId: 'mock-release-notes', version: 'v2', spaceId: 'space-growth', expectedVersion: null }],
  });
  assert.equal(downgrade[0].status, 'failed');
  assert.match(downgrade[0].message, /不是技能当前最新版本/);
});

test('mock publish requires null for confirmed unbound and rejects empty expectedVersion (P1)', () => {
  const store = createMockStore();
  const empty = store.publish({
    pairs: [{ skillId: 'mock-release-notes', version: 'v3', spaceId: 'space-growth', expectedVersion: '' }],
  });
  assert.equal(empty[0].status, 'failed');
  assert.match(empty[0].message, /期望绑定版本结构非法/);
  const ok = store.publish({
    pairs: [{ skillId: 'mock-release-notes', version: 'v3', spaceId: 'space-growth', expectedVersion: null }],
  });
  assert.equal(ok[0].status, 'success');
});

test('mock store imports real FindSkill packages without cloud credentials', () => {
  const store = createMockStore();
  assert.equal(store.hasSquareSkill('s-mock-pptx-deck'), true);
  assert.equal(store.hasSquareSkill('s-demo-real-findskill'), false);

  const skillMd =
    '---\nname: real-findskill-demo\ndescription: 来自公开 FindSkill 的技能\n---\n\n# Real FindSkill Demo\n\n用于验证免登录模式下导入公共技能。\n';
  const files = new Map([['SKILL.md', Buffer.from(skillMd, 'utf8')]]);
  const imported = store.importSquarePackage({
    squareId: 's-demo-real-findskill',
    name: 'real-findskill-demo',
    description: '来自公开 FindSkill 的技能',
    files,
    skillMd,
    skillSpaces: ['space-ops'],
  });
  assert.equal(imported.Id, 'mock-real-findskill-demo');
  const detail = store.fetchSkillDetail(imported.Id);
  assert.equal(detail.source, 'FindSkill');
  assert.ok(detail.spaces.some((space) => space.spaceId === 'space-ops'));

  const again = store.importSquarePackage({
    squareId: 's-demo-real-findskill',
    name: 'real-findskill-demo',
    files,
    skillMd,
  });
  assert.equal(again.Id, imported.Id);
  assert.equal(store.fetchPrivate({ q: 'real-findskill-demo' }).total, 1);
});

test('mock import preserves license and mock edit honors expected space bindings (P2)', () => {
  const store = createMockStore();
  const skillMd =
    '---\nname: license-demo\ndescription: 许可证与绑定快照测试\nlicense: Apache-2.0\n---\n\n# License Demo\n\n用于验证许可证保留与编辑绑定快照。\n';
  const files = new Map([['SKILL.md', Buffer.from(skillMd, 'utf8')]]);
  const imported = store.importSquarePackage({
    squareId: 's-license-demo',
    name: 'license-demo',
    description: '许可证与绑定快照测试',
    license: 'Apache-2.0',
    files,
    skillMd,
  });
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'Apache-2.0');

  const updated = store.updateSkill('mock-release-notes', {
    description: '快照过期不应发布',
    source: 'write',
    skillMd:
      '---\nname: release-notes-writer\ndescription: 快照过期不应发布\n---\n\n# Release Notes\n\n这是编辑后的正文内容，用于验证绑定快照。\n',
    baseVersion: 'v3',
    skillSpaces: ['space-ops'],
    expectedSpaceVersions: { 'space-ops': 'v1' },
  });
  assert.equal(updated.version, 'v4');
  assert.deepEqual(updated.publishedTo, []);
  assert.match(updated.publishError, /空间当前绑定已变化/);
  assert.equal(
    store.fetchSpaceDetail('space-ops').members.find((m) => m.skillId === 'mock-release-notes').version,
    'v2',
  );

  // 空串不能表示“已确认未绑定”，必须传 null；否则重复绑定竞态会误发到刚解绑的空间。
  assert.throws(
    () =>
      store.updateSkill('mock-release-notes', {
        description: '空串期望绑定应拒绝',
        source: 'write',
        skillMd:
          '---\nname: release-notes-writer\ndescription: 空串期望绑定应拒绝\n---\n\n# Release Notes\n\n空串期望绑定应被拒绝。\n',
        baseVersion: 'v4',
        skillSpaces: ['space-growth'],
        expectedSpaceVersions: { 'space-growth': '' },
      }),
    (error) => error.status === 400 && /空串/.test(error.message),
  );

  const unbound = store.updateSkill('mock-release-notes', {
    description: '确认未绑定后可发布',
    source: 'write',
    skillMd:
      '---\nname: release-notes-writer\ndescription: 确认未绑定后可发布\n---\n\n# Release Notes\n\n确认未绑定后发布到新空间。\n',
    baseVersion: 'v4',
    skillSpaces: ['space-growth'],
    expectedSpaceVersions: { 'space-growth': null },
  });
  assert.equal(unbound.version, 'v5');
  assert.deepEqual(unbound.publishedTo, ['space-growth']);
  assert.equal(
    store.fetchSpaceDetail('space-growth').members.find((m) => m.skillId === 'mock-release-notes').version,
    'v5',
  );
});
test('mock import does not invent MIT when the package declares no license (P2)', () => {
  const store = createMockStore();
  const skillMd =
    '---\nname: no-license-demo\ndescription: 未声明许可证的包\n---\n\n# No License Demo\n\n用于验证不会默认写入 MIT。\n';
  const files = new Map([['SKILL.md', Buffer.from(skillMd, 'utf8')]]);
  const imported = store.importSquarePackage({
    squareId: 's-no-license-demo',
    name: 'no-license-demo',
    description: '未声明许可证的包',
    files,
    skillMd,
  });
  const detail = store.fetchSkillDetail(imported.Id);
  assert.equal(detail.license, '');
  const packageFiles = readZip(store.fetchPrivatePackage(imported.Id, 'v1'));
  assert.doesNotMatch(packageFiles.get('SKILL.md').toString('utf8'), /license:/);
});

test('mock import reads license from package files and edit syncs added, changed and removed declarations (P2)', () => {
  const store = createMockStore();
  const md =
    '---\nname: sync-license\ndescription: 许可证同步测试\nlicense: Apache-2.0\n---\n\n# Sync License\n\n用于验证导入与编辑同步许可证。\n';
  const files = new Map([['SKILL.md', Buffer.from(md, 'utf8')]]);
  const imported = store.importSquarePackage({
    squareId: 's-sync-license',
    name: 'sync-license',
    description: '许可证同步测试',
    files,
    skillMd: md,
  });
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'Apache-2.0');

  const changed = store.updateSkill(imported.Id, {
    description: '许可证同步测试',
    source: 'write',
    skillMd: md.replace('license: Apache-2.0', 'license: ISC'),
    baseVersion: 'v1',
    skillSpaces: [],
  });
  assert.equal(changed.version, 'v2');
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'ISC');
  assert.match(readZip(store.fetchPrivatePackage(imported.Id, 'v2')).get('SKILL.md').toString('utf8'), /license: ISC/);

  const removed = store.updateSkill(imported.Id, {
    description: '许可证同步测试',
    source: 'write',
    skillMd: md.replace('license: Apache-2.0', 'license: ISC').replace('license: ISC\n', ''),
    baseVersion: 'v2',
    skillSpaces: [],
  });
  assert.equal(removed.version, 'v3');
  assert.equal(store.fetchSkillDetail(imported.Id).license, '');
  assert.doesNotMatch(
    readZip(store.fetchPrivatePackage(imported.Id, 'v3')).get('SKILL.md').toString('utf8'),
    /license:/,
  );

  const addedMd =
    '---\nname: sync-license\ndescription: 许可证同步测试\nlicense: MPL-2.0\n---\n\n# Sync License\n\n用于验证重新新增许可证声明。\n';
  const addedVersion = store.updateSkill(imported.Id, {
    description: '许可证同步测试',
    source: 'write',
    skillMd: addedMd,
    baseVersion: 'v3',
    skillSpaces: [],
  });
  assert.equal(addedVersion.version, 'v4');
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'MPL-2.0');
});

test('mock keeps license per version so historical detail matches its ZIP (P2)', () => {
  const store = createMockStore();
  const md =
    '---\nname: version-license\ndescription: 历史版本许可证测试\nlicense: Apache-2.0\n---\n\n# Version License\n\n用于验证历史版本许可证不串用最新版本。\n';
  const files = new Map([['SKILL.md', Buffer.from(md, 'utf8')]]);
  const imported = store.importSquarePackage({
    squareId: 's-version-license',
    name: 'version-license',
    description: '历史版本许可证测试',
    files,
    skillMd: md,
  });
  const updated = store.updateSkill(imported.Id, {
    description: '历史版本许可证测试',
    source: 'write',
    skillMd: md.replace('Apache-2.0', 'ISC'),
    baseVersion: 'v1',
    skillSpaces: [],
  });
  assert.equal(updated.version, 'v2');
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'ISC');
  assert.equal(store.fetchSkillDetail(imported.Id, 'v1').license, 'Apache-2.0');
  assert.equal(store.fetchSkillDetail(imported.Id, 'v2').license, 'ISC');
  assert.equal(store.fetchPrivate({ q: 'version-license' }).items[0].license, 'ISC');
  assert.match(
    readZip(store.fetchPrivatePackage(imported.Id, 'v1')).get('SKILL.md').toString('utf8'),
    /license: Apache-2.0/,
  );
  assert.match(readZip(store.fetchPrivatePackage(imported.Id, 'v2')).get('SKILL.md').toString('utf8'), /license: ISC/);
});

test('mock edit preserves a license declared only in _meta.json (P2)', () => {
  const store = createMockStore();
  const md =
    '---\nname: meta-license-edit\ndescription: 仅元数据许可证编辑测试\n---\n\n# Meta License Edit\n\n用于验证未改声明时编辑不会丢失元数据许可证。\n';
  const files = new Map([
    ['SKILL.md', Buffer.from(md, 'utf8')],
    ['_meta.json', Buffer.from(JSON.stringify({ license: 'ISC' }), 'utf8')],
  ]);
  const imported = store.importSquarePackage({
    squareId: 's-meta-license-edit',
    name: 'meta-license-edit',
    description: '仅元数据许可证编辑测试',
    files,
    skillMd: md,
  });
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'ISC');
  const updated = store.updateSkill(imported.Id, {
    description: '仅元数据许可证编辑测试',
    source: 'write',
    skillMd: md.replace('仅元数据许可证编辑测试', '仅元数据许可证编辑测试更新'),
    baseVersion: 'v1',
    skillSpaces: [],
  });
  assert.equal(updated.version, 'v2');
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'ISC');
  assert.equal(store.fetchSkillDetail(imported.Id, 'v1').license, 'ISC');
  const zip = readZip(store.fetchPrivatePackage(imported.Id, 'v2'));
  assert.equal(JSON.parse(zip.get('_meta.json').toString('utf8')).license, 'ISC');
});

test('mock block scalar descriptions stay strings after import rewrite (P2)', () => {
  const store = createMockStore();
  const md =
    '---\nname: block-import\ndescription: |\n  - one\n  - two\nlicense: MIT\n---\n\n# Block Import\n\n用于验证块标量描述导入后不会变成数组。\n';
  const created = store.createSkill({ name: 'block-import', source: 'write', skillMd: md });
  const detail = store.fetchSkillDetail(created.Id);
  assert.equal(typeof detail.description, 'string');
  assert.equal(typeof detail.version.description, 'string');
  const packageMd = readZip(store.fetchPrivatePackage(created.Id, 'v1')).get('SKILL.md').toString('utf8');
  const parsed = parseFrontmatter(packageMd);
  assert.equal(typeof parsed.data.description, 'string');
  assert.equal(parsed.data.description, '- one\n- two\n');
  assert.doesNotMatch(packageMd, /\n {2}- one/);
});

test('mock ZIP create and square import read _meta.json beside SKILL.md and reject invalid original frontmatter (P2/P3)', () => {
  const store = createMockStore();
  const md =
    '---\nname: meta-zip\ndescription: 元数据目录许可证测试\n---\n\n# Meta Zip\n\n用于验证单层目录中的 _meta.json 许可证读取。\n';
  const nestedZip = makeZip([
    { name: 'meta-zip/SKILL.md', data: md },
    { name: 'meta-zip/_meta.json', data: JSON.stringify({ license: 'ISC' }) },
  ]);
  const created = store.createSkill({
    name: 'meta-zip',
    description: '元数据目录许可证测试',
    source: 'zip',
    zipBase64: nestedZip.toString('base64'),
  });
  assert.equal(store.fetchSkillDetail(created.Id).license, 'ISC');
  assert.equal(store.fetchSkillDetail(created.Id, 'v1').license, 'ISC');
  assert.match(
    readZip(store.fetchPrivatePackage(created.Id, 'v1')).get('meta-zip/SKILL.md').toString('utf8'),
    /description:/,
  );

  const rootMetaZip = makeZip([
    { name: 'SKILL.md', data: md.replace('meta-zip', 'root-meta-zip') },
    { name: '_meta.json', data: JSON.stringify({ license: 'Apache-2.0' }) },
  ]);
  const rootCreated = store.createSkill({
    name: 'root-meta-zip',
    description: '根目录元数据许可证测试',
    source: 'zip',
    zipBase64: rootMetaZip.toString('base64'),
  });
  assert.equal(store.fetchSkillDetail(rootCreated.Id).license, 'Apache-2.0');

  const imported = store.importSquarePackage({
    squareId: 's-meta-nested',
    name: 'meta-zip-import',
    description: '元数据目录许可证测试',
    files: new Map([
      ['meta-zip/SKILL.md', Buffer.from(md.replace('meta-zip', 'meta-zip-import'), 'utf8')],
      ['meta-zip/_meta.json', Buffer.from(JSON.stringify({ license: 'ISC' }), 'utf8')],
    ]),
  });
  assert.equal(store.fetchSkillDetail(imported.Id).license, 'ISC');

  const arrayDesc =
    '---\nname: array-import\ndescription:\n  - one\n  - two\n---\n\n# Array Import\n\n用于验证导入前先校验原始包。\n';
  assert.throws(
    () =>
      store.importSquarePackage({
        squareId: 's-array-import',
        name: 'array-import',
        description: 'fallback',
        files: new Map([['SKILL.md', Buffer.from(arrayDesc, 'utf8')]]),
      }),
    (error) => error.status === 400,
  );
  const arrayName =
    '---\nname:\n  - bad\ndescription: 数组名称测试\n---\n\n# Array Name\n\n用于验证数组型 name 不会回退成 slug。\n';
  assert.throws(
    () => store.createSkill({ name: 'array-name', source: 'write', skillMd: arrayName }),
    (error) => error.status === 400,
  );
});

test('mock write/edit rejects invalid raw frontmatter even with form overrides and oversized descriptions (P2/P3)', () => {
  const store = createMockStore();
  const badMap =
    '---\nname: bad-map\ndescription:\n  text: wrong\n---\n\n# Bad Map\n\nBody text long enough to pass validation checks.\n';
  assert.throws(
    () => store.createSkill({ name: 'bad-map', description: 'override', source: 'write', skillMd: badMap }),
    (error) => error.status === 400 && error.code === 'BAD_FRONTMATTER',
  );
  const badName =
    '---\nname:\n  text: wrong\ndescription: 合法描述文本\n---\n\n# Bad Name\n\nBody text long enough to pass validation checks.\n';
  assert.throws(
    () => store.createSkill({ name: 'bad-name', description: 'override', source: 'write', skillMd: badName }),
    (error) => error.status === 400 && error.code === 'BAD_FRONTMATTER',
  );
  const badLicense =
    '---\nname: bad-license\ndescription: 合法描述文本\nlicense:\n  -\n---\n\n# Bad License\n\nBody text long enough to pass validation checks.\n';
  assert.throws(
    () => store.createSkill({ name: 'bad-license', description: 'override', source: 'write', skillMd: badLicense }),
    (error) => error.status === 400 && error.code === 'BAD_FRONTMATTER',
  );
  const big = `---\nname: big-desc\ndescription: ${'x'.repeat(1024 * 1024 + 10)}\n---\n\n# Big Desc\n\nBody text long enough to pass validation checks.\n`;
  assert.throws(
    () => store.createSkill({ name: 'big-desc', description: 'short', source: 'write', skillMd: big }),
    (error) => error.status === 400 && error.code === 'LIMIT',
  );

  const okNoSpace =
    '---\nname: nospace-demo\ndescription:ok\n---\n\n# Nospace Demo\n\nBody text long enough to pass validation checks.\n';
  const created = store.createSkill({ name: 'nospace-demo', source: 'write', skillMd: okNoSpace });
  assert.equal(store.fetchSkillDetail(created.Id).version.description, 'ok');
  const updated = store.updateSkill(created.Id, {
    description: 'override',
    source: 'write',
    skillMd: okNoSpace.replace('description:ok', 'description: updated'),
    baseVersion: 'v1',
    skillSpaces: [],
  });
  assert.equal(updated.version, 'v2');
  assert.throws(
    () =>
      store.updateSkill(created.Id, {
        description: 'override',
        source: 'write',
        skillMd: badMap.replace('bad-map', 'nospace-demo'),
        baseVersion: 'v2',
        skillSpaces: [],
      }),
    (error) => error.status === 400 && error.code === 'BAD_FRONTMATTER',
  );
});

test('mock preserves block scalar leading/trailing whitespace through create and edit rewrite (P2)', () => {
  const store = createMockStore();
  const md =
    '---\nname: ws-demo\ndescription: |2+\n    leading\n  next\n\n---\n\n# WS Demo\n\n用于验证块标量首尾空格与尾随空行在改写后保持。\n';
  const created = store.createSkill({ name: 'ws-demo', source: 'write', skillMd: md });
  const detail = store.fetchSkillDetail(created.Id);
  assert.equal(detail.description, '  leading\nnext\n\n');
  assert.equal(detail.version.description, '  leading\nnext\n\n');
  const updated = store.updateSkill(created.Id, {
    description: detail.description,
    source: 'write',
    skillMd: md.replace('改写后保持。', '改写后保持，追加正文。'),
    baseVersion: 'v1',
    skillSpaces: [],
  });
  const v2 = store.fetchSkillDetail(created.Id, updated.version);
  assert.equal(v2.description, '  leading\nnext\n\n');
  assert.equal(v2.version.description, '  leading\nnext\n\n');
  const packageMd = readZip(store.fetchPrivatePackage(created.Id, updated.version)).get('SKILL.md').toString('utf8');
  assert.equal(parseFrontmatter(packageMd).data.description, '  leading\nnext\n\n');
});

test('mock update without expectedSpaceVersions snapshots bindings and blocks on missing space (P1)', () => {
  const store = createMockStore();
  const body = {
    description: '省略快照时应拒绝不存在的空间',
    source: 'write',
    skillMd:
      '---\nname: release-notes-writer\ndescription: 省略快照时应拒绝不存在的空间\n---\n\n# Release Notes\n\n验证省略 expectedSpaceVersions 时的绑定快照。\n',
    baseVersion: 'v3',
    skillSpaces: ['space-ops', 'no-such-space'],
  };
  const updated = store.updateSkill('mock-release-notes', body);
  assert.equal(updated.version, 'v4');
  assert.deepEqual(updated.publishedTo, []);
  assert.match(updated.publishError, /目标空间不存在/);
  assert.equal(
    store.fetchSpaceDetail('space-ops').members.find((m) => m.skillId === 'mock-release-notes').version,
    'v2',
  );
});

test('mock new versions start unscanned and publish dedupe distinguishes null from string "null" (P1)', () => {
  const store = createMockStore();
  const created = store.createSkill({
    name: 'scan-pending-demo',
    description: '新版本应处于未扫描状态',
    source: 'write',
    skillMd:
      '---\nname: scan-pending-demo\ndescription: 新版本应处于未扫描状态\n---\n\n# Scan Pending\n\n验证新版本默认未扫描。\n',
  });
  const detail = store.fetchSkillDetail(created.Id);
  assert.equal(detail.security.status, 'never_scanned');
  assert.equal(detail.security.report, null);

  const conflict = store.publish({
    pairs: [
      { skillId: 'mock-release-notes', version: 'v3', spaceId: 'space-growth', expectedVersion: null },
      { skillId: 'mock-release-notes', version: 'v3', spaceId: 'space-growth', expectedVersion: 'null' },
    ],
  });
  assert.equal(conflict.length, 2);
  assert.ok(conflict.every((item) => item.status === 'failed' && /重复/.test(item.message)));
});

test('mock trims space IDs and expectedSpaceVersions keys consistently (P2)', () => {
  const store = createMockStore();
  const skillMd =
    '---\nname: trimmed-space-demo\ndescription: 空间 ID 规范化测试\n---\n\n# Trimmed Space\n\n验证空间 ID 读写均会 trim。\n';
  const files = new Map([['SKILL.md', Buffer.from(skillMd, 'utf8')]]);
  const imported = store.importSquarePackage({
    squareId: 's-trimmed-space-demo',
    name: 'trimmed-space-demo',
    description: '空间 ID 规范化测试',
    files,
    skillMd,
    skillSpaces: [' space-ops '],
  });
  const detail = store.fetchSkillDetail(imported.Id);
  assert.deepEqual(
    detail.spaces.map((space) => space.spaceId),
    ['space-ops'],
  );

  const updated = store.updateSkill('mock-release-notes', {
    description: '空间 ID 规范化测试',
    source: 'write',
    skillMd:
      '---\nname: release-notes-writer\ndescription: 空间 ID 规范化测试\n---\n\n# Release Notes\n\n验证更新空间 ID trim。\n',
    baseVersion: 'v3',
    skillSpaces: [' space-ops ', ' space-growth '],
    expectedSpaceVersions: { ' space-ops ': 'v2', ' space-growth ': null },
  });
  assert.deepEqual(updated.publishedTo.sort(), ['space-growth', 'space-ops']);
  assert.equal(updated.publishError, '');
  assert.equal(
    store.fetchSpaceDetail('space-ops').members.find((m) => m.skillId === 'mock-release-notes').version,
    updated.version,
  );
  assert.equal(
    store.fetchSpaceDetail('space-growth').members.find((m) => m.skillId === 'mock-release-notes').version,
    updated.version,
  );
});
