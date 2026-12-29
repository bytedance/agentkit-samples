/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useMemo, useState } from 'react';
import {
  ArrowDownUp,
  Filter,
  Grid2x2,
  List,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  UploadCloud,
  Wrench,
  X,
} from 'lucide-react';
import { Select, SelectItem } from '../components/Select';
import type { AppMode, SkillSummary } from '../types';
import { isWritableMode } from '../utils';
import { SkillCard } from '../components/SkillCard';
import { SkillListRow } from '../components/SkillListRow';

type SortKey = 'updated' | 'name' | 'versions';
type StatusFilter = 'all' | 'running' | 'creating' | 'failed';

interface Props {
  mode: AppMode;
  items: SkillSummary[];
  total: number;
  allTotal: number;
  query: string;
  loading: boolean;
  refreshing: boolean;
  error: string;
  favoriteIds: Set<string>;
  onQuery: (q: string) => void;
  onRefresh: () => void;
  onOpen: (skill: SkillSummary) => void;
  onFavorite: (skill: SkillSummary, source: 'square' | 'private') => void;
  onNew: () => void;
  onPublish: (skill: SkillSummary) => void;
  onDelete: (skill: SkillSummary) => void;
  onCreate: () => void;
}

export function PrivatePage({
  mode,
  items,
  total,
  allTotal,
  query,
  loading,
  refreshing,
  error,
  favoriteIds,
  onQuery,
  onRefresh,
  onOpen,
  onFavorite,
  onNew,
  onPublish,
  onDelete,
  onCreate,
}: Props) {
  const [view, setView] = useState<'grid' | 'list'>('grid');
  const [input, setInput] = useState(query);
  const [sort, setSort] = useState<SortKey>('updated');
  const [status, setStatus] = useState<StatusFilter>('all');

  const visible = useMemo(() => {
    let out = items.filter((s) => status === 'all' || s.latestStatus === status);
    out = [...out].sort((a, b) => {
      if (sort === 'name') return a.name.localeCompare(b.name);
      if (sort === 'versions') return b.versionCount - a.versionCount || b.updatedAt - a.updatedAt;
      return b.updatedAt - a.updatedAt;
    });
    return out;
  }, [items, sort, status]);

  function deleteButton(skill: SkillSummary) {
    if (skill.isPublic) return null;
    return (
      <button
        type="button"
        className="icon-btn danger-action"
        aria-label={`删除私有技能 ${skill.name}`}
        title="删除私有技能"
        disabled={!isWritableMode(mode) || !skill.id || refreshing}
        onClick={(event) => {
          event.stopPropagation();
          onDelete(skill);
        }}
      >
        <Trash2 size={15} />
      </button>
    );
  }

  return (
    <div className="page private-page">
      <header className="page-hero compact-hero">
        <div className="hero-copy">
          <h1>私有技能</h1>
        </div>
        <div className="hero-actions">
          <button
            type="button"
            className="btn outline"
            onClick={onCreate}
            disabled={!isWritableMode(mode)}
            title={!isWritableMode(mode) ? '只读模式或服务状态未知，写入已禁用' : ''}
          >
            <UploadCloud size={15} /> 导入技能
          </button>
          <button
            type="button"
            className="btn primary"
            onClick={onNew}
            disabled={!isWritableMode(mode)}
            title={!isWritableMode(mode) ? '只读模式或服务状态未知，写入已禁用' : ''}
          >
            <Plus size={15} /> 新建技能
          </button>
        </div>
      </header>

      <div className="control-bar">
        <form
          className="search-form"
          onSubmit={(e) => {
            e.preventDefault();
            onQuery(input.trim());
          }}
        >
          <div className="search-field">
            <Search size={16} />
            <input
              type="search"
              value={input}
              placeholder="搜索私有技能名称、描述或 ID"
              onChange={(e) => setInput(e.target.value)}
            />
            {input ? (
              <button
                type="button"
                className="search-clear"
                aria-label="清空搜索"
                onClick={() => {
                  setInput('');
                  if (query) onQuery('');
                }}
              >
                <X size={14} />
              </button>
            ) : null}
          </div>
          <button type="submit" className="btn primary compact-btn">
            <Search size={15} /> 搜索
          </button>
          <button type="button" className="btn outline compact-btn" onClick={onRefresh} disabled={refreshing}>
            <RefreshCw size={15} className={refreshing ? 'spin' : ''} />
            {refreshing ? '刷新中' : '刷新'}
          </button>
        </form>

        <div className="filter-row">
          <div className="filter-item">
            <Filter size={14} />
            <span className="kicker">STATUS</span>
            <div className="skill-select-field">
              <Select
                value={status}
                placeholder="全部状态"
                onChange={(event) => setStatus(String(event.detail.value) as StatusFilter)}
              >
                <SelectItem value="all">全部状态</SelectItem>
                <SelectItem value="running">运行中 / 可用</SelectItem>
                <SelectItem value="creating">创建中</SelectItem>
                <SelectItem value="failed">失败</SelectItem>
              </Select>
            </div>
          </div>
          <div className="filter-item">
            <ArrowDownUp size={14} />
            <span className="kicker">SORT</span>
            <div className="skill-select-field">
              <Select
                value={sort}
                placeholder="最近更新"
                onChange={(event) => setSort(String(event.detail.value) as SortKey)}
              >
                <SelectItem value="updated">最近更新</SelectItem>
                <SelectItem value="name">名称 A → Z</SelectItem>
                <SelectItem value="versions">版本数最多</SelectItem>
              </Select>
            </div>
          </div>
          <div className="view-switch" role="group" aria-label="视图切换">
            <button
              type="button"
              className={view === 'grid' ? 'active' : ''}
              aria-label="网格视图"
              onClick={() => setView('grid')}
            >
              <Grid2x2 size={15} /> 网格
            </button>
            <button
              type="button"
              className={view === 'list' ? 'active' : ''}
              aria-label="列表视图"
              onClick={() => setView('list')}
            >
              <List size={15} /> 列表
            </button>
          </div>
        </div>
      </div>

      {!loading && !error ? (
        <div className="result-line">
          <div>
            {query ? (
              <>
                搜索 <strong>“{query}”</strong> ·{' '}
              </>
            ) : null}
            显示 <strong>{visible.length}</strong> / {total} 个私有技能
            {total !== allTotal ? <span className="sync-note">· 库内共 {allTotal} 个</span> : null}
          </div>
          <div className="view-hint">排序：{sort === 'updated' ? '最近更新' : sort === 'name' ? '名称' : '版本数'}</div>
        </div>
      ) : null}

      {loading ? (
        <div className="state-block">
          <Loader2 size={22} className="spin" />
          <h4>正在读取私有技能…</h4>
        </div>
      ) : error ? (
        <div className="state-block error-block">
          <Wrench size={22} />
          <h4>私有技能加载失败</h4>
          <p>{error}</p>
          <button type="button" className="btn ghost" onClick={onRefresh}>
            重试
          </button>
        </div>
      ) : visible.length === 0 ? (
        <div className="state-block">
          <Wrench size={22} />
          <h4>
            {items.length
              ? '当前筛选下没有技能'
              : query
                ? '没有找到匹配的私有技能'
                : allTotal > 0
                  ? '当前筛选下没有技能'
                  : '私有库还是空的'}
          </h4>
          <p>
            {items.length || allTotal > 0
              ? query
                ? '尝试更换搜索关键词，或清空搜索后再试。'
                : '调整状态筛选或搜索条件后再试。'
              : '从技能广场导入，或新建一个私有技能。'}
          </p>
          {query ? (
            <button
              type="button"
              className="btn outline"
              onClick={() => {
                setInput('');
                onQuery('');
              }}
            >
              清空搜索
            </button>
          ) : null}
          <button type="button" className="btn primary" onClick={onNew} disabled={!isWritableMode(mode)}>
            <Plus size={15} /> 新建技能
          </button>
        </div>
      ) : view === 'grid' ? (
        <div className="card-grid">
          {visible.map((skill) => (
            <SkillCard
              key={skill.id}
              skill={skill}
              source="private"
              favorite={favoriteIds.has(`private::${skill.id}`)}
              onFavorite={onFavorite}
              onOpen={(s) => onOpen(s)}
              trailing={deleteButton(skill)}
            />
          ))}
        </div>
      ) : (
        <div className="list-surface">
          {visible.map((skill) => (
            <SkillListRow
              key={skill.id}
              skill={skill}
              source="private"
              favorite={favoriteIds.has(`private::${skill.id}`)}
              onFavorite={() => onFavorite(skill, 'private')}
              onOpen={() => onOpen(skill)}
              trailing={
                <>
                  <button
                    type="button"
                    className="btn outline tiny-btn"
                    disabled={!isWritableMode(mode)}
                    title={!isWritableMode(mode) ? '只读模式或服务状态未知，写入已禁用' : ''}
                    onClick={(e) => {
                      e.stopPropagation();
                      onPublish(skill);
                    }}
                  >
                    发布
                  </button>
                  {deleteButton(skill)}
                </>
              }
            />
          ))}
        </div>
      )}

      {!isWritableMode(mode) ? (
        <div className="page-foot-note">
          {mode === 'readonly'
            ? '当前为只读模式：新建、导入与发布等写入操作暂不可用。'
            : '服务状态未知或尚未加载完成：写入操作已禁用，请先恢复连接后重试。'}
        </div>
      ) : null}
    </div>
  );
}
