/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useMemo, useState } from 'react';
import { AlertTriangle, Heart, RotateCcw, Trash2 } from 'lucide-react';
import type { FavoriteItem } from '../types';
import { SkillListRow } from '../components/SkillListRow';

type SourceFilter = 'all' | 'square' | 'private';

interface Props {
  items: FavoriteItem[];
  loadError: string;
  onOpen: (item: FavoriteItem) => void;
  onRemove: (item: FavoriteItem) => void;
  onReset: () => void;
}

export function FavoritesPage({ items, loadError, onOpen, onRemove, onReset }: Props) {
  const [filter, setFilter] = useState<SourceFilter>('all');

  const visible = useMemo(() => items.filter((f) => filter === 'all' || f.source === filter), [items, filter]);
  const squareCount = items.filter((f) => f.source === 'square').length;
  const privateCount = items.filter((f) => f.source === 'private').length;

  return (
    <div className="page favorites-page">
      <header className="page-hero compact-hero">
        <div className="hero-copy">
          <h1>我的收藏</h1>
        </div>
        <div className="hero-stats small-stats">
          <div className="hero-stat">
            <span className="kicker">TOTAL</span>
            <strong>{items.length}</strong>
            <em>已收藏</em>
          </div>
          <div className="hero-stat">
            <span className="kicker">SQUARE</span>
            <strong>{squareCount}</strong>
            <em>来自广场</em>
          </div>
          <div className="hero-stat">
            <span className="kicker">PRIVATE</span>
            <strong>{privateCount}</strong>
            <em>来自私有库</em>
          </div>
        </div>
      </header>

      {loadError ? (
        <div className="state-block error-block">
          <AlertTriangle size={22} />
          <h4>本地收藏数据读取异常</h4>
          <p>{loadError}。你可以重置收藏以恢复可用，此操作会清空本地收藏记录。</p>
          <button type="button" className="btn outline" onClick={onReset}>
            <RotateCcw size={15} /> 重置本地收藏
          </button>
        </div>
      ) : (
        <>
          <div className="control-bar">
            <div className="segmented wide">
              {(
                [
                  ['all', `全部 ${items.length}`],
                  ['square', `技能广场 ${squareCount}`],
                  ['private', `私有技能 ${privateCount}`],
                ] as Array<[SourceFilter, string]>
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  className={filter === key ? 'active' : ''}
                  onClick={() => setFilter(key)}
                >
                  {label}
                </button>
              ))}
            </div>
            {items.length ? (
              <div className="view-hint">
                <button type="button" className="text-link danger-link" onClick={onReset}>
                  <Trash2 size={13} /> 清空收藏
                </button>
              </div>
            ) : null}
          </div>

          {visible.length ? (
            <div className="list-surface">
              {visible.map((item) => (
                <SkillListRow
                  key={`${item.source}::${item.skill.id}`}
                  skill={item.skill}
                  source={item.source}
                  favorite
                  onFavorite={() => onRemove(item)}
                  onOpen={() => onOpen(item)}
                />
              ))}
            </div>
          ) : (
            <div className="state-block">
              <Heart size={22} />
              <h4>{items.length ? '该来源下还没有收藏' : '还没有收藏任何技能'}</h4>
              <p>
                {items.length
                  ? '切换到「全部」查看其他来源的收藏，或去技能广场 / 私有技能中添加。'
                  : '在技能广场或私有技能卡片右上角点击心形图标即可收藏。'}
              </p>
            </div>
          )}
        </>
      )}
    </div>
  );
}
