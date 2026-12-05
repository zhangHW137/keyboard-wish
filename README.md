# KeyWish

从一句需求生成键盘硬件工程的 AI Agent。输入自然语言描述，Agent 调用嘉立创EDA专业版命令行完成器件选型、原理图与 PCB 设计，并导出制造文件。

#嘉立创EDA AI生态热身赛 #嘉立创EDA CLI API AI硬件开发工具生态热身赛

## 这个项目解决什么问题

键盘类硬件的原理图和 PCB 通常要手工绘制，耗时长、门槛高。KeyWish 把这套流程交给 Agent：你描述想要什么，它真实操作 EDA 产出工程。

## 工作方式

```
自然语言需求
   ↓
KeyWish（Agent Skill）
   ↓
lceda-pro 命令行  →  嘉立创EDA专业版
   ↓
.eprj3 工程：原理图 + PCB + Gerber + BOM
```

## 当前状态

开发中。项目于 2026-12-05 立项，验收标准见 [目标验收表](docs/验收表.md)。

## 目录结构

```
KeyWish/
├── README.md
├── docs/
│   └── 验收表.md          # 目标验收表
├── tests/                 # 可运行的测试案例
└── examples/
    └── keyboard/          # 会计键盘验证工程
```

## 环境要求

- 嘉立创EDA专业版桌面客户端 4.1.70 及以上（内置 `lceda-pro` 命令行）
- 能运行命令行并读写文件的 AI Agent

## 开发记录

开发过程在本仓库的提交历史中连续记录。
