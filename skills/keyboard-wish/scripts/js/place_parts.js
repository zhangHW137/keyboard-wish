// 放置器件到原理图页。args: {projectId, schematicName, pageName, items:[{libraryUuid, deviceName, symbolUuid, x, y, designator}]}
// 返回每颗器件的放置结果与符号几何（锚点/引脚），失败即 throw（铁律 2）。
const args = __CLI__.args || {}; const items = args.items;
const out = [];
for (const it of items) {
  // 先读符号几何，供外部布局器核对锚点
  const geo = await eda.lib_Symbol.getGeometry(it.symbolUuid, it.libraryUuid);
  if (!geo) throw new Error("getGeometry 返回 undefined: " + it.deviceName + " (symbol " + it.symbolUuid + ")");
  const res = await eda.sch_SourcePrimitiveComponent.add({
    projectId: args.projectId,
    schematicName: args.schematicName,
    pageName: args.pageName,
    libraryUuid: it.libraryUuid,
    name: it.deviceName,
    x: it.x, y: it.y,
    designator: it.designator,
  });
  out.push({ deviceName: it.deviceName, designator: it.designator, added: res, geometry: geo });
}
return out;
