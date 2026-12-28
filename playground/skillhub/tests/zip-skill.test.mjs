/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { readZip, writeZip, sanitizeEntryPath } from '../lib/zip.mjs';
import {
  formatFrontmatterValue,
  parseFrontmatter,
  parseRulePassed,
  readZipSkill,
  validateSkillFiles,
  writeSkillFilesAtomic,
  SkillValidationError,
} from '../lib/skill.mjs';
import { makeZip, validEntries, VALID_SKILL_MD } from './helpers.mjs';

test('readZip parses deflate and store entries', () => {
  for (const method of [8, 0]) {
    const buf = makeZip(validEntries(), { method });
    const files = readZip(buf);
    assert.deepEqual([...files.keys()].sort(), ['SKILL.md', 'scripts/run.md']);
    assert.equal(files.get('SKILL.md').toString('utf8'), VALID_SKILL_MD);
  }
});

test('readZip rejects path traversal and absolute paths', () => {
  assert.throws(() => sanitizeEntryPath('../evil'), /路径穿越|非法/);
  assert.throws(() => sanitizeEntryPath('a/../../evil'), /路径穿越|非法/);
  assert.throws(() => sanitizeEntryPath('/etc/passwd'), /绝对路径/);
  assert.throws(() => sanitizeEntryPath('C:/windows/x'), /绝对路径/);
  assert.throws(() => sanitizeEntryPath('a\\b'), /反斜杠/);
  assert.throws(() => readZip(makeZip([...validEntries(), { name: '../evil.txt', data: 'x' }])), /路径穿越|非法/);
});

test('readZip rejects symlink entries (unix mode)', () => {
  const zip = makeZip([...validEntries(), { name: 'link', data: '/etc/passwd', externalAttrs: 0o120777 << 16 }]);
  assert.throws(() => readZip(zip), /符号链接/);
});

test('validate requires frontmatter name and description', () => {
  const files = new Map([['SKILL.md', Buffer.from(VALID_SKILL_MD)]]);
  const meta = validateSkillFiles(files);
  assert.equal(meta.skill.name, 'demo-skill');
  assert.throws(
    () =>
      validateSkillFiles(new Map([['SKILL.md', Buffer.from('---\nname: x\n---\n\n# body body body body body body')]])),
    /description/,
  );
  assert.throws(
    () => validateSkillFiles(new Map([['SKILL.md', Buffer.from('no frontmatter body body body body')]])),
    /frontmatter/,
  );
});

test('validate rejects invalid UTF-8 and name with path separators', () => {
  const badUtf8 = Buffer.concat([Buffer.from('---\nname: a\ndescription: b\n---\n\n'), Buffer.from([0xff, 0xfe])]);
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', badUtf8]])), /UTF-8/);
  const badName = VALID_SKILL_MD.replace('name: demo-skill', 'name: ../evil');
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(badName)]])), SkillValidationError);
});

test('single top-level directory zip is supported', () => {
  const { meta, files } = readZipSkill(makeZip(validEntries('demo-skill/')), validateSkillFiles);
  assert.equal(meta.rootPrefix, 'demo-skill/');
  assert.equal(meta.skill.name, 'demo-skill');
  assert.equal(files.size, 2);
});

