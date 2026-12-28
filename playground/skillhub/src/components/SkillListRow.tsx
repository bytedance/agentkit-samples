/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { ArrowUpRight, Heart } from 'lucide-react';
import type { SkillSummary } from '../types';
import { formatDate, normalizeVersion, shortId, skillVisual } from '../utils';

interface Props {
  skill: SkillSummary;
  favorite?: boolean;
  source?: 'square' | 'private';
  onFavorite?: () => void;
  onOpen: () => void;
  trailing?: React.ReactNode;
}

export function SkillListRow({ skill, favorite, source, onFavorite, onOpen, trailing }: Props) {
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
  const sourceLabel = typeof skill.source === 'string' ? skill.source : '';
  return (
    <div
      className="list-row"
      onClick={onOpen}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.target !== e.currentTarget) return;
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onOpen();
        }
      }}
    >
      <div className={`icon-tile tone-${tone} list-row-icon`}>
        <Icon size={19} strokeWidth={1.8} />
      </div>
      <div className="list-row-main">
        <div className="list-row-title-line">
          <span className="list-row-name">{name}</span>
          {source ? <span className="origin-tag">{source === 'square' ? '技能广场' : '私有技能'}</span> : null}
          {skill.isPublic ? <span className="origin-tag public">公开</span> : null}
        </div>
        <p className="list-row-desc">{description || '暂无描述'}</p>
        <div className="list-row-meta">
          <span className={`status-pill status-${latestStatus}`}>
            <i />
            {latestStatus === 'running' ? '可用' : latestStatus === 'invalid' ? '版本异常' : latestStatus}
          </span>
          {latestVersion ? <span className="version-chip">{latestVersion}</span> : null}
          <span className="mono-id">{shortId(skill.id)}</span>
          <span>更新于 {formatDate(skill.updatedAt)}</span>
          {sourceLabel ? <span>{sourceLabel}</span> : null}
        </div>
      </div>
      <div className="list-row-side">
        {onFavorite ? (
          <button
            type="button"
            className={`icon-btn ${favorite ? 'is-active' : ''}`}
            aria-label={favorite ? '取消收藏' : '收藏'}
            onClick={(e) => {
              e.stopPropagation();
              onFavorite();
            }}
          >
            <Heart size={16} fill={favorite ? 'currentColor' : 'none'} />
          </button>
        ) : null}
        {trailing}
        <span className="list-row-open">
          <ArrowUpRight size={16} />
        </span>
      </div>
    </div>
  );
}
