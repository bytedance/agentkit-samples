/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { AgentKitError, VolcOpenApiClient, createCredentialProvider } from './agentkit.mjs';
import { authenticate } from './auth.mjs';
import { loadConfig } from './config.mjs';
import { createMockSessions } from './mock-sessions.mjs';
import { sanitizeSecurityReport } from './security-report.mjs';
import { readZip, writeZip } from '../lib/zip.mjs';
import {
  assertFrontmatterFieldTypes,
  formatFrontmatterValue,
  MAX_SKILL_MD,
  parseFrontmatter,
  parseRulePassed,
  validateSkillFiles,
} from '../lib/skill.mjs';
import {
  confirmUpdatedVersion,
  normalizeVersion,
  parseReadableSkillHistory,
  parseSkillHistory,
} from './update-version.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..');

const config = loadConfig();
const mockSession = config.mode === 'mock' ? createMockSessions() : null;
const getCredentials = createCredentialProvider(config.cloud);
const client = new VolcOpenApiClient({
  endpoint: config.cloud.endpoint,
  region: config.cloud.region,
  service: config.cloud.service,
  version: config.cloud.version,
  credentials: getCredentials,
});

const cache = new Map();
async function cached(key, ttlMs, loader, { refresh = false } = {}) {
  const hit = cache.get(key);
  const now = Date.now();
  if (!refresh && hit && hit.expiresAt > now) return hit.value;
  // 写请求失效缓存后，不允许先发出的慢查询把旧列表写回来。
  const entry = { expiresAt: 0 };
  cache.set(key, entry);
  try {
    const value = await loader();
    if (cache.get(key) === entry) cache.set(key, { value, expiresAt: now + ttlMs });
    return value;
  } catch (error) {
    if (cache.get(key) === entry) cache.delete(key);
    throw error;
  }
}

const toMs = (v) => {
  const n = Number(v || 0);
  return Number.isFinite(n) && n ? n * 1000 : 0;
};

const asText = (v, fallback = '') => (typeof v === 'string' ? v : fallback);
const asObject = (v) => (v && typeof v === 'object' && !Array.isArray(v) ? v : {});
const trimText = (v) => (typeof v === 'string' ? v.trim() : '');
const preserveText = (v) => (typeof v === 'string' && v.trim() ? v : '');
const normalizeSpaceIds = (value) => {
  if (!Array.isArray(value)) return [];
  return [...new Set(value.map((item) => trimText(item)).filter(Boolean))];
};
function parseFrontmatterData(skillMd) {
  try {
    const parsed = parseFrontmatter(String(skillMd || ''));
    return parsed && parsed.data && typeof parsed.data === 'object' && !Array.isArray(parsed.data) ? parsed.data : {};
  } catch {
    return {};
  }
}
const finiteNumber = (v, fallback = 0) => {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
};

function mapSkill(item, { forcePublic = false } = {}) {
  const sourceItem = asObject(item);
  const latest = asObject(sourceItem.LatestVersionStatus);
  const rawVersions = Array.isArray(sourceItem.Versions) ? sourceItem.Versions : [];
  const versions = [];
  const seen = new Set();
  for (const rawVersion of rawVersions) {
    const version = normalizeVersion(rawVersion);
    if (version && !seen.has(version)) {
      seen.add(version);
      versions.push(version);
    }
  }
  // 显式 latest（含空串/null）结构非法时标记异常并禁用发布，不能退回旧历史；只有未提供 latest 字段时才相信 Versions 首项。
  const latestStatusProvided = sourceItem.LatestVersionStatus !== undefined && sourceItem.LatestVersionStatus !== null;
  const latestStatusIsObject =
    latestStatusProvided &&
    typeof sourceItem.LatestVersionStatus === 'object' &&
    !Array.isArray(sourceItem.LatestVersionStatus);
  const hasLatestVersionField = latestStatusIsObject && Object.prototype.hasOwnProperty.call(latest, 'Version');
  let latestVersion = '';
  let latestVersionInvalid = false;
  if (latestStatusProvided && !latestStatusIsObject) {
    latestVersionInvalid = true;
  } else if (hasLatestVersionField) {
    const latestRaw = latest.Version;
    if (latestRaw === undefined || latestRaw === null || latestRaw === '') {
      latestVersionInvalid = true;
    } else {
      latestVersion = normalizeVersion(latestRaw);
      if (!latestVersion) latestVersionInvalid = true;
    }
  } else if (rawVersions.length) {
    const firstVersion = normalizeVersion(rawVersions[0]);
    if (firstVersion) latestVersion = firstVersion;
    else latestVersionInvalid = true;
  }
  if (!versions.length && latestVersion) versions.push(latestVersion);
  const sharingInfo = asObject(sourceItem.SharingInfo);
  const sharingSource = asObject(sharingInfo.Source);
  return {
    id: asText(sourceItem.Id),
    name: asText(sourceItem.Name) || '未命名技能',
    description: asText(sourceItem.Description),
    status: asText(sourceItem.Status) || asText(latest.Status) || 'unknown',
    versions,
    latestVersion,
    latestVersionInvalid,
    latestStatus: asText(latest.Status) || asText(sourceItem.Status) || 'unknown',
    updatedAt: toMs(sourceItem.UpdateTimeStamp),
    createdAt: toMs(sourceItem.CreateTimeStamp),
    source: asText(sharingSource.SourceRepo),
    repoUrl: asText(sharingSource.RepoUrl),
    license: asText(sharingInfo.License),
    icon: asText(sharingInfo.Icon),
    isPublic: forcePublic || Boolean(sourceItem.IsPublic),
    project: asText(sourceItem.ProjectName) || 'default',
    digest: asText(latest.Digest),
    versionCount: versions.length,
  };
}

function mapSpaceMember(r) {
  const item = asObject(r);
  const version = normalizeVersion(item.Version);
  return {
    skillId: asText(item.SkillId).trim(),
    skillName: asText(item.SkillName),
    version,
    ...(version ? {} : { versionInvalid: true }),
    description: asText(item.SkillDescription),
    status: asText(item.SkillStatus) || 'running',
    isPublic: Boolean(item.IsPublic),
    icon: asText(item.Icon),
  };
}

function mapSpace(item) {
  const sourceItem = asObject(item);
  let bindingError = '';
  // Relations 缺失/null 暂按契约兼容处理；只有明确出现非数组或异常条目时才标记空间绑定不可用。
  if (sourceItem.Relations !== undefined && sourceItem.Relations !== null && !Array.isArray(sourceItem.Relations)) {
    bindingError = '空间绑定信息异常';
  }
  const relations = Array.isArray(sourceItem.Relations) ? sourceItem.Relations : [];
  const seenSkillIds = new Set();
  const duplicateSkillIds = new Set();
  if (!bindingError) {
    for (const rawRelation of relations) {
      if (!rawRelation || typeof rawRelation !== 'object' || Array.isArray(rawRelation)) {
        bindingError = '绑定信息异常';
        break;
      }
      if (typeof rawRelation.SkillId !== 'string' || !rawRelation.SkillId.trim()) {
        bindingError = '绑定技能信息异常';
        break;
      }
      const skillId = rawRelation.SkillId.trim();
      if (seenSkillIds.has(skillId)) duplicateSkillIds.add(skillId);
      else seenSkillIds.add(skillId);
    }
  }
  const members = relations
    .map(mapSpaceMember)
    .map((member) => (duplicateSkillIds.has(member.skillId) ? { ...member, versionInvalid: true } : member));
  return {
    id: asText(sourceItem.Id).trim(),
    name: asText(sourceItem.Name) || '未命名空间',
    description: asText(sourceItem.Description),
    status: asText(sourceItem.Status) || 'unknown',
    createdAt: toMs(sourceItem.CreateTimeStamp),
    updatedAt: toMs(sourceItem.UpdateTimeStamp),
    project: asText(sourceItem.ProjectName) || 'default',
    skillCount: relations.length,
    members,
    ...(bindingError ? { bindingInvalid: true, bindingError } : {}),
  };
}

function normalizeQuery(value) {
  return String(value || '')
    .trim()
    .toLowerCase();
}

function matchesQuery(skill, q) {
  const needle = normalizeQuery(q);
  if (!needle) return true;
  const haystack = [
    skill.name,
    skill.description,
    skill.id,
    skill.source,
    ...(skill.tags || []),
    ...(skill.customTags || []),
  ]
    .join(' ')
    .toLowerCase();
  return needle.split(/\s+/).every((word) => haystack.includes(word));
}

function mapFindSkill(item) {
  const sourceItem = asObject(item);
  const metadata = asObject(sourceItem.Metadata);
  const latestAt = Date.parse(asText(sourceItem.UpdatedAt) || asText(sourceItem.CreatedAt)) || 0;
  const createdAt = Date.parse(asText(sourceItem.CreatedAt) || asText(sourceItem.UpdatedAt)) || 0;
  return {
    id: asText(sourceItem.Id),
    name: asText(sourceItem.Name) || '未命名技能',
    description: asText(sourceItem.Description) || asText(metadata.DisplayDescription),
    status: 'running',
    versions: [],
    latestVersion: '',
    latestStatus: 'running',
    updatedAt: latestAt,
    createdAt,
    source: asText(sourceItem.SourceRepo) || asText(sourceItem.SourceType) || 'FindSkill',
    repoUrl: '',
    license: '',
    icon: '',
    isPublic: true,
    project: asText(sourceItem.SourceType) || 'FindSkill',
    digest: '',
    versionCount: 0,
    slug: asText(sourceItem.Slug),
    sourceType: asText(sourceItem.SourceType),
    keywords: asText(sourceItem.Keywords),
    downloads: finiteNumber(sourceItem.DownloadCount, 0),
    displayDescription: asText(metadata.DisplayDescription),
  };
}

async function fetchFindSkillJson(url) {
  let response;
  try {
    response = await fetch(url, {
      headers: { accept: 'application/json' },
      signal: AbortSignal.timeout(20000),
    });
  } catch (error) {
    throw Object.assign(new Error(`FindSkill 接口不可达: ${error.message}`), {
      status: 502,
      code: 'FINDSKILL_UNAVAILABLE',
    });
  }
  if (!response.ok) {
    const upstreamStatus = response.status;
    throw Object.assign(new Error(`FindSkill 返回 HTTP ${upstreamStatus}`), {
      status: 502,
      code: 'FINDSKILL_ERROR',
      upstreamStatus,
      retryable: upstreamStatus === 429 || upstreamStatus >= 500,
    });
  }
  let data;
  try {
    data = await response.json();
  } catch {
    throw Object.assign(new Error('FindSkill 返回非 JSON 响应'), { status: 502, code: 'FINDSKILL_BAD_RESPONSE' });
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw Object.assign(new Error('FindSkill 返回非对象响应'), { status: 502, code: 'FINDSKILL_BAD_RESPONSE' });
  }
  const errorObj =
    asObject(data.Error) && Object.keys(asObject(data.Error)).length
      ? asObject(data.Error)
      : asObject(data.error) && Object.keys(asObject(data.error)).length
        ? asObject(data.error)
        : asObject(asObject(data.ResponseMetadata).Error);
  if (errorObj && Object.keys(errorObj).length) {
    const code = asText(errorObj.Code) || asText(errorObj.code);
    const message = asText(errorObj.Message) || asText(errorObj.message) || 'FindSkill 返回错误对象';
    throw Object.assign(new Error(`FindSkill 错误${code ? `（${code}）` : ''}: ${message}`), {
      status: 502,
      code: 'FINDSKILL_ERROR',
      upstreamCode: code,
    });
  }
  // 兼容部分上游在 HTTP 200 里混入错误字段的响应：显式非零 ErrorCode / Code 必须视为错误，
  // 否则 /api/square 会把它当成空列表，无法触发内置数据回退。
  const hasExplicitErrorCode = (value) =>
    value !== undefined && value !== null && String(value).trim() !== '' && String(value).trim() !== '0';
  if (Object.prototype.hasOwnProperty.call(data, 'ErrorCode') && hasExplicitErrorCode(data.ErrorCode)) {
    const code = String(data.ErrorCode);
    const message = asText(data.Message) || asText(data.ErrMsg) || 'FindSkill 返回错误码';
    throw Object.assign(new Error(`FindSkill 错误（${code}）: ${message}`), {
      status: 502,
      code: 'FINDSKILL_ERROR',
      upstreamCode: code,
    });
  }
  if (Object.prototype.hasOwnProperty.call(data, 'Code') && hasExplicitErrorCode(data.Code)) {
    const code = String(data.Code);
    const message = asText(data.Message) || 'FindSkill 返回错误码';
    throw Object.assign(new Error(`FindSkill 错误（${code}）: ${message}`), {
      status: 502,
      code: 'FINDSKILL_ERROR',
      upstreamCode: code,
    });
  }
  if (data.Skills === undefined && data.Total === undefined && data.TotalCount === undefined) {
    const code = asText(data.Code);
    const message = asText(data.Message);
    if (code || message) {
      throw Object.assign(new Error(`FindSkill 错误${code ? `（${code}）` : ''}: ${message || '未知错误'}`), {
        status: 502,
        code: 'FINDSKILL_ERROR',
        upstreamCode: code,
      });
    }
    throw Object.assign(new Error('FindSkill 响应缺少 Skills 字段'), { status: 502, code: 'FINDSKILL_BAD_RESPONSE' });
  }
  return data;
}

