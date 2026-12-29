/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, FileArchive, FileCode2, Link2, Loader2, Lock, RefreshCw, UploadCloud, X } from 'lucide-react';
import { api } from '../api';
import type { AppMode, SkillSpace } from '../types';
import { isWritableMode, normalizeVersion } from '../utils';
import { useFocusTrap } from '../useFocusTrap';

type SourceKey = 'write' | 'zip' | 'tos';

interface Props {
  open: boolean;
  mode: AppMode;
  skillId: string;
  skillName: string;
  baseVersion: string;
  initialDescription: string;
  initialSkillMd: string;
  spaces: SkillSpace[];
  initialSpaceIds: string[];
  initialSpaceVersions?: Record<string, string>;
  ambiguousSpaceIds?: string[];
  onClose: () => void;
  onToast: (msg: string) => void;
  onSaved: () => void;
}

export function EditSkillModal({
  open,
  mode,
  skillId,
  skillName,
  baseVersion,
  initialDescription,
  initialSkillMd,
  spaces,
  initialSpaceIds,
  initialSpaceVersions = {},
  ambiguousSpaceIds = [],
  onClose,
  onToast,
  onSaved,
}: Props) {
  const [source, setSource] = useState<SourceKey>('write');
  const [description, setDescription] = useState('');
  const [skillMd, setSkillMd] = useState('');
  const [tosUrl, setTosUrl] = useState('');
  const [fileName, setFileName] = useState('');
  const [fileSize, setFileSize] = useState(0);
  const [zipFile, setZipFile] = useState<File | null>(null);
  const [pickedSpaces, setPickedSpaces] = useState<string[]>([]);
  const [spaceFilter, setSpaceFilter] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const fileRef = useRef<HTMLInputElement>(null);
  const modalRef = useRef<HTMLDivElement>(null);
  const modeRef = useRef(mode);
  modeRef.current = mode;
  useFocusTrap(open, modalRef);

  useEffect(() => {
    if (!open) return;
    setSource('write');
    setDescription(initialDescription || '');
    setSkillMd(initialSkillMd || '');
    setTosUrl('');
    setFileName('');
    setFileSize(0);
    setZipFile(null);
    setPickedSpaces([...new Set(initialSpaceIds)]);
    setSpaceFilter('');
    setSubmitting(false);
    setError('');
    // 仅随弹窗打开重置，避免父级刷新时覆盖正在编辑的草稿。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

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

  useEffect(() => {
    if (!open) return;
    document.body.style.overflow = 'hidden';
    return () => {
      // 详情抽屉可能仍然打开，关闭编辑弹窗时不能把它的滚动锁一起释放。
      document.body.style.overflow = document.querySelector('.drawer-layer') ? 'hidden' : '';
    };
  }, [open]);

  // 已绑定但不在当前空间列表里的目标也必须渲染出来，否则用户看不到也取消不了，仍会被发布。
  const pickerSpaces = useMemo(() => {
    const known = new Set(spaces.map((s) => s.id));
    const placeholders: SkillSpace[] = pickedSpaces
      .filter((id) => !known.has(id))
      .map((id) => ({
        id,
        name: id,
        description: '该空间不在当前已加载的空间列表中（已绑定，取消勾选可跳过本次发布）',
        status: 'unknown',
        createdAt: 0,
        updatedAt: 0,
        project: '',
        skillCount: 0,
        members: [],
      }));
    return [...placeholders, ...spaces];
  }, [spaces, pickedSpaces]);

  const filteredSpaces = useMemo(() => {
    const n = spaceFilter.trim().toLowerCase();
    return pickerSpaces.filter((s) => !n || `${s.name} ${s.description} ${s.id}`.toLowerCase().includes(n));
  }, [pickerSpaces, spaceFilter]);

  const writable = isWritableMode(mode);
  const ambiguousSpaceSet = useMemo(() => new Set(ambiguousSpaceIds), [ambiguousSpaceIds]);

  type ExpectedBinding =
    { state: 'bound'; version: string } | { state: 'unbound' } | { state: 'ambiguous'; reason: string };

  const expectedForSpace = (spaceId: string): ExpectedBinding => {
    if (ambiguousSpaceSet.has(spaceId)) {
      return { state: 'ambiguous', reason: '存在重复或异常的空间绑定记录' };
    }
    if (Object.prototype.hasOwnProperty.call(initialSpaceVersions, spaceId)) {
      const version = normalizeVersion(initialSpaceVersions[spaceId]);
      return version ? { state: 'bound', version } : { state: 'ambiguous', reason: '绑定版本信息异常' };
    }
    const space = spaces.find((item) => item.id === spaceId);
    if (!space) return { state: 'ambiguous', reason: '未找到空间当前绑定信息' };
    if (space.bindingInvalid) return { state: 'ambiguous', reason: space.bindingError || '空间绑定信息异常' };
    const matches = (space.members || []).filter((item) => item.skillId === skillId);
    if (matches.some((item) => item.versionInvalid)) {
      return { state: 'ambiguous', reason: '绑定版本信息异常' };
    }
    if (matches.length > 1) return { state: 'ambiguous', reason: '存在重复的技能绑定记录' };
    if (!matches.length) return { state: 'unbound' };
    const version = normalizeVersion(matches[0].version);
    return version ? { state: 'bound', version } : { state: 'ambiguous', reason: '绑定版本信息异常' };
  };

  const ambiguousPicked = pickedSpaces
    .map((spaceId) => ({ spaceId, expected: expectedForSpace(spaceId) }))
    .filter((item) => item.expected.state === 'ambiguous');
  const spaceLabel = (spaceId: string) => {
    const space = pickerSpaces.find((item) => item.id === spaceId);
    return space && space.name !== spaceId ? `${space.name}（${spaceId}）` : spaceId;
  };

  const canSubmit = useMemo(() => {
    if (!writable || submitting) return false;
    if (ambiguousPicked.length) return false;
    if (source === 'write') return Boolean(skillMd.trim());
    if (source === 'zip') return Boolean(zipFile);
    return /^(tos:\/\/|https:\/\/)\S+/.test(tosUrl.trim());
  }, [writable, submitting, ambiguousPicked.length, source, skillMd, zipFile, tosUrl]);
  // 提交期间锁定全部输入，避免请求发出后继续修改草稿造成静默丢弃或误发布。
  const locked = !writable || submitting;

  if (!open) return null;

  const sources: Array<{ key: SourceKey; label: string; hint: string; icon: React.ReactNode }> = [
    { key: 'write', label: '编辑说明', hint: '修改 SKILL.md 生成新版本', icon: <FileCode2 size={16} /> },
    { key: 'zip', label: '上传 ZIP', hint: '上传完整新技能包', icon: <FileArchive size={16} /> },
    { key: 'tos', label: 'TOS 地址', hint: '引用对象存储压缩包', icon: <Link2 size={16} /> },
  ];

  const fileToBase64 = (file: File) =>
    new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || '');
        resolve(result.includes(',') ? result.slice(result.indexOf(',') + 1) : result);
      };
      reader.onerror = () => reject(new Error('读取 ZIP 文件失败'));
      reader.readAsDataURL(file);
    });

  const submit = async () => {
    if (!canSubmit || submitting || !isWritableMode(mode)) return;
    setSubmitting(true);
    setError('');
    try {
      if (ambiguousPicked.length) {
        throw new Error(
          `目标空间 ${ambiguousPicked.map((item) => spaceLabel(item.spaceId)).join('、')} 绑定信息不明确，已禁止附带发布，请刷新详情重新核对或取消勾选这些空间`,
        );
      }
      const expectedSpaceVersions: Record<string, string | null> = {};
      for (const spaceId of pickedSpaces) {
        const expected = expectedForSpace(spaceId);
        if (expected.state === 'ambiguous') {
          throw new Error(
            `目标空间 ${spaceLabel(spaceId)} 绑定信息不明确（${expected.reason}），已禁止附带发布，请刷新详情重新核对或取消勾选该空间`,
          );
        }
        expectedSpaceVersions[spaceId] = expected.state === 'unbound' ? null : expected.version;
      }
      const payload: {
        description: string;
        source: SourceKey;
        skillMd?: string;
        zipBase64?: string;
        tosUrl?: string;
        baseVersion?: string;
        skillSpaces?: string[];
        expectedSpaceVersions?: Record<string, string | null>;
      } = {
        description,
        source,
        baseVersion,
        skillSpaces: pickedSpaces,
        expectedSpaceVersions,
      };
      if (source === 'write') payload.skillMd = skillMd;
      else if (source === 'zip') {
        if (!zipFile) throw new Error('请选择 ZIP 文件');
        payload.zipBase64 = await fileToBase64(zipFile);
      } else payload.tosUrl = tosUrl.trim();
      if (!isWritableMode(modeRef.current)) {
        throw new Error('当前模式已变为只读或服务状态未知，已取消提交');
      }
      const result = await api.updateSkill(skillId, payload);
      if (result.publishError) {
        const succeeded = (result.publishedTo || []).map((spaceId) => spaceLabel(spaceId));
        onToast(
          `已生成新版本 ${result.version}${succeeded.length ? `；已成功发布到 ${succeeded.join('、')}` : ''}；发布失败：${result.publishError}`,
        );
      } else if (result.unchanged) {
        onToast('技能包内容未变化，未生成新版本');
      } else {
        onToast(
          result.publishedTo?.length
            ? `已生成新版本 ${result.version}，并发布到 ${result.publishedTo.length} 个空间`
            : `已生成新版本 ${result.version}`,
        );
      }
      onSaved();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '更新技能失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="modal-layer" role="dialog" aria-modal="true" aria-label={`编辑技能 ${skillName}`}>
      <div className="modal-scrim" onClick={() => !submitting && onClose()} />
      <div className="modal-card create-modal" ref={modalRef} tabIndex={-1}>
        <header className="modal-head">
          <div>
            <div className="eyebrow">PRIVATE LIBRARY · NEW VERSION</div>
            <h2>编辑技能 · 生成新版本</h2>
            <p>基于当前版本 {baseVersion || '最新版本'} 修改内容，保存后会上传并创建新版本。</p>
          </div>
          <button type="button" className="icon-btn large" aria-label="关闭" onClick={onClose} disabled={submitting}>
            <X size={18} />
          </button>
        </header>

        <div className="modal-body create-body">
          <div className="source-tabs" role="tablist">
            {sources.map((s) => (
              <button
                key={s.key}
                type="button"
                role="tab"
                aria-selected={source === s.key}
                className={`source-tab ${source === s.key ? 'active' : ''}`}
                onClick={() => {
                  if (!locked) setSource(s.key);
                }}
                disabled={locked}
              >
                <span className="source-tab-icon">{s.icon}</span>
                <span>
                  <strong>{s.label}</strong>
                  <em>{s.hint}</em>
                </span>
              </button>
            ))}
          </div>

          <div className="form-grid">
            <label className="field">
              <span className="field-label">技能名称</span>
              <input type="text" value={skillName} disabled readOnly />
              <span className="field-hint">技能名称创建后不可修改。</span>
            </label>
            <label className="field">
              <span className="field-label">技能描述</span>
              <textarea
                value={description}
                rows={2}
                placeholder="说明这个技能做什么、何时触发"
                onChange={(e) => setDescription(e.target.value)}
                disabled={locked}
              />
            </label>
          </div>

          {source === 'write' ? (
            <div className="field">
              <span className="field-label">SKILL.md 内容</span>
              <textarea
                className="code-editor"
                value={skillMd}
                rows={12}
                spellCheck={false}
                onChange={(e) => setSkillMd(e.target.value)}
                disabled={locked}
              />
              <span className="field-hint">仅修改 SKILL.md，包内其他文件会从当前版本原样保留。</span>
            </div>
          ) : null}

          {source === 'zip' ? (
            <div className="field">
              <span className="field-label">新版本 ZIP 包</span>
              <div
                className={`upload-zone ${fileName ? 'has-file' : ''} ${!writable ? 'disabled' : ''}`}
                onClick={() => !locked && fileRef.current?.click()}
                role="button"
                tabIndex={locked ? -1 : 0}
                aria-disabled={locked}
                onKeyDown={(e) => {
                  if (!locked && e.key === 'Enter') fileRef.current?.click();
                }}
              >
                {fileName ? (
                  <>
                    <FileArchive size={26} />
                    <strong>{fileName}</strong>
                    <span>{(fileSize / 1024).toFixed(1)} KB · 点击可重新选择</span>
                  </>
                ) : (
                  <>
                    <UploadCloud size={26} />
                    <strong>点击选择 ZIP 文件</strong>
                    <span>包内需包含 SKILL.md；上传后会替换当前版本内容</span>
                  </>
                )}
                <input
                  ref={fileRef}
                  type="file"
                  accept=".zip,application/zip"
                  hidden
                  disabled={locked}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) {
                      setFileName(file.name);
                      setFileSize(file.size);
                      setZipFile(file);
                    }
                  }}
                />
              </div>
            </div>
          ) : null}

          {source === 'tos' ? (
            <div className="field">
              <span className="field-label">
                TOS 地址 <i>*</i>
              </span>
              <input
                type="text"
                className="mono-input"
                value={tosUrl}
                placeholder="tos://bucket/path/to/skill.zip"
                onChange={(e) => setTosUrl(e.target.value)}
                disabled={locked}
              />
              <span className="field-hint">
                TOS 地址会作为新版本技能包来源；若填写了描述，需与包内 SKILL.md 保持一致。
              </span>
            </div>
          ) : null}

          <div className="field">
            <span className="field-label">
              同时发布到技能空间 <em className="optional">可选 · {pickedSpaces.length} 已选</em>
            </span>
            <div className="space-picker">
              <div className="space-picker-search">
                <input
                  type="text"
                  placeholder="筛选空间名称或 ID"
                  value={spaceFilter}
                  onChange={(e) => setSpaceFilter(e.target.value)}
                  disabled={locked}
                />
              </div>
              <div className="space-picker-list">
                {filteredSpaces.map((sp) => {
                  const checked = pickedSpaces.includes(sp.id);
                  return (
                    <label key={sp.id} className={`check-row ${checked ? 'checked' : ''}`}>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={locked}
                        onChange={() => {
                          if (locked) return;
                          setPickedSpaces(checked ? pickedSpaces.filter((x) => x !== sp.id) : [...pickedSpaces, sp.id]);
                        }}
                      />
                      <span className="check-box">{checked ? <Check size={12} /> : null}</span>
                      <span className="check-main">
                        <strong>{sp.name}</strong>
                        <em>{sp.id}</em>
                      </span>
                      <span className="check-count">{sp.skillCount} 技能</span>
                    </label>
                  );
                })}
                {!filteredSpaces.length ? <div className="mini-empty">没有匹配的技能空间</div> : null}
              </div>
            </div>
          </div>

          {ambiguousPicked.length ? (
            <div className="form-error">
              目标空间 {ambiguousPicked.map((item) => spaceLabel(item.spaceId)).join('、')}{' '}
              绑定信息不明确，已禁止附带发布；请刷新详情重新核对，或取消勾选这些空间后再保存。
            </div>
          ) : null}
          {!isWritableMode(mode) ? (
            <div className="info-banner">
              <Lock size={15} />
              <span>
                {mode === 'readonly'
                  ? '当前为只读模式：暂不支持写入操作，请切换到可写模式后重试。'
                  : '服务状态未知或尚未加载完成：写入已禁用，请先恢复连接后重试。'}
              </span>
            </div>
          ) : null}
          {error ? <div className="form-error">{error}</div> : null}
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
            <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
              取消
            </button>
            <button type="button" className="btn primary" disabled={!canSubmit || submitting} onClick={submit}>
              {submitting ? <Loader2 size={15} className="spin" /> : <RefreshCw size={15} />}
              {submitting ? '保存中…' : '保存并生成新版本'}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}
