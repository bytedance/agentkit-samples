#!/usr/bin/env node
/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { readDirectorySkill, readZipSkill, validateSkillFiles, writeSkillFilesAtomic } from '../lib/skill.mjs';
import { readZip } from '../lib/zip.mjs';

const HOSTS = {
  'claude-code': () => path.join(os.homedir(), '.claude', 'skills'),
  trae: () => path.resolve(process.cwd(), '.trae', 'skills'),
  codex: () => path.join(os.homedir(), '.codex', 'skills'),
  cursor: () => path.resolve(process.cwd(), '.cursor', 'skills'),
  opencode: () => path.join(os.homedir(), '.config', 'opencode', 'skills'),
};

const HELP = `AgentKit SkillHub CLI — 自建 AgentKit SkillHub 端点配套命令行

用法:
  skillhub search [query] [--source all|square|private] [--space <spaceId>] [--limit N] [--json]
  skillhub show <skillId> [--version <v>] [--source square|private] [--json]
  skillhub install <skillId> [--version <v>] [--source square|private] [--host claude-code|trae|codex|cursor|opencode] [--dir <path>] [--as <name>] [--force] [--json]
  skillhub validate <zipFile|directory> [--json]
  skillhub hosts
  skillhub config set-url <url>

全局选项:
  --url <baseUrl>    AgentKit SkillHub BFF 地址（默认读取 SKILLHUB_URL 或 ~/.config/skillhub/config.json，缺省 http://127.0.0.1:4173）
  -h, --help         显示帮助
`;

const VALUE_FLAGS = new Set(['url', 'source', 'space', 'limit', 'version', 'host', 'dir', 'as']);

function parseBoolFlag(key, raw) {
  const value = String(raw).trim().toLowerCase();
  if (value === 'true' || value === '1') return true;
  if (value === 'false' || value === '0') return false;
  throw new Error(`选项 --${key} 需要布尔值 true/false（收到 ${JSON.stringify(raw)}）`);
}

function parseArgs(argv) {
  const positional = [];
  const flags = {};
  const bools = new Set(['json', 'force', 'help']);
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '-h') flags.help = true;
    else if (a.startsWith('--')) {
      const eq = a.indexOf('=');
      if (eq > 0) {
        const key = a.slice(2, eq);
        const value = a.slice(eq + 1);
        if (!bools.has(key) && !VALUE_FLAGS.has(key)) throw new Error(`未知选项: --${key}`);
        if (bools.has(key)) {
          if (!value) throw new Error(`选项 --${key} 缺少值`);
          flags[key] = parseBoolFlag(key, value);
        } else if (!value) {
          throw new Error(`选项 --${key} 缺少值`);
        } else {
          flags[key] = value;
        }
      } else {
        const key = a.slice(2);
        if (!bools.has(key) && !VALUE_FLAGS.has(key)) throw new Error(`未知选项: --${key}`);
        if (bools.has(key)) {
          const next = argv[i + 1];
          if (next !== undefined && /^(true|false|1|0)$/i.test(next)) {
            flags[key] = parseBoolFlag(key, next);
            i += 1;
          } else {
            flags[key] = true;
          }
        } else {
          const next = argv[i + 1];
          if (next === undefined || next.startsWith('--')) {
            throw new Error(`选项 --${key} 缺少值`);
          }
          flags[key] = next;
          i += 1;
        }
      }
    } else positional.push(a);
  }
  return { positional, flags };
}

function wantsJsonOutput(argv) {
  let json = false;
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--json') {
      const next = argv[i + 1];
      if (next !== undefined && /^(true|false|1|0)$/i.test(next)) {
        json = /^(true|1)$/i.test(next);
        i += 1;
      } else {
        json = true;
      }
    } else if (a.startsWith('--json=')) {
      const value = a.slice('--json='.length).trim().toLowerCase();
      if (value === 'true' || value === '1') json = true;
      else if (value === 'false' || value === '0') json = false;
    }
  }
  return json;
}

