/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { loadConfig } from '../server/config.mjs';
import { authenticate } from '../server/auth.mjs';

test('default config is safe mock mode on loopback without cloud credentials', () => {
  const cfg = loadConfig({});
  assert.equal(cfg.mode, 'mock');
  assert.equal(cfg.host, '127.0.0.1');
  assert.equal(cfg.cloud.credentialMode, 'mock');
  assert.equal(cfg.cloud.accessKey, '');
  assert.equal(cfg.cloud.secretKey, '');
  assert.equal(cfg.cloud.endpoint, 'https://agentkit.cn-beijing.volcengineapi.com');
  assert.equal(cfg.cloud.version, '2025-10-30');
  assert.equal(cfg.findSkillBaseUrl, 'https://skills.volces.com');
  assert.equal(loadConfig({ SKILLHUB_API_VERSION: '2026-01-01' }).cloud.version, '2026-01-01');
});

test('cloud read/write modes must be enabled explicitly', () => {
  assert.equal(
    loadConfig({ SKILLHUB_FINDSKILL_BASE_URL: 'https://fs.example/' }).findSkillBaseUrl,
    'https://fs.example',
  );
  const readonlyCfg = loadConfig({ SKILLHUB_MODE: 'readonly' });
  assert.equal(readonlyCfg.mode, 'readonly');
  assert.equal(readonlyCfg.cloud.credentialMode, 'static');
  const staticCfg = loadConfig({ SKILLHUB_MODE: 'admin', SKILLHUB_ACCESS_KEY: 'ak', SKILLHUB_SECRET_KEY: 'sk' });
  assert.equal(staticCfg.cloud.credentialMode, 'static');
  assert.equal(staticCfg.mode, 'admin');
  const roleCfg = loadConfig({ SKILLHUB_MODE: 'preview', SKILLHUB_ROLE_TRN: 'trn:iam::1:role/x' });
  assert.equal(roleCfg.cloud.credentialMode, 'assume-role');
  assert.equal(roleCfg.cloud.roleTrn, 'trn:iam::1:role/x');
  assert.equal(loadConfig({ HOST: '0.0.0.0' }).host, '0.0.0.0');
});

test('config rejects unknown modes and credential modes', () => {
  assert.throws(() => loadConfig({ SKILLHUB_MODE: 'live' }), /Unsupported SKILLHUB_MODE/);
  assert.throws(
    () => loadConfig({ SKILLHUB_MODE: 'admin', SKILLHUB_CREDENTIAL_MODE: 'legacy' }),
    /Unsupported SKILLHUB_CREDENTIAL_MODE/,
  );
});

test('auth roles reflect write permissions', () => {
  const mkReq = (headers = {}) => ({ headers });
  const preview = authenticate(mkReq({ 'x-skillhub-user': 'alice' }), { mode: 'preview' });
  assert.equal(preview.role, 'preview');
  assert.equal(preview.name, 'alice');
  assert.equal(preview.canWrite, true);
  assert.equal(preview.canDownload, true);
  const readonly = authenticate(mkReq(), { mode: 'readonly' });
  assert.equal(readonly.name, 'anonymous');
  assert.equal(readonly.canWrite, false);
  assert.equal(readonly.canDownload, false);
  const admin = authenticate(mkReq(), { mode: 'admin' });
  assert.equal(admin.canWrite, true);
  assert.equal(admin.canDownload, true);
  assert.equal(authenticate(mkReq(), { mode: 'readonly' }).role, 'readonly');
  assert.notEqual(preview.id, readonly.id);
});
