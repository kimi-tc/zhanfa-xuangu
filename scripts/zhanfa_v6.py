#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
战法竞价选股系统 v6.1
数据源：妙想API（实时竞价，逐战法专属查询）

每天 9:25-9:30 用妙想API按各自条件拉取 12 个战法的候选榜单，
综合交叉评分 → 精选 3 股推送，并保留 A/E/R 原始结果。

由于妙想 stock-screen 单次查询返回 top-N 榜单，
每个战法用对应的自然语言查询直接取它需要的候选股榜单，
再合并做交叉评分（每只股被多个战法选中则加分）。

战法 + 对应查询：
[0] A战法绝杀     : 竞价换手率×竞价涨幅 最高TOP10
[1] E战法          : 主板非ST 竞价成交额TOP5
[2] R弱转强        : 昨日涨停+今日竞价涨幅>1% 价<30
[3] B战法翘尾      : 昨日涨停+今日竞价走强
[4] 主板首板抢筹   : 主板 竞价涨幅>1%
[5] 弹性首板抢筹1  : 创业板 竞价涨幅>2%
[6] 弹性首板抢筹2  : 创业板 竞价涨幅>2% 强度排序
[7] 弹性平台反包   : 昨涨停 创/科/北 竞价涨幅>2%
[8] F炸板反包      : 昨涨停 主板 竞价成交额TOP
[9] 大容量低吸     : 近10日涨停 昨成交>20亿 竞价企稳
[10]中容量低吸     : 近10日涨停 昨成交5-20亿 竞价企稳
[11]小容量低吸     : 近10日涨停 昨成交<5亿 竞价企稳

综合评分：每被一个战法选中 +1分；排名第1名+10、第2名+9...
          涨停+20，涨幅>5%+10；最终分=选中数×5+排名加权+涨幅bonus

⚠️ 2026-09-14: 曾把 tushare 趋势战法(T12-T15)并入本脚本的综合评分，用户指出：
   ① 9:25 竞价窗口太紧, 不适合再塞全市场日线计算；
   ② 趋势票(日线形态)本就不属于竞价阶段。
   → 已完整还原为纯 12 竞价战法。趋势战法保留为**独立脚本** zhanfa_trend.py,
     不参与 9:25 cron, 需要时单独跑(见 stock-position-watch / 技能 zhanfa-xuangu)。
