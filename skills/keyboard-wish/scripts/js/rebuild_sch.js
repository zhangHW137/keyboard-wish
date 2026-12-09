// 重建原理图页（只做 Source 操作）：清空导线与器件（保留图框）→ 按放置清单重放 → 等落盘。
// 用途：分区布局调整 / 器件被 update 变成空壳后的完整重放。
// 为什么不「移动」：sch_SourcePrimitiveComponent.update({primitiveId,x,y}) 返回 ok:true，
// 但会把 component.uuid / footprint.uuid 清空，所有属性丢失，DRC 报 MISSDEVICE / MISSFOOTPRINT。
//
// 本脚本【不碰】区块标题与边框：那两样要用旧图元 API 带样式创建，且不能与 Source 写入同脚本
// （Source 写入触发画布重建会把旧图元 API 建的对象整体丢弃）。顺序：
//   rebuild_sch.js → wire_sch → decorate_sch.js（标题+边框）
// 参数：__CLI__.args = {projectId, schematicName, pageName, items:[...]}
//
// 时序屏障各管一段（2026-12-09 教训 + 判别实验，按【接口类型】区分）：
//  waitForAllDocsConsistent  画布与源数据一致 —— 不保证磁盘；原理图编辑器未激活时返回 ok:false+timeout:false（不可用）
//  本脚本全部写入走 Source 接口（sch_SourcePrimitive*.remove/add）：
//    → waitForPersistReady({projectId}) 足以落盘（实测：wire_sch 187 导线，persist ok 后磁盘 md5 变化）
//  ⚠ 旧图元 API（sch_Primitive*.create / setState_* / delete）的写入相反：
//    waitForPersistReady 返回 ok（pendingDocs 空）但磁盘 md5 一字不变，--destroy 后丢失；必须 sch_Document.save()
//    （实测：setState_AddIntoBom ×2、decorate 12 标题 + 6 边框，save 后 1s 内 md5 变化）。
//    详见 decorate_sch.py / set_bom_flag.py。
//  旧注释「save() headless 下可能返回 true 但未落盘」是反的：对图元写入 save() 才是落盘动作；无脏改动时 save 不重写文件。
// 以前两处屏障都包在 try{}catch{} 里且不看返回值：清空写入留在内存，会话 --destroy 时被丢弃，
// 表现为「清除导线 176 / 清除器件 64」但下次打开原图仍在。
const a = __CLI__.args;
const id = {projectId:a.projectId, schematicName:a.schematicName, pageName:a.pageName};
const out = {removedWires:0, removedParts:0, placed:0, failed:[], barriers:{}};
const msg = e => String(e && e.message || e).slice(0,200);

// 0) projectId 哨兵：清任何东西之前先证明这个 projectId 在本会话有效。
//    事故：工作副本路径派生出新的 projectId，清空用的是图元读接口（不需要 projectId）→ 成功；
//    放置用 Source 接口 → 69/69 PROJECT_NOT_FOUND。结果是「清空成功、放置全败」。
//    getPersistState 是只读快照，工程不存在时返回 ok:false，适合当哨兵。
try {
  const ps = await eda.sch_SourceDocument.getPersistState({projectId:a.projectId});
  if (!ps || ps.ok === false) {
    out.abort = "projectId 无效（工程不存在或未打开）：" + JSON.stringify(ps && ps.error).slice(0,150);
    return out;
  }
} catch (e) { out.abort = "projectId 哨兵异常：" + msg(e); return out; }

// 1) 导线（不吞错：removedWires 必须是真实成功数）
const ws = await eda.sch_PrimitiveWire.getAll();
for (const w of (ws||[])) {
  try {
    const r = await eda.sch_SourcePrimitiveWire.remove({...id, primitiveId:w.primitiveId});
    if (r && r.ok === false) out.failed.push({step:"removeWire", error:JSON.stringify(r.error).slice(0,150)});
    else out.removedWires++;
  } catch (e) { out.failed.push({step:"removeWire", error:msg(e)}); }
}
// 2) 器件（componentType === "part"；图框 "sheet" 保留）
const comps = await eda.sch_PrimitiveComponent.getAll();
for (const c of (comps||[])) {
  if (c.componentType !== "part") continue;
  try {
    const r = await eda.sch_SourcePrimitiveComponent.remove({...id, primitiveId:c.primitiveId});
    if (r && r.ok === false) out.failed.push({step:"remove", designator:c.designator, error:JSON.stringify(r.error).slice(0,150)});
    else out.removedParts++;
  }
  catch (e) { out.failed.push({step:"remove", designator:c.designator, error:msg(e)}); }
}
// 等画布落稳再重放，避免删除尚未生效就放置导致 designator 冲突。屏障结果要记录并校验。
try {
  const b = await eda.sch_Document.waitForAllDocsConsistent();
  out.barriers.afterRemove = b;
  if (!b || b.ok !== true) out.failed.push({step:"barrier", where:"afterRemove", error:JSON.stringify(b).slice(0,150)});
} catch (e) { out.failed.push({step:"barrier", where:"afterRemove", error:msg(e)}); }

// 3) 重放
for (const it of a.items) {
  try {
    const r = await eda.sch_SourcePrimitiveComponent.add({...id, libraryUuid:it.libraryUuid, name:it.name, x:it.x, y:it.y, designator:it.designator});
    if (!r || r.ok === false) out.failed.push({step:"add", designator:it.designator, error:JSON.stringify(r && r.error).slice(0,150)});
    else out.placed++;
  } catch (e) { out.failed.push({step:"add", designator:it.designator, error:msg(e)}); }
}
try {
  const b = await eda.sch_Document.waitForAllDocsConsistent();
  out.barriers.afterAdd = b;
  if (!b || b.ok !== true) out.failed.push({step:"barrier", where:"afterAdd", error:JSON.stringify(b).slice(0,150)});
} catch (e) { out.failed.push({step:"barrier", where:"afterAdd", error:msg(e)}); }

// 4) 磁盘屏障：会话 --destroy 会丢弃未持久化的写入。folder 工程应返回 ok:true 或 notApplicable:true。
//    timeoutMs 放在 options 里（文档未列出该类型内部字段，位置参数形式未经验证，不传）。
try {
  const p = await eda.sch_SourceDocument.waitForPersistReady({projectId:a.projectId, timeoutMs:60000});
  out.barriers.persist = p;
  const okPersist = p && (p.ok === true);
  if (!okPersist) out.failed.push({step:"persist", error:JSON.stringify(p).slice(0,200)});
} catch (e) { out.failed.push({step:"persist", error:msg(e)}); }
return out;
