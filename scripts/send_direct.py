#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发送文本到微信: 主通道 = 直连 iLink sendmessage; 备用通道 = Server酱(方糖)。

为什么不用网关适配器: 2026-10 起网关 cron 投递路径持续报
`timed out before the coroutine was dispatched` + `ret=-2 prepare failed`,
而同样的直连调用 100% 成功。所以脚本自行投递。

2026-11-26 加固:
  * 实测 09:25-09:27 那段是通道最挤的窗口, 单条 >~1000 字也会 prepare failed
  * 分片降到 600 字/条
  * 重试改为"到截止时间为止"(默认 10 分钟), 间隔递增 15/30/45/60/60...
  * iLink 全部失败 → 自动落 Server酱(方糖服务号), 双通道兜底

用法: printf '%s' "$TEXT" | python3 send_direct.py
环境变量: SEND_CHUNK(默认600) SEND_DEADLINE(默认600秒) SEND_RETRY_GAP(首次间隔,默认15)
退出码: 0 至少一条通道送达; 1 两条通道都失败
"""
import asyncio, json, os, sys, time
import urllib.parse
import urllib.request

sys.path.insert(0, '/vol1/@appcenter/trim.hermes/runtime/python/lib/python3.11/site-packages')
os.environ.setdefault('HERMES_HOME', '/vol1/@appdata/trim.hermes/hermes')
os.environ.setdefault('HOME', '/vol1/@appdata/trim.hermes/home')

from hermes_cli.env_loader import load_hermes_dotenv
load_hermes_dotenv()

import aiohttp
from gateway.platforms.weixin import _send_message

BASE = os.environ['WEIXIN_BASE_URL']
TOKEN = os.environ['WEIXIN_TOKEN']
TO = os.environ.get('WEIXIN_HOME_CHANNEL') or 'o9cq80y7STFSWtLIqhZ_Zb9TaFGo@im.wechat'
CHUNK = int(os.environ.get('SEND_CHUNK') or '600')
DEADLINE = int(os.environ.get('SEND_DEADLINE') or '600')
FIRST_GAP = int(os.environ.get('SEND_RETRY_GAP') or '15')
SC_KEY = os.environ.get('SERVERCHAN_SENDKEY', '').strip()


def log(msg):
    print('[send_direct] ' + msg, file=sys.stderr, flush=True)


def split_text(text, limit=CHUNK):
    out, cur = [], ''
    for ln in text.split('\n'):
        if cur and len(cur) + len(ln) + 1 > limit:
            out.append(cur)
            cur = ln
        else:
            cur = cur + ('\n' if cur else '') + ln
    if cur:
        out.append(cur)
    return out


async def try_chunk(text, tag, deadline_ts):
    """反复重试直到成功或到截止时间。返回 True/False。"""
    attempt, gap = 0, FIRST_GAP
    while time.time() < deadline_ts:
        attempt += 1
        cid = 'direct-%d-%d-%s-%d' % (int(time.time()), os.getpid(), tag, attempt)
        try:
            async with aiohttp.ClientSession() as sess:
                r = await _send_message(sess, base_url=BASE, token=TOKEN, to=TO,
                                        text=text, context_token=None, client_id=cid)
            if isinstance(r, dict) and (r.get('message_id') or r.get('msgid')):
                log('chunk %s delivered on attempt %d' % (tag, attempt))
                return True
            log('chunk %s attempt %d resp: %s' % (tag, attempt, str(r)[:200]))
        except Exception as exc:
            log('chunk %s attempt %d exc: %s' % (tag, attempt, exc))
        if time.time() + gap >= deadline_ts:
            break
        await asyncio.sleep(gap)
        gap = min(gap + 15, 60)
    return False


def send_serverchan(title, desp):
    if not SC_KEY:
        log('no SERVERCHAN_SENDKEY, fallback skipped')
        return False
    body = urllib.parse.urlencode({'title': title[:60], 'desp': desp}).encode()
    try:
        req = urllib.request.Request('https://sctapi.ftqq.com/%s.send' % SC_KEY, data=body)
        with urllib.request.urlopen(req, timeout=20) as resp:
            out = json.loads(resp.read().decode('utf-8', 'replace'))
        log('serverchan fallback: %s' % json.dumps(out, ensure_ascii=False)[:200])
        return out.get('code') == 0
    except Exception as exc:
        log('serverchan fallback exc: %s' % exc)
        return False


async def main():
    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    text = raw.strip()
    parts = split_text(text)
    deadline_ts = time.time() + DEADLINE
    failed = 0
    for i, part in enumerate(parts):
        if not await try_chunk(part, str(i), deadline_ts):
            failed += 1
    log('%d/%d chunks delivered via iLink' % (len(parts) - failed, len(parts)))
    if failed == 0:
        return 0
    log('iLink 有分片失败 → 走 Server酱 兜底整篇')
    ok = send_serverchan('战法选股 ' + time.strftime('%m-%d'), text)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