async function fetchSquare({ q = '', page = 1, pageSize = 24, refresh = false }) {
  const size = Math.min(Math.max(Number(pageSize) || 24, 1), 48);
  const pageNumber = Math.max(Number(page) || 1, 1);
  const query = String(q || '').trim();
  const key = `square:${query}:${pageNumber}:${size}`;
  const result = await cached(
    key,
    60_000,
    async () => {
      const params = new URLSearchParams({
        query,
        pageNumber: String(pageNumber),
        pageSize: String(size),
      });
      const data = await fetchFindSkillJson(`${config.findSkillBaseUrl}/v1/skills?${params}`);
      if (!Array.isArray(data.Skills)) {
        throw Object.assign(new Error('FindSkill 响应缺少 Skills 数组'), {
          status: 502,
          code: 'FINDSKILL_BAD_RESPONSE',
        });
      }
      const rawSkills = data.Skills;
      const items = rawSkills.filter((s) => !s.Banned).map(mapFindSkill);
      const rawTotal = data.Total !== undefined && data.Total !== null ? data.Total : data.TotalCount;
      const reportedTotal = rawTotal === undefined || rawTotal === null || rawTotal === '' ? NaN : Number(rawTotal);
      const hasReportedTotal = Number.isFinite(reportedTotal) && reportedTotal >= 0;
      const rawCount = rawSkills.length;
      // 过滤 Banned 后当前页可见条数可能少于 pageSize，是否还有下一页必须按上游原始页判断。
      const hasMore = hasReportedTotal ? pageNumber * size < reportedTotal : rawCount >= size;
      // 上游未给总数时，用「前面满页 + 当前页原始条数」作为已确认的下界；
      // 不能凭满页臆测还有下一条（否则 24 条会显示成「至少 25 条」），是否还有更多只看 hasMore。
      // 显式 Total: 0 是上游确认的零条，不能再被当作缺省值回退成前页累计数。
      const total = hasReportedTotal ? reportedTotal : (pageNumber - 1) * size + rawCount;
      return {
        items,
        total,
        totalKnown: hasReportedTotal,
        hasMore,
        rawCount,
        page: pageNumber,
        pageSize: size,
      };
    },
    { refresh },
  );
  return { ...result, allTotal: result.total, fetchedAt: Date.now() };
}

async function fetchFindSkillZip(id) {
  return cached(`square-zip:${id}`, 120_000, async () => {
    let response;
    try {
      response = await fetch(`${config.findSkillBaseUrl}/v1/skills/by-id/${encodeURIComponent(id)}/download`, {
        signal: AbortSignal.timeout(30000),
      });
    } catch (error) {
      throw Object.assign(new Error(`FindSkill 技能包下载失败: ${error.message}`), {
        status: 502,
        code: 'FINDSKILL_UNAVAILABLE',
      });
    }
    if (!response.ok) {
      if (response.status === 404) {
        throw Object.assign(new Error(`FindSkill 技能包不存在（HTTP ${response.status}）`), {
          status: 404,
          code: 'FINDSKILL_NOT_FOUND',
        });
      }
      throw Object.assign(new Error(`FindSkill 技能包下载失败（HTTP ${response.status}）`), {
        status: 502,
        code: 'FINDSKILL_ERROR',
        upstreamStatus: response.status,
        retryable: response.status === 429 || response.status >= 500,
      });
    }
    const buf = Buffer.from(await response.arrayBuffer());
    if (buf.length > 30 * 1024 * 1024) {
      throw Object.assign(new Error('FindSkill 技能包超过 30MB 限制'), { status: 413, code: 'FINDSKILL_TOO_LARGE' });
    }
    if (buf.length < 2 || buf[0] !== 0x50 || buf[1] !== 0x4b) {
      throw Object.assign(new Error('FindSkill 技能包响应不是有效 ZIP'), {
        status: 502,
        code: 'FINDSKILL_BAD_PACKAGE',
      });
    }
    return buf;
  });
}

function extractFindSkillFiles(buf) {
  let files;
  try {
    files = readZip(buf);
  } catch (error) {
    throw Object.assign(new Error(`FindSkill 技能包解析失败: ${error.message}`), {
      status: 502,
      code: 'FINDSKILL_BAD_PACKAGE',
    });
  }
  let skillMdKey = files.has('SKILL.md') ? 'SKILL.md' : '';
  if (!skillMdKey) {
    const candidates = [...files.keys()].filter((k) => k.split('/').length === 2 && k.endsWith('/SKILL.md'));
    if (candidates.length === 1) skillMdKey = candidates[0];
  }
  if (!skillMdKey) {
    const any = [...files.keys()].find((k) => k.endsWith('SKILL.md'));
    if (any) skillMdKey = any;
  }
  if (!skillMdKey)
    throw Object.assign(new Error('FindSkill 技能包中缺少 SKILL.md'), { status: 502, code: 'FINDSKILL_BAD_PACKAGE' });
  let skillMd = '';
  try {
    skillMd = new TextDecoder('utf-8', { fatal: true }).decode(files.get(skillMdKey));
  } catch {
    throw Object.assign(new Error('FindSkill SKILL.md 不是有效的 UTF-8'), {
      status: 502,
      code: 'FINDSKILL_BAD_PACKAGE',
    });
  }
  let meta = {};
  let metaKey = files.has('_meta.json') ? '_meta.json' : '';
  if (!metaKey) {
    const slash = skillMdKey.lastIndexOf('/');
    if (slash >= 0) {
      const sibling = `${skillMdKey.slice(0, slash + 1)}_meta.json`;
      if (files.has(sibling)) metaKey = sibling;
    }
  }
  if (metaKey) {
    try {
      const parsed = JSON.parse(files.get(metaKey).toString('utf8'));
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) meta = parsed;
    } catch {
      meta = {};
    }
  }
  return { files, skillMd, meta };
}

async function fetchFindSkillDetail(id) {
  const zip = await fetchFindSkillZip(id);
  const { files, skillMd, meta } = extractFindSkillFiles(zip);
  const fm = parseFrontmatterData(skillMd);
  const fmField = (key) => trimText(fm[key]);
  const fmDescription = preserveText(fm.description);
  const fmName = fmField('name');
  const fmVersion = fmField('version');
  let listItem = null;
  const lookupQuery = fmName || asText(meta.slug) || id;
  try {
    const data = await fetchFindSkillJson(
      `${config.findSkillBaseUrl}/v1/skills?query=${encodeURIComponent(lookupQuery)}&pageNumber=1&pageSize=20`,
    );
    listItem = (data.Skills || []).find((s) => s.Id === id) || null;
  } catch {
    listItem = null;
  }
  const metaSlug = asText(meta.slug);
  const metaDisplayName = asText(meta.displayName);
  const latestMeta = asObject(meta.latest);
  const base = listItem
    ? mapFindSkill(listItem)
    : {
        id,
        name: fmName || metaSlug || id,
        description: '',
        status: 'running',
        versions: [],
        latestVersion: '',
        latestStatus: 'running',
        updatedAt: finiteNumber(latestMeta.publishedAt, 0),
        createdAt: finiteNumber(latestMeta.publishedAt, 0),
        source: asText(meta.owner) || fmField('author') || fmField('owner') || 'FindSkill',
        repoUrl: '',
        license: '',
        icon: '',
        isPublic: true,
        project: 'FindSkill',
        digest: '',
        versionCount: 0,
        slug: fmName || metaSlug || '',
        sourceType: fmField('category') || '',
        keywords: fmField('category') || '',
        downloads: 0,
        displayDescription: '',
      };
  if (!base.name && fmName) base.name = fmName;
  if (!base.description && fmDescription) base.description = fmDescription;
  if (!base.license && fmField('license')) base.license = fmField('license');
  if (!base.license) base.license = trimText(meta.license);
  if (!base.description && metaDisplayName) base.description = metaDisplayName;
  const version = normalizeVersion(latestMeta.version) || normalizeVersion(fmVersion) || 'latest';
  const publishedAt = finiteNumber(latestMeta.publishedAt, base.updatedAt || 0);
  const history = Array.isArray(meta.history) ? meta.history : [];
  const versionEntries = [];
  const seenVersions = new Set();
  for (const rawEntry of [latestMeta, ...history]) {
    const entry = asObject(rawEntry);
    const entryVersion = normalizeVersion(entry.version);
    if (!entryVersion || seenVersions.has(entryVersion)) continue;
    seenVersions.add(entryVersion);
    const entryPublishedAt = finiteNumber(entry.publishedAt, publishedAt);
    versionEntries.push({
      version: entryVersion,
      status: 'running',
      createdAt: entryPublishedAt,
      updatedAt: entryPublishedAt,
      description: base.description,
      errorMessage: '',
      spaces: [],
    });
  }
  if (!versionEntries.length) {
    versionEntries.push({
      version,
      status: 'running',
      createdAt: publishedAt,
      updatedAt: publishedAt,
      description: base.description,
      errorMessage: '',
      spaces: [],
    });
  }
  const names = [...files.keys()];
  return {
    ...base,
    latestVersion: version,
    versions: versionEntries.map((v) => v.version),
    versionCount: versionEntries.length,
    detailSource: 'square',
    versionsInfo: versionEntries,
    version: {
      version,
      status: 'running',
      skillMd,
      digest: '',
      tosPath: '',
      bucket: '',
      createdAt: publishedAt,
      updatedAt: publishedAt,
      description: base.description,
      errorMessage: '',
    },
    filesCount: names.length,
    spaces: [],
    quality: { ruleResults: [], error: null, unavailable: true },
    security: {
      status: 'unavailable',
      schedulerId: '',
      lastScanTriggeredAt: '',
      report: null,
      canRetry: false,
      blocked: false,
      neverScanned: true,
      error: null,
      unavailable: true,
    },
  };
}

async function fetchFindSkillTotal({ refresh = false } = {}) {
  return cached(
    'square-total',
    5 * 60_000,
    async () => {
      const data = await fetchFindSkillJson(`${config.findSkillBaseUrl}/v1/skills?pageNumber=1&pageSize=1`);
      return Number(data.Total || 0);
    },
    { refresh },
  );
}

