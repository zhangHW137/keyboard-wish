// 校验工程骨架（阶段 2：在新会话里 open --path 之后调用）。
// 本机 createProject 默认自带 Board1 + Schematic1 + P1 + PCB1 + Panel1。
const out = { ready: null, name: null, projectUuid: null, boards: null };
let boards = null;
for (let i = 0; i < 30; i++) {
  try {
    await eda.dmt_Project.waitForReady();
    boards = await eda.dmt_Board.getAllBoardsInfo();
  } catch (e) { boards = null; }
  const complete = Array.isArray(boards) && boards.length && boards[0].pcb && boards[0].schematic && boards[0].schematic.page && boards[0].schematic.page.length;
  if (complete) break;
  await new Promise(r => setTimeout(r, 1000));
}
if (!Array.isArray(boards) || !boards.length) throw new Error('工程骨架 30 秒内未就绪（boards=' + JSON.stringify(boards) + '）');
const info = await eda.dmt_Project.getCurrentProjectInfo();
out.ready = await eda.dmt_Project.getReadyState();
out.name = info && info.friendlyName;
out.projectUuid = info && info.uuid;
out.boards = boards.map(b => ({
  board: b.name, boardUuid: b.uuid,
  schematic: b.schematic && b.schematic.name, schematicUuid: b.schematic && b.schematic.uuid,
  pages: (b.schematic && b.schematic.page || []).map(p => ({ name: p.name, uuid: p.uuid })),
  pcb: b.pcb && b.pcb.name, pcbUuid: b.pcb && b.pcb.uuid,
}));
const b0 = boards[0];
if (!b0.pcb || !b0.schematic || !b0.schematic.page || !b0.schematic.page.length) {
  throw new Error('工程骨架不完整: ' + JSON.stringify(out.boards));
}
return out;
