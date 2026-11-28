#!/usr/bin/env bash
# 战法选股每日推送 — 直连投递版（可移植版）
#
# 为什么不用框架自带 cron 投递: 见 SKILL.md 第三节。
# 本脚本自己跑选股、自己发消息, cron 只负责"几点触发"(deliver 设为 local)。
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PY:-python3}"
SENDER="${SENDER:-$DIR/send_direct.py}"
LOG="$DIR/zhanfa_push.log"

RAW=$(bash "$DIR/zhanfa_daily.sh" 2>&1)
RC=$?
printf '\n===== %s rc=%s len=%s =====\n' "$(date '+%F %T')" "$RC" "${#RAW}" >> "$LOG"

if [ "$RC" -ne 0 ] || [ -z "$RAW" ]; then
  printf '%s\n' "$RAW" >> "$LOG"
  printf '⚠️ 战法选股 %s 执行失败 (rc=%s)，今日无推送。' "$(date '+%m-%d')" "$RC" \
    | "$PY" "$SENDER" >> "$LOG" 2>&1
  echo "zhanfa_direct: script failed rc=$RC (alert attempted)"
  exit 1
fi

printf '%s' "$RAW" | "$PY" "$SENDER" >> "$LOG" 2>&1
SEND_RC=$?
echo "zhanfa_direct: delivered_rc=$SEND_RC chars=${#RAW}"
exit 0
