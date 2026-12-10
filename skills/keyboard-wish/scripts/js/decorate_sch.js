// 给原理图页加分区装饰：区块标题 + 区块边框。独立于 rebuild_sch.js 单独调用。
//
// 为什么独立成一步（实测，2026-12-05）：
//  旧图元 API（sch_PrimitiveText / sch_PrimitiveRectangle）直接改画布对象，而 rebuild_sch.js 走 Source API
//  （删/放器件、导线）。Source 写入会触发画布重建，同一脚本里先建好的矩形/文字在重建时被整体丢弃——
//  rebuild 内即时读数是「边框 6」，脚本结束后 getAll 为 0，磁盘上也没有。
//  规则：Source 写入 → waitForAllDocsConsistent → 再用旧图元 API 装饰，中间不能夹 Source 写操作。
//
// 清理策略：按内容特征识别自己的图元（标题以 ①–⑩ 开头；矩形列表全部是我们建的，图框 RECT 不在其中），
// 不依赖上次返回的 ID。每次 decorate 先清后建，天然幂等。
//
// 参数：__CLI__.args = {titles:[{text,x,y,kind}], rects:[{x,y,width,height}]}（rects 的 x,y 已是左上角）
const a = __CLI__.args;
const out = {removedTitles:0, removedRects:0, titles:0, titleFailed:[], rects:0, rectFailed:[], rectIds:[]};
const TITLE_RE = /^[①②③④⑤⑥⑦⑧⑨⑩]/;
const COLOR = "#1E6FD9";