async function listAllPages(action, params = {}, { pageSize = 100, maxPages = 1000 } = {}) {
  const items = [];
  let total = 0;
  for (let page = 1; page <= maxPages; page += 1) {
    const r = await client.call(action, { ...params, PageNumber: page, PageSize: pageSize });
    const batch = Array.isArray(r.Items) ? r.Items : [];
    total = Number(r.TotalCount || total || 0);
    items.push(...batch);
    if (!batch.length || batch.length < pageSize) break;
    if (total && items.length >= total) break;
    if (page === maxPages) {
      throw Object.assign(new Error(`${action} 返回条目超过分页上限（${maxPages * pageSize}），拒绝静默截断`), {
        status: 502,
        code: 'LIST_TRUNCATED',
        partialItems: items,
        partialTotal: total || items.length,
        truncated: true,
      });
    }
  }
  return { items, total: total || items.length };
}

async function fetchPrivate({ q, refresh }) {
  const result = await cached(
    'private',
    30_000,
    async () => {
      const r = await listAllPages('ListSkills');
      return {
        total: r.total,
        items: r.items.map((s) => mapSkill(s)),
      };
    },
    { refresh },
  );
  const items = result.items.filter((s) => matchesQuery(s, q));
  return { total: items.length, allTotal: result.total, items, fetchedAt: Date.now() };
}

async function fetchSpaces({ q, refresh }) {
  const result = await cached(
    'spaces',
    30_000,
    async () => {
      const r = await listAllPages('ListSkillSpaces');
      const rawSpaces = Array.isArray(r.items) ? r.items : [];
      const spaceCounts = new Map();
      for (const rawSpace of rawSpaces) {
        const id = asText(asObject(rawSpace).Id);
        if (id) spaceCounts.set(id, (spaceCounts.get(id) || 0) + 1);
      }
      return {
        total: r.total,
        items: rawSpaces.map((rawSpace) => {
          const mapped = mapSpace(rawSpace);
          if (mapped.id && (spaceCounts.get(mapped.id) || 0) > 1) {
            return { ...mapped, bindingInvalid: true, bindingError: '存在重复的空间记录，绑定不明确' };
          }
          return mapped;
        }),
      };
    },
    { refresh },
  );
  const needle = normalizeQuery(q);
  const items = result.items.filter(
    (s) => !needle || `${s.name} ${s.description} ${s.id}`.toLowerCase().includes(needle),
  );
  return { total: items.length, allTotal: result.total, items, fetchedAt: Date.now() };
}

async function listForDetail(promise) {
  try {
    const r = await promise;
    return { items: r.items, total: r.total, truncated: false, error: null };
  } catch (error) {
    if (error.code === 'LIST_TRUNCATED') {
      const partial = Array.isArray(error.partialItems) ? error.partialItems : [];
      return {
        items: partial,
        total: error.partialTotal || partial.length,
        truncated: true,
        error: { code: 'LIST_TRUNCATED', message: error.message },
      };
    }
    return {
      items: [],
      total: 0,
      truncated: false,
      error: { code: error.code || 'LIST_FAILED', message: error.message || '列表读取失败' },
    };
  }
}

async function fetchSkillDetail(id, version) {
  let base;
  let sharing = false;
  try {
    base = await client.call('GetSkill', { Id: id });
  } catch (error) {
    if (error.code !== 'InvalidAction' && !/not consistent with skill type/i.test(error.message || '')) throw error;
    sharing = true;
    base = await client.call('GetSharingSkill', { Id: id });
  }
  // 只读详情隔离历史坏项；显式 latest 合法时即使未出现在 Versions 里也允许读取（列表可能滞后）。
  const history = parseReadableSkillHistory(base);
  if (!history.ok) {
    throw Object.assign(new Error(`技能版本信息结构异常：${history.error}`), {
      status: 502,
      code: 'SKILL_METADATA_INVALID',
    });
  }
  const versions = history.versions;
  const requestedVersion = version ? normalizeVersion(version) : '';
  if (history.latestInvalid && !requestedVersion) {
    throw Object.assign(new Error('无法确定技能最新版本，请使用 --version 显式指定版本后查看或安装'), {
      status: 409,
      code: 'LATEST_VERSION_UNKNOWN',
    });
  }
  if (version && !requestedVersion) {
    throw Object.assign(new Error(`版本不存在: ${version}`), { status: 404, code: 'VERSION_NOT_FOUND' });
  }
  if (
    requestedVersion &&
    versions.length &&
    !versions.includes(requestedVersion) &&
    requestedVersion !== history.latest
  ) {
    throw Object.assign(new Error(`版本不存在: ${requestedVersion}`), { status: 404, code: 'VERSION_NOT_FOUND' });
  }
  const selected = requestedVersion || history.currentVersion || '';

  let [versionRes, versionList, spacesRes, qualityRes, securityRes] = await Promise.all([
    sharing
      ? client.call('GetSharingSkillVersion', { Id: id, ...(selected ? { SkillVersion: selected } : {}) })
      : client.call('GetSkillVersion', { Id: id, ...(selected ? { SkillVersion: selected } : {}) }),
    listForDetail(
      sharing
        ? listAllPages('ListSharingSkillVersions', { Id: id }, { pageSize: 50, maxPages: 1000 })
        : listAllPages('ListSkillVersions', { Id: id }, { pageSize: 50, maxPages: 1000 }),
    ),
    listForDetail(
      sharing
        ? listAllPages('ListSkillSpacesBySharingSkill', { SkillId: id }, { pageSize: 50, maxPages: 1000 })
        : listAllPages('ListSkillSpacesBySkill', { SkillId: id }, { pageSize: 50, maxPages: 1000 }),
    ),
    !sharing && selected
      ? client
          .call('GetSkillQualityCheck', { SkillId: id, SkillVersion: selected, Language: 'zh' })
          .then((res) => ({ ok: true, res }))
          .catch((error) => ({ ok: false, error }))
      : Promise.resolve({ ok: true, res: null, unavailable: sharing }),
    !sharing && selected
      ? client
          .call('GetSkillSecurityScan', { SkillId: id, SkillVersion: selected })
          .then((res) => ({ ok: true, res }))
          .catch((error) => ({ ok: false, error }))
      : Promise.resolve({ ok: true, res: null, shared: sharing }),
  ]);

  const versionData = asObject(versionRes);
  const returnedVersion = normalizeVersion(versionData.Version);
  if (requestedVersion && returnedVersion && returnedVersion !== requestedVersion) {
    throw Object.assign(new Error(`版本不存在: ${requestedVersion}（上游返回 ${returnedVersion}）`), {
      status: 404,
      code: 'VERSION_NOT_FOUND',
    });
  }
  // 未显式指定版本时，如果上游返回的版本与预选版本不一致，质检/安全报告必须按实际上游版本重新读取，
  // 避免把 v2 的内容和 v3 的报告拼在一起。
  if (!sharing && selected && returnedVersion && returnedVersion !== selected) {
    [qualityRes, securityRes] = await Promise.all([
      client
        .call('GetSkillQualityCheck', { SkillId: id, SkillVersion: returnedVersion, Language: 'zh' })
        .then((res) => ({ ok: true, res }))
        .catch((error) => ({ ok: false, error })),
      client
        .call('GetSkillSecurityScan', { SkillId: id, SkillVersion: returnedVersion })
        .then((res) => ({ ok: true, res }))
        .catch((error) => ({ ok: false, error })),
    ]);
  }

  let quality;
  if (sharing) {
    quality = { ruleResults: [], error: null, unavailable: true };
  } else if (!selected) {
    quality = { ruleResults: [], error: { code: 'NO_VERSION', message: '缺少可检查的版本' }, unavailable: false };
  } else if (!qualityRes.ok) {
    quality = {
      ruleResults: [],
      error: {
        code: qualityRes.error?.code || 'CHECK_UNAVAILABLE',
        message: qualityRes.error?.message || '质量检查请求失败',
      },
      unavailable: false,
    };
  } else {
    const raw = asObject(qualityRes.res);
    const rawError = raw.Error;
    const rawRules = raw.RuleResults;
    if (rawError) {
      const errorObj = asObject(rawError);
      quality = {
        ruleResults: [],
        error: {
          code: asText(errorObj.Code) || asText(errorObj.code) || 'CHECK_FAILED',
          message: asText(errorObj.Message) || asText(errorObj.message) || '质量检查返回错误',
        },
        unavailable: false,
      };
    } else if (!Array.isArray(rawRules) || rawRules.length === 0) {
      quality = {
        ruleResults: [],
        error: {
          code: rawRules === undefined ? 'CHECK_INVALID_RESPONSE' : 'CHECK_EMPTY',
          message: rawRules === undefined ? '质量检查返回了无效响应' : '质量检查未返回规则结果',
        },
        unavailable: false,
      };
    } else {
      quality = {
        ruleResults: rawRules.map((rule, index) => {
          const item = asObject(rule);
          const diagnostics = Array.isArray(item.Diagnostics) ? item.Diagnostics : [];
          return {
            name: asText(item.Name) || `rule-${index + 1}`,
            priority: asText(item.Priority),
            group: asText(item.Group),
            passed: parseRulePassed(item.Passed),
            description: asText(item.Description),
            suggestion: asText(item.Suggestion),
            diagnostics: diagnostics.map((diagnostic) => {
              const d = asObject(diagnostic);
              const range = asObject(d.Range);
              const hasRange = d.Range && typeof d.Range === 'object' && !Array.isArray(d.Range);
              return {
                filename: asText(d.Filename),
                range: hasRange
                  ? {
                      start:
                        Number.isFinite(Number(range.Start ?? range.start)) &&
                        range.Start !== null &&
                        range.Start !== undefined
                          ? Number(range.Start ?? range.start)
                          : Number.isFinite(Number(range.start))
                            ? Number(range.start)
                            : null,
                      end:
                        Number.isFinite(Number(range.End ?? range.end)) && range.End !== null && range.End !== undefined
                          ? Number(range.End ?? range.end)
                          : Number.isFinite(Number(range.end))
                            ? Number(range.end)
                            : null,
                    }
                  : null,
              };
            }),
          };
        }),
        error: null,
        unavailable: false,
      };
    }
  }

  let security;
  if (sharing) {
    security = {
      status: 'unavailable',
      schedulerId: '',
      lastScanTriggeredAt: '',
      report: null,
      canRetry: false,
      blocked: false,
      neverScanned: true,
      error: null,
      unavailable: true,
    };
  } else if (!selected) {
    security = {
      status: 'unknown',
      schedulerId: '',
      lastScanTriggeredAt: '',
      report: null,
      canRetry: false,
      blocked: false,
      neverScanned: false,
      error: { code: 'NO_VERSION', message: '缺少可扫描的版本' },
      unavailable: false,
    };
  } else if (!securityRes.ok) {
    security = {
      status: 'unknown',
      schedulerId: '',
      lastScanTriggeredAt: '',
      report: null,
      canRetry: false,
      blocked: false,
      neverScanned: false,
      error: {
        code: securityRes.error?.code || 'SCAN_UNAVAILABLE',
        message: securityRes.error?.message || '安全扫描状态读取失败',
      },
      unavailable: false,
    };
  } else {
    const secRes = asObject(securityRes.res);
    const parsedReport = sanitizeSecurityReport(secRes);
    security = {
      status: asText(secRes.Status) || 'never_scanned',
      schedulerId: asText(secRes.SchedulerId),
      lastScanTriggeredAt: asText(secRes.LastScanTriggeredAt),
      report: parsedReport.report,
      canRetry: Boolean(secRes.CanRetry),
      blocked: Boolean(secRes.Blocked),
      neverScanned: Boolean(secRes.NeverScanned),
      error: parsedReport.error,
      unavailable: false,
    };
  }

  const versionsInfo = [];
  for (const rawItem of Array.isArray(versionList.items) ? versionList.items : []) {
    const v = asObject(rawItem);
    const itemVersion = normalizeVersion(v.Version);
    if (!itemVersion) continue;
    const relations = Array.isArray(v.Relations) ? v.Relations : [];
    versionsInfo.push({
      version: itemVersion,
      status: asText(v.Status) || 'unknown',
      createdAt: toMs(v.CreateTimeStamp),
      updatedAt: toMs(v.UpdateTimeStamp),
      description: asText(v.Description),
      errorMessage: asText(v.ErrorMessage),
      spaces: relations.map((rawRelation) => {
        const r = asObject(rawRelation);
        return {
          spaceId: asText(r.SkillSpaceId).trim(),
          spaceName: asText(r.SkillSpaceName),
          version: normalizeVersion(r.Version) || itemVersion,
        };
      }),
    });
  }
  const detailVersion = normalizeVersion(versionData.Version) || selected;
  return {
    ...mapSkill({
      ...asObject(base),
      Versions: history.versions,
      LatestVersionStatus: { Version: detailVersion, Status: asText(versionData.Status) },
    }),
    detailSource: sharing ? 'square' : 'private',
    versionsInfo,
    versionsTruncated: Boolean(versionList.truncated),
    versionsListError: versionList.error || null,
    spacesTruncated: Boolean(spacesRes.truncated),
    spacesListError: spacesRes.error || null,
    version: {
      version: detailVersion,
      status: asText(versionData.Status) || 'unknown',
      skillMd: asText(versionData.SkillMd),
      digest: asText(versionData.Digest),
      tosPath: asText(versionData.TosPath),
      bucket: asText(versionData.BucketName),
      createdAt: toMs(versionData.CreateTimeStamp),
      updatedAt: toMs(versionData.UpdateTimeStamp),
      description: asText(versionData.Description),
      errorMessage: asText(versionData.ErrorMessage),
    },
    spaces: (Array.isArray(spacesRes.items) ? spacesRes.items : []).map((rawSpace) => {
      const r = asObject(rawSpace);
      return {
        spaceId: asText(r.SkillSpaceId).trim(),
        spaceName: asText(r.SkillSpaceName),
        spaceDescription: asText(r.SkillSpaceDescription),
        version: normalizeVersion(r.Version) || selected,
      };
    }),
    quality,
    security,
  };
}

