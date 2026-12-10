// decorate_sch.js 的 JS 侧自测：用假 eda 跑【真实 JS 源码】，不改 JS 一行。
//
// 为什么需要（2026-12-10 元发现）：
//   11 个 Python --selftest 全部通过，而 S-08（JS 与 Python 判据互相矛盾）逃过 ——
//   Python selftest 只能测纯函数，构造的是「JS 永远不会返回的形态」。
//   M-05 同类：JS 用 Set 去重算 titlesExpected、Python 用未去重的 len() 比对，
//   两边判据矛盾而两侧 selftest 各自全绿。
//   所以 JS 侧的判据必须用 JS 自己测。
//
// 用法：node decorate_sch_selftest.js
// 退出码：0 全通过；1 有失败。
const fs = require("fs");
const path = require("path");

const SRC = fs.readFileSync(path.join(__dirname, "decorate_sch.js"), "utf8");
const COLOR = "#1E6FD9";

function run(args, eda) {
  const body = "return (async () => {" + SRC + "})();";
  // eslint-disable-next-line no-new-func
  const fn = new Function("eda", "__CLI__", body);
  return fn(eda, { args });
}

// ---- 假图元 ----
function mkText(content, color) {
  return {
    content: content,
    textColor: color,
    primitiveId: "T-" + content + "-" + (mkText.n = (mkText.n || 0) + 1),
    getState_TextColor() { return this.textColor; },
    getState_Content() { return this.content; },
  };
}
function mkRect(id, color) {
  return {
    primitiveId: id,
    color: color,
    topLeftX: 0, topLeftY: 0,
    getState_PrimitiveId() { return this.primitiveId; },
    getState_Color() { return this.color; },
    getState_TopLeftX() { return this.topLeftX; },
    getState_TopLeftY() { return this.topLeftY; },
  };
}

// ---- 假 eda：浅合并 + 状态机 ----
// 浅合并陷阱（rebuild_sch_selftest 踩过）：Object.assign 只覆盖列出的方法，
// 没列出的仍走 base —— 场景里漏写 getAll 会让循环一次都不进，表现为「假通过」。
function makeEda(opts) {
  opts = opts || {};
  const texts = (opts.texts || []).slice();
  const rects = (opts.rects || []).slice();
  const st = {texts: texts, rects: rects, deletedTexts: [], deletedRects: [],
              created: [], saved: null, persist: null, barrier: opts.barrier || {ok: true},
              barrierSeq: opts.barrierSeq || null,
              barrierCall: 0,
              saveRet: opts.saveRet !== undefined ? opts.saveRet : true,
              createTextFails: opts.createTextFails || [],
              createTextFailAt: opts.createTextFailAt || [],
              textCreateSeq: 0,
              createRectFails: opts.createRectFails || []};

  const base = {
    sch_PrimitiveText: {
      getAll: async () => st.texts.slice(),
      delete: async (ids) => {
        const arr = Array.isArray(ids) ? ids : [ids];
        st.deletedTexts.push(...arr);
        st.texts = st.texts.filter(t => !arr.includes(t.primitiveId));
        return true;
      },
      create: async (x, y, content, rot, color, font, size, bold) => {
        // 两种失败开关：按内容（includes，命中所有同内容）或按 create 序号（精确某一次）
        if (st.createTextFails.includes(content)) return null;
        if (st.createTextFailAt.includes(st.textCreateSeq)) { st.textCreateSeq++; return null; }
        st.textCreateSeq++;
        const t = mkText(content, color);
        t.size = size; t.bold = bold;
        st.texts.push(t);
        st.created.push({kind: "text", content: content, size: size, bold: bold});
        return t;
      },
    },
    sch_PrimitiveRectangle: {
      getAll: async () => st.rects.slice(),
      delete: async (ids) => {
        const arr = Array.isArray(ids) ? ids : [ids];
        st.deletedRects.push(...arr);
        st.rects = st.rects.filter(r => !arr.includes(r.primitiveId));
        return true;
      },
      create: async (x, y, w, h, radius, rot, color) => {
        if (st.createRectFails.length && st.createRectFails[0] === st.created.length) return null;
        const r = mkRect("R-" + (st.rects.length + 1), color);
        st.rects.push(r);
        st.created.push({kind: "rect", color: color});
        return r;
      },
    },
    sch_Document: {
      waitForAllDocsConsistent: async () => {
        if (st.barrierSeq) {
          const r = st.barrierSeq[st.barrierCall] || st.barrierSeq[st.barrierSeq.length - 1];
          st.barrierCall++;
          return r;
        }
        return st.barrier;
      },
      save: async () => { st.saved = true; return st.saveRet; },
    },
    sch_SourceDocument: {
      waitForPersistReady: async () => { st.persist = {ok: true}; return st.persist; },
    },
  };
  return {eda: base, st: st};
}

