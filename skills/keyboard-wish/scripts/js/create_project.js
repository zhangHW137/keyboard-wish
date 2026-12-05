// 新建 .eprj3 工程（阶段 1：创建并落盘）。__CLI__.args = { friendlyName, description }
// 只做 createProject + openProject，返回工程 UUID。骨架校验在阶段 2（verify_project.js）做，
// 因为刚建完的会话里工程树读不到 Board（getAllBoardsInfo 返回 undefined / []）。
const a = __CLI__.args || {};
const friendlyName = String(a.friendlyName || '').trim();
if (!friendlyName) throw new Error('friendlyName 必填');
const description = String(a.description || '');
const uuid = await eda.dmt_Project.createProject(
  friendlyName, undefined, undefined, undefined, description, undefined, EDMT_ProjectFileFormat.EPRJ3
);
if (!uuid) throw new Error('createProject 返回 undefined，创建失败');
// openProject 在刚建完的会话里可能返回 false，不算失败：骨架会在新会话 open --path 时由编辑器补建
const opened = await eda.dmt_Project.openProject(uuid);
return { projectUuid: uuid, friendlyName, openedOnCreate: opened === true };