async function fetchSpaceDetail(id) {
  const [spaceRes, skillsRes] = await Promise.all([
    client.call('GetSkillSpace', { Id: id }),
    listAllPages('ListSkillsBySkillSpace', { SkillSpaceId: id }),
  ]);
  const relations = Array.isArray(skillsRes.items) ? skillsRes.items : [];
  // 复用 mapSpace 计算的 members，保留重复绑定等 versionInvalid 标记。
  return mapSpace({ ...asObject(spaceRes), Relations: relations });
}

const MAX_SKILL_PACKAGE_BYTES = 20 * 1024 * 1024;

function httpBadRequest(code, message) {
  return Object.assign(new Error(message), { status: 400, code });
}

function locateSkillMd(files) {
  if (files.has('SKILL.md')) return 'SKILL.md';
  const topLevel = [...files.keys()].filter((k) => k.split('/').length === 2 && k.endsWith('/SKILL.md'));
  if (topLevel.length === 1) return topLevel[0];
  const any = [...files.keys()].find((k) => k.endsWith('/SKILL.md'));
  if (any) return any;
  throw httpBadRequest('NO_SKILL_MD', '技能包中缺少 SKILL.md');
}

function validateRawFrontmatterTypes(skillMd) {
  const rawText = String(skillMd || '');
  if (Buffer.byteLength(rawText, 'utf8') > MAX_SKILL_MD) {
    throw httpBadRequest('LIMIT', 'SKILL.md 超过 1MB 限制');
  }
  let parsed;
  try {
    parsed = parseFrontmatter(rawText);
  } catch (error) {
    throw httpBadRequest(error.code || 'BAD_SKILL_MD', error.message || 'SKILL.md frontmatter 解析失败');
  }
  try {
    assertFrontmatterFieldTypes(parsed.data);
  } catch (error) {
    throw httpBadRequest(error.code || 'BAD_FRONTMATTER', error.message || 'frontmatter 字段类型非法');
  }
}

function rewriteSkillMdMetadata(skillMd, { name, description }) {
  const normalized = String(skillMd ?? '')
    .replace(/^\ufeff/, '')
    .replace(/\r\n?/g, '\n');
  const allLines = normalized.split('\n');
  if (!/^---[ \t]*(?:#.*)?$/.test(allLines[0] || '')) {
    throw httpBadRequest('BAD_SKILL_MD', 'SKILL.md 必须以 --- frontmatter 开头');
  }
  let closeIndex = -1;
  for (let i = 1; i < allLines.length; i += 1) {
    if (/^---[ \t]*(?:#.*)?$/.test(allLines[i])) {
      closeIndex = i;
      break;
    }
  }
  if (closeIndex < 0) throw httpBadRequest('BAD_SKILL_MD', 'SKILL.md frontmatter 缺少结束 ---');
  let lines = allLines.slice(1, closeIndex);
  const body = allLines.slice(closeIndex + 1).join('\n');
  const findFieldRange = (key) => {
    const re = new RegExp(`^${key}:`);
    const index = lines.findIndex((item) => re.test(item));
    if (index < 0) return null;
    let end = index + 1;
    while (end < lines.length) {
      const next = lines[end];
      if (next.trim() === '') {
        let j = end + 1;
        while (j < lines.length && lines[j].trim() === '') j += 1;
        if (j < lines.length && /^[ \t]/.test(lines[j])) {
          end = j;
          continue;
        }
        break;
      }
      if (/^[ \t]/.test(next)) {
        end += 1;
        continue;
      }
      break;
    }
    return { index, end };
  };
  const setField = (key, value) => {
    if (value === undefined || value === null || String(value).trim() === '') return;
    const line = `${key}: ${formatFrontmatterValue(value)}`;
    const range = findFieldRange(key);
    if (range) lines.splice(range.index, range.end - range.index, line);
    else lines.push(line);
  };
  setField('name', name);
  setField('description', description);
  return `---\n${lines.join('\n')}\n---\n${body}`;
}

function validateTosUrl(raw) {
  const url = String(raw || '').trim();
  if (!url) throw httpBadRequest('TOS_URL_REQUIRED', '缺少 TOS 地址');
  if (!/^(tos:\/\/|https:\/\/)\S+/.test(url)) {
    throw httpBadRequest('BAD_TOS_URL', 'TOS 地址必须以 tos:// 或 https:// 开头');
  }
  return url;
}

function validateCloudSkillName(name) {
  const n = String(name || '').trim();
  if (!n) throw httpBadRequest('SKILL_NAME_REQUIRED', '技能名称不能为空');
  if (!/^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/.test(n) || n === 'agentkit') {
    throw httpBadRequest('BAD_SKILL_NAME', '技能名称需为 1-64 位小写字母、数字或连字符，且不能为保留字 agentkit');
  }
  return n;
}

function sanitizeCloudSkillName(raw, fallback = 'imported-skill') {
  const candidate = String(raw || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
    .replace(/-+$/g, '');
  if (candidate && candidate !== 'agentkit') return candidate;
  return fallback;
}

function decodeSkillZipBase64(raw) {
  if (typeof raw !== 'string' || !raw.trim()) throw httpBadRequest('ZIP_REQUIRED', '缺少 ZIP 文件内容');
  const cleaned = raw.replace(/^data:[^;]+;base64,/, '');
  const buf = Buffer.from(cleaned, 'base64');
  if (!buf.length) throw httpBadRequest('BAD_ZIP', 'ZIP 文件为空或 Base64 无效');
  if (buf.length > MAX_SKILL_PACKAGE_BYTES) {
    throw Object.assign(new Error('技能 ZIP 包不能超过 20 MB'), { status: 413, code: 'SKILL_PACKAGE_TOO_LARGE' });
  }
  return buf;
}

function validateSkillMap(files) {
  try {
    return validateSkillFiles(files);
  } catch (error) {
    throw httpBadRequest(error.code || 'BAD_SKILL_PACKAGE', error.message || '技能包校验失败');
  }
}

function buildSkillPackageFromZip(zipBuffer, { name, description } = {}) {
  let files;
  try {
    files = readZip(zipBuffer);
  } catch (error) {
    throw httpBadRequest(error.code || 'BAD_ZIP', error.message || 'ZIP 解析失败');
  }
  const skillMdKey = locateSkillMd(files);
  validateSkillMap(files);
  const currentMd = new TextDecoder('utf-8', { fatal: true }).decode(files.get(skillMdKey));
  const nextMd = rewriteSkillMdMetadata(currentMd, { name, description });
  files.set(skillMdKey, Buffer.from(nextMd, 'utf8'));
  validateSkillMap(files);
  return writeZip(files);
}

function buildSkillPackageFromWrite(skillMd, { name, description } = {}) {
  if (!String(skillMd || '').trim()) throw httpBadRequest('SKILL_MD_REQUIRED', 'SKILL.md 内容不能为空');
  validateRawFrontmatterTypes(skillMd);
  const nextMd = rewriteSkillMdMetadata(skillMd, { name, description });
  const files = new Map([['SKILL.md', Buffer.from(nextMd, 'utf8')]]);
  validateSkillMap(files);
  return writeZip(files);
}

async function uploadSkillZipToTos({ name, projectName, zipBuffer }) {
  const temp = await client.call('GenTempTosObjectUrl', {
    SkillName: name,
    ProjectName: projectName || 'default',
  });
  if (!temp.SignedUrl || !temp.TosUrl) {
    throw Object.assign(new Error('未获取到 TOS 临时上传地址'), { status: 502, code: 'TOS_SIGN_FAILED' });
  }
  let uploaded;
  try {
    uploaded = await fetch(temp.SignedUrl, {
      method: 'PUT',
      headers: { 'content-type': 'application/zip' },
      body: zipBuffer,
      signal: AbortSignal.timeout(60000),
    });
  } catch (error) {
    throw Object.assign(new Error(`上传技能包到 TOS 失败: ${error.message}`), {
      status: 502,
      code: 'TOS_UPLOAD_FAILED',
    });
  }
  if (!uploaded.ok) {
    throw Object.assign(new Error(`上传技能包到 TOS 失败（HTTP ${uploaded.status}）`), {
      status: 502,
      code: 'TOS_UPLOAD_FAILED',
    });
  }
  return temp.TosUrl;
}

async function fetchSkillPackageZip(id, version) {
  const dl = await client.call('GenDownloadUrl', { SkillId: id, SkillVersion: version });
  const signedUrl = dl.SignedUrl || dl.signedUrl || dl.url;
  if (!signedUrl)
    throw Object.assign(new Error('未获取到技能包下载地址'), { status: 502, code: 'DOWNLOAD_URL_FAILED' });
  let response;
  try {
    response = await fetch(signedUrl, { signal: AbortSignal.timeout(30000) });
  } catch (error) {
    throw Object.assign(new Error(`下载当前技能包失败: ${error.message}`), {
      status: 502,
      code: 'SKILL_PACKAGE_DOWNLOAD_FAILED',
    });
  }
  if (!response.ok) {
    throw Object.assign(new Error(`下载当前技能包失败（HTTP ${response.status}）`), {
      status: 502,
      code: 'SKILL_PACKAGE_DOWNLOAD_FAILED',
    });
  }
  const buf = Buffer.from(await response.arrayBuffer());
  if (buf.length > MAX_SKILL_PACKAGE_BYTES) {
    throw Object.assign(new Error('技能包超过 20 MB 限制'), { status: 413, code: 'SKILL_PACKAGE_TOO_LARGE' });
  }
  return buf;
}

const READ_ROUTES = [
  ['GET', /^\/api\/health$/],
  ['GET', /^\/api\/meta$/],
  ['GET', /^\/api\/square$/],
  ['GET', /^\/api\/square\/[^/]+$/],
  ['GET', /^\/api\/square\/[^/]+\/package$/],
  ['GET', /^\/api\/skills$/],
  ['GET', /^\/api\/skills\/[^/]+$/],
  ['GET', /^\/api\/spaces$/],
  ['GET', /^\/api\/spaces\/[^/]+$/],
];

function isAllowedRead(method, pathname) {
  return READ_ROUTES.some(([m, re]) => m === method && re.test(pathname));
}

// 写请求可能在异步读取 ZIP / 上传对象存储后等待较久，真正调用上游写入前要再次核实权限。
function rejectIfWriteBlocked(res, user) {
  if (config.mode === 'readonly') {
    sendError(res, 403, 'READONLY_MODE_BLOCKED', '当前为只读模式，暂不支持写入操作。', {
      mode: config.mode,
      role: user.role,
    });
    return true;
  }
  if (user.role === 'readonly') {
    sendError(res, 403, 'READONLY_MODE_BLOCKED', '当前账号只有只读权限，暂不支持写入操作。', {
      mode: config.mode,
      role: user.role,
    });
    return true;
  }
  return false;
}

function sendJson(res, status, payload, extraHeaders = {}) {
  const body = Buffer.from(JSON.stringify(payload), 'utf8');
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': body.length,
    'cache-control': 'no-store',
    'x-skillhub-mode': config.mode,
    ...extraHeaders,
  });
  res.end(body);
}

function sendError(res, status, code, message, extra = {}) {
  sendJson(res, status, { error: { code, message, ...extra } });
}

async function readJsonBody(req, limit = 2 * 1024 * 1024) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > limit) throw Object.assign(new Error('请求体过大'), { status: 413, code: 'BODY_TOO_LARGE' });
    chunks.push(chunk);
  }
  if (!chunks.length) return {};
  let parsed;
  try {
    parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    throw Object.assign(new Error('JSON 格式无效'), { status: 400, code: 'BAD_JSON' });
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw Object.assign(new Error('请求体必须是 JSON 对象'), { status: 400, code: 'BAD_REQUEST' });
  }
  return parsed;
}

