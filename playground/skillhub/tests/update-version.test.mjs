/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  confirmUpdatedVersion,
  normalizeVersion,
  parseReadableSkillHistory,
  parseSkillHistory,
} from '../server/update-version.mjs';

test('confirmUpdatedVersion uses the version returned by UpdateSkill', async () => {
  let calls = 0;
  const call = async () => {
    calls += 1;
    throw new Error('should not be called');
  };
  const out = await confirmUpdatedVersion(call, {
    id: 's1',
    result: { Version: 'v3' },
    currentVersion: 'v2',
    delayMs: 0,
  });
  assert.deepEqual(out, { version: 'v3', unchanged: false });
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion rejects missing version credential instead of trusting readback (P1-1)', async () => {
  let calls = 0;
  const call = async () => {
    calls += 1;
    // 并发作者 v3 连续可见，第四次才露出完整历史；没有本次 UpdateSkill 版本凭据时不能据此发布。
    return { LatestVersionStatus: { Version: 'v3' }, Versions: ['v3', 'v2', 'v1'] };
  };
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: {},
      currentVersion: 'v2',
      knownVersions: ['v2', 'v1'],
      retries: 4,
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /未返回高于当前版本 v2 的新版本号/.test(err.message) &&
      /未执行空间发布/.test(err.message),
  );
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion rejects v3,503,v3,v3,v3 readback without credential (P1-1)', async () => {
  let calls = 0;
  const seen = [
    { LatestVersionStatus: { Version: 'v3' }, Versions: ['v3', 'v2'] },
    Object.assign(new Error('FIXTURE_503'), { status: 503 }),
    { LatestVersionStatus: { Version: 'v3' }, Versions: ['v3', 'v2'] },
    { LatestVersionStatus: { Version: 'v3' }, Versions: ['v3', 'v2'] },
    { LatestVersionStatus: { Version: 'v3' }, Versions: ['v3', 'v2'] },
  ];
  const call = async () => {
    const item = seen[Math.min(calls++, seen.length - 1)];
    if (item instanceof Error) throw item;
    return item;
  };
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: {},
      currentVersion: 'v2',
      knownVersions: ['v2', 'v1'],
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /未执行空间发布/.test(err.message),
  );
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion treats reported base version as missing credential', async () => {
  let calls = 0;
  const call = async () => {
    calls += 1;
    return { Versions: ['v2'] };
  };
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: { Version: 'v2' },
      currentVersion: 'v2',
      retries: 0,
      delayMs: 0,
    }),
    /未能确认新版本号/,
  );
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion keeps unchanged result without publishing', async () => {
  const out = await confirmUpdatedVersion(
    async () => {
      throw new Error('should not be called');
    },
    { id: 's1', result: { Unchanged: true }, currentVersion: 'v2', delayMs: 0 },
  );
  assert.deepEqual(out, { version: 'v2', unchanged: true });
});

test('confirmUpdatedVersion accepts a client object with call() for non-standard confirmation', async () => {
  let calls = 0;
  const client = {
    async call(action, params) {
      calls += 1;
      assert.equal(action, 'GetSkill');
      assert.equal(params.Id, 's1');
      return { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] };
    },
  };
  const out = await confirmUpdatedVersion(client, {
    id: 's1',
    result: { Version: 'release-3' },
    currentVersion: 'release-2',
    knownVersions: ['release-2', 'release-1'],
    retries: 2,
    delayMs: 0,
  });
  assert.deepEqual(out, { version: 'release-3', unchanged: false });
  assert.equal(calls, 2);
});

test('confirmUpdatedVersion rejects historical versions returned by UpdateSkill', async () => {
  let calls = 0;
  const call = async () => {
    calls += 1;
    return { LatestVersionStatus: { Version: 'v1' }, Versions: ['v1', 'v2'] };
  };
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: { Version: 'v1', Unchanged: false },
      currentVersion: 'v2',
      knownVersions: ['v2', 'v1'],
      retries: 1,
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /未执行空间发布/.test(err.message),
  );
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion rejects known old UpdateSkill version even if readback shows v3 (P3)', async () => {
  let calls = 0;
  const call = async () => {
    calls += 1;
    return { LatestVersionStatus: { Version: 'v3' }, Versions: ['v3', 'v2', 'v1'] };
  };
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: { Version: 'v1', Unchanged: false },
      currentVersion: 'v2',
      knownVersions: ['v2', 'v1'],
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /未执行空间发布/.test(err.message),
  );
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion rejects a lower numeric version even if history omitted it', async () => {
  const call = async () => ({ LatestVersionStatus: { Version: 'v1' } });
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: { Version: 'v1', Unchanged: false },
      currentVersion: 'v2',
      knownVersions: ['v2'],
      retries: 0,
      delayMs: 0,
    }),
    /未能确认新版本号/,
  );
});

