/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronRight,
  Copy,
  Download,
  FileCode2,
  Heart,
  Layers,
  Loader2,
  PencilLine,
  RefreshCw,
  ScanSearch,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Terminal,
  X,
} from 'lucide-react';
import { Select, SelectItem } from './Select';
import { api, ApiError } from '../api';
import type { AppMode, SecurityResult, SkillDetail, SkillSpace, SkillSummary } from '../types';
import {
  copyText,
  formatDate,
  formatFullDate,
  groupLabel,
  HOSTS,
  isWritableMode,
  priorityLabel,
  shortId,
  skillVisual,
  statusLabel,
  trapTabKey,
  normalizeVersion,
} from '../utils';
import { Markdown } from './Markdown';
import { EditSkillModal } from './EditSkillModal';

interface Props {
  skill: SkillSummary | null;
  source: 'square' | 'private';
  mode: AppMode;
  favorite: boolean;
  onFavorite: (skill: SkillSummary, source: 'square' | 'private') => void;
  onClose: () => void;
  onToast: (message: string) => void;
  onImport?: (skill: SkillSummary) => void;
  spaces?: SkillSpace[];
  onMutated?: () => void;
  fallback?: boolean;
}

type TabKey = 'readme' | 'quality' | 'security' | 'integration';

interface ParsedIssue {
  id: string;
  title: string;
  level: string;
  description: string;
  type?: string;
  codes: Array<{ filePath: string; fileLine?: number; fileCode: string }>;
}

function asText(value: unknown, fallback = ''): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return fallback;
}

const MAX_ISSUE_TEXT = 4000;
const MAX_VISIBLE_ISSUES = 50;
function clipText(value: unknown, max = MAX_ISSUE_TEXT): string {
  const text = asText(value);
  if (text.length <= max) return text;
  return `${text.slice(0, max)}…（已截断，原长 ${text.length} 字符）`;
}

function clipShort(value: unknown, max = 16): string {
  const text = asText(value);
  if (!text) return '-';
  return text.length <= max ? text : `${text.slice(0, max)}…`;
}

function parseIssues(security: SecurityResult | undefined): ParsedIssue[] {
  const rawData = security?.report?.Data;
  const data: unknown[] = Array.isArray(rawData) ? rawData : [];
  const issues: ParsedIssue[] = [];
  for (let i = 0; i < data.length; i += 1) {
    if (typeof data[i] !== 'string') {
      issues.push({
        id: `invalid-${i}`,
        title: '扫描明细结构异常',
        level: '-',
        description: '安全扫描报告 Data 明细不是字符串，无法解析',
        codes: [],
      });
      continue;
    }
    try {
      const parsedRaw: unknown = JSON.parse(data[i] as string);
      const parsed: Record<string, unknown> =
        parsedRaw && typeof parsedRaw === 'object' && !Array.isArray(parsedRaw)
          ? (parsedRaw as Record<string, unknown>)
          : {};
      const nested = parsed.data;
      const d: Record<string, unknown> =
        nested && typeof nested === 'object' && !Array.isArray(nested) ? (nested as Record<string, unknown>) : parsed;
      const rawCodes: unknown[] = Array.isArray(d.vul_code) ? d.vul_code : [];
      const codes = rawCodes
        .filter((c): c is Record<string, unknown> => Boolean(c) && typeof c === 'object' && !Array.isArray(c))
        .map((c) => ({
          filePath: clipText(c.file_path, 1000),
          fileLine: typeof c.file_line === 'number' && Number.isFinite(c.file_line) ? c.file_line : undefined,
          fileCode: clipText(c.file_code),
        }));
      issues.push({
        id: asText(parsed.vuln_id) || asText(parsed.id) || `issue-${i}`,
        title: clipText(d.vul_type_cn_name) || clipText(d.vul_type) || '检测到风险',
        level: `L${clipShort(d.vul_level, 16)}`,
        description: clipText(d.description),
        type: clipText(d.vul_type) || undefined,
        codes,
      });
    } catch {
      issues.push({ id: `raw-${i}`, title: '扫描结果', level: '-', description: clipText(data[i]), codes: [] });
    }
  }
  return issues;
}

