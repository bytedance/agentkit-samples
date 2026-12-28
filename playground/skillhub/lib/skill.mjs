/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import fs from 'node:fs';
import path from 'node:path';
import { ZipError, readZip } from './zip.mjs';

export class SkillValidationError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'SkillValidationError';
    this.code = code;
  }
}

const TEXT_EXT = new Set([
  '.md',
  '.markdown',
  '.txt',
  '.json',
  '.yaml',
  '.yml',
  '.toml',
  '.js',
  '.mjs',
  '.cjs',
  '.ts',
  '.py',
  '.sh',
  '.css',
  '.html',
]);
export const MAX_SKILL_MD = 1024 * 1024;

export function parseFrontmatter(text) {
  const normalized = String(text ?? '')
    .replace(/^\uFEFF/, '')
    .replace(/\r\n?/g, '\n');
  const allLines = normalized.split('\n');
  if (!/^---[ \t]*(?:#.*)?$/.test(allLines[0] || '')) {
    throw new SkillValidationError('NO_FRONTMATTER', 'SKILL.md 必须以 --- frontmatter 开头');
  }
  let closeIndex = -1;
  for (let i = 1; i < allLines.length; i += 1) {
    if (/^---[ \t]*(?:#.*)?$/.test(allLines[i])) {
      closeIndex = i;
      break;
    }
  }
  if (closeIndex < 0) throw new SkillValidationError('NO_FRONTMATTER', 'SKILL.md frontmatter 缺少结束 ---');
  const lines = allLines.slice(1, closeIndex);
  const body = allLines.slice(closeIndex + 1).join('\n');

  const data = {};
  let pos = 0;

  const setOwn = (obj, key, value) => {
    Object.defineProperty(obj, key, { value, enumerable: true, configurable: true, writable: true });
  };
  const leadingWhitespace = (line) => (line.match(/^[ \t]*/) || [''])[0].length;
  const isBlankLine = (line) => line.trim() === '';
  const isCommentLine = (line) => line.trim().startsWith('#');
  const isListItemContent = (content) => content === '-' || /^-[ \t]/.test(content);

  const splitInlineComment = (rawValue) => {
    let quote = '';
    let escaped = false;
    for (let i = 0; i < rawValue.length; i += 1) {
      const ch = rawValue[i];
      if (quote === '"' && ch === '\\' && !escaped) {
        escaped = true;
        continue;
      }
      if (escaped) {
        escaped = false;
        continue;
      }
      if (quote) {
        if (ch === quote) {
          if (quote === "'" && rawValue[i + 1] === "'") {
            i += 1;
            continue;
          }
          quote = '';
        }
        continue;
      }
      if (ch === '"' || ch === "'") {
        const before = rawValue.slice(0, i);
        const atScalarStart = !before.trim() || /[:[,?-]\s*$/.test(before);
        if (atScalarStart) {
          quote = ch;
          continue;
        }
      }
      if (ch === '#' && (i === 0 || /\s/.test(rawValue[i - 1]))) {
        return rawValue.slice(0, i).trimEnd();
      }
    }
    return rawValue;
  };

  const findClosingQuote = (value, quote) => {
    if (!value.startsWith(quote)) return -1;
    return scanQuoteLine(value, quote, 1);
  };

  const scanQuoteLine = (value, quote, startAt) => {
    let i = startAt;
    while (i < value.length) {
      const ch = value[i];
      if (quote === '"') {
        if (ch === '\\') {
          i += 2;
          continue;
        }
        if (ch === '"') return i;
        i += 1;
      } else {
        if (ch === "'") {
          if (value[i + 1] === "'") {
            i += 2;
            continue;
          }
          return i;
        }
        i += 1;
      }
    }
    return -1;
  };

  const decodeDoubleQuoted = (content) => {
    let out = '';
    for (let i = 0; i < content.length; i += 1) {
      const ch = content[i];
      if (ch !== '\\') {
        out += ch;
        continue;
      }
      const next = content[i + 1];
      if (next === undefined) {
        out += '\\';
        break;
      }
      i += 1;
      switch (next) {
        case '0':
          out += '\0';
          break;
        case 'a':
          out += '\x07';
          break;
        case 'b':
          out += '\b';
          break;
        case 't':
        case '\t':
          out += '\t';
          break;
        case 'n':
          out += '\n';
          break;
        case 'v':
          out += '\v';
          break;
        case 'f':
          out += '\f';
          break;
        case 'r':
          out += '\r';
          break;
        case 'e':
          out += '\x1b';
          break;
        case ' ':
          out += ' ';
          break;
        case '"':
          out += '"';
          break;
        case '/':
          out += '/';
          break;
        case '\\':
          out += '\\';
          break;
        case 'N':
          out += '\u0085';
          break;
        case '_':
          out += '\u00a0';
          break;
        case 'L':
          out += '\u2028';
          break;
        case 'P':
          out += '\u2029';
          break;
        case 'x': {
          const hex = content.slice(i + 1, i + 3);
          if (/^[0-9a-fA-F]{2}$/.test(hex)) {
            out += String.fromCharCode(parseInt(hex, 16));
            i += 2;
          } else out += '\\x';
          break;
        }
        case 'u': {
          const hex = content.slice(i + 1, i + 5);
          if (/^[0-9a-fA-F]{4}$/.test(hex)) {
            out += String.fromCharCode(parseInt(hex, 16));
            i += 4;
          } else out += '\\u';
          break;
        }
        case 'U': {
          const hex = content.slice(i + 1, i + 9);
          const cp = parseInt(hex, 16);
          if (/^[0-9a-fA-F]{8}$/.test(hex) && cp <= 0x10ffff) {
            out += String.fromCodePoint(cp);
            i += 8;
          } else out += '\\U';
          break;
        }
        case '\n':
          while (content[i + 1] === ' ' || content[i + 1] === '\t') i += 1;
          break;
        default:
          out += `\\${next}`;
      }
    }
    return out;
  };

  const parseScalar = (rawValue) => {
    let value = String(rawValue ?? '').trim();
    if (value.length >= 2 && value.startsWith('"') && value.endsWith('"')) {
      value = decodeDoubleQuoted(value.slice(1, -1));
    } else if (value.length >= 2 && value.startsWith("'") && value.endsWith("'")) {
      value = value.slice(1, -1).replace(/''/g, "'");
    }
    return value;
  };

  const combineQuotedParts = (parts, quote) => {
    let combined = parts[0] || '';
    for (let i = 1; i < parts.length; i += 1) {
      const part = parts[i];
      if (quote === '"' && /(^|[^\\])(\\\\)*\\$/.test(combined)) {
        if (part === '') combined = `${combined.slice(0, -1)}\n`;
        else combined = `${combined.slice(0, -1)}${part}`;
      } else if (part === '') {
        combined += '\n';
      } else if (combined.endsWith('\n')) {
        combined += part;
      } else {
        combined += ` ${part}`;
      }
    }
    return combined;
  };

  const normalizeMappingKey = (raw) => {
    const trimmed = String(raw ?? '').trim();
    if (trimmed.length >= 2 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
      return decodeDoubleQuoted(trimmed.slice(1, -1));
    }
    if (trimmed.length >= 2 && trimmed.startsWith("'") && trimmed.endsWith("'")) {
      return trimmed.slice(1, -1).replace(/''/g, "'");
    }
    return trimmed;
  };

  const closedQuotedValue = (combined, quote, keyName) => {
    const idx = findClosingQuote(combined, quote);
    if (idx < 0) return null;
    const rest = combined.slice(idx + 1).trim();
    if (rest && !rest.startsWith('#')) {
      throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 引号后存在多余内容`);
    }
    return parseScalar(combined.slice(0, idx + 1));
  };

  const renderBlockScalar = (kind, rawLines, chomp, explicitIndent, parentIndent = 0) => {
    const nonEmpty = rawLines.filter((line) => line.trim() !== '');
    const firstIndent = nonEmpty.length ? leadingWhitespace(nonEmpty[0]) : 0;
    const indent = explicitIndent > 0 ? parentIndent + explicitIndent : firstIndent;
    for (const line of nonEmpty) {
      if (leadingWhitespace(line) < indent) {
        throw new SkillValidationError('BAD_FRONTMATTER', '块标量缩进不一致');
      }
    }
    const contentLines = rawLines.map((line) => (line.length > indent ? line.slice(indent) : ''));
    let trailing = 0;
    while (contentLines.length && contentLines[contentLines.length - 1] === '') {
      contentLines.pop();
      trailing += 1;
    }
    let text;
    if (kind === 'folded') {
      let out = '';
      let prev = null;
      let i = 0;
      while (i < contentLines.length) {
        const line = contentLines[i];
        if (line === '') {
          let blankCount = 0;
          while (i < contentLines.length && contentLines[i] === '') {
            blankCount += 1;
            i += 1;
          }
          if (i >= contentLines.length) {
            out += '\n'.repeat(blankCount);
            break;
          }
          const next = contentLines[i];
          const prevMore = prev !== null && /^[ \t]/.test(prev);
          const nextMore = /^[ \t]/.test(next);
          if (prev !== null && (prevMore || nextMore)) out += '\n'.repeat(blankCount + 1);
          else out += '\n'.repeat(blankCount);
          out += next;
          prev = next;
          i += 1;
          continue;
        }
        if (prev === null) {
          out += line;
        } else if (/^[ \t]/.test(line) || /^[ \t]/.test(prev)) {
          out += `\n${line}`;
        } else {
          out += ` ${line}`;
        }
        prev = line;
        i += 1;
      }
      text = out;
    } else {
      text = contentLines.join('\n');
    }
    if (chomp === '-') return text;
    if (chomp === '+') return text ? `${text}\n${'\n'.repeat(trailing)}` : '\n'.repeat(trailing + 1);
    return text ? `${text}\n` : '';
  };

  const peekSignificant = () => {
    let i = pos;
    while (i < lines.length && (isBlankLine(lines[i]) || isCommentLine(lines[i]))) i += 1;
    if (i >= lines.length) return null;
    return { index: i, line: lines[i] };
  };

  const parseFlowSequence = (text) => {
    const inner = text.slice(1, -1);
    const items = [];
    let cur = '';
    let quote = '';
    let depth = 0;
    let escaped = false;
    for (let i = 0; i < inner.length; i += 1) {
      const ch = inner[i];
      if (quote) {
        cur += ch;
        if (quote === '"' && ch === '\\' && !escaped) {
          escaped = true;
          continue;
        }
        if (escaped) {
          escaped = false;
          continue;
        }
        if (ch === quote) {
          if (quote === "'" && inner[i + 1] === "'") {
            cur += inner[i + 1];
            i += 1;
            continue;
          }
          quote = '';
        }
        continue;
      }
      if (ch === '"' || ch === "'") {
        quote = ch;
        cur += ch;
        continue;
      }
      if (ch === '[' || ch === '{') depth += 1;
      else if (ch === ']' || ch === '}') depth -= 1;
      if (ch === ',' && depth === 0) {
        items.push(cur);
        cur = '';
        continue;
      }
      cur += ch;
    }
    if (cur.trim() !== '') items.push(cur);
    return items.map((item) => {
      const t = item.trim();
      if (t.startsWith('[') && t.endsWith(']')) return parseFlowSequence(t);
      if (t.startsWith('{') && t.endsWith('}')) return parseFlowMapping(t);
      return parseScalar(splitInlineComment(t).trim());
    });
  };

  const parseFlowMapping = (text) => {
    const inner = text.slice(1, -1);
    const obj = {};
    let cur = '';
    let quote = '';
    let depth = 0;
    let escaped = false;
    const parts = [];
    for (let i = 0; i < inner.length; i += 1) {
      const ch = inner[i];
      if (quote) {
        cur += ch;
        if (quote === '"' && ch === '\\' && !escaped) {
          escaped = true;
          continue;
        }
        if (escaped) {
          escaped = false;
          continue;
        }
        if (ch === quote) {
          if (quote === "'" && inner[i + 1] === "'") {
            cur += inner[i + 1];
            i += 1;
            continue;
          }
          quote = '';
        }
        continue;
      }
      if (ch === '"' || ch === "'") {
        quote = ch;
        cur += ch;
        continue;
      }
      if (ch === '[' || ch === '{') depth += 1;
      else if (ch === ']' || ch === '}') depth -= 1;
      if (ch === ',' && depth === 0) {
        parts.push(cur);
        cur = '';
        continue;
      }
      cur += ch;
    }
    if (cur.trim() !== '') parts.push(cur);
    for (const part of parts) {
      const t = part.trim();
      if (!t) continue;
      let colon = -1;
      let q = '';
      let esc = false;
      for (let i = 0; i < t.length; i += 1) {
        const ch = t[i];
        if (q) {
          if (q === '"' && ch === '\\' && !esc) {
            esc = true;
            continue;
          }
          if (esc) {
            esc = false;
            continue;
          }
          if (ch === q) {
            q = '';
            if (i + 1 < t.length && t[i + 1] === ':') {
              colon = i + 1;
              break;
            }
          }
          continue;
        }
        if (ch === '"' || ch === "'") {
          q = ch;
          continue;
        }
        if (ch === ':' && (i + 1 === t.length || /\s/.test(t[i + 1]))) {
          colon = i;
          break;
        }
      }
      if (colon < 0) continue;
      const key = normalizeMappingKey(t.slice(0, colon));
      const rawVal = splitInlineComment(t.slice(colon + 1)).trim();
      let value = rawVal;
      if (rawVal.startsWith('[') && rawVal.endsWith(']')) value = parseFlowSequence(rawVal);
      else if (rawVal.startsWith('{') && rawVal.endsWith('}')) value = parseFlowMapping(rawVal);
      else value = parseScalar(rawVal);
      setOwn(obj, key, value);
    }
    return obj;
  };

  const looksLikeMappingLine = (content, indent, isRoot) => parseMappingLine(content, indent, isRoot) !== null;

  function parseMappingLine(content, indent, isRoot) {
    if (isRoot && indent === 0) {
      const top = content.match(/^([A-Za-z0-9_-]+):(?:[ \t]*(.*))?$/);
      if (!top) return null;
      return { key: top[1], rawValue: top[2] || '' };
    }
    if (content[0] === '"' || content[0] === "'") {
      const quote = content[0];
      const close = findClosingQuote(content, quote);
      if (close < 0) return null;
      let i = close + 1;
      while (content[i] === ' ' || content[i] === '\t') i += 1;
      if (content[i] !== ':') return null;
      return { key: normalizeMappingKey(content.slice(0, close + 1)), rawValue: content.slice(i + 1) };
    }
    for (let i = 0; i < content.length; i += 1) {
      if (content[i] !== ':') continue;
      const next = content[i + 1];
      if (next === undefined || next === ' ' || next === '\t') {
        const key = content.slice(0, i).trimEnd();
        if (!key) return null;
        return { key, rawValue: content.slice(i + 1) };
      }
    }
    return null;
  }

  const registerKey = (seen, key, pathLabel, isRoot) => {
    if (seen.has(key)) {
      const label = isRoot || !pathLabel ? key : `${pathLabel}.${key}`;
      throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段重复: ${label}`);
    }
    seen.add(key);
  };

  function parseQuotedValue(initialText, baseIndent, keyName) {
    const quote = initialText[0];
    const parts = [initialText];
    let idx = scanQuoteLine(initialText, quote, 1);
    if (idx >= 0) {
      const rest = initialText.slice(idx + 1).trim();
      if (rest && !rest.startsWith('#')) {
        throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 引号后存在多余内容`);
      }
      return { value: parseScalar(initialText.slice(0, idx + 1)), closedSameLine: true };
    }
    while (pos < lines.length) {
      const line = lines[pos];
      if (isBlankLine(line)) {
        parts.push('');
        pos += 1;
        continue;
      }
      if (leadingWhitespace(line) <= baseIndent) {
        throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 引号未闭合: ${keyName}`);
      }
      const t = line.trim();
      parts.push(t);
      pos += 1;
      idx = scanQuoteLine(t, quote, 0);
      if (idx >= 0) {
        const rest = t.slice(idx + 1).trim();
        if (rest && !rest.startsWith('#')) {
          throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 引号后存在多余内容`);
        }
        const combined = combineQuotedParts(parts, quote);
        const value = closedQuotedValue(combined, quote, keyName);
        if (value === null) throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 引号未闭合: ${keyName}`);
        return { value, closedSameLine: false };
      }
    }
    throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 引号未闭合: ${keyName}`);
  }

  function parseEmptyNested(indent, keyName, emptyDefault) {
    const peek = peekSignificant();
    if (peek) {
      const ind = leadingWhitespace(peek.line);
      const content = peek.line.trim();
      if (isListItemContent(content) && ind >= indent) return parseSequence(ind);
      if (ind > indent) {
        if (isListItemContent(content)) return parseSequence(ind);
        const header = splitInlineComment(content).trim();
        const blockMatch = header.match(/^([|>])([+-]?)([1-9]?)$/) || header.match(/^([|>])([1-9])([+-]?)$/);
        if (blockMatch) {
          const kind = blockMatch[1] === '>' ? 'folded' : 'literal';
          const rest = header.slice(1);
          const chomp = (rest.match(/[+-]/) || [''])[0];
          const explicitIndent = Number((rest.match(/[1-9]/) || ['0'])[0]);
          pos = peek.index + 1;
          const rawLines = [];
          while (pos < lines.length) {
            const line = lines[pos];
            if (isBlankLine(line) || leadingWhitespace(line) > indent) {
              rawLines.push(line);
              pos += 1;
              continue;
            }
            break;
          }
          return renderBlockScalar(kind, rawLines, chomp, explicitIndent, indent);
        }
        if (content[0] === '?' || content[0] === ':' || looksLikeMappingLine(content, ind, false)) {
          return parseBlock(ind, keyName);
        }
        if (content[0] === '"' || content[0] === "'") {
          pos = peek.index + 1;
          return parseQuotedValue(content, indent, keyName).value;
        }
        pos = peek.index + 1;
        let value = parseScalar(splitInlineComment(content).trim());
        while (true) {
          const next = peekSignificant();
          if (!next) break;
          const nind = leadingWhitespace(next.line);
          if (nind <= indent) break;
          let blanks = 0;
          for (let j = pos; j < next.index; j += 1) {
            if (isBlankLine(lines[j])) blanks += 1;
          }
          const c = splitInlineComment(next.line.trim()).trim();
          if (c.startsWith('?') || c.startsWith(':') || looksLikeMappingLine(c, nind, false)) {
            throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 混用标量与映射`);
          }
          if (value) value = blanks > 0 ? `${value}${'\n'.repeat(blanks)}${c}` : `${value} ${c}`;
          else value = c;
          pos = next.index + 1;
        }
        return value;
      }
    }
    return emptyDefault;
  }

  function parseValueForKey(rawText, keyIndent, keyName, { topLevel = false } = {}) {
    const v = splitInlineComment(rawText).trim();
    if (v === '') return parseEmptyNested(keyIndent, keyName, topLevel ? '' : null);

    const blockMatch = v.match(/^([|>])([+-]?)([1-9]?)$/) || v.match(/^([|>])([1-9])([+-]?)$/);
    if (blockMatch) {
      const kind = blockMatch[1] === '>' ? 'folded' : 'literal';
      const rest = v.slice(1);
      const chomp = (rest.match(/[+-]/) || [''])[0];
      const explicitIndent = Number((rest.match(/[1-9]/) || ['0'])[0]);
      const rawLines = [];
      while (pos < lines.length) {
        const line = lines[pos];
        if (isBlankLine(line) || leadingWhitespace(line) > keyIndent) {
          rawLines.push(line);
          pos += 1;
          continue;
        }
        break;
      }
      return renderBlockScalar(kind, rawLines, chomp, explicitIndent, keyIndent);
    }

    if (v[0] === '"' || v[0] === "'") {
      const quote = v[0];
      const closeIdx = scanQuoteLine(v, quote, 1);
      if (closeIdx >= 0) {
        const rest = v.slice(closeIdx + 1).trim();
        if (rest && !rest.startsWith('#')) {
          throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 引号后存在多余内容`);
        }
        const peek = peekSignificant();
        if (peek && leadingWhitespace(peek.line) > keyIndent) {
          throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 引号闭合后不允许续行`);
        }
        return parseScalar(v.slice(0, closeIdx + 1));
      }
      return parseQuotedValue(v, keyIndent, keyName).value;
    }

    if (v.startsWith('[') && v.endsWith(']')) return parseFlowSequence(v);
    if (v.startsWith('{') && v.endsWith('}')) return parseFlowMapping(v);

    let value = parseScalar(v);
    while (true) {
      const peek = peekSignificant();
      if (!peek) break;
      const ind = leadingWhitespace(peek.line);
      if (ind <= keyIndent) break;
      let blanks = 0;
      for (let j = pos; j < peek.index; j += 1) {
        if (isBlankLine(lines[j])) blanks += 1;
      }
      const content = splitInlineComment(peek.line.trim()).trim();
      if (content.startsWith('?')) {
        if (/:(\s|$)/.test(content)) {
          throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 续行非法: ${content}`);
        }
        if (value) value = blanks > 0 ? `${value}${'\n'.repeat(blanks)}${content}` : `${value} ${content}`;
        else value = content;
        pos = peek.index + 1;
        continue;
      }
      if (content.startsWith(':') || looksLikeMappingLine(content, ind, false)) {
        throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${keyName} 混用标量与映射`);
      }
      if (value) value = blanks > 0 ? `${value}${'\n'.repeat(blanks)}${content}` : `${value} ${content}`;
      else value = content;
      pos = peek.index + 1;
    }
    return value;
  }

  function parseSequenceItem(afterRaw, dashIndent, contentCol) {
    const stripped = splitInlineComment(afterRaw).trim();
    if (stripped === '') {
      const peek = peekSignificant();
      if (peek) {
        const ind = leadingWhitespace(peek.line);
        const c = peek.line.trim();
        if (ind > dashIndent) {
          if (isListItemContent(c)) return parseSequence(ind);
          return parseBlock(ind, '');
        }
      }
      return '';
    }
    const blockMatch = stripped.match(/^([|>])([+-]?)([1-9]?)$/) || stripped.match(/^([|>])([1-9])([+-]?)$/);
    if (blockMatch) {
      const kind = blockMatch[1] === '>' ? 'folded' : 'literal';
      const rest = stripped.slice(1);
      const chomp = (rest.match(/[+-]/) || [''])[0];
      const explicitIndent = Number((rest.match(/[1-9]/) || ['0'])[0]);
      const rawLines = [];
      while (pos < lines.length) {
        const line = lines[pos];
        if (isBlankLine(line) || leadingWhitespace(line) > dashIndent) {
          rawLines.push(line);
          pos += 1;
          continue;
        }
        break;
      }
      return renderBlockScalar(kind, rawLines, chomp, explicitIndent, dashIndent);
    }
    if (stripped.startsWith('?') || stripped.startsWith(':')) {
      const obj = {};
      const seen = new Set();
      parseMappingEntry(afterRaw.trim(), contentCol, obj, seen, '', false);
      parseMappingEntries(contentCol, obj, seen, '', false);
      return obj;
    }
    const entry = parseMappingLine(afterRaw.trim(), contentCol, false);
    if (entry) {
      const obj = {};
      const seen = new Set();
      registerKey(seen, entry.key, '', false);
      const value = parseValueForKey(entry.rawValue, contentCol, entry.key);
      setOwn(obj, entry.key, value);
      parseMappingEntries(contentCol, obj, seen, '', false);
      return obj;
    }
    if (stripped[0] === '"' || stripped[0] === "'") {
      const quote = stripped[0];
      const closeIdx = scanQuoteLine(stripped, quote, 1);
      if (closeIdx >= 0) {
        const rest = stripped.slice(closeIdx + 1).trim();
        if (rest && !rest.startsWith('#')) {
          throw new SkillValidationError('BAD_FRONTMATTER', 'frontmatter 列表项引号后存在多余内容');
        }
        return parseScalar(stripped.slice(0, closeIdx + 1));
      }
      return parseQuotedValue(stripped, dashIndent, 'list-item').value;
    }
    let value = parseScalar(stripped);
    while (true) {
      const peek = peekSignificant();
      if (!peek) break;
      const ind = leadingWhitespace(peek.line);
      if (ind <= dashIndent) break;
      let blanks = 0;
      for (let j = pos; j < peek.index; j += 1) {
        if (isBlankLine(lines[j])) blanks += 1;
      }
      const c = splitInlineComment(peek.line.trim()).trim();
      if (looksLikeMappingLine(c, ind, false)) {
        throw new SkillValidationError('BAD_FRONTMATTER', 'frontmatter 列表项混用标量与映射');
      }
      if (value) value = blanks > 0 ? `${value}${'\n'.repeat(blanks)}${c}` : `${value} ${c}`;
      else value = c;
      pos = peek.index + 1;
    }
    return value;
  }

  function parseSequence(indent) {
    const list = [];
    while (true) {
      const peek = peekSignificant();
      if (!peek) break;
      const line = peek.line;
      const ind = leadingWhitespace(line);
      if (ind < indent) break;
      if (ind > indent) throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 无法解析行: ${line}`);
      const content = line.slice(ind);
      if (!isListItemContent(content)) break;
      pos = peek.index + 1;
      const afterRaw = content === '-' ? '' : content.slice(1).replace(/^[ \t]+/, '');
      const contentCol = ind + (content.length - afterRaw.length);
      list.push(parseSequenceItem(afterRaw, ind, contentCol));
    }
    return list;
  }

  function parseMappingEntry(content, indent, obj, seen, pathLabel, isRoot) {
    if (content === '?' || /^\?[ \t]/.test(content)) {
      const rawKey = content === '?' ? '' : content.slice(1).trim();
      const cleaned = splitInlineComment(rawKey).trim();
      let key;
      if ((cleaned.startsWith('"') && cleaned.endsWith('"')) || (cleaned.startsWith("'") && cleaned.endsWith("'"))) {
        key = normalizeMappingKey(cleaned);
      } else {
        if (/:(\s|$)/.test(cleaned)) {
          throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 显式键非法: ${content}`);
        }
        key = cleaned;
      }
      registerKey(seen, key, pathLabel, isRoot);
      let value = null;
      const next = peekSignificant();
      if (next) {
        const nind = leadingWhitespace(next.line);
        const ncontent = next.line.trim();
        if (nind === indent && (ncontent === ':' || /^:[ \t]/.test(ncontent))) {
          pos = next.index + 1;
          const rest = ncontent === ':' ? '' : ncontent.slice(1);
          if (splitInlineComment(rest).trim() === '') value = parseEmptyNested(indent, key, null);
          else value = parseValueForKey(rest, indent, key);
        } else if (nind > indent) {
          value = isListItemContent(ncontent) ? parseSequence(nind) : parseBlock(nind, key);
        }
      }
      setOwn(obj, key, value);
      return;
    }
    if (content === ':' || /^:[ \t]/.test(content)) {
      throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 无法解析行: ${content}`);
    }
    const entry = parseMappingLine(content, indent, isRoot);
    if (!entry) {
      throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 无法解析行: ${content}`);
    }
    registerKey(seen, entry.key, pathLabel, isRoot);
    const value = parseValueForKey(entry.rawValue, indent, entry.key, { topLevel: isRoot });
    setOwn(obj, entry.key, value);
  }

  function parseMappingEntries(indent, obj, seen, pathLabel, isRoot) {
    while (true) {
      const peek = peekSignificant();
      if (!peek) break;
      const line = peek.line;
      const ind = leadingWhitespace(line);
      if (ind < indent) break;
      if (ind > indent) throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 无法解析行: ${line}`);
      const content = line.slice(ind);
      if (isListItemContent(content)) {
        if (isRoot) throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 无法解析行: ${line}`);
        break;
      }
      pos = peek.index + 1;
      parseMappingEntry(content, indent, obj, seen, pathLabel, isRoot);
    }
  }

  function parseBlock(indent, pathLabel) {
    const obj = {};
    const seen = new Set();
    parseMappingEntries(indent, obj, seen, pathLabel, false);
    return obj;
  }

  const rootSeen = new Set();
  parseMappingEntries(0, data, rootSeen, '', true);
  if (pos < lines.length) {
    const leftover = lines.slice(pos).find((line) => !isBlankLine(line) && !isCommentLine(line));
    if (leftover) throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 无法解析行: ${leftover}`);
  }
  return { data, body };
}

export function formatFrontmatterValue(value) {
  const raw = String(value ?? '');
  if (/[\r\n\t]/.test(raw)) return JSON.stringify(raw);
  const s = raw.trim();
  if (!s) return JSON.stringify(raw);
  const nonStringScalar =
    /^(?:~|null|true|false|yes|no|on|off|[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?|0x[0-9a-fA-F]+|0o[0-7]+|\.inf|\.nan)$/i.test(
      s,
    );
  if (nonStringScalar || /[:#]/.test(s) || /^\s|\s$/.test(raw) || /^[-[\]{}&*!|>'"%@`]/.test(s)) {
    return JSON.stringify(raw);
  }
  return raw;
}