"""
import os
import re
import time
import requests
from datetime import datetime, date

MX_APIKEY = os.environ.get('MX_APIKEY', '')
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_FILE = os.path.join(BASE_DIR, "zhanfa_result.txt")
TODAY_STR = date.today().strftime('%Y-%m-%d')
MX_API_URL = "https://mkapi2.dfcfs.com/finskillshub/api/claw/stock-screen"
ENV_FILE = os.environ.get('ZHANFA_ENV_FILE') or os.path.join(BASE_DIR, '.env')


def _load_mx_keys():
    """读取全部妙想 key (MX_APIKEY / MX_APIKEY_2 ...)。
    妙想免费版 150 次/天；本脚本一次 12-15 次，加上盘中异动扫描等很容易打满，
    多 key 轮换可把日额度按 key 数量翻倍。"""
    keys = []
    try:
        for line in open(ENV_FILE, encoding='utf-8').read().splitlines():
            if line.startswith('MX_APIKEY'):
                k = line.split('=', 1)[1].strip().strip('"').strip("'")
                if k and k not in keys:
                    keys.append(k)
    except Exception:
        pass
    if MX_APIKEY and MX_APIKEY not in keys:
        keys.insert(0, MX_APIKEY)
    return keys


_MX_KEYS = _load_mx_keys()
_MX_KEY_I = 0   # 上次成功的 key 序号


# ================= 妙想API =================

def mx_select(keyword, retries=3):
    """妙想选股查询。多 key 轮换: status=113(日额度用尽) → 自动切下一把 key。"""
    global _MX_KEY_I
    if not _MX_KEYS:
        return None, "MX_APIKEY 未设置"
    for koff in range(len(_MX_KEYS)):
        ki = (_MX_KEY_I + koff) % len(_MX_KEYS)
        key = _MX_KEYS[ki]
        for attempt in range(retries + 1):
            try:
                r = requests.post(MX_API_URL,
                    json={"keyword": keyword},
                    headers={"Content-Type": "application/json", "apikey": key},
                    timeout=25)
                d = r.json()
                if d.get('status') == 113:       # 日额度用尽 → 换 key
                    print(f"  (key#{ki+1} 额度用尽, 切换下一把)")
                    break
                if d.get('status') == 112:
                    if attempt < retries:
                        time.sleep(2 * (attempt + 1))
                        continue
                    return None, f"频率限制 (尝试{retries+1}次)"
                if d.get('status') != 0:
                    return None, f"API error: {d.get('message','unknown')}"
                if ki != _MX_KEY_I:
                    _MX_KEY_I = ki
                    print(f"  (已切换到 key#{ki+1})")
                partial = d.get('data', {}).get('data', {}).get('partialResults', '')
                rows = parse_mx_table(partial)
                return rows, d
            except Exception as e:
                if attempt < retries:
                    time.sleep(2)
                    continue
                return None, f"请求失败: {e}"
    return None, f"所有 {len(_MX_KEYS)} 把 key 额度均已用尽"


def parse_mx_table(partial_text):
    if not partial_text:
        return []
    lines = [l.strip() for l in partial_text.split('\n') if l.strip()]
    if len(lines) < 3:
        return []
    header_line = None
    data_start = 0
    for i, line in enumerate(lines):
        if line.startswith('|') and not set(line.replace('|', '').replace('-', '')).issubset({'-'}):
            header_line = line
            data_start = i + 1
            break
    if not header_line:
        return []
    while data_start < len(lines):
        line = lines[data_start]
        if line.startswith('|') and set(line.replace('|', '').replace('-', '')).issubset({'-'}):
            data_start += 1
        else:
            break
    headers = [h.strip() for h in header_line.split('|') if h.strip()]
    header_map = {}
    for idx, h in enumerate(headers):
        h_clean = re.sub(r'\(.*?\)', '', h).strip()
        header_map[idx] = h_clean
    results = []
    for line in lines[data_start:]:
        if not line.startswith('|'):
            continue
        parts = [p.strip() for p in line.split('|') if p.strip()]
        item = {}
        for i, part in enumerate(parts):
            if i in header_map:
                item[header_map[i]] = part
        if item:
            results.append(item)
    return results


# ================= 工具函数 =================

def parse_num(s):
    if not s: return 0.0
    s = str(s).replace(',', '').replace(' ', '')
    if not s: return 0.0
    multi = 1
    if '万亿' in s:
        multi = 1e12; s = s.replace('万亿', '').replace('元', '')
    elif '亿' in s:
        multi = 1e8; s = s.replace('亿', '').replace('元', '')
    elif '万' in s:
        multi = 1e4; s = s.replace('万', '').replace('元', '')
    elif '元' in s:
        s = s.replace('元', '')
    try:
        return float(s) * multi
    except:
        return 0.0


def parse_pct(s):
    if not s: return 0.0
    s = str(s).replace('%', '').replace(' ', '')
    try:
        return float(s)
    except:
        return 0.0


def is_st(name):
    return name and (name.startswith('*ST') or name.startswith('ST'))


def is_new(name):
    return name and (name.startswith('N') or name.startswith('C'))


def is_mb(code):
    return code.startswith('00') or code.startswith('60')


def is_cyb(code):
    return code.startswith('30')


def is_kcb(code):
    return code.startswith('68')


def is_bj(code):
    return code.startswith('8') or code.startswith('4') or code.startswith('92')


def fmt_amt(amount):
    if amount >= 1e8:
        return f"{amount/1e8:.2f}亿"
    elif amount >= 1e4:
        return f"{amount/1e4:.0f}万"
    return f"{amount:.0f}"


def item_from(row):
    """从一行结果里取候选股票的关键字段，返回 None 跳过无效行"""
    code = str(row.get('代码', '')).strip()
    name = str(row.get('名称', '')).strip()
    if not (code and re.fullmatch(r'\d{6}', code)):
        return None
    # 竞价/当前涨跌幅
    jp_pct = parse_pct(row.get('集合竞价涨跌幅', '0'))
    cur_pct = parse_pct(row.get('涨跌幅', '0'))
    pct = jp_pct if jp_pct != 0 else cur_pct
    price = parse_num(row.get('最新价', '0'))
    jp_amt = parse_num(row.get('集合竞价成交额', '0'))
    amt = jp_amt if jp_amt > 0 else parse_num(row.get('成交额', '0'))
    turnover = parse_pct(row.get('换手率', '0'))
    # 昨成交额（低吸系列用）
    y_amt = parse_num(row.get('成交额', row.get('昨日成交额', '0')))
    return {'code': code, 'name': name, 'pct': round(pct, 2), 'price': price,
            'amt': amt, 'turnover': turnover, 'y_amt': y_amt}


def collect(rows):
    """把查询结果转成非空候选列表"""
    out = []
    for r in rows or []:
        it = item_from(r)
        if it:
            out.append(it)
    return out


# ================= 12个战法（select_* 取榜单，rank_* 本地排序）=================

def select_a():
    rows, _ = mx_select("今日集合竞价换手率乘以竞价涨幅最高的20只A股")
    c = [it for it in collect(rows) if it and not is_st(it['name']) and not is_new(it['name'])]
    c.sort(key=lambda x: x['turnover'] * abs(x['pct']) if x['turnover'] > 0 else 0, reverse=True)
    return c[:10]


def select_e():
    rows, _ = mx_select("今日集合竞价成交额最高的30只主板A股")
    c = [it for it in collect(rows) if it and is_mb(it['code']) and not is_st(it['name']) and not is_new(it['name'])]
    c.sort(key=lambda x: x['amt'], reverse=True)
    return c[:5]


def select_r():
    rows, _ = mx_select("昨日涨停且今日集合竞价涨幅大于1%的A股")
    c = [it for it in collect(rows) if it and not is_st(it['name'])
         and not is_kcb(it['code']) and not is_bj(it['code'])
         and it['price'] < 30 and it['pct'] > 1]
    c.sort(key=lambda x: x['pct'], reverse=True)
    return c[:10]


def select_b():
    rows, _ = mx_select("昨日涨停且今日集合竞价涨幅大于0%的A股")
    c = [it for it in collect(rows) if it and not is_st(it['name']) and not is_new(it['name']) and it['pct'] > 0]
    c.sort(key=lambda x: x['pct'], reverse=True)
    return c[:10]


def select_mb_first():
    rows, _ = mx_select("今日集合竞价涨幅大于1%的主板A股")
    c = [it for it in collect(rows) if it and is_mb(it['code']) and not is_st(it['name']) and not is_new(it['name']) and it['pct'] > 1]
    c.sort(key=lambda x: x['pct'], reverse=True)
    return c[:10]


def select_cyb_first():
    rows, _ = mx_select("今日集合竞价涨幅大于2%的创业板A股")
    c = [it for it in collect(rows) if it and is_cyb(it['code']) and not is_st(it['name']) and not is_new(it['name']) and it['pct'] > 2]
    c.sort(key=lambda x: x['pct'], reverse=True)
    return c[:10]


def select_cyb_strong():
    rows, _ = mx_select("今日集合竞价涨幅大于2%的创业板A股")
    c = [it for it in collect(rows) if it and is_cyb(it['code']) and not is_st(it['name']) and not is_new(it['name']) and it['pct'] > 2]
    c.sort(key=lambda x: (abs(x['pct']) * (x['amt'] / 1e8)) if x['amt'] else 0, reverse=True)
    return c[:10]


def select_platform():
    rows, _ = mx_select("昨日涨停且今日集合竞价涨幅大于2%的创业板或科创板或北交所A股")
    c = [it for it in collect(rows) if it and (is_cyb(it['code']) or is_kcb(it['code']) or is_bj(it['code']))
         and not is_st(it['name']) and it['pct'] > 2]
    c.sort(key=lambda x: x['pct'], reverse=True)
    return c[:10]


def select_f():
    rows, _ = mx_select("昨日曾涨停的今日集合竞价成交额最高的主板A股")
    c = [it for it in collect(rows) if it and is_mb(it['code']) and not is_st(it['name'])]
    c.sort(key=lambda x: x['amt'], reverse=True)
    return c[:5]


def _low_buy(kw, min_a, max_a):
    rows, _ = mx_select(kw)
    c = [it for it in collect(rows) if it and not is_st(it['name'])]
    # 低吸：竞价企稳（不过热不过冷）
    c = [it for it in c if -2 <= it['pct'] <= 3]
    out = []
    for it in c:
        yt = it['y_amt'] if it['y_amt'] > 0 else it['amt']
        if min_a is not None and yt < min_a: continue
        if max_a is not None and yt >= max_a: continue
        if yt <= 0: continue
        out.append(it)
    out.sort(key=lambda x: x['y_amt'] if x['y_amt'] > 0 else x['amt'], reverse=True)
    return out[:5]


def select_big():
    return _low_buy("近十日有过涨停板且昨日成交额大于20亿元的A股", 20e8, None)


def select_mid():
    return _low_buy("近十日有过涨停板且昨日成交额大于5亿元小于20亿元的A股", 5e8, 20e8)


def select_small():
    return _low_buy("近十日有过涨停板且昨日成交额小于5亿元的A股", 0, 5e8)


# ================= 综合评分 =================

def limit_up_pct(code, name=''):
    """该股涨停幅度(%) — 用于判断竞价是否已封在涨停价上(一字/竞价涨停 = 买不进)"""
    c = str(code)
    if 'ST' in str(name).upper():
        return 5.0
    if c.startswith(('300', '301', '688')):
        return 20.0
    if c.startswith(('43', '83', '87', '92')):
        return 30.0
    return 10.0


def score_picks(stats):
    vote = {}
    for zname, rlist in stats:
        for i, item in enumerate(rlist):
            code = item['code']
            if code not in vote:
                vote[code] = {
                    'code': code, 'name': item['name'], 'total_votes': 0,
                    'weighted_score': 0, 'pct': item['pct'], 'amt': item['amt'],
                    'reasons': [], 'best_rank': 999,
                }
            v = vote[code]
            rank_weight = max(10 - i, 1)
            v['total_votes'] += 1
            v['weighted_score'] += rank_weight
            v['reasons'].append(zname)
            if i < v['best_rank']:
                v['best_rank'] = i
    picks = []
    for code, v in vote.items():
        final = v['total_votes'] * 5 + v['weighted_score']
        if v['pct'] >= 9.5:
            final += 20
        elif v['pct'] >= 5:
            final += 10
        v['final_score'] = final
        # 可买性: 竞价涨幅已贴到涨停价 → 一字板/竞价涨停, 竞价买入基本成交不了
        # (2026-09-14 教训: 精选3只里2只一字板, 当天等于没有可执行标的)
        v['limit_pct'] = limit_up_pct(code, v['name'])
        v['buyable'] = v['pct'] < (v['limit_pct'] - 0.3)
        picks.append(v)
    picks.sort(key=lambda x: x['final_score'], reverse=True)
    return picks[:12]


# ================= 行业/概念查询 =================

_TAG_CACHE = {}

# 非题材型概念黑名单(指数成分/市场标签/技术面标签), 过滤后更聚焦"炒什么"
_TAG_FILTER = [
    '标准普尔', '富时罗素', 'MSCI中国', '上证180_', '上证50', '上证380',
    '沪深300', '中证500', '深证100R', '深证成指', '融资融券', '沪股通',
    '深股通', '转融券标的', '昨日高振幅', '昨日触板', '昨日涨停', '昨日首板',
    '昨日连板', '高送转', '小盘股', '中盘股', '大盘股', '微盘股', '低价股',
    '高价股', '破净股', 'ST股', '次新股', '新股', '预盈预增', '预亏预减',
    '股权激励', '员工持股', '证金持股', '汇金持股', '保险重仓', 'QFII重仓',
    '券商重仓', '社保重仓', '信托重仓', '基金重仓', '机构重仓', '周期股',
]

def fetch_stock_tags(code):
    """查股票的行业分类和概念板块 (妙想API, 带缓存).
    返回 (行业, 概念list) 或 (None, []) 失败时.
    mx_select 返回 (rows, raw_dict): rows 是解析后的表格行.
    """
    if code in _TAG_CACHE:
        return _TAG_CACHE[code]
    industry, concepts = None, []
    try:
        rows, raw = mx_select(f"{code} 所属行业 概念")
        if rows:
            row = rows[0]
            industry = str(row.get('东财行业总分类') or row.get('申万行业分类') or '').strip() or None
            c = str(row.get('概念', '')).strip()
            if c:
                concepts = [x.strip() for x in c.split('、') if x.strip()]
    except Exception:
        pass
    result = (industry, concepts)
    _TAG_CACHE[code] = result
    return result


def fmt_tags(code, max_concepts=5):
    """格式化行业/概念输出: '行业: 电子-半导体 | 概念: 国产芯片、稀土永磁…'"""
    industry, concepts = fetch_stock_tags(code)
    if not industry and not concepts:
        return ""
    parts = []
    if industry:
        # 取最后一级行业名(如 '电子-半导体-半导体材料' -> '半导体材料')
        leaf = industry.split('-')[-1].strip()
        parts.append(f"行业:{leaf}")
    if concepts:
        # 过滤非题材标签, 优先保留有辨识度的概念
        filtered = [x for x in concepts if x not in _TAG_FILTER and not x.endswith('_')]
        if not filtered:
            filtered = concepts[:max_concepts]
        top = filtered[:max_concepts]
        parts.append(f"概念:{'/'.join(top)}")
    return "  ".join(parts)


# ================= 主程序 =================

def run():
    now = datetime.now()
    wd = date.today().weekday()

    print(f"战法竞价选股 v6.1 (12战法+综合评分, 妙想逐战法查询)")
    print(f"{now.strftime('%Y-%m-%d %H:%M')}\n")

    if wd >= 5:
        msg = "⏸ 周末非交易日"
        with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
            f.write(f"【战法选股】{TODAY_STR}\n{msg}\n")
        open(os.path.join(BASE_DIR, "zhanfa_ready"), "w").close()
        print(msg); return

    if now.hour < 9 or (now.hour == 9 and now.minute < 25):
        msg = "⏰ 9:25前竞价未结束"
        with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
            f.write(f"【战法选股】{TODAY_STR}\n{msg}\n")
        print(msg); return

    # 逐战法拉取（带间隔避免频率限制）
    jobs = [
        ("A", select_a), ("E", select_e), ("R", select_r), ("B", select_b),
        ("主板首板", select_mb_first), ("弹性首板1", select_cyb_first),
        ("弹性首板2", select_cyb_strong), ("弹性反包", select_platform),
        ("F炸板", select_f), ("大容量低吸", select_big),
        ("中容量低吸", select_mid), ("小容量低吸", select_small),
    ]
    stats = []
    total_codes = set()
    for nm, fn in jobs:
        try:
            res = fn()
        except Exception as e:
            print(f"  {nm}: ❌ {e}")
            res = []
        stats.append((_NM.get(nm, nm), res))
        for it in res:
            total_codes.add(it['code'])
        print(f"  {nm}: {len(res)} 只")
        time.sleep(1.5)

    # 综合评分
    print("\n综合评分...")
    all_picks = score_picks(stats)
    pickable = [p for p in all_picks if p.get('buyable')]
    blocked = [p for p in all_picks if not p.get('buyable')]
    top = pickable[:3]
    print(f"  覆盖{len(total_codes)}只(去重) | 可买精选: {[(p['name'], p['final_score']) for p in top]}")
    if blocked:
        print(f"  已排除买不进(竞价涨停): {[p['name'] for p in blocked[:5]]}")

    # 汇总统计
    all_rows = []
    for v in stats:
        all_rows += v[1]
    dfset = {it['code']: it for it in all_rows}

    # ====== 输出 ======
    lines = [
        f"📊 战法选股（12战法精选）{TODAY_STR} {now.strftime('%H:%M')}",
        "",
        f"共覆盖 {len(total_codes)} 只标的（去重）｜可买精选 Top3",
        "",
        "━━━━━━ 今日精选（已剔除竞价涨停买不进的）━━━━━━",
    ]
    if top:
        seen = set()
        for i, p in enumerate(top[:3]):
            if p['code'] in seen:
                continue
            seen.add(p['code'])
            arr = "📈" if p['pct'] > 0 else "📉"
            lines.append("")
            medal = ["🥇", "🥈", "🥉"][i] if i < 3 else "•"
            lines.append(f"{medal} {p['name']}（{p['code']}） {arr}{p['pct']:+.2f}%")
            lines.append(f"　└ 评分 {p['final_score']}｜{p['total_votes']} 个战法选中")
            reasons = " + ".join(p['reasons'][:4])
            if len(p['reasons']) > 4:
                reasons += f" +{len(p['reasons'])-4}"
            lines.append(f"　└ 选股逻辑：{reasons}")
            # 行业/概念
            tags = fmt_tags(p['code'])
            if tags:
                lines.append(f"　└ 🏷 {tags}")
    else:
        lines.append("  (暂无可选标的)")
    if blocked:
        lines.append("")
        lines.append("⚠️ 评分高但竞价就涨停（买不进，仅观察不做）:")
        for p in blocked[:3]:
            lines.append(f"　· {p['name']}（{p['code']}） {p['pct']:+.2f}% 评分{p['final_score']}")
    lines.append("")

    # A/E/R 明细
    def find_res(name):
        for nm, rr in stats:
            if nm == name:
                return rr
        return []

    r0 = find_res("A战法")
    r1 = find_res("E战法")
    r2 = find_res("R弱转强")

    lines.append("━━━ A战法绝杀 TOP10 ━━━")
    lines.append("(竞价换手×竞价涨幅 剔除新股ST)")
    for i, s in enumerate(r0):
        arr = "↑" if s['pct'] > 0 else "↓"
        lines.append(f"{i+1}. {s['name']}({s['code']}) {arr} {s['pct']:+.2f}% 强度{round(s['turnover']*abs(s['pct']),2)}")
    lines.append("")

    lines.append("━━━ E战法 主板TOP5 ━━━")
    lines.append("(主板非ST 按竞价成交额)")
    for i, s in enumerate(r1):
        lines.append(f"{i+1}. {s['name']}({s['code']}) 竞价{fmt_amt(s['amt'])} {s['pct']:+.2f}%")
    lines.append("")

    lines.append("━━━ R弱转强 TOP10 ━━━")
    lines.append("(昨涨停+今竞价>1% 价<30)")
    if r2:
        for i, s in enumerate(r2):
            lines.append(f"{i+1}. {s['name']}({s['code']}) 价{s['price']:.2f} {s['pct']:+.2f}%")
    else:
        lines.append("  今日无符合条件弱转强")
    lines.append("")

    # 其他战法亮点
    lines.append("━━━ 其他战法亮点 ━━━")
    for nm, rr in stats:
        if nm in ("A战法", "E战法", "R弱转强") or not rr:
            continue
        lines.append(f"· {nm}: {rr[0]['name']}({rr[0]['code']}) {rr[0]['pct']:+.2f}%")
    lines.append("")
    lines.append("数据: 妙想API | 12战法交叉评分")

    result = "\n".join(lines)
    print("\n" + result)

    with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
        f.write(result)
    open(os.path.join(BASE_DIR, "zhanfa_ready"), "w").close()

    # ── 台账：记录当日竞价精选 3 只（供复盘脚本算实际表现）──
    # ⚠️ 只在**当天首次运行**时写（通常是 9:25 那次）；否则盘中手动重跑会把台账
    #    覆盖成盘中快照，复盘口径就错了。需要强制重写用 MX_LEDGER_FORCE=1。
    try:
        import csv as _csv, os as _os
        _led = os.path.join(BASE_DIR, "ledger")
        _os.makedirs(_led, exist_ok=True)
        _ds = TODAY_STR.replace('-', '')
        _lp = f'{_led}/mx_{_ds}.csv'
        if _os.path.exists(_lp) and not _os.environ.get('MX_LEDGER_FORCE'):
            print(f"  台账已存在(当日首次运行已记录): ledger/mx_{_ds}.csv")
        else:
            with open(_lp, 'w', newline='', encoding='utf-8') as f:
                w = _csv.writer(f)
                w.writerow(['date', 'rank', 'code', 'name', 'score', 'pct_jp', 'votes', 'reasons'])
                for _i, _p in enumerate(top[:3], 1):
                    w.writerow([TODAY_STR, _i, _p['code'], _p['name'], _p['final_score'],
                                _p['pct'], _p['total_votes'], '+'.join(_p['reasons'])])
            print(f"  台账已写: ledger/mx_{_ds}.csv")
    except Exception as _e:
        print(f"  (台账写入失败, 忽略: {_e})")

    print(f"\n✅ 输出 -> {OUTPUT_FILE}")


_NM = {
    "A": "A战法", "E": "E战法", "R": "R弱转强", "B": "B翘尾",
    "主板首板": "主板首板抢筹", "弹性首板1": "弹性首板1", "弹性首板2": "弹性首板2",
    "弹性反包": "弹性平台反包", "F炸板": "F炸板反包", "大容量低吸": "大容量低吸",
    "中容量低吸": "中容量低吸", "小容量低吸": "小容量低吸",
}


if __name__ == '__main__':
    run()
