/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useState } from 'react';
import { ChevronLeft, ChevronRight, RefreshCw, Search, Sparkles, X } from 'lucide-react';
import type { AppMode, SkillSummary } from '../types';
import { isWritableMode } from '../utils';
import { SkillCard } from '../components/SkillCard';

const QUICK_KEYWORDS = ['pptx', 'excel', 'pdf', 'docx', 'web', '数据分析', '设计', '调研', '安全', '自动化'];

interface Props {
  mode: AppMode;
  items: SkillSummary[];
  total: number;
  allTotal: number;
  query: string;
  page: number;
  pageSize: number;
  totalPages: number;
  totalEstimated?: boolean;
  fallback?: boolean;
  loading: boolean;
  refreshing: boolean;
  error: string;
  fetchedAt: number;
  favoriteIds: Set<string>;
  onQuery: (q: string) => void;
  onPage: (page: number) => void;
  onRefresh: () => void;
  onOpen: (skill: SkillSummary, source: 'square' | 'private') => void;
  onFavorite: (skill: SkillSummary, source: 'square' | 'private') => void;
  onImport: (skill: SkillSummary) => void;
  onClearQuery: () => void;
}

export function SquarePage({
  mode,
  items,
  total,
  allTotal,
  query,
  page,
  totalPages,
  totalEstimated = false,
  fallback = false,
  loading,
  refreshing,
  error,
  fetchedAt,
  favoriteIds,
  onQuery,
  onPage,
  onRefresh,
  onOpen,
  onFavorite,
  onImport,
  onClearQuery,
}: Props) {
  const [input, setInput] = useState(query);

  return (
    <div className="page square-page">
      <header className="page-hero">
        <div className="hero-copy">
          <h1>技能广场</h1>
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
              placeholder={
                fallback ? '搜索内置演示技能名称或关键词，回车提交' : '搜索 FindSkill 技能名称或关键词，回车提交'
              }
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

        <div className="quick-row">
          <span className="quick-label">快捷关键词</span>
          <div className="quick-chips">
            {QUICK_KEYWORDS.map((kw) => (
              <button
                key={kw}
                type="button"
                className={`quick-chip ${query === kw ? 'active' : ''}`}
                onClick={() => {
                  setInput(kw);
                  onQuery(kw);
                }}
              >
                {kw}
              </button>
            ))}
          </div>
        </div>
      </div>

      {!loading && !error ? (
        <div className="result-line">
          <div>
            {query ? (
              <>
                搜索 <strong>“{query}”</strong>{' '}
                {fallback ? (
                  <>
                    命中 <strong>{total}</strong> 个内置演示技能
                  </>
                ) : totalEstimated ? (
                  <>
                    至少命中 <strong>{total}</strong> 个 FindSkill 技能（可能还有更多）
                  </>
                ) : (
                  <>
                    命中 <strong>{total}</strong> 个 FindSkill 技能
                  </>
                )}
                <button
                  type="button"
                  className="text-link"
                  onClick={() => {
                    setInput('');
                    onClearQuery();
                  }}
                >
                  清除
                </button>
              </>
            ) : fallback ? (
              <>
                共 <strong>{allTotal.toLocaleString()}</strong> 个内置演示技能（FindSkill 暂不可用）
              </>
            ) : totalEstimated ? (
              <>
                至少 <strong>{allTotal.toLocaleString()}</strong> 个 FindSkill 公共技能（可能还有更多）
              </>
            ) : (
              <>
                共 <strong>{allTotal.toLocaleString()}</strong> 个 FindSkill 公共技能
              </>
            )}
            {fetchedAt ? <span className="sync-note">· 同步于 {new Date(fetchedAt).toLocaleTimeString()}</span> : null}
          </div>
        </div>
      ) : null}

      {loading ? (
        <div className="card-grid">
          {Array.from({ length: 12 }).map((_, i) => (
            <div className="skill-card skeleton-card" key={i}>
              <div className="skeleton sk-icon" />
              <div className="skeleton sk-title" />
              <div className="skeleton sk-line" />
              <div className="skeleton sk-line short" />
            </div>
          ))}
        </div>
      ) : error ? (
        <div className="state-block error-block">
          <Sparkles size={22} />
          <h4>技能广场加载失败</h4>
          <p>{error}</p>
          <button type="button" className="btn ghost" onClick={onRefresh}>
            重试
          </button>
        </div>
      ) : (
        <>
          {items.length === 0 ? (
            <div className="state-block">
              <Search size={22} />
              <h4>
                {fallback
                  ? query
                    ? '没有找到匹配的内置演示技能'
                    : '暂时没有可展示的内置演示技能'
                  : query
                    ? '没有找到匹配的 FindSkill 技能'
                    : '暂时没有可展示的 FindSkill 技能'}
              </h4>
              <p>
                {totalPages > 1
                  ? `当前第 ${page} / ${totalPages} 页没有可见结果，可翻到其他页继续查看。`
                  : query
                    ? `尝试更换关键词，或清除筛选查看全部 ${allTotal.toLocaleString()} 个${fallback ? '内置演示' : '公共'}技能。`
                    : fallback
                      ? '内置演示技能当前为空，可稍后刷新重试。'
                      : '技能广场当前没有返回可展示的公共技能，可稍后刷新重试。'}
              </p>
              {query ? (
                <button
                  type="button"
                  className="btn ghost"
                  onClick={() => {
                    setInput('');
                    onClearQuery();
                  }}
                >
                  查看全部
                </button>
              ) : (
                <button type="button" className="btn ghost" onClick={onRefresh}>
                  刷新
                </button>
              )}
            </div>
          ) : (
            <div className="card-grid">
              {items.map((skill) => (
                <SkillCard
                  key={skill.id}
                  skill={skill}
                  source="square"
                  favorite={favoriteIds.has(`square::${skill.id}`)}
                  onFavorite={onFavorite}
                  onOpen={onOpen}
                  onImport={onImport}
                  importDisabled={!isWritableMode(mode)}
                  fallback={fallback}
                />
              ))}
            </div>
          )}
          {totalPages > 1 ? (
            <nav className="pagination" aria-label="技能广场分页">
              <button
                type="button"
                className="btn outline compact-btn"
                disabled={page <= 1 || loading}
                onClick={() => onPage(page - 1)}
              >
                <ChevronLeft size={15} /> 上一页
              </button>
              <span className="pagination-info">
                第 <strong>{page}</strong> / {totalPages} 页
              </span>
              <button
                type="button"
                className="btn outline compact-btn"
                disabled={page >= totalPages || loading}
                onClick={() => onPage(page + 1)}
              >
                下一页 <ChevronRight size={15} />
              </button>
            </nav>
          ) : null}
        </>
      )}
    </div>
  );
}
