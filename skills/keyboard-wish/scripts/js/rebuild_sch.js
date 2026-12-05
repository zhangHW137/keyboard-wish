// 重建原理图页：清空导线与器件（保留图框）→ 按放置清单重放 → 写区块标题。
// 用途：分区布局调整 / 器件被 update 变成空壳后的完整重放。
// 为什么不「移动」：sch_SourcePrimitiveComponent.update({primitiveId,x,y}) 返回 ok:true，
// 但会把 component.uuid / footprint.uuid 清空，所有属性丢失，DRC 报 MISSDEVICE / MISSFOOTPRINT。
// 参数：__CLI__.args = {projectId, schematicName, pageName, items:[...], titles:[{text,x,y}]}
const a = __CLI__.args;
const id = {projectId:a.projectId, schematicName:a.schematicName, pageName:a.pageName};
const out = {removedWires:0, removedParts:0, placed:0, failed:[], titles:0, titleFailed:[]};

// 1) 导线
const ws = await eda.sch_PrimitiveWire.getAll();
for (const w of (ws||[])) {
  try { await eda.sch_SourcePrimitiveWire.remove({...id, primitiveId:w.primitiveId}); out.removedWires++; } catch (e) {}
}
// 2) 器件（componentType === "part"；图框 "sheet" 保留）
const comps = await eda.sch_PrimitiveComponent.getAll();
for (const c of (comps||[])) {
  if (c.componentType !== "part") continue;
  try { await eda.sch_SourcePrimitiveComponent.remove({...id, primitiveId:c.primitiveId}); out.removedParts++; }
  catch (e) { out.failed.push({step:"remove", designator:c.designator, error:String(e && e.message || e).slice(0,150)}); }
}
// 等画布落稳再重放，避免删除尚未生效就放置导致 designator 冲突
try { await eda.sch_Document.waitForAllDocsConsistent(); } catch (e) {}

// 3) 重放
for (const it of a.items) {
  try {
    const r = await eda.sch_SourcePrimitiveComponent.add({...id, libraryUuid:it.libraryUuid, name:it.name, x:it.x, y:it.y, designator:it.designator});
    if (!r || r.ok === false) out.failed.push({step:"add", designator:it.designator, error:JSON.stringify(r && r.error).slice(0,150)});
    else out.placed++;
  } catch (e) { out.failed.push({step:"add", designator:it.designator, error:String(e && e.message || e).slice(0,150)}); }
}
// 4) 区块标题
for (const t of (a.titles||[])) {
  try {
    const r = await eda.sch_SourcePrimitiveText.add({...id, text:t.text, x:t.x, y:t.y, rotation:0});
    if (!r || r.ok === false) out.titleFailed.push({text:t.text, error:JSON.stringify(r && r.error).slice(0,150)});
    else out.titles++;
  } catch (e) { out.titleFailed.push({text:t.text, error:String(e && e.message || e).slice(0,150)}); }
}
try { await eda.sch_Document.waitForAllDocsConsistent(); } catch (e) {}
return out;
