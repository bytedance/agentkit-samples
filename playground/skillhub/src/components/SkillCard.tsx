/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { Heart, Plus } from 'lucide-react';
import type { SkillSummary } from '../types';
import { formatDate, normalizeVersion, skillVisual } from '../utils';

interface Props {
  skill: SkillSummary;
  source: 'square' | 'private';
  favorite: boolean;
  onFavorite: (skill: SkillSummary, source: 'square' | 'private') => void;
  onOpen: (skill: SkillSummary, source: 'square' | 'private') => void;
  onImport?: (skill: SkillSummary) => void;
  importDisabled?: boolean;
  trailing?: React.ReactNode;
  fallback?: boolean;
}

export function SkillCard({
  skill,
  source,
  favorite,
  onFavorite,
  onOpen,
  onImport,
  importDisabled = false,
  trailing,
  fallback = false,
}: Props) {
  const name = typeof skill.name === 'string' && skill.name ? skill.name : '未命名技能';
  const description = typeof skill.description === 'string' ? skill.description : '';
  const { tone, Icon } = skillVisual(name, description);
  const latestVersion = normalizeVersion(skill.latestVersion);
  const latestInvalid = Boolean(skill.latestVersionInvalid);
  const latestStatus = latestInvalid
    ? 'invalid'
    : typeof skill.latestStatus === 'string' && skill.latestStatus
      ? skill.latestStatus
      : 'unknown';
  const versionCount =
    typeof skill.versionCount === 'number' && Number.isFinite(skill.versionCount) ? skill.versionCount : 0;
  const sourceLabel =
    typeof skill.source === 'string' && skill.source
      ? skill.source
      : typeof skill.project === 'string' && skill.project
        ? skill.project
        : 'AgentKit';
  const license = typeof skill.license === 'string' ? skill.license : '';
  const sourceType = typeof skill.sourceType === 'string' ? skill.sourceType : '';
  const keywords = typeof skill.keywords === 'string' ? skill.keywords : '';
  return (
    <article
      className={`skill-card tone-${tone}`}
      onClick={() => onOpen(skill, source)}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        // 只响应卡片本身获得焦点时的按键；内部收藏/导入按钮自己处理 Enter，避免冒泡打开详情。
        if (e.target !== e.currentTarget) return;
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onOpen(skill, source);
        }
      }}
      aria-label={`查看技能 ${name}`}
    >
      <div className="skill-card-top">
        <div className={`icon-tile tone-${tone}`}>
          <Icon size={21} strokeWidth={1.8} />
        </div>
        <div className="skill-card-source">
          <span className="kicker">
            {source === 'square' ? (fallback ? 'MOCK DEMO' : 'FINDSKILL') : skill.isPublic ? 'PUBLIC' : 'PRIVATE'}
          </span>
          <span className="source-line">{sourceLabel}</span>
        </div>
        <button
          type="button"
          className={`icon-btn favorite-btn ${favorite ? 'is-active' : ''}`}
          aria-label={favorite ? `取消收藏 ${name}` : `收藏 ${name}`}
          onClick={(e) => {
            e.stopPropagation();
            onFavorite(skill, source);
          }}
        >
          <Heart size={16} fill={favorite ? 'currentColor' : 'none'} />
        </button>
      </div>

      <h3 className="skill-card-name">{name}</h3>
      <p className="skill-card-desc">{description || '这个技能还没有填写说明。'}</p>

      <div className="skill-card-meta">
        {source === 'square' ? (
          <>
            {sourceType ? <span className="muted-chip">{sourceType}</span> : null}
            {typeof skill.downloads === 'number' ? (
              <span className="muted-chip">{skill.downloads.toLocaleString()} 次下载</span>
            ) : null}
            {keywords ? <span className="muted-chip">{keywords}</span> : null}
          </>
        ) : (
          <>
            <span className={`status-pill status-${latestStatus}`}>
              <i />
              {latestStatus === 'running' ? '可用' : latestStatus === 'invalid' ? '版本异常' : latestStatus}
            </span>
            {latestVersion ? <span className="version-chip">{latestVersion}</span> : null}
            {versionCount > 1 ? <span className="muted-chip">{versionCount} 个版本</span> : null}
            {license ? <span className="muted-chip">{license}</span> : null}
          </>
        )}
      </div>

      <div className="skill-card-footer">
        <span className="updated-at">更新于 {formatDate(skill.updatedAt)}</span>
        {trailing}
        {onImport ? (
          <div className="skill-card-actions">
            <button
              type="button"
              className="mini-primary"
              disabled={importDisabled}
              title={importDisabled ? '只读模式或服务状态未知，写入已禁用' : ''}
              onClick={(e) => {
                e.stopPropagation();
                if (importDisabled) return;
                onImport(skill);
              }}
            >
              <Plus size={14} /> 导入私有库
            </button>
          </div>
        ) : null}
      </div>
    </article>
  );
}