async function handleMockApi(req, res, url, user, mockStore) {
  const { pathname, searchParams } = url;
  const method = req.method || 'GET';

  if (method === 'GET' && pathname === '/api/meta') {
    const data = mockStore.meta();
    let square = data.stats.square;
    let squareFallback = false;
    try {
      square = await fetchFindSkillTotal({ refresh: searchParams.get('refresh') === '1' });
    } catch {
      // 公共 FindSkill 不可达时保留内置演示广场，保证免登录演示仍可打开。
      squareFallback = true;
    }
    return sendJson(res, 200, {
      mode: 'mock',
      role: user.role,
      accountId: 'mock-demo',
      credentialMode: 'mock',
      region: 'local',
      service: 'mock',
      stats: { ...data.stats, square },
      squareFallback,
      fetchedAt: Date.now(),
    });
  }

  if (method === 'GET' && pathname === '/api/square') {
    const params = {
      q: searchParams.get('q') || '',
      page: Number(searchParams.get('page') || 1),
      pageSize: Number(searchParams.get('pageSize') || 24),
      refresh: searchParams.get('refresh') === '1',
    };
    try {
      return sendJson(res, 200, { ...(await fetchSquare(params)), fallback: false });
    } catch {
      // 无外网或 FindSkill 暂不可用时回退内置演示数据。
      return sendJson(res, 200, { ...mockStore.fetchSquare(params), fallback: true });
    }
  }

  const squarePackageMatch = pathname.match(/^\/api\/square\/([^/]+)\/package$/);
  if (method === 'GET' && squarePackageMatch) {
    const id = decodeURIComponent(squarePackageMatch[1]);
    const requestedVersion = searchParams.get('version') || '';
    const builtIn = mockStore.hasSquareSkill(id);
    let currentVersion = 'latest';
    if (builtIn) {
      const detail = mockStore.fetchSquareDetail(id);
      currentVersion = detail.version?.version || detail.latestVersion || 'latest';
    } else if (requestedVersion && requestedVersion !== 'latest') {
      const detail = await fetchFindSkillDetail(id);
      currentVersion = detail.version?.version || detail.latestVersion || 'latest';
    }
    if (requestedVersion && requestedVersion !== 'latest' && requestedVersion !== currentVersion) {
      return sendError(
        res,
        404,
        'VERSION_NOT_FOUND',
        `广场技能仅支持当前版本 ${currentVersion}，历史版本 ${requestedVersion} 暂不支持按版本下载`,
      );
    }
    const zip = builtIn ? mockStore.fetchSquarePackage(id) : await fetchFindSkillZip(id);
    res.writeHead(200, {
      'content-type': 'application/zip',
      'content-length': zip.length,
      'content-disposition': `attachment; filename="${id}.zip"`,
      'cache-control': 'no-store',
      'x-skillhub-mode': 'mock',
    });
    return res.end(zip);
  }

  const squareMatch = pathname.match(/^\/api\/square\/([^/]+)$/);
  if (method === 'GET' && squareMatch) {
    const id = decodeURIComponent(squareMatch[1]);
    const data = mockStore.hasSquareSkill(id) ? mockStore.fetchSquareDetail(id) : await fetchFindSkillDetail(id);
    const requestedVersion = searchParams.get('version') || '';
    const currentVersion = data.version?.version || data.latestVersion || 'latest';
    if (requestedVersion && requestedVersion !== 'latest' && requestedVersion !== currentVersion) {
      return sendError(
        res,
        404,
        'VERSION_NOT_FOUND',
        `广场技能仅支持当前版本 ${currentVersion}，历史版本 ${requestedVersion} 暂不支持按版本查看`,
      );
    }
    return sendJson(res, 200, data);
  }

  if (method === 'GET' && pathname === '/api/skills') {
    return sendJson(res, 200, mockStore.fetchPrivate({ q: searchParams.get('q') || '' }));
  }

  const skillMatch = pathname.match(/^\/api\/skills\/([^/]+)$/);
  if (method === 'GET' && skillMatch) {
    const id = decodeURIComponent(skillMatch[1]);
    return sendJson(res, 200, mockStore.fetchSkillDetail(id, searchParams.get('version') || ''));
  }

  if (method === 'GET' && pathname === '/api/spaces') {
    return sendJson(res, 200, mockStore.fetchSpaces({ q: searchParams.get('q') || '' }));
  }

  const spaceMatch = pathname.match(/^\/api\/spaces\/([^/]+)$/);
  if (method === 'GET' && spaceMatch) {
    return sendJson(res, 200, mockStore.fetchSpaceDetail(decodeURIComponent(spaceMatch[1])));
  }

  if (method === 'POST' && pathname === '/api/publish') {
    const body = await readJsonBody(req);
    if (rejectIfWriteBlocked(res, user)) return;
    return sendJson(res, 200, { receipts: mockStore.publish(body) });
  }
  if (method === 'POST' && /^\/api\/skills\/[^/]+\/security\/retry$/.test(pathname)) {
    const id = decodeURIComponent(pathname.split('/')[3]);
    const body = await readJsonBody(req);
    if (rejectIfWriteBlocked(res, user)) return;
    if (!body.version) return sendError(res, 400, 'BAD_REQUEST', '缺少 version');
    return sendJson(res, 200, mockStore.retrySecurity(id, body.version));
  }

  if (method === 'POST' && pathname === '/api/skills') {
    const body = await readJsonBody(req, 30 * 1024 * 1024);
    if (rejectIfWriteBlocked(res, user)) return;
    if (body.squareId && !mockStore.hasSquareSkill(String(body.squareId))) {
      const squareId = String(body.squareId);
      const zip = await fetchFindSkillZip(squareId);
      const extracted = extractFindSkillFiles(zip);
      const fm = parseFrontmatterData(extracted.skillMd);
      const fmName = trimText(fm.name);
      const fmDesc = preserveText(fm.description);
      const fmLicense = trimText(fm.license);
      const name = String(body.name || '').trim() || fmName || asText(extracted.meta.slug) || squareId;
      const description = preserveText(body.description) || fmDesc || asText(extracted.meta.displayName) || name;
      const license = fmLicense || trimText(extracted.meta.license);
      const result = mockStore.importSquarePackage({
        squareId,
        name,
        description,
        files: extracted.files,
        skillMd: extracted.skillMd,
        license,
        projectName: String(body.projectName || '').trim() || 'default',
        skillSpaces: normalizeSpaceIds(body.skillSpaces),
      });
      return sendJson(res, 200, {
        ...result,
        id: result.Id || result.IdempotentId || '',
        name: result.name,
        description: result.description,
      });
    }
    const result = mockStore.createSkill(body);
    return sendJson(res, 200, {
      ...result,
      id: result.Id || result.IdempotentId || '',
      name: result.name,
      description: result.description,
    });
  }

  const skillVersionsMatch = pathname.match(/^\/api\/skills\/([^/]+)\/versions$/);
  if (method === 'POST' && skillVersionsMatch) {
    const id = decodeURIComponent(skillVersionsMatch[1]);
    const body = await readJsonBody(req, 30 * 1024 * 1024);
    if (rejectIfWriteBlocked(res, user)) return;
    return sendJson(res, 200, mockStore.updateSkill(id, body));
  }

  if (method === 'GET' && /^\/api\/download\/[^/]+\/[^/]+$/.test(pathname)) {
    const [, , , id, version] = pathname.split('/');
    const proto = req.headers['x-forwarded-proto'] || 'http';
    const origin = `${proto}://${req.headers.host || 'localhost'}`;
    return sendJson(res, 200, mockStore.downloadUrl(decodeURIComponent(id), decodeURIComponent(version), origin));
  }

  const mockPackageMatch = pathname.match(/^\/api\/mock\/package\/([^/]+)\/([^/]+)$/);
  if (method === 'GET' && mockPackageMatch) {
    const id = decodeURIComponent(mockPackageMatch[1]);
    const version = decodeURIComponent(mockPackageMatch[2]);
    const zip = mockStore.fetchPrivatePackage(id, version);
    res.writeHead(200, {
      'content-type': 'application/zip',
      'content-length': zip.length,
      'content-disposition': `attachment; filename="${id}-${version}.zip"`,
      'cache-control': 'no-store',
      'x-skillhub-mode': 'mock',
    });
    return res.end(zip);
  }

  return sendError(res, 404, 'NOT_FOUND', '接口不存在');
}

let publishChain = Promise.resolve();
function serializePublish(task) {
  const run = publishChain.then(task, task);
  publishChain = run.catch(() => {});
  return run;
}

const INVALID_BINDING = '__SKILLHUB_INVALID_BINDING__';