function assertSourceFlag(cmd, flags) {
  if (flags.source === undefined) return '';
  if (flags.source === true || flags.source === '') throw new Error(`选项 --source 缺少值`);
  const value = String(flags.source);
  const allowed = cmd === 'search' ? ['all', 'square', 'private'] : ['square', 'private'];
  if (!allowed.includes(value)) {
    throw new Error(`不支持的 source: ${value}（可选: ${allowed.join(', ')}）`);
  }
  return value;
}

function assertPositionalLimit(positional, max, usage) {
  if (positional.length > max) {
    const extra = positional.slice(max).join(' ');
    throw new Error(`多余的参数: ${extra}（用法: ${usage}）`);
  }
}

function assertVersionFormat(raw) {
  const version = String(raw ?? '').trim();
  if (!version) throw new Error('版本号不能为空');
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(version) || version === 'v') {
    throw new Error(`版本号非法: ${JSON.stringify(raw)}（仅允许字母、数字、点、下划线和连字符）`);
  }
  return version;
}

function squareCurrentVersion(detail) {
  return String(detail?.version?.version || detail?.latestVersion || 'latest').trim() || 'latest';
}

function resolveSquareVersion(detail, requested) {
  const current = squareCurrentVersion(detail);
  if (!requested || requested === 'latest') return current;
  if (requested !== current) {
    throw Object.assign(
      new Error(`版本不存在: 广场技能仅支持当前版本 ${current}；历史版本 ${requested} 暂不支持按版本查看或下载`),
      { code: 'VERSION_NOT_FOUND' },
    );
  }
  return current;
}

function qualityFailed(quality) {
  if (!quality || quality.unavailable) return false;
  if (quality.error) return true;
  return !Array.isArray(quality.ruleResults) || quality.ruleResults.length === 0;
}

function resolveBaseUrl(flags) {
  if (flags.url) return flags.url.replace(/\/+$/, '');
  if (process.env.SKILLHUB_URL) return process.env.SKILLHUB_URL.replace(/\/+$/, '');
  const cfg = path.join(os.homedir(), '.config', 'skillhub', 'config.json');
  if (fs.existsSync(cfg)) {
    try {
      const data = JSON.parse(fs.readFileSync(cfg, 'utf8'));
      if (data.url) return String(data.url).replace(/\/+$/, '');
    } catch {
      throw new Error(`无法解析配置文件 ${cfg}`);
    }
  }
  return 'http://127.0.0.1:4173';
}

async function apiJson(baseUrl, pathname, { timeoutMs = 30000 } = {}) {
  const url = `${baseUrl}${pathname}`;
  let res;
  try {
    res = await fetch(url, { headers: { accept: 'application/json' }, signal: AbortSignal.timeout(timeoutMs) });
  } catch (err) {
    const e = new Error(`无法连接 AgentKit SkillHub 服务 ${baseUrl}（${err.message}）`);
    e.code = 'NETWORK_ERROR';
    throw e;
  }
  let payload = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }
  if (!res.ok) {
    const info = payload?.error || {};
    const e = new Error(info.message || `请求失败（HTTP ${res.status}）`);
    e.code = info.code || 'HTTP_ERROR';
    e.status = res.status;
    throw e;
  }
  return payload;
}

function printSkillTable(items) {
  if (!items.length) {
    console.log('没有匹配的技能。');
    return;
  }
  const rows = items.map((s) => [
    s.name || '',
    s.id || '',
    s.latestVersion || s.version || '',
    s.latestStatus || s.status || '',
    s.source || s.project || '',
  ]);
  const widths = [32, 28, 10, 10, 24];
  const fmt = (row) =>
    row
      .map((c, i) =>
        String(c || '')
          .slice(0, widths[i])
          .padEnd(widths[i]),
      )
      .join('  ')
      .trimEnd();
  console.log(fmt(['NAME', 'ID', 'VERSION', 'STATUS', 'SOURCE']));
  console.log(widths.map((w) => '-'.repeat(w)).join('  '));
  for (const r of rows) console.log(fmt(r));
}