test('atomic install writes files and supports force overwrite', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'skillhub-test-'));
  const { meta, files } = readZipSkill(makeZip(validEntries('demo-skill/')), validateSkillFiles);
  const target = path.join(dir, 'demo-skill');
  writeSkillFilesAtomic(files, meta, target);
  assert.ok(fs.existsSync(path.join(target, 'SKILL.md')));
  assert.ok(fs.existsSync(path.join(target, 'scripts', 'run.md')));
  assert.ok(!fs.existsSync(path.join(target, 'demo-skill')));
  assert.throws(() => writeSkillFilesAtomic(files, meta, target), /已存在/);
  writeSkillFilesAtomic(files, meta, target, { force: true });
  assert.ok(fs.existsSync(path.join(target, 'SKILL.md')));
  assert.equal(fs.readdirSync(dir).filter((n) => n.startsWith('.skillhub-tmp')).length, 0);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('writeZip produces a readable archive preserving UTF-8 entries', () => {
  const source = new Map([
    ['SKILL.md', Buffer.from(VALID_SKILL_MD, 'utf8')],
    ['references/说明.md', Buffer.from('# 中文内容\n', 'utf8')],
  ]);
  const zip = writeZip(source);
  const round = readZip(zip);
  assert.equal(round.size, 2);
  assert.equal(round.get('SKILL.md').toString('utf8'), VALID_SKILL_MD);
  assert.equal(round.get('references/说明.md').toString('utf8'), '# 中文内容\n');
});

test('frontmatter quoting roundtrips descriptions with YAML-special characters', () => {
  const description = 'Use "quoted" text: handle # and backslash \\ safely';
  const line = `---\nname: demo-skill\ndescription: ${formatFrontmatterValue(description)}\n---\n\n# Demo\n\nBody text long enough to pass validation checks.\n`;
  const { data } = parseFrontmatter(line);
  assert.equal(data.description, description);
  const single = parseFrontmatter("---\nname: demo-skill\ndescription: 'it''s fine'\n---\n\nbody\n");
  assert.equal(single.data.description, "it's fine");
});

test('parseRulePassed treats string "false" as failed and unknown types as not passed', () => {
  assert.equal(parseRulePassed(true), true);
  assert.equal(parseRulePassed(false), false);
  assert.equal(parseRulePassed('true'), true);
  assert.equal(parseRulePassed('false'), false);
  assert.equal(parseRulePassed('0'), false);
  assert.equal(parseRulePassed('unexpected'), false);
  assert.equal(parseRulePassed(null), false);
});

test('frontmatter parser keeps top-level fields with nested metadata and multiline lists', () => {
  const nested = [
    '---',
    'name: nested-demo',
    'description: 顶层描述',
    'license: Apache-2.0',
    'tags:',
    '  - docs',
    '  - security',
    'metadata:',
    '  license: MIT',
    '  owner: demo',
    '---',
    '',
    '# Nested Demo',
    '',
    'Body text long enough to pass validation checks.',
  ].join('\n');
  const { data } = parseFrontmatter(nested);
  assert.equal(data.name, 'nested-demo');
  assert.equal(data.description, '顶层描述');
  assert.equal(data.license, 'Apache-2.0');
  assert.deepEqual(data.tags, ['docs', 'security']);
  const files = new Map([['SKILL.md', Buffer.from(nested, 'utf8')]]);
  const meta = validateSkillFiles(files);
  assert.equal(meta.skill.name, 'nested-demo');
  assert.equal(meta.skill.license, 'Apache-2.0');
});

test('frontmatter parser supports block scalar descriptions', () => {
  const md = [
    '---',
    'name: block-demo',
    'description: >-',
    '  多行折叠',
    '  描述内容',
    'license: ISC',
    '---',
    '',
    '# Block Demo',
    '',
    'Body text long enough to pass validation checks.',
  ].join('\n');
  const { data } = parseFrontmatter(md);
  assert.equal(data.description, '多行折叠 描述内容');
  assert.equal(data.license, 'ISC');
});

test('frontmatter block scalar list content is a string and array descriptions are rejected (P2/P3)', () => {
  const block = [
    '---',
    'name: block-list-demo',
    'description: |',
    '  - one',
    '  - two',
    'license: MIT',
    '---',
    '',
    '# Block List Demo',
    '',
    'Body text long enough to pass validation checks.',
  ].join('\n');
  const { data } = parseFrontmatter(block);
  assert.equal(data.description, '- one\n- two\n');
  assert.equal(data.license, 'MIT');

  const arrayDescription = [
    '---',
    'name: array-demo',
    'description:',
    '  - one',
    '  - two',
    '---',
    '',
    '# Array Demo',
    '',
    'Body text long enough to pass validation checks.',
  ].join('\n');
  assert.throws(
    () => validateSkillFiles(new Map([['SKILL.md', Buffer.from(arrayDescription, 'utf8')]])),
    /description/,
  );
});

