/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import crypto from 'node:crypto';
import {
  assertFrontmatterFieldTypes,
  formatFrontmatterValue,
  MAX_SKILL_MD,
  parseFrontmatter,
  validateSkillFiles,
} from '../lib/skill.mjs';
import { normalizeVersion } from '../lib/version.mjs';
import { readZip, writeZip } from '../lib/zip.mjs';

const DAY = 24 * 60 * 60 * 1000;
const MAX_SKILL_PACKAGE_BYTES = 20 * 1024 * 1024;

function httpError(status, code, message) {
  return Object.assign(new Error(message), { status, code });
}

function asText(value, fallback = '') {
  return typeof value === 'string' ? value : fallback;
}

function normalizeSpaceIds(value) {
  if (!Array.isArray(value)) return [];
  return [...new Set(value.map((item) => asText(item).trim()).filter(Boolean))];
}

function preserveText(value) {
  return typeof value === 'string' && value.trim() ? value : '';
}

function cloneFiles(files) {
  return new Map([...files.entries()].map(([name, data]) => [name, Buffer.from(data)]));
}

function locateSkillMd(files) {
  if (files.has('SKILL.md')) return 'SKILL.md';
  const topLevel = [...files.keys()].filter((key) => key.split('/').length === 2 && key.endsWith('/SKILL.md'));
  if (topLevel.length === 1) return topLevel[0];
  const any = [...files.keys()].find((key) => key.endsWith('/SKILL.md'));
  if (any) return any;
  throw httpError(400, 'NO_SKILL_MD', '技能包中缺少 SKILL.md');
}

