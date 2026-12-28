/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import zlib from 'node:zlib';

const EOCD_SIG = 0x06054b50;
const CENTRAL_SIG = 0x02014b50;
const LOCAL_SIG = 0x04034b50;

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

export function crc32(buf) {
  let crc = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) crc = CRC_TABLE[(crc ^ buf[i]) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

export class ZipError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'ZipError';
    this.code = code;
  }
}

const MAX_ENTRIES = 2000;
const MAX_TOTAL_BYTES = 50 * 1024 * 1024;
const MAX_ENTRY_BYTES = 20 * 1024 * 1024;

export function sanitizeEntryPath(rawName) {
  if (typeof rawName !== 'string' || !rawName) throw new ZipError('BAD_PATH', 'ZIP 中包含空文件名');
  if (rawName.includes('\0')) throw new ZipError('BAD_PATH', '文件名包含非法 NUL 字符');
  if (rawName.includes('\\')) throw new ZipError('BAD_PATH', `文件名包含反斜杠: ${rawName}`);
  if (rawName.startsWith('/') || /^[a-zA-Z]:/.test(rawName)) {
    throw new ZipError('BAD_PATH', `禁止绝对路径: ${rawName}`);
  }
  const normalized = rawName.replace(/\/+$/, '');
  const segments = normalized.split('/');
  for (const seg of segments) {
    if (!seg || seg === '.' || seg === '..') {
      throw new ZipError('BAD_PATH', `路径穿越或非法段: ${rawName}`);
    }
  }
  return normalized;
}

export function readZip(buffer) {
  if (!Buffer.isBuffer(buffer)) buffer = Buffer.from(buffer);
  if (buffer.length < 22) throw new ZipError('BAD_ZIP', '不是有效的 ZIP 文件');
  let eocd = -1;
  const minPos = Math.max(0, buffer.length - 65557);
  for (let i = buffer.length - 22; i >= minPos; i -= 1) {
    if (buffer.readUInt32LE(i) !== EOCD_SIG) continue;
    // EOCD 的注释长度必须与文件剩余字节数一致，避免命中注释内的伪 EOCD 签名。
    if (i + 22 + buffer.readUInt16LE(i + 20) !== buffer.length) continue;
    eocd = i;
    break;
  }
  if (eocd < 0) throw new ZipError('BAD_ZIP', '找不到 ZIP 结束目录（可能不是 ZIP 或被截断）');
  const diskNumber = buffer.readUInt16LE(eocd + 4);
  const cdDisk = buffer.readUInt16LE(eocd + 6);
  if (diskNumber !== 0 || cdDisk !== 0) throw new ZipError('UNSUPPORTED', '不支持分卷 ZIP');
  const entryCount = buffer.readUInt16LE(eocd + 10);
  const cdSize = buffer.readUInt32LE(eocd + 12);
  const cdOffset = buffer.readUInt32LE(eocd + 16);
  if (entryCount === 0xffff || cdOffset === 0xffffffff || cdSize === 0xffffffff) {
    throw new ZipError('UNSUPPORTED', '不支持 ZIP64 档案');
  }
  if (entryCount > MAX_ENTRIES) throw new ZipError('LIMIT', `ZIP 条目数超过上限 ${MAX_ENTRIES}`);
  if (cdOffset + cdSize > buffer.length) throw new ZipError('BAD_ZIP', 'ZIP 中央目录越界或被截断');

  const files = new Map();
  let totalBytes = 0;
  let pos = cdOffset;
  for (let idx = 0; idx < entryCount; idx += 1) {
    if (pos + 46 > buffer.length || buffer.readUInt32LE(pos) !== CENTRAL_SIG) {
      throw new ZipError('BAD_ZIP', 'ZIP 中央目录条目损坏');
    }
    const madeBy = buffer.readUInt16LE(pos + 4);
    const flags = buffer.readUInt16LE(pos + 8);
    const method = buffer.readUInt16LE(pos + 10);
    const expectedCrc = buffer.readUInt32LE(pos + 16);
    const compSize = buffer.readUInt32LE(pos + 20);
    const uncompSize = buffer.readUInt32LE(pos + 24);
    const nameLen = buffer.readUInt16LE(pos + 28);
    const extraLen = buffer.readUInt16LE(pos + 30);
    const commentLen = buffer.readUInt16LE(pos + 32);
    const extAttr = buffer.readUInt32LE(pos + 38);
    const localOffset = buffer.readUInt32LE(pos + 42);
    const nameBuf = buffer.subarray(pos + 46, pos + 46 + nameLen);
    let rawName;
    try {
      rawName = new TextDecoder('utf-8', { fatal: true }).decode(nameBuf);
    } catch {
      throw new ZipError('BAD_ENCODING', 'ZIP 文件名不是有效的 UTF-8');
    }
    if (flags & 0x1) throw new ZipError('ENCRYPTED', `不支持加密 ZIP 条目: ${rawName}`);
    if (compSize === 0xffffffff || uncompSize === 0xffffffff) throw new ZipError('UNSUPPORTED', '不支持 ZIP64 条目');
    if (uncompSize > MAX_ENTRY_BYTES) throw new ZipError('LIMIT', `条目过大: ${rawName}`);

    const isDir = rawName.endsWith('/');
    const mode = (extAttr >>> 16) & 0o170000;
    if (madeBy >> 8 === 3 && mode === 0o120000) throw new ZipError('BAD_PATH', `禁止符号链接: ${rawName}`);
    if (isDir) {
      sanitizeEntryPath(rawName);
    } else {
      const clean = sanitizeEntryPath(rawName);
      if (files.has(clean)) throw new ZipError('DUPLICATE', `重复条目: ${clean}`);
      if (localOffset + 30 > buffer.length || buffer.readUInt32LE(localOffset) !== LOCAL_SIG) {
        throw new ZipError('BAD_ZIP', `本地文件头损坏: ${clean}`);
      }
      const lNameLen = buffer.readUInt16LE(localOffset + 26);
      const lExtraLen = buffer.readUInt16LE(localOffset + 28);
      const dataStart = localOffset + 30 + lNameLen + lExtraLen;
      if (dataStart + compSize > buffer.length) throw new ZipError('BAD_ZIP', `条目数据越界: ${clean}`);
      const compressed = buffer.subarray(dataStart, dataStart + compSize);
      let data;
      if (method === 0) {
        data = Buffer.from(compressed);
      } else if (method === 8) {
        try {
          data = zlib.inflateRawSync(compressed, { maxOutputLength: MAX_ENTRY_BYTES });
        } catch {
          throw new ZipError('BAD_ZIP', `解压失败: ${clean}`);
        }
      } else {
        throw new ZipError('UNSUPPORTED', `不支持的压缩方式 ${method}: ${clean}`);
      }
      if (data.length !== uncompSize) throw new ZipError('BAD_ZIP', `解压后大小不匹配: ${clean}`);
      if (crc32(data) !== expectedCrc) throw new ZipError('BAD_ZIP', `CRC 校验失败: ${clean}`);
      totalBytes += data.length;
      if (totalBytes > MAX_TOTAL_BYTES) throw new ZipError('LIMIT', 'ZIP 解压后总大小超过限制');
      files.set(clean, data);
    }
    pos += 46 + nameLen + extraLen + commentLen;
  }
  return files;
}

