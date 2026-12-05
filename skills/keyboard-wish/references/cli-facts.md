# lceda-pro 命令行实测事实

> 全部在本机实测：嘉立创EDA专业版桌面客户端 4.1.126.e878aa07，Windows 11，Git Bash。
> 规则以本机 `lceda-pro --help` 与 `doc` 输出为准；本文只是加速查找，**冲突时以本机输出为准**。

## 1. 调用形态

| 事实 | 说明 |
|---|---|
| 可执行文件 | 客户端安装目录下 `lceda-pro`（本机 `D:/1111111/lceda-pro/lceda-pro`）；≥4.1.70 内置 |
| 结果信封 | stdout **最后一个非空行**是 JSON：`{ok, value, error, logs, durationMs}` |
| 噪声 | stderr 有一行 `NODE_OPTION`/`crashpad` 日志，不是结果 |
| `ok:true` 含义 | 只代表代码执行了，**业务结果要在源码里校验**，不满足就 throw |
| 源码传递 | 大段源码必须 `--code-file`；`--code` 受 Windows 约 32KB 命令行长度限制，超限在启动前失败且无信封 |
| 参数传递 | `--args '{"a":1}'`，源码内读 `__CLI__.args`；省略时为 `undefined` 而非 `{}` |
| 超时 | `--timeout` 毫秒，默认 60000；超时返回 `REQUEST_TIMEOUT`，但**源码不会被中断** |

## 2. 会话管理

| 命令 | 要点 |
|---|---|
| `doctor` | 返回 endpoint / connected / bridgeVersion / versionMatch |
| `open [--path <工程>] [--headless true]` | 返回 `sessionId`；无 `--path` 是裸编辑器 |
| `session list` | `origin` 为 `user` 的是用户自己开的窗口，**禁止关闭** |
| `session close --session <id> --destroy true` | 脚本批量运行必须带 `--destroy`，否则每次泄漏一个完整渲染器 |

## 3. doc 命令族

```bash
lceda-pro doc api                                   # 列出全部类
lceda-pro doc api --search createBoard              # 关键字找类/方法
lceda-pro doc api --class-name LIB_Footprint        # 类的方法列表
lceda-pro doc api --class-name LIB_Footprint --method-name getGeometry   # 单方法详情
lceda-pro doc format                                # .eprj3 文件格式
```

| 规则 | 说明 |
|---|---|
| `--class-name` 用**类型名**（`LIB_Footprint`，大写） | 传 `lib_Footprint` 报 `DOC_QUERY_FAILED` 并提示正确名 |
| 代码里用**callPath**（`eda.lib_Footprint`） | 类型名与调用路径不同，查到后看返回的 `callPath` 字段 |
| `--method` 不存在 | 正确参数是 `--method-name` |
| `.eprj3` 格式 | 用 `doc format`，不要用 `doc api` |

## 4. 实测踩坑记录

| 现象 | 根因 | 处置 |
|---|---|---|
| `getGeometry` 返回 `undefined` 不抛错 | 第二参数误传了器件 UUID（应为库 UUID `footprint.libraryUuid`） | 见 library-rules.md 第 4 条 |
| `search` 抛 `DOCUMENT_NOT_READY` | 新开会话后库列表约 2 秒内未就绪 | 重试（1.5s×n）或先用 `getByLcscIds` |
| `search(kw, {limit})` 返回数不受控 | 第二参是 `libraryUuid`，分页是位置参数 `itemsOfPage, page` | `search(kw, undefined, undefined, undefined, n, 1)` |
| 旧会话查库报 `reading 'lists'` | 会话库上下文失效 | 每个脚本自开自关会话，不复用 |