test('confirmUpdatedVersion rejects ambiguous competing non-standard readback versions', async () => {
  const call = async () => ({
    LatestVersionStatus: { Version: 'release-4' },
    Versions: ['release-4', 'release-3', 'release-2', 'release-1'],
  });
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: { Version: 'release-3' },
      currentVersion: 'release-2',
      knownVersions: ['release-2', 'release-1'],
      retries: 2,
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_AMBIGUOUS' && /无法确认归属/.test(err.message) && /未执行空间发布/.test(err.message),
  );
});

test('confirmUpdatedVersion retries readback errors before confirming a non-standard version', async () => {
  let calls = 0;
  const call = async () => {
    calls += 1;
    if (calls === 1) throw Object.assign(new Error('FIXTURE_503'), { status: 503, code: 'FIXTURE_503' });
    return { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] };
  };
  const out = await confirmUpdatedVersion(call, {
    id: 's1',
    result: { Version: 'release-3' },
    currentVersion: 'release-2',
    knownVersions: ['release-2', 'release-1'],
    retries: 2,
    delayMs: 0,
  });
  assert.deepEqual(out, { version: 'release-3', unchanged: false });
  assert.equal(calls, 3);
});

test('confirmUpdatedVersion reports submitted-but-unconfirmed when readback keeps failing', async () => {
  const call = async () => {
    throw Object.assign(new Error('FIXTURE_503'), { status: 503, code: 'FIXTURE_503' });
  };
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: { Version: 'release-3' },
      currentVersion: 'release-2',
      knownVersions: ['release-2', 'release-1'],
      retries: 1,
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /更新已提交/.test(err.message) &&
      /FIXTURE_503/.test(err.message) &&
      /未执行空间发布/.test(err.message),
  );
});