export function assertFrontmatterFieldTypes(frontmatter) {
  for (const key of ['name', 'description', 'license', 'version']) {
    if (frontmatter[key] !== undefined && typeof frontmatter[key] !== 'string') {
      throw new SkillValidationError('BAD_FRONTMATTER', `frontmatter 字段 ${key} 必须是字符串`);
    }
  }
}

export function parseRulePassed(value) {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value === 1;
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase();
    if (normalized === 'true' || normalized === '1') return true;
    if (normalized === 'false' || normalized === '0') return false;
  }
  // 非预期类型按未通过处理，避免误报「全部通过」
  return false;
}

export function validateSkillFiles(files) {
  if (!(files instanceof Map)) files = new Map(Object.entries(files));
  if (!files.size) throw new SkillValidationError('EMPTY', '技能包为空');
  let rootPrefix = '';
  if (!files.has('SKILL.md')) {
    const roots = new Set();
    for (const name of files.keys()) {
      const slash = name.indexOf('/');
      if (slash < 0) throw new SkillValidationError('NO_SKILL_MD', `根目录缺少 SKILL.md（发现游离文件 ${name}）`);
      roots.add(name.slice(0, slash));
    }
    if (roots.size !== 1) throw new SkillValidationError('NO_SKILL_MD', '根目录缺少 SKILL.md，且不是单一顶层目录结构');
    rootPrefix = `${[...roots][0]}/`;
    if (!files.has(`${rootPrefix}SKILL.md`))
      throw new SkillValidationError('NO_SKILL_MD', `顶层目录 ${rootPrefix} 缺少 SKILL.md`);
  }
  const skillMdBuf = files.get(`${rootPrefix}SKILL.md`);
  if (skillMdBuf.length > MAX_SKILL_MD) throw new SkillValidationError('LIMIT', 'SKILL.md 超过 1MB 限制');
  let skillMd;
  try {
    skillMd = new TextDecoder('utf-8', { fatal: true }).decode(skillMdBuf);
  } catch {
    throw new SkillValidationError('BAD_ENCODING', 'SKILL.md 不是有效的 UTF-8');
  }
  if (skillMd.includes('�')) throw new SkillValidationError('BAD_ENCODING', 'SKILL.md 包含替换字符');
  const { data: frontmatter, body } = parseFrontmatter(skillMd);
  assertFrontmatterFieldTypes(frontmatter);
  if (typeof frontmatter.name !== 'string' || !frontmatter.name.trim()) {
    throw new SkillValidationError('MISSING_NAME', 'frontmatter 缺少必填字段 name');
  }
  if (typeof frontmatter.description !== 'string' || !frontmatter.description.trim()) {
    throw new SkillValidationError('MISSING_DESCRIPTION', 'frontmatter 缺少必填字段 description');
  }
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$/.test(frontmatter.name)) {
    throw new SkillValidationError('BAD_NAME', 'name 只允许 2-64 位字母/数字/._-，且不能包含路径分隔符');
  }
  if (frontmatter.name === '.' || frontmatter.name === '..') throw new SkillValidationError('BAD_NAME', 'name 非法');
  if (body.trim().length < 20) throw new SkillValidationError('BAD_CONTENT', 'SKILL.md 正文过短（至少 20 个字符）');

  for (const [name, buf] of files.entries()) {
    const ext = path.extname(name).toLowerCase();
    if (TEXT_EXT.has(ext)) {
      if (buf.includes(0)) throw new SkillValidationError('BAD_ENCODING', `文本文件包含 NUL 字节: ${name}`);
      try {
        new TextDecoder('utf-8', { fatal: true }).decode(buf);
      } catch {
        throw new SkillValidationError('BAD_ENCODING', `文件不是有效的 UTF-8: ${name}`);
      }
    }
  }
  return {
    rootPrefix,
    frontmatter,
    skill: {
      name: frontmatter.name,
      description: frontmatter.description,
      version: frontmatter.version || '',
      license: frontmatter.license || '',
    },
    files: [...files.keys()].sort(),
  };
}

