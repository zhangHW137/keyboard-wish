// 重建原理图【一页】（只做 Source 操作）：清空导线与器件（保留图框）→ 按放置清单重放 → 按位号读回核验 → 等落盘。
// 用途：分区布局调整 / 器件被 update 变成空壳后的完整重放。
// 为什么不「移动」：sch_SourcePrimitiveComponent.update({primitiveId,x,y}) 返回 ok:true，
// 但会把 component.uuid / footprint.uuid 清空，所有属性丢失，DRC 报 MISSDEVICE / MISSFOOTPRINT。
//
// 多页（2026-12-09 #48）：本脚本只管【一页】，按页循环由 rebuild_sch.py 负责。
//   清空走 sch_PrimitiveWire/Component.getAll()，这两个接口【没有页参数、取当前激活页】
//   （Component.getAll 虽有 allSchematicPages，但官方文档明写「不会主动加载未打开的图页」），
//   所以调用方必须在 invoke 之前把本页 ensure_sch_active 起来，否则会清到别的页上。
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
const out = {pageName:a.pageName, removedWires:0, removedParts:0, wireTotal:0, partTotal:0,
             placed:0, failed:[], barriers:{}};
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
//    2026-12-10 独立审查 M-02：旧写法 if (r && r.ok === false) 把 null/undefined 算作成功，
//    而同一文件 add 分支用 if (!r || r.ok === false)（严格）。三处同语义两种写法，
//    remove 静默返回空时「清除导线 N」是虚报的成功数。统一成严格判据。
//    同时记 wireTotal/partTotal：judge_rebuild 要靠它发现「该删的没删完」（M-03）。
const ws = await eda.sch_PrimitiveWire.getAll();
out.wireTotal = (ws || []).length;
for (const w of (ws||[])) {
  try {
    const r = await eda.sch_SourcePrimitiveWire.remove({...id, primitiveId:w.primitiveId});
    if (!r || r.ok === false) out.failed.push({step:"removeWire", error:JSON.stringify(r && r.error).slice(0,150)});
    else out.removedWires++;
  } catch (e) { out.failed.push({step:"removeWire", error:msg(e)}); }
}
// 2) 器件（componentType === "part"；图框 "sheet" 保留）
const comps = await eda.sch_PrimitiveComponent.getAll();
out.partTotal = (comps || []).filter(c => c.componentType === "part").length;
for (const c of (comps||[])) {
  if (c.componentType !== "part") continue;
  try {
    const r = await eda.sch_SourcePrimitiveComponent.remove({...id, primitiveId:c.primitiveId});
    if (!r || r.ok === false) out.failed.push({step:"remove", designator:c.designator, error:JSON.stringify(r && r.error).slice(0,150)});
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

// 4) 按位号读回核验（2026-12-09 #48 新增）。
//    为什么必须：旧判据只有 placed == len(items)，而 add 返回 ok 只说明「写进去了」，
//    【不说明它叫我们给的名字】。实测：第二页放 SW00 而 P1 已有同名件时，编辑器静默改成 SW1，
//    placed 照样 +1、旧判据全绿——图上却是错的位号。
//    做法：逐个按 designator 用 Source get 查回，查不到 = 被动过名；坐标不符 = 被动过位置。
//    get 按 designator 是业务寻址入口（doc api 核过），不需要打开文档。
out.readback = {ok:0, mismatched:[]};
for (const it of a.items) {
  let r = null;
  try { r = await eda.sch_SourcePrimitiveComponent.get({...id, designator:it.designator}); }
  catch (e) { out.readback.mismatched.push({designator:it.designator, kind:"exception", error:msg(e)}); continue; }
  if (!r || r.ok === false) {
    out.readback.mismatched.push({designator:it.designator, kind:"not_found",
                                  error:JSON.stringify(r && r.error).slice(0,150)});
    continue;
  }
  const v = r.value || {};
  if (v.x !== it.x || v.y !== it.y) {
    out.readback.mismatched.push({designator:it.designator, kind:"position",
                                  want:[it.x, it.y], got:[v.x, v.y]});
    continue;
  }
  out.readback.ok++;
}

// 5) 磁盘屏障：会话 --destroy 会丢弃未持久化的写入。folder 工程应返回 ok:true 或 notApplicable:true。
//    timeoutMs 放在 options 里（文档未列出该类型内部字段，位置参数形式未经验证，不传）。
//    2026-12-10 独立审查 S-08：旧写法 okPersist = p && (p.ok === true) 把 notApplicable:true
//    也 push 进 failed，而 Python 侧 _persist_ok 接受 notApplicable 并要求 failed 为空 ——
//    两侧对同一返回值给出互相矛盾的结论，folder 工程必然被判失败。判据统一：两者都算过。
try {
  const p = await eda.sch_SourceDocument.waitForPersistReady({projectId:a.projectId, timeoutMs:60000});
  out.barriers.persist = p;
  const okPersist = p && (p.ok === true || p.notApplicable === true);
  if (!okPersist) out.failed.push({step:"persist", error:JSON.stringify(p).slice(0,200)});
} catch (e) { out.failed.push({step:"persist", error:msg(e)}); }
return out;