// ---- 用例登记 ----
const cases = [];
function addCase(name, fn) { cases.push({name: name, fn: fn}); }

const TITLES_4 = [
  {text: "① USB", x: 10, y: 20, kind: "title"},
  {text: "无", x: 10, y: 10, kind: "note"},
  {text: "② 电源", x: 50, y: 20, kind: "title"},
  {text: "无", x: 50, y: 10, kind: "note"},
];
const RECTS_1 = [{x: 0, y: 100, width: 200, height: 80}];

addCase("DJ1 正常路径：建 4 标题 1 边框，回读 4/4 无缺无重", async () => {
  const {eda, st} = makeEda({});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v = out.verify || {};
  if (out.titles !== 4) return "titles=%s（应 4）" % out.titles;
  if (out.rects !== 1) return "rects=%s（应 1）" % out.rects;
  if (v.mineTotal !== 4) return "mineTotal=%s（应 4）" % v.mineTotal;
  if (v.titlesExpected !== 4) return "titlesExpected=%s（应 4，未去重）" % v.titlesExpected;
  if ((v.missing || []).length || (v.dup || []).length || (v.extra || []).length)
    return "missing=%s dup=%s extra=%s" % (v.missing, v.dup, v.extra);
  if (st.saved !== true) return "saved=%s" % st.saved;
  return null;
});

addCase("DJ2 M-05：计划 2 条「无」画布 2 条 → 不报 dup（旧 Set 判据会误报）", async () => {
  const {eda} = makeEda({});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v = out.verify || {};
  if ((v.dup || []).length) return "合法数据被报 dup：%s" % JSON.stringify(v.dup);
  if ((v.missing || []).length) return "合法数据被报 missing：%s" % JSON.stringify(v.missing);
  return null;
});

addCase("DJ3 M-05：计划 2 条但画布只有 1 条 → missing 带 got/want", async () => {
  // 夹具必须精确让【第一条】「无」建失败、第二条成功 —— createTextFails 用 includes 匹配，
  // 两条「无」会一起失败（got=0），测不到「少建一半」这个形态。
  // 所以改用「只让第 2 次 create 失败」的序号式开关（TITLES_4 的第 2 条就是第一条「无」）。
  const {eda} = makeEda({createTextFailAt: [1]});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v = out.verify || {};
  const m = (v.missing || []).filter(x => x.text === "无");
  if (m.length !== 1) return "missing=" + JSON.stringify(v.missing) + "（应恰 1 条「无」）";
  if (m[0].want !== 2) return "want=" + m[0].want + "（应 2）";
  if (m[0].got !== 1) return "got=" + m[0].got + "（应 1）";
  return null;
});

addCase("DJ3b M-05：计划 2 条画布 0 条 → missing got=0", async () => {
  const {eda} = makeEda({createTextFails: ["无"]});   // 两条「无」都建失败
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v = out.verify || {};
  const m = (v.missing || []).filter(x => x.text === "无");
  if (m.length !== 1) return "missing=" + JSON.stringify(v.missing);
  if (m[0].got !== 0) return "got=" + m[0].got + "（应 0）";
  if (m[0].want !== 2) return "want=" + m[0].want + "（应 2）";
  return null;
});