async function cmdSearch(baseUrl, positional, flags) {
  const query = positional[1] || '';
  const rawLimit = flags.limit === undefined ? '20' : flags.limit;
  const limit = Number(rawLimit);
  const source = assertSourceFlag('search', flags) || 'all';
  if (!Number.isInteger(limit) || limit < 1) {
    throw new Error(`--limit 必须是正整数: ${flags.limit}`);
  }
  if (flags.space !== undefined) {
    const spaceId = String(flags.space ?? '').trim();
    if (!spaceId) throw new Error('选项 --space 不能为空');
    const space = await apiJson(baseUrl, `/api/spaces/${encodeURIComponent(spaceId)}`);
    const needle = query.toLowerCase();
    let items = (space.members || []).map((m) => ({
      id: m.skillId,
      name: m.skillName || m.skillId,
      description: m.description || '',
      latestVersion: m.version,
      version: m.version,
      latestStatus: m.status,
      status: m.status,
      source: space.name,
    }));
    if (needle) items = items.filter((s) => `${s.name} ${s.description} ${s.id}`.toLowerCase().includes(needle));
    items = items.slice(0, limit);
    if (flags.json) {
      console.log(JSON.stringify({ space: { id: space.id, name: space.name }, items }, null, 2));
    } else {
      console.log(`空间 ${space.name} (${space.id}) · ${items.length} 个技能`);
      printSkillTable(items);
    }
    return;
  }
  const collections = [];
  if (source === 'all' || source === 'square') {
    const pageSize = Math.min(Math.max(limit, 1), 48);
    let page = 1;
    const squareItems = [];
    while (squareItems.length < limit) {
      if (page > 1000) throw new Error('广场搜索结果分页超过上限，拒绝静默截断');
      const res = await apiJson(
        baseUrl,
        `/api/square?q=${encodeURIComponent(query)}&page=${page}&pageSize=${pageSize}`,
      );
      const batch = Array.isArray(res.items) ? res.items : [];
      squareItems.push(...batch);
      const total = Number(res.total || 0);
      const totalKnown = res.totalKnown !== false;
      const hasMore =
        typeof res.hasMore === 'boolean'
          ? res.hasMore
          : res.rawCount !== undefined
            ? Number(res.rawCount) >= pageSize
            : batch.length >= pageSize;
      if (!hasMore) break;
      // 上游未返回总数时，total 只是当前已读取条数，不能拿来当作停止翻页的依据。
      if (totalKnown && total && squareItems.length >= total) break;
      page += 1;
    }
    collections.push(...squareItems.slice(0, limit).map((s) => ({ ...s, origin: 'square' })));
  }
  if (source === 'all' || source === 'private') {
    const res = await apiJson(baseUrl, `/api/skills?q=${encodeURIComponent(query)}`);
    collections.push(...res.items.map((s) => ({ ...s, origin: 'private' })));
  }
  const items = collections.slice(0, limit);
  if (flags.json) {
    console.log(JSON.stringify({ query, items }, null, 2));
  } else {
    console.log(`检索 "${query || '*'}" · 显示 ${items.length} / ${collections.length} 个技能`);
    printSkillTable(items);
  }
}

