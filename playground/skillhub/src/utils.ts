import {
  Bot,
  Code2,
  Compass,
  Database,
  FileSpreadsheet,
  FileText,
  Globe,
  Image,
  Layers,
  MessageSquareText,
  PenTool,
  Presentation,
  Search,
  ShieldCheck,
  Sparkles,
  Terminal,
  Wrench,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { AppMode } from './types';
import { normalizeVersion } from '../lib/version.mjs';

export { normalizeVersion };


function compareDigitStrings(a: string, b: string): number {
  const left = a.replace(/^0+(?=\d)/, '');
  const right = b.replace(/^0+(?=\d)/, '');
  if (left.length !== right.length) return left.length > right.length ? 1 : -1;
  if (left === right) return 0;
  return left > right ? 1 : -1;
}

export function compareVersionLabels(candidate: string, base: string): number | null {
  const left = candidate.match(/\d+|\D+/g) || [];
  const right = base.match(/\d+|\D+/g) || [];
  const length = Math.min(left.length, right.length);
  for (let i = 0; i < length; i += 1) {
    const lNum = /^\d+$/.test(left[i]);
    const rNum = /^\d+$/.test(right[i]);
    if (lNum !== rNum) return null;
    if (lNum) {
      const relation = compareDigitStrings(left[i], right[i]);
      if (relation !== 0) return relation;
    } else if (left[i].toLowerCase() !== right[i].toLowerCase()) {
      return null;
    }
  }
  if (left.length === right.length) return 0;
  const longer = left.length > right.length ? left : right;
  if (longer[length].startsWith('-')) return left.length > right.length ? -1 : 1;
  return left.length < right.length ? -1 : 1;
}

export function formatDate(ms: number): string {
  if (!ms) return '—';
  const d = new Date(ms);
  const now = new Date();
  const diff = now.getTime() - d.getTime();
  if (diff >= 0 && diff < 60_000) return '刚刚';
  if (diff >= 0 && diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff >= 0 && diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  if (diff >= 0 && diff < 7 * 86_400_000) return `${Math.floor(diff / 86_400_000)} 天前`;
  const y = d.getFullYear();
  const m = `${d.getMonth() + 1}`.padStart(2, '0');
  const day = `${d.getDate()}`.padStart(2, '0');
  return y === now.getFullYear() ? `${m}-${day}` : `${y}-${m}-${day}`;
}

export function formatFullDate(ms: number): string {
  if (!ms) return '—';
  const d = new Date(ms);
  const pad = (n: number) => `${n}`.padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function shortId(id: string, head = 6, tail = 4): string {
  if (!id) return '';
  if (id.length <= head + tail + 1) return id;
  return `${id.slice(0, head)}…${id.slice(-tail)}`;
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through
  }
  try {
    const el = document.createElement('textarea');
    el.value = text;
    el.style.position = 'fixed';
    el.style.opacity = '0';
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

type IconType = LucideIcon;

const VISUALS: Array<{ tone: string; Icon: IconType; keywords: RegExp }> = [
  { tone: 'rose', Icon: Presentation, keywords: /pptx|slide|presentation|幻灯|演示/ },
  { tone: 'green', Icon: FileSpreadsheet, keywords: /xlsx|excel|spreadsheet|表格|sheet/ },
  { tone: 'amber', Icon: FileText, keywords: /pdf|docx|word|文档|report|报告/ },
  { tone: 'blue', Icon: Globe, keywords: /search|web|browser|link|网页|搜索|url|http/ },
  { tone: 'violet', Icon: ShieldCheck, keywords: /security|review|audit|安全|审查|漏洞|scan/ },
  { tone: 'cyan', Icon: Database, keywords: /supabase|sql|database|数据|tos|存储/ },
  { tone: 'blue', Icon: Code2, keywords: /code|frontend|api|python|mcp|开发|代码|接口/ },
  { tone: 'slate', Icon: Terminal, keywords: /cli|command|shell|terminal|脚本/ },
  { tone: 'violet', Icon: Sparkles, keywords: /design|brand|theme|canvas|art|设计|主题|创意/ },
  { tone: 'green', Icon: Image, keywords: /image|video|photo|图片|视频/ },
  { tone: 'amber', Icon: MessageSquareText, keywords: /meeting|weekly|note|comm|sms|会议|周报|短信|沟通/ },
  { tone: 'cyan', Icon: Bot, keywords: /agent|skill-creator|assistant|智能体/ },
  { tone: 'rose', Icon: PenTool, keywords: /write|edit|文案|写作/ },
  { tone: 'slate', Icon: Layers, keywords: /workflow|batch|tool|工具/ },
  { tone: 'blue', Icon: Compass, keywords: /research|deep|study|调研|研究/ },
];

export function skillVisual(_name: string, _description: string): { tone: string; Icon: IconType } {
  // 技能图标统一使用默认图标，避免按关键词推断导致同一列表图标显得随机。
  return { tone: 'blue', Icon: Wrench };
}

export function isWritableMode(mode: AppMode | undefined | null): boolean {
  return mode === 'preview' || mode === 'admin' || mode === 'mock';
}

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

export function trapTabKey(e: KeyboardEvent, container: HTMLElement | null): boolean {
  if (e.key !== 'Tab' || !container) return false;
  const nodes = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) => el.getClientRects().length > 0,
  );
  if (!nodes.length) {
    e.preventDefault();
    container.focus({ preventScroll: true });
    return true;
  }
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  const active = document.activeElement as HTMLElement | null;
  if (!active || active === container || !container.contains(active)) {
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
    return true;
  }
  if (e.shiftKey && active === first) {
    e.preventDefault();
    last.focus();
    return true;
  }
  if (!e.shiftKey && active === last) {
    e.preventDefault();
    first.focus();
    return true;
  }
  return false;
}

export function statusLabel(status: string): string {
  switch (status) {
    case 'running':
      return '运行中';
    case 'failed':
      return '失败';
    case 'creating':
      return '创建中';
    case 'updating':
      return '更新中';
    case 'deleting':
      return '删除中';
    case 'succeeded':
      return '扫描完成';
    case 'never_scanned':
      return '未扫描';
    case 'unavailable':
      return '共享技能';
    case 'queued':
      return '排队中';
    case 'disabled':
      return '已停用';
    default:
      return status === 'unknown' || !status ? '未知' : status;
  }
}

export function priorityLabel(priority: string): string {
  switch (priority) {
    case 'P0':
      return 'P0 阻断';
    case 'P1':
      return 'P1 重要';
    case 'P2':
      return 'P2 建议';
    default:
      return priority;
  }
}

export function groupLabel(group: string): string {
  switch (group) {
    case 'frontmatter':
      return 'Frontmatter';
    case 'structure':
      return '目录结构';
    case 'content':
      return '内容规范';
    case 'script':
      return '脚本规范';
    default:
      return group || '通用';
  }
}

export const HOSTS = [
  { key: 'claude-code', label: 'Claude Code', path: '~/.claude/skills' },
  { key: 'trae', label: 'Trae', path: '.trae/skills' },
  { key: 'codex', label: 'Codex', path: '~/.codex/skills' },
  { key: 'cursor', label: 'Cursor', path: '.cursor/skills' },
  { key: 'opencode', label: 'OpenCode', path: '~/.config/opencode/skills' },
];