async function readCurrentBindings() {
  const currentSpaces = await listAllPages('ListSkillSpaces');
  const bindings = new Map();
  const invalidBindings = new Map();
  const invalidSpaceReasons = new Map();
  const spaceIds = new Set();
  const rawSpaces = Array.isArray(currentSpaces.items) ? currentSpaces.items : [];
  const spaceRecordCounts = new Map();
  for (const rawSpace of rawSpaces) {
    const sp = asObject(rawSpace);
    const spaceId = asText(sp.Id).trim();
    if (!spaceId) continue;
    spaceRecordCounts.set(spaceId, (spaceRecordCounts.get(spaceId) || 0) + 1);
  }
  for (const rawSpace of rawSpaces) {
    if (!rawSpace || typeof rawSpace !== 'object' || Array.isArray(rawSpace)) continue;
    const sp = rawSpace;
    const spaceId = asText(sp.Id).trim();
    if (!spaceId) continue;
    spaceIds.add(spaceId);
    if (spaceRecordCounts.get(spaceId) > 1) {
      invalidSpaceReasons.set(spaceId, '存在重复的空间记录，绑定不明确');
    }
    // Relations 为对象等非数组结构时，不能当成空绑定继续发布。
    if (sp.Relations !== undefined && sp.Relations !== null && !Array.isArray(sp.Relations)) {
      invalidSpaceReasons.set(spaceId, '空间绑定信息异常');
      continue;
    }
    const seen = new Set();
    for (const rawRelation of Array.isArray(sp.Relations) ? sp.Relations : []) {
      if (!rawRelation || typeof rawRelation !== 'object' || Array.isArray(rawRelation)) {
        invalidSpaceReasons.set(spaceId, '绑定信息异常');
        continue;
      }
      const relation = rawRelation;
      if (typeof relation.SkillId !== 'string' || !relation.SkillId.trim()) {
        invalidSpaceReasons.set(spaceId, '绑定技能信息异常');
        continue;
      }
      const skillId = relation.SkillId.trim();
      const key = `${spaceId}\u0000${skillId}`;
      if (seen.has(key)) {
        bindings.set(key, INVALID_BINDING);
        invalidBindings.set(key, '存在重复的技能绑定关联，版本不明确');
        continue;
      }
      seen.add(key);
      const version = normalizeVersion(relation.Version);
      if (!version) {
        bindings.set(key, INVALID_BINDING);
        invalidBindings.set(key, '绑定版本结构异常');
        continue;
      }
      bindings.set(key, version);
    }
  }
  return { bindings, spaceIds, invalidBindings, invalidSpaceReasons };
}

async function readLatestSkillVersion(skillId) {
  const skill = await client.call('GetSkill', { Id: skillId });
  const history = parseSkillHistory(skill);
  if (!history.ok) {
    throw Object.assign(new Error(`技能版本信息结构异常：${history.error}`), {
      status: 502,
      code: 'SKILL_METADATA_INVALID',
    });
  }
  if (!history.currentVersion) {
    throw Object.assign(new Error('技能没有可发布的版本'), { status: 422, code: 'NO_VERSION' });
  }
  return history.currentVersion;
}

function parsePublishPairs(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body) || !Array.isArray(body.pairs)) {
    return { error: '发布请求必须提供 pairs 数组并逐项携带 expectedVersion（不再接受 skills+spaces 结构）' };
  }
  const invalidReceipts = [];
  const valid = [];
  let order = 0;
  for (const raw of body.pairs) {
    const rawSkillId = asText(raw?.skillId).trim();
    const rawSpaceId = asText(raw?.spaceId).trim();
    const rawVersion = typeof raw?.version === 'string' ? raw.version.trim() : '';
    const version = normalizeVersion(raw?.version);
    const isObject = Boolean(raw) && typeof raw === 'object' && !Array.isArray(raw);
    const hasExpected = isObject && Object.prototype.hasOwnProperty.call(raw, 'expectedVersion');
    let expectedVersion = null;
    let expectedInvalid = false;
    if (!hasExpected) {
      expectedInvalid = true;
    } else if (raw.expectedVersion === null) {
      expectedVersion = null;
    } else if (typeof raw.expectedVersion !== 'string') {
      expectedInvalid = true;
    } else {
      const trimmed = raw.expectedVersion.trim();
      if (!trimmed) expectedInvalid = true;
      else {
        const normalized = normalizeVersion(trimmed);
        if (!normalized) expectedInvalid = true;
        else expectedVersion = normalized;
      }
    }
    if (!rawSkillId || !version || !rawSpaceId || expectedInvalid) {
      let message = '缺少技能或目标空间，未发布';
      if (rawSkillId && rawSpaceId) {
        if (!version) message = '版本号结构非法，未发布';
        else if (!hasExpected) message = '缺少 expectedVersion 绑定信息，未发布';
        else message = '期望绑定版本结构非法，未发布';
      }
      invalidReceipts.push({
        order: order++,
        spaceId: rawSpaceId,
        skillId: rawSkillId,
        version: rawVersion,
        status: 'failed',
        message,
      });
      continue;
    }
    valid.push({
      skillId: rawSkillId,
      version,
      spaceId: rawSpaceId,
      order: order++,
      expectedVersion,
    });
  }

  // 同一「技能 × 空间」只允许出现一个目标版本/期望绑定；冲突时全部拒绝，结果不依赖请求顺序。
  const grouped = new Map();
  for (const pair of valid) {
    const key = `${pair.spaceId}\u0000${pair.skillId}`;
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(pair);
  }
  const pairs = [];
  for (const group of grouped.values()) {
    if (group.length === 1) {
      pairs.push(group[0]);
      continue;
    }
    const signatures = new Set(group.map((pair) => JSON.stringify([pair.version, pair.expectedVersion])));
    if (signatures.size === 1) {
      pairs.push(group[0]);
      continue;
    }
    for (const pair of group) {
      invalidReceipts.push({
        order: pair.order,
        spaceId: pair.spaceId,
        skillId: pair.skillId,
        version: pair.version,
        status: 'failed',
        message: '同一技能与空间在请求中重复且目标版本或期望绑定不一致，未发布',
      });
    }
  }
  pairs.sort((a, b) => a.order - b.order);
  return { pairs, invalidReceipts };
}

async function executeConditionalPublish(pairs, { verifyLatest = true } = {}) {
  const receipts = [];
  const groups = new Map();
  for (const pair of pairs) {
    const key = `${pair.skillId}\u0000${pair.version}`;
    if (!groups.has(key)) groups.set(key, { skillId: pair.skillId, version: pair.version, pairs: [] });
    groups.get(key).pairs.push(pair);
  }
  for (const group of groups.values()) {
    let snapshot;
    try {
      // 每组写入前重新读取绑定，避免前面组的写入/外部并发让后面组使用过期快照。
      snapshot = await readCurrentBindings();
    } catch (error) {
      const message = `无法读取当前空间绑定，未发布：${error?.message || error}`;
      for (const pair of group.pairs) {
        receipts.push({
          order: pair.order,
          spaceId: pair.spaceId,
          skillId: pair.skillId,
          version: pair.version,
          status: 'failed',
          message,
        });
      }
      continue;
    }
    const { bindings, spaceIds, invalidBindings, invalidSpaceReasons } = snapshot;
    const allowed = [];
    for (const pair of group.pairs) {
      const key = `${pair.spaceId}\u0000${pair.skillId}`;
      if (!spaceIds.has(pair.spaceId)) {
        receipts.push({
          order: pair.order,
          spaceId: pair.spaceId,
          skillId: pair.skillId,
          version: pair.version,
          status: 'failed',
          message: `目标空间不存在：${pair.spaceId}，未发布`,
        });
        continue;
      }
      const invalidSpaceReason = invalidSpaceReasons.get(pair.spaceId);
      if (invalidSpaceReason) {
        receipts.push({
          order: pair.order,
          spaceId: pair.spaceId,
          skillId: pair.skillId,
          version: pair.version,
          status: 'failed',
          message: `空间当前绑定结构异常（${invalidSpaceReason}），未发布，请刷新后重新核对`,
        });
        continue;
      }
      const invalidReason = invalidBindings.get(key);
      if (invalidReason) {
        receipts.push({
          order: pair.order,
          spaceId: pair.spaceId,
          skillId: pair.skillId,
          version: pair.version,
          status: 'failed',
          message: `空间当前绑定结构异常（${invalidReason}），未发布，请刷新后重新核对`,
        });
        continue;
      }
      const current = bindings.get(key) || null;
      if (current === pair.expectedVersion) {
        allowed.push(pair);
        continue;
      }
      receipts.push({
        order: pair.order,
        spaceId: pair.spaceId,
        skillId: pair.skillId,
        version: pair.version,
        status: 'failed',
        message: `空间当前绑定已变化（核对时为 ${pair.expectedVersion || '未绑定'}，当前为 ${current || '未绑定'}），未发布，请刷新后重新核对`,
      });
    }
    if (!allowed.length) continue;
    if (verifyLatest) {
      let latest = '';
      try {
        latest = await readLatestSkillVersion(group.skillId);
      } catch (error) {
        for (const pair of allowed) {
          receipts.push({
            order: pair.order,
            spaceId: pair.spaceId,
            skillId: pair.skillId,
            version: pair.version,
            status: 'failed',
            message: `无法确认技能最新版本，未发布：${error?.message || error}`,
          });
        }
        continue;
      }
      if (latest !== group.version) {
        for (const pair of allowed) {
          receipts.push({
            order: pair.order,
            spaceId: pair.spaceId,
            skillId: pair.skillId,
            version: pair.version,
            status: 'failed',
            message: `目标版本 ${pair.version} 不是技能当前最新版本（当前为 ${latest}），未发布，请刷新后重新核对`,
          });
        }
        continue;
      }
    }
    const targetSpaceIds = [...new Set(allowed.map((pair) => pair.spaceId))];
    try {
      await client.call('PublishSkillToSkillSpace', {
        Skills: [{ SkillId: group.skillId, Version: group.version }],
        SkillSpaces: targetSpaceIds,
      });
      for (const pair of allowed) {
        receipts.push({
          order: pair.order,
          spaceId: pair.spaceId,
          skillId: pair.skillId,
          version: pair.version,
          status: 'success',
        });
      }
    } catch (error) {
      for (const pair of allowed) {
        receipts.push({
          order: pair.order,
          spaceId: pair.spaceId,
          skillId: pair.skillId,
          version: pair.version,
          status: 'failed',
          message: error.message,
        });
      }
    }
  }
  cache.delete('spaces');
  return receipts;
}

function managementId(segment) {
  let id;
  try {
    id = decodeURIComponent(segment);
  } catch {
    throw httpBadRequest('BAD_REQUEST', '资源 ID 编码无效');
  }
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(id)) throw httpBadRequest('BAD_REQUEST', '资源 ID 无效');
  return id;
}

function parseSpace(body) {
  const name = trimText(body.name);
  if (!/^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$/.test(name)) {
    throw httpBadRequest(
      'INVALID_SPACE_NAME',
      '空间名称应以英文字母开头，限 64 位，可使用英文字母、数字、点、下划线和连字符',
    );
  }
  if (
    (body.description !== undefined && typeof body.description !== 'string') ||
    (body.projectName !== undefined && typeof body.projectName !== 'string')
  ) {
    throw httpBadRequest('BAD_REQUEST', '空间描述和项目名称必须是文本');
  }
  const description = trimText(body.description);
  if ([...description].length > 255) throw httpBadRequest('BAD_REQUEST', '空间描述最多 255 个字符');
  return { name, description, projectName: trimText(body.projectName) };
}

// 与发布共用队列，避免同一进程内的发布与移除交错，写入结果不确定时也清理列表缓存。
function manageCloudResource(action, params, expectedVersion) {
  return serializePublish(async () => {
    if (action === 'RemoveSkillFromSkillSpace') {
      const { bindings, invalidSpaceReasons } = await readCurrentBindings();
      const key = params.SkillSpaceId + '\u0000' + params.SkillId;
      if (invalidSpaceReasons.has(params.SkillSpaceId) || bindings.get(key) !== expectedVersion) {
        cache.delete('spaces');
        throw Object.assign(new Error('空间绑定已变化，请刷新后重试'), { status: 409, code: 'BINDING_CHANGED' });
      }
    }
    try {
      return await client.call(action, params);
    } finally {
      cache.delete('private');
      cache.delete('spaces');
    }
  });
}

