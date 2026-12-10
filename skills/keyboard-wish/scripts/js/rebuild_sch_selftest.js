// rebuild_sch.js 的端到端自测：用假 eda 跑【真实 JS 源码】，钉住 JS 侧判据。
//
// 为什么需要（2026-12-10 独立审查 S-08 / M-02）：
//   S-08 的根因是 JS 判据与 Python 判据互相矛盾 —— Python 侧 _persist_ok 接受 notApplicable，
//   JS 侧却把 notApplicable 也 push 进 failed。而 Python selftest 只能测纯函数，
//   构造的是「JS 永远不会返回的形态」，所以两侧矛盾完全测不出来。
//   M-02 同理：remove 分支用宽松判据（null 算成功），add 分支用严格判据，
//   Python 侧根本看不到 JS 的判据。
//
// 做法：把 js/rebuild_sch.js 原样包进 async 函数，注入假 eda 与 __CLI__，
//       逐个场景断言返回的 out。不改 JS 源码一行。
//
// 用法：node js/rebuild_sch_selftest.js
// 退出码：0 全过；1 有失败；2 语法错或读取失败。

const fs = require('fs');
const path = require('path');

const JS_PATH = path.join(__dirname, 'rebuild_sch.js');
let SRC;
try { SRC = fs.readFileSync(JS_PATH, 'utf8'); }
catch (e) { console.error('读不到 ' + JS_PATH + '：' + e.message); process.exit(2); }

// 假 eda：每个方法可被场景覆盖。
// 注意：浅合并只覆盖【列出的】方法，没列出的仍走 base —— J5 首版就栽在这：
// 场景里只写了 remove/add/get，没写 getAll，于是 getAll 仍是默认的空数组，
// 器件循环一次都没进，removedParts=1 是 add 之外无关路径的结果。
// 所以每个涉及器件的场景都必须显式给出 getAll。
function makeEda(over) {
  const base = {
    sch_SourceDocument: {
      getPersistState: async () => ({ ok: true }),
      waitForPersistReady: async () => ({ ok: true }),
    },
    sch_PrimitiveWire: { getAll: async () => [] },
    sch_SourcePrimitiveWire: { remove: async () => ({ ok: true }) },
    sch_PrimitiveComponent: { getAll: async () => [] },
    sch_SourcePrimitiveComponent: {
      remove: async () => ({ ok: true }),
      add: async () => ({ ok: true }),
      get: async (a) => ({ ok: true, value: { x: 1, y: 2 } }),
    },
    sch_Document: { waitForAllDocsConsistent: async () => ({ ok: true }) },
  };
  for (const k of Object.keys(over || {})) {
    if (typeof over[k] === 'object' && over[k] !== null && base[k]) {
      Object.assign(base[k], over[k]);
    } else {
      base[k] = over[k];
    }
  }
  return base;
}

async function runJs(eda, args) {
  const fn = new Function('eda', '__CLI__', 'return (async () => {\n' + SRC + '\n})();');
  return await fn(eda, { args });
}

const cases = [];
function case_(name, fn) { cases.push([name, fn]); }

function expect(cond, msg) { return cond ? [true, ''] : [false, msg || '条件为假']; }

const ARGS = {
  projectId: 'PID', schematicName: 'Schematic1', pageName: 'P1',
  items: [{ designator: 'U1', libraryUuid: 'L', name: 'N', x: 1, y: 2 }],
};

