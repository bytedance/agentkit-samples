import test from 'node:test';
import assert from 'node:assert/strict';
import { loadConfig } from '../server/config.mjs';
import { authenticate } from '../server/auth.mjs';

test('defaults to a local demo even when cloud credentials are present', () => {
  const cfg = loadConfig({ SKILLHUB_ACCESS_KEY: 'ak', SKILLHUB_SECRET_KEY: 'sk' });
  assert.equal(cfg.mode, 'mock');
  assert.equal(cfg.host, '127.0.0.1');
  assert.equal(cfg.cloud.credentialMode, 'mock');
  assert.equal(loadConfig({ HOST: 'localhost' }).host, 'localhost');
  assert.equal(cfg.cloud.endpoint, 'https://agentkit.cn-beijing.volcengineapi.com');
  assert.equal(cfg.cloud.version, '2025-10-30');
  assert.equal(loadConfig({ SKILLHUB_API_VERSION: '2026-01-01' }).cloud.version, '2026-01-01');
  assert.equal(cfg.findSkillBaseUrl, 'https://skills.volces.com');
});

test('config supports static and assume-role credential modes', () => {
  assert.equal(loadConfig({ SKILLHUB_FINDSKILL_BASE_URL: 'https://fs.example/' }).findSkillBaseUrl, 'https://fs.example');
  const staticCfg = loadConfig({ SKILLHUB_MODE: 'admin', SKILLHUB_ACCESS_KEY: 'ak', SKILLHUB_SECRET_KEY: 'sk' });
  assert.equal(staticCfg.cloud.credentialMode, 'static');
  assert.equal(staticCfg.mode, 'admin');
  const roleCfg = loadConfig({ SKILLHUB_MODE: 'admin', SKILLHUB_ROLE_TRN: 'trn:iam::1:role/x' });
  assert.equal(roleCfg.cloud.credentialMode, 'assume-role');
});

test('auth roles reflect write permissions', () => {
  const mkReq = (headers = {}) => ({ headers });
  const preview = authenticate(mkReq({ 'x-skillhub-user': 'alice' }), { mode: 'preview' });
  assert.equal(preview.role, 'preview');
  assert.equal(preview.name, 'alice');
  assert.equal(preview.canWrite, true);
  assert.equal(preview.canDownload, true);
  const readonly = authenticate(mkReq(), { mode: 'readonly' });
  assert.equal(readonly.canWrite, false);
  assert.equal(readonly.canDownload, false);
  const admin = authenticate(mkReq(), { mode: 'admin' });
  assert.equal(admin.canWrite, true);
  assert.equal(admin.canDownload, true);
  assert.equal(authenticate(mkReq(), { mode: 'readonly' }).role, 'readonly');
  assert.notEqual(preview.id, readonly.id);
});