addCase("DJ4 M-05：预置 3 条本脚本色「无」被清干净后重建 2 条 → 不报 dup", async () => {
  // 【用例名必须与实际测的一致】这条验的不是 dup 判据，而是「清理没漏」：
  // 预置 3 条本脚本色「无」，run 后必须被清干净并重建 2 条 —— 若清理漏了就会 dup。
  //
  // ⚠ dup 判据（got > want）本身在 JS 侧【构造不出独立场景】：
  //   isMine 三层判据（颜色/圆圈数字/内容在清单）任一命中就会被清掉重建，
  //   三层全不命中则它是 foreign、不进 mineAfter、不参与 dup 计数。
  //   所以「清不掉的多余本脚本色文字」在真实流程里不存在。
  //   dup 判据的覆盖责任在 Python 侧 verify_texts_py 的 M-05 用例（那里能直接构造画布）。
  const pre = [mkText("① USB", COLOR), mkText("② 电源", COLOR),
               mkText("无", COLOR), mkText("无", COLOR), mkText("无", COLOR)];
  const {eda} = makeEda({texts: pre});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v = out.verify || {};
  if ((v.dup || []).length) return "清后重建仍报 dup：" + JSON.stringify(v.dup);
  if (v.mineTotal !== 4) return "mineTotal=" + v.mineTotal + "（应 4）";
  if (out.removedTitles !== 5) return "removedTitles=" + out.removedTitles + "（应清掉预置的 5 条）";
  return null;
});

addCase("DJ5 预置本脚本色孤儿文字：被清掉，不报 extra", async () => {
  // 「孤儿文字」是本脚本色（isMine 第一层命中）但不在清单里 —— 上一轮装饰留下的残渣。
  // 必须被清掉；清不掉才会进 extra。这条钉住「按颜色清」这条主判据。
  const pre = [mkText("孤儿文字", COLOR)];
  const {eda, st} = makeEda({texts: pre});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v = out.verify || {};
  if ((v.extra || []).length) return "本脚本色孤儿没被清掉：" + JSON.stringify(v.extra);
  if (out.removedTitles !== 1) return "removedTitles=" + out.removedTitles + "（应 1）";
  if (st.texts.some(t => t.content === "孤儿文字")) return "画布上还留着孤儿文字";
  return null;
});

addCase("DJ6 M-07：用户自建矩形不被删，且报进 foreignRectsKept", async () => {
  const userRect = mkRect("USER-1", "#FF0000");
  const mineRect = mkRect("MINE-1", COLOR);
  const {eda, st} = makeEda({rects: [userRect, mineRect]});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  if (st.deletedRects.includes("USER-1")) return "用户矩形被删了（旧写法就是这样）";
  if (!st.deletedRects.includes("MINE-1")) return "本脚本色矩形没被清：%s" % JSON.stringify(st.deletedRects);
  const kept = out.foreignRectsKept || [];
  if (kept.length !== 1 || kept[0].id !== "USER-1") return "foreignRectsKept=%s" % JSON.stringify(kept);
  if (out.removedRects !== 1) return "removedRects=%s（应 1）" % out.removedRects;
  return null;
});

addCase("DJ7 M-07：回读只数本脚本色矩形（外来矩形不让计数蒙混过关）", async () => {
  const userRect = mkRect("USER-1", "#FF0000");
  const {eda} = makeEda({rects: [userRect]});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v = out.verify || {};
  // 计划 1 个边框，本脚本色回读应是 1；外来那个不算
  if (v.rects !== 1) return "rects=%s（应 1，外来矩形不该算进来）" % v.rects;
  if (v.rectsExpected !== 1) return "rectsExpected=%s" % v.rectsExpected;
  if (v.rectsForeignKept !== 1) return "rectsForeignKept=%s（应 1）" % v.rectsForeignKept;
  return null;
});

addCase("DJ8 M-07 边界：外来矩形数量恰好抵消时也不误判", async () => {
  // 计划 2 个边框；预置 1 个本脚本色 + 1 个外来
  const {eda} = makeEda({rects: [mkRect("MINE-1", COLOR), mkRect("USER-1", "#00FF00")]});
  const out = await run({titles: TITLES_4, rects: [RECTS_1[0], {x: 0, y: 200, width: 100, height: 50}]}, eda);
  const v = out.verify || {};
  if (v.rects !== 2) return "rects=%s（应 2）" % v.rects;
  if (v.rectsExpected !== 2) return "rectsExpected=%s" % v.rectsExpected;
  return null;
});

addCase("DJ9 外来文字保留并报出 foreignTextsKept", async () => {
  const foreign = mkText("用户自己写的字", "#FF0000");
  const {eda, st} = makeEda({texts: [foreign]});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const kept = out.foreignTextsKept || [];
  if (kept.length !== 1 || kept[0] !== "用户自己写的字") return "foreignTextsKept=%s" % JSON.stringify(kept);
  if (st.deletedTexts.includes(foreign.primitiveId)) return "外来文字被删了";
  return null;
});