// ---- J1：正常路径 ----
case_('J1 正常：清除计数=图上原有、placed=1、readback ok=1、failed 空', async () => {
  const eda = makeEda({
    sch_PrimitiveWire: { getAll: async () => [{ primitiveId: 'w1' }, { primitiveId: 'w2' }] },
    sch_PrimitiveComponent: {
      getAll: async () => [{ primitiveId: 'c1', componentType: 'part', designator: 'U1' },
                           { primitiveId: 's1', componentType: 'sheet', designator: '' }],
      remove: async () => ({ ok: true }),
      add: async () => ({ ok: true }),
      get: async () => ({ ok: true, value: { x: 1, y: 2 } }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.removedWires === 2 && out.wireTotal === 2
                && out.removedParts === 1 && out.partTotal === 1
                && out.placed === 1 && out.readback.ok === 1
                && out.failed.length === 0,
                'out=' + JSON.stringify({ rw: out.removedWires, wt: out.wireTotal,
                                         rp: out.removedParts, pt: out.partTotal,
                                         placed: out.placed, rb: out.readback, failed: out.failed }));
});

// ---- J2：S-08 notApplicable 不得 push failed ----
case_('J2 persist 返回 notApplicable：不得 push failed（S-08）', async () => {
  const eda = makeEda({
    sch_SourceDocument: {
      getPersistState: async () => ({ ok: true }),
      waitForPersistReady: async () => ({ notApplicable: true }),
    },
  });
  const out = await runJs(eda, ARGS);
  const persistFailed = out.failed.filter(f => f.step === 'persist');
  return expect(persistFailed.length === 0 && out.barriers.persist.notApplicable === true,
                'failed=' + JSON.stringify(out.failed));
});

// ---- J3：persist 真失败仍要 push failed ----
case_('J3 persist 返回 ok:false：必须 push failed（两侧一致判失败）', async () => {
  const eda = makeEda({
    sch_SourceDocument: {
      getPersistState: async () => ({ ok: true }),
      waitForPersistReady: async () => ({ ok: false, error: 'timeout' }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.failed.some(f => f.step === 'persist'),
                'failed=' + JSON.stringify(out.failed));
});

// ---- J4：M-02 remove 返回 null 不得算成功 ----
case_('J4 removeWire 返回 null：计入 failed 且 removedWires 不增（M-02）', async () => {
  const eda = makeEda({
    sch_PrimitiveWire: { getAll: async () => [{ primitiveId: 'w1' }] },
    sch_SourcePrimitiveWire: { remove: async () => null },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.removedWires === 0 && out.wireTotal === 1
                && out.failed.some(f => f.step === 'removeWire'),
                'rw=' + out.removedWires + ' failed=' + JSON.stringify(out.failed));
});

// ---- J5：M-02 remove 器件返回 null ----
case_('J5 remove 器件返回 null：计入 failed 且 removedParts 不增（M-02）', async () => {
  const eda = makeEda({
    sch_PrimitiveComponent: {
      getAll: async () => [{ primitiveId: 'c1', componentType: 'part', designator: 'U1' }],
    },
    sch_SourcePrimitiveComponent: {
      remove: async () => null,
      add: async () => ({ ok: true }),
      get: async () => ({ ok: true, value: { x: 1, y: 2 } }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.removedParts === 0 && out.partTotal === 1
                && out.failed.some(f => f.step === 'remove'),
                'rp=' + out.removedParts + ' pt=' + out.partTotal + ' failed=' + JSON.stringify(out.failed));
});

// ---- J6：remove 明确 ok:false ----
case_('J6 removeWire 返回 ok:false：计入 failed', async () => {
  const eda = makeEda({
    sch_PrimitiveWire: { getAll: async () => [{ primitiveId: 'w1' }] },
    sch_SourcePrimitiveWire: { remove: async () => ({ ok: false, error: 'E1' }) },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.removedWires === 0 && out.failed.some(f => f.step === 'removeWire'),
                'rw=' + out.removedWires + ' failed=' + JSON.stringify(out.failed));
});

// ---- J7：图框（sheet）不删、不计入 partTotal ----
case_('J7 图框 componentType=sheet：保留且不计入 partTotal', async () => {
  const eda = makeEda({
    sch_PrimitiveComponent: {
      getAll: async () => [{ primitiveId: 's1', componentType: 'sheet', designator: '' },
                           { primitiveId: 'c1', componentType: 'part', designator: 'U1' }],
      remove: async () => ({ ok: true }),
      add: async () => ({ ok: true }),
      get: async () => ({ ok: true, value: { x: 1, y: 2 } }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.partTotal === 1 && out.removedParts === 1,
                'pt=' + out.partTotal + ' rp=' + out.removedParts);
});

// ---- J8：静默改名 —— get 查不到时必须记 mismatched ----
case_('J8 按位号 get 查不到（静默改名）：记 mismatched 且 readback.ok 不增', async () => {
  const eda = makeEda({
    sch_SourcePrimitiveComponent: {
      remove: async () => ({ ok: true }),
      add: async () => ({ ok: true }),
      get: async () => ({ ok: false, error: 'NOT_FOUND' }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.readback.ok === 0 && out.readback.mismatched.length === 1
                && out.readback.mismatched[0].kind === 'not_found',
                'rb=' + JSON.stringify(out.readback));
});

// ---- J9：坐标不符 ----
case_('J9 按位号读回坐标不符：记 position 类 mismatched', async () => {
  const eda = makeEda({
    sch_SourcePrimitiveComponent: {
      remove: async () => ({ ok: true }),
      add: async () => ({ ok: true }),
      get: async () => ({ ok: true, value: { x: 99, y: 99 } }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.readback.ok === 0 && out.readback.mismatched[0].kind === 'position',
                'rb=' + JSON.stringify(out.readback));
});

// ---- J10：projectId 哨兵 —— 无效时 abort 且不动任何图元 ----
case_('J10 projectId 哨兵失败：abort 且 removedWires/placed 都是 0', async () => {
  const eda = makeEda({
    sch_SourceDocument: {
      getPersistState: async () => ({ ok: false, error: 'PROJECT_NOT_FOUND' }),
      waitForPersistReady: async () => ({ ok: true }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(typeof out.abort === 'string' && out.abort.indexOf('projectId') >= 0
                && out.removedWires === 0 && out.placed === 0,
                'out=' + JSON.stringify({ abort: out.abort, rw: out.removedWires, placed: out.placed }));
});

// ---- J11：add 返回 null 不得算成功 ----
case_('J11 add 返回 null：计入 failed 且 placed 不增', async () => {
  const eda = makeEda({
    sch_SourcePrimitiveComponent: {
      remove: async () => ({ ok: true }),
      add: async () => null,
      get: async () => ({ ok: true, value: { x: 1, y: 2 } }),
    },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.placed === 0 && out.failed.some(f => f.step === 'add'),
                'placed=' + out.placed + ' failed=' + JSON.stringify(out.failed));
});

// ---- J12：屏障失败要记 failed ----
case_('J12 画布屏障返回 ok:false：记 barrier 类 failed', async () => {
  const eda = makeEda({
    sch_Document: { waitForAllDocsConsistent: async () => ({ ok: false }) },
  });
  const out = await runJs(eda, ARGS);
  return expect(out.failed.filter(f => f.step === 'barrier').length === 2,
                'failed=' + JSON.stringify(out.failed));
});

(async () => {
  let nOk = 0;
  for (const [name, fn] of cases) {
    let ok, msg;
    try { [ok, msg] = await fn(); }
    catch (e) { ok = false; msg = '异常 ' + (e && e.message || e); }
    if (ok) nOk++;
    console.log('  [' + (ok ? 'PASS' : 'FAIL') + '] ' + name + (ok ? '' : '  <- ' + msg));
  }
  console.log('rebuild_sch.js selftest ' + nOk + '/' + cases.length);
  process.exit(nOk === cases.length ? 0 : 1);
})();