test('frontmatter rejects duplicate top-level keys (P3)', () => {
  const duplicate = [
    '---',
    'name: duplicate-demo',
    'description: 重复字段测试',
    'license: MIT',
    'license: Apache-2.0',
    '---',
    '',
    '# Duplicate Demo',
    '',
    'Body text long enough to pass validation checks.',
  ].join('\n');
  assert.throws(() => parseFrontmatter(duplicate), /字段重复/);
});

test('frontmatter preserves literal/folded block scalar content and continuation lines (P2/P3)', () => {
  const md = (indicator, body) =>
    `---\nname: scalar-demo\ndescription: ${indicator}\n${body}license: MIT\n---\n\n# Scalar Demo\n\nBody text long enough to pass validation checks.\n`;
  const cases = [
    ['|', '  - one\n  - two\n', '- one\n- two\n'],
    ['|-', '  - one\n  - two\n', '- one\n- two'],
    ['|+', '  - one\n  - two\n\n', '- one\n- two\n\n'],
    ['>', '  - one\n  - two\n', '- one - two\n'],
    ['>-', '  - one\n  - two\n', '- one - two'],
    ['>+', '  - one\n  - two\n\n', '- one - two\n\n'],
    ['>', '  first\n\n  second\n', 'first\nsecond\n'],
    ['>', '  first\n    code\n  second\n', 'first\n  code\nsecond\n'],
  ];
  for (const [indicator, body, expected] of cases) {
    const { data } = parseFrontmatter(md(indicator, body));
    assert.equal(data.description, expected, `${indicator} ${JSON.stringify(body)}`);
  }
  const continuation =
    '---\nname: cont-demo\ndescription: hello\n  -world\nlicense: MIT\n---\n\n# Cont Demo\n\nBody text long enough to pass validation checks.\n';
  assert.equal(parseFrontmatter(continuation).data.description, 'hello -world');
  const nameArray =
    '---\nname:\n  - bad\ndescription: 数组名称\n---\n\n# Name Array\n\nBody text long enough to pass validation checks.\n';
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(nameArray, 'utf8')]])), /name/);
});

test('frontmatter handles block header comments, whitespace lines, multiline quotes and invalid indentation (P2/P3)', () => {
  const block = (header, body) =>
    `---\nname: scalar-extra\ndescription: ${header}\n${body}license: MIT\n---\n\n# Scalar Extra\n\nBody text long enough to pass validation checks.\n`;
  assert.equal(parseFrontmatter(block('|- # note', '  a\n  b\n')).data.description, 'a\nb');
  assert.equal(parseFrontmatter(block('|2', '    a\n  b\n')).data.description, '  a\nb\n');
  assert.equal(parseFrontmatter(block('>2-', '  a\n\n    code\n  b\n')).data.description, 'a\n\n  code\nb');
  assert.equal(parseFrontmatter(block('|', '  a\n   \n  b\n')).data.description, 'a\n \nb\n');
  assert.throws(() => parseFrontmatter(block('|', '    a\n  hello\n')), /缩进不一致/);

  const multilineQuote =
    '---\nname: quote-multi\ndescription: "line one\n  line two"\nlicense: MIT\n---\n\n# Quote Multi\n\nBody text long enough to pass validation checks.\n';
  assert.equal(parseFrontmatter(multilineQuote).data.description, 'line one line two');

  for (const value of ['123', 'true', 'null', '-world']) {
    const formatted = formatFrontmatterValue(value);
    const md = `---\nname: quote-keep\ndescription: ${formatted}\n---\n\n# Quote Keep\n\nBody text long enough to pass validation checks.\n`;
    assert.equal(parseFrontmatter(md).data.description, value, `${value} should stay a string`);
  }
  const escapedCr = parseFrontmatter(
    '---\nname: cr-demo\ndescription: "line1\\rline2"\n---\n\n# CR Demo\n\nBody text long enough to pass validation checks.\n',
  ).data.description;
  assert.equal(escapedCr, 'line1\rline2');
  const rewritten = formatFrontmatterValue(escapedCr);
  assert.equal(
    parseFrontmatter(
      `---\nname: cr-demo\ndescription: ${rewritten}\n---\n\n# CR Demo\n\nBody text long enough to pass validation checks.\n`,
    ).data.description,
    'line1\rline2',
  );
});