addCase("DJ10 M-04：kind 决定字号（title=11 粗体，note=9 常规）", async () => {
  const {eda, st} = makeEda({});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const byText = {};
  for (const c of st.created) { if (c.kind === "text") (byText[c.content] = byText[c.content] || []).push(c); }
  const t = byText["① USB"] || [];
  const n = byText["无"] || [];
  if (!t.length || t[0].size !== 11 || t[0].bold !== true) return "title 字号=%s bold=%s" % (t[0] && t[0].size, t[0] && t[0].bold);
  if (!n.length || n[0].size !== 9 || n[0].bold !== false) return "note 字号=%s bold=%s" % (n[0] && n[0].size, n[0] && n[0].bold);
  return null;
});

addCase("DJ11 标题 create 返回空 → titleFailed 记一条", async () => {
  const {eda} = makeEda({createTextFails: ["② 电源"]});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const f = out.titleFailed || [];
  if (f.length !== 1 || f[0].text !== "② 电源") return "titleFailed=%s" % JSON.stringify(f);
  if (out.titles !== 3) return "titles=%s（应 3）" % out.titles;
  return null;
});

addCase("DJ12 边框 create 返回空 → rectFailed 记一条", async () => {
  const {eda} = makeEda({createRectFails: [0]});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const f = out.rectFailed || [];
  if (f.length !== 1) return "rectFailed=%s" % JSON.stringify(f);
  if (out.rects !== 0) return "rects=%s（应 0）" % out.rects;
  return null;
});

addCase("DJ13 清理后屏障不 ok → barrierAfterClean 有值", async () => {
  const {eda} = makeEda({barrier: {ok: false, timeout: false}});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  if (!out.barrierAfterClean) return "barrierAfterClean 应有值（接口不可用不能当通过）";
  return null;
});

addCase("DJ17 建完后屏障不 ok → barrierAfterCreate 有值", async () => {
  // 两次 waitForAllDocsConsistent（清理后 / 建完后）要分别钉住：
  // MJS8 改 barrierAfterClean 那行、MJS8b 改 barrierAfterCreate 那行，各验各的。
  // 首版只有 DJ13（barrierAfterClean），MJS8b 就无处可验 —— 构造错。
  const {eda} = makeEda({barrierSeq: [{ok: true}, {ok: false, timeout: false}]});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  if (out.barrierAfterClean) return "barrierAfterClean 不该有值（第一次屏障是 ok）";
  if (!out.barrierAfterCreate) return "barrierAfterCreate 应有值（第二次屏障不 ok 不能当通过）";
  return null;
});

addCase("DJ14 save() 失败 → saved 带 ok:false", async () => {
  const {eda} = makeEda({saveRet: {ok: false, error: "磁盘满"}});
  const out = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  if (!out.saved || out.saved.ok !== false) return "saved=%s" % JSON.stringify(out.saved);
  return null;
});

addCase("DJ15 清空后重建幂等：跑两次结果一致", async () => {
  const {eda} = makeEda({});
  const out1 = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const out2 = await run({titles: TITLES_4, rects: RECTS_1}, eda);
  const v1 = out1.verify || {}, v2 = out2.verify || {};
  if (v1.mineTotal !== v2.mineTotal) return "两次 mineTotal 不一致：%s vs %s" % (v1.mineTotal, v2.mineTotal);
  if (v2.mineTotal !== 4) return "第二次 mineTotal=%s（应 4，幂等）" % v2.mineTotal;
  if (out2.removedTitles !== 4) return "第二次 removedTitles=%s（应清掉第一次建的 4 条）" % out2.removedTitles;
  return null;
});

addCase("DJ16 空清单：不崩，计数全 0", async () => {
  const {eda} = makeEda({});
  const out = await run({titles: [], rects: []}, eda);
  const v = out.verify || {};
  if (v.mineTotal !== 0 || v.titlesExpected !== 0) return "mineTotal=%s titlesExpected=%s" % (v.mineTotal, v.titlesExpected);
  if (v.rects !== 0 || v.rectsExpected !== 0) return "rects=%s rectsExpected=%s" % (v.rects, v.rectsExpected);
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
  console.log("decorate_sch.js selftest " + nOk + "/" + cases.length);
  process.exit(nOk === cases.length ? 0 : 1);
})();
