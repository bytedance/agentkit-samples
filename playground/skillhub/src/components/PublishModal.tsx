/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  CircleAlert,
  Layers,
  Loader2,
  Lock,
  PackageCheck,
  Rocket,
  Search,
  Sparkles,
  X,
} from 'lucide-react';
import { api } from '../api';
import type { AppMode, SkillSpace, SkillSummary } from '../types';
import { compareVersionLabels, isWritableMode, normalizeVersion } from '../utils';
import { useFocusTrap } from '../useFocusTrap';

type Perspective = 'skill' | 'space';

interface Receipt {
  spaceId: string;
  skillId: string;
  version: string;
  status: 'success' | 'failed';
  message?: string;
}

interface Props {
  open: boolean;
  mode: AppMode;
  skills: SkillSummary[];
  spaces: SkillSpace[];
  initialPerspective?: Perspective;
  initialSkillIds?: string[];
  initialSpaceIds?: string[];
  dataLoading?: boolean;
  dataError?: string;
  onReload?: () => void;
  onClose: () => void;
  onToast: (msg: string) => void;
  onPublished: () => void;
}

export function PublishModal({
  open,
  mode,
  skills,
  spaces,
  initialPerspective = 'skill',
  initialSkillIds = [],
  initialSpaceIds = [],
  dataLoading = false,
  dataError = '',
  onReload,
  onClose,
  onToast,
  onPublished,
}: Props) {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [perspective, setPerspective] = useState<Perspective>(initialPerspective);
  const [pickedSkills, setPickedSkills] = useState<string[]>([]);
  const [pickedSpaces, setPickedSpaces] = useState<string[]>([]);
  const [skillQ, setSkillQ] = useState('');
  const [spaceQ, setSpaceQ] = useState('');
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const modalRef = useRef<HTMLDivElement>(null);
  const submittingRef = useRef(false);
  const stepRef = useRef<1 | 2 | 3>(1);
  const previousSkillsRef = useRef(skills);
  const previousSpacesRef = useRef(spaces);
  stepRef.current = step;
  useFocusTrap(open, modalRef);

  useEffect(() => {
    if (!open) return;
    setStep(1);
    setPerspective(initialPerspective);
    setPickedSkills(
      [...new Set(initialSkillIds)].filter((id) => {
        const skill = skills.find((s) => s.id === id);
        return !skill || Boolean(normalizeVersion(skill.latestVersion));
      }),
    );
    setPickedSpaces([...new Set(initialSpaceIds)]);
    setSkillQ('');
    setSpaceQ('');
    setReceipts([]);
    setSubmitting(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) {
      previousSkillsRef.current = skills;
      previousSpacesRef.current = spaces;
      return;
    }
    const changed = previousSkillsRef.current !== skills || previousSpacesRef.current !== spaces;
    previousSkillsRef.current = skills;
    previousSpacesRef.current = spaces;
    if (changed && stepRef.current === 2) {
      setStep(1);
      onToast('技能或空间列表已更新，请重新核对发布内容');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [skills, spaces, open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submitting) {
        e.preventDefault();
        e.stopImmediatePropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, submitting, onClose]);

  const skillById = useMemo(() => new Map(skills.map((s) => [s.id, s])), [skills]);
  const spaceById = useMemo(() => new Map(spaces.map((s) => [s.id, s])), [spaces]);

  useEffect(() => {
    if (!open) return;
    setPickedSkills((prev) => {
      const next = prev.filter((id) => {
        const skill = skillById.get(id);
        return !skill || Boolean(normalizeVersion(skill.latestVersion));
      });
      return next.length === prev.length ? prev : next;
    });
  }, [open, skillById]);

  // 列表加载完成后清掉已不存在的幽灵选中项，避免出现无法取消勾选的隐藏选择。
  useEffect(() => {
    if (!open || dataLoading || dataError) return;
    setPickedSkills((prev) => {
      const next = prev.filter((id) => skillById.has(id));
      return next.length === prev.length ? prev : next;
    });
    setPickedSpaces((prev) => {
      const next = prev.filter((id) => spaceById.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [open, dataLoading, dataError, skillById, spaceById]);
  const fixedSpace =
    initialSpaceIds.length === 1 && initialPerspective === 'space' && initialSpaceIds[0]
      ? spaceById.get(initialSpaceIds[0]) || null
      : null;

  const existing = useMemo(() => {
    const map = new Map<string, { version: string; invalid: boolean; reason?: string }>();
    const spaceCounts = new Map<string, number>();
    for (const sp of spaces) spaceCounts.set(sp.id.trim(), (spaceCounts.get(sp.id.trim()) || 0) + 1);
    for (const sp of spaces) {
      const spaceId = sp.id.trim();
      const duplicateSpace = (spaceCounts.get(spaceId) || 0) > 1;
      for (const m of sp.members || []) {
        const memberSkillId = typeof m.skillId === 'string' ? m.skillId.trim() : '';
        const key = `${spaceId}::${memberSkillId}`;
        const version = normalizeVersion(m.version);
        if (duplicateSpace || map.has(key)) {
          map.set(key, { version: '', invalid: true, reason: '存在重复的空间或技能绑定记录，绑定不明确' });
          continue;
        }
        map.set(key, {
          version,
          invalid: Boolean(sp.bindingInvalid) || Boolean(m.versionInvalid) || !version,
          reason: sp.bindingError || (m.versionInvalid || !version ? '绑定版本信息异常' : undefined),
        });
      }
    }
    return map;
  }, [spaces]);

  const duplicateSkillIds = useMemo(() => {
    const counts = new Map<string, number>();
    for (const skill of skills) counts.set(skill.id.trim(), (counts.get(skill.id.trim()) || 0) + 1);
    return new Set([...counts.entries()].filter(([, count]) => count > 1).map(([id]) => id));
  }, [skills]);

  const spaceInvalidReasons = useMemo(() => {
    const map = new Map<string, string>();
    const counts = new Map<string, number>();
    for (const sp of spaces) counts.set(sp.id.trim(), (counts.get(sp.id.trim()) || 0) + 1);
    for (const sp of spaces) {
      if ((counts.get(sp.id.trim()) || 0) > 1) {
        map.set(sp.id.trim(), '存在重复的空间记录，绑定不明确');
      } else if (sp.bindingInvalid) {
        map.set(sp.id.trim(), sp.bindingError || '空间当前绑定信息异常');
      }
    }
    return map;
  }, [spaces]);

  const pairs = useMemo(() => {
    const out: Array<{
      skill: SkillSummary;
      space: SkillSpace;
      version: string;
      expectedVersion: string | null;
      change: 'new' | 'upgrade' | 'downgrade' | 'change' | 'same' | 'invalid';
      invalidReason?: string;
      conflictVersions?: string[];
    }> = [];
    for (const sid of pickedSkills) {
      const skill = skillById.get(sid);
      if (!skill) continue;
      const version = normalizeVersion(skill.latestVersion);
      if (!version) continue;
      for (const spid of pickedSpaces) {
        const space = spaceById.get(spid);
        if (!space) continue;
        const spaceInvalidReason = spaceInvalidReasons.get(spid.trim());
        if (spaceInvalidReason) {
          out.push({
            skill,
            space,
            version,
            expectedVersion: null,
            change: 'invalid',
            invalidReason: spaceInvalidReason,
          });
          continue;
        }
        if (duplicateSkillIds.has(sid.trim())) {
          out.push({
            skill,
            space,
            version,
            expectedVersion: null,
            change: 'invalid',
            invalidReason: '存在重复的技能记录，绑定不明确',
          });
          continue;
        }
        const existingBinding = existing.get(`${spid.trim()}::${sid.trim()}`);
        const prev = existingBinding?.version || '';
        if (existingBinding?.invalid) {
          out.push({
            skill,
            space,
            version,
            expectedVersion: null,
            change: 'invalid',
            invalidReason: existingBinding.reason,
          });
          continue;
        }
        let change: 'new' | 'upgrade' | 'downgrade' | 'change' | 'same' = 'new';
        if (prev) {
          if (prev === version) change = 'same';
          else {
            const cmp = compareVersionLabels(version, prev);
            change = cmp === null ? 'change' : cmp > 0 ? 'upgrade' : 'downgrade';
          }
        }
        out.push({ skill, space, version, expectedVersion: prev || null, change });
      }
    }
    const grouped = new Map<string, typeof out>();
    for (const pair of out) {
      if (pair.change === 'invalid') continue;
      const key = `${pair.space.id.trim()}\u0000${pair.skill.id.trim()}`;
      if (!grouped.has(key)) grouped.set(key, []);
      grouped.get(key)!.push(pair);
    }
    const deduped: typeof out = [];
    const seenInvalid = new Set<string>();
    for (const pair of out) {
      const key = `${pair.space.id.trim()}\u0000${pair.skill.id.trim()}`;
      if (pair.change === 'invalid') {
        if (seenInvalid.has(key)) continue;
        seenInvalid.add(key);
        deduped.push(pair);
        continue;
      }
      const group = grouped.get(key) || [];
      const signatures = new Set(group.map((item) => JSON.stringify([item.version, item.expectedVersion])));
      if (signatures.size > 1) {
        if (seenInvalid.has(key)) continue;
        seenInvalid.add(key);
        const conflictVersions = [...new Set(group.map((item) => item.version))];
        deduped.push({
          ...pair,
          expectedVersion: null,
          change: 'invalid',
          conflictVersions,
          invalidReason: `同一技能与空间存在多个不同目标版本或期望绑定，绑定不明确（${conflictVersions.join(' / ')}）`,
        });
        continue;
      }
      if (group[0] !== pair) continue;
      deduped.push(pair);
    }
    return deduped;
  }, [pickedSkills, pickedSpaces, skillById, spaceById, existing, spaceInvalidReasons, duplicateSkillIds]);

  const actionable = pairs.filter((p) => p.change !== 'same' && p.change !== 'invalid');
  const invalidPairs = pairs.filter((p) => p.change === 'invalid');
  const conflictInvalidCount = invalidPairs.filter((p) => p.invalidReason?.includes('多个不同目标版本')).length;
  const bindingInvalidCount = invalidPairs.length - conflictInvalidCount;
  const selectedSkillCount = new Set(pairs.map((p) => p.skill.id.trim())).size;
  const selectedSpaceCount = new Set(pairs.map((p) => p.space.id.trim())).size;

  const filteredSkills = useMemo(() => {
    const n = skillQ.trim().toLowerCase();
    return skills.filter((s) => !n || `${s.name} ${s.description} ${s.id}`.toLowerCase().includes(n));
  }, [skills, skillQ]);

  const filteredSpaces = useMemo(() => {
    const n = spaceQ.trim().toLowerCase();
    return spaces.filter((s) => !n || `${s.name} ${s.description} ${s.id}`.toLowerCase().includes(n));
  }, [spaces, spaceQ]);

  // 列表最多展示前 80 条；已选但不在前 80 的项前置展示，避免隐藏勾选被误发布。
  const visibleSkills = useMemo(() => {
    const base = filteredSkills.slice(0, 80);
    const shown = new Set(base.map((s) => s.id));
    const hiddenPicked = filteredSkills.filter((s) => pickedSkills.includes(s.id) && !shown.has(s.id));
    return [...hiddenPicked, ...base];
  }, [filteredSkills, pickedSkills]);

  const visibleSpaces = useMemo(() => {
    const base = filteredSpaces.slice(0, 80);
    const shown = new Set(base.map((s) => s.id));
    const hiddenPicked = filteredSpaces.filter((s) => pickedSpaces.includes(s.id) && !shown.has(s.id));
    return [...hiddenPicked, ...base];
  }, [filteredSpaces, pickedSpaces]);

  if (!open) return null;

  const writable = isWritableMode(mode);
  const dataReady = !dataLoading && !dataError;
  const toggle = (list: string[], id: string, setter: (v: string[]) => void) => {
    if (!writable || !dataReady) return;
    setter(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  };

  const canNext = writable && dataReady && pairs.length > 0;

  const runPublish = async () => {
    if (!isWritableMode(mode) || !dataReady || submittingRef.current) return;
    submittingRef.current = true;
    setStep(3);
    setSubmitting(true);
    setReceipts([]);
    const rawTargets = actionable.length ? actionable : pairs;
    const seenTargets = new Set<string>();
    const targets = rawTargets.filter((t) => {
      const key = JSON.stringify([t.space.id.trim(), t.skill.id.trim(), t.version, t.expectedVersion]);
      if (seenTargets.has(key)) return false;
      seenTargets.add(key);
      return true;
    });
    try {
      const res = await api.publish(
        targets.map((t) => ({
          skillId: t.skill.id.trim(),
          version: t.version,
          spaceId: t.space.id.trim(),
          expectedVersion: t.expectedVersion,
        })),
      );
      const targetList = targets.map((t) => ({
        spaceId: t.space.id.trim(),
        skillId: t.skill.id.trim(),
        version: t.version,
      }));
      const rawReceipts = Array.isArray(res?.receipts) ? res.receipts : [];
      let normalized: Receipt[];
      if (rawReceipts.length !== targetList.length) {
        const message = `回执数量不匹配（期望 ${targetList.length}，收到 ${rawReceipts.length}）`;
        normalized = targetList.map((t) => ({ ...t, status: 'failed' as const, message }));
      } else {
        const used = new Set<number>();
        normalized = targetList.map((t) => {
          const idx = rawReceipts.findIndex(
            (r, i) =>
              !used.has(i) &&
              r &&
              r.spaceId === t.spaceId &&
              r.skillId === t.skillId &&
              String(r.version) === String(t.version),
          );
          if (idx < 0) {
            return {
              ...t,
              status: 'failed' as const,
              message: '未收到匹配的回执（需同时匹配技能、版本与空间）',
            };
          }
          used.add(idx);
          const r = rawReceipts[idx];
          return {
            ...t,
            status: r.status === 'success' ? ('success' as const) : ('failed' as const),
            ...(r.message ? { message: r.message } : {}),
          };
        });
      }
      setReceipts(normalized);
      const failed = normalized.filter((r) => r.status !== 'success').length;
      onToast(failed ? `发布完成，${failed} 项失败` : '发布完成');
      onPublished();
    } catch (err) {
      const message = err instanceof Error ? err.message : '发布失败';
      setReceipts(
        targets.map((t) => ({
          spaceId: t.space.id,
          skillId: t.skill.id,
          version: t.version,
          status: 'failed' as const,
          message,
        })),
      );
      onToast(message);
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  const steps = [
    { n: 1, label: '选择' },
    { n: 2, label: '核对变更' },
    { n: 3, label: '逐项回执' },
  ];

  const renderSkillList = () => (
    <div className="picker-panel">
      <div className="picker-head">
        <div>
          <div className="eyebrow">01 · SKILLS</div>
          <h4>
            选择技能 <span className="picker-count">{pickedSkills.length} 已选</span>
          </h4>
        </div>
        <div className="picker-search">
          <Search size={14} />
          <input
            placeholder="搜索技能名称 / ID"
            value={skillQ}
            onChange={(e) => setSkillQ(e.target.value)}
            disabled={!writable}
          />
        </div>
      </div>
      <div className="picker-list">
        {visibleSkills.map((s) => {
          const version = normalizeVersion(s.latestVersion);
          const selectable = Boolean(version) && !s.latestVersionInvalid && dataReady;
          const checked = selectable && pickedSkills.includes(s.id);
          const validVersions = Array.isArray(s.versions)
            ? s.versions.map((v) => normalizeVersion(v)).filter(Boolean).length
            : 0;
          const versionCount = selectable ? validVersions || 1 : 0;
          return (
            <label key={s.id} className={`check-row ${checked ? 'checked' : ''}`}>
              <input
                type="checkbox"
                checked={checked}
                disabled={!writable || !selectable || !dataReady}
                onChange={() => toggle(pickedSkills, s.id, setPickedSkills)}
              />
              <span className="check-box">{checked ? <Check size={12} /> : null}</span>
              <span className="check-main">
                <strong>{s.name}</strong>
                <em>
                  {s.id} · {version || '无可用版本'}
                </em>
              </span>
              <span className="check-count">{versionCount ? `${versionCount} 版本` : '不可发布'}</span>
            </label>
          );
        })}
        {!filteredSkills.length ? <div className="mini-empty">没有匹配的技能</div> : null}
      </div>
    </div>
  );

  const renderSpaceList = () => (
    <div className="picker-panel">
      <div className="picker-head">
        <div>
          <div className="eyebrow">02 · SKILL SPACES</div>
          <h4>
            选择技能空间 <span className="picker-count">{pickedSpaces.length} 已选</span>
          </h4>
        </div>
        <div className="picker-search">
          <Search size={14} />
          <input
            placeholder="搜索空间名称 / ID"
            value={spaceQ}
            onChange={(e) => setSpaceQ(e.target.value)}
            disabled={!writable}
          />
        </div>
      </div>
      <div className="picker-list">
        {visibleSpaces.map((sp) => {
          const checked = pickedSpaces.includes(sp.id);
          return (
            <label key={sp.id} className={`check-row ${checked ? 'checked' : ''}`}>
              <input
                type="checkbox"
                checked={checked}
                disabled={!writable || !dataReady}
                onChange={() => toggle(pickedSpaces, sp.id, setPickedSpaces)}
              />
              <span className="check-box">{checked ? <Check size={12} /> : null}</span>
              <span className="check-main">
                <strong>{sp.name}</strong>
                <em>
                  {sp.id} · {sp.description || '暂无描述'}
                </em>
              </span>
              <span className="check-count">{sp.skillCount} 技能</span>
            </label>
          );
        })}
        {!filteredSpaces.length ? <div className="mini-empty">没有匹配的空间</div> : null}
      </div>
    </div>
  );

  return (
    <div className="modal-layer" role="dialog" aria-modal="true" aria-label="发布技能到技能空间">
      <div className="modal-scrim" onClick={() => !submitting && onClose()} />
      <div className="modal-card publish-modal" ref={modalRef} tabIndex={-1}>
        <header className="modal-head">
          <div>
            <div className="eyebrow">PUBLISH TO SPACES</div>
            <h2>发布技能</h2>
            <p>
              {fixedSpace
                ? `选择私有技能，发布到「${fixedSpace.name}」。`
                : '按技能分发到多个空间，或按空间补齐多个技能。'}
            </p>
          </div>
          <button type="button" className="icon-btn large" aria-label="关闭" disabled={submitting} onClick={onClose}>
            <X size={18} />
          </button>
        </header>

        <div className="modal-body publish-body">
          <ol className="stepper">
            {steps.map((s) => (
              <li key={s.n} className={`${step === s.n ? 'active' : ''} ${step > s.n ? 'done' : ''}`}>
                <span className="step-dot">{step > s.n ? <Check size={12} /> : s.n}</span>
                <span>{s.label}</span>
                {s.n < 3 ? <i className="step-line" /> : null}
              </li>
            ))}
          </ol>

          {step === 1 && !isWritableMode(mode) ? (
            <div className="info-banner">
              <Lock size={15} />
              <span>
                {mode === 'readonly'
                  ? '当前为只读模式：暂不支持发布操作。'
                  : '服务状态未知或尚未加载完成：发布已禁用，请先恢复连接后重试。'}
              </span>
            </div>
          ) : null}
          {step === 1 && dataLoading ? (
            <div className="info-banner">
              <Loader2 size={15} className="spin" />
              <span>正在刷新最新的技能与空间列表，刷新完成前不可选择或发布。</span>
            </div>
          ) : null}
          {step === 1 && dataError ? (
            <div className="info-banner">
              <CircleAlert size={15} />
              <span>无法获取最新技能与空间列表，发布已禁用：{dataError}</span>
              {onReload ? (
                <button type="button" className="btn ghost compact-btn" onClick={onReload}>
                  重新加载
                </button>
              ) : null}
            </div>
          ) : null}

          {step === 1 && (
            <>
              {fixedSpace ? (
                <>
                  <div className="fixed-space-banner">
                    <span className="eyebrow">TARGET SPACE</span>
                    <strong>{fixedSpace.name}</strong>
                    <em>
                      {fixedSpace.id} · 已有 {fixedSpace.skillCount} 个技能
                    </em>
                  </div>
                  <div className="picker-grid single">{renderSkillList()}</div>
                </>
              ) : (
                <>
                  <div className="perspective-switch">
                    <button
                      type="button"
                      className={perspective === 'skill' ? 'active' : ''}
                      onClick={() => setPerspective('skill')}
                      disabled={!writable}
                    >
                      <PackageCheck size={16} />
                      <span>
                        <strong>技能 → 多空间</strong>
                        <em>先选技能，再选目标空间</em>
                      </span>
                    </button>
                    <button
                      type="button"
                      className={perspective === 'space' ? 'active' : ''}
                      onClick={() => setPerspective('space')}
                      disabled={!writable}
                    >
                      <Layers size={16} />
                      <span>
                        <strong>空间 → 多技能</strong>
                        <em>先选空间，再补齐技能</em>
                      </span>
                    </button>
                  </div>

                  <div className="picker-grid">
                    {perspective === 'skill' ? (
                      <>
                        {renderSkillList()}
                        {renderSpaceList()}
                      </>
                    ) : (
                      <>
                        {renderSpaceList()}
                        {renderSkillList()}
                      </>
                    )}
                  </div>
                </>
              )}
            </>
          )}

          {step === 2 && (
            <div className="review-panel">
              <div className="review-summary">
                <div className="review-stat">
                  <span className="kicker">SELECTED SKILLS</span>
                  <strong>{selectedSkillCount}</strong>
                </div>
                <div className="review-stat">
                  <span className="kicker">TARGET SPACES</span>
                  <strong>{selectedSpaceCount}</strong>
                </div>
                <div className="review-stat accent">
                  <span className="kicker">CHANGES</span>
                  <strong>{actionable.length}</strong>
                </div>
                <div className="review-stat">
                  <span className="kicker">UNCHANGED</span>
                  <strong>{pairs.filter((p) => p.change === 'same').length}</strong>
                </div>
              </div>
              <div className="change-table">
                <div className="change-row change-head">
                  <span>技能</span>
                  <span>版本</span>
                  <span>目标空间</span>
                  <span>变更</span>
                </div>
                {pairs.map((p) => (
                  <div
                    className={`change-row ${p.change === 'same' || p.change === 'invalid' ? 'muted' : ''}`}
                    key={`${p.skill.id}-${p.space.id}`}
                  >
                    <span className="change-skill">
                      <strong>{p.skill.name}</strong>
                      <em>{p.skill.id}</em>
                    </span>
                    <span>
                      <code>{p.conflictVersions?.length ? p.conflictVersions.join(' / ') : p.version}</code>
                    </span>
                    <span className="change-space">
                      <strong>{p.space.name}</strong>
                      <em>{p.space.id}</em>
                    </span>
                    <span>
                      {p.change === 'new' ? (
                        <span className="change-tag new">新增发布</span>
                      ) : p.change === 'upgrade' ? (
                        <span className="change-tag update">升级版本</span>
                      ) : p.change === 'downgrade' ? (
                        <span className="change-tag downgrade">降级版本</span>
                      ) : p.change === 'change' ? (
                        <span className="change-tag update">变更版本</span>
                      ) : p.change === 'invalid' ? (
                        <span className="change-tag downgrade" title={p.invalidReason}>
                          {p.conflictVersions?.length ? '版本冲突' : '绑定异常'}
                        </span>
                      ) : (
                        <span className="change-tag same">已是最新</span>
                      )}
                    </span>
                  </div>
                ))}
                {!pairs.length ? <div className="mini-empty">请返回上一步选择技能与空间</div> : null}
              </div>
              {invalidPairs.length ? (
                <div className="info-banner">
                  <CircleAlert size={15} />
                  <span>
                    {conflictInvalidCount && bindingInvalidCount
                      ? `有 ${bindingInvalidCount} 项目标绑定信息异常、${conflictInvalidCount} 项目标存在版本冲突，无法安全发布，请刷新后重试或调整选择。`
                      : conflictInvalidCount
                        ? `有 ${conflictInvalidCount} 项目标存在多个不同目标版本或期望绑定，绑定不明确，无法安全发布，请只保留一个目标版本后重试。`
                        : `有 ${bindingInvalidCount} 项目标空间当前绑定信息异常，无法安全发布，请刷新后重试或联系空间管理员。`}
                  </span>
                </div>
              ) : actionable.length === 0 && pairs.length > 0 ? (
                <div className="info-banner">
                  <Sparkles size={15} />
                  <span>所选技能已是指定空间的当前版本，无需重复发布。</span>
                </div>
              ) : null}
            </div>
          )}

          {step === 3 && (
            <div className="receipt-panel">
              <div
                className={`receipt-hero ${submitting ? 'running' : receipts.some((r) => r.status !== 'success') ? 'warn' : 'ok'}`}
              >
                {submitting ? <Loader2 size={22} className="spin" /> : <CheckCircle2 size={22} />}
                <div>
                  <h3>
                    {submitting
                      ? `正在发布 ${actionable.length || pairs.length} 项…`
                      : `发布完成 · ${receipts.filter((r) => r.status === 'success').length} 成功 / ${receipts.filter((r) => r.status !== 'success').length} 失败`}
                  </h3>
                  <p>每个「技能 × 空间」都会给出成功或失败原因。</p>
                </div>
              </div>
              <div className="receipt-list">
                {receipts.map((r) => (
                  <div className="receipt-row" key={`${r.spaceId}-${r.skillId}`}>
                    <span className={`receipt-icon ${r.status === 'success' ? 'ok' : 'fail'}`}>
                      {r.status === 'success' ? <Check size={13} /> : <CircleAlert size={13} />}
                    </span>
                    <span className="receipt-main">
                      <strong>{skillById.get(r.skillId)?.name || r.skillId}</strong>
                      <em>
                        → {spaceById.get(r.spaceId)?.name || r.spaceId} · {r.version}
                      </em>
                    </span>
                    <span className={`receipt-status ${r.status}`}>{r.status === 'success' ? '成功' : '失败'}</span>
                    {r.message ? <span className="receipt-msg">{r.message}</span> : null}
                  </div>
                ))}
                {submitting && !receipts.length ? <div className="mini-empty">等待首项回执…</div> : null}
              </div>
            </div>
          )}
        </div>

        <footer className="modal-foot">
          <span className="modal-foot-note">
            {mode === 'readonly'
              ? 'Readonly · 写入阻断'
              : mode === 'preview'
                ? 'Preview · 真实写入'
                : mode === 'admin'
                  ? 'Admin · 真实写入'
                  : mode === 'mock'
                    ? 'Mock · 写入内存状态'
                    : '服务状态未知 · 写入已禁用'}
          </span>
          <div className="modal-foot-actions">
            {step === 1 && (
              <>
                <button type="button" className="btn ghost" onClick={onClose}>
                  取消
                </button>
                <button
                  type="button"
                  className="btn primary"
                  disabled={!canNext}
                  title={!writable ? '只读模式或服务状态未知，写入已禁用' : ''}
                  onClick={() => {
                    if (canNext) setStep(2);
                  }}
                >
                  核对变更 <ArrowRight size={15} />
                </button>
              </>
            )}
            {step === 2 && (
              <>
                <button type="button" className="btn ghost" onClick={() => setStep(1)}>
                  <ArrowLeft size={15} /> 返回选择
                </button>
                <button
                  type="button"
                  className="btn primary"
                  disabled={
                    !dataReady ||
                    !pairs.length ||
                    (actionable.length === 0 && pairs.length > 0) ||
                    !isWritableMode(mode)
                  }
                  onClick={runPublish}
                  title={!isWritableMode(mode) ? '只读模式或服务状态未知，写入已禁用' : ''}
                >
                  {!isWritableMode(mode) ? <Lock size={15} /> : <Rocket size={15} />}
                  {`确认发布 ${actionable.length} 项`}
                </button>
              </>
            )}
            {step === 3 && (
              <button type="button" className="btn primary" disabled={submitting} onClick={onClose}>
                {submitting ? <Loader2 size={15} className="spin" /> : <Check size={15} />}
                {submitting ? '发布中…' : '完成'}
              </button>
            )}
          </div>
        </footer>
      </div>
    </div>
  );
}
