/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
const DEFAULT_ENDPOINT = 'https://agentkit.cn-beijing.volcengineapi.com';
const MODES = ['mock', 'readonly', 'preview', 'admin'];
const CREDENTIAL_MODES = ['static', 'assume-role'];

/**
 * Load runtime configuration from environment variables.
 * Secrets are never written to disk by this module.
 *
 * Safe defaults: Mock mode with in-memory demo data, listening on loopback only.
 * Cloud reads/writes must be enabled explicitly via SKILLHUB_MODE and credentials.
 */
export function loadConfig(env = process.env) {
  const mode = (env.SKILLHUB_MODE || 'mock').toLowerCase();
  if (!MODES.includes(mode)) {
    throw new Error(`Unsupported SKILLHUB_MODE="${mode}" (expected mock|readonly|preview|admin)`);
  }
  const assumeRoleTrn = (env.SKILLHUB_ROLE_TRN || '').trim();
  const credentialMode =
    mode === 'mock'
      ? 'mock'
      : (env.SKILLHUB_CREDENTIAL_MODE || (assumeRoleTrn ? 'assume-role' : 'static')).toLowerCase();
  if (mode !== 'mock' && !CREDENTIAL_MODES.includes(credentialMode)) {
    throw new Error(`Unsupported SKILLHUB_CREDENTIAL_MODE="${credentialMode}" (expected static|assume-role)`);
  }

  return {
    mode,
    port: Number(env.PORT || env._FAAS_RUNTIME_PORT || 4173),
    host: env.HOST || '127.0.0.1',
    distDir: env.SKILLHUB_DIST || 'dist',
    findSkillBaseUrl: (env.SKILLHUB_FINDSKILL_BASE_URL || 'https://skills.volces.com').replace(/\/+$/, ''),
    cloud: {
      region: env.SKILLHUB_REGION || 'cn-beijing',
      service: env.SKILLHUB_SERVICE || 'agentkit',
      endpoint: env.SKILLHUB_ENDPOINT || DEFAULT_ENDPOINT,
      version: env.SKILLHUB_API_VERSION || '2025-10-30',
      credentialMode,
      accessKey: env.SKILLHUB_ACCESS_KEY || '',
      secretKey: env.SKILLHUB_SECRET_KEY || '',
      sessionToken: env.SKILLHUB_SESSION_TOKEN || '',
      roleTrn: assumeRoleTrn,
      roleSessionName: env.SKILLHUB_ROLE_SESSION_NAME || 'agentkit-skillhub-sample',
    },
  };
}