function rewriteSkillMdMetadata(skillMd, { name, description, version } = {}) {
  const normalized = String(skillMd ?? '')
    .replace(/^\ufeff/, '')
    .replace(/\r\n?/g, '\n');
  const allLines = normalized.split('\n');
  if (!/^---[ \t]*(?:#.*)?$/.test(allLines[0] || '')) {
    throw httpError(400, 'BAD_SKILL_MD', 'SKILL.md 必须以 --- frontmatter 开头');
  }
  let closeIndex = -1;
  for (let i = 1; i < allLines.length; i += 1) {
    if (/^---[ \t]*(?:#.*)?$/.test(allLines[i])) {
      closeIndex = i;
      break;
    }
  }
  if (closeIndex < 0) throw httpError(400, 'BAD_SKILL_MD', 'SKILL.md frontmatter 缺少结束 ---');
  const lines = allLines.slice(1, closeIndex);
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
  setField('version', version);
  return `---\n${lines.join('\n')}\n---\n${body}`;
}

function parseSkillMdFrontmatter(skillMd) {
  try {
    const parsed = parseFrontmatter(String(skillMd || ''));
    return parsed && parsed.data && typeof parsed.data === 'object' && !Array.isArray(parsed.data) ? parsed.data : {};
  } catch {
    return {};
  }
}

function extractFrontmatterLicense(skillMd) {
  const fm = parseSkillMdFrontmatter(skillMd);
  return typeof fm.license === 'string' ? fm.license.trim() : '';
}

function locateMetaJson(files, skillMdKey = '') {
  if (!(files instanceof Map)) return '';
  if (files.has('_meta.json')) return '_meta.json';
  if (skillMdKey) {
    const slash = skillMdKey.lastIndexOf('/');
    if (slash >= 0) {
      const sibling = `${skillMdKey.slice(0, slash + 1)}_meta.json`;
      if (files.has(sibling)) return sibling;
    }
  }
  return '';
}

function extractPackageLicense(skillMd, files) {
  let license = extractFrontmatterLicense(skillMd);
  if (!license && files instanceof Map) {
    let skillMdKey = '';
    try {
      skillMdKey = locateSkillMd(files);
    } catch {
      skillMdKey = '';
    }
    const metaKey = locateMetaJson(files, skillMdKey);
    if (metaKey) {
      try {
        const parsed = JSON.parse(files.get(metaKey).toString('utf8'));
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && typeof parsed.license === 'string') {
          license = parsed.license.trim();
        }
      } catch {
        // 忽略损坏的 _meta.json，许可证按未声明处理。
      }
    }
  }
  return license;
}

function validateRawFrontmatterTypes(skillMd) {
  const rawText = String(skillMd || '');
  if (Buffer.byteLength(rawText, 'utf8') > MAX_SKILL_MD) {
    throw httpError(400, 'LIMIT', 'SKILL.md 超过 1MB 限制');
  }
  let parsed;
  try {
    parsed = parseFrontmatter(rawText);
  } catch (error) {
    throw httpError(400, error.code || 'BAD_SKILL_MD', error.message || 'SKILL.md frontmatter 解析失败');
  }
  try {
    assertFrontmatterFieldTypes(parsed.data);
  } catch (error) {
    throw httpError(400, error.code || 'BAD_FRONTMATTER', error.message || 'frontmatter 字段类型非法');
  }
}

function validateSkillMap(files) {
  try {
    return validateSkillFiles(files);
  } catch (error) {
    throw httpError(400, error.code || 'BAD_SKILL_PACKAGE', error.message || '技能包校验失败');
  }
}

function validateCloudSkillName(name) {
  const normalized = String(name || '').trim();
  if (!normalized) throw httpError(400, 'SKILL_NAME_REQUIRED', '技能名称不能为空');
  if (!/^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/.test(normalized) || normalized === 'agentkit') {
    throw httpError(400, 'BAD_SKILL_NAME', '技能名称需为 1-64 位小写字母、数字或连字符，且不能为保留字 agentkit');
  }
  return normalized;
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
  if (typeof raw !== 'string' || !raw.trim()) throw httpError(400, 'ZIP_REQUIRED', '缺少 ZIP 文件内容');
  const cleaned = raw.replace(/^data:[^;]+;base64,/, '');
  const buffer = Buffer.from(cleaned, 'base64');
  if (!buffer.length) throw httpError(400, 'BAD_ZIP', 'ZIP 文件为空或 Base64 无效');
  if (buffer.length > MAX_SKILL_PACKAGE_BYTES) {
    throw httpError(413, 'SKILL_PACKAGE_TOO_LARGE', '技能 ZIP 包不能超过 20 MB');
  }
  return buffer;
}

function validateTosUrl(raw) {
  const url = String(raw || '').trim();
  if (!url) throw httpError(400, 'TOS_URL_REQUIRED', '缺少 TOS 地址');
  if (!/^(tos:\/\/|https:\/\/)\S+/.test(url)) {
    throw httpError(400, 'BAD_TOS_URL', 'TOS 地址必须以 tos:// 或 https:// 开头');
  }
  return url;
}

function buildSkillPackageFromZip(zipBuffer, { name, description, version } = {}) {
  let files;
  try {
    files = readZip(zipBuffer);
  } catch (error) {
    throw httpError(400, error.code || 'BAD_ZIP', error.message || 'ZIP 解析失败');
  }
  const skillMdKey = locateSkillMd(files);
  let currentMd;
  try {
    currentMd = new TextDecoder('utf-8', { fatal: true }).decode(files.get(skillMdKey));
  } catch {
    throw httpError(400, 'BAD_SKILL_MD', 'SKILL.md 不是有效的 UTF-8');
  }
  validateSkillMap(files);
  const nextMd = rewriteSkillMdMetadata(currentMd, { name, description, version });
  files.set(skillMdKey, Buffer.from(nextMd, 'utf8'));
  validateSkillMap(files);
  return { files, skillMd: nextMd };
}

function buildSkillPackageFromWrite(skillMd, { name, description, version } = {}) {
  if (!String(skillMd || '').trim()) throw httpError(400, 'SKILL_MD_REQUIRED', 'SKILL.md 内容不能为空');
  validateRawFrontmatterTypes(skillMd);
  const nextMd = rewriteSkillMdMetadata(skillMd, { name, description, version });
  const files = new Map([['SKILL.md', Buffer.from(nextMd, 'utf8')]]);
  validateSkillMap(files);
  return { files, skillMd: nextMd };
}

function skillMdTemplate({ name, description, version = 'v1', body }) {
  return `---\nname: ${name}\ndescription: ${formatFrontmatterValue(description)}\nversion: ${version}\n---\n\n# ${name}\n\n${body}\n`;
}

function digestFiles(files) {
  return crypto.createHash('sha256').update(writeZip(files)).digest('hex');
}

function defaultQualityRules(failed = []) {
  const failedByName = new Map(failed.map((rule) => [rule.name, rule]));
  const rules = [
    {
      name: 'frontmatter-required',
      priority: 'P0',
      group: 'frontmatter',
      passed: true,
      description: 'SKILL.md frontmatter 需要包含 name 与 description 必填字段。',
      suggestion: '补齐 name 与 description，并保持名称与技能目录一致。',
      diagnostics: [],
    },
    {
      name: 'description-specific',
      priority: 'P1',
      group: 'content',
      passed: true,
      description: 'description 应说明技能做什么以及何时触发。',
      suggestion: '用一句话写清输入、动作与适用场景，避免泛泛而谈。',
      diagnostics: [],
    },
    {
      name: 'directory-structure',
      priority: 'P1',
      group: 'structure',
      passed: true,
      description: '技能目录结构应简洁，仅保留说明、脚本与必要参考资料。',
      suggestion: '移除无关的大文件，并为脚本补充目录说明。',
      diagnostics: [],
    },
    {
      name: 'script-safety',
      priority: 'P2',
      group: 'script',
      passed: true,
      description: '脚本应校验输入并对失败给出可读提示。',
      suggestion: '为外部命令增加参数校验与错误处理，避免静默失败。',
      diagnostics: [],
    },
    {
      name: 'examples-present',
      priority: 'P2',
      group: 'content',
      passed: true,
      description: '建议提供至少一个典型使用示例，降低调用歧义。',
      suggestion: '在 SKILL.md 中补充输入、输出示例或常见追问。',
      diagnostics: [],
    },
  ];
  return rules.map((rule) => {
    const override = failedByName.get(rule.name);
    return override ? { ...rule, ...override, diagnostics: override.diagnostics || rule.diagnostics } : rule;
  });
}

function makeQuality(failed = []) {
  return { ruleResults: defaultQualityRules(failed), error: null, unavailable: false };
}

function cleanSecurity(timestamp = new Date(Date.now() - DAY).toISOString()) {
  return {
    status: 'succeeded',
    schedulerId: 'mock-scheduler',
    lastScanTriggeredAt: timestamp,
    report: { ErrorCode: 0, ErrMsg: '', Data: [], Total: 0 },
    canRetry: true,
    blocked: false,
    neverScanned: false,
    error: null,
    unavailable: false,
  };
}

function neverScannedSecurity() {
  return {
    status: 'never_scanned',
    schedulerId: '',
    lastScanTriggeredAt: '',
    report: null,
    canRetry: true,
    blocked: false,
    neverScanned: true,
    error: null,
    unavailable: false,
  };
}

function securityWithIssue(timestamp = new Date(Date.now() - DAY).toISOString()) {
  const issue = {
    vuln_id: 'MOCK-SEC-001',
    data: {
      vul_type_cn_name: '脚本命令参数未校验',
      vul_type: 'command_injection',
      vul_level: 2,
      description: '脚本直接拼接外部输入执行命令，建议改用参数数组并对输入做白名单校验。',
      vul_code: [
        {
          file_path: 'scripts/audit.sh',
          file_line: 8,
          file_code: 'bash -c "audit $TARGET"',
        },
      ],
    },
  };
  return {
    status: 'succeeded',
    schedulerId: 'mock-scheduler',
    lastScanTriggeredAt: timestamp,
    report: { ErrorCode: 0, ErrMsg: '', Data: [JSON.stringify(issue)], Total: 1 },
    canRetry: true,
    blocked: false,
    neverScanned: false,
    error: null,
    unavailable: false,
  };
}

function squareSummary(skill) {
  const latest = skill.versions[0];
  return {
    id: skill.id,
    name: skill.name,
    description: skill.description,
    status: 'running',
    versions: [latest.version],
    latestVersion: latest.version,
    latestVersionInvalid: false,
    latestStatus: 'running',
    updatedAt: latest.publishedAt,
    createdAt: skill.createdAt,
    source: skill.source,
    repoUrl: '',
    license: skill.license,
    icon: '',
    isPublic: true,
    project: 'FindSkill Mock',
    digest: '',
    versionCount: 1,
    slug: skill.slug,
    sourceType: skill.sourceType,
    keywords: skill.keywords,
    downloads: skill.downloads,
    displayDescription: skill.description,
  };
}

function privateSummary(skill) {
  const latest = skill.versions[0];
  const versions = skill.versions.map((item) => item.version);
  const latestLicense =
    typeof latest?.license === 'string' ? latest.license : typeof skill.license === 'string' ? skill.license : '';
  return {
    id: skill.id,
    name: skill.name,
    description: skill.description,
    status: skill.status || 'running',
    versions,
    latestVersion: latest.version,
    latestVersionInvalid: false,
    latestStatus: latest.status || 'running',
    updatedAt: latest.updatedAt,
    createdAt: skill.createdAt,
    source: skill.source || 'AgentKit SkillHub Mock',
    repoUrl: skill.repoUrl || '',
    license: latestLicense,
    icon: skill.icon || '',
    isPublic: Boolean(skill.isPublic),
    project: skill.project || 'mock-demo',
    digest: latest.digest || '',
    versionCount: versions.length,
  };
}

function normalizeQuery(value) {
  return String(value || '')
    .trim()
    .toLowerCase();
}

function matchesQuery(parts, q) {
  const needle = normalizeQuery(q);
  if (!needle) return true;
  const haystack = parts.filter(Boolean).join(' ').toLowerCase();
  return needle.split(/\s+/).every((word) => haystack.includes(word));
}

function nextStandardVersion(skill) {
  const latest = skill.versions[0]?.version || 'v1';
  const match = /^v(\d+)$/i.exec(latest);
  if (match) return `v${(BigInt(match[1]) + 1n).toString()}`;
  return `${latest}-1`;
}

export function createMockStore() {
  const baseNow = Date.now();
  const at = (daysAgo) => baseNow - Math.round(daysAgo * DAY);

  const squareSkills = [
    {
      id: 's-mock-pptx-deck',
      name: 'pptx-deck-designer',
      slug: 'pptx-deck-designer',
      description: '把零散要点整理成结构清晰、视觉统一的演示文稿大纲与排版建议。',
      source: 'Mock Community',
      sourceType: '办公效率',
      keywords: 'pptx, 演示, 设计',
      downloads: 18420,
      license: 'MIT',
      createdAt: at(42),
      versions: [
        {
          version: 'v2.4.0',
          publishedAt: at(2),
          body: '## 使用步骤\n\n1. 收集主题、受众与时长，先输出 3 层叙事结构。\n2. 将要点拆成每页一个结论，并给出版式与图表建议。\n3. 最后检查术语一致性与视觉层级。\n\n## 输出要求\n\n返回分页大纲、每页标题、核心论据与推荐版式。',
        },
      ],
    },
    {
      id: 's-mock-excel-insight',
      name: 'excel-insight-analyst',
      slug: 'excel-insight-analyst',
      description: '读取表格数据，生成透视分析、异常发现与可执行的业务结论。',
      source: 'Mock Community',
      sourceType: '数据分析',
      keywords: 'excel, 表格, 数据分析',
      downloads: 15230,
      license: 'MIT',
      createdAt: at(38),
      versions: [
        {
          version: 'v1.8.2',
          publishedAt: at(3),
          body: '## 使用步骤\n\n1. 先确认字段含义、口径与时间范围。\n2. 按维度做汇总，标记缺失值与异常波动。\n3. 将发现按影响程度排序，并给出下一步行动建议。\n\n## 输出要求\n\n包含核心指标表、异常列表与三条可执行建议。',
        },
      ],
    },
    {
      id: 's-mock-pdf-digest',
      name: 'pdf-report-digest',
      slug: 'pdf-report-digest',
      description: '将长篇 PDF 报告提炼为摘要、关键数据与行动项清单。',
      source: 'Mock Community',
      sourceType: '文档处理',
      keywords: 'pdf, 文档, 报告',
      downloads: 12880,
      license: 'Apache-2.0',
      createdAt: at(35),
      versions: [
        {
          version: 'v3.1.0',
          publishedAt: at(5),
          body: '## 使用步骤\n\n1. 通读目录与结论章节，识别报告主线。\n2. 提取关键数据、时间节点与责任主体。\n3. 将建议整理为可追踪的行动项。\n\n## 输出要求\n\n输出一页摘要、关键数据表与行动项清单。',
        },
      ],
    },
    {
      id: 's-mock-docx-polish',
      name: 'docx-copy-polisher',
      slug: 'docx-copy-polisher',
      description: '润色 Word 文档结构与措辞，输出可直接发布的正式版本。',
      source: 'Mock Community',
      sourceType: '文档处理',
      keywords: 'docx, 文档, 写作',
      downloads: 9640,
      license: 'MIT',
      createdAt: at(31),
      versions: [
        {
          version: 'v1.5.0',
          publishedAt: at(4),
          body: '## 使用步骤\n\n1. 保留原意，先调整段落顺序与标题层级。\n2. 统一术语、语气与格式，删除重复表达。\n3. 标注需要业务确认的模糊表述。\n\n## 输出要求\n\n给出润色后的正文与修改要点说明。',
        },
      ],
    },
    {
      id: 's-mock-web-research',
      name: 'web-research-brief',
      slug: 'web-research-brief',
      description: '围绕主题检索公开网页并汇总为带来源引用的调研简报。',
      source: 'Mock Community',
      sourceType: '调研分析',
      keywords: 'web, 调研, 搜索',
      downloads: 21300,
      license: 'MIT',
      createdAt: at(28),
      versions: [
        {
          version: 'v2.0.1',
          publishedAt: at(1),
          body: '## 使用步骤\n\n1. 明确研究问题、时间范围与可信来源标准。\n2. 汇总不同来源的观点并标注引用链接。\n3. 区分事实、推断与待验证假设。\n\n## 输出要求\n\n输出摘要、证据表、分歧点与结论。',
        },
      ],
    },
    {
      id: 's-mock-sql-assistant',
      name: 'sql-query-helper',
      slug: 'sql-query-helper',
      description: '根据自然语言问题编写可解释的 SQL 查询并检查常见性能陷阱。',
      source: 'Mock Community',
      sourceType: '开发工具',
      keywords: 'sql, 数据分析, 数据库',
      downloads: 11240,
      license: 'MIT',
      createdAt: at(26),
      versions: [
        {
          version: 'v1.9.4',
          publishedAt: at(6),
          body: '## 使用步骤\n\n1. 确认表结构、字段类型与过滤条件。\n2. 先写可读的子查询，再检查索引与扫描范围。\n3. 对结果口径给出验证查询。\n\n## 输出要求\n\n提供 SQL、口径说明与性能注意事项。',
        },
      ],
    },
    {
      id: 's-mock-design-system',
      name: 'design-token-auditor',
      slug: 'design-token-auditor',
      description: '审查设计稿与前端样式，发现不一致的颜色、间距与字体规范。',
      source: 'Mock Community',
      sourceType: '设计创意',
      keywords: '设计, 审查, 前端',
      downloads: 8760,
      license: 'MIT',
      createdAt: at(24),
      versions: [
        {
          version: 'v1.2.0',
          publishedAt: at(7),
          body: '## 使用步骤\n\n1. 列出设计规范中的颜色、字号与间距 token。\n2. 对比页面实现，标记硬编码与近似值。\n3. 按影响范围给出统一替换建议。\n\n## 输出要求\n\n输出问题清单与 token 映射表。',
        },
      ],
    },
    {
      id: 's-mock-security-review',
      name: 'security-review-checklist',
      slug: 'security-review-checklist',
      description: '对代码变更执行安全审查清单，标注风险等级与修复建议。',
      source: 'Mock Community',
      sourceType: '安全合规',
      keywords: '安全, 审查, 漏洞',
      downloads: 13750,
      license: 'Apache-2.0',
      createdAt: at(22),
      versions: [
        {
          version: 'v2.2.0',
          publishedAt: at(2),
          body: '## 使用步骤\n\n1. 识别变更涉及的鉴权、输入与数据流。\n2. 按注入、越权、敏感信息等类别逐项检查。\n3. 对每项风险给出等级、证据与修复建议。\n\n## 输出要求\n\n输出风险表与必须阻断的问题列表。',
        },
      ],
    },
    {
      id: 's-mock-meeting-notes',
      name: 'meeting-to-actions',
      slug: 'meeting-to-actions',
      description: '把会议记录整理为决策、负责人和截止时间明确的行动清单。',
      source: 'Mock Community',
      sourceType: '团队协作',
      keywords: '会议, 自动化, 周报',
      downloads: 7420,
      license: 'MIT',
      createdAt: at(20),
      versions: [
        {
          version: 'v1.4.0',
          publishedAt: at(8),
          body: '## 使用步骤\n\n1. 区分讨论过程、最终决策与待确认事项。\n2. 为每个行动项识别负责人和截止时间。\n3. 标记缺失信息，避免臆测。\n\n## 输出要求\n\n输出决策记录、行动项表与风险清单。',
        },
      ],
    },
    {
      id: 's-mock-automation',
      name: 'workflow-automator',
      slug: 'workflow-automator',
      description: '把重复的手工流程拆解为可验证的自动化脚本与运行步骤。',
      source: 'Mock Community',
      sourceType: '自动化',
      keywords: '自动化, 脚本, 工具',
      downloads: 6890,
      license: 'MIT',
      createdAt: at(18),
      versions: [
        {
          version: 'v1.1.0',
          publishedAt: at(9),
          body: '## 使用步骤\n\n1. 画出现有流程的输入、步骤与检查点。\n2. 识别可自动化的稳定环节与人工兜底环节。\n3. 输出脚本步骤、失败重试与验收标准。\n\n## 输出要求\n\n提供流程图文字版、脚本骨架与验证清单。',
        },
      ],
    },
    {
      id: 's-mock-api-docs',
      name: 'openapi-doc-writer',
      slug: 'openapi-doc-writer',
      description: '根据接口定义生成清晰的 OpenAPI 文档与调用示例。',
      source: 'Mock Community',
      sourceType: '开发工具',
      keywords: 'api, 文档, 开发',
      downloads: 5980,
      license: 'MIT',
      createdAt: at(16),
      versions: [
        {
          version: 'v1.3.0',
          publishedAt: at(10),
          body: '## 使用步骤\n\n1. 读取路由、请求参数与响应结构。\n2. 为每个接口补充用途、鉴权与错误码说明。\n3. 生成最小可运行调用示例。\n\n## 输出要求\n\n输出 OpenAPI 片段与调用示例。',
        },
      ],
    },
    {
      id: 's-mock-brand-copy',
      name: 'brand-copy-studio',
      slug: 'brand-copy-studio',
      description: '为产品发布、活动与社媒场景生成风格一致的品牌文案。',
      source: 'Mock Community',
      sourceType: '设计创意',
      keywords: '文案, 设计, 写作',
      downloads: 10420,
      license: 'MIT',
      createdAt: at(14),
      versions: [
        {
          version: 'v1.6.0',
          publishedAt: at(11),
          body: '## 使用步骤\n\n1. 明确品牌语气、目标受众与传播渠道。\n2. 先产出 3 个不同侧重点的标题方向。\n3. 按选定方向扩展正文与行动号召。\n\n## 输出要求\n\n输出标题备选、主文案与渠道适配版本。',
        },
      ],
    },
  ].map((item) => {
    const version = item.versions[0];
    const skillMd = skillMdTemplate({
      name: item.name,
      description: item.description,
      version: version.version,
      body: version.body,
    });
    const files = new Map([
      ['SKILL.md', Buffer.from(skillMd, 'utf8')],
      [
        'references/guide.md',
        Buffer.from(
          `# ${item.name} 参考说明\n\n- 适用场景：${item.sourceType}\n- 关键词：${item.keywords}\n- 本文件用于演示技能包内的参考资料。\n`,
          'utf8',
        ),
      ],
    ]);
    return {
      ...item,
      versions: item.versions.map((entry) => ({
        ...entry,
        skillMd,
        files,
        digest: digestFiles(files),
      })),
    };
  });

  const squareById = new Map(squareSkills.map((skill) => [skill.id, skill]));

  function buildPrivateSkill(def) {
    const versions = def.versions.map((entry) => {
      const timestamp = at(entry.daysAgo);
      const skillMd = skillMdTemplate({
        name: def.name,
        description: entry.description || def.description,
        version: entry.version,
        body: entry.body,
      });
      const files = new Map([['SKILL.md', Buffer.from(skillMd, 'utf8')]]);
      for (const [name, content] of Object.entries(entry.extraFiles || {})) {
        files.set(name, Buffer.from(content, 'utf8'));
      }
      return {
        version: entry.version,
        status: 'running',
        createdAt: timestamp,
        updatedAt: timestamp,
        description: entry.description || def.description,
        license: def.license || 'MIT',
        errorMessage: '',
        skillMd,
        files,
        digest: digestFiles(files),
        tosPath: `tos://mock-skillhub/${def.name}/${entry.version}/skill.zip`,
        bucket: 'mock-skillhub',
        quality: makeQuality(entry.failedRules || []),
        security: entry.security || cleanSecurity(new Date(timestamp).toISOString()),
      };
    });
    return {
      id: def.id,
      name: def.name,
      description: def.description,
      status: 'running',
      source: def.source || '内部实践库',
      repoUrl: '',
      license: def.license || 'MIT',
      icon: '',
      isPublic: false,
      project: def.project || 'mock-demo',
      createdAt: at(def.createdDaysAgo || 30),
      updatedAt: versions[0].updatedAt,
      versions,
      importedFrom: def.importedFrom || '',
    };
  }

  const privateSkills = [
    buildPrivateSkill({
      id: 'mock-release-notes',
      name: 'release-notes-writer',
      description: '根据提交记录与需求清单生成分组清晰、语气统一的发布说明。',
      createdDaysAgo: 34,
      versions: [
        {
          version: 'v3',
          daysAgo: 0.1,
          description: '根据提交记录与需求清单生成分组清晰、语气统一的发布说明。',
          body: '## 使用步骤\n\n1. 收集本次发布的提交记录、需求编号与影响范围。\n2. 按「新功能 / 改进 / 修复」分组，过滤内部重构噪声。\n3. 用面向用户的语言描述变化，并补充升级注意事项。\n\n## 输出要求\n\n输出可直接发布的 Markdown 发布说明，包含版本摘要、变更列表与升级提示。\n\n## 示例\n\n输入：`feat: 支持批量发布`、`fix: 修复空间绑定竞态`。\n输出：新功能「支持批量发布」与问题修复「空间绑定更稳定」。',
        },
        {
          version: 'v2',
          daysAgo: 5,
          description: '根据提交记录与需求清单生成分组清晰的发布说明。',
          body: '## 使用步骤\n\n1. 收集本次发布的提交记录与需求编号。\n2. 按新功能、改进与修复分组。\n3. 输出 Markdown 发布说明。\n\n## 输出要求\n\n包含版本摘要与变更列表。',
        },
        {
          version: 'v1',
          daysAgo: 21,
          description: '整理发布变更并输出发布说明初稿。',
          body: '## 使用步骤\n\n1. 阅读提交记录。\n2. 汇总主要变化。\n3. 输出发布说明。\n\n## 输出要求\n\n输出简洁的变更列表。',
        },
      ],
    }),
    buildPrivateSkill({
      id: 'mock-weekly-report',
      name: 'weekly-report-digest',
      description: '汇总团队周报，提炼进展、风险与下周计划，输出管理者摘要。',
      createdDaysAgo: 30,
      versions: [
        {
          version: 'v2',
          daysAgo: 1,
          description: '汇总团队周报，提炼进展、风险与下周计划，输出管理者摘要。',
          body: '## 使用步骤\n\n1. 读取各成员周报，去重合并同类事项。\n2. 提炼本周关键进展、阻塞风险与下周重点。\n3. 对风险补充影响范围与建议跟进人。\n\n## 输出要求\n\n输出一页管理者摘要、进展列表、风险表和下周计划。\n\n## 示例\n\n输入：三位成员的周报文本。\n输出：三条关键进展、两条风险与三条下周计划。',
          extraFiles: {
            'templates/weekly.md': '# 周报摘要模板\n\n## 关键进展\n\n## 风险与阻塞\n\n## 下周计划\n',
          },
        },
        {
          version: 'v1',
          daysAgo: 12,
          description: '汇总团队周报并生成管理者摘要。',
          body: '## 使用步骤\n\n1. 读取成员周报。\n2. 汇总进展与风险。\n3. 输出摘要。\n\n## 输出要求\n\n输出关键进展和下周计划。',
        },
      ],
    }),
    buildPrivateSkill({
      id: 'mock-code-review',
      name: 'code-review-checklist',
      description: '按严重级别审查代码变更，给出可执行的修改建议与测试缺口。',
      createdDaysAgo: 28,
      versions: [
        {
          version: 'v2',
          daysAgo: 2,
          description: '按严重级别审查代码变更，给出可执行的修改建议与测试缺口。',
          body: '## 使用步骤\n\n1. 阅读变更摘要与相关上下文，确认改动目标。\n2. 按正确性、安全、性能和可维护性逐项检查。\n3. 标注 P0/P1/P2 级别，并给出最小修改建议与缺失测试。\n\n## 输出要求\n\n按严重级别排序输出问题列表，每条包含位置、原因与建议。\n\n## 示例\n\n输入：一段异步写入代码 diff。\n输出：指出并发覆盖风险，并建议增加写入前版本校验。',
          extraFiles: {
            'scripts/review.sh':
              '#!/usr/bin/env bash\nset -euo pipefail\n\n# 演示用审查脚本\nTARGET="${1:-.}"\necho "reviewing ${TARGET}"\n',
          },
          failedRules: [
            {
              name: 'examples-present',
              passed: false,
              description: '当前版本缺少完整输入输出示例，调用方可能需要额外猜测格式。',
              suggestion: '补充一个包含 diff 片段与审查结论的完整示例。',
              diagnostics: [{ filename: 'SKILL.md', range: { start: 4, end: 8 } }],
            },
          ],
        },
        {
          version: 'v1',
          daysAgo: 16,
          description: '审查代码变更并给出修改建议。',
          body: '## 使用步骤\n\n1. 阅读 diff。\n2. 检查正确性与安全性。\n3. 给出修改建议。\n\n## 输出要求\n\n输出问题列表与建议。',
        },
      ],
    }),
    buildPrivateSkill({
      id: 'mock-sales-insights',
      name: 'sales-data-insights',
      description: '分析销售明细，识别增长驱动、异常波动与可跟进的机会。',
      createdDaysAgo: 18,
      versions: [
        {
          version: 'v1',
          daysAgo: 3,
          description: '分析销售明细，识别增长驱动、异常波动与可跟进的机会。',
          body: '## 使用步骤\n\n1. 确认销售明细的字段口径与时间窗口。\n2. 按区域、产品与渠道拆分，定位增长贡献项。\n3. 标记异常波动并给出验证建议。\n\n## 输出要求\n\n输出核心指标、增长驱动、异常列表与三条跟进建议。',
          extraFiles: {
            'references/metrics.md':
              '# 销售指标口径\n\n- GMV：成交金额，不含退款。\n- 转化率：成交客户数 / 有效线索数。\n',
          },
        },
      ],
    }),
    buildPrivateSkill({
      id: 'mock-meeting-minutes',
      name: 'meeting-minutes',
      description: '把会议纪要整理成决策记录、待办事项与风险跟踪表。',
      createdDaysAgo: 26,
      versions: [
        {
          version: 'v2',
          daysAgo: 4,
          description: '把会议纪要整理成决策记录、待办事项与风险跟踪表。',
          body: '## 使用步骤\n\n1. 区分讨论内容、最终决策与待确认问题。\n2. 将待办事项整理为负责人、截止时间与验收标准。\n3. 对未决风险给出下一次检查时间。\n\n## 输出要求\n\n输出决策记录、待办表与风险跟踪表。',
          security: neverScannedSecurity(),
        },
        {
          version: 'v1',
          daysAgo: 14,
          description: '整理会议纪要并提取待办事项。',
          body: '## 使用步骤\n\n1. 阅读会议记录。\n2. 提取决策和待办。\n3. 标注负责人。\n\n## 输出要求\n\n输出决策列表和待办列表。',
        },
      ],
    }),
    buildPrivateSkill({
      id: 'mock-dependency-audit',
      name: 'dependency-risk-audit',
      description: '检查依赖清单与许可证信息，标记高风险组件和升级优先级。',
      createdDaysAgo: 22,
      versions: [
        {
          version: 'v1',
          daysAgo: 6,
          description: '检查依赖清单与许可证信息，标记高风险组件和升级优先级。',
          body: '## 使用步骤\n\n1. 读取依赖清单与锁文件，识别直接依赖与传递依赖。\n2. 核对已知风险、许可证与维护状态。\n3. 按影响范围和升级成本排出优先级。\n\n## 输出要求\n\n输出风险组件表、许可证提示与升级顺序。',
          extraFiles: {
            'scripts/audit.sh':
              '#!/usr/bin/env bash\nset -euo pipefail\n\nTARGET="${1:-package.json}"\n# 演示脚本：直接拼接参数，安全扫描会给出提示\nbash -c "audit $TARGET"\n',
          },
          failedRules: [
            {
              name: 'script-safety',
              passed: false,
              description: '示例脚本直接拼接外部输入执行命令，缺少参数校验。',
              suggestion: '改为参数数组调用并校验 TARGET 是否位于允许目录内。',
              diagnostics: [{ filename: 'scripts/audit.sh', range: { start: 5, end: 7 } }],
            },
          ],
          security: securityWithIssue(at(1)),
        },
      ],
    }),
    buildPrivateSkill({
      id: 'mock-slide-outline',
      name: 'slide-outline-builder',
      description: '将主题与素材整理成逻辑完整的演示文稿分页大纲。',
      createdDaysAgo: 20,
      versions: [
        {
          version: 'v1',
          daysAgo: 7,
          description: '将主题与素材整理成逻辑完整的演示文稿分页大纲。',
          body: '## 使用步骤\n\n1. 明确演示目标、受众与时长。\n2. 按开场、核心论据、案例与结论组织页面。\n3. 为每页给出标题、要点与配图建议。\n\n## 输出要求\n\n输出分页大纲、每页核心信息与视觉建议。',
        },
      ],
    }),
    buildPrivateSkill({
      id: 'mock-bilingual-copy',
      name: 'bilingual-copy-review',
      description: '校对中英文产品文案，检查术语一致性、语气与本地化表达。',
      createdDaysAgo: 24,
      versions: [
        {
          version: 'v2',
          daysAgo: 8,
          description: '校对中英文产品文案，检查术语一致性、语气与本地化表达。',
          body: '## 使用步骤\n\n1. 建立术语表，确认产品名与功能名译法。\n2. 对照中英文版本检查语气、时态与信息完整度。\n3. 标记直译或本地化不自然的表达，并给出替代表达。\n\n## 输出要求\n\n输出问题列表、修改建议与术语表更新项。',
        },
        {
          version: 'v1',
          daysAgo: 19,
          description: '校对中英文产品文案并统一术语。',
          body: '## 使用步骤\n\n1. 对照中英文文案。\n2. 检查术语与语气。\n3. 给出修改建议。\n\n## 输出要求\n\n输出修改列表。',
        },
      ],
    }),
  ];

  const privateById = new Map(privateSkills.map((skill) => [skill.id, skill]));

  const spaces = [
    {
      id: 'space-product',
      name: '产品研发空间',
      description: '面向产品与研发团队的常用技能集合，覆盖发布说明、代码审查与周报汇总。',
      status: 'running',
      createdAt: at(30),
      updatedAt: at(1),
      project: 'mock-demo',
      bindings: [
        { skillId: 'mock-release-notes', version: 'v3' },
        { skillId: 'mock-code-review', version: 'v2' },
        { skillId: 'mock-weekly-report', version: 'v2' },
      ],
    },
    {
      id: 'space-growth',
      name: '增长运营空间',
      description: '增长与运营同学常用的数据分析、周报与演示大纲技能。',
      status: 'running',
      createdAt: at(27),
      updatedAt: at(2),
      project: 'mock-demo',
      bindings: [
        { skillId: 'mock-weekly-report', version: 'v1' },
        { skillId: 'mock-sales-insights', version: 'v1' },
        { skillId: 'mock-slide-outline', version: 'v1' },
      ],
    },
    {
      id: 'space-security',
      name: '安全合规空间',
      description: '安全与合规评审常用技能，包含依赖风险审计与代码审查清单。',
      status: 'running',
      createdAt: at(21),
      updatedAt: at(3),
      project: 'mock-demo',
      bindings: [
        { skillId: 'mock-dependency-audit', version: 'v1' },
        { skillId: 'mock-code-review', version: 'v1' },
      ],
    },
    {
      id: 'space-ops',
      name: '团队效率空间',
      description: '会议纪要、发布说明与双语文案校对等团队协作技能。',
      status: 'running',
      createdAt: at(19),
      updatedAt: at(4),
      project: 'mock-demo',
      bindings: [
        { skillId: 'mock-meeting-minutes', version: 'v2' },
        { skillId: 'mock-release-notes', version: 'v2' },
        { skillId: 'mock-bilingual-copy', version: 'v1' },
      ],
    },
  ];
  const spaceById = new Map(spaces.map((space) => [space.id, space]));

  // 已删除技能的 ID 也保留，避免旧页面误操作后来创建的同名技能。
  const issuedSkillIds = new Set(privateById.keys());
  function uniqueSkillId(base) {
    const normalized = sanitizeCloudSkillName(base, 'mock-skill');
    let id = `mock-${normalized}`;
    let counter = 2;
    while (issuedSkillIds.has(id)) {
      id = `mock-${normalized}-${counter}`;
      counter += 1;
    }
    issuedSkillIds.add(id);
    return id;
  }

  function getBinding(spaceId, skillId) {
    const space = spaceById.get(asText(spaceId).trim());
    if (!space) return '';
    return space.bindings.find((binding) => binding.skillId === skillId)?.version || '';
  }

  function bindSpace(spaceId, skillId, version) {
    const space = spaceById.get(asText(spaceId).trim());
    if (!space) return false;
    const existing = space.bindings.find((binding) => binding.skillId === skillId);
    if (existing) existing.version = version;
    else space.bindings.push({ skillId, version });
    space.updatedAt = Date.now();
    return true;
  }

  function unbind(space, skillId) {
    space.bindings = space.bindings.filter((binding) => binding.skillId !== skillId);
    space.updatedAt = Date.now();
  }

  function mapSpace(space) {
    const members = space.bindings.map((binding) => {
      const skill = privateById.get(binding.skillId);
      const version = skill?.versions.find((item) => item.version === binding.version) || skill?.versions[0];
      return {
        skillId: binding.skillId,
        skillName: skill?.name || binding.skillId,
        version: binding.version,
        description: version?.description || skill?.description || '',
        status: version?.status || 'running',
        isPublic: Boolean(skill?.isPublic),
        icon: skill?.icon || '',
      };
    });
    return {
      id: space.id,
      name: space.name,
      description: space.description,
      status: space.status || 'running',
      createdAt: space.createdAt,
      updatedAt: space.updatedAt,
      project: space.project || 'mock-demo',
      skillCount: members.length,
      members,
    };
  }

  function buildVersionRecord({
    version,
    description,
    license = '',
    skillMd,
    files,
    quality,
    security,
    createdAt = Date.now(),
  }) {
    return {
      version,
      status: 'running',
      createdAt,
      updatedAt: createdAt,
      description,
      license: typeof license === 'string' ? license : '',
      errorMessage: '',
      skillMd,
      files,
      digest: digestFiles(files),
      tosPath: `tos://mock-skillhub/mock/${version}/skill.zip`,
      bucket: 'mock-skillhub',
      quality: quality || makeQuality(),
      security: security || neverScannedSecurity(),
    };
  }

  function validateCreateSpaces(value) {
    const ids = normalizeSpaceIds(value);
    if (ids.some((id) => !spaceById.has(id))) {
      throw httpError(404, 'SPACE_NOT_FOUND', '目标空间已不存在，请刷新后重新选择');
    }
    return ids;
  }

  function bindNewSkillToSpaces(skillId, version, spaceIds) {
    const publishedTo = [];
    for (const spaceId of spaceIds) {
      if (bindSpace(spaceId, skillId, version)) publishedTo.push(spaceId);
    }
    return publishedTo;
  }

  return {
    meta() {
      return {
        stats: {
          square: squareSkills.length,
          private: privateSkills.length,
          spaces: spaces.length,
        },
      };
    },

    hasSquareSkill(id) {
      return squareById.has(String(id || ''));
    },

    importSquarePackage({
      squareId,
      name = '',
      description = '',
      files,
      skillMd = '',
      license = '',
      projectName = 'default',
      skillSpaces = [],
    } = {}) {
      const key = String(squareId || '').trim();
      if (!key) throw httpError(400, 'BAD_REQUEST', '缺少 squareId');
      const requestedSpaces = validateCreateSpaces(skillSpaces);
      const existing = privateSkills.find((skill) => skill.importedFrom === key);
      if (existing) {
        return { Id: existing.id, IdempotentId: existing.id, name: existing.name, description: existing.description };
      }
      if (!(files instanceof Map) || !files.size) throw httpError(400, 'BAD_PACKAGE', '技能包为空');
      const finalName = sanitizeCloudSkillName(name, `findskill-${key.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`);
      const finalDescription = preserveText(description) || finalName;
      const nextFiles = cloneFiles(files);
      const skillMdKey = locateSkillMd(nextFiles);
      validateSkillMap(nextFiles);
      const currentMd = String(skillMd || '').trim() || nextFiles.get(skillMdKey).toString('utf8');
      const nextMd = rewriteSkillMdMetadata(currentMd, {
        name: finalName,
        description: finalDescription,
        version: 'v1',
      });
      nextFiles.set(skillMdKey, Buffer.from(nextMd, 'utf8'));
      validateSkillMap(nextFiles);
      const normalizedLicense =
        (typeof license === 'string' ? license.trim() : '') || extractPackageLicense(nextMd, nextFiles);
      const id = uniqueSkillId(finalName);
      const now = Date.now();
      const version = buildVersionRecord({
        version: 'v1',
        description: finalDescription,
        license: normalizedLicense,
        skillMd: nextMd,
        files: nextFiles,
        createdAt: now,
      });
      const skill = {
        id,
        name: finalName,
        description: finalDescription,
        status: 'running',
        source: 'FindSkill',
        repoUrl: '',
        license: normalizedLicense,
        icon: '',
        isPublic: false,
        project: String(projectName || '').trim() || 'default',
        createdAt: now,
        updatedAt: now,
        versions: [version],
        importedFrom: key,
      };
      privateSkills.unshift(skill);
      privateById.set(id, skill);
      bindNewSkillToSpaces(id, 'v1', requestedSpaces);
      return { Id: id, IdempotentId: id, name: finalName, description: finalDescription };
    },

    fetchSquare({ q = '', page = 1, pageSize = 24 } = {}) {
      const size = Math.min(Math.max(Number(pageSize) || 24, 1), 48);
      const pageNumber = Math.max(Number(page) || 1, 1);
      const filtered = squareSkills.filter((skill) =>
        matchesQuery(
          [skill.name, skill.description, skill.id, skill.slug, skill.sourceType, skill.keywords, skill.source],
          q,
        ),
      );
      const start = (pageNumber - 1) * size;
      const items = filtered.slice(start, start + size).map(squareSummary);
      return {
        items,
        total: filtered.length,
        allTotal: squareSkills.length,
        totalKnown: true,
        hasMore: pageNumber * size < filtered.length,
        rawCount: items.length,
        page: pageNumber,
        pageSize: size,
        fetchedAt: Date.now(),
      };
    },

    fetchSquareDetail(id) {
      const skill = squareById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', `广场技能不存在: ${id}`);
      const summary = squareSummary(skill);
      const versionsInfo = skill.versions.map((entry) => ({
        version: entry.version,
        status: 'running',
        createdAt: entry.publishedAt,
        updatedAt: entry.publishedAt,
        description: skill.description,
        errorMessage: '',
        spaces: [],
      }));
      const latest = skill.versions[0];
      return {
        ...summary,
        detailSource: 'square',
        versionsInfo,
        versionsTruncated: false,
        versionsListError: null,
        spacesTruncated: false,
        spacesListError: null,
        version: {
          version: latest.version,
          status: 'running',
          skillMd: latest.skillMd,
          digest: latest.digest || '',
          tosPath: '',
          bucket: '',
          createdAt: latest.publishedAt,
          updatedAt: latest.publishedAt,
          description: skill.description,
          errorMessage: '',
        },
        filesCount: latest.files.size,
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
    },

    fetchSquarePackage(id) {
      const skill = squareById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', `广场技能不存在: ${id}`);
      return writeZip(cloneFiles(skill.versions[0].files));
    },

    fetchPrivate({ q = '' } = {}) {
      const filtered = privateSkills.filter((skill) =>
        matchesQuery([skill.name, skill.description, skill.id, skill.source, skill.license], q),
      );
      return {
        items: filtered.map(privateSummary),
        total: filtered.length,
        allTotal: privateSkills.length,
        fetchedAt: Date.now(),
      };
    },

    fetchSkillDetail(id, version = '') {
      const skill = privateById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', `技能不存在: ${id}`);
      const requested = version ? normalizeVersion(version) : '';
      if (version && !requested) throw httpError(404, 'VERSION_NOT_FOUND', `版本不存在: ${version}`);
      const selected = requested ? skill.versions.find((item) => item.version === requested) : skill.versions[0];
      if (!selected) throw httpError(404, 'VERSION_NOT_FOUND', `版本不存在: ${requested || version}`);

      const versionsInfo = skill.versions.map((entry) => ({
        version: entry.version,
        status: entry.status || 'running',
        createdAt: entry.createdAt,
        updatedAt: entry.updatedAt,
        description: entry.description,
        errorMessage: entry.errorMessage || '',
        spaces: spaces
          .filter((space) =>
            space.bindings.some((binding) => binding.skillId === id && binding.version === entry.version),
          )
          .map((space) => ({ spaceId: space.id, spaceName: space.name, version: entry.version })),
      }));

      const boundSpaces = spaces
        .filter((space) => space.bindings.some((binding) => binding.skillId === id))
        .map((space) => {
          const binding = space.bindings.find((item) => item.skillId === id);
          return {
            spaceId: space.id,
            spaceName: space.name,
            spaceDescription: space.description,
            version: binding?.version || selected.version,
          };
        });

      const summary = privateSummary(skill);
      const selectedLicense =
        typeof selected.license === 'string'
          ? selected.license
          : typeof skill.license === 'string'
            ? skill.license
            : '';
      return {
        ...summary,
        license: selectedLicense,
        detailSource: 'private',
        versionsInfo,
        versionsTruncated: false,
        versionsListError: null,
        spacesTruncated: false,
        spacesListError: null,
        version: {
          version: selected.version,
          status: selected.status || 'running',
          skillMd: selected.skillMd,
          digest: selected.digest,
          tosPath: selected.tosPath,
          bucket: selected.bucket,
          createdAt: selected.createdAt,
          updatedAt: selected.updatedAt,
          description: selected.description,
          errorMessage: selected.errorMessage || '',
        },
        spaces: boundSpaces,
        quality: selected.quality || makeQuality(),
        security: selected.security || cleanSecurity(),
        filesCount: selected.files.size,
      };
    },

    fetchSpaces({ q = '' } = {}) {
      const filtered = spaces.filter((space) => matchesQuery([space.name, space.description, space.id], q));
      return {
        items: filtered.map(mapSpace),
        total: filtered.length,
        allTotal: spaces.length,
        fetchedAt: Date.now(),
      };
    },

    fetchSpaceDetail(id) {
      const space = spaceById.get(id);
      if (!space) throw httpError(404, 'SPACE_NOT_FOUND', `技能空间不存在: ${id}`);
      return mapSpace(space);
    },

    createSpace({ name, description, projectName }) {
      if (spaces.some((space) => space.name === name)) {
        throw httpError(409, 'SPACE_EXISTS', '空间名称已存在');
      }
      const now = Date.now();
      const space = {
        id: 'space-' + crypto.randomUUID(),
        name,
        description,
        project: projectName || 'default',
        status: 'running',
        bindings: [],
        createdAt: now,
        updatedAt: now,
      };
      spaces.unshift(space);
      spaceById.set(space.id, space);
      return { id: space.id };
    },

    deleteSpace(id) {
      const space = spaceById.get(id);
      if (!space) throw httpError(404, 'SPACE_NOT_FOUND', '技能空间不存在');
      spaceById.delete(id);
      spaces.splice(spaces.indexOf(space), 1);
    },

    deleteSkill(id) {
      const skill = privateById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', '私有技能不存在');
      for (const space of spaces) {
        if (getBinding(space.id, id)) unbind(space, id);
      }
      privateById.delete(id);
      privateSkills.splice(privateSkills.indexOf(skill), 1);
    },

    removeMember(spaceId, skillId, expectedVersion) {
      const space = spaceById.get(spaceId);
      if (!space) throw httpError(404, 'SPACE_NOT_FOUND', '技能空间不存在');
      if (getBinding(spaceId, skillId) !== expectedVersion) {
        throw httpError(409, 'BINDING_CHANGED', '空间绑定已变化，请刷新后重试');
      }
      unbind(space, skillId);
    },

    publish(body = {}) {
      if (!body || typeof body !== 'object' || Array.isArray(body) || !Array.isArray(body.pairs)) {
        throw httpError(400, 'BAD_REQUEST', '发布请求必须提供 pairs 数组并逐项携带 expectedVersion');
      }
      const receipts = [];
      const validPairs = [];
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
        if (!hasExpected) expectedInvalid = true;
        else if (raw.expectedVersion === null) expectedVersion = null;
        else if (typeof raw.expectedVersion !== 'string') expectedInvalid = true;
        else {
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
          receipts.push({
            order: order++,
            spaceId: rawSpaceId,
            skillId: rawSkillId,
            version: rawVersion,
            status: 'failed',
            message,
          });
          continue;
        }
        validPairs.push({
          skillId: rawSkillId,
          version,
          spaceId: rawSpaceId,
          order: order++,
          expectedVersion,
        });
      }
      if (!validPairs.length && !receipts.length) {
        throw httpError(400, 'BAD_REQUEST', '需要提供有效的技能、版本与目标空间');
      }
      const grouped = new Map();
      for (const pair of validPairs) {
        const key = `${pair.spaceId}\u0000${pair.skillId}`;
        if (!grouped.has(key)) grouped.set(key, []);
        grouped.get(key).push(pair);
      }
      const pairs = [];
      for (const group of grouped.values()) {
        const signatures = new Set(group.map((pair) => JSON.stringify([pair.version, pair.expectedVersion])));
        if (group.length === 1 || signatures.size === 1) {
          pairs.push(group[0]);
          continue;
        }
        for (const pair of group) {
          receipts.push({
            order: pair.order,
            spaceId: pair.spaceId,
            skillId: pair.skillId,
            version: pair.version,
            status: 'failed',
            message: '同一技能与空间在请求中重复且目标版本或期望绑定不一致，未发布',
          });
        }
      }
      for (const pair of pairs) {
        const skill = privateById.get(pair.skillId);
        const space = spaceById.get(pair.spaceId);
        const latest = skill?.versions?.[0]?.version || '';
        let message = '';
        if (!skill) message = `技能不存在: ${pair.skillId}`;
        else if (!space) message = `目标空间不存在: ${pair.spaceId}`;
        else if (!skill.versions.some((item) => item.version === pair.version)) {
          message = `版本不存在: ${pair.version}`;
        } else {
          const current = getBinding(pair.spaceId, pair.skillId) || null;
          if (current !== pair.expectedVersion) {
            message = `空间当前绑定已变化（核对时为 ${pair.expectedVersion || '未绑定'}，当前为 ${current || '未绑定'}），未发布，请刷新后重新核对`;
          } else if (latest && pair.version !== latest) {
            message = `目标版本 ${pair.version} 不是技能当前最新版本（当前为 ${latest}），未发布，请刷新后重新核对`;
          }
        }
        if (message) {
          receipts.push({
            order: pair.order,
            spaceId: pair.spaceId,
            skillId: pair.skillId,
            version: pair.version,
            status: 'failed',
            message,
          });
          continue;
        }
        bindSpace(pair.spaceId, pair.skillId, pair.version);
        receipts.push({
          order: pair.order,
          spaceId: pair.spaceId,
          skillId: pair.skillId,
          version: pair.version,
          status: 'success',
        });
      }
      return receipts.sort((a, b) => a.order - b.order).map(({ order: _order, ...receipt }) => receipt);
    },

    createSkill(body = {}) {
      const projectName = asText(body.projectName).trim() || 'default';
      const requestedSpaces = validateCreateSpaces(body.skillSpaces);
      const source = asText(body.source).trim();
      let name = asText(body.name).trim();
      let description = preserveText(body.description);
      let files;
      let skillMd;
      let importedFrom = '';
      let license = '';

      if (body.squareId) {
        const squareId = String(body.squareId);
        const square = squareById.get(squareId);
        if (!square) throw httpError(404, 'SKILL_NOT_FOUND', `广场技能不存在: ${squareId}`);
        const existing = privateSkills.find((skill) => skill.importedFrom === squareId);
        if (existing) {
          return { Id: existing.id, IdempotentId: existing.id, name: existing.name, description: existing.description };
        }
        name = sanitizeCloudSkillName(
          name || square.name,
          `findskill-${squareId.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`,
        );
        description = description || square.description;
        const squareVersion = square.versions[0];
        files = cloneFiles(squareVersion.files);
        const skillMdKey = locateSkillMd(files);
        validateSkillMap(files);
        const currentMd = files.get(skillMdKey).toString('utf8');
        skillMd = rewriteSkillMdMetadata(currentMd, { name, description, version: 'v1' });
        files.set(skillMdKey, Buffer.from(skillMd, 'utf8'));
        validateSkillMap(files);
        importedFrom = squareId;
        license =
          extractPackageLicense(skillMd, files) || (typeof square.license === 'string' ? square.license.trim() : '');
      } else if (source === 'write' || (!source && body.skillMd)) {
        const rawMd = String(body.skillMd || '');
        validateRawFrontmatterTypes(rawMd);
        const provisional = rewriteSkillMdMetadata(rawMd, { name, description });
        const meta = validateSkillMap(new Map([['SKILL.md', Buffer.from(provisional, 'utf8')]]));
        name = name || meta.frontmatter.name;
        description = description || meta.frontmatter.description;
        license = typeof meta.frontmatter.license === 'string' ? meta.frontmatter.license.trim() : '';
        validateCloudSkillName(name);
        const built = buildSkillPackageFromWrite(rawMd, { name, description, version: 'v1' });
        files = built.files;
        skillMd = built.skillMd;
      } else if (source === 'zip' || body.zipBase64) {
        const zipBuffer = decodeSkillZipBase64(body.zipBase64 || body.zipFile);
        let parsed;
        try {
          parsed = readZip(zipBuffer);
        } catch (error) {
          throw httpError(400, error.code || 'BAD_ZIP', error.message || 'ZIP 解析失败');
        }
        const meta = validateSkillMap(parsed);
        name = name || meta.frontmatter.name;
        description = description || meta.frontmatter.description;
        license = typeof meta.frontmatter.license === 'string' ? meta.frontmatter.license.trim() : '';
        validateCloudSkillName(name);
        const built = buildSkillPackageFromZip(zipBuffer, { name, description, version: 'v1' });
        files = built.files;
        skillMd = built.skillMd;
        license = extractPackageLicense(skillMd, files) || license;
      } else if (body.tosUrl) {
        validateTosUrl(body.tosUrl);
        if (!name) throw httpError(400, 'SKILL_NAME_REQUIRED', '使用 TOS 地址创建技能时需要提供名称');
        validateCloudSkillName(name);
        description = description || name;
        const built = buildSkillPackageFromWrite(
          skillMdTemplate({
            name,
            description,
            version: 'v1',
            body: `## 说明\n\n该演示技能引用自 TOS 地址：${body.tosUrl}\n\n## 使用步骤\n\n1. 读取技能包内的说明文件。\n2. 按 frontmatter 描述的场景调用。`,
          }),
          { name, description, version: 'v1' },
        );
        files = built.files;
        skillMd = built.skillMd;
      } else {
        throw httpError(400, 'BAD_REQUEST', '需要提供 skillMd、zipBase64、squareId 或 tosUrl');
      }

      const id = uniqueSkillId(name);
      const now = Date.now();
      const version = buildVersionRecord({
        version: 'v1',
        description,
        license,
        skillMd,
        files,
        createdAt: now,
      });
      const skill = {
        id,
        name,
        description,
        status: 'running',
        source: importedFrom ? 'FindSkill Mock' : 'AgentKit SkillHub Mock',
        repoUrl: '',
        license,
        icon: '',
        isPublic: false,
        project: projectName,
        createdAt: now,
        updatedAt: now,
        versions: [version],
        importedFrom,
      };
      privateSkills.unshift(skill);
      privateById.set(id, skill);
      bindNewSkillToSpaces(id, 'v1', requestedSpaces);
      return { Id: id, IdempotentId: id, name, description };
    },

    updateSkill(id, body = {}) {
      const skill = privateById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', `技能不存在: ${id}`);
      const current = skill.versions[0];
      if (!current) throw httpError(400, 'NO_BASE_VERSION', '当前技能没有可编辑的版本');
      const requestedSpaces = normalizeSpaceIds(body.skillSpaces);
      let expectedSpaceVersions = null;
      let bindingSnapshotError = '';
      if (requestedSpaces.length && body.expectedSpaceVersions !== undefined && body.expectedSpaceVersions !== null) {
        if (typeof body.expectedSpaceVersions !== 'object' || Array.isArray(body.expectedSpaceVersions)) {
          throw httpError(400, 'BAD_REQUEST', '期望空间绑定结构非法');
        }
        const normalizedProvided = new Map();
        for (const [rawKey, rawValue] of Object.entries(body.expectedSpaceVersions)) {
          const key = rawKey.trim();
          if (!key) continue;
          if (normalizedProvided.has(key)) {
            throw httpError(400, 'BAD_REQUEST', `空间 ${key} 的期望绑定存在重复记录`);
          }
          normalizedProvided.set(key, rawValue);
        }
        expectedSpaceVersions = new Map();
        for (const spaceId of requestedSpaces) {
          if (
            !normalizedProvided.has(spaceId) ||
            (normalizedProvided.get(spaceId) !== null && typeof normalizedProvided.get(spaceId) !== 'string')
          ) {
            throw httpError(400, 'BAD_REQUEST', `缺少空间 ${spaceId} 的期望绑定版本（已确认未绑定请传 null）`);
          }
          const rawExpected = normalizedProvided.get(spaceId);
          if (rawExpected === null) {
            expectedSpaceVersions.set(spaceId, null);
          } else {
            const trimmed = rawExpected.trim();
            if (!trimmed)
              throw httpError(400, 'BAD_REQUEST', `空间 ${spaceId} 的期望绑定版本不能为空串，已确认未绑定请传 null`);
            const normalized = normalizeVersion(trimmed);
            if (!normalized) throw httpError(400, 'BAD_REQUEST', `空间 ${spaceId} 的期望绑定版本非法`);
            expectedSpaceVersions.set(spaceId, normalized);
          }
        }
      } else if (requestedSpaces.length) {
        // 与真实路径一致：省略 expectedSpaceVersions 时按当前绑定生成快照，任一空间异常则不发布。
        expectedSpaceVersions = new Map();
        for (const spaceId of requestedSpaces) {
          const space = spaceById.get(spaceId);
          if (!space) {
            bindingSnapshotError = `目标空间不存在：${spaceId}，未执行空间发布`;
            break;
          }
          expectedSpaceVersions.set(spaceId, getBinding(spaceId, id) || null);
        }
      }
      let description = body.description !== undefined ? preserveText(body.description) : skill.description;
      const source = asText(body.source).trim();
      let nextFiles;
      let nextSkillMd;
      let unchanged = false;
      let tosPath = '';

      if (source === 'write' || (!source && body.skillMd !== undefined)) {
        const baseVersion = body.baseVersion
          ? skill.versions.find((item) => item.version === body.baseVersion)
          : current;
        if (!baseVersion) throw httpError(404, 'VERSION_NOT_FOUND', `版本不存在: ${body.baseVersion}`);
        const files = cloneFiles(baseVersion.files);
        const skillMdKey = locateSkillMd(files);
        const currentMd = files.get(skillMdKey).toString('utf8');
        const nextRaw = body.skillMd !== undefined ? String(body.skillMd || '') : currentMd;
        if (!nextRaw.trim()) throw httpError(400, 'SKILL_MD_REQUIRED', 'SKILL.md 内容不能为空');
        validateRawFrontmatterTypes(nextRaw);
        if (body.description === undefined) {
          const parsedNext = parseFrontmatter(nextRaw).data;
          if (typeof parsedNext.description === 'string') description = parsedNext.description;
        }
        const provisional = rewriteSkillMdMetadata(nextRaw, { name: skill.name, description });
        validateSkillMap(new Map([['SKILL.md', Buffer.from(provisional, 'utf8')]]));
        unchanged =
          baseVersion.version === current.version &&
          nextRaw.trim() === currentMd.trim() &&
          description === skill.description;
        if (unchanged) {
          return { id, version: current.version, unchanged: true, publishedTo: [], publishError: '' };
        }
        const nextVersion = nextStandardVersion(skill);
        nextSkillMd = rewriteSkillMdMetadata(nextRaw, { name: skill.name, description, version: nextVersion });
        validateSkillMap(new Map([['SKILL.md', Buffer.from(nextSkillMd, 'utf8')]]));
        files.set(skillMdKey, Buffer.from(nextSkillMd, 'utf8'));
        nextFiles = files;
      } else if (source === 'zip' || body.zipBase64) {
        const zipBuffer = decodeSkillZipBase64(body.zipBase64 || body.zipFile);
        const comparable = buildSkillPackageFromZip(zipBuffer, {
          name: skill.name,
          description,
          version: current.version,
        });
        const sameFiles =
          comparable.files.size === current.files.size &&
          [...comparable.files.entries()].every(
            ([name, data]) => current.files.has(name) && Buffer.compare(current.files.get(name), data) === 0,
          );
        unchanged = sameFiles && description === skill.description;
        if (unchanged) {
          return { id, version: current.version, unchanged: true, publishedTo: [], publishError: '' };
        }
        const nextVersion = nextStandardVersion(skill);
        const built = buildSkillPackageFromZip(zipBuffer, { name: skill.name, description, version: nextVersion });
        nextFiles = built.files;
        nextSkillMd = built.skillMd;
        validateSkillMap(nextFiles);
      } else if (body.tosUrl) {
        tosPath = validateTosUrl(body.tosUrl);
        const nextVersion = nextStandardVersion(skill);
        nextFiles = cloneFiles(current.files);
        const skillMdKey = locateSkillMd(nextFiles);
        const currentMd = nextFiles.get(skillMdKey).toString('utf8');
        nextSkillMd = rewriteSkillMdMetadata(currentMd, { name: skill.name, description, version: nextVersion });
        nextFiles.set(skillMdKey, Buffer.from(nextSkillMd, 'utf8'));
        validateSkillMap(nextFiles);
      } else {
        throw httpError(400, 'BAD_REQUEST', '需要提供 skillMd、zipBase64 或 tosUrl');
      }

      const nextVersion = nextStandardVersion(skill);
      // 许可证以新版本 SKILL.md 声明为准；仅 _meta.json 声明时保留其值，显式删除且无元数据声明才清空。
      const nextLicense = extractPackageLicense(nextSkillMd, nextFiles);
      const record = buildVersionRecord({
        version: nextVersion,
        description,
        license: nextLicense,
        skillMd: nextSkillMd,
        files: nextFiles,
        createdAt: Date.now(),
      });
      if (tosPath) record.tosPath = tosPath;
      skill.versions.unshift(record);
      skill.description = description;
      skill.license = nextLicense;
      skill.updatedAt = record.updatedAt;
      const publishedTo = [];
      const publishErrors = [];
      if (!bindingSnapshotError) {
        for (const spaceId of requestedSpaces) {
          const space = spaceById.get(spaceId);
          if (!space) {
            publishErrors.push(`${spaceId}：目标空间不存在，未发布`);
            continue;
          }
          if (expectedSpaceVersions) {
            const currentBinding = getBinding(spaceId, id) || null;
            const expected = expectedSpaceVersions.get(spaceId) ?? null;
            if (currentBinding !== expected) {
              publishErrors.push(
                `${spaceId}：空间当前绑定已变化（核对时为 ${expected || '未绑定'}，当前为 ${currentBinding || '未绑定'}），未发布，请刷新后重新核对`,
              );
              continue;
            }
          }
          if (bindSpace(spaceId, id, nextVersion)) publishedTo.push(spaceId);
        }
      }
      const publishError = bindingSnapshotError || publishErrors.join('；');
      return { id, version: nextVersion, unchanged: false, publishedTo, publishError };
    },

    retrySecurity(id, version) {
      const skill = privateById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', `技能不存在: ${id}`);
      const normalized = normalizeVersion(version);
      if (!normalized) throw httpError(400, 'BAD_REQUEST', '缺少 version');
      const record = skill.versions.find((item) => item.version === normalized);
      if (!record) throw httpError(404, 'VERSION_NOT_FOUND', `版本不存在: ${normalized}`);
      record.security = cleanSecurity(new Date().toISOString());
      return { Success: true };
    },

    downloadUrl(id, version, origin) {
      const skill = privateById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', `技能不存在: ${id}`);
      const normalized = normalizeVersion(version);
      if (!normalized || !skill.versions.some((item) => item.version === normalized)) {
        throw httpError(404, 'VERSION_NOT_FOUND', `版本不存在: ${version}`);
      }
      return { SignedUrl: `${origin}/api/mock/package/${encodeURIComponent(id)}/${encodeURIComponent(normalized)}` };
    },

    fetchPrivatePackage(id, version) {
      const skill = privateById.get(id);
      if (!skill) throw httpError(404, 'SKILL_NOT_FOUND', `技能不存在: ${id}`);
      const normalized = normalizeVersion(version);
      const record = skill.versions.find((item) => item.version === normalized);
      if (!record) throw httpError(404, 'VERSION_NOT_FOUND', `版本不存在: ${version}`);
      return writeZip(cloneFiles(record.files));
    },
  };
}
