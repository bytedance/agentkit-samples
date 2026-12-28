/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import crypto from 'node:crypto';
export class AgentKitError extends Error {
  constructor(message, details = {}) {
    super(message);
    this.name = 'AgentKitError';
    this.action = details.action || '';
    this.status = details.status || 502;
    this.code = details.code || 'AGENTKIT_ERROR';
    this.requestId = details.requestId || '';
  }
}

function encodeRfc3986(value) {
  return encodeURIComponent(value).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);
}

function sha256Hex(value) {
  return crypto.createHash('sha256').update(value).digest('hex');
}

function hmac(key, value) {
  return crypto.createHmac('sha256', key).update(value).digest();
}

function signingKey(secretKey, shortDate, region, service) {
  let key = hmac(Buffer.from(secretKey, 'utf8'), shortDate);
  key = hmac(key, region);
  key = hmac(key, service);
  return hmac(key, 'request');
}

function amzDate(date) {
  return date
    .toISOString()
    .replace(/[-:]/g, '')
    .replace(/\.\d{3}Z$/, 'Z');
}

/**
 * Minimal Volcengine OpenAPI (HMAC-SHA256 V4) client.
 * Supports static AK/SK and STS temporary credentials (X-Security-Token).
 */
export class VolcOpenApiClient {
  constructor({ endpoint, region, service, version, credentials, timeoutMs = 20000 }) {
    this.endpoint = endpoint;
    this.region = region;
    this.service = service;
    this.version = version;
    this.getCredentials = typeof credentials === 'function' ? credentials : async () => credentials;
    this.timeoutMs = timeoutMs;
  }

