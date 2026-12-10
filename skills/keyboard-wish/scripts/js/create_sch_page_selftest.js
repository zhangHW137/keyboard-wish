// create_sch_page.py 内嵌 JS 的 JS 侧自测：用假 eda 跑【真实 JS 源码】，不改 JS 一行。
//
// 为什么需要（2026-12-10 #59）：
//   M-15 幂等分支只看全工程同名页、不看 schematicName —— 另一张原理图里有同名页时
//   会返回一个属于别张原理图的 uuid。L-07 大小写策略与 ensure_sch_active 相反。
//   这两处都在 JS 里，Python selftest 测不到；JS 侧判据必须用 JS 自己测
//   （元发现：S-08 就是 JS 与 Python 判据矛盾而两侧各自全绿）。
//
// 用法：node create_sch_page_selftest.js
// 退出码：0 全通过；1 有失败。
const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");

// JS 源码内嵌在 .py 的 JS = r"""...""" 里，先抽出来
const PY = fs.readFileSync(path.join(__dirname, "..", "create_sch_page.py"), "utf8");
const m = PY.match(/JS = r"""([\s\S]*?)"""/);
if (!m) { console.error("抽不出 JS 源码（锚点 JS = r\"\"\"...\"\"\" 没命中）"); process.exit(2); }
const SRC = m[1];

function run(args, eda) {
  const body = "return (async () => {" + SRC + "})();";
  // eslint-disable-next-line no-new-func
  const fn = new Function("eda", "__CLI__", body);
  return fn(eda, { args });
}

// ---- 假 eda ----
// schematics: [{uuid, name}]
// pages: [{uuid, name, schematicUuid}]  —— 清单项本身【没有】schematicUuid，
//        真实接口里要靠 getSchematicPageInfo 才知道（这正是 M-15 的坑）
// infoByUuid: {uuid: {name, schematicUuid}}；缺省按 pages 推
// renameTo: 改名后页名变成什么（模拟 EDA 归一化成小写）
// renameRet: modifySchematicPageName 的返回值
function makeEda(opts) {
  const o = opts || {};
  const schematics = o.schematics || [{ uuid: "SCH1", name: "Schematic1" }];
  const pages = (o.pages || []).map(p => Object.assign({}, p));
  const infoByUuid = o.infoByUuid || {};
  const st = { created: [], renamed: [], seq: 0 };

  const infoOf = (uuid) => {
    if (infoByUuid[uuid]) return infoByUuid[uuid];
    const p = pages.find(x => x.uuid === uuid);
    return p ? { uuid: p.uuid, name: p.name, schematicUuid: p.schematicUuid } : null;
  };

  const eda = {
    dmt_Project: {
      waitForReady: async () => true,
    },
    dmt_Schematic: {
      getAllSchematicPagesInfo: async () => pages.map(p => ({ uuid: p.uuid, name: p.name })),
      getAllSchematicsInfo: async () => schematics.map(s => ({ uuid: s.uuid, name: s.name })),
      getSchematicPageInfo: async (uuid) => {
        if (o.infoThrows) throw new Error("info boom");
        return infoOf(uuid);
      },
      createSchematicPage: async (schUuid) => {
        if (o.createFails) return undefined;
        st.seq += 1;
        const uuid = "NEW" + st.seq;
        pages.push({ uuid: uuid, name: "", schematicUuid: schUuid });
        st.created.push(uuid);
        return uuid;
      },
      modifySchematicPageName: async (uuid, name) => {
        st.renamed.push({ uuid: uuid, name: name });
        const ret = o.renameRet === undefined ? true : o.renameRet;
        // 返回 false 表示改名【没生效】—— 真实 EDA 此时页名不变。
        // 夹具必须照此建模，否则回读会「成功」而 verified 恒 true，
        // 用例就测不出「重试」这条路径（CP7/CP12 会变成恒真）。
        if (ret === false) return ret;
        const p = pages.find(x => x.uuid === uuid);
        if (p) p.name = (o.renameTo !== undefined ? o.renameTo : name);
        if (o.infoByUuid) {
          // 改名后 info 也要跟着变
          infoByUuid[uuid] = { uuid: uuid, name: p ? p.name : name, schematicUuid: p ? p.schematicUuid : null };
        }
        return ret;
      },
    },
  };
  return { eda, st, pages };
}

const cases = [];
function addCase(name, fn) { cases.push({ name, fn }); }

