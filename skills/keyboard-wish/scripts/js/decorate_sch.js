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

// 清理：圆圈数字开头的标题 + 内容与本次待建清单相同的说明文字（note 不带圆圈数字，只能按内容识别）
const wanted = new Set((a.titles||[]).map(t => String(t.text)));
const isMine = (t) => TITLE_RE.test(String(t.content||"")) || wanted.has(String(t.content||""));
try {
  const mine = (await eda.sch_PrimitiveText.getAll() || []).filter(isMine).map(t => t.primitiveId);
  if (mine.length) { await eda.sch_PrimitiveText.delete(mine); out.removedTitles = mine.length; }
} catch (e) { out.titleListErr = String(e && e.message || e).slice(0,120); }
try {
  const rids = (await eda.sch_PrimitiveRectangle.getAll() || []).map(r => r.primitiveId);
  if (rids.length) { await eda.sch_PrimitiveRectangle.delete(rids); out.removedRects = rids.length; }
} catch (e) { out.rectListErr = String(e && e.message || e).slice(0,120); }
try { await eda.sch_Document.waitForAllDocsConsistent(); } catch (e) {}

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
try { await eda.sch_Document.waitForAllDocsConsistent(); } catch (e) {}
// 落稳后回读，确认真的留在画布上。
// 回读按「内容精确匹配」：说明文字（note）不以圆圈数字开头，用 TITLE_RE 数会漏掉它们
//（第一版就因此把 12 条误报成 6 条）。
const allTexts = await eda.sch_PrimitiveText.getAll() || [];
const found = new Set(allTexts.map(t => String(t.content||"")).filter(c => wanted.has(c)));
out.verify = {
  titles: found.size,
  titlesExpected: wanted.size,
  rects:  (await eda.sch_PrimitiveRectangle.getAll() || []).length,
  rectsExpected: (a.rects||[]).length,
};
return out;