test('frontmatter rejects nested mapping and standalone dash values for scalar fields (P3)', () => {
  const mapping =
    '---\nname: nested-map\ndescription:\n  text: wrong\n---\n\n# Nested Map\n\nBody text long enough to pass validation checks.\n';
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(mapping, 'utf8')]])), /description/);
  const dash =
    '---\nname: dash-demo\ndescription: 描述文本\nlicense:\n  -\n---\n\n# Dash Demo\n\nBody text long enough to pass validation checks.\n';
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(dash, 'utf8')]])), /license/);
  const noSpace =
    '---\nname: nospace-demo\ndescription:ok\n---\n\n# Nospace Demo\n\nBody text long enough to pass validation checks.\n';
  assert.equal(validateSkillFiles(new Map([['SKILL.md', Buffer.from(noSpace, 'utf8')]])).skill.description, 'ok');
});

test('frontmatter rejects quoted/non-ASCII nested mapping keys for scalar fields (P2)', () => {
  const cases = [
    [
      'description',
      '---\nname: quoted-key\ndescription:\n  "text": wrong\n---\n\n# Quoted Key\n\nBody text long enough to pass validation checks.\n',
    ],
    [
      'description',
      '---\nname: cn-key\ndescription:\n  文本: wrong\n---\n\n# CN Key\n\nBody text long enough to pass validation checks.\n',
    ],
    [
      'name',
      '---\nname:\n  "text": wrong\ndescription: 合法描述文本\n---\n\n# Name Key\n\nBody text long enough to pass validation checks.\n',
    ],
    [
      'license',
      '---\nname: license-key\ndescription: 合法描述文本\nlicense:\n  "text": wrong\n---\n\n# License Key\n\nBody text long enough to pass validation checks.\n',
    ],
  ];
  for (const [field, md] of cases) {
    assert.throws(
      () => validateSkillFiles(new Map([['SKILL.md', Buffer.from(md, 'utf8')]])),
      new RegExp(field),
      `${field} mapping should be rejected`,
    );
  }
});

test('frontmatter accepts empty quoted scalars and multiline quotes with blank lines/comments (P2)', () => {
  const emptyLicense = parseFrontmatter(
    "---\nname: empty-license\ndescription: 描述文本\nlicense: ''\n---\n\n# Empty\n",
  );
  assert.equal(emptyLicense.data.license, '');
  const emptyNotes = parseFrontmatter("---\nname: empty-notes\ndescription: 描述文本\nnotes: ''\n---\n\n# Empty\n");
  assert.equal(emptyNotes.data.notes, '');
  const emptyDouble = parseFrontmatter('---\nname: empty-double\ndescription: ""\n---\n\n# Empty\n');
  assert.equal(emptyDouble.data.description, '');
  const multilineBlank = parseFrontmatter('---\nname: quote-blank\ndescription: "hello\n\n  world"\n---\n\n# Blank\n');
  assert.equal(multilineBlank.data.description, 'hello\nworld');
  const multilineComment = parseFrontmatter(
    '---\nname: quote-comment\ndescription: "hello\n  world" # note\n---\n\n# Comment\n',
  );
  assert.equal(multilineComment.data.description, 'hello world');
  assert.equal(
    parseFrontmatter("---\nname: single-comment\ndescription: 'hello'\nlicense: '' # none\n---\n\n# Single\n").data
      .license,
    '',
  );
});