async function cmdShow(baseUrl, positional, flags) {
  const id = positional[1];
  if (!id) throw new Error('用法: skillhub show <skillId>');
  const sourceFlag = assertSourceFlag('show', flags);
  if (flags.space !== undefined) {
    throw new Error('show 不支持 --space（--space 仅用于 search）');
  }
  const isSquare = sourceFlag === 'square';
  const requestedVersion = flags.version !== undefined ? assertVersionFormat(flags.version) : '';
  const detail = isSquare
    ? await apiJson(baseUrl, `/api/square/${encodeURIComponent(id)}`)
    : await apiJson(
        baseUrl,
        `/api/skills/${encodeURIComponent(id)}${requestedVersion ? `?version=${encodeURIComponent(requestedVersion)}` : ''}`,
      );
  if (isSquare) resolveSquareVersion(detail, requestedVersion);
  if (!isSquare && !requestedVersion && detail.latestVersionInvalid) {
    throw new Error('无法确定技能最新版本，请使用 --version 显式指定版本');
  }
  if (!isSquare && requestedVersion && detail.version?.version && detail.version.version !== requestedVersion) {
    throw Object.assign(new Error(`版本不存在: ${requestedVersion}（上游返回 ${detail.version.version}）`), {
      code: 'VERSION_NOT_FOUND',
    });
  }
  let exitCode = 0;
  if (flags.json) {
    console.log(JSON.stringify(detail, null, 2));
    if (!isSquare && (qualityFailed(detail.quality) || detail.security?.error)) exitCode = 1;
    return exitCode;
  }
  console.log(`${detail.name}  (${detail.id})`);
  console.log(`版本: ${detail.version?.version || '-'}  来源: ${detail.detailSource}  状态: ${detail.latestStatus}`);
  console.log(`描述: ${detail.description || '-'}`);
  console.log(
    isSquare
      ? `安装: skillhub install ${detail.id} --source square --host claude-code`
      : `安装: skillhub install ${detail.id} --version ${detail.version?.version || '<version>'} --host claude-code`,
  );
  if (!isSquare) {
    if (detail.quality?.unavailable) {
      console.log('质量检查: 共享技能未提供');
    } else if (qualityFailed(detail.quality)) {
      const code = detail.quality?.error?.code || 'QUALITY_CHECK_EMPTY';
      const message = detail.quality?.error?.message || '质量检查未返回有效的规则结果';
      console.log(`质量检查: 失败（${code}）${message ? ` - ${message}` : ''}`);
      exitCode = 1;
    } else {
      const failed = (detail.quality?.ruleResults || []).filter((r) => !r.passed);
      console.log(`质量检查: ${failed.length ? `${failed.length} 项提示` : '通过'}`);
    }
    if (detail.security?.unavailable) console.log('安全扫描: 共享技能未执行');
    else if (detail.security?.error) {
      console.log(`安全扫描: 状态读取失败（${detail.security.error.code || 'SCAN_UNAVAILABLE'}）`);
      exitCode = 1;
    } else
      console.log(`安全扫描: ${detail.security?.status || '-'}${detail.security?.neverScanned ? '（未扫描）' : ''}`);
  }
  console.log('\n--- SKILL.md ---\n');
  console.log(detail.version?.skillMd || '(空)');
  return exitCode;
}

