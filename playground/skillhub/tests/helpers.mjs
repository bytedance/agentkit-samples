/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import zlib from 'node:zlib';
import { crc32 } from '../lib/zip.mjs';

export function makeZip(entries, { method = 8 } = {}) {
  const localParts = [];
  const centralParts = [];
  let offset = 0;
  for (const raw of entries) {
    const name = typeof raw === 'string' ? raw : raw.name;
    const data =
      typeof raw === 'string' ? Buffer.from(raw.endsWith('/') ? '' : `content of ${raw}`) : Buffer.from(raw.data || '');
    const nameBuf = Buffer.from(name, 'utf8');
    const comp = method === 8 ? zlib.deflateRawSync(data) : data;
    const crc = crc32(data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0x800, 6);
    local.writeUInt16LE(method, 8);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(comp.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    local.writeUInt16LE(0, 28);
    localParts.push(local, nameBuf, comp);

    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE((3 << 8) | 20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0x800, 8);
    central.writeUInt16LE(method, 10);
    central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(comp.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(nameBuf.length, 28);
    central.writeUInt32LE((typeof raw === 'object' && raw.externalAttrs ? raw.externalAttrs : 0) >>> 0, 38);
    central.writeUInt32LE(offset, 42);
    centralParts.push(central, nameBuf);
    offset += local.length + nameBuf.length + comp.length;
  }
  const centralBuf = Buffer.concat(centralParts);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(centralBuf.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...localParts, centralBuf, end]);
}

export const VALID_SKILL_MD = `---\nname: demo-skill\ndescription: A demo skill for validating zip installs and CLI flows\nversion: v1\n---\n\n# Demo Skill\n\nUse this skill to validate AgentKit SkillHub CLI installs. It has enough body text to pass minimum length checks.\n`;

export function validEntries(prefix = '') {
  return [
    { name: `${prefix}SKILL.md`, data: VALID_SKILL_MD },
    { name: `${prefix}scripts/run.md`, data: '# run\n\nA helper file.\n' },
  ];
}