test('formatFrontmatterValue preserves leading/trailing spaces and block scalar edge whitespace (P2)', () => {
  for (const value of ['hello  ', '  x', '  leading\nnext\n\n', 'trail \nline ']) {
    const formatted = formatFrontmatterValue(value);
    const md = `---\nname: space-demo\ndescription: ${formatted}\n---\n\n# Space Demo\n\nBody text long enough to pass validation checks.\n`;
    assert.equal(parseFrontmatter(md).data.description, value, JSON.stringify(value));
  }
});

test('frontmatter rejects nested mapping keys containing colon or hash (P2)', () => {
  for (const key of ['a:b', 'a#b', '"a:b"']) {
    const md = `---\nname: special-key\ndescription:\n  ${key}: wrong\n---\n\n# Special Key\n\nBody text long enough to pass validation checks.\n`;
    assert.throws(
      () => validateSkillFiles(new Map([['SKILL.md', Buffer.from(md, 'utf8')]])),
      /description/,
      `${key} should be treated as a mapping key`,
    );
  }
});

test('frontmatter allows multi-level nested metadata with repeated leaf names (P2)', () => {
  const md =
    '---\nname: nested-meta\ndescription: 合法描述文本\nmetadata:\n  name: a\n  nested:\n    name: b\n  parent1:\n    x: 1\n  parent2:\n    x: 2\n---\n\n# Nested Meta\n\nBody text long enough to pass validation checks.\n';
  const validated = validateSkillFiles(new Map([['SKILL.md', Buffer.from(md, 'utf8')]]));
  assert.equal(validated.frontmatter.name, 'nested-meta');
  assert.equal(typeof validated.frontmatter.metadata, 'object');
});

test('frontmatter decodes double-quoted multiline escapes and line continuation (P2)', () => {
  const blank = parseFrontmatter('---\nname: dq-blank\ndescription: "line one\\n\n\n  line \\"two\\""\n---\n\n# DQ\n');
  assert.equal(blank.data.description, 'line one\n\nline "two"');
  const backslash = parseFrontmatter('---\nname: dq-back\ndescription: "a\\\\b\n\n  c\\td"\n---\n\n# DQ\n');
  assert.equal(backslash.data.description, 'a\\b\nc\td');
  const continuation = parseFrontmatter('---\nname: dq-cont\ndescription: "line one \\\n  line two"\n---\n\n# DQ\n');
  assert.equal(continuation.data.description, 'line one line two');
});

test('frontmatter rejects explicit ?/: mapping and keeps backslash+blank line semantics (P2)', () => {
  const explicit =
    '---\nname: explicit-map\ndescription:\n  ? key\n  : wrong\n---\n\n# Explicit Map\n\nBody text long enough to pass validation checks.\n';
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(explicit, 'utf8')]])), /description/);
  assert.equal(parseFrontmatter('---\nname: dq-blank-bs\ndescription: "a\\\n\n  b"\n---\n').data.description, 'a\nb');
  assert.equal(parseFrontmatter('---\nname: dq-space-bs\ndescription: "a\\\n  \n  b"\n---\n').data.description, 'a\nb');
  assert.equal(parseFrontmatter('---\nname: dq-cont-bs\ndescription: "a\\\n  b"\n---\n').data.description, 'ab');
});

test('frontmatter strips inline comments on scalar continuations (P2)', () => {
  const md =
    '---\nname: comment-cont\ndescription: Good\n  more # note: extra\n---\n\n# Comment Cont\n\nBody text long enough to pass validation checks.\n';
  assert.equal(parseFrontmatter(md).data.description, 'Good more');
  assert.doesNotThrow(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(md, 'utf8')]])));
});

