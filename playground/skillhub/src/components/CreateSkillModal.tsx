/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, FileArchive, FileCode2, Link2, Loader2, Lock, Plus, UploadCloud, X } from 'lucide-react';
import { api } from '../api';
import type { AppMode, SkillSpace } from '../types';
import { isWritableMode } from '../utils';
import { useFocusTrap } from '../useFocusTrap';

type SourceKey = 'write' | 'zip' | 'tos';

interface Draft {
  name: string;
  description: string;
  skillMd: string;
  fileName: string;
  fileSize: number;
  zipFile: File | null;
  tosUrl: string;
  spaces: string[];
  source: SourceKey;
}

const EMPTY_DRAFT: Draft = {
  name: '',
  description: '',
  skillMd:
    '---\nname: my-skill\ndescription: 描述这个技能做什么、何时使用\n---\n\n# My Skill\n\n## 使用步骤\n\n1. 说明触发条件与输入\n2. 说明执行步骤与输出\n',
  fileName: '',
  fileSize: 0,
  zipFile: null,
  tosUrl: '',
  spaces: [],
  source: 'write',
};

interface Props {
  open: boolean;
  mode: AppMode;
  spaces: SkillSpace[];
  onClose: () => void;
  onToast: (msg: string) => void;
  onCreated: () => void;
}