// 清理：本脚本建的标题 + 说明文字。判据三层取并集（2026-12-09 教训）：
//  ① 颜色 == COLOR ——【主判据】创建时写入的样式，稳定且与文字内容无关
//  ② 圆圈数字开头 —— 兼容早期版本
//  ③ 内容等于本次待建清单 —— 兼容
// 为什么不能只按内容清（事故）：note 改版后旧文字内容不在新清单里 → 永远清不掉。
// 12-08 的 decorate 就这样漏了 5 条 12-05 旧 note：3 条与新 note 同坐标叠印、2 条成孤儿浮在框外，
// 回读「标题 12/12」全绿，渲染图上却是重影 + 飘字。按颜色清才能一次清干净。
// 图框自带文字不是独立 Text 图元，不会混进来（实测 17 条全是本脚本的 COLOR）。
// 清单多重集：{内容: 计划条数}（2026-12-10 独立审查 M-05）。
//  旧写法用 new Set(...) 去重算 titlesExpected，Python 侧却用未去重的 len(args["titles"]) 比对
//  mineTotal；JS 的 dup 判定又把「同一内容出现 2 次」一律当叠印。两个区块的 note 文本相同
//  （真实数据里就有：②电源 与 ③主控 的 note 都是「无」）时，装饰完全正确却判失败。
//  正确判据是【多重集相等】：每条计划文字在画布上出现的次数必须等于它在清单里出现的次数。
const planCount = {};
for (const t of (a.titles||[])) { const c = String(t.text); planCount[c] = (planCount[c]||0) + 1; }
const wanted = new Set(Object.keys(planCount));   // isMine 的兼容层仍用「内容在清单里」
const isMine = (t) => {
  const c = String(t.getState_TextColor ? t.getState_TextColor() : (t.textColor || "")).toUpperCase();
  return c === COLOR.toUpperCase() || TITLE_RE.test(String(t.content||"")) || wanted.has(String(t.content||""));
};
const allTextsBefore = await eda.sch_PrimitiveText.getAll() || [];
// 矩形归属判据：边框颜色 == COLOR（ISCH_PrimitiveRectangle.getState_Color，doc api 核过）。
//  与文字的 isMine 同构：颜色是创建时写入的样式，稳定且与位置/内容无关。
//  不用「圆圈数字」「内容在清单里」那两层 —— 矩形没有文字内容，无从判断。
const isMineRect = (r) => {
  const c = String(r.getState_Color ? r.getState_Color() : (r.color || "")).toUpperCase();
  return c === COLOR.toUpperCase();
};
const mine = allTextsBefore.filter(isMine);
const foreign = allTextsBefore.filter(t => !isMine(t)).map(t => String(t.content||"").slice(0,30));
out.textsBefore = allTextsBefore.length;
out.foreignTextsKept = foreign;   // 不是我们建的文字：保留不动，但要报出来
try {
  const ids = mine.map(t => t.primitiveId);
  if (ids.length) { await eda.sch_PrimitiveText.delete(ids); out.removedTitles = ids.length; }
} catch (e) { out.titleListErr = String(e && e.message || e).slice(0,120); }
try {
  // 矩形清理判据（2026-12-10 独立审查 M-07）：
  //  旧写法把 getAll() 的【全部】矩形一律删除、verify.rects 也数全部矩形 —— 用户自己画的矩形
  //  被静默删除且无任何报告；数量恰好抵消时计数还能「对得上」。
  //  文字清理早有 isMine 三层判据并报出 foreignTextsKept，矩形这里补齐同一套：
  //  主判据 = 边框颜色 == COLOR（创建时写入的样式，稳定且与位置无关）。
  //  接口名来自 doc api（ISCH_PrimitiveRectangle.getState_Color，2026-12-10 核过），不猜。
  const allRectsBefore = await eda.sch_PrimitiveRectangle.getAll() || [];
  const mineRects = allRectsBefore.filter(isMineRect);
  out.rectsBefore = allRectsBefore.length;
  out.foreignRectsKept = allRectsBefore.filter(r => !isMineRect(r)).map(r => {
    const c = String(r.getState_Color ? r.getState_Color() : (r.color || ""));
    return {id: String(r.primitiveId || (r.getState_PrimitiveId && r.getState_PrimitiveId()) || ""),
            color: c, x: r.getState_TopLeftX ? r.getState_TopLeftX() : r.topLeftX,
            y: r.getState_TopLeftY ? r.getState_TopLeftY() : r.topLeftY};
  });
  const rids = mineRects.map(r => r.primitiveId || (r.getState_PrimitiveId && r.getState_PrimitiveId()));
  if (rids.length) { await eda.sch_PrimitiveRectangle.delete(rids); out.removedRects = rids.length; }
} catch (e) { out.rectListErr = String(e && e.message || e).slice(0,120); }
// 屏障结果要校验（原理图编辑器未激活时返回 ok:false+timeout:false = 接口不可用，不能当通过）
try {
  const b = await eda.sch_Document.waitForAllDocsConsistent();
  if (!b || b.ok !== true) out.barrierAfterClean = b;
} catch (e) { out.barrierAfterClean = String(e && e.message || e).slice(0,120); }

