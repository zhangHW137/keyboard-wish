# 键盘许愿式硬件设计

从一句需求生成键盘硬件工程的 AI Agent。输入自然语言描述，Agent 调用嘉立创EDA专业版命令行完成器件选型、原理图与 PCB 设计，并导出制造文件。

#嘉立创EDA AI生态热身赛 #嘉立创EDA CLI API AI硬件开发工具生态热身赛

## 这个项目解决什么问题

键盘类硬件的原理图和 PCB 通常要手工绘制，耗时长、门槛高。本项目把这套流程交给 Agent：你描述想要什么，它真实操作 EDA 产出工程。

## 工作方式

```
自然语言需求
   ↓
键盘许愿式硬件设计（Agent Skill）
   ↓
lceda-pro 命令行  →  嘉立创EDA专业版
   ↓
.eprj3 工程：原理图 + PCB + Gerber + BOM
```

## 检查会计键盘

在仓库根目录运行 [工作流脚本](skills/keyboard-wish/scripts/workflow.py)。以下命令离线读取工程，不修改设计。

```sh
python skills/keyboard-wish/scripts/workflow.py pages
python skills/keyboard-wish/scripts/workflow.py board --trial examples/keyboard/trials/2L_9c625066
python skills/keyboard-wish/scripts/workflow.py review
```

用 `--out 新目录` 保存结果。评审发现失败返回 1，待人工确认返回 2。另有 `selftest` 批量回归、`handoff` 提取首批开发用例和 `preflight` 检查本机 EDA。使用范围见 [脚本说明](skills/keyboard-wish/SKILL.md)，项目要求见 [目标验收表](docs/验收表.md)。

## 目录结构

```
keyboard-wish/
├── README.md
├── docs/
│   └── 验收表.md          # 目标验收表
├── skills/
│   └── keyboard-wish/     # 参赛主体：Agent Skill
│       ├── SKILL.md       # 入口：触发条件、工作流程、规则索引
│       ├── references/    # 实测规则：命令行事实、库检索规则、引脚约束
│       ├── scripts/       # 可运行脚本：查库、封装核对、API 文档查询
│       └── install.sh / install.ps1
├── tests/                 # 可运行的测试案例（T1–T3）
└── examples/
    └── keyboard/          # 会计键盘验证工程
```

## 安装

```bash
git clone https://github.com/zhangHW137/keyboard-wish.git
cd keyboard-wish
sh skills/keyboard-wish/install.sh          # macOS / Linux / Git Bash
# Windows PowerShell 执行 skills\keyboard-wish\install.ps1
python skills/keyboard-wish/scripts/workflow.py preflight
```

安装后 Agent 可按 [SKILL.md](skills/keyboard-wish/SKILL.md) 的流程处理需求。测试案例见 [tests/](tests/README.md)。

## 环境要求

- Python 3.10 或更新版本。完整 `selftest` 还需要 Node.js。
- 嘉立创EDA专业版桌面客户端 4.1.70 及以上（内置 `lceda-pro` 命令行）
- 能运行命令行并读写文件的 AI Agent

## 开发记录

开发过程在本仓库的提交历史中连续记录。