async function cmdInstall(baseUrl, positional, flags) {
  const id = positional[1];
  if (!id) throw new Error('用法: skillhub install <skillId> [--version <v>] [--host claude-code]');
  const sourceFlag = assertSourceFlag('install', flags);
  if (flags.space !== undefined) {
    throw new Error('install 不支持 --space（--space 仅用于 search）');
  }
  const host = flags.host || 'claude-code';
  if (!HOSTS[host]) {
    throw new Error(`不支持的 host: ${host}（可选: ${Object.keys(HOSTS).join(', ')}）`);
  }
  const isSquare = sourceFlag === 'square';
  const requestedVersion = flags.version !== undefined ? assertVersionFormat(flags.version) : '';
  let version = requestedVersion;
  let skillName = (flags.as || '').trim();
  const detail = await apiJson(
    baseUrl,
    isSquare
      ? `/api/square/${encodeURIComponent(id)}`
      : `/api/skills/${encodeURIComponent(id)}${requestedVersion ? `?version=${encodeURIComponent(requestedVersion)}` : ''}`,
  );
  if (isSquare) {
    version = resolveSquareVersion(detail, version);
  } else {
    if (!requestedVersion && detail.latestVersionInvalid) {
      throw new Error('无法确定技能最新版本，请使用 --version 显式指定版本');
    }
    if (version && detail.version?.version && detail.version.version !== version) {
      throw Object.assign(new Error(`版本不存在: ${version}（上游返回 ${detail.version.version}）`), {
        code: 'VERSION_NOT_FOUND',
      });
    }
    if (!version) version = detail.version?.version || detail.latestVersion;
  }
  if (!skillName) skillName = detail.name;
  if (!version) throw new Error('无法确定技能版本，请传 --version');
  let buf;
  if (isSquare) {
    const res = await fetch(
      `${baseUrl}/api/square/${encodeURIComponent(id)}/package?version=${encodeURIComponent(version)}`,
      {
        signal: AbortSignal.timeout(60000),
      },
    );
    if (!res.ok) {
      let message = `下载 FindSkill 技能包失败（HTTP ${res.status}）`;
      try {
        const payload = await res.json();
        message = payload?.error?.message || message;
      } catch {
        // ignore non-json
      }
      throw new Error(message);
    }
    buf = Buffer.from(await res.arrayBuffer());
  } else {
    let dl;
    try {
      dl = await apiJson(baseUrl, `/api/download/${encodeURIComponent(id)}/${encodeURIComponent(version)}`);
    } catch (err) {
      if (err.code === 'READONLY_MODE_BLOCKED') {
        throw new Error(
          '当前 AgentKit SkillHub 为只读模式，服务端已阻断下载；请以可写模式启动 BFF，或直接拉取技能包。',
        );
      }
      throw err;
    }
    const signedUrl = dl.SignedUrl || dl.signedUrl || dl.url;
    if (!signedUrl) throw new Error('下载接口未返回签名地址');
    let parsed;
    try {
      parsed = new URL(signedUrl);
    } catch {
      throw new Error('下载地址非法');
    }
    if (!/^https?:$/.test(parsed.protocol)) throw new Error('仅允许 http/https 下载地址');
    const res = await fetch(signedUrl, { signal: AbortSignal.timeout(60000) });
    if (!res.ok) throw new Error(`下载技能包失败（HTTP ${res.status}）`);
    buf = Buffer.from(await res.arrayBuffer());
  }
  if (buf.length > 60 * 1024 * 1024) throw new Error('技能包超过 60MB 限制');
  const { files, meta } = readZipSkill(buf, validateSkillFiles);
  const finalName = skillName || meta.skill.name;
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(finalName)) throw new Error(`目标目录名非法: ${finalName}`);
  const root = flags.dir ? path.resolve(flags.dir) : HOSTS[host]();
  const target = path.join(root, finalName);
  const rootResolved = path.resolve(root);
  const rootPrefix = rootResolved.endsWith(path.sep) ? rootResolved : `${rootResolved}${path.sep}`;
  if (!path.resolve(target).startsWith(rootPrefix)) throw new Error('目标路径越界');
  const written = writeSkillFilesAtomic(files, meta, target, { force: flags.force === true });
  const result = {
    ok: true,
    id,
    version,
    packageVersion: meta.skill.version || '',
    name: meta.skill.name,
    description: meta.skill.description,
    host,
    installedTo: written,
    files: meta.files.length,
  };
  if (flags.json) console.log(JSON.stringify(result, null, 2));
  else {
    console.log(`已安装 ${meta.skill.name} (${version}) → ${written}`);
    console.log(`✓ UTF-8 / frontmatter / 路径安全校验通过（${meta.files.length} 个文件，原子落盘）`);
  }
}

async function cmdValidate(positional, flags) {
  const target = positional[1];
  if (!target) throw new Error('用法: skillhub validate <zipFile|directory>');
  const full = path.resolve(target);
  if (!fs.existsSync(full)) throw new Error(`路径不存在: ${target}`);
  let result;
  if (fs.statSync(full).isDirectory()) {
    const { files, meta } = readDirectorySkill(full, validateSkillFiles);
    result = { ok: true, kind: 'directory', path: full, ...meta, fileCount: files.size };
  } else {
    const buf = fs.readFileSync(full);
    if (buf.length > 60 * 1024 * 1024) throw new Error('ZIP 超过 60MB 限制');
    readZip(buf); // explicit structure check
    const { files, meta } = readZipSkill(buf, validateSkillFiles);
    result = { ok: true, kind: 'zip', path: full, ...meta, fileCount: files.size };
  }
  if (flags.json) console.log(JSON.stringify(result, null, 2));
  else {
    console.log(`✓ 校验通过: ${result.skill.name}`);
    console.log(`description: ${result.skill.description}`);
    console.log(`files: ${result.fileCount}`);
  }
}