test('confirmUpdatedVersion rejects malformed result or readback version structures', async () => {
  const noCall = async () => {
    throw new Error('should not be called');
  };
  await assert.rejects(
    confirmUpdatedVersion(noCall, {
      id: 's1',
      result: { Version: { value: 'v3' } },
      currentVersion: 'v2',
      knownVersions: ['v2'],
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_INVALID',
  );

  for (const refreshed of [
    { LatestVersionStatus: { Version: 'release-3' }, Versions: 'v2' },
    { LatestVersionStatus: { Version: 'release-3' }, Versions: [{ Version: 'release-3' }] },
    { LatestVersionStatus: { Version: { value: 'release-3' } }, Versions: ['release-3', 'release-2'] },
    { LatestVersionStatus: { Version: 'release-3' }, Versions: ['[object Object]'] },
  ]) {
    await assert.rejects(
      confirmUpdatedVersion(async () => refreshed, {
        id: 's1',
        result: { Version: 'release-3' },
        currentVersion: 'release-2',
        knownVersions: ['release-2'],
        retries: 1,
        delayMs: 0,
      }),
      (err) => err.code === 'UPDATE_VERSION_INVALID' && /未执行空间发布/.test(err.message),
    );
  }
});

test('parseSkillHistory rejects non-string version structures and explicit empty latest', () => {
  assert.equal(
    parseSkillHistory({ LatestVersionStatus: { Version: 'release-2' }, Versions: ['release-2', 'release-1'] })
      .currentVersion,
    'release-2',
  );
  assert.deepEqual(parseSkillHistory({ Versions: [' v2 ', 'v1'] }).versions, ['v2', 'v1']);
  assert.equal(parseSkillHistory({ Versions: 'v2' }).ok, false);
  assert.equal(parseSkillHistory({ Versions: [{ Version: 'release-1' }] }).ok, false);
  assert.equal(
    parseSkillHistory({ LatestVersionStatus: { Version: { value: 'release-2' } }, Versions: ['release-2'] }).ok,
    false,
  );
  for (const badLatest of ['', null, undefined, '   ']) {
    assert.equal(parseSkillHistory({ LatestVersionStatus: { Version: badLatest }, Versions: ['v2', 'v1'] }).ok, false);
  }
  const omitted = parseSkillHistory({ LatestVersionStatus: { Status: 'running' }, Versions: ['v2', 'v1'] });
  assert.equal(omitted.ok, true);
  assert.equal(omitted.currentVersion, 'v2');
});

test('confirmUpdatedVersion blocks concurrent version jump when readback omits own next version', async () => {
  const call = async () => ({ LatestVersionStatus: { Version: 'v4' }, Versions: ['v4', 'v2', 'v1'] });
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: {},
      currentVersion: 'v2',
      knownVersions: ['v2', 'v1'],
      retries: 2,
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /未执行空间发布/.test(err.message),
  );
});

test('confirmUpdatedVersion blocks reverse concurrency when readback shows another author version', async () => {
  const seen = [
    { LatestVersionStatus: { Version: 'v3' }, Versions: ['v3', 'v2', 'v1'] },
    { LatestVersionStatus: { Version: 'v4' }, Versions: ['v4', 'v3', 'v2', 'v1'] },
  ];
  let calls = 0;
  const call = async () => seen[Math.min(calls++, seen.length - 1)];
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: {},
      currentVersion: 'v2',
      knownVersions: ['v2', 'v1'],
      retries: 2,
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /未执行空间发布/.test(err.message),
  );
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion requires stable readbacks for non-standard credential', async () => {
  const call = async () => ({ LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] });
  const out = await confirmUpdatedVersion(call, {
    id: 's1',
    result: { Version: 'release-3' },
    currentVersion: 'release-2',
    knownVersions: ['release-2', 'release-1'],
    retries: 2,
    delayMs: 0,
  });
  assert.deepEqual(out, { version: 'release-3', unchanged: false });
});

test('confirmUpdatedVersion does not treat a non-standard historical tail version as the new version', async () => {
  let calls = 0;
  const call = async () => {
    calls += 1;
    return { LatestVersionStatus: { Version: 'release-2' }, Versions: ['release-2', 'release-1'] };
  };
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: {},
      currentVersion: 'release-2',
      knownVersions: ['release-2'],
      retries: 1,
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /非标准版本号/.test(err.message) &&
      /未执行空间发布/.test(err.message),
  );
  assert.equal(calls, 0);
});

test('confirmUpdatedVersion rejects non-standard direct UpdateSkill downgrade', async () => {
  const noCall = async () => {
    throw new Error('should not be called');
  };
  await assert.rejects(
    confirmUpdatedVersion(noCall, {
      id: 's1',
      result: { Version: 'release-1' },
      currentVersion: 'release-2',
      knownVersions: ['release-2'],
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /低于当前版本 release-2/.test(err.message) &&
      /未执行空间发布/.test(err.message),
  );
});

test('confirmUpdatedVersion requires an UpdateSkill version credential for non-standard versions', async () => {
  let calls = 0;
  const out = await confirmUpdatedVersion(
    async () => {
      calls += 1;
      return { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] };
    },
    {
      id: 's1',
      result: { Version: 'release-3' },
      currentVersion: 'release-2',
      knownVersions: ['release-2'],
      retries: 2,
      delayMs: 0,
    },
  );
  assert.deepEqual(out, { version: 'release-3', unchanged: false });
  assert.equal(calls, 2);

  await assert.rejects(
    confirmUpdatedVersion(
      async () => ({ LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] }),
      {
        id: 's1',
        result: {},
        currentVersion: 'release-2',
        knownVersions: ['release-2'],
        retries: 0,
        delayMs: 0,
      },
    ),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED',
  );
});

test('normalizeVersion rejects malformed version strings and objects', () => {
  assert.equal(normalizeVersion('v2'), 'v2');
  assert.equal(normalizeVersion('release-2'), 'release-2');
  assert.equal(normalizeVersion(' v3 '), 'v3');
  assert.equal(normalizeVersion('1'), '1');
  assert.equal(normalizeVersion('V'), 'V');
  for (const bad of ['v', '[object Object]', 'release 2', { Version: 'v3' }, ['v2'], '', null, undefined]) {
    assert.equal(normalizeVersion(bad), '');
  }
});