  async call(action, body = {}) {
    const creds = await this.getCredentials();
    if (!creds?.accessKey || !creds?.secretKey) {
      throw new AgentKitError('未配置可用的云凭证', { action, status: 503, code: 'NO_CREDENTIALS' });
    }
    const url = new URL('/', this.endpoint);
    const query = [
      ['Action', action],
      ['Version', this.version],
    ]
      .map(([k, v]) => [encodeRfc3986(k), encodeRfc3986(v)])
      .sort(([aKey, aVal], [bKey, bVal]) => (aKey === bKey ? aVal.localeCompare(bVal) : aKey.localeCompare(bKey)))
      .map(([k, v]) => `${k}=${v}`)
      .join('&');
    url.search = query;

    const bodyBuffer = Buffer.from(JSON.stringify(body ?? {}), 'utf8');
    const bodyHash = sha256Hex(bodyBuffer);
    const xDate = amzDate(new Date());
    const shortDate = xDate.slice(0, 8);
    const headers = {
      'content-type': 'application/json',
      host: url.host,
      'x-content-sha256': bodyHash,
      'x-date': xDate,
    };
    if (creds.sessionToken) headers['x-security-token'] = creds.sessionToken;
    const signedHeaders = Object.keys(headers).sort();
    const canonicalRequest = [
      'POST',
      '/',
      query,
      `${signedHeaders.map((key) => `${key}:${headers[key]}`).join('\n')}\n`,
      signedHeaders.join(';'),
      bodyHash,
    ].join('\n');
    const scope = `${shortDate}/${this.region}/${this.service}/request`;
    const stringToSign = ['HMAC-SHA256', xDate, scope, sha256Hex(canonicalRequest)].join('\n');
    const signature = crypto
      .createHmac('sha256', signingKey(creds.secretKey, shortDate, this.region, this.service))
      .update(stringToSign)
      .digest('hex');
    headers.Authorization = `HMAC-SHA256 Credential=${creds.accessKey}/${scope}, SignedHeaders=${signedHeaders.join(';')}, Signature=${signature}`;

    let response;
    try {
      response = await fetch(url, {
        method: 'POST',
        headers,
        body: bodyBuffer,
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (error) {
      throw new AgentKitError(`调用 AgentKit.${action} 失败：${error.message}`, {
        action,
        status: 502,
        code: 'NETWORK_ERROR',
      });
    }
    const text = await response.text();
    let parsed = null;
    try {
      parsed = text ? JSON.parse(text) : null;
    } catch {
      throw new AgentKitError(`AgentKit.${action} 返回了无法解析的内容`, {
        action,
        status: 502,
        code: 'BAD_RESPONSE',
      });
    }
    const meta = parsed?.ResponseMetadata || {};
    if (!response.ok || meta.Error) {
      const err = meta.Error || {};
      throw new AgentKitError(err.Message || meta.Message || `AgentKit.${action} HTTP ${response.status}`, {
        action,
        status: response.status >= 400 && response.status < 500 ? response.status : 502,
        code: err.Code || `HTTP_${response.status}`,
        requestId: meta.RequestId || '',
      });
    }
    return parsed?.Result ?? {};
  }
}

/**
 * Credential provider: static AK/SK or STS AssumeRole.
 * AssumeRole credentials are cached and renewed automatically before expiry.
 */
export function createCredentialProvider(cloudConfig) {
  let cached = null;
  let inflight = null;
  const mode = cloudConfig.credentialMode;

  async function load() {
    if (mode === 'static') {
      if (!cloudConfig.accessKey || !cloudConfig.secretKey) {
        throw new AgentKitError('缺少 SKILLHUB_ACCESS_KEY / SKILLHUB_SECRET_KEY', {
          status: 503,
          code: 'NO_CREDENTIALS',
        });
      }
      return {
        accessKey: cloudConfig.accessKey,
        secretKey: cloudConfig.secretKey,
        sessionToken: cloudConfig.sessionToken || '',
        expiresAt: Number.POSITIVE_INFINITY,
      };
    }

    if (mode === 'assume-role') {
      if (!cloudConfig.accessKey || !cloudConfig.secretKey || !cloudConfig.roleTrn) {
        throw new AgentKitError('AssumeRole 需要 SKILLHUB_ACCESS_KEY / SKILLHUB_SECRET_KEY / SKILLHUB_ROLE_TRN', {
          status: 503,
          code: 'NO_CREDENTIALS',
        });
      }
      const sts = new VolcOpenApiClient({
        endpoint:
          cloudConfig.endpoint.replace(/agentkit[^.]*\./, 'sts.') === cloudConfig.endpoint
            ? 'https://sts.cn-beijing.volcengineapi.com'
            : cloudConfig.endpoint.replace(/agentkit[^.]*\./, 'sts.'),
        region: cloudConfig.region,
        service: 'sts',
        version: '2018-01-01',
        credentials: () => ({
          accessKey: cloudConfig.accessKey,
          secretKey: cloudConfig.secretKey,
          sessionToken: cloudConfig.sessionToken,
        }),
      });
      let r;
      try {
        r = await sts.call('AssumeRole', {
          RoleTrn: cloudConfig.roleTrn,
          RoleSessionName: cloudConfig.roleSessionName,
          DurationSeconds: 3600,
        });
      } catch (error) {
        throw new AgentKitError(`AssumeRole 失败：${error.message}`, {
          status: 502,
          code: 'ASSUME_ROLE_ERROR',
        });
      }
      const c = r.Credentials || r.Result?.Credentials || {};
      const expired = c.ExpiredTime || c.Expiration;
      const expiresAt = typeof expired === 'number' ? expired * (expired < 1e12 ? 1000 : 1) : Date.parse(expired || '');
      return {
        accessKey: c.AccessKeyId || c.AccessKey,
        secretKey: c.SecretAccessKey || c.SecretKey,
        sessionToken: c.SessionToken || '',
        expiresAt: Number.isFinite(expiresAt) ? expiresAt : Date.now() + 50 * 60 * 1000,
      };
    }

    throw new AgentKitError(`不支持的凭证模式：${mode}`, { status: 500, code: 'BAD_CREDENTIAL_MODE' });
  }

  return async function getCredentials() {
    const now = Date.now();
    if (cached && cached.expiresAt - now > 5 * 60 * 1000) return cached;
    if (!inflight) {
      inflight = load()
        .then((creds) => {
          cached = creds;
          return creds;
        })
        .finally(() => {
          inflight = null;
        });
    }
    try {
      return await inflight;
    } catch (error) {
      if (cached && cached.expiresAt > now) return cached;
      throw error;
    }
  };
}