async function handleManagement(req, res, url, store) {
  if (req.method === 'POST') {
    if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') {
      return sendError(res, 415, 'UNSUPPORTED_MEDIA_TYPE', '请使用 JSON 提交空间信息');
    }
    const input = parseSpace(await readJsonBody(req));
    if (store) return sendJson(res, 200, store.createSpace(input));
    const result = await manageCloudResource('CreateSkillSpace', {
      Name: input.name,
      ...(input.description && { Description: input.description }),
      ...(input.projectName && { ProjectName: input.projectName }),
    });
    const id = trimText(result.Id);
    if (!id) return sendError(res, 502, 'BAD_RESPONSE', '云端未返回空间 ID，请刷新列表确认创建结果');
    return sendJson(res, 200, { id });
  }

  const skill = url.pathname.match(/^\/api\/skills\/([^/]+)$/);
  const space = url.pathname.match(/^\/api\/spaces\/([^/]+)$/);
  const member = url.pathname.match(/^\/api\/spaces\/([^/]+)\/skills\/([^/]+)$/);
  if (skill) {
    const id = managementId(skill[1]);
    if (store) store.deleteSkill(id);
    else await manageCloudResource('DeleteSkill', { Id: id });
  } else if (space) {
    const id = managementId(space[1]);
    if (store) store.deleteSpace(id);
    else await manageCloudResource('DeleteSkillSpace', { Id: id });
  } else if (member) {
    const spaceId = managementId(member[1]);
    const skillId = managementId(member[2]);
    const expectedVersion = normalizeVersion(url.searchParams.get('expected_version'));
    if (!expectedVersion) throw httpBadRequest('BAD_REQUEST', '请提供已确认的空间绑定版本');
    if (store) store.removeMember(spaceId, skillId, expectedVersion);
    else
      await manageCloudResource(
        'RemoveSkillFromSkillSpace',
        { SkillSpaceId: spaceId, SkillId: skillId },
        expectedVersion,
      );
  } else {
    return sendError(res, 404, 'NOT_FOUND', '接口不存在');
  }
  return sendJson(res, 200, { ok: true });
}

async function handleApi(req, res, url) {
  const { pathname, searchParams } = url;
  const method = req.method || 'GET';
  const user = authenticate(req, config);

  if (!isAllowedRead(method, pathname) && rejectIfWriteBlocked(res, user)) return;
  if (mockSession && method === 'GET' && pathname === '/api/health') {
    const scope = searchParams.get('session') === '1' ? mockSession(req, res).scope : undefined;
    return sendJson(res, 200, { ok: true, mode: 'mock', service: 'mock', region: 'local', scope });
  }
  const session = mockSession?.(req, res);
  const expectedScope = req.headers['x-skillhub-mock-scope'];
  if (expectedScope && expectedScope !== session?.scope) {
    return sendError(res, 409, 'MOCK_SESSION_CHANGED', 'Mock 会话已变更，请刷新页面后重试');
  }
  const store = session?.store;
  if (method === 'DELETE' || (method === 'POST' && pathname === '/api/spaces')) {
    return handleManagement(req, res, url, store);
  }
  if (store) return handleMockApi(req, res, url, user, store);

  if (method === 'GET' && pathname === '/api/health') {
    return sendJson(res, 200, {
      ok: true,
      mode: config.mode,
      service: config.cloud.service,
      region: config.cloud.region,
    });
  }

  if (method === 'GET' && pathname === '/api/meta') {
    const refresh = searchParams.get('refresh') === '1';
    const [square, mine, spaces] = await Promise.all([
      fetchFindSkillTotal({ refresh }),
      fetchPrivate({ refresh }),
      fetchSpaces({ refresh }),
    ]);
    return sendJson(res, 200, {
      mode: config.mode,
      role: user.role,
      accountId: maskAccount(config.cloud.roleTrn || 'AK/SK'),
      credentialMode: config.cloud.credentialMode,
      region: config.cloud.region,
      service: config.cloud.service,
      stats: {
        square,
        private: mine.allTotal,
        spaces: spaces.allTotal,
      },
      fetchedAt: Date.now(),
    });
  }

  if (method === 'GET' && pathname === '/api/square') {
    const query = searchParams.get('q') || '';
    const page = Number(searchParams.get('page') || 1);
    const pageSize = Number(searchParams.get('pageSize') || 24);
    const data = await fetchSquare({
      q: query,
      page,
      pageSize,
      refresh: searchParams.get('refresh') === '1',
    });
    return sendJson(res, 200, data);
  }

  const squarePackageMatch = pathname.match(/^\/api\/square\/([^/]+)\/package$/);
  if (method === 'GET' && squarePackageMatch) {
    const id = decodeURIComponent(squarePackageMatch[1]);
    const requestedVersion = searchParams.get('version') || '';
    const zip = await fetchFindSkillZip(id);
    if (requestedVersion && requestedVersion !== 'latest') {
      // 从同一个 ZIP 解析版本号，避免详情与下载分别取包时临界过期拿到不同版本。
      const { skillMd, meta } = extractFindSkillFiles(zip);
      const fm = parseFrontmatterData(skillMd);
      const currentVersion =
        normalizeVersion(asObject(meta.latest).version) || normalizeVersion(trimText(fm.version)) || 'latest';
      if (requestedVersion !== currentVersion) {
        return sendError(
          res,
          404,
          'VERSION_NOT_FOUND',
          `广场技能仅支持当前版本 ${currentVersion}，历史版本 ${requestedVersion} 暂不支持按版本下载`,
        );
      }
    }
    res.writeHead(200, {
      'content-type': 'application/zip',
      'content-length': zip.length,
      'content-disposition': `attachment; filename="${id}.zip"`,
      'cache-control': 'no-store',
      'x-skillhub-mode': config.mode,
    });
    return res.end(zip);
  }

  const squareMatch = pathname.match(/^\/api\/square\/([^/]+)$/);
  if (method === 'GET' && squareMatch) {
    const id = decodeURIComponent(squareMatch[1]);
    const data = await fetchFindSkillDetail(id);
    const requestedVersion = searchParams.get('version') || '';
    const currentVersion = data.version?.version || data.latestVersion || 'latest';
    if (requestedVersion && requestedVersion !== 'latest' && requestedVersion !== currentVersion) {
      return sendError(
        res,
        404,
        'VERSION_NOT_FOUND',
        `广场技能仅支持当前版本 ${currentVersion}，历史版本 ${requestedVersion} 暂不支持按版本查看`,
      );
    }
    return sendJson(res, 200, data);
  }

  if (method === 'GET' && pathname === '/api/skills') {
    const data = await fetchPrivate({
      q: searchParams.get('q') || '',
      refresh: searchParams.get('refresh') === '1',
    });
    return sendJson(res, 200, data);
  }

  const skillMatch = pathname.match(/^\/api\/skills\/([^/]+)$/);
  if (method === 'GET' && skillMatch) {
    const id = decodeURIComponent(skillMatch[1]);
    const version = searchParams.get('version') || '';
    const data = await fetchSkillDetail(id, version);
    return sendJson(res, 200, data);
  }

  if (method === 'GET' && pathname === '/api/spaces') {
    const data = await fetchSpaces({
      q: searchParams.get('q') || '',
      refresh: searchParams.get('refresh') === '1',
    });
    return sendJson(res, 200, data);
  }

  const spaceMatch = pathname.match(/^\/api\/spaces\/([^/]+)$/);
  if (method === 'GET' && spaceMatch) {
    const id = decodeURIComponent(spaceMatch[1]);
    return sendJson(res, 200, await fetchSpaceDetail(id));
  }

  if (method === 'POST' && pathname === '/api/publish') {
    const body = await readJsonBody(req);
    if (rejectIfWriteBlocked(res, user)) return;
    const parsed = parsePublishPairs(body);
    if (parsed.error) return sendError(res, 400, 'BAD_REQUEST', parsed.error);
    if (!parsed.pairs.length && !parsed.invalidReceipts.length) {
      return sendError(res, 400, 'BAD_REQUEST', '需要提供有效的技能、版本与目标空间');
    }
    const sortReceipts = (items) =>
      [...items].sort((a, b) => a.order - b.order).map(({ order: _order, ...receipt }) => receipt);
    if (!parsed.pairs.length) {
      return sendJson(res, 200, { receipts: sortReceipts(parsed.invalidReceipts) });
    }
    const receipts = await serializePublish(() => executeConditionalPublish(parsed.pairs, { verifyLatest: true }));
    return sendJson(res, 200, {
      receipts: sortReceipts([...parsed.invalidReceipts, ...receipts]),
    });
  }
  if (method === 'POST' && /^\/api\/skills\/[^/]+\/security\/retry$/.test(pathname)) {
    const id = decodeURIComponent(pathname.split('/')[3]);
    const body = await readJsonBody(req);
    if (rejectIfWriteBlocked(res, user)) return;
    const version = normalizeVersion(body.version);
    if (!version) return sendError(res, 400, 'BAD_REQUEST', '缺少 version 或版本号非法');
    const result = await client.call('RetrySkillSecurityScan', { SkillId: id, SkillVersion: version });
    return sendJson(res, 200, result);
  }

  if (method === 'POST' && pathname === '/api/skills') {
    const body = await readJsonBody(req, 30 * 1024 * 1024);
    if (rejectIfWriteBlocked(res, user)) return;
    const projectName = String(body.projectName || '').trim() || 'default';
    const spaces = normalizeSpaceIds(body.skillSpaces);
    const source = String(body.source || '').trim();
    let tosUrl = String(body.tosUrl || '').trim();
    let name = String(body.name || '').trim();
    let description = preserveText(body.description);
    let packageBuffer = null;

    if (body.squareId) {
      const zip = await fetchFindSkillZip(String(body.squareId));
      const extracted = extractFindSkillFiles(zip);
      const fm = parseFrontmatterData(extracted.skillMd);
      const fmName = trimText(fm.name);
      const fmDesc = preserveText(fm.description);
      name = sanitizeCloudSkillName(
        name || fmName || asText(extracted.meta.slug),
        `findskill-${String(body.squareId)
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, '-')}`,
      );
      description = description || fmDesc || asText(extracted.meta.displayName) || name;
      packageBuffer = buildSkillPackageFromZip(zip, { name, description });
    } else if (source === 'write' || (!source && body.skillMd)) {
      const rawMd = String(body.skillMd || '');
      validateRawFrontmatterTypes(rawMd);
      const provisional = rewriteSkillMdMetadata(rawMd, { name, description });
      const checkFiles = new Map([['SKILL.md', Buffer.from(provisional, 'utf8')]]);
      const meta = validateSkillMap(checkFiles);
      name = name || meta.frontmatter.name;
      description = description || meta.frontmatter.description;
      validateCloudSkillName(name);
      packageBuffer = buildSkillPackageFromWrite(rawMd, { name, description });
    } else if (source === 'zip' || body.zipBase64) {
      const zipBuffer = decodeSkillZipBase64(body.zipBase64 || body.zipFile);
      let files;
      try {
        files = readZip(zipBuffer);
      } catch (error) {
        throw httpBadRequest(error.code || 'BAD_ZIP', error.message || 'ZIP 解析失败');
      }
      const meta = validateSkillMap(files);
      name = name || meta.frontmatter.name;
      description = description || meta.frontmatter.description;
      validateCloudSkillName(name);
      packageBuffer = buildSkillPackageFromZip(zipBuffer, { name, description });
    } else if (tosUrl) {
      tosUrl = validateTosUrl(tosUrl);
      if (!name) throw httpBadRequest('SKILL_NAME_REQUIRED', '使用 TOS 地址创建技能时需要提供名称');
      validateCloudSkillName(name);
    } else {
      return sendError(res, 400, 'BAD_REQUEST', '需要提供 skillMd、zipBase64、squareId 或 tosUrl');
    }

    if (rejectIfWriteBlocked(res, user)) return;
    if (packageBuffer) {
      tosUrl = await uploadSkillZipToTos({ name, projectName, zipBuffer: packageBuffer });
    }
    if (rejectIfWriteBlocked(res, user)) return;
    const result = await client.call('CreateSkill', {
      ...(name ? { Name: name } : {}),
      ...(description ? { Description: description } : {}),
      TosUrl: tosUrl,
      ProjectName: projectName,
      ...(spaces.length ? { SkillSpaces: spaces } : {}),
    });
    cache.delete('private');
    cache.delete('spaces');
    cache.delete('square');
    return sendJson(res, 200, { ...result, id: result.Id || result.IdempotentId || '', name, description });
  }

  const skillVersionsMatch = pathname.match(/^\/api\/skills\/([^/]+)\/versions$/);
  if (method === 'POST' && skillVersionsMatch) {
    const id = decodeURIComponent(skillVersionsMatch[1]);
    const body = await readJsonBody(req, 30 * 1024 * 1024);
    if (rejectIfWriteBlocked(res, user)) return;
    const existing = await client.call('GetSkill', { Id: id });
    const existingName = existing.Name || body.name || '';
    if (!existingName) return sendError(res, 400, 'BAD_REQUEST', '无法确认技能名称');
    const history = parseSkillHistory(existing);
    if (!history.ok) {
      throw Object.assign(new Error(`技能版本信息结构异常，未执行更新：${history.error}`), {
        status: 502,
        code: 'SKILL_METADATA_INVALID',
      });
    }
    const currentVersion = history.currentVersion;
    const knownVersions = history.versions;
    const spaces = normalizeSpaceIds(body.skillSpaces);
    let expectedSpaceVersions = new Map();
    let bindingSnapshotError = '';
    if (spaces.length) {
      const provided = body.expectedSpaceVersions;
      if (provided !== undefined && provided !== null) {
        if (typeof provided !== 'object' || Array.isArray(provided)) {
          return sendError(res, 400, 'BAD_REQUEST', '期望空间绑定结构非法');
        }
        const normalizedProvided = new Map();
        for (const [rawKey, rawValue] of Object.entries(provided)) {
          const key = rawKey.trim();
          if (!key) continue;
          if (normalizedProvided.has(key)) {
            return sendError(res, 400, 'BAD_REQUEST', `空间 ${key} 的期望绑定存在重复记录`);
          }
          normalizedProvided.set(key, rawValue);
        }
        for (const spaceId of spaces) {
          if (
            !normalizedProvided.has(spaceId) ||
            (normalizedProvided.get(spaceId) !== null && typeof normalizedProvided.get(spaceId) !== 'string')
          ) {
            return sendError(res, 400, 'BAD_REQUEST', `缺少空间 ${spaceId} 的期望绑定版本（已确认未绑定请传 null）`);
          }
          const rawExpected = normalizedProvided.get(spaceId);
          if (rawExpected === null) {
            expectedSpaceVersions.set(spaceId, null);
          } else {
            const trimmed = rawExpected.trim();
            if (!trimmed) {
              return sendError(
                res,
                400,
                'BAD_REQUEST',
                `空间 ${spaceId} 的期望绑定版本不能为空串，已确认未绑定请传 null`,
              );
            }
            const normalized = normalizeVersion(trimmed);
            if (!normalized) return sendError(res, 400, 'BAD_REQUEST', `空间 ${spaceId} 的期望绑定版本非法`);
            expectedSpaceVersions.set(spaceId, normalized);
          }
        }
      } else {
        try {
          const snapshot = await readCurrentBindings();
          for (const spaceId of spaces) {
            if (!snapshot.spaceIds.has(spaceId)) {
              bindingSnapshotError = `目标空间不存在：${spaceId}，未执行空间发布`;
              break;
            }
            const invalidSpaceReason = snapshot.invalidSpaceReasons.get(spaceId);
            if (invalidSpaceReason) {
              bindingSnapshotError = `空间 ${spaceId} 当前绑定结构异常（${invalidSpaceReason}），未执行空间发布`;
              break;
            }
            const key = `${spaceId}\u0000${id}`;
            const invalidReason = snapshot.invalidBindings.get(key);
            if (invalidReason) {
              bindingSnapshotError = `空间 ${spaceId} 当前绑定信息异常（${invalidReason}），未执行空间发布`;
              break;
            }
            expectedSpaceVersions.set(spaceId, snapshot.bindings.get(key) || null);
          }
        } catch (error) {
          bindingSnapshotError = `无法读取当前空间绑定，未执行空间发布：${error?.message || error}`;
        }
      }
    }
    let description =
      body.description !== undefined ? preserveText(body.description) : preserveText(existing.Description);
    const source = String(body.source || '').trim();
    let tosUrl = String(body.tosUrl || '').trim();
    let packageBuffer = null;

    if (source === 'write' || (!source && body.skillMd)) {
      if (!currentVersion) throw httpBadRequest('NO_BASE_VERSION', '当前技能没有可编辑的版本');
      let baseVersion = currentVersion;
      if (body.baseVersion !== undefined && body.baseVersion !== null && body.baseVersion !== '') {
        const normalizedBase = normalizeVersion(body.baseVersion);
        if (!normalizedBase || !knownVersions.includes(normalizedBase)) {
          return sendError(
            res,
            404,
            'VERSION_NOT_FOUND',
            `版本不存在: ${typeof body.baseVersion === 'string' ? body.baseVersion : ''}`,
          );
        }
        baseVersion = normalizedBase;
      }
      const baseZip = await fetchSkillPackageZip(id, baseVersion);
      let files;
      try {
        files = readZip(baseZip);
      } catch (error) {
        throw httpBadRequest(error.code || 'BAD_ZIP', error.message || '当前技能包解析失败');
      }
      const skillMdKey = locateSkillMd(files);
      const currentMd = new TextDecoder('utf-8', { fatal: true }).decode(files.get(skillMdKey));
      const nextSkillMd = body.skillMd !== undefined ? String(body.skillMd || '') : currentMd;
      if (!nextSkillMd.trim()) throw httpBadRequest('SKILL_MD_REQUIRED', 'SKILL.md 内容不能为空');
      validateRawFrontmatterTypes(nextSkillMd);
      if (body.description === undefined) {
        const parsedNext = parseFrontmatter(nextSkillMd).data;
        if (typeof parsedNext.description === 'string') description = parsedNext.description;
      }
      const nextMd = rewriteSkillMdMetadata(nextSkillMd, { name: existingName, description });
      files.set(skillMdKey, Buffer.from(nextMd, 'utf8'));
      validateSkillMap(files);
      packageBuffer = writeZip(files);
    } else if (source === 'zip' || body.zipBase64) {
      const zipBuffer = decodeSkillZipBase64(body.zipBase64 || body.zipFile);
      packageBuffer = buildSkillPackageFromZip(zipBuffer, { name: existingName, description });
    } else if (tosUrl) {
      tosUrl = validateTosUrl(tosUrl);
    } else {
      return sendError(res, 400, 'BAD_REQUEST', '需要提供 skillMd、zipBase64 或 tosUrl');
    }

    if (rejectIfWriteBlocked(res, user)) return;
    if (packageBuffer) {
      tosUrl = await uploadSkillZipToTos({
        name: existingName,
        projectName: existing.ProjectName || body.projectName || 'default',
        zipBuffer: packageBuffer,
      });
    }
    if (rejectIfWriteBlocked(res, user)) return;
    // 版本写入、确认与附带发布必须和 /api/publish 共用同一串行队列，避免并发发布把空间绑回旧版本。
    const outcome = await serializePublish(async () => {
      let result;
      try {
        result = await client.call('UpdateSkill', {
          Id: id,
          Name: existingName,
          ...(description ? { Description: description } : {}),
          TosUrl: tosUrl,
        });
      } finally {
        // UpdateSkill 可能已受理但版本确认失败；无论后续是否抛错都要清理旧缓存。
        cache.delete('private');
        cache.delete('spaces');
        cache.delete('square');
      }
      const { version, unchanged } = await confirmUpdatedVersion(client, {
        id,
        result,
        currentVersion,
        knownVersions,
      });
      let publishError = bindingSnapshotError;
      let publishedTo = [];
      if (spaces.length && !unchanged && !bindingSnapshotError) {
        const pairs = spaces.map((spaceId, index) => ({
          skillId: id,
          version,
          spaceId,
          order: index,
          expectedVersion: expectedSpaceVersions.get(spaceId) ?? null,
        }));
        // 已在串行队列内，直接复用条件发布逻辑：写入前复核空间绑定，避免把新版本回退到旧绑定。
        const receipts = await executeConditionalPublish(pairs, { verifyLatest: true });
        publishedTo = receipts.filter((receipt) => receipt.status === 'success').map((receipt) => receipt.spaceId);
        const failed = receipts.filter((receipt) => receipt.status !== 'success');
        if (failed.length) {
          publishError = failed.map((receipt) => `${receipt.spaceId}：${receipt.message || '发布失败'}`).join('；');
        }
      }
      return { version, unchanged, publishError, publishedTo };
    });
    cache.delete('private');
    cache.delete('spaces');
    cache.delete('square');
    return sendJson(res, 200, {
      id,
      version: outcome.version,
      unchanged: outcome.unchanged,
      publishedTo: outcome.publishedTo,
      publishError: outcome.publishError,
    });
  }

  if (method === 'GET' && /^\/api\/download\/[^/]+\/[^/]+$/.test(pathname)) {
    const [, , , id, version] = pathname.split('/');
    const result = await client.call('GenDownloadUrl', {
      SkillId: decodeURIComponent(id),
      SkillVersion: decodeURIComponent(version),
    });
    return sendJson(res, 200, result);
  }

  return sendError(res, 404, 'NOT_FOUND', '接口不存在');
}