test('frontmatter keeps legal ? continuation and apostrophe comments (P2)', () => {
  const question = '---\nname: q-cont\ndescription: Good\n  ? really\n---\n\n# Q\n';
  assert.equal(parseFrontmatter(question).data.description, 'Good ? really');
  assert.equal(
    parseFrontmatter("---\nname: apostrophe\ndescription: don't # note: extra\n---\n").data.description,
    "don't",
  );
  assert.equal(
    parseFrontmatter("---\nname: apostrophe-cont\ndescription: Good\n  don't # note: extra\n---\n").data.description,
    "Good don't",
  );
});

test('frontmatter parses explicit metadata keys and keeps prototype-like keys as own properties (P2)', () => {
  const explicit = '---\nname: explicit-meta\ndescription: d\nmetadata:\n  ? a\n  : first\n---\n';
  assert.deepEqual(parseFrontmatter(explicit).data.metadata, { a: 'first' });
  assert.throws(
    () =>
      parseFrontmatter('---\nname: explicit-dup\ndescription: d\nmetadata:\n  ? a\n  : first\n  "a": second\n---\n'),
    /字段重复/,
  );
  const proto = parseFrontmatter(
    '---\nname: proto-meta\ndescription: d\nmetadata:\n  __proto__:\n    x: 1\n  constructor: c\n  toString: t\n---\n',
  ).data.metadata;
  assert.equal(Object.prototype.hasOwnProperty.call(proto, '__proto__'), true);
  assert.equal(Object.prototype.hasOwnProperty.call(proto, 'constructor'), true);
  assert.equal(Object.prototype.hasOwnProperty.call(proto, 'toString'), true);
  assert.deepEqual(
    JSON.parse(JSON.stringify(proto)),
    JSON.parse('{"__proto__":{"x":"1"},"constructor":"c","toString":"t"}'),
  );
  assert.equal({}.x, undefined);
});

test('frontmatter builds nested metadata objects and detects normalized duplicate keys (P2)', () => {
  const nested =
    '---\nname: nested-tree\ndescription: d\nmetadata:\n  name: a\n  nested:\n    name: b\n  parent1:\n    x: 1\n  parent2:\n    x: 2\n---\n';
  assert.deepEqual(parseFrontmatter(nested).data.metadata, {
    name: 'a',
    nested: { name: 'b' },
    parent1: { x: '1' },
    parent2: { x: '2' },
  });
  for (const dup of [
    'metadata:\n  a: 1\n  "a": 2\n',
    "metadata:\n  a: 1\n  'a': 2\n",
    'metadata:\n  a: 1\n  a : 2\n',
  ]) {
    assert.throws(() => parseFrontmatter(`---\nname: dup-nested\ndescription: d\n${dup}---\n`), /字段重复/);
  }
});

test('frontmatter rejects illegal explicit question continuations and closed-quote continuations (P2)', () => {
  for (const block of [
    'description: Good\n  ? really: wrong\n',
    'description: Good\n  ? really:\n',
    'description: "Good"\n  ? really\n',
    "description: 'Good'\n  ? really\n",
  ]) {
    assert.throws(
      () =>
        validateSkillFiles(
          new Map([
            [
              'SKILL.md',
              Buffer.from(
                `---\nname: illegal-q\ndescription: ok\n${block}---\n\n# Illegal Q\n\nBody text long enough to pass validation checks.\n`,
                'utf8',
              ),
            ],
          ]),
        ),
      /BAD_FRONTMATTER|description|续行|引号|无法解析/,
      JSON.stringify(block),
    );
  }
});

test('frontmatter keeps hashes in explicit quoted keys and detects cross-form duplicates (P2)', () => {
  const parsed = parseFrontmatter(
    '---\nname: explicit-hash\ndescription: d\nmetadata:\n  ? "a # x"\n  : 1\n  ? "a # y"\n  : 2\n---\n',
  );
  assert.deepEqual(parsed.data.metadata, { 'a # x': '1', 'a # y': '2' });
  assert.throws(
    () => parseFrontmatter('---\nname: explicit-hash-dup\ndescription: d\nmetadata:\n  "a": 1\n  ? "a"\n  : 2\n---\n'),
    /字段重复/,
  );
  assert.throws(
    () => parseFrontmatter('---\nname: explicit-hash-dup2\ndescription: d\nmetadata:\n  ? "a"\n  : 1\n  "a": 2\n---\n'),
    /字段重复/,
  );
});