test('confirmUpdatedVersion rejects competing non-standard version on third readback', async () => {
  const seen = [
    { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] },
    { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] },
    { LatestVersionStatus: { Version: 'release-4' }, Versions: ['release-4', 'release-3', 'release-2'] },
  ];
  let calls = 0;
  const call = async () => seen[Math.min(calls++, seen.length - 1)];
  await assert.rejects(
    confirmUpdatedVersion(call, {
      id: 's1',
      result: { Version: 'release-3' },
      currentVersion: 'release-2',
      knownVersions: ['release-2'],
      retries: 4,
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_AMBIGUOUS' && /无法确认归属/.test(err.message),
  );
  assert.equal(calls, 3);
});

test('confirmUpdatedVersion resets confirmation count after a readback error', async () => {
  const seen = [
    { LatestVersionStatus: { Version: 'release-2' }, Versions: ['release-2'] },
    Object.assign(new Error('FIXTURE_503'), { status: 503 }),
    { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] },
    { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] },
  ];
  let calls = 0;
  const call = async () => {
    const item = seen[Math.min(calls++, seen.length - 1)];
    if (item instanceof Error) throw item;
    return item;
  };
  const out = await confirmUpdatedVersion(call, {
    id: 's1',
    result: { Version: 'release-3' },
    currentVersion: 'release-2',
    knownVersions: ['release-2'],
    retries: 3,
    delayMs: 0,
  });
  assert.deepEqual(out, { version: 'release-3', unchanged: false });
  assert.equal(calls, 4);
});

test('parseReadableSkillHistory isolates bad entries but invalid explicit latest cannot fall back', () => {
  const mixed = parseReadableSkillHistory({ Versions: ['v2', { Version: 'v1' }, 'v1'] });
  assert.equal(mixed.ok, true);
  assert.deepEqual(mixed.versions, ['v2', 'v1']);
  assert.equal(mixed.currentVersion, 'v2');

  for (const badLatest of [{ value: 'v2' }, '', null, undefined]) {
    const bad = parseReadableSkillHistory({
      LatestVersionStatus: { Version: badLatest },
      Versions: ['v1'],
    });
    assert.equal(bad.ok, true);
    assert.equal(bad.latest, '');
    assert.equal(bad.latestInvalid, true);
    assert.equal(bad.currentVersion, '');
  }

  const omitted = parseReadableSkillHistory({
    LatestVersionStatus: { Status: 'running' },
    Versions: ['v2', 'v1'],
  });
  assert.equal(omitted.latestInvalid, false);
  assert.equal(omitted.currentVersion, 'v2');

  const latestNotListed = parseReadableSkillHistory({
    LatestVersionStatus: { Version: 'v3' },
    Versions: ['v2', 'v1'],
  });
  assert.equal(latestNotListed.currentVersion, 'v3');
});

