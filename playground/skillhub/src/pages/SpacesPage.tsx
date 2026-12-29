/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useMemo, useState } from 'react';
import { AlertTriangle, ArrowUpRight, Layers, Loader2, Plus, RefreshCw, Search, Sparkles, Trash2 } from 'lucide-react';
import type { ManagementAction } from '../components/ManagementDialog';
import type { AppMode, SkillSpace } from '../types';
import { formatDate, formatFullDate, isWritableMode, skillVisual } from '../utils';

interface Props {
  mode: AppMode;
  spaces: SkillSpace[];
  allTotal: number;
  loading: boolean;
  refreshing: boolean;
  error: string;
  activeSpaceId: string;
  fetchedAt?: number;
  onSelectSpace: (id: string) => void;
  onRefresh: () => void;
  onManage: (action: ManagementAction) => void;
  onPublishSpace: (spaceId: string) => void;
  onOpenChild: (space: SkillSpace, member: SkillSpace['members'][number]) => void;
}

export function SpacesPage({
  mode,
  spaces,
  allTotal,
  loading,
  refreshing,
  error,
  activeSpaceId,
  fetchedAt,
  onSelectSpace,
  onRefresh,
  onManage,
  onPublishSpace,
  onOpenChild,
}: Props) {
  const [q, setQ] = useState('');
  const filtered = useMemo(() => {
    const n = q.trim().toLowerCase();
    return spaces.filter((s) => !n || `${s.name} ${s.description} ${s.id}`.toLowerCase().includes(n));
  }, [spaces, q]);
  const active = filtered.find((s) => s.id === activeSpaceId) || filtered[0] || null;

  const canManage = isWritableMode(mode) && !error && !refreshing && !!active?.id && !active.bindingInvalid;
  const publicCount = active?.members.filter((m) => m.isPublic).length || 0;

  return (
    <div className="page spaces-page">
      <header className="page-hero compact-hero">
        <div className="hero-copy">
          <h1>技能空间</h1>
        </div>
        <div className="hero-actions">
          <button type="button" className="btn outline" onClick={onRefresh} disabled={refreshing}>
            <RefreshCw size={15} className={refreshing ? 'spin' : ''} />
            {refreshing ? '刷新中' : '刷新'}
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={!isWritableMode(mode)}
            onClick={() => {
              setQ('');
              onManage({ type: 'createSpace' });
            }}
          >
            <Plus size={15} /> 新建空间
          </button>
        </div>
      </header>

      {error && spaces.length ? (
        <div className="info-banner stale-banner" role="alert">
          <AlertTriangle size={16} />
          <span>
            刷新失败：{error}。当前显示的是上次读取的数据
            {fetchedAt ? `（同步于 ${new Date(fetchedAt).toLocaleTimeString()}）` : ''}，空间成员可能已过期。
          </span>
          <button type="button" className="text-link" onClick={onRefresh} disabled={refreshing}>
            重试
          </button>
        </div>
      ) : null}

      {loading && !spaces.length ? (
        <div className="state-block">
          <Loader2 size={22} className="spin" />
          <h4>正在读取技能空间…</h4>
        </div>
      ) : error && !spaces.length ? (
        <div className="state-block error-block">
          <Layers size={22} />
          <h4>技能空间加载失败</h4>
          <p>{error}</p>
          <button type="button" className="btn ghost" onClick={onRefresh}>
            重试
          </button>
        </div>
      ) : (
        <div className="spaces-layout">
          <aside className="space-directory">
            <div className="directory-head">
              <div>
                <div className="eyebrow">DIRECTORY</div>
                <h3>
                  空间目录 <span>{q.trim() ? `${filtered.length} / ${allTotal}` : allTotal}</span>
                </h3>
              </div>
            </div>
            <div className="directory-search">
              <Search size={14} />
              <input placeholder="筛选空间" value={q} onChange={(e) => setQ(e.target.value)} />
            </div>
            <div className="directory-list">
              {filtered.map((sp, idx) => (
                <button
                  key={sp.id}
                  type="button"
                  className={`directory-item ${active?.id === sp.id ? 'active' : ''}`}
                  onClick={() => onSelectSpace(sp.id)}
                >
                  <span className="directory-index">{String(idx + 1).padStart(2, '0')}</span>
                  <span className="directory-main">
                    <strong>{sp.name}</strong>
                    <em>{sp.description || sp.id}</em>
                  </span>
                  <span className="directory-count">{sp.skillCount}</span>
                </button>
              ))}
              {!filtered.length ? <div className="mini-empty">没有匹配的空间</div> : null}
            </div>
          </aside>

          <section className="space-detail">
            {active ? (
              <>
                <div className="space-overview">
                  <div className="space-overview-head">
                    <div>
                      <div className="eyebrow">
                        <span className="index-mark">§</span> SPACE OVERVIEW · <span className="mono">{active.id}</span>
                      </div>
                      <h2>{active.name}</h2>
                      <p>{active.description || '这个空间还没有填写说明。'}</p>
                    </div>
                    <div className="space-overview-actions">
                      <button
                        type="button"
                        className="btn outline danger-action"
                        disabled={!canManage}
                        onClick={() => onManage({ type: 'deleteSpace', space: active })}
                      >
                        <Trash2 size={15} /> 删除空间
                      </button>
                      <button
                        type="button"
                        className="btn primary"
                        onClick={() => onPublishSpace(active.id)}
                        disabled={!isWritableMode(mode)}
                        title={!isWritableMode(mode) ? '只读模式或服务状态未知，写入已禁用' : ''}
                      >
                        <Plus size={15} /> 发布技能
                      </button>
                    </div>
                  </div>
                  <div className="space-stats">
                    <div className="space-stat">
                      <span className="kicker">PUBLISHED SKILLS</span>
                      <strong>{active.skillCount}</strong>
                      <em>已发布技能</em>
                    </div>
                    <div className="space-stat">
                      <span className="kicker">PUBLIC</span>
                      <strong>{publicCount}</strong>
                      <em>公开技能</em>
                    </div>
                    <div className="space-stat">
                      <span className="kicker">STATUS</span>
                      <strong className="stat-text">
                        <i className={`status-dot status-${active.status}`} />
                        {active.status === 'running' ? '可用' : active.status}
                      </strong>
                      <em>空间状态</em>
                    </div>
                    <div className="space-stat">
                      <span className="kicker">UPDATED</span>
                      <strong className="stat-text">{formatDate(active.updatedAt)}</strong>
                      <em title={formatFullDate(active.updatedAt)}>最近更新</em>
                    </div>
                  </div>
                </div>

                <div className="space-members">
                  {active.bindingInvalid ? (
                    <div className="info-banner">
                      <AlertTriangle size={16} />
                      <span>
                        该空间绑定信息异常：{active.bindingError || '存在重复或异常绑定记录'}
                        ，已发布技能与版本可能不完整，请重新核对。
                      </span>
                    </div>
                  ) : null}
                  <div className="panel-head">
                    <div>
                      <div className="eyebrow">PUBLISHED IN THIS SPACE</div>
                      <h3>已发布技能</h3>
                    </div>
                    <span className="count-note">{active.members.length} 个技能</span>
                  </div>
                  {active.members.length ? (
                    <div className="member-table">
                      <div className="member-row member-head">
                        <span>技能</span>
                        <span>版本</span>
                        <span>状态</span>
                        <span>可见性</span>
                        <span>操作</span>
                      </div>
                      {active.members.map((m, index) => {
                        const { tone, Icon } = skillVisual(m.skillName || m.skillId, m.description);
                        return (
                          <div className="member-row member-item" key={`${m.skillId}-${m.version}-${index}`}>
                            <button type="button" className="member-skill" onClick={() => onOpenChild(active, m)}>
                              <span className={`icon-tile tone-${tone} member-icon`}>
                                <Icon size={16} strokeWidth={1.8} />
                              </span>
                              <span className="member-skill-text">
                                <strong>{m.skillName || m.skillId}</strong>
                                <em>{m.description || m.skillId}</em>
                              </span>
                              <span className="member-arrow">
                                <ArrowUpRight size={15} />
                              </span>
                            </button>
                            <span title={m.versionInvalid ? '绑定版本信息异常，请重新核对' : undefined}>
                              <code className="version-chip">{m.versionInvalid ? '绑定异常' : m.version || '—'}</code>
                            </span>
                            <span>
                              <span className={`status-pill status-${m.status}`}>
                                <i />
                                {m.status === 'running' ? '可用' : m.status}
                              </span>
                            </span>
                            <span>
                              <span className={`visibility-tag ${m.isPublic ? 'public' : ''}`}>
                                {m.isPublic ? '公开' : '私有'}
                              </span>
                            </span>
                            <button
                              type="button"
                              className="text-link danger-link"
                              aria-label={`移除 ${m.skillName || m.skillId}`}
                              disabled={!canManage || !m.skillId || !m.version || m.versionInvalid}
                              onClick={() => onManage({ type: 'removeMember', space: active, member: m })}
                            >
                              移除
                            </button>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="state-block soft-block">
                      <Sparkles size={22} />
                      <h4>这个空间还没有发布技能</h4>
                      <p>从私有技能中选择版本，发布到当前空间。</p>
                      <button
                        type="button"
                        className="btn primary"
                        onClick={() => onPublishSpace(active.id)}
                        disabled={!isWritableMode(mode)}
                        title={!isWritableMode(mode) ? '只读模式或服务状态未知，写入已禁用' : ''}
                      >
                        <Plus size={15} /> 发布技能
                      </button>
                    </div>
                  )}
                </div>
              </>
            ) : (
              <div className="state-block">
                <Layers size={22} />
                <h4>{spaces.length ? '没有匹配的技能空间' : '暂无技能空间'}</h4>
                <p>
                  {spaces.length
                    ? `当前筛选「${q.trim()}」没有匹配结果，可清空筛选查看全部 ${spaces.length} 个空间。`
                    : '账号下还没有可展示的空间。'}
                </p>
                {spaces.length ? (
                  <button type="button" className="btn ghost" onClick={() => setQ('')}>
                    清空筛选
                  </button>
                ) : null}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