function cmdHosts() {
  for (const [key, fn] of Object.entries(HOSTS)) console.log(`${key.padEnd(12)} ${fn()}`);
}

function cmdConfig(positional) {
  const sub = positional[1];
  if (sub === 'set-url') {
    const url = positional[2];
    if (!url) throw new Error('用法: skillhub config set-url <url>');
    const parsed = new URL(url);
    if (!/^https?:$/.test(parsed.protocol)) throw new Error('URL 必须是 http(s)');
    const dir = path.join(os.homedir(), '.config', 'skillhub');
    fs.mkdirSync(dir, { recursive: true });
    const cfg = path.join(dir, 'config.json');
    let prev = {};
    if (fs.existsSync(cfg)) {
      try {
        prev = JSON.parse(fs.readFileSync(cfg, 'utf8'));
      } catch {
        prev = {};
      }
    }
    fs.writeFileSync(cfg, `${JSON.stringify({ ...prev, url: url.replace(/\/+$/, '') }, null, 2)}\n`, { mode: 0o600 });
    console.log(`已保存 AgentKit SkillHub 地址: ${url}`);
    return;
  }
  const cfg = path.join(os.homedir(), '.config', 'skillhub', 'config.json');
  console.log(cfg);
  if (fs.existsSync(cfg)) console.log(fs.readFileSync(cfg, 'utf8'));
}

export async function main(argv = process.argv.slice(2)) {
  let flags = {};
  const jsonMode = wantsJsonOutput(argv);
  try {
    const parsed = parseArgs(argv);
    flags = parsed.flags;
    const positional = parsed.positional;
    const cmd = positional[0];
    if (!cmd || flags.help || cmd === 'help') {
      console.log(HELP);
      return 0;
    }
    switch (cmd) {
      case 'search': {
        assertPositionalLimit(positional, 2, 'skillhub search [query] [选项]');
        await cmdSearch(resolveBaseUrl(flags), positional, flags);
        break;
      }
      case 'show': {
        assertPositionalLimit(positional, 2, 'skillhub show <skillId> [选项]');
        const code = await cmdShow(resolveBaseUrl(flags), positional, flags);
        if (code) return code;
        break;
      }
      case 'install': {
        assertPositionalLimit(positional, 2, 'skillhub install <skillId> [选项]');
        await cmdInstall(resolveBaseUrl(flags), positional, flags);
        break;
      }
      case 'validate': {
        assertPositionalLimit(positional, 2, 'skillhub validate <zipFile|directory> [选项]');
        await cmdValidate(positional, flags);
        break;
      }
      case 'hosts': {
        assertPositionalLimit(positional, 1, 'skillhub hosts');
        cmdHosts();
        break;
      }
      case 'config': {
        const sub = positional[1];
        if (sub === undefined) assertPositionalLimit(positional, 1, 'skillhub config');
        else if (sub === 'set-url') assertPositionalLimit(positional, 3, 'skillhub config set-url <url>');
        else throw new Error(`未知 config 子命令: ${sub}（用法: skillhub config set-url <url>）`);
        cmdConfig(positional);
        break;
      }
      default:
        console.error(`未知命令: ${cmd}\n`);
        console.log(HELP);
        return 2;
    }
    return 0;
  } catch (err) {
    if (flags.json || jsonMode) {
      console.log(JSON.stringify({ ok: false, code: err.code || 'ERROR', error: err.message }, null, 2));
    } else {
      console.error(`错误: ${err.message}`);
    }
    return 1;
  }
}

const entry = process.argv[1] ? fs.realpathSync(process.argv[1]) : '';
const self = fs.realpathSync(fileURLToPath(import.meta.url));
if (entry && entry === self) {
  main().then((code) => {
    process.exitCode = code;
  });
}