// 边框。create(topLeftX, topLeftY, w, h, 圆角, 旋转, 边色, 填充, 线宽, 线型, 填充样式, 绑定页)
// 实测：y 不翻转，传入值原样成为 topLeftY；lineType 1 = 虚线（有意，与符号实线边框区分）。
for (const r of (a.rects||[])) {
  try {
    const res = await eda.sch_PrimitiveRectangle.create(r.x, r.y, r.width, r.height, 3, 0, COLOR, "none", 2, 1, "None", null);
    if (!res) { out.rectFailed.push({rect:r, error:"create returned empty"}); continue; }
    out.rects++;
    out.rectIds.push(typeof res === "string" ? res : (res.primitiveId || (res.getState_PrimitiveId && res.getState_PrimitiveId()) || String(res)));
  } catch (e) { out.rectFailed.push({rect:r, error:String(e && e.message || e).slice(0,150)}); }
}
// 标题。create(x, y, content, 旋转, 颜色, 字体, 字号, 粗, 斜, 下划线, 对齐)
// fontSize 单位与画布相同（10mil）；alignMode 3 = 左下对齐，x,y 即文字左下角。
for (const t of (a.titles||[])) {
  try {
    const isTitle = t.kind !== "note";
    const res = await eda.sch_PrimitiveText.create(t.x, t.y, t.text, 0, COLOR, null, isTitle ? 11 : 9, isTitle, false, false, 3);
    if (!res) { out.titleFailed.push({text:t.text, error:"create returned empty"}); continue; }
    out.titles++;
  } catch (e) { out.titleFailed.push({text:t.text, error:String(e && e.message || e).slice(0,150)}); }
}
try {
  const b = await eda.sch_Document.waitForAllDocsConsistent();
  if (!b || b.ok !== true) out.barrierAfterCreate = b;
} catch (e) { out.barrierAfterCreate = String(e && e.message || e).slice(0,120); }
// 落盘（2026-12-09 判别实验推翻了旧注释）：
//  旧图元 API（sch_PrimitiveText/Rectangle.create/delete）的改动走编辑器脏状态，
//  waitForPersistReady 返回 ok（pendingDocs 空）但【磁盘 md5 一字不变】，会话 --destroy 后改动丢失。
//  实测：12 标题 + 6 边框 → 屏障全 ok → md5 不变。图元写入必须显式 sch_Document.save()。
//  waitForPersistReady 只覆盖 Source 接口的写入（wire_sch 实测：187 导线 → md5 变化）。
//  ⚠ 落盘判据由调用方（decorate_sch.py）用磁盘 md5 变化核验；这里的返回值不算证据。
try {
  out.saved = await eda.sch_Document.save();
} catch (e) { out.saved = {ok:false, error:String(e && e.message || e).slice(0,120)}; }
if (a.projectId) {
  try {
    const p = await eda.sch_SourceDocument.waitForPersistReady({projectId:a.projectId, timeoutMs:60000});
    out.persist = p;   // 仅记录，不作判据
  } catch (e) { out.persist = {ok:false, error:String(e && e.message || e).slice(0,120)}; }
}
// 落稳后回读，确认真的留在画布上，且【一条不多一条不少】。
// 旧回读用 Set(content) 计数：重复文字只数 1 次 → 叠印的重影永远发现不了（恒真倾向）。
// 现在：按内容逐条计数，与计划多重集比对（2026-12-10 M-05）：
//   · n < planCount[w]  → missing（少建了）
//   · n > planCount[w]  → dup（多建了 = 叠印重影）
//   · 计划里没有的内容   → extra（孤儿）
// 这样「两个区块的 note 文本相同」是合法的（计划 2 条、画布 2 条），而 3 条仍是叠印。
const allTexts = await eda.sch_PrimitiveText.getAll() || [];
const mineAfter = allTexts.filter(isMine);
const cnt = {};
for (const t of mineAfter) { const c = String(t.getState_Content ? t.getState_Content() : (t.content||"")); cnt[c] = (cnt[c]||0) + 1; }
const missing = [], dup = [];
let matchedTotal = 0;
for (const w of wanted) {
  const n = cnt[w] || 0, wantN = planCount[w];
  matchedTotal += Math.min(n, wantN);
  if (n < wantN) missing.push({text:w, got:n, want:wantN});
  else if (n > wantN) dup.push({text:w, n, want:wantN});
}
const extra = mineAfter.map(t => String(t.getState_Content ? t.getState_Content() : (t.content||""))).filter(c => !wanted.has(c));
// 矩形回读也只数本脚本色的（M-07）：否则用户自建矩形会让计数蒙混过关
const rectsAfter = (await eda.sch_PrimitiveRectangle.getAll() || []).filter(isMineRect);
out.verify = {
  titles: matchedTotal,                            // 命中的条数（按多重集算，兼容旧打印）
  titlesExpected: (a.titles||[]).length,           // 计划总条数（不去重）
  mineTotal: mineAfter.length,                     // 本脚本颜色文字总数，必须 == titlesExpected
  missing, dup, extra,                             // 任一非空 → 失败
  rects:  rectsAfter.length,
  rectsExpected: (a.rects||[]).length,
  rectsForeignKept: out.foreignRectsKept.length,    // 报给调用方：页面上还有多少非本脚本矩形
};
return out;
