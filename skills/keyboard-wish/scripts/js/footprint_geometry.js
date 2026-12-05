const a = __CLI__.args || {};
const out = { footprintUuid: a.footprintUuid, libraryUuid: a.libraryUuid, geometry: null, source: null, error: null };
try {
  const g = await eda.lib_Footprint.getGeometry(a.footprintUuid, a.libraryUuid);
  if (g === undefined) {
    out.error = 'getGeometry 返回 undefined：库条目不存在或 libraryUuid 不是封装所在库';
  } else {
    out.geometry = g;
  }
} catch (e) {
  out.error = 'getGeometry 抛异常: ' + String(e && e.message || e);
}
if (out.error === null && a.withSource) {
  try {
    const s = await eda.lib_Footprint.getDocumentSource(a.footprintUuid, a.libraryUuid);
    out.source = s === undefined ? null : s;
  } catch (e) {
    out.error = 'getDocumentSource 抛异常: ' + String(e && e.message || e);
  }
}
return out;
