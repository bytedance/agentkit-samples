/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Compass, Heart, Layers, Lock, Menu, ShieldCheck, Sparkles, Wrench, X } from 'lucide-react';
import { api, ApiError } from './api';
import type { AppMode, FavoriteItem, Meta, PageKey, SkillSpace, SkillSummary } from './types';
import { isWritableMode } from './utils';
import { DetailDrawer } from './components/DetailDrawer';
import { useFocusTrap } from './useFocusTrap';
import { CreateSkillModal } from './components/CreateSkillModal';
import { ManagementDialog, type ManagementAction } from './components/ManagementDialog';
import { PublishModal } from './components/PublishModal';
import { SquarePage } from './pages/SquarePage';
import { PrivatePage } from './pages/PrivatePage';
import { SpacesPage } from './pages/SpacesPage';
import { FavoritesPage } from './pages/FavoritesPage';

const FAV_KEY = 'skillhub.favorites.v1';
const PAGES: PageKey[] = ['square', 'private', 'spaces', 'favorites'];

function readHashPage(): PageKey {
  const raw = window.location.hash.replace(/^#\/?/, '').split('?')[0];
  return (PAGES as string[]).includes(raw) ? (raw as PageKey) : 'square';
}

function favoritesStorage(mockScope?: string) {
  return mockScope ? window.sessionStorage : window.localStorage;
}

function favoritesKey(mockScope?: string) {
  return mockScope ? FAV_KEY + '.' + mockScope : FAV_KEY;
}

function loadFavorites(mockScope?: string): { items: FavoriteItem[]; error: string } {
  try {
    const raw = favoritesStorage(mockScope).getItem(favoritesKey(mockScope));
    if (!raw) return { items: [], error: '' };
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return { items: [], error: '收藏记录格式异常' };
    const items = parsed.filter(
      (x) => x && typeof x === 'object' && x.skill && x.skill.id && (x.source === 'square' || x.source === 'private'),
    ) as FavoriteItem[];
    if (items.length !== parsed.length) return { items, error: '部分收藏记录信息不完整' };
    return { items, error: '' };
  } catch {
    return { items: [], error: '收藏记录无法解析' };
  }
}

export default function App({ mockScope }: { mockScope?: string }) {
  const [management, setManagement] = useState<ManagementAction | null>(null);
  const [page, setPage] = useState<PageKey>(readHashPage);
  const [mobileNav, setMobileNav] = useState(false);
  const sidebarRef = useRef<HTMLElement>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [metaError, setMetaError] = useState('');

  useEffect(() => {
    if (!mobileNav) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMobileNav(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [mobileNav]);

  useFocusTrap(mobileNav, sidebarRef);

  useEffect(() => {
    const media = window.matchMedia('(max-width: 900px)');
    const onChange = (event: MediaQueryListEvent) => {
      if (!event.matches) setMobileNav(false);
    };
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, []);

  const [square, setSquare] = useState({
    items: [] as SkillSummary[],
    total: 0,
    allTotal: 0,
    fetchedAt: 0,
    query: '',
    page: 1,
    pageSize: 24,
    totalPages: 1,
    totalEstimated: false,
    fallback: false,
  });
  const [squareLoading, setSquareLoading] = useState(true);
  const [squareError, setSquareError] = useState('');
  const [squareRefreshing, setSquareRefreshing] = useState(false);

  const [priv, setPriv] = useState({ items: [] as SkillSummary[], total: 0, allTotal: 0, fetchedAt: 0, query: '' });
  const [privLoading, setPrivLoading] = useState(true);
  const [privError, setPrivError] = useState('');
  const [privRefreshing, setPrivRefreshing] = useState(false);

  const [spaces, setSpaces] = useState({ items: [] as SkillSpace[], total: 0, allTotal: 0, fetchedAt: 0 });
  const [spacesLoading, setSpacesLoading] = useState(true);
  const [spacesError, setSpacesError] = useState('');
  const [spacesRefreshing, setSpacesRefreshing] = useState(false);
  const [activeSpaceId, setActiveSpaceId] = useState('');

  const [favState, setFavState] = useState(() => loadFavorites(mockScope));
  const [favErrorDismissed, setFavErrorDismissed] = useState(false);

  const [selected, setSelected] = useState<{ skill: SkillSummary; source: 'square' | 'private' } | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [publish, setPublish] = useState<{
    open: boolean;
    perspective: 'skill' | 'space';
    skillIds: string[];
    spaceIds: string[];
  }>({ open: false, perspective: 'skill', skillIds: [], spaceIds: [] });

  const [publishData, setPublishData] = useState({
    skills: [] as SkillSummary[],
    spaces: [] as SkillSpace[],
    loading: false,
    error: '',
  });
  const publishSeq = useRef(0);
  const loadPublishData = useCallback(() => {
    const seq = ++publishSeq.current;
    setPublishData((prev) => ({ ...prev, loading: true, error: '' }));
    Promise.all([api.skills('', true), api.spaces('', true)])
      .then(([skillsRes, spacesRes]) => {
        if (seq !== publishSeq.current) return;
        setPublishData({
          skills: skillsRes.items,
          spaces: spacesRes.items,
          loading: false,
          error: '',
        });
      })
      .catch((err: ApiError) => {
        if (seq !== publishSeq.current) return;
        // 刷新失败时禁用发布，不能回退到可能已过期的本地缓存列表。
        setPublishData((prev) => ({
          ...prev,
          loading: false,
          error: err.message || '刷新最新技能与空间列表失败',
        }));
      });
  }, []);

  useEffect(() => {
    if (!publish.open) {
      publishSeq.current += 1;
      return;
    }
    loadPublishData();
  }, [publish.open, loadPublishData]);

  const [toast, setToast] = useState<{ id: number; message: string } | null>(null);
  const showToast = useCallback((message: string) => {
    setToast({ id: Date.now(), message });
  }, []);
  const metaSeq = useRef(0);
  const squareSeq = useRef(0);
  const privSeq = useRef(0);
  const spacesSeq = useRef(0);
  const importingRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(null), 3200);
    return () => window.clearTimeout(t);
  }, [toast]);

  useEffect(() => {
    const onHash = () => setPage(readHashPage());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  const go = (next: PageKey) => {
    window.location.hash = `#/${next}`;
    setPage(next);
    setMobileNav(false);
  };

  const loadMeta = useCallback(() => {
    const seq = ++metaSeq.current;
    setMetaError('');
    api
      .meta()
      .then((data) => {
        if (seq !== metaSeq.current) return;
        setMeta(data);
      })
      .catch((err: ApiError) => {
        if (seq !== metaSeq.current) return;
        setMeta(null);
        setMetaError(err.message || '服务状态加载失败');
      });
  }, []);

  const loadSquare = useCallback((q = '', page = 1, refresh = false, forceLoading = false) => {
    const seq = ++squareSeq.current;
    if (refresh) setSquareRefreshing(true);
    if (!refresh || forceLoading) setSquareLoading(true);
    setSquareError('');
    // 先记录本次请求的关键词/页码，失败后重试仍沿用用户输入而不是上一次成功值。
    setSquare((prev) =>
      forceLoading
        ? { ...prev, query: q, page, items: [], total: 0, allTotal: 0, fetchedAt: 0 }
        : { ...prev, query: q, page },
    );
    api
      .square(q, page, 24, refresh)
      .then((res) => {
        if (seq !== squareSeq.current) return;
        const pageSize = res.pageSize || 24;
        const totalPages =
          res.totalKnown === false
            ? Math.max(1, Math.ceil(res.total / pageSize), res.hasMore ? res.page + 1 : res.page)
            : Math.max(1, Math.ceil(res.total / pageSize));
        if (res.totalKnown !== false && page > totalPages) {
          // 总数缩小时当前页已越界（例如第 2 页被清空），自动回到有效页，避免卡在空页无法返回首页。
          loadSquare(q, totalPages, true, true);
          return;
        }
        if (
          res.totalKnown === false &&
          page > 1 &&
          res.items.length === 0 &&
          !res.hasMore &&
          !(Number(res.rawCount) > 0)
        ) {
          // 只有上游原始页也为空且没有更多页时才回到首页；中间整页被屏蔽但 rawCount/hasMore 仍表明后面有结果。
          loadSquare(q, 1, true, true);
          return;
        }
        setSquare({
          items: res.items,
          total: res.total,
          allTotal: res.allTotal,
          fetchedAt: res.fetchedAt,
          query: q,
          page: res.page,
          pageSize,
          totalPages,
          totalEstimated: res.totalKnown === false && Boolean(res.hasMore),
          fallback: res.fallback === true,
        });
      })
      .catch((err: ApiError) => {
        if (seq !== squareSeq.current) return;
        setSquareError(err.message || '加载失败');
      })
      .finally(() => {
        if (seq !== squareSeq.current) return;
        setSquareLoading(false);
        setSquareRefreshing(false);
      });
  }, []);

  const loadPriv = useCallback((q = '', refresh = false, forceLoading = false) => {
    const seq = ++privSeq.current;
    if (refresh) setPrivRefreshing(true);
    if (!refresh || forceLoading) setPrivLoading(true);
    setPrivError('');
    setPriv((prev) =>
      forceLoading ? { items: [], total: 0, allTotal: 0, fetchedAt: 0, query: q } : { ...prev, query: q },
    );
    api
      .skills(q, refresh)
      .then((res) => {
        if (seq !== privSeq.current) return;
        setPriv({ items: res.items, total: res.total, allTotal: res.allTotal, fetchedAt: res.fetchedAt, query: q });
      })
      .catch((err: ApiError) => {
        if (seq !== privSeq.current) return;
        setPrivError(err.message || '加载失败');
      })
      .finally(() => {
        if (seq !== privSeq.current) return;
        setPrivLoading(false);
        setPrivRefreshing(false);
      });
  }, []);

  const loadSpaces = useCallback((q = '', refresh = false) => {
    const seq = ++spacesSeq.current;
    if (refresh) setSpacesRefreshing(true);
    else setSpacesLoading(true);
    setSpacesError('');
    api
      .spaces(q, refresh)
      .then((res) => {
        if (seq !== spacesSeq.current) return;
        setSpaces({ items: res.items, total: res.total, allTotal: res.allTotal, fetchedAt: res.fetchedAt });
        setActiveSpaceId((prev) => {
          if (prev && res.items.some((s) => s.id === prev)) return prev;
          return res.items[0]?.id || '';
        });
      })
      .catch((err: ApiError) => {
        if (seq !== spacesSeq.current) return;
        setSpacesError(err.message || '加载失败');
      })
      .finally(() => {
        if (seq !== spacesSeq.current) return;
        setSpacesLoading(false);
        setSpacesRefreshing(false);
      });
  }, []);

  useEffect(() => {
    loadMeta();
    loadSquare();
    loadPriv();
    loadSpaces();
  }, [loadMeta, loadSquare, loadPriv, loadSpaces]);

  const privateItems = priv.items;
  const privateTotal = priv.total;
  const favoriteKeys = useMemo(
    () => new Set(favState.items.map((f) => `${f.source}::${f.skill.id}`)),
    [favState.items],
  );

  const commitFavorites = useCallback(
    (nextItems: FavoriteItem[], successMessage: string, failurePrefix: string, nextError = ''): boolean => {
      try {
        favoritesStorage(mockScope).setItem(favoritesKey(mockScope), JSON.stringify(nextItems));
      } catch (err) {
        const reason = err instanceof Error ? err.message : '本地存储不可用';
        showToast(`${failurePrefix}：${reason}`);
        return false;
      }
      setFavState({ items: nextItems, error: nextError });
      showToast(successMessage);
      return true;
    },
    [showToast, mockScope],
  );

  const toggleFavorite = useCallback(
    (skill: SkillSummary, source: 'square' | 'private') => {
      const key = `${source}::${skill.id}`;
      if (favState.error && !favErrorDismissed) {
        showToast('本地收藏读取异常，请先在「我的收藏」重置后再收藏');
        return;
      }
      const exists = favState.items.some((f) => `${f.source}::${f.skill.id}` === key);
      const nextItems = exists
        ? favState.items.filter((f) => `${f.source}::${f.skill.id}` !== key)
        : [{ skill, source, savedAt: Date.now() }, ...favState.items];
      commitFavorites(
        nextItems,
        exists ? `已取消收藏 ${skill.name}` : `已收藏 ${skill.name}`,
        exists ? '取消收藏失败' : '收藏失败',
      );
    },
    [commitFavorites, favErrorDismissed, favState, showToast],
  );

  const removeFavorite = useCallback(
    (item: FavoriteItem) => {
      const nextItems = favState.items.filter((f) => !(f.source === item.source && f.skill.id === item.skill.id));
      commitFavorites(nextItems, `已取消收藏 ${item.skill.name}`, '取消收藏失败', favState.error);
    },
    [commitFavorites, favState],
  );

  const resetFavorites = useCallback(() => {
    try {
      favoritesStorage(mockScope).removeItem(favoritesKey(mockScope));
    } catch (err) {
      const reason = err instanceof Error ? err.message : '本地存储不可用';
      showToast(`重置收藏失败：${reason}`);
      return;
    }
    setFavState({ items: [], error: '' });
    setFavErrorDismissed(false);
    showToast('本地收藏已重置');
  }, [showToast, mockScope]);

  function finishManagement(newSpaceId?: string) {
    if (!management) return;
    setManagement(null);
    const messages = {
      createSpace: '已创建技能空间',
      deleteSkill: '已删除私有技能',
      deleteSpace: '已删除技能空间',
      removeMember: '已从空间移除技能',
    };
    const message = messages[management.type];
    if (management.type === 'deleteSkill' && favoriteKeys.has('private::' + management.skill.id)) {
      const next = favState.items.filter((item) => item.source !== 'private' || item.skill.id !== management.skill.id);
      commitFavorites(next, message, '技能已删除，更新收藏失败', favState.error);
    } else {
      showToast(message);
    }
    if (newSpaceId) setActiveSpaceId(newSpaceId);
    if (management.type === 'deleteSkill') loadPriv(priv.query, true, true);
    loadSpaces('', true);
    loadMeta();
  }

  const privQueryRef = useRef(priv.query);
  privQueryRef.current = priv.query;

  const importToPrivate = useCallback(
    (skill: SkillSummary) => {
      if (!isWritableMode(meta?.mode)) {
        showToast(
          meta?.mode === 'readonly'
            ? '当前为只读模式，暂不支持导入'
            : '服务状态未知或尚未就绪：暂不可导入，请先重试连接',
        );
        return;
      }
      if (importingRef.current.has(skill.id)) {
        showToast(`「${skill.name}」正在导入中，请稍候…`);
        return;
      }
      importingRef.current.add(skill.id);
      showToast(`正在导入「${skill.name}」…`);
      api
        .importSquareSkill(skill.id)
        .then((res) => {
          showToast(`已导入私有技能「${res.name || skill.name}」${res.id ? `（${res.id}）` : ''}`);
          loadPriv(privQueryRef.current, true);
          loadMeta();
        })
        .catch((err: ApiError) => showToast(err.message || '导入失败'))
        .finally(() => {
          importingRef.current.delete(skill.id);
        });
    },
    [meta?.mode, loadPriv, loadMeta, showToast],
  );

  const openDetail = useCallback((skill: SkillSummary, source: 'square' | 'private') => {
    setSelected({ skill, source });
  }, []);

  const openChild = useCallback(
    (space: SkillSpace, member: SkillSpace['members'][number]) => {
      const found =
        privateItems.find((s) => s.id === member.skillId) || square.items.find((s) => s.id === member.skillId);
      const boundVersion = member.version || '';
      const summary: SkillSummary = {
        ...(found || {
          id: member.skillId,
          name: member.skillName || member.skillId,
          description: member.description || '',
          status: member.status || 'running',
          versions: [],
          latestVersion: '',
          latestStatus: member.status || 'running',
          updatedAt: space.updatedAt,
          createdAt: space.updatedAt,
          source: space.name,
          repoUrl: '',
          license: '',
          icon: member.icon || '',
          isPublic: member.isPublic,
          project: space.project,
          digest: '',
          versionCount: 1,
        }),
        // 从空间成员进入时跟随该空间绑定的版本，而不是私有库最新版本。
        versions: boundVersion ? [boundVersion] : found?.versions || [],
        latestVersion: member.versionInvalid ? '' : boundVersion || found?.latestVersion || '',
        latestStatus: member.status || found?.latestStatus || 'running',
        ...(member.versionInvalid
          ? { bindingInvalid: true, bindingError: '该空间中的技能绑定版本信息异常，当前展示的版本不代表空间实际绑定' }
          : {}),
      };
      setSelected({ skill: summary, source: 'private' });
    },
    [privateItems, square.items],
  );

  const openCreate = useCallback(() => {
    if (!isWritableMode(meta?.mode)) {
      showToast(
        meta?.mode === 'readonly' ? '当前为只读模式，暂不支持写入' : '服务状态未知或尚未就绪：暂不可新建，请先重试连接',
      );
      return;
    }
    setCreateOpen(true);
  }, [meta?.mode, showToast]);

  const openPublishSkill = useCallback(
    (skillId?: string) => {
      if (!isWritableMode(meta?.mode)) {
        showToast(
          meta?.mode === 'readonly'
            ? '当前为只读模式，暂不支持发布'
            : '服务状态未知或尚未就绪：暂不可发布，请先重试连接',
        );
        return;
      }
      setPublishData((prev) => ({ ...prev, loading: true, error: '' }));
      setPublish({ open: true, perspective: 'skill', skillIds: skillId ? [skillId] : [], spaceIds: [] });
    },
    [meta?.mode, showToast],
  );

  const openPublishSpace = useCallback(
    (spaceId: string) => {
      if (!isWritableMode(meta?.mode)) {
        showToast(
          meta?.mode === 'readonly'
            ? '当前为只读模式，暂不支持发布'
            : '服务状态未知或尚未就绪：暂不可发布，请先重试连接',
        );
        return;
      }
      setPublishData((prev) => ({ ...prev, loading: true, error: '' }));
      setPublish({ open: true, perspective: 'space', skillIds: [], spaceIds: [spaceId] });
    },
    [meta?.mode, showToast],
  );

  const navItems: Array<{ key: PageKey; label: string; icon: React.ReactNode; count?: number }> = [
    {
      key: 'square',
      label: '技能广场',
      icon: <Compass size={18} />,
      count: square.fetchedAt ? square.allTotal : (meta?.stats.square ?? 0),
    },
    {
      key: 'private',
      label: '私有技能',
      icon: <Wrench size={18} />,
      count: priv.fetchedAt ? priv.allTotal : (meta?.stats.private ?? privateTotal),
    },
    {
      key: 'spaces',
      label: '技能空间',
      icon: <Layers size={18} />,
      count: spaces.fetchedAt ? spaces.allTotal : (meta?.stats.spaces ?? 0),
    },
    { key: 'favorites', label: '我的收藏', icon: <Heart size={18} />, count: favState.items.length },
  ];

  const mode: AppMode = meta?.mode || 'unknown';
  const squareFallback = square.fetchedAt ? square.fallback : Boolean(meta?.squareFallback);

  return (
    <div className="app-shell">
      <button
        type="button"
        className="mobile-nav-toggle"
        aria-label={mobileNav ? '关闭导航' : '打开导航'}
        onClick={() => setMobileNav((v) => !v)}
      >
        {mobileNav ? <X size={20} /> : <Menu size={20} />}
        <span>AgentKit SkillHub</span>
      </button>

      <aside ref={sidebarRef} className={`sidebar ${mobileNav ? 'open' : ''}`}>
        <button
          type="button"
          className="sidebar-close"
          aria-label="关闭导航"
          data-autofocus
          onClick={() => setMobileNav(false)}
        >
          <X size={18} />
        </button>
        <div className="brand" onClick={() => go('square')} role="button" tabIndex={0}>
          <div className="brand-sign">
            <span>SH</span>
          </div>
          <div className="brand-text">
            <strong>AgentKit</strong>
            <em>SkillHub</em>
          </div>
        </div>

        <nav className="sidebar-nav">
          {navItems.map((item) => (
            <button
              key={item.key}
              type="button"
              className={`nav-item ${page === item.key ? 'active' : ''}`}
              onClick={() => go(item.key)}
            >
              <span className="nav-icon">{item.icon}</span>
              <span className="nav-text">
                <strong>{item.label}</strong>
              </span>
              {typeof item.count === 'number' && item.count > 0 ? (
                <span className="nav-count">{item.count}</span>
              ) : null}
            </button>
          ))}
        </nav>

        <div className="sidebar-spacer" />

        <div className="sidebar-card">
          <div className="sidebar-card-head">
            <span className={`mode-badge mode-${mode}`}>
              {isWritableMode(mode) ? <ShieldCheck size={13} /> : <Lock size={13} />}
              {mode === 'admin'
                ? '管理员模式'
                : mode === 'readonly'
                  ? '只读模式'
                  : mode === 'mock'
                    ? 'Mock 演示模式 · 可写入'
                    : mode === 'unknown'
                      ? metaError
                        ? '服务不可用 · 写入已禁用'
                        : '模式加载中 · 写入已禁用'
                      : '预览模式 · 可写入'}
            </span>
          </div>
          <dl className="sidebar-meta">
            <div>
              <dt>{mode === 'mock' ? '数据来源' : '云账号'}</dt>
              <dd className={mode === 'mock' ? '' : 'mono'}>
                {mode === 'mock'
                  ? squareFallback
                    ? '内置 Mock（FindSkill 暂不可用）'
                    : 'FindSkill + 内置 Mock'
                  : meta?.accountId || '—'}
              </dd>
            </div>
            <div>
              <dt>{mode === 'mock' ? '数据保存' : '区域'}</dt>
              <dd>{mode === 'mock' ? '会话闲置 30 分钟后重置' : meta?.region || 'cn-beijing'}</dd>
            </div>
            <div>
              <dt>凭证</dt>
              <dd>
                {mode === 'mock'
                  ? '无需云凭证'
                  : meta?.credentialMode === 'assume-role'
                    ? 'AssumeRole (STS)'
                    : meta?.credentialMode === 'static'
                      ? 'AK/SK'
                      : meta?.credentialMode || '—'}
              </dd>
            </div>
          </dl>
          {metaError ? (
            <div className="sidebar-warn">
              <Sparkles size={13} /> {metaError}
              <button
                type="button"
                className="text-link"
                onClick={() => {
                  loadMeta();
                  loadSpaces('', true);
                }}
              >
                重试
              </button>
            </div>
          ) : null}
        </div>
      </aside>

      {mobileNav ? <div className="sidebar-scrim" onClick={() => setMobileNav(false)} /> : null}

      <main className="main-area">
        {page === 'square' && (
          <SquarePage
            mode={mode}
            items={square.items}
            total={square.total}
            allTotal={square.fetchedAt ? square.allTotal : (meta?.stats.square ?? 0)}
            query={square.query}
            loading={squareLoading}
            refreshing={squareRefreshing}
            error={squareError}
            fetchedAt={square.fetchedAt}
            favoriteIds={favoriteKeys}
            page={square.page}
            pageSize={square.pageSize}
            totalPages={square.totalPages}
            totalEstimated={square.totalEstimated}
            fallback={squareFallback}
            onQuery={(q) => loadSquare(q, 1)}
            onPage={(next) => loadSquare(square.query, next)}
            onRefresh={() => loadSquare(square.query, square.page, true, Boolean(squareError))}
            onOpen={openDetail}
            onFavorite={toggleFavorite}
            onImport={importToPrivate}
            onClearQuery={() => loadSquare('', 1)}
          />
        )}
        {page === 'private' && (
          <PrivatePage
            mode={mode}
            items={privateItems}
            total={privateTotal}
            allTotal={priv.fetchedAt ? priv.allTotal : (meta?.stats.private ?? 0)}
            query={priv.query}
            loading={privLoading}
            refreshing={privRefreshing}
            error={privError}
            favoriteIds={favoriteKeys}
            onQuery={(q) => loadPriv(q)}
            onRefresh={() => loadPriv(priv.query, true, Boolean(privError))}
            onOpen={(s) => openDetail(s, 'private')}
            onFavorite={toggleFavorite}
            onNew={openCreate}
            onCreate={openCreate}
            onPublish={(s) => openPublishSkill(s.id)}
            onDelete={(skill) => setManagement({ type: 'deleteSkill', skill })}
          />
        )}
        {page === 'spaces' && (
          <SpacesPage
            mode={mode}
            spaces={spaces.items}
            allTotal={spaces.fetchedAt ? spaces.allTotal : (meta?.stats.spaces ?? 0)}
            loading={spacesLoading}
            refreshing={spacesRefreshing}
            error={spacesError}
            activeSpaceId={activeSpaceId}
            fetchedAt={spaces.fetchedAt}
            onSelectSpace={setActiveSpaceId}
            onRefresh={() => loadSpaces('', true)}
            onPublishSpace={openPublishSpace}
            onManage={setManagement}
            onOpenChild={openChild}
          />
        )}
        {page === 'favorites' && (
          <FavoritesPage
            items={favState.items}
            loadError={favErrorDismissed ? '' : favState.error}
            onOpen={(item) => openDetail(item.skill, item.source)}
            onRemove={removeFavorite}
            onReset={resetFavorites}
          />
        )}
      </main>

      {selected ? (
        <DetailDrawer
          skill={selected.skill}
          source={selected.source}
          mode={mode}
          favorite={favoriteKeys.has(`${selected.source}::${selected.skill.id}`)}
          onFavorite={toggleFavorite}
          onClose={() => setSelected(null)}
          onToast={showToast}
          onImport={importToPrivate}
          spaces={spaces.items}
          fallback={squareFallback}
          onMutated={() => {
            loadPriv(priv.query, true);
            loadSpaces('', true);
            loadMeta();
          }}
        />
      ) : null}

      {management && (
        <ManagementDialog
          action={management}
          mode={mode}
          onClose={() => setManagement(null)}
          onSuccess={finishManagement}
        />
      )}

      <CreateSkillModal
        open={createOpen}
        mode={mode}
        spaces={spaces.items}
        onClose={() => setCreateOpen(false)}
        onToast={showToast}
        onCreated={() => {
          loadPriv(priv.query, true);
          loadSpaces('', true);
          loadMeta();
        }}
      />

      <PublishModal
        open={publish.open}
        mode={mode}
        skills={publishData.skills}
        spaces={publishData.spaces}
        dataLoading={publishData.loading}
        dataError={publishData.error}
        onReload={loadPublishData}
        initialPerspective={publish.perspective}
        initialSkillIds={publish.skillIds}
        initialSpaceIds={publish.spaceIds}
        onClose={() => setPublish((p) => ({ ...p, open: false }))}
        onToast={showToast}
        onPublished={() => {
          loadPublishData();
          loadSpaces('', true);
          loadPriv(priv.query, true);
          loadMeta();
        }}
      />

      {toast ? (
        <div className="toast" key={toast.id} role="status">
          <Sparkles size={15} />
          <span>{toast.message}</span>
        </div>
      ) : null}
    </div>
  );
}