function maskAccount(value) {
  const s = String(value || '');
  if (!s) return '';
  if (s.length <= 4) return s;
  return `${s.slice(0, 2)}…${s.slice(-4)}`;
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.woff2': 'font/woff2',
  '.map': 'application/json',
};

function serveStatic(req, res, url) {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.writeHead(405);
    return res.end('Method Not Allowed');
  }
  const distDir = path.resolve(ROOT, config.distDir);
  let pathname = decodeURIComponent(url.pathname);
  if (pathname === '/') pathname = '/index.html';
  let filePath = path.resolve(distDir, `.${pathname}`);
  if (filePath !== distDir && !filePath.startsWith(distDir + path.sep)) {
    res.writeHead(403);
    return res.end('Forbidden');
  }
  if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
    filePath = path.join(distDir, 'index.html');
  }
  if (!fs.existsSync(filePath)) {
    res.writeHead(404);
    return res.end('dist/ 尚未构建，请先运行 npm run build');
  }
  const stat = fs.statSync(filePath);
  res.writeHead(200, {
    'content-type': MIME[path.extname(filePath)] || 'application/octet-stream',
    'content-length': stat.size,
    'cache-control': pathname.startsWith('/assets/') ? 'public, max-age=31536000, immutable' : 'no-cache',
  });
  if (req.method === 'HEAD') return res.end();
  fs.createReadStream(filePath).pipe(res);
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
  try {
    if (url.pathname.startsWith('/api/')) {
      await handleApi(req, res, url);
    } else {
      serveStatic(req, res, url);
    }
  } catch (error) {
    if (res.headersSent) {
      res.end();
      return;
    }
    if (error instanceof AgentKitError) {
      sendError(res, error.status || 502, error.code, error.message, {
        action: error.action,
        requestId: error.requestId,
      });
      return;
    }
    const status = error.status || 500;
    const extra = {};
    if (error.upstreamStatus !== undefined) extra.upstreamStatus = error.upstreamStatus;
    if (error.retryable !== undefined) extra.retryable = Boolean(error.retryable);
    sendError(res, status, error.code || 'INTERNAL_ERROR', error.message || '服务内部错误', extra);
  }
});

server.listen(config.port, config.host, () => {
  console.log(
    `[skillhub] listening on http://${config.host}:${server.address().port} mode=${config.mode} credentials=${config.cloud.credentialMode} region=${config.cloud.region}`,
  );
});