/**
 * Build a standard ZIP archive (UTF-8 names, deflate by default).
 * Accepts a Map or iterable of [name, Buffer|string] entries.
 */
export function writeZip(files, { method = 8 } = {}) {
  const entries = files instanceof Map ? [...files.entries()] : [...files];
  if (entries.length > MAX_ENTRIES) throw new ZipError('LIMIT', `ZIP 条目数超过上限 ${MAX_ENTRIES}`);
  const localParts = [];
  const centralParts = [];
  const seen = new Set();
  let offset = 0;
  let totalBytes = 0;
  const now = new Date();
  const dosTime = ((now.getHours() & 0x1f) << 11) | ((now.getMinutes() & 0x3f) << 5) | ((now.getSeconds() >> 1) & 0x1f);
  const dosDate =
    (((Math.max(1980, now.getFullYear()) - 1980) & 0x7f) << 9) |
    (((now.getMonth() + 1) & 0x0f) << 5) |
    (now.getDate() & 0x1f);
  for (const [rawName, rawData] of entries) {
    const isDir = typeof rawName === 'string' && rawName.endsWith('/');
    const baseName = sanitizeEntryPath(rawName);
    const name = isDir ? `${baseName}/` : baseName;
    if (seen.has(name)) throw new ZipError('DUPLICATE', `重复条目: ${name}`);
    seen.add(name);
    const data = isDir ? Buffer.alloc(0) : Buffer.isBuffer(rawData) ? rawData : Buffer.from(rawData ?? '');
    if (data.length > MAX_ENTRY_BYTES) throw new ZipError('LIMIT', `条目过大: ${name}`);
    totalBytes += data.length;
    if (totalBytes > MAX_TOTAL_BYTES) throw new ZipError('LIMIT', 'ZIP 解压后总大小超过限制');
    const nameBuf = Buffer.from(name, 'utf8');
    const crc = crc32(data);
    let comp = data;
    let usedMethod = 0;
    if (method === 8 && data.length > 0) {
      comp = zlib.deflateRawSync(data);
      usedMethod = 8;
    }
    const local = Buffer.alloc(30);
    local.writeUInt32LE(LOCAL_SIG, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0x800, 6);
    local.writeUInt16LE(usedMethod, 8);
    local.writeUInt16LE(dosTime, 10);
    local.writeUInt16LE(dosDate, 12);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(comp.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    local.writeUInt16LE(0, 28);
    localParts.push(local, nameBuf, comp);

    const central = Buffer.alloc(46);
    central.writeUInt32LE(CENTRAL_SIG, 0);
    central.writeUInt16LE((3 << 8) | 20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0x800, 8);
    central.writeUInt16LE(usedMethod, 10);
    central.writeUInt16LE(dosTime, 12);
    central.writeUInt16LE(dosDate, 14);
    central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(comp.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(nameBuf.length, 28);
    central.writeUInt32LE(isDir ? ((0o040755 << 16) | 0x10) >>> 0 : (0o100644 << 16) >>> 0, 38);
    central.writeUInt32LE(offset, 42);
    centralParts.push(central, nameBuf);
    offset += local.length + nameBuf.length + comp.length;
  }
  const centralBuf = Buffer.concat(centralParts);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(EOCD_SIG, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(centralBuf.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...localParts, centralBuf, end]);
}