test('frontmatter parses empty keys as null, object lists, and root prototype-like nested objects (P2)', () => {
  const empty = parseFrontmatter('---\nname: empty-keys\ndescription: d\nmetadata:\n  empty:\n  ? nothing\n---\n');
  assert.deepEqual(empty.data.metadata, { empty: null, nothing: null });
  const list = parseFrontmatter(
    '---\nname: obj-list\ndescription: d\nmetadata:\n  items:\n    - name: a\n      value: b\n    - name: c\n      value: d\n---\n',
  );
  assert.deepEqual(list.data.metadata, {
    items: [
      { name: 'a', value: 'b' },
      { name: 'c', value: 'd' },
    ],
  });
  const topList = parseFrontmatter('---\nname: top-list\ndescription: d\ntags:\n  - name: a\n    value: b\n---\n');
  assert.deepEqual(topList.data.tags, [{ name: 'a', value: 'b' }]);
  const proto = parseFrontmatter(
    '---\nname: root-proto\ndescription: d\n__proto__:\n  polluted: yes\nconstructor:\n  prototype: nope\n---\n',
  );
  assert.equal(Object.prototype.hasOwnProperty.call(proto.data, '__proto__'), true);
  assert.equal(Object.prototype.hasOwnProperty.call(proto.data, 'constructor'), true);
  assert.deepEqual(JSON.parse(JSON.stringify(proto.data.__proto__)), { polluted: 'yes' });
  assert.deepEqual(JSON.parse(JSON.stringify(proto.data.constructor)), { prototype: 'nope' });
  assert.equal({}.polluted, undefined);
});

test('frontmatter supports explicit mappings inside top-level object lists (P2)', () => {
  const md = '---\nname: list-explicit\ndescription: d\ntags:\n  - meta:\n      ? a\n      : b\n---\n';
  assert.deepEqual(parseFrontmatter(md).data.tags, [{ meta: { a: 'b' } }]);
});

test('frontmatter parses quoted list scalars, nested block scalars and multiline quotes (P1)', () => {
  const parsed = parseFrontmatter(
    '---\nname: p1-demo\ndescription: d\ntags:\n  - "a: b"\n  - \'c: d\'\nmetadata:\n  note: |\n    hello\n    world\n  author: bob\n  quote: "hello\n    world"\n---\n',
  );
  assert.deepEqual(parsed.data.tags, ['a: b', 'c: d']);
  assert.deepEqual(parsed.data.metadata, {
    note: 'hello\nworld\n',
    author: 'bob',
    quote: 'hello world',
  });
  const list = parseFrontmatter(
    '---\nname: p1-list\ndescription: d\ntags:\n  - "hello\n    world"\n  - name:\n      sub: a\n  - name:\n    value: b\n  - ? a\n    : b\n---\n',
  );
  assert.deepEqual(list.data.tags, ['hello world', { name: { sub: 'a' } }, { name: null, value: 'b' }, { a: 'b' }]);
});

test('frontmatter keeps nested sequences and nested block scalars intact (P1)', () => {
  const seq = parseFrontmatter(
    '---\nname: p1-seq\ndescription: d\nmetadata:\n  tags:\n  - a\n  - b\n  author: bob\n---\n',
  );
  assert.deepEqual(seq.data.metadata, { tags: ['a', 'b'], author: 'bob' });
  const block = parseFrontmatter(
    '---\nname: p1-block\ndescription: d\nmetadata:\n  summary: |-\n    hello\n  author: bob\n---\n',
  );
  assert.deepEqual(block.data.metadata, { summary: 'hello', author: 'bob' });
});

