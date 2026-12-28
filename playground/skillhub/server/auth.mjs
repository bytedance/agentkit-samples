/**
 * Authentication / user-context extension point.
 *
 * In production, fork this module to plug in enterprise SSO / LDAP / approval
 * workflows. The rest of the BFF and the Web UI only depend on the returned
 * `{ id, name, role }` shape. Role enforcement for preview/readonly happens in
 * server/index.mjs on the server side, never in the browser.
 */
export function authenticate(req, config) {
  const headerUser = req.headers['x-skillhub-user'];
  const user = typeof headerUser === 'string' && headerUser.trim() ? headerUser.trim() : 'preview-visitor';
  const role = config.mode === 'admin'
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
