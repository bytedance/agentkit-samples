/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
/**
 * Authentication / user-context extension point.
 *
 * This sample has no real authentication. `x-skillhub-user` is an unverified
 * display name and must not be trusted for authorization. The effective role is
 * derived from the server-side SKILLHUB_MODE, and write blocking happens in
 * server/index.mjs, never in the browser.
 *
 * Production forks must plug in enterprise SSO / LDAP / OIDC before exposing
 * cloud read/write modes to untrusted networks. Keep Mock + loopback defaults
 * unless an authenticating gateway protects the deployment.
 */
export function authenticate(req, config) {
  const headerUser = req.headers['x-skillhub-user'];
  const user = typeof headerUser === 'string' && headerUser.trim() ? headerUser.trim() : 'anonymous';
  const role =
    config.mode === 'admin'
      ? 'admin'
      : config.mode === 'readonly'
        ? 'readonly'
        : config.mode === 'mock'
          ? 'mock'
          : 'preview';
  return {
    id: `${role}:${user}`,
    name: user,
    role,
    canWrite: role !== 'readonly',
    canDownload: role !== 'readonly',
  };
}