test('frontmatter rejects flow sequence description and non-string version (P1)', () => {
  const flow =
    '---\nname: flow-demo\ndescription: [one, two]\n---\n\n# Flow Demo\n\nBody text long enough to pass validation checks.\n';
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(flow, 'utf8')]])), /description/);
  const badVersion =
    '---\nname: version-demo\ndescription: 合法描述\nversion:\n  - 1\n---\n\n# Version Demo\n\nBody text long enough to pass validation checks.\n';
  assert.throws(() => validateSkillFiles(new Map([['SKILL.md', Buffer.from(badVersion, 'utf8')]])), /version/);
});

test('writeZip writes directory entries and valid DOS timestamps, ignores fake EOCD in comments (P2)', () => {
  const zip = writeZip(
    new Map([
      ['dir/', ''],
      ['dir/a.md', 'hello'],
    ]),
  );
  const files = readZip(zip);
  assert.deepEqual([...files.keys()], ['dir/a.md']);
  assert.ok(zip.readUInt16LE(12) > 0, 'local header DOS date must be non-zero');
  assert.throws(
    () =>
      writeZip([
        ['a', 'x'],
        ['a', 'y'],
      ]),
    /重复条目/,
  );

  const fake = Buffer.alloc(22);
  fake.writeUInt32LE(0x06054b50, 0);
  fake.writeUInt16LE(1, 4);
  const comment = Buffer.concat([fake, Buffer.alloc(22, 0x78)]);
  const eocd = zip.length - 22;
  const withComment = Buffer.concat([zip, comment]);
  withComment.writeUInt16LE(comment.length, eocd + 20);
  const round = readZip(withComment);
  assert.equal(round.get('dir/a.md').toString('utf8'), 'hello');
});

test('frontmatter accepts next-line quoted scalars and preserves paragraph breaks in plain scalars (P3)', () => {
  const nextLine = parseFrontmatter(
    '---\nname: next-quote\ndescription:\n  "hello: world"\nlicense:\n  \'MIT\'\n---\n',
  );
  assert.equal(nextLine.data.description, 'hello: world');
  assert.equal(nextLine.data.license, 'MIT');

  const paragraph = parseFrontmatter(
    '---\nname: plain-para\ndescription: first line\n  second line\n\n  next paragraph\ntags:\n  - one\n    two\n\n    three\n---\n',
  );
  assert.equal(paragraph.data.description, 'first line second line\nnext paragraph');
  assert.deepEqual(paragraph.data.tags, ['one two\nthree']);
});

test('frontmatter handles next-line plain/block scalars, quoted-key list mappings, JSON flow maps and relative indent indicators (P1/P2/P3)', () => {
  const nextPlain = parseFrontmatter('---\nname: next-plain\ndescription:\n  Use this skill for testing\n---\n');
  assert.equal(nextPlain.data.description, 'Use this skill for testing');
  const nextMulti = parseFrontmatter('---\nname: next-multi\ndescription:\n  hello\n  world\n\n  para\n---\n');
  assert.equal(nextMulti.data.description, 'hello world\npara');
  const nextBlock = parseFrontmatter('---\nname: next-block\ndescription:\n  |\n    hello\n---\n');
  assert.equal(nextBlock.data.description, 'hello\n');

  const quotedKeys = parseFrontmatter('---\nname: qkey\ndescription: d\nitems:\n  - "name": value\n  - "a: b"\n---\n');
  assert.deepEqual(quotedKeys.data.items, [{ name: 'value' }, 'a: b']);

  const jsonFlow = parseFrontmatter('---\nname: flow-json\ndescription: d\nmetadata: {"a":1, "b": 2}\n---\n');
  assert.deepEqual(jsonFlow.data.metadata, { a: '1', b: '2' });

  const relIndent = parseFrontmatter('---\nname: rel-indent\ndescription: d\nmetadata:\n  note: |2\n    hello\n---\n');
  assert.equal(relIndent.data.metadata.note, 'hello\n');
});
