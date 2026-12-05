#!/usr/bin/env sh
# 安装 keyboard-wish 到 Agent 的 skills 目录（默认 ~/.claude/skills，可用 TARGET 覆盖）
set -eu
SRC="$(cd "$(dirname "$0")" && pwd)"
TARGET="${TARGET:-$HOME/.claude/skills}"
DEST="$TARGET/keyboard-wish"
if [ -e "$DEST" ]; then
  echo "已存在 $DEST，将覆盖"
  rm -rf "$DEST"
fi
mkdir -p "$TARGET"
cp -r "$SRC" "$DEST"
rm -rf "$DEST/__pycache__" "$DEST/scripts/__pycache__"
echo "已安装到 $DEST"
echo "验证：python $DEST/scripts/eda_cli.py doctor"