export function readZipSkill(buffer, validate = validateSkillFiles) {
  const files = readZip(buffer);
  return { files, meta: validate(files) };
}

export function readDirectorySkill(dir, validate = validateSkillFiles) {
  const root = path.resolve(dir);
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    throw new SkillValidationError('NOT_FOUND', `目录不存在: ${dir}`);
  }
  const files = new Map();
  const realRoot = fs.realpathSync(root);
  const walk = (current, prefix) => {
    for (const entry of fs.readdirSync(current, { withFileTypes: true })) {
      if (entry.name === '.git' || entry.name === 'node_modules') continue;
      const full = path.join(current, entry.name);
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      const real = fs.realpathSync(full);
      if (!real.startsWith(realRoot + path.sep) && real !== realRoot) {
        throw new SkillValidationError('BAD_PATH', `符号链接越界: ${rel}`);
      }
      const stat = fs.lstatSync(full);
      if (stat.isSymbolicLink()) throw new SkillValidationError('BAD_PATH', `禁止符号链接: ${rel}`);
      if (stat.isDirectory()) walk(full, rel);
      else if (stat.isFile()) files.set(rel, fs.readFileSync(full));
    }
  };
  walk(root, '');
  return { files, meta: validate(files) };
}

export function writeSkillFilesAtomic(files, meta, targetDir, { force = false } = {}) {
  const target = path.resolve(targetDir);
  const parent = path.dirname(target);
  fs.mkdirSync(parent, { recursive: true });
  if (fs.existsSync(target) && !force) {
    throw new SkillValidationError('EXISTS', `目标目录已存在: ${target}（使用 --force 覆盖）`);
  }
  const tmp = path.join(
    parent,
    `.skillhub-tmp-${process.pid}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
  );
  try {
    fs.mkdirSync(tmp, { recursive: true });
    const prefix = meta.rootPrefix || '';
    for (const [name, buf] of files.entries()) {
      const rel = prefix && name.startsWith(prefix) ? name.slice(prefix.length) : name;
      if (!rel) continue;
      const dest = path.resolve(tmp, rel);
      if (!dest.startsWith(tmp + path.sep)) throw new SkillValidationError('BAD_PATH', `路径越界: ${name}`);
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.writeFileSync(dest, buf, { mode: 0o644 });
    }
    let backup = '';
    if (fs.existsSync(target)) {
      backup = `${target}.bak-${Date.now().toString(36)}`;
      fs.renameSync(target, backup);
    }
    try {
      fs.renameSync(tmp, target);
    } catch (err) {
      if (backup && !fs.existsSync(target)) fs.renameSync(backup, target);
      throw err;
    }
    if (backup) fs.rmSync(backup, { recursive: true, force: true });
    return target;
  } catch (err) {
    fs.rmSync(tmp, { recursive: true, force: true });
    throw err;
  }
}

export { ZipError };
