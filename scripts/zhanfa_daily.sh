#!/usr/bin/env bash
# 战法竞价选股 — 生成报告并输出到 stdout（可移植版）
# 所有文件都在本脚本同目录下；.env 放同目录或由 ZHANFA_ENV_FILE 指定。
# PY 环境变量可指定 python 解释器（默认 python3，需已装 requests）。
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PY:-python3}"
ENV_FILE="${ZHANFA_ENV_FILE:-$DIR/.env}"

MX_APIKEY=$(sed -n 's/^MX_APIKEY=//p' "$ENV_FILE" 2>/dev/null | head -1 | tr -d '"' | tr -d "'" | tr -d '\r')
if [ -z "$MX_APIKEY" ]; then
  echo "❌ MX_APIKEY 未设置（期望位置: $ENV_FILE）"
  exit 1
fi
export MX_APIKEY
export ZHANFA_ENV_FILE="$ENV_FILE"

cd "$DIR" || { echo "❌ 目录不存在: $DIR"; exit 1; }

"$PY" zhanfa_v6.py > "$DIR/zhanfa_result.txt" 2>"$DIR/zhanfa_cron.err"
RC=$?

if [ $RC -ne 0 ]; then
  echo "❌ 战法选股脚本执行失败 (exit=$RC)："
  cat "$DIR/zhanfa_cron.err"
  exit $RC
fi

# 只输出干净报告：从标题行到数据脚注，去掉运行日志头尾
awk '/战法选股（/{p=1} p' "$DIR/zhanfa_result.txt" | sed '/^✅ 输出 -> /d'
