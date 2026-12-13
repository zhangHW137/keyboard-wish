# 工程创建规则（实测）

> 来源：2026-12-05 创建「会计键盘-v1」，客户端 4.1.126.e878aa07。官方指南 8.2 的 `step1_create_proj.js` 在本机行为与文档有差异，以下是实测结论。

## 1. 工程落在哪

`createProject` **没有目录参数**，只能建在客户端 `APP_PROJECT_DIR` 下。查询方式：

```javascript
await eda.sys_FileSystem.getProjectsPaths()   // 本机 → ["D:\\OneDrive\\Desktop\\00.dianzi"]
```

目录结构 `<根目录>/<友好名>/<友好名>.eprj3`。要让工程进 git 仓库，需另外处理（移动或软链），编辑器不认仓库路径。

## 2. 三条实测规律

| 现象 | 规律 |
|---|---|
| `--headless true` 的会话 `open --path` 后 `readyState: notLoaded`、`getCurrentProjectInfo` 为 `null` | **无头会话不加载工程。** 涉及工程的脚本必须用可见窗口 `--headless false` |
| `createProject` 刚返回时 `getAllBoardsInfo()` 是 `undefined` / `[]`，`createSchematic` 返回 `null` 或抛 `reading 'sheet'` | **刚建完的会话读不到工程树。** 创建会话只负责落盘，立即校验必然失败 |
| 关闭创建会话、新会话 `open --path` 重新打开后，Board1 + Schematic1 + P1 + PCB1 + Panel1 自动出现并落盘 | **骨架在重新打开时由编辑器补建。** 不要手动 `createSchematic/createPcb/createBoard`，否则多出 Board2 |

## 3. 正确流程（`scripts/create_project.py` 已实现）

```
阶段 1：可见窗口 open → createProject(friendlyName, …, EPRJ3) → openProject（返回 false 不算失败）→ 关会话
阶段 2：sleep 2s → 可见窗口 open --path <工程> → 轮询 ≤30s 直到 boards[0] 同时有 pcb / schematic / page → 关会话
```

自检：两个全新名字各跑一次，均 exit=0，磁盘含 `pcb/PCB1.epcb2`、`sch/Schematic1/P1.esch2`。

## 4. 其它事实

| 项 | 说明 |
|---|---|
| `openProject` 文档 | 「仅打开工程不会激活任何文档」，画布 API 前须 `DMT_EditorControl.openDocument` + `waitForDocumentReady` |
| `waitForPersistReady` | callPath 是 `eda.sch_SourceDocument`（不是 `sch_Document`）；返回 `{ok, value:{waitedMs, pendingDocs}}` |
| `.eprj3` 索引 | `boards: []`、`pcb_count: 0` 在本机一直是空，**以 `sch/`、`pcb/` 目录为准** |
| `deleteProject` | 对文件夹工程返回 `false`，不可用；要删工程直接移走目录 |
| 同名重建 | `createProject` 对同名工程复用旧 UUID |
| 工程树异步 | 任何 `getAll*Info` 之后读到旧数据，先 `waitForReady` 再轮询，不要单次判断 |

## 5. 会话纪律

每个脚本开自己的可见窗口会话，用完 `close --destroy`。`origin: user` 的会话禁止动。跑完用 `session list` 核对 `alive` 只剩用户会话。

## 6. 推送与凭据（2026-12-13 实测）

| 现象 | 判读 | 处置 |
|---|---|---|
| `Unable to persist credentials with the 'wincredman' credential store` + `could not read Username` | **不是网络问题**。GCM 读不到已存凭据 → 回退终端提示 → 被 `GIT_TERMINAL_PROMPT=0` 拦下 | 先 `git log` 确认 commit 已落本地，本地已安全；push 可延后 |
| `git push` 中断后 | `&&` 链在 push 处断开，其后的 `log`/`status` 未执行 | 必须单独补跑 `git log --oneline -n 4`、`rev-list --count HEAD`、`status --short`、`rev-list --left-right --count origin/main...HEAD` |
| 判凭据是否还在 | `cmdkey /list` 里 `git:`/`github` 条目数 | 0 条 = 凭据已丢；GCM 无法自愈，需用户本人在客户端重新登录 |
| **禁止**用 `git credential fill` 探测 | 凭据缺失时 GCM **无视 `GIT_TERMINAL_PROMPT=0`**，自行弹图形登录窗并挂起（实测 2 分钟不返回） | 该探测只能后台跑并预设 `TaskStop`；弹出后立即停掉并 `Get-Process` 核对无残留 |
| 身份认证 | 重新登录 GitHub / 填 PAT 属用户本人动作 | Agent 不代做、不代填、不猜测；只报告状态与所需动作 |

推送规程：点名 `git add`（禁 `-A`）→ `commit` → `push` 三步**分开跑**，push 失败不影响前两步的本地成果；push 成功后以 `rev-list --left-right --count origin/main...HEAD` 输出 `0 0` 为准。