// ---- CP1：正常新建 ----
addCase("CP1 目标原理图没有同名页 → 建页并改名，verified+caseExact", async () => {
  const { eda, st } = makeEda({ pages: [{ uuid: "P1", name: "P1", schematicUuid: "SCH1" }] });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (out.existed) return "不该判已存在";
  if (!out.verified) return "verified=" + out.verified;
  if (!out.caseExact) return "caseExact=" + out.caseExact + "（回读 " + out.name + "）";
  if (st.created.length !== 1) return "created=" + JSON.stringify(st.created);
  return null;
});

// ---- CP2：幂等命中（本原理图内同名页）----
addCase("CP2 本原理图已有同名页 → existed，不建不改", async () => {
  const { eda, st } = makeEda({ pages: [
    { uuid: "P1", name: "P1", schematicUuid: "SCH1" },
    { uuid: "PX", name: "P2", schematicUuid: "SCH1" },
  ] });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (!out.existed) return "应判已存在";
  if (out.uuid !== "PX") return "uuid=" + out.uuid;
  if (!out.verified || !out.caseExact) return "verified=" + out.verified + " caseExact=" + out.caseExact;
  if (st.created.length !== 0) return "不该建页，实际 created=" + JSON.stringify(st.created);
  if (st.renamed.length !== 0) return "不该改名，实际 renamed=" + JSON.stringify(st.renamed);
  return null;
});

// ---- CP3：M-15 核心 —— 同名页只在【别张原理图】里 ----
addCase("CP3 M-15 同名页只在别张原理图 → 不当命中，另建新页", async () => {
  const { eda, st } = makeEda({
    schematics: [{ uuid: "SCH1", name: "Schematic1" }, { uuid: "SCH2", name: "Schematic2" }],
    pages: [
      { uuid: "P1", name: "P1", schematicUuid: "SCH1" },
      { uuid: "OTHER", name: "P2", schematicUuid: "SCH2" },   // 别张原理图的 P2
    ],
  });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (out.existed) return "M-15 未修：把别张原理图的同名页当成了命中";
  if (out.uuid === "OTHER") return "M-15 未修：返回了别张原理图的 uuid";
  if (!out.sameNameInOtherSchematic || out.sameNameInOtherSchematic.length !== 1) {
    return "sameNameInOtherSchematic=" + JSON.stringify(out.sameNameInOtherSchematic);
  }
  if (out.sameNameInOtherSchematic[0].uuid !== "OTHER") return "排除记录里的 uuid 不对";
  if (st.created.length !== 1) return "应在目标原理图新建一页，created=" + JSON.stringify(st.created);
  return null;
});

// ---- CP4：M-15 反向 —— 两张原理图都有同名页，要选目标那张 ----
addCase("CP4 两张原理图都有同名页 → 命中目标原理图那页", async () => {
  const { eda, st } = makeEda({
    schematics: [{ uuid: "SCH1", name: "Schematic1" }, { uuid: "SCH2", name: "Schematic2" }],
    pages: [
      { uuid: "OTHER", name: "P2", schematicUuid: "SCH2" },
      { uuid: "MINE", name: "P2", schematicUuid: "SCH1" },
    ],
  });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (!out.existed) return "应判已存在";
  if (out.uuid !== "MINE") return "uuid=" + out.uuid + "（应 MINE）";
  if (st.created.length !== 0) return "不该建页";
  return null;
});

// ---- CP5：L-07 —— EDA 把页名归一化成小写 ----
addCase("CP5 L-07 改名被归一化成小写 → verified 但 caseExact=false", async () => {
  const { eda } = makeEda({ pages: [{ uuid: "P1", name: "P1", schematicUuid: "SCH1" }], renameTo: "p2" });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (!out.verified) return "verified=" + out.verified + "（小写仍应算名字对）";
  if (out.caseExact) return "L-07 未修：大小写不一致却报 caseExact=true";
  return null;
});

// ---- CP6：L-07 幂等分支 —— 已有页名大小写不同 ----
addCase("CP6 L-07 幂等命中但大小写不同 → caseExact=false", async () => {
  const { eda } = makeEda({ pages: [{ uuid: "PX", name: "p2", schematicUuid: "SCH1" }] });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (!out.existed) return "大小写不敏感比较应命中";
  if (out.caseExact) return "L-07 未修：p2 vs P2 却报 caseExact=true";
  return null;
});