export function DetailDrawer({
  skill,
  source,
  mode,
  favorite,
  onFavorite,
  onClose,
  onToast,
  onImport,
  spaces = [],
  onMutated,
  fallback = false,
}: Props) {
  const [detail, setDetail] = useState<SkillDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [version, setVersion] = useState('');
  const [tab, setTab] = useState<TabKey>('readme');
  const [view, setView] = useState<'preview' | 'source'>('preview');
  const [retrying, setRetrying] = useState(false);
  const [copiedKey, setCopiedKey] = useState('');
  const [editOpen, setEditOpen] = useState(false);
  const drawerRef = useRef<HTMLElement | null>(null);
  const editOpenRef = useRef(false);
  const requestSeq = useRef(0);
  const versionRef = useRef('');

  useEffect(() => {
    editOpenRef.current = editOpen;
  }, [editOpen]);

  const load = (id: string, ver?: string) => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError('');
    api
      .skillDetail(id, ver, source)
      .then((data) => {
        if (seq !== requestSeq.current) return;
        setDetail(data);
        const loadedVersion = normalizeVersion(data?.version?.version) || normalizeVersion(ver) || '';
        setVersion(loadedVersion);
        versionRef.current = loadedVersion;
        setLoading(false);
      })
      .catch((err: ApiError) => {
        if (seq !== requestSeq.current) return;
        setError(err.message || '加载技能详情失败');
        setDetail(null);
        setLoading(false);
      });
  };

  useEffect(() => {
    if (!skill) return;
    requestSeq.current += 1;
    setDetail(null);
    setError('');
    setTab('readme');
    setView('preview');
    const initialVersion = normalizeVersion(skill.latestVersion);
    setVersion(initialVersion);
    versionRef.current = initialVersion;
    load(skill.id, initialVersion);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [skill?.id, skill?.latestVersion, source]);

  useEffect(() => {
    if (!skill) return;
    const previous = document.activeElement as HTMLElement | null;
    const timer = window.setTimeout(() => {
      const container = drawerRef.current;
      if (!container || container.contains(document.activeElement)) return;
      const target = container.querySelector<HTMLElement>('[aria-label="关闭"]') || container;
      target.focus({ preventScroll: true });
    }, 0);
    return () => {
      window.clearTimeout(timer);
      if (previous && document.contains(previous)) previous.focus({ preventScroll: true });
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [skill?.id, skill?.latestVersion, source]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // 嵌套弹窗（编辑/发布）打开时，按键与焦点由弹窗自己处理，避免一次 Esc 关掉两层。
      if (editOpenRef.current || document.querySelector('.modal-layer')) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      } else if (e.key === 'Tab') {
        trapTabKey(e, drawerRef.current);
      }
    };
    if (skill) window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [skill, onClose]);

  useEffect(() => {
    if (!skill) return;
    document.body.style.overflow = 'hidden';
    return () => {
      // 嵌套弹窗打开期间由抽屉继续持有滚动锁；弹窗关闭后需要重新锁住抽屉背景。
      document.body.style.overflow = '';
    };
  }, [skill, editOpen]);

  const issues = useMemo(() => parseIssues(detail?.security), [detail]);
  const failedRules = useMemo(() => (detail?.quality.ruleResults || []).filter((r) => !r.passed), [detail]);
  const qualityHasError = Boolean(
    detail &&
    !detail.quality.unavailable &&
    (detail.quality.error || !Array.isArray(detail.quality.ruleResults) || detail.quality.ruleResults.length === 0),
  );
  const activeVersion =
    version || normalizeVersion(detail?.version?.version) || normalizeVersion(skill?.latestVersion) || 'v1';
  const { initialSpaceVersions, ambiguousSpaceIds } = useMemo(() => {
    const counts = new Map<string, number>();
    for (const sp of detail?.spaces || []) counts.set(sp.spaceId, (counts.get(sp.spaceId) || 0) + 1);
    const map: Record<string, string> = {};
    const ambiguous = new Set<string>();
    for (const sp of detail?.spaces || []) {
      if (!sp.spaceId) continue;
      if ((counts.get(sp.spaceId) || 0) > 1) {
        ambiguous.add(sp.spaceId);
        continue;
      }
      if (normalizeVersion(sp.version)) map[sp.spaceId] = sp.version;
      else ambiguous.add(sp.spaceId);
    }
    for (const space of spaces) {
      if (!space.id) continue;
      if (space.bindingInvalid) ambiguous.add(space.id);
      const matches = (space.members || []).filter((member) => member.skillId === skill?.id);
      if (matches.some((member) => member.versionInvalid) || matches.length > 1) ambiguous.add(space.id);
    }
    return { initialSpaceVersions: map, ambiguousSpaceIds: [...ambiguous] };
  }, [detail, spaces, skill?.id]);
  const versionOptions = useMemo(() => {
    const MAX_OPTIONS = 200;
    const options: string[] = [];
    const seen = new Set<string>();
    const rawList = Array.isArray(detail?.versionsInfo) ? detail.versionsInfo : [];
    const validList = rawList.filter((item) => item && normalizeVersion(item.version));
    const list = validList.length ? validList : null;
    const skillVersions = Array.isArray(skill?.versions)
      ? skill.versions.map((v) => normalizeVersion(v)).filter(Boolean)
      : [];
    const total = list ? list.length : skillVersions.length ? skillVersions.length : 1;
    if (list) {
      for (let i = 0; i < list.length && options.length < MAX_OPTIONS; i += 1) {
        const v = normalizeVersion(list[i].version);
        if (v && !seen.has(v)) {
          seen.add(v);
          options.push(v);
        }
      }
    } else {
      const fallback = skillVersions.length ? skillVersions : [activeVersion];
      for (let i = 0; i < fallback.length && options.length < MAX_OPTIONS; i += 1) {
        const v = fallback[i];
        if (v && !seen.has(v)) {
          seen.add(v);
          options.push(v);
        }
      }
    }
    let activeExtra = false;
    if (activeVersion && !seen.has(activeVersion)) {
      options.push(activeVersion);
      activeExtra = true;
    }
    const truncated = Boolean(detail?.versionsTruncated);
    const limited = total > MAX_OPTIONS || activeExtra || truncated;
    return { options, total, truncated, activeExtra, limited, max: MAX_OPTIONS };
  }, [detail, skill, activeVersion]);

  if (!skill) return null;

  const skillName = typeof skill?.name === 'string' && skill.name ? skill.name : '未命名技能';
  const skillDescription = typeof skill?.description === 'string' ? skill.description : '';
  const detailName = typeof detail?.name === 'string' && detail.name ? detail.name : skillName;
  const detailDescription = typeof detail?.description === 'string' ? detail.description : skillDescription;
  const visual = skillVisual(detailName, detailDescription);
  const Icon = visual.Icon;
  const isSquare = source === 'square';
  const installCmd = isSquare
    ? `skillhub install ${skill.id} --source square --host claude-code`
    : `skillhub install ${skill.id} --version ${activeVersion} --host claude-code`;

  const handleCopy = async (text: string, key: string) => {
    const ok = await copyText(text);
    if (ok) {
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey(''), 1800);
      onToast('已复制到剪贴板');
    } else {
      onToast('复制失败，请手动选择文本');
    }
  };

  const switchVersion = (next: string) => {
    if (!detail || next === version) return;
    // 立即清空旧详情并关闭编辑弹窗，避免加载期间用旧版本内容初始化编辑草稿。
    setEditOpen(false);
    setDetail(null);
    setVersion(next);
    versionRef.current = next;
    load(skill.id, next);
  };

  const retryScan = async () => {
    if (!detail || !isWritableMode(mode)) return;
    setRetrying(true);
    try {
      await api.retrySecurity(skill.id, activeVersion);
      onToast('已提交重新扫描');
      // 重扫请求期间用户可能切换了版本，刷新时跟随当前选择而不是提交时的旧版本。
      load(skill.id, versionRef.current || activeVersion);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '提交失败');
    } finally {
      setRetrying(false);
    }
  };

  const tabs: Array<{ key: TabKey; label: string; icon: React.ReactNode; badge?: string }> = [
    { key: 'readme', label: '技能说明', icon: <FileCode2 size={15} /> },
    ...(isSquare
      ? []
      : [
          {
            key: 'quality' as TabKey,
            label: '质量检查',
            icon: <Sparkles size={15} />,
            badge:
              detail && !detail.quality.unavailable
                ? qualityHasError
                  ? '!'
                  : failedRules.length
                    ? String(failedRules.length)
                    : '✓'
                : undefined,
          },
          {
            key: 'security' as TabKey,
            label: '安全扫描',
            icon: <ShieldCheck size={15} />,
            badge:
              detail && !detail.security.unavailable
                ? detail.security.error
                  ? '!'
                  : issues.length
                    ? String(issues.length)
                    : detail.security.blocked ||
                        (Number(detail.security.report?.Total ?? 0) || 0) > 0 ||
                        (Number(detail.security.report?.ErrorCode ?? 0) || 0) !== 0
                      ? '!'
                      : undefined
                : undefined,
          },
        ]),
    { key: 'integration', label: '接入方式', icon: <Terminal size={15} /> },
  ];

  return (
    <div className="drawer-layer" role="dialog" aria-modal="true" aria-label={`技能详情 ${detailName}`}>
      <div className="drawer-scrim" onClick={onClose} />
      <aside className="detail-drawer" ref={drawerRef} tabIndex={-1}>
        <header className="drawer-header">
          <div className={`icon-tile tone-${visual.tone} drawer-icon`}>
            <Icon size={24} strokeWidth={1.8} />
          </div>
          <div className="drawer-title">
            <div className="drawer-kicker">
              <span>{source === 'square' ? (fallback ? 'MOCK DEMO' : 'FINDSKILL') : 'PRIVATE LIBRARY'}</span>
              <span className="dot-sep">·</span>
              <span className="mono">{skill.id}</span>
            </div>
            <h2>{detailName}</h2>
            <p>{detailDescription || '暂无描述'}</p>
          </div>
          <div className="drawer-header-actions">
            <button
              type="button"
              className={`icon-btn large ${favorite ? 'is-active' : ''}`}
              aria-label={favorite ? '取消收藏' : '收藏'}
              onClick={() => onFavorite(skill, source)}
            >
              <Heart size={17} fill={favorite ? 'currentColor' : 'none'} />
            </button>
            <button type="button" className="icon-btn large" aria-label="关闭" onClick={onClose}>
              <X size={18} />
            </button>
          </div>
        </header>

        <div className="drawer-toolbar">
          <nav className="drawer-tabs" role="tablist">
            {tabs.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={tab === t.key}
                className={`drawer-tab ${tab === t.key ? 'active' : ''}`}
                onClick={() => setTab(t.key)}
              >
                {t.icon}
                {t.label}
                {t.badge ? <span className={`tab-badge ${t.badge === '✓' ? 'ok' : ''}`}>{t.badge}</span> : null}
              </button>
            ))}
          </nav>
          {!isSquare ? (
            <div className="drawer-version">
              {isWritableMode(mode) && detail && detail.detailSource !== 'square' ? (
                <button
                  type="button"
                  className="btn outline tiny-btn drawer-edit-btn"
                  onClick={() => setEditOpen(true)}
                  disabled={loading}
                  title="编辑当前技能并生成新版本"
                >
                  <PencilLine size={14} />
                  编辑
                </button>
              ) : null}
              <span
                className="kicker"
                title={
                  versionOptions.limited
                    ? `${versionOptions.truncated ? `已读取 ${versionOptions.total} 个版本（可能因上限截断，实际更多）` : `共 ${versionOptions.total} 个版本`}，下拉仅展示前 200 个${versionOptions.activeExtra ? '及当前版本' : ''}`
                    : undefined
                }
              >
                VERSION
                {versionOptions.limited
                  ? versionOptions.truncated
                    ? ` · 前 200${versionOptions.activeExtra ? '+当前' : ''} / 已读取 ${versionOptions.total}`
                    : versionOptions.total > versionOptions.max
                      ? ` · 前 200${versionOptions.activeExtra ? '+当前' : ''} / 共 ${versionOptions.total}`
                      : ' · 当前版本不在最近列表'
                  : ''}
              </span>
              <div className="skill-select-field version-select">
                <Select
                  size="large"
                  value={activeVersion}
                  placeholder="选择版本"
                  aria-label="选择版本"
                  disabled={loading || !detail}
                  onChange={(event) => switchVersion(String(event.detail.value))}
                >
                  {versionOptions.options.map((v) => (
                    <SelectItem key={v} value={v}>
                      {v}
                    </SelectItem>
                  ))}
                </Select>
              </div>
            </div>
          ) : null}
        </div>

        <div className="drawer-body">
          {loading ? (
            <div className="drawer-loading">
              <Loader2 size={22} className="spin" />
              <span>正在读取技能版本与云端报告…</span>
            </div>
          ) : error ? (
            <div className="state-block error-block">
              <AlertTriangle size={22} />
              <h4>详情加载失败</h4>
              <p>{error}</p>
              <button
                type="button"
                className="btn ghost"
                onClick={() => load(skill.id, versionRef.current || normalizeVersion(skill.latestVersion) || undefined)}
              >
                重试
              </button>
            </div>
          ) : detail ? (
            <>
              {tab === 'readme' && (
                <div className="tab-panel">
                  {skill.bindingInvalid ? (
                    <div className="info-banner">
                      <AlertTriangle size={16} />
                      <span>
                        {skill.bindingError || '空间绑定版本信息异常，当前展示的版本不代表空间实际绑定，请重新核对。'}
                      </span>
                    </div>
                  ) : null}
                  <div className="cmd-bar">
                    <div className="cmd-bar-label">
                      <span>
                        {mode === 'mock' && !isSquare ? '终端安装示例 · CLI 仅可访问内置私有技能版本' : '终端安装命令'}
                      </span>
                    </div>
                    <div className="cmd-bar-main">
                      <code>$ {installCmd}</code>
                      <button
                        type="button"
                        className={`copy-btn ${copiedKey === 'cmd' ? 'copied' : ''}`}
                        onClick={() => handleCopy(installCmd, 'cmd')}
                      >
                        {copiedKey === 'cmd' ? <Check size={14} /> : <Copy size={14} />}
                        {copiedKey === 'cmd' ? '已复制' : '复制'}
                      </button>
                    </div>
                  </div>

                  <div className="fact-strip">
                    <div className="fact">
                      <span className="kicker">当前版本</span>
                      <strong className="mono">{activeVersion}</strong>
                    </div>
                    {isSquare ? (
                      <>
                        <div className="fact">
                          <span className="kicker">下载量</span>
                          <strong className="mono">{(detail.downloads ?? 0).toLocaleString()}</strong>
                        </div>
                        <div className="fact">
                          <span className="kicker">最近更新</span>
                          <strong>{formatDate(detail.version.updatedAt || detail.updatedAt)}</strong>
                        </div>
                        <div className="fact">
                          <span className="kicker">来源</span>
                          <strong className="fact-ellipsis">
                            {detail.source || detail.project || (fallback ? '内置 Mock' : 'FindSkill')}
                          </strong>
                        </div>
                      </>
                    ) : (
                      <>
                        <div className="fact">
                          <span className="kicker">绑定空间</span>
                          <strong>{detail.spaces.length ? `${detail.spaces.length} 个空间` : '未绑定'}</strong>
                        </div>
                        <div className="fact">
                          <span className="kicker">最近更新</span>
                          <strong>{formatDate(detail.version.updatedAt || detail.updatedAt)}</strong>
                        </div>
                        <div className="fact">
                          <span className="kicker">来源</span>
                          <strong className="fact-ellipsis">{detail.source || detail.project || 'AgentKit'}</strong>
                        </div>
                      </>
                    )}
                  </div>

                  <div className="panel-head">
                    <div>
                      <div className="eyebrow">SKILL.MD</div>
                      <h3>技能说明</h3>
                    </div>
                    <div className="segmented">
                      <button
                        type="button"
                        className={view === 'preview' ? 'active' : ''}
                        onClick={() => setView('preview')}
                      >
                        预览
                      </button>
                      <button
                        type="button"
                        className={view === 'source' ? 'active' : ''}
                        onClick={() => setView('source')}
                      >
                        源码
                      </button>
                    </div>
                  </div>

                  {view === 'preview' ? (
                    <div className="readme-surface">
                      <Markdown source={detail.version.skillMd} />
                    </div>
                  ) : (
                    <div className="source-surface">
                      <div className="source-head">
                        <span>SKILL.md</span>
                        <span className="mono">{detail.version.skillMd.split('\n').length} lines</span>
                      </div>
                      <pre>
                        {detail.version.skillMd.split('\n').map((line, idx) => (
                          <div className="source-line" key={idx}>
                            <span className="line-no">{String(idx + 1).padStart(2, '0')}</span>
                            <span>{line || ' '}</span>
                          </div>
                        ))}
                      </pre>
                    </div>
                  )}

                  <div className="meta-grid">
                    <div className="meta-item">
                      <span>Skill ID</span>
                      <code>{detail.id}</code>
                    </div>
                    {isSquare ? (
                      <>
                        <div className="meta-item">
                          <span>Slug</span>
                          <code>{detail.slug || '—'}</code>
                        </div>
                        <div className="meta-item">
                          <span>分类</span>
                          <code>{detail.keywords || detail.sourceType || '—'}</code>
                        </div>
                        <div className="meta-item">
                          <span>技能包文件数</span>
                          <code>{detail.filesCount ?? '—'}</code>
                        </div>
                        <div className="meta-item">
                          <span>License</span>
                          <code>{detail.license || '未声明'}</code>
                        </div>
                      </>
                    ) : (
                      <>
                        <div className="meta-item">
                          <span>Digest · SHA-256</span>
                          <code title={detail.version.digest}>{shortId(detail.version.digest || '—', 12, 8)}</code>
                        </div>
                        <div className="meta-item">
                          <span>最近更新</span>
                          <code>{formatFullDate(detail.version.updatedAt)}</code>
                        </div>
                        <div className="meta-item">
                          <span>License</span>
                          <code>{detail.license || '未声明'}</code>
                        </div>
                      </>
                    )}
                  </div>

                  {detail.versionsTruncated || detail.spacesTruncated ? (
                    <div className="info-banner">
                      <AlertTriangle size={16} />
                      <span>版本或空间列表超过单次读取上限，结果已截断；请缩小范围后重试。</span>
                    </div>
                  ) : null}
                  {detail.versionsListError || detail.spacesListError ? (
                    <div className="info-banner">
                      <AlertTriangle size={16} />
                      <span>
                        {detail.versionsListError?.message ||
                          detail.spacesListError?.message ||
                          '版本或空间列表读取失败'}
                        ；当前仅展示已读取到的数据，请稍后重试。
                      </span>
                    </div>
                  ) : null}

                  {detail.spaces.length ? (
                    <div className="space-chips-block">
                      <div className="panel-head compact-head">
                        <div>
                          <div className="eyebrow">PUBLISHED TO</div>
                          <h3>已发布空间</h3>
                        </div>
                      </div>
                      <div className="space-chip-list">
                        {detail.spaces.slice(0, 12).map((sp) => (
                          <span className="space-chip" key={`${sp.spaceId}-${sp.version}`}>
                            <Layers size={13} />
                            {sp.spaceName || sp.spaceId}
                            <em>{sp.version}</em>
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {source === 'square' && onImport ? (
                    <div className="drawer-cta">
                      <div>
                        <strong>想在企业内部复用这个技能？</strong>
                        <p>复制到私有库后，可继续修改版本、查看质检并发布到空间。</p>
                      </div>
                      <button
                        type="button"
                        className="btn primary"
                        onClick={() => onImport(skill)}
                        disabled={!isWritableMode(mode)}
                        title={!isWritableMode(mode) ? '只读模式或服务状态未知，写入已禁用' : ''}
                      >
                        一键导入私有库
                      </button>
                    </div>
                  ) : null}
                </div>
              )}

              {tab === 'quality' && (
                <div className="tab-panel">
                  <QualityPanel detail={detail} failedRules={failedRules} />
                </div>
              )}

              {tab === 'security' && (
                <div className="tab-panel">
                  <SecurityPanel
                    detail={detail}
                    issues={issues}
                    mode={mode}
                    retrying={retrying}
                    onRetry={retryScan}
                    activeVersion={activeVersion}
                  />
                </div>
              )}

              {tab === 'integration' && (
                <div className="tab-panel">
                  <div className="panel-head">
                    <div>
                      <div className="eyebrow">INSTALL &amp; CONSUME</div>
                      <h3>接入方式</h3>
                    </div>
                  </div>
                  <p className="panel-desc">
                    {isSquare
                      ? fallback
                        ? '当前 FindSkill 暂不可用，展示的是内置 Mock 演示技能；仍可使用开源 CLI 通过当前 AgentKit SkillHub 端点拉取演示技能包。'
                        : '使用开源 CLI 从 FindSkill 拉取公共技能包，校验 frontmatter、UTF-8 与路径安全后原子落盘。'
                      : mode === 'mock'
                        ? 'CLI 使用独立的 Mock 会话，仅能安装内置私有技能版本。浏览器中创建或修改的版本仅在当前会话可用。'
                        : '使用开源 CLI 从当前 AgentKit SkillHub 端点拉取指定版本，校验 frontmatter、UTF-8 与路径安全后原子落盘。'}
                  </p>
                  <div className="code-card">
                    <div className="code-card-head">
                      <span>1 · 安装到本地 Agent</span>
                      <button type="button" className="copy-inline" onClick={() => handleCopy(installCmd, 'int-1')}>
                        {copiedKey === 'int-1' ? <Check size={14} /> : <Copy size={14} />}
                        {copiedKey === 'int-1' ? '已复制' : '复制'}
                      </button>
                    </div>
                    <pre>$ {installCmd}</pre>
                  </div>
                  <div className="host-grid">
                    {HOSTS.map((h) => (
                      <div className="host-card" key={h.key}>
                        <span className="host-name">{h.label}</span>
                        <code>{h.path}</code>
                        {h.key === 'claude-code' ? <span className="host-current">当前示例</span> : null}
                      </div>
                    ))}
                  </div>
                  <div className="code-card">
                    <div className="code-card-head">
                      <span>
                        2 ·{' '}
                        {isSquare
                          ? fallback
                            ? '按关键词检索演示技能并安装'
                            : '按关键词检索 FindSkill 并安装'
                          : '以指定空间检索并安装'}
                      </span>
                      <button
                        type="button"
                        className="copy-inline"
                        onClick={() =>
                          handleCopy(
                            isSquare
                              ? `skillhub search "${skill.name}" --source square\nskillhub install ${skill.id} --source square --host claude-code`
                              : `skillhub search "${skill.name}" --space <spaceId>\nskillhub install ${skill.id} --version ${activeVersion} --host claude-code`,
                            'int-2',
                          )
                        }
                      >
                        {copiedKey === 'int-2' ? <Check size={14} /> : <Copy size={14} />}
                        {copiedKey === 'int-2' ? '已复制' : '复制'}
                      </button>
                    </div>
                    <pre>
                      {isSquare
                        ? `$ skillhub search "${skill.name}" --source square
$ skillhub install ${skill.id} --source square --host claude-code`
                        : `$ skillhub search "${skill.name}" --space <spaceId>
$ skillhub install ${skill.id} --version ${activeVersion} --host claude-code`}
                    </pre>
                  </div>
                  <div className="code-card">
                    <div className="code-card-head">
                      <span>
                        3 ·{' '}
                        {isSquare
                          ? fallback
                            ? '内置演示技能包与详情接口'
                            : 'FindSkill 技能包与详情接口'
                          : '签名下载地址（需写入/下载权限）'}
                      </span>
                    </div>
                    <pre>
                      {isSquare
                        ? `GET /api/square/${skill.id}
GET /api/square/${skill.id}/package`
                        : `GET /api/download/${skill.id}/${activeVersion}
Authorization: HMAC-SHA256 · STS / AK-SK`}
                    </pre>
                  </div>
                  <div className="info-banner">
                    <Sparkles size={16} />
                    <span>
                      内置 Agent Skill 位于仓库 <code>skills/skillhub/SKILL.md</code>
                      ，加载后即可用自然语言检索、拉取并消费企业空间内的技能。
                    </span>
                  </div>
                </div>
              )}
            </>
          ) : null}
        </div>
      </aside>
      {!isSquare && detail && editOpen ? (
        <EditSkillModal
          open={editOpen}
          mode={mode}
          skillId={skill.id}
          skillName={detailName}
          baseVersion={detail.version.version || activeVersion}
          initialDescription={detailDescription}
          initialSkillMd={detail.version.skillMd || ''}
          spaces={spaces}
          initialSpaceIds={detail.spaces.map((sp) => sp.spaceId)}
          initialSpaceVersions={initialSpaceVersions}
          ambiguousSpaceIds={ambiguousSpaceIds}
          onClose={() => setEditOpen(false)}
          onToast={onToast}
          onSaved={() => {
            load(skill.id);
            onMutated?.();
          }}
        />
      ) : null}
    </div>
  );
}

function QualityPanel({
  detail,
  failedRules,
}: {
  detail: SkillDetail;
  failedRules: SkillDetail['quality']['ruleResults'];
}) {
  if (detail.quality.unavailable) {
    return (
      <div className="state-block soft-block">
        <Sparkles size={22} />
        <h4>共享技能未提供云端质检报告</h4>
        <p>公共技能广场中的共享技能由提供方维护。导入私有库后，可对当前版本执行质量检查与安全扫描。</p>
      </div>
    );
  }
  const rules = Array.isArray(detail.quality.ruleResults) ? detail.quality.ruleResults : [];
  if (detail.quality.error || rules.length === 0) {
    const code = detail.quality.error?.code || 'QUALITY_CHECK_EMPTY';
    const message = detail.quality.error?.message || '质量检查未返回有效的规则结果';
    return (
      <>
        <div className="report-hero danger">
          <div className="report-hero-icon">
            <AlertTriangle size={22} />
          </div>
          <div className="report-hero-text">
            <div className="eyebrow">QUALITY CHECK · {detail.version.version}</div>
            <h3>质量检查未完成</h3>
            <p>
              检查失败（{code}）：{message}
            </p>
          </div>
        </div>
        <div className="info-banner">
          <AlertTriangle size={16} />
          <span>未拿到有效的质检报告，不能视为通过。请稍后重试，或确认当前版本已完成质量检查。</span>
        </div>
      </>
    );
  }
  const counts = { P0: 0, P1: 0, P2: 0 } as Record<string, number>;
  failedRules.forEach((r) => {
    counts[r.priority] = (counts[r.priority] || 0) + 1;
  });
  const hasIssues = failedRules.length > 0;
  return (
    <>
      <div className={`report-hero ${hasIssues ? 'warn' : 'ok'}`}>
        <div className="report-hero-icon">{hasIssues ? <AlertTriangle size={22} /> : <CheckCircle2 size={22} />}</div>
        <div className="report-hero-text">
          <div className="eyebrow">QUALITY CHECK · {detail.version.version}</div>
          <h3>{hasIssues ? `发现 ${failedRules.length} 项可优化规则` : '质量检查全部通过'}</h3>
          <p>
            {hasIssues
              ? '按静态 Lint 引擎给出的定位与修复建议调整 SKILL.md 和目录结构。'
              : '当前版本的 frontmatter、目录结构与内容规范均未发现问题。'}
          </p>
        </div>
        <div className="priority-counts">
          {(['P0', 'P1', 'P2'] as const).map((p) => (
            <div key={p} className={`priority-count p-${p}`}>
              <strong>{counts[p] || 0}</strong>
              <span>{p}</span>
            </div>
          ))}
        </div>
      </div>

      <div className="rule-list">
        {failedRules.map((rule, idx) => (
          <article className="rule-card" key={`${rule.name}-${idx}`}>
            <div className="rule-head">
              <div className="rule-title">
                <span className={`prio-badge p-${rule.priority}`}>{priorityLabel(rule.priority)}</span>
                <code className="rule-name">{rule.name}</code>
                <span className="group-tag">{groupLabel(rule.group)}</span>
              </div>
            </div>
            <p className="rule-desc">{rule.description}</p>
            <div className="rule-suggestion">
              <ChevronRight size={14} />
              <span>{rule.suggestion}</span>
            </div>
            {rule.diagnostics?.length ? (
              <div className="rule-diags">
                {rule.diagnostics.map((d, di) => (
                  <span className="diag-chip" key={di}>
                    <FileCode2 size={12} />
                    {d.filename}
                    {d.range && d.range.start != null ? ` : L${d.range.start}–${d.range.end ?? ''}` : ''}
                  </span>
                ))}
              </div>
            ) : null}
          </article>
        ))}
      </div>
      {!hasIssues ? (
        <div className="info-banner">
          <Check size={16} />
          <span>报告绑定至版本 {detail.version.version}；新版本创建后会自动重新检查。</span>
        </div>
      ) : null}
    </>
  );
}

function SecurityPanel({
  detail,
  issues,
  mode,
  retrying,
  onRetry,
  activeVersion,
}: {
  detail: SkillDetail;
  issues: ParsedIssue[];
  mode: AppMode;
  retrying: boolean;
  onRetry: () => void;
  activeVersion: string;
}) {
  const sec = detail.security;
  if (sec.unavailable) {
    return (
      <div className="state-block soft-block">
        <ShieldCheck size={22} />
        <h4>共享技能未执行云端安全扫描</h4>
        <p>公共技能广场中的共享技能由提供方维护，当前账号无法读取其安全扫描报告。导入私有库后可触发独立扫描。</p>
      </div>
    );
  }
  if (sec.error && !sec.report) {
    const reportIssue = sec.error.code === 'SCAN_REPORT_INVALID' || sec.error.code === 'SCAN_REPORT_ERROR';
    const canRetry = isWritableMode(mode) && sec.canRetry;
    return (
      <>
        <div className="report-hero warn">
          <div className="report-hero-icon">
            <AlertTriangle size={22} />
          </div>
          <div className="report-hero-text">
            <div className="eyebrow">STATIC SECURITY SCAN · {activeVersion}</div>
            <h3>{reportIssue ? '安全扫描报告缺失或异常' : '安全扫描状态读取失败'}</h3>
            <p>
              {reportIssue ? '扫描状态已返回但报告不可用' : '无法获取扫描结果'}
              {sec.error.message ? `：${sec.error.message}` : '，请稍后重试'}。
            </p>
          </div>
          {canRetry ? (
            <div className="security-actions">
              <button type="button" className="btn outline" onClick={onRetry} disabled={retrying}>
                <RefreshCw size={14} className={retrying ? 'spin' : ''} />
                {retrying ? '提交中…' : '重新扫描'}
              </button>
            </div>
          ) : null}
        </div>
        <div className="info-banner">
          <AlertTriangle size={16} />
          <span>
            {reportIssue ? '报告缺失不代表扫描通过，请重新扫描确认结果。' : '读取失败不代表扫描失败，请稍后重试。'}
          </span>
        </div>
      </>
    );
  }
  const rawState = sec.neverScanned ? 'never_scanned' : String(sec.status || '').toLowerCase();
  const state = rawState === 'success' ? 'succeeded' : rawState;
  const report = sec.report;
  const reportShapeValid =
    Boolean(report) &&
    typeof report?.Total === 'number' &&
    Number.isSafeInteger(report.Total) &&
    report.Total >= 0 &&
    typeof report?.ErrorCode === 'number' &&
    Number.isSafeInteger(report.ErrorCode) &&
    report.ErrorCode >= 0 &&
    Array.isArray(report?.Data) &&
    report.Data.every((item) => typeof item === 'string') &&
    !(report.Total === 0 && report.Data.length > 0) &&
    report.Data.length <= report.Total;
  const reportStructureValid = reportShapeValid && sec.error?.code !== 'SCAN_REPORT_INVALID';
  const formatRawReportValue = (value: unknown): string | null => {
    if (value === undefined) return null;
    if (value === null) return 'null';
    if (typeof value === 'string') return JSON.stringify(value);
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  };
  const rawReportData = report && Array.isArray(report.Data) ? report.Data : null;
  const rawDataCount = rawReportData ? rawReportData.length : null;
  const rawReportTotal = formatRawReportValue(report?.Total);
  const rawReportErrorCode = formatRawReportValue(report?.ErrorCode);
  const reportTotal = reportShapeValid ? Number(report!.Total) : 0;
  const reportErrorCode = reportShapeValid ? Number(report!.ErrorCode) : 0;
  const displayReportTotal = reportStructureValid ? reportTotal : rawReportTotal;
  const displayReportErrorCode = reportStructureValid ? reportErrorCode : rawReportErrorCode;
  // 任何扫描 error、Blocked=true、报告结构异常、Total>0 或引擎错误码非 0 时，都不能视为「安全」。
  const hasRiskSignal =
    Boolean(sec.error) || sec.blocked || !reportStructureValid || reportTotal > 0 || reportErrorCode !== 0;
  const ok =
    state === 'succeeded' &&
    !sec.error &&
    reportStructureValid &&
    reportTotal === 0 &&
    reportErrorCode === 0 &&
    issues.length === 0 &&
    !sec.blocked;
  const awaitingReport = ['running', 'queued', 'creating', 'updating'].includes(state);
  const awaitingReportNoData = awaitingReport && !report;
  const failedWithoutReport = state === 'failed' && !report;
  const danger =
    state === 'failed' ||
    Boolean(sec.error) ||
    sec.blocked ||
    reportErrorCode !== 0 ||
    (!reportStructureValid && !awaitingReportNoData && state !== 'never_scanned');
  const visibleIssues = issues.slice(0, MAX_VISIBLE_ISSUES);
  const downloadReport = () => {
    if (!report) return;
    const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `security-report-${detail.id}-${activeVersion}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };
  return (
    <>
      <div className={`report-hero ${ok ? 'ok' : danger ? 'danger' : 'warn'}`}>
        <div className="report-hero-icon">
          {ok ? <ShieldCheck size={22} /> : danger ? <ShieldAlert size={22} /> : <ScanSearch size={22} />}
        </div>
        <div className="report-hero-text">
          <div className="eyebrow">STATIC SECURITY SCAN · {activeVersion}</div>
          <h3>
            {ok
              ? '未发现强制性安全风险'
              : state === 'never_scanned'
                ? '该版本尚未扫描'
                : awaitingReportNoData
                  ? '安全扫描进行中，尚无报告'
                  : failedWithoutReport
                    ? '安全扫描失败，尚无报告'
                    : !reportStructureValid
                      ? `安全扫描报告数据异常，无法判定为安全${rawDataCount !== null || rawReportTotal !== null ? `（明细 ${rawDataCount ?? '—'} 条、总数 ${rawReportTotal ?? '—'}）` : ''}`
                      : reportErrorCode !== 0
                        ? sec.blocked || issues.length || reportTotal > 0
                          ? `扫描引擎返回错误（错误码 ${reportErrorCode}），且${sec.blocked ? '扫描判定为阻断' : `命中 ${issues.length || reportTotal} 项安全提示`}，无法判定为安全`
                          : `扫描引擎返回错误（错误码 ${reportErrorCode}），无法判定为安全`
                        : sec.error
                          ? `安全扫描异常，无法判定为安全${sec.error.message ? `：${sec.error.message}` : ''}`
                          : issues.length
                            ? `命中 ${issues.length} 项安全提示${reportTotal !== issues.length ? `（报告总数 ${reportTotal}）` : ''}`
                            : hasRiskSignal
                              ? sec.blocked
                                ? `扫描判定为阻断${reportTotal ? `（报告总数 ${reportTotal}）` : ''}，但未返回风险明细`
                                : `报告显示命中 ${reportTotal} 项风险，但未返回风险明细`
                              : `扫描状态：${statusLabel(state)}`}
          </h3>
          <p>
            {sec.lastScanTriggeredAt
              ? `最近触发时间 ${new Date(sec.lastScanTriggeredAt).toLocaleString()} · 引擎 ByteAST`
              : '新版本创建后会自动排队扫描；也可在管理员模式下手动重试。'}
          </p>
        </div>
        {(isWritableMode(mode) && sec.canRetry) || report ? (
          <div className="security-actions">
            {report ? (
              <button type="button" className="btn ghost" onClick={downloadReport}>
                <Download size={14} /> 下载报告
              </button>
            ) : null}
            {isWritableMode(mode) && sec.canRetry ? (
              <button type="button" className="btn outline" onClick={onRetry} disabled={retrying}>
                <RefreshCw size={14} className={retrying ? 'spin' : ''} />
                {retrying ? '提交中…' : '重新扫描'}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      {!ok && awaitingReportNoData ? (
        <div className="info-banner">
          <ScanSearch size={16} />
          <span>安全扫描任务尚未完成，报告生成后会在这里展示。</span>
        </div>
      ) : !ok && failedWithoutReport ? (
        <div className="info-banner danger-banner">
          <AlertTriangle size={16} />
          <span>安全扫描任务失败，未生成报告，无法判定为安全；请重新扫描或联系管理员。</span>
        </div>
      ) : !ok && !reportStructureValid && state !== 'never_scanned' ? (
        <div className="info-banner danger-banner">
          <AlertTriangle size={16} />
          <span>
            安全扫描报告数据不完整或数量不一致（明细条数={rawDataCount ?? '—'}、总数={rawReportTotal ?? '—'}、错误码=
            {rawReportErrorCode ?? '—'}），不能据此判定为安全，请重新扫描。
          </span>
        </div>
      ) : !ok && reportErrorCode !== 0 && reportStructureValid ? (
        <div className="info-banner danger-banner">
          <AlertTriangle size={16} />
          <span>
            扫描引擎返回错误（错误码 {reportErrorCode}）
            {sec.blocked || issues.length || reportTotal > 0
              ? `，同时${sec.blocked ? '报告标记为阻断' : `报告显示命中 ${issues.length || reportTotal} 项风险`}，不能据此判定为安全；请查看下方明细并重新扫描。`
              : '，无法判定为安全，请重新扫描。'}
          </span>
        </div>
      ) : !ok && hasRiskSignal && reportStructureValid && !issues.length ? (
        <div className="info-banner danger-banner">
          <AlertTriangle size={16} />
          <span>扫描报告标记为阻断或存在风险，但未返回风险明细；不能据此判定为安全，请重新扫描。</span>
        </div>
      ) : null}

      {issues.length ? (
        <div className="issue-list">
          {visibleIssues.map((issue) => (
            <article className="issue-card" key={issue.id}>
              <div className="issue-head">
                <div className="issue-title">
                  <span className="level-tag">{issue.level}</span>
                  <strong>{issue.title}</strong>
                </div>
                {issue.type ? <code>{issue.type}</code> : null}
              </div>
              <p className="issue-desc">{issue.description}</p>
              {issue.codes.map((c, i) => (
                <div className="vul-code" key={i}>
                  <div className="vul-code-head">
                    <span>{c.filePath || 'SKILL.md'}</span>
                    {c.fileLine ? <span>L{c.fileLine}</span> : null}
                  </div>
                  <pre>{c.fileCode}</pre>
                </div>
              ))}
            </article>
          ))}
          {issues.length > visibleIssues.length ? (
            <div className="info-banner">
              <AlertTriangle size={15} />
              <span>
                仅展示前 {visibleIssues.length} 项，另有 {issues.length - visibleIssues.length} 项未展开。
              </span>
              <button type="button" className="btn ghost compact-btn" onClick={downloadReport}>
                <Download size={14} /> 下载报告
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
      <div className="report-stats-grid">
        <div className="report-stat">
          <span className="kicker">报告总数</span>
          <strong>{displayReportTotal ?? '—'}</strong>
        </div>
        <div className="report-stat">
          <span className="kicker">明细条数</span>
          <strong>{rawDataCount ?? '—'}</strong>
        </div>
        <div className="report-stat">
          <span className="kicker">引擎错误码</span>
          <strong>{displayReportErrorCode ?? '—'}</strong>
        </div>
        <div className="report-stat">
          <span className="kicker">是否阻断</span>
          <strong>{sec.blocked ? '是' : '否'}</strong>
        </div>
        <div className="report-stat">
          <span className="kicker">可重新扫描</span>
          <strong>{sec.canRetry ? '是' : '否'}</strong>
        </div>
      </div>
      <div className="info-banner">
        <ShieldCheck size={16} />
        <span>安全报告仅用于展示与提醒；发布门禁可按企业策略接入。</span>
      </div>
    </>
  );
}
