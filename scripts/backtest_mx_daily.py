#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞价选股每日回测 — 自动读 9:25 报告，和真实行情对账

用法:
  /usr/bin/python3 backtest_mx_daily.py            # 回测最近一份报告
  /usr/bin/python3 backtest_mx_daily.py 2026-09-14 # 指定日期

口径:
  竞价选股(9:25) → 买入用**开盘价**(9:25集合竞价价=开盘价) → 卖出用**收盘价**
  **一字板/竞价涨停(买不进)的票被剔除**，不计入收益（这是关键，否则数字虚高/虚低）
  行情来源: hithink market snapshot (一次批量，无配额)

输出: 分战法 样本/可买/胜率/平均/中位/最好/最差 + 逐票明细 + 买不进清单
"""
import glob, json, os, re, statistics as st, subprocess, sys

HERMES = '/vol1/@appdata/trim.hermes/hermes'
JOB = 'e62764b5ee37'          # 战法选股-每日推送
HITHINK = '/vol1/@appdata/trim.hermes/tools/node-v24.20.0-linux-x64/bin/hithink-finance'
NODE_BIN = '/vol1/@appdata/trim.hermes/tools/node-v24.20.0-linux-x64/bin'


def find_report(day=None):
    files = sorted(glob.glob(f'{HERMES}/cron/output/{JOB}/*.md'))
    if day:
        files = [f for f in files if f.split('/')[-1].startswith(day)]
    else:
        # 最近一份"有实际内容"的（排除周末静默/失败）
        files = [f for f in files if '战法选股' in open(f, encoding='utf-8', errors='ignore').read()]
    return files[-1] if files else None


PAT_CODE = re.compile(r'([^()（）]+?)\s*[（(](\d{6})[)）]')   # 名称可含空格(如 "远 望 谷")
PAT_PCT = re.compile(r'([+-]\d+\.\d+)%')

SECTIONS = [
    ('精选3只',      '今日精选'),
    ('A战法',        'A战法绝杀'),
    ('E战法',        'E战法'),
    ('R弱转强',      'R弱转强'),
    ('B翘尾',        'B翘尾'),
    ('主板首板抢筹', '主板首板'),
    ('弹性首板1',    '弹性首板1'),
    ('弹性首板2',    '弹性首板2'),
    ('弹性平台反包', '弹性平台反包'),
    ('F炸板反包',    'F炸板'),
    ('大容量低吸',   '大容量低吸'),
    ('中容量低吸',   '中容量低吸'),
    ('小容量低吸',   '小容量低吸'),
]


def parse(path):
    """{战法: [(名称, 代码, 竞价涨幅%)]}"""
    out = {}
    cur = None
    body = open(path, encoding='utf-8').read()
    for line in body.splitlines():
        line = line.strip()
        # 区块标题: ━━━ xxx ━━━ 或 · 战法: 单条
        if line.startswith('━') and '━' in line[1:]:
            head = line.strip('━ ')
            cur = None
            for zf, key in SECTIONS:
                if key in head:
                    cur = zf
                    break
            continue
        if line.startswith('· ') and ':' in line:      # 其他战法亮点: 单条
            zf = line[2:].split(':', 1)[0].strip()
            cur = zf
            line = line.split(':', 1)[1]
        m = PAT_CODE.search(line)
        if not m or cur is None:
            continue
        name, code = m.group(1), m.group(2)
        name = re.sub(r'^[\d\.\s🥇🥈🥉•·↑↓]+', '', name).replace(' ', '')   # 去掉排名/箭头前缀
        if not name:
            continue
        pcts = PAT_PCT.findall(line)
        if not pcts:
            continue
        try:
            zfp = float(pcts[-1])
        except ValueError:
            continue
        out.setdefault(cur, [])
        if (name, code) not in [(a, b) for a, b, _ in out[cur]]:
            out[cur].append((name, code, zfp))
    return {k: v for k, v in out.items() if v}


def limit_pct(code, name=''):
    if 'ST' in name.upper():
        return 5.0
    if code.startswith(('300', '301', '688')):
        return 20.0
    if code.startswith(('43', '83', '87', '92')):
        return 30.0
    return 10.0


def ts(c):
    if c.startswith(('688', '605', '603', '601', '600')):
        return c + '.SH'
    if c.startswith(('43', '83', '87', '92')):
        return c + '.BJ'
    return c + '.SZ'


def main():
    day = sys.argv[1] if len(sys.argv) > 1 else None
    path = find_report(day)
    if not path:
        print('没找到可用的竞价选股报告')
        return 1
    ZF = parse(path)
    body = open(path, encoding='utf-8').read()
    title = next((l for l in body.splitlines() if '📊 战法选股' in l), path)

    codes = []
    for lst in ZF.values():
        for _, c, _ in lst:
            t = ts(c)
            if t not in codes:
                codes.append(t)
    env = dict(os.environ)
    env['PATH'] = NODE_BIN + ':' + env.get('PATH', '')
    raw = subprocess.run([HITHINK, 'market', 'snapshot', '--thscodes', ','.join(codes)],
                         capture_output=True, text=True, env=env, timeout=180).stdout
    px = {it['ticker']: it for it in json.loads(raw)['data']['item']}

    print('=' * 80)
    print(title.strip())
    print('回测口径: 开盘买入 -> 收盘卖出（竞价价=开盘价）| 买不进(一字/竞价涨停)已剔除 | 不扣费用')
    print('=' * 80)
    print(f'{"战法":<14}{"标的":>4}{"可买":>5}{"胜率":>8}{"平均":>9}{"中位":>9}{"最好":>9}{"最差":>9}{"买不进":>7}')
    print('-' * 80)

    seen, allr = set(), []
    for zf, lst in ZF.items():
        rets, miss = [], 0
        for name, c, zfp in lst:
            r = px.get(c)
            if not r:
                continue
            o, h, l, cl = r['open_price'], r['high_price'], r['low_price'], r['last_price']
            one = (abs(o - h) < 1e-6 and abs(h - l) < 1e-6)
            if one or zfp >= (limit_pct(c, name) - 0.3):
                miss += 1
                continue
            rr = (cl - o) / o * 100
            rets.append((rr, name, c))
            if c not in seen:
                seen.add(c)
                allr.append((rr, name, c))
        if rets:
            v = [x[0] for x in rets]
            print(f'{zf:<14}{len(lst):>4}{len(v):>5}{(sum(1 for x in v if x>0)/len(v)*100):>7.0f}%'
                  f'{st.mean(v):>+8.2f}%{st.median(v):>+8.2f}%{max(v):>+8.2f}%{min(v):>+8.2f}%{miss:>7}')
        else:
            print(f'{zf:<14}{len(lst):>4}{0:>5}{"—":>8}{"—":>9}{"—":>9}{"—":>9}{"—":>9}{miss:>7}')
    print('-' * 80)
    if allr:
        v = [x[0] for x in allr]
        print(f'{"全部(跨战法去重)":<14}{len(v):>4}{"":>5}{(sum(1 for x in v if x>0)/len(v)*100):>7.0f}%'
              f'{st.mean(v):>+8.2f}%{st.median(v):>+8.2f}%{max(v):>+8.2f}%{min(v):>+8.2f}%')
        print('  明细: ' + ' '.join(f'{x[1]}{x[0]:+.2f}%' for x in sorted(allr, key=lambda y: -y[0])))
    print()
    print('【买不进】(一字板/竞价涨停，已剔除)')
    miss_seen = []
    for zf, lst in ZF.items():
        for name, c, zfp in lst:
            r = px.get(c)
            if not r or c in [x[0] for x in miss_seen]:
                continue
            o, h, l = r['open_price'], r['high_price'], r['low_price']
            one = (abs(o - h) < 1e-6 and abs(h - l) < 1e-6)
            if one or zfp >= (limit_pct(c, name) - 0.3):
                miss_seen.append((c, f'  {name}({c}) {"一字板" if one else "竞价涨停"} '
                                     f'竞价{zfp:+.2f}% 开{o} 收{r["last_price"]}'))
    for _, s in miss_seen:
        print(s)
    print()
    print('注: 单日样本，不代表战法长期有效性；不含手续费/滑点。非投资建议。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
