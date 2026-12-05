# 安装 keyboard-wish 到 Agent 的 skills 目录（默认 ~/.claude/skills，可用 -Target 覆盖）
param([string]$Target = "$env:USERPROFILE\.claude\skills")
$Src = Split-Path -Parent $MyInvocation.MyCommand.Path
$Dest = Join-Path $Target "keyboard-wish"
if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
New-Path -Path $Target -ItemType Directory -Force | Out-Null
Copy-Item -Recurse $Src $Dest
Get-ChildItem -Path $Dest -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
Write-Host "已安装到 $Dest"
Write-Host "验证：python $Dest\scripts\eda_cli.py doctor"