// ---- CP7：改名重试到成功 ----
addCase("CP7 第一次改名没生效、第二次生效 → verified", async () => {
  const { eda, st } = makeEda({ pages: [{ uuid: "P1", name: "P1", schematicUuid: "SCH1" }] });
  // 让第一次 modifySchematicPageName 返回 false 且不改名
  let first = true;
  const orig = eda.dmt_Schematic.modifySchematicPageName;
  eda.dmt_Schematic.modifySchematicPageName = async (uuid, name) => {
    if (first) { first = false; return false; }
    return orig(uuid, name);
  };
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (!out.verified) return "verified=" + out.verified;
  if ((out.renameAttempts || []).length < 2) return "attempts=" + JSON.stringify(out.renameAttempts);
  if (out.renameAttempts[0].verified) return "第一次就 verified，与夹具不符";
  return null;
});

// ---- CP8：建页返回空 ----
addCase("CP8 createSchematicPage 返回空 → 报 error 不崩", async () => {
  const { eda } = makeEda({ pages: [{ uuid: "P1", name: "P1", schematicUuid: "SCH1" }], createFails: true });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  if (!out.error) return "应报 error，实际 " + JSON.stringify(out).slice(0, 200);
  if (out.error.indexOf("建页失败") < 0) return "error=" + out.error;
  return null;
});

// ---- CP9：目标原理图不存在 ----
addCase("CP9 --schematic 指定的原理图不存在 → 报 error", async () => {
  const { eda } = makeEda({ schematics: [{ uuid: "SCH1", name: "Schematic1" }], pages: [] });
  const out = await run({ name: "P2", schematicName: "不存在", tries: 3 }, eda);
  if (!out.error) return "应报 error";
  if (out.error.indexOf("找不到原理图") < 0) return "error=" + out.error;
  return null;
});

// ---- CP10：不给 --schematic 用第一张 ----
addCase("CP10 不给 --schematic → 取第一张原理图", async () => {
  const { eda } = makeEda({
    schematics: [{ uuid: "SCH1", name: "Schematic1" }, { uuid: "SCH2", name: "Schematic2" }],
    pages: [{ uuid: "P1", name: "P1", schematicUuid: "SCH1" }],
  });
  const out = await run({ name: "P2", tries: 3 }, eda);
  if (out.schematicUuid !== "SCH1") return "schematicUuid=" + out.schematicUuid;
  if (!out.verified) return "verified=" + out.verified;
  return null;
});

// ---- CP11：getSchematicPageInfo 抛异常时不误判成「别张原理图」 ----
addCase("CP11 getSchematicPageInfo 抛异常 → 不当命中、也不误排除（有 steps 记录）", async () => {
  const { eda, st } = makeEda({
    pages: [{ uuid: "PX", name: "P2", schematicUuid: "SCH1" }],
    infoThrows: true,
  });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 3 }, eda);
  // info 读不到 → owner 为 null → 不排除 → 当命中；但 verified 因 info 为 null 而 false
  if (!out.existed) return "info 读不到时不该排除（owner 未知不等于属于别张）";
  if (out.verified) return "info 为 null 时 verified 应为 false";
  if (!(out.steps || []).some(s => s.step === "getSchematicPageInfo")) {
    return "应记录 getSchematicPageInfo 的错误，steps=" + JSON.stringify(out.steps);
  }
  if (st.created.length !== 0) return "不该建页";
  return null;
});

// ---- CP12：--tries 传给 JS（Python 侧已拦 <1，这里只核 JS 收到的是原值）----
addCase("CP12 tries=1 → 最多改名 1 次", async () => {
  const { eda, st } = makeEda({ pages: [{ uuid: "P1", name: "P1", schematicUuid: "SCH1" }], renameRet: false });
  const out = await run({ name: "P2", schematicName: "Schematic1", tries: 1 }, eda);
  if (st.renamed.length !== 1) return "改名次数=" + st.renamed.length + "（tries=1 应只 1 次）";
  if ((out.renameAttempts || []).length !== 1) return "attempts=" + JSON.stringify(out.renameAttempts);
  if (out.verified) return "renameRet=false 时不该 verified";
  return null;
});

// ---- 执行 ----
(async () => {
  let nOk = 0;
  for (const c of cases) {
    let why = null;
    try { why = await c.fn(); } catch (e) { why = "异常 " + (e && e.message || e); }
    const ok = why === null;
    if (ok) nOk++;
    console.log("  [" + (ok ? "PASS" : "FAIL") + "] " + c.name + (ok ? "" : "  <- " + why));
  }
  console.log("create_sch_page.js selftest " + nOk + "/" + cases.length);
  process.exit(nOk === cases.length ? 0 : 1);
})();