export function CreateSkillModal({ open, mode, spaces, onClose, onToast, onCreated }: Props) {
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [spaceFilter, setSpaceFilter] = useState('');
  const fileRef = useRef<HTMLInputElement>(null);
  const modalRef = useRef<HTMLDivElement>(null);
  const modeRef = useRef(mode);
  modeRef.current = mode;
  useFocusTrap(open, modalRef);

  useEffect(() => {
    if (!open) return;
    setError('');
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
    document.body.style.overflow = open ? 'hidden' : '';
    return () => {
      document.body.style.overflow = '';
    };
  }, [open]);

  const writable = isWritableMode(mode);
  const patch = (p: Partial<Draft>) => {
    if (!writable) return;
    setDraft((d) => ({ ...d, ...p }));
  };

  const filteredSpaces = useMemo(() => {
    const n = spaceFilter.trim().toLowerCase();
    return spaces.filter((s) => !n || `${s.name} ${s.description} ${s.id}`.toLowerCase().includes(n));
  }, [spaces, spaceFilter]);

  const availableSpaces = draft.spaces.filter((id) => spaces.some((space) => space.id === id));
  const missingSpaces = draft.spaces.length - availableSpaces.length;
  const canSubmit = useMemo(() => {
    if (!isWritableMode(mode) || missingSpaces > 0) return false;
    if (!draft.name.trim()) return false;
    if (draft.source === 'tos') return /^(tos:\/\/|https:\/\/)\S+/.test(draft.tosUrl.trim());
    if (draft.source === 'zip') return Boolean(draft.fileName);
    return Boolean(draft.skillMd.trim());
  }, [draft, mode, missingSpaces]);

  if (!open) return null;

  const sources: Array<{ key: SourceKey; label: string; hint: string; icon: React.ReactNode }> = [
    { key: 'write', label: '编写说明', hint: '在线编辑 SKILL.md', icon: <FileCode2 size={16} /> },
    { key: 'zip', label: '上传 ZIP', hint: '打包上传技能目录', icon: <FileArchive size={16} /> },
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
    const name = draft.name.trim();
    const description = draft.description;
    try {
      const payload: {
        name: string;
        description: string;
        source: SourceKey;
        skillMd?: string;
        zipBase64?: string;
        tosUrl?: string;
        skillSpaces: string[];
      } = {
        name,
        description,
        source: draft.source,
        skillSpaces: draft.spaces,
      };
      if (draft.source === 'write') {
        payload.skillMd = draft.skillMd;
      } else if (draft.source === 'zip') {
        if (!draft.zipFile) throw new Error('请选择 ZIP 文件');
        payload.zipBase64 = await fileToBase64(draft.zipFile);
      } else {
        payload.tosUrl = draft.tosUrl.trim();
      }
      if (!isWritableMode(modeRef.current)) {
        throw new Error('当前模式已变为只读或服务状态未知，已取消提交');
      }
      const result = await api.createSkill(payload);
      onCreated();
      setDraft(EMPTY_DRAFT);
      const suffix = result.id ? `（${result.id}）` : '';
      onToast(
        draft.spaces.length
          ? `已创建技能「${name}」${suffix}，并发布到 ${draft.spaces.length} 个空间`
          : `已创建技能「${name}」${suffix}`,
      );
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="modal-layer" role="dialog" aria-modal="true" aria-label="新建私有技能">
      <div className="modal-scrim" onClick={() => !submitting && onClose()} />
      <div className="modal-card create-modal" ref={modalRef} tabIndex={-1}>
        <header className="modal-head">
          <div>
            <div className="eyebrow">PRIVATE LIBRARY · NEW SKILL</div>
            <h2>新建私有技能</h2>
            <p>选择一种来源编写或导入技能，切换来源不会丢失已填写的草稿。</p>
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
                aria-selected={draft.source === s.key}
                className={`source-tab ${draft.source === s.key ? 'active' : ''}`}
                onClick={() => patch({ source: s.key })}
                disabled={!writable}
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
              <span className="field-label">
                技能名称 <i>*</i>
              </span>
              <input
                type="text"
                value={draft.name}
                placeholder="例如：release-notes-writer"
                onChange={(e) => patch({ name: e.target.value })}
                disabled={!writable}
              />
            </label>
            <label className="field">
              <span className="field-label">技能描述</span>
              <textarea
                value={draft.description}
                rows={2}
                placeholder="说明这个技能做什么、何时触发"
                onChange={(e) => patch({ description: e.target.value })}
                disabled={!writable}
              />
            </label>
          </div>

          {draft.source === 'write' ? (
            <div className="field">
              <span className="field-label">SKILL.md 内容</span>
              <textarea
                className="code-editor"
                value={draft.skillMd}
                rows={9}
                spellCheck={false}
                onChange={(e) => patch({ skillMd: e.target.value })}
                disabled={!writable}
              />
              <span className="field-hint">frontmatter 需要包含 name 与 description 字段，安装时会严格校验。</span>
            </div>
          ) : null}

          {draft.source === 'zip' ? (
            <div className="field">
              <span className="field-label">技能 ZIP 包</span>
              <div
                className={`upload-zone ${draft.fileName ? 'has-file' : ''} ${!writable ? 'disabled' : ''}`}
                onClick={() => writable && fileRef.current?.click()}
                role="button"
                tabIndex={writable ? 0 : -1}
                aria-disabled={!writable}
                onKeyDown={(e) => {
                  if (writable && e.key === 'Enter') fileRef.current?.click();
                }}
              >
                {draft.fileName ? (
                  <>
                    <FileArchive size={26} />
                    <strong>{draft.fileName}</strong>
                    <span>{(draft.fileSize / 1024).toFixed(1)} KB · 点击可重新选择</span>
                  </>
                ) : (
                  <>
                    <UploadCloud size={26} />
                    <strong>点击选择 ZIP 文件</strong>
                    <span>包内需包含 SKILL.md；禁止绝对路径与路径穿越</span>
                  </>
                )}
                <input
                  ref={fileRef}
                  type="file"
                  accept=".zip,application/zip"
                  hidden
                  disabled={!writable}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) patch({ fileName: file.name, fileSize: file.size, zipFile: file });
                  }}
                />
              </div>
            </div>
          ) : null}

          {draft.source === 'tos' ? (
            <div className="field">
              <span className="field-label">
                TOS 地址 <i>*</i>
              </span>
              <input
                type="text"
                className="mono-input"
                value={draft.tosUrl}
                placeholder="https://bucket.tos-cn-beijing.volces.com/path/skill.zip"
                onChange={(e) => patch({ tosUrl: e.target.value })}
                disabled={!writable}
              />
              <span className="field-hint">
                TOS 地址会作为技能包来源；若填写了名称与描述，需与包内 SKILL.md 保持一致。
              </span>
            </div>
          ) : null}

          <div className="field">
            <span className="field-label">
              同时发布到技能空间 <em className="optional">可选 · {draft.spaces.length} 已选</em>
            </span>
            {missingSpaces > 0 && (
              <div className="form-error" role="alert">
                有 {missingSpaces} 个已选空间已不在列表中。
                <button
                  type="button"
                  className="text-link"
                  disabled={!writable || submitting}
                  onClick={() => patch({ spaces: availableSpaces })}
                >
                  移除失效选项
                </button>
              </div>
            )}
            <div className="space-picker">
              <div className="space-picker-search">
                <input
                  type="text"
                  placeholder="筛选空间名称或 ID"
                  value={spaceFilter}
                  onChange={(e) => setSpaceFilter(e.target.value)}
                  disabled={!writable}
                />
              </div>
              <div className="space-picker-list">
                {filteredSpaces.map((sp) => {
                  const checked = draft.spaces.includes(sp.id);
                  return (
                    <label key={sp.id} className={`check-row ${checked ? 'checked' : ''}`}>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!writable}
                        onChange={() =>
                          patch({
                            spaces: checked ? draft.spaces.filter((x) => x !== sp.id) : [...draft.spaces, sp.id],
                          })
                        }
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
            {mode === 'preview'
              ? 'Preview · 真实写入'
              : mode === 'readonly'
                ? 'Readonly · 写入阻断'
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
              {submitting ? <Loader2 size={15} className="spin" /> : <Plus size={15} />}
              {submitting ? '创建中…' : '创建技能'}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}