test('non-standard natural comparison catches dotted downgrade labels', async () => {
  await assert.rejects(
    confirmUpdatedVersion(async () => ({ LatestVersionStatus: { Version: 'release-2' } }), {
      id: 's1',
      result: { Version: 'release-2' },
      currentVersion: 'release-2.1',
      knownVersions: ['release-2.1'],
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /低于当前版本 release-2.1/.test(err.message),
  );
});

test('non-standard natural comparison rejects incomparable prefixes and prerelease suffixes (P3)', async () => {
  for (const [from, to] of [
    ['release-2', 'v1'],
    ['1.2.0', '1.2.0-rc1'],
  ]) {
    await assert.rejects(
      confirmUpdatedVersion(async () => ({ LatestVersionStatus: { Version: to } }), {
        id: 's1',
        result: { Version: to },
        currentVersion: from,
        knownVersions: [from],
        retries: 0,
        delayMs: 0,
      }),
      (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /未执行空间发布/.test(err.message),
    );
  }
});

test('parseReadableSkillHistory treats corrupt first Versions item as unknown latest when LatestVersionStatus is omitted (P2)', () => {
  const out = parseReadableSkillHistory({ Versions: [{ Version: 'v2' }, 'v1'] });
  assert.equal(out.ok, true);
  assert.equal(out.latestInvalid, true);
  assert.equal(out.currentVersion, '');
  assert.deepEqual(out.versions, ['v1']);
  assert.equal(parseSkillHistory({ Versions: [{ Version: 'v2' }, 'v1'] }).ok, false);
});

test('confirmUpdatedVersion timeout messages do not claim an unverified current version (P3)', async () => {
  await assert.rejects(
    confirmUpdatedVersion(
      async () => {
        throw new Error('FIXTURE_503');
      },
      {
        id: 's1',
        result: { Version: 'release-3' },
        currentVersion: 'release-2',
        knownVersions: ['release-2'],
        retries: 2,
        delayMs: 0,
      },
    ),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /读回失败：FIXTURE_503/.test(err.message) &&
      !/当前仍为/.test(err.message) &&
      !/当前仍为 release-3/.test(err.message),
  );

  await assert.rejects(
    confirmUpdatedVersion(async () => ({ LatestVersionStatus: { Version: 'release-2' }, Versions: ['release-2'] }), {
      id: 's1',
      result: { Version: 'release-3' },
      currentVersion: 'release-2',
      knownVersions: ['release-2'],
      retries: 4,
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /最近读回为 release-2/.test(err.message) &&
      /未达到连续确认次数/.test(err.message) &&
      !/当前仍为/.test(err.message),
  );
});
test('parseReadableSkillHistory trusts valid explicit latest even when first Versions item is corrupt (P2)', () => {
  const out = parseReadableSkillHistory({
    LatestVersionStatus: { Version: 'v3' },
    Versions: [{ Version: 'v2' }, 'v1'],
  });
  assert.equal(out.ok, true);
  assert.equal(out.latest, 'v3');
  assert.equal(out.latestInvalid, false);
  assert.equal(out.currentVersion, 'v3');
  assert.deepEqual(out.versions, ['v1']);
});

test('confirmUpdatedVersion compares large standard vN versions without Number precision loss (P3)', async () => {
  const noCall = async () => {
    throw new Error('should not be called');
  };
  const out = await confirmUpdatedVersion(noCall, {
    id: 's1',
    result: { Version: 'v9007199254740993' },
    currentVersion: 'v9007199254740992',
    knownVersions: ['v9007199254740992'],
    delayMs: 0,
  });
  assert.deepEqual(out, { version: 'v9007199254740993', unchanged: false });

  await assert.rejects(
    confirmUpdatedVersion(noCall, {
      id: 's1',
      result: { Version: 'v9007199254740992' },
      currentVersion: 'v9007199254740992',
      knownVersions: ['v9007199254740992'],
      delayMs: 0,
    }),
    (err) => err.code === 'UPDATE_VERSION_UNCONFIRMED' && /未执行空间发布/.test(err.message),
  );
});

test('confirmUpdatedVersion timeout lists the returned non-standard credential alongside readback (P3)', async () => {
  await assert.rejects(
    confirmUpdatedVersion(async () => ({ LatestVersionStatus: { Version: 'release-2' }, Versions: ['release-2'] }), {
      id: 's1',
      result: { Version: 'release-3' },
      currentVersion: 'release-2',
      knownVersions: ['release-2'],
      retries: 4,
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /本次回包为 release-3/.test(err.message) &&
      /最近读回为 release-2/.test(err.message),
  );
});

test('confirmUpdatedVersion reports the last readback even when it matched the credential (P3)', async () => {
  const seen = [
    { LatestVersionStatus: { Version: 'release-2' }, Versions: ['release-2', 'release-1'] },
    { LatestVersionStatus: { Version: 'release-3' }, Versions: ['release-3', 'release-2'] },
  ];
  let calls = 0;
  await assert.rejects(
    confirmUpdatedVersion(async () => seen[Math.min(calls++, seen.length - 1)], {
      id: 's1',
      result: { Version: 'release-3' },
      currentVersion: 'release-2',
      knownVersions: ['release-2', 'release-1'],
      retries: 1,
      delayMs: 0,
    }),
    (err) =>
      err.code === 'UPDATE_VERSION_UNCONFIRMED' &&
      /本次回包为 release-3/.test(err.message) &&
      /最近读回为 release-3/.test(err.message) &&
      !/最近读回为 release-2/.test(err.message),
  );
});
