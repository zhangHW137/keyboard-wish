// 立创库器件检索。__CLI__.args = { kw, limit }
// 规则来源：doc api --class-name LIB_Device，及 2026-12-05 实测（见 ../references/library-rules.md）
//   - search(key, libraryUuid, classification, symbolType, itemsOfPage, page) 为位置参数；
//     返回项的立创编号在顶层 supplierId
//   - getByLcscIds 返回项没有 supplierId 字段，编号在 otherProperty["Supplier Part"]；
//     该接口不依赖库列表就绪，冷启动即可用
//   - search 冷启动约 2 秒内抛 DOCUMENT_NOT_READY，须重试
const a = __CLI__.args || {};
const kw = String(a.kw || '').trim();
const limit = Number(a.limit) || 10;
const out = { keyword: kw, mode: 'search', exact: null, candidates: [], note: null };
const isLcsc = /^C\d+$/.test(kw);

function pick(d) {
  const fp = d.footprint || {};
  const op = d.otherProperty || {};
  return {
    supplierId: d.supplierId ?? op['Supplier Part'] ?? null,
    name: d.name ?? op['Manufacturer Part'] ?? null,
    description: d.description ?? null,
    deviceUuid: d.uuid ?? null,
    deviceLibraryUuid: d.libraryUuid ?? null,
    footprintName: d.footprintName || op['Supplier Footprint'] || null,
    footprintUuid: fp.uuid || d.footprintUuid || null,
    footprintLibraryUuid: fp.libraryUuid || null,
    symbolUuid: (d.symbol && d.symbol.uuid) || d.symbolUuid || null,
    symbolLibraryUuid: (d.symbol && d.symbol.libraryUuid) || null,
  };
}

if (isLcsc) {
  out.mode = 'exact';
  const r = await eda.lib_Device.getByLcscIds(kw);
  const d = Array.isArray(r) ? r[0] : r;
  if (d && d.uuid) out.exact = pick(d);
  else out.note = 'getByLcscIds 未返回器件';
  return out;
}

// 冷启动重试：库列表未就绪时 DOCUMENT_NOT_READY，最多等约 20 秒
let items = null;
for (let attempt = 1; attempt <= 5; attempt++) {
  try {
    items = await eda.lib_Device.search(kw, undefined, undefined, undefined, limit, 1);
    break;
  } catch (e) {
    const cause = e && e.cause;
    const notReady = (cause && cause.code === 'DOCUMENT_NOT_READY') || /尚未初始化完成|NOT_READY/i.test(String(e && e.message || e));
    if (!notReady || attempt === 5) throw e;
    await new Promise(r => setTimeout(r, 1500 * attempt));
  }
}
for (const it of items || []) out.candidates.push(pick(it));
return out;
