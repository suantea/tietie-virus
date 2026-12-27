#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
艾滋防疫·暗夜博弈局 —— 机制层蒙特卡洛平衡仿真
================================================
唯一真源：../规则书/（下称"规则"，引用条款即为文档编号）

定位
----
本脚本只模拟**机制层**：规则条文写死的数值骨架。不含 AI 发言、不建模
"谁更能忽悠"、"悍跳/对跳"、"诈身份"。凡是需要发言才能发生的事，一律
收敛成 1 个显式旋钮并做敏感性扫描，不偷偷塞进默认值里。

因此本脚本回答的是：**"规则本身（去掉嘴）是狼优还是好人优"**，
而不是"这套游戏好玩不好玩 / 高手赢面多大"。

用法
----
    python3 sim.py                          # 主表：6 个配置 × 20000 局
    python3 sim.py --runs 50000             # 自定义局数
    python3 sim.py --suite sensitivity      # 敏感性扫描
    python3 sim.py --suite ablation         # 角色消融（谁是数值噪音）
    python3 sim.py --suite tuning           # 反推 50:50 需要什么参数
    python3 sim.py --suite all --json out.json

机制清单（每条都能在规则里找到出处）
------------------------------------
M1  暴露标记：当夜平安，不告知本人（FAQ 1），次夜升级为潜伏感染，
    第二日投票结束后发病出局（§4）。=> 固定 2 夜延迟，无方差。
M2  PEP：仅暴露当夜有效，次日起永久失效（§2.3、§3 医师、§4.2）。
M3  医师 1 毒 1 解，同一晚不可双开（§3 医师）；误杀刺客则爆雷反噬（§3 医师·特殊联动）。
M4  筛查员查阵营，**查窗口期好人仍返回"健康"**（§3 筛查员·关键平衡设定、FAQ 5）。
M5  免疫卫士：发病出局 / 投票出局可开枪；被毒死、被自爆带走、被刺客误伤不可开枪（§3 卫士）。
M6  刺客：全局 1 次，仅白天发言阶段，自身出局带走 1 名病毒阵营；错选好人则技能空放（§3 刺客）。
M7  体质豁免居民：被投票投出时免死，此后永久失去投票权；发病/消杀/自爆不可豁免（§3 体质豁免）。
M8  高阶伪善潜伏者：全局 1 次自爆带人，**首个白天禁止**；不能服 ART（§3 高阶）。
M9  普通潜伏者 ART：当夜放弃传播，自身绝对安全；若当晚被筛查员查验则直接暴露身份（§3 普通潜伏者）。
M10 胜负：好人=病毒全灭；狼=神职全灭 或 病毒存活≥防疫存活（§6）。

行动启发式（H 开头，全部是"随机/启发式"，不含博弈最优）
------------------------------------------------------
H1 狼队夜间协商指定 1 名健康玩家暴露（不叠加同一人，FAQ 2）。
H2 好人投票：有"公开确认的狼"则集火；否则活人中加权随机（已公开洗清者权重 0.1）。
H3 狼人投票：全队统一票同一名好人（不知道身份，均匀随机）。
H4 筛查员 smart：优先查没查过的人；random：全随机（会重复查自己人）。
H5 医师：有暴露就按 pep_timing 概率用 PEP；无情报时按 poison_hit 命中率下毒。
H6 卫士开枪：有公开狼则打它；否则按 hunter_smart 命中狼，未中则误伤好人。
H7 刺客：dominant=永不发动（见报告：机制上被投票严格支配）。
H8 高阶：满足 (狼数+1≥好人数) 或 自己已被公开确认 时自爆带走好人。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from dataclasses import dataclass, replace
from multiprocessing import Pool

# ================================================================ 角色
WOLF_N, WOLF_H, SEER, DOCTOR, HUNTER, ASSASSIN, EXEMPT, CIVILIAN, DUMMY = range(9)

RNAME = {
    WOLF_N: "普通潜伏者",
    WOLF_H: "高阶伪善潜伏者",
    SEER: "健康筛查员",
    DOCTOR: "急诊防疫医师",
    HUNTER: "抗体免疫卫士",
    ASSASSIN: "防疫破局刺客",
    EXEMPT: "体质豁免居民",
    CIVILIAN: "普通健康市民",
    DUMMY: "空白神职(无技能)",
}
WOLF_ROLES = frozenset((WOLF_N, WOLF_H))
# 规则 §7 明示"神职"= 筛查员/医师/免疫卫士/刺客/体质豁免居民
GOD_ROLES = frozenset((SEER, DOCTOR, HUNTER, ASSASSIN, EXEMPT, DUMMY))


# ================================================================ 配置
@dataclass(frozen=True)
class Cfg:
    name: str
    wolves_n: int
    wolves_h: int
    gods: tuple
    civilians: int

    # ---- 机制旋钮（改这些 = 改规则数值或改"发言层"假设） ----
    exposures: int = 1          # 狼队每夜制造高危暴露的人数（规则原文=1）
    onset_days: int = 1         # 暴露→发病延迟天数（规则原文=1；0=回退成经典"夜杀"）
    pep_timing: float = 1.0     # ① 暴露当夜医师真的用 PEP 的概率
    poison_hit: float = 0.33    # ② 无情报时毒药命中狼的概率
    poison_night: int = 3       # 无情报时医师第几夜下毒
    seer_strategy: str = "smart"  # ③ smart=不重复查 / random=全随机
    art_prob: float = 0.0       # ④ 普通潜伏者当夜改服 ART 的概率
    p_reveal: float = 0.55      # ⑤ 【发言层代理】查验/身份信息真正被全场采信的概率
    reveal_on_death: bool = True  # 狼死后身份是否公开（规则未写，做敏感性）
    wolf_bloc: bool = True      # 狼队统一票 vs 散票
    assassin_mode: str = "dominant"  # 主表用理性默认:dominant=永不放(见报告:放了是负收益)
    hunter_smart: float = 0.35  # 无公开狼时卫士开枪命中狼的概率
    high_bomb: bool = True      # 高阶是否用自爆
    exempt_on: bool = True      # 体质豁免技能是否生效（消融用）
    exempt_vs_shot: bool = False  # 规则漏洞：卫士/自爆开枪是否也被豁免（原文只写"投票投出"）

    @property
    def n(self) -> int:
        return self.wolves_n + self.wolves_h + len(self.gods) + self.civilians


def build_deck(cfg: Cfg) -> list:
    deck = [WOLF_N] * cfg.wolves_n + [WOLF_H] * cfg.wolves_h
    deck += list(cfg.gods) + [CIVILIAN] * cfg.civilians
    return deck


def make_cfgs() -> list:
    """6 个配置：修正版（平民补齐到 8/10/12）+ 原稿字面版（实际 7/9/11）。"""
    return [
        Cfg("8人 修正版", 1, 1, (SEER, DOCTOR, HUNTER), 3),
        Cfg("8人 原稿版(7人)", 1, 1, (SEER, DOCTOR, HUNTER), 2),
        Cfg("10人 修正版", 2, 1, (SEER, DOCTOR, HUNTER, ASSASSIN), 3),
        Cfg("10人 原稿版(9人)", 2, 1, (SEER, DOCTOR, HUNTER, ASSASSIN), 2),
        Cfg("12人 修正版", 2, 1, (SEER, DOCTOR, HUNTER, ASSASSIN, EXEMPT), 4),
        Cfg("12人 原稿版(11人)", 2, 1, (SEER, DOCTOR, HUNTER, ASSASSIN, EXEMPT), 3),
    ]


# ================================================================ 单局
def run_game(cfg: Cfg, rng: random.Random):
    roles = build_deck(cfg)
    n = len(roles)
    rng.shuffle(roles)

    alive = [True] * n
    exposed = [False] * n      # 窗口期（当夜平安，次夜升级）
    onset = [False] * n        # 潜伏感染，当日投票后发病
    votes_lost = [False] * n   # 体质豁免居民免死后永久失票
    exempt_used = [False] * n
    checked = [False] * n
    expose_day = [-1] * n

    public_wolf = set()        # 被公开确认的潜伏者
    cleared = set()            # 被公开洗清的好人

    pep_left = 1
    poison_left = 1
    assassin_left = 1 if ASSASSIN in roles else 0
    bomb_left = 1 if (cfg.high_bomb and WOLF_H in roles) else 0

    idx = {}
    for i, r in enumerate(roles):
        idx.setdefault(r, []).append(i)

    days = 0
    first_day_deaths = 0
    exp_rounds = 0
    exp_deaths = 0
    exp_events = 0
    pep_saved = 0
    guard = 0

    def n_side(want_wolf: bool) -> int:
        return sum(1 for i in range(n)
                   if alive[i] and (roles[i] in WOLF_ROLES) == want_wolf)

    def check_end():
        w, g = n_side(True), n_side(False)
        if w == 0:
            return "good"
        if w >= g:
            return "wolf"
        if sum(1 for i in range(n) if alive[i] and roles[i] in GOD_ROLES) == 0:
            return "wolf"
        return None

    def kill(i):
        """真正的出局（不含豁免判定）"""
        alive[i] = False
        exposed[i] = False
        onset[i] = False

    def on_vote_out(i, day):
        """投票出局：先过体质豁免"""
        nonlocal first_day_deaths
        if roles[i] == EXEMPT and cfg.exempt_on and not exempt_used[i]:
            exempt_used[i] = True
            votes_lost[i] = True
            return
        kill(i)
        if day == 1:
            first_day_deaths += 1
        if cfg.reveal_on_death and roles[i] in WOLF_ROLES:
            public_wolf.add(i)
        if roles[i] == HUNTER:
            hunter_shoot(i)

    def on_onset_out(i, day):
        """发病出局：不可豁免"""
        nonlocal first_day_deaths, exp_rounds, exp_deaths
        lived = days - expose_day[i] + 1   # 从被标记那夜起已活过的完整轮数
        kill(i)
        exp_rounds += lived
        exp_deaths += 1
        if day == 1:
            first_day_deaths += 1
        if roles[i] == HUNTER:
            hunter_shoot(i)

    def hunter_shoot(dead_i):
        """M5：仅发病/投票出局可开枪"""
        pool = [i for i in range(n) if alive[i]]
        if not pool:
            return
        pw = [i for i in pool if i in public_wolf and alive[i]]
        if pw:
            t = rng.choice(pw)
        elif rng.random() < cfg.hunter_smart:
            ws = [i for i in pool if roles[i] in WOLF_ROLES]
            t = rng.choice(ws) if ws else rng.choice(pool)
        else:
            gs = [i for i in pool if roles[i] not in WOLF_ROLES]
            t = rng.choice(gs) if gs else rng.choice(pool)
        if roles[t] == EXEMPT and cfg.exempt_on and cfg.exempt_vs_shot \
                and not exempt_used[t]:
            exempt_used[t] = True
            votes_lost[t] = True
            return
        kill(t)

    while True:
        guard += 1
        if guard > 80:      # 兜底，正常 4-8 轮必结束
            return ("good", days, first_day_deaths, exp_rounds, exp_deaths,
                    exp_events, pep_saved)
        days += 1

        # ---------------- 夜晚 ----------------
        # M1 次夜升级：窗口期 → 潜伏感染
        for i in range(n):
            if alive[i] and exposed[i]:
                exposed[i] = False
                onset[i] = True

        wolves = [i for i in range(n) if alive[i] and roles[i] in WOLF_ROLES]

        # H1 / M9 狼队行动
        targets = []
        if wolves:
            art_wo = {w for w in wolves
                      if roles[w] == WOLF_N and rng.random() < cfg.art_prob}
            actors = [w for w in wolves if w not in art_wo]
            if actors:
                pool = [i for i in range(n)
                        if alive[i] and roles[i] not in WOLF_ROLES
                        and not exposed[i] and not onset[i]]
                rng.shuffle(pool)
                targets = pool[:cfg.exposures]

        # M4 / H4 筛查员
        for s in idx.get(SEER, []):
            if not alive[s]:
                continue
            if cfg.seer_strategy == "smart":
                pool = [i for i in range(n) if alive[i] and i != s and not checked[i]]
                if not pool:
                    pool = [i for i in range(n) if alive[i] and i != s]
            else:
                pool = [i for i in range(n) if alive[i] and i != s]
            if not pool:
                continue
            t = rng.choice(pool)
            checked[t] = True
            # M4：筛查只判"本身是否携带病毒"，窗口期好人仍返回健康 → 这里 is_wolf 天然正确
            is_wolf = roles[t] in WOLF_ROLES
            if rng.random() < cfg.p_reveal:
                if is_wolf:
                    public_wolf.add(t)
                else:
                    cleared.add(t)

        # M2 / M3 / H5 医师
        for d in idx.get(DOCTOR, []):
            if not alive[d]:
                continue
            used_pep = False
            if targets and pep_left > 0 and rng.random() < cfg.pep_timing:
                targets = targets[1:]      # M2：只挡当夜，且只挡 1 人
                pep_left = 0
                pep_saved += 1
                used_pep = True

            if poison_left > 0 and not used_pep:
                pw = [i for i in public_wolf if alive[i]]
                if pw:
                    t = rng.choice(pw)
                elif days >= cfg.poison_night:
                    if rng.random() < cfg.poison_hit:
                        wl = [i for i in range(n) if alive[i] and roles[i] in WOLF_ROLES]
                        if not wl:
                            continue
                        t = rng.choice(wl)
                    else:
                        gl = [i for i in range(n) if alive[i]
                              and roles[i] not in WOLF_ROLES]
                        if not gl:
                            continue
                        t = rng.choice(gl)
                else:
                    t = None
                if t is not None and alive[t]:
                    poison_left = 0
                    if roles[t] == ASSASSIN:
                        kill(t)      # M3：误杀刺客 → 爆雷反噬，医师一并出局
                        kill(d)
                    else:
                        kill(t)      # 消杀不可被体质豁免；被毒死不能开枪（M5）

        # M1 曝光结算
        for t in targets:
            if not alive[t]:
                continue
            exp_events += 1
            expose_day[t] = days
            if cfg.onset_days == 0:
                kill(t)
                exp_deaths += 1
                if roles[t] == HUNTER:
                    hunter_shoot(t)
            else:
                exposed[t] = True

        e = check_end()
        if e:
            return (e, days, first_day_deaths, exp_rounds, exp_deaths,
                    exp_events, pep_saved)

        # ---------------- 白天 ----------------
        # M8 高阶自爆（首个白天禁止）
        if bomb_left and days >= 2:
            for h in idx.get(WOLF_H, []):
                if not alive[h]:
                    continue
                w, g = n_side(True), n_side(False)
                if (w + 1 >= g) or (h in public_wolf):
                    pool = [i for i in range(n) if alive[i] and roles[i] not in WOLF_ROLES]
                    if pool:
                        gods = [i for i in pool if roles[i] in GOD_ROLES]
                        t = rng.choice(gods) if gods else rng.choice(pool)
                        bomb_left = 0
                        kill(h)
                        kill(t)     # 自爆带走不可豁免；卫士不能开枪（M5）
                        e = check_end()
                        if e:
                            return (e, days, first_day_deaths, exp_rounds,
                                    exp_deaths, exp_events, pep_saved)

        # M6 / H7 刺客
        if assassin_left and days >= 2 and cfg.assassin_mode != "dominant":
            for a in idx.get(ASSASSIN, []):
                if not alive[a]:
                    continue
                t = None
                if cfg.assassin_mode == "public":
                    pw = [i for i in public_wolf if alive[i]]
                    if pw:
                        t = rng.choice(pw)
                elif cfg.assassin_mode == "yolo":
                    if 2 <= days <= 4 and rng.random() < 0.5:
                        pool = [i for i in range(n) if alive[i] and i != a]
                        if pool:
                            t = rng.choice(pool)
                if t is not None:
                    assassin_left = 0
                    kill(a)
                    if roles[t] in WOLF_ROLES:
                        kill(t)
                        public_wolf.add(t)
                    e = check_end()
                    if e:
                        return (e, days, first_day_deaths, exp_rounds,
                                exp_deaths, exp_events, pep_saved)

        # H2 / H3 投票
        voters = [i for i in range(n) if alive[i] and not votes_lost[i]]
        if voters:
            tally = [0] * n
            goods_alive = [i for i in range(n) if alive[i] and roles[i] not in WOLF_ROLES]
            w_bloc_target = rng.choice(goods_alive) if goods_alive else None
            for v in voters:
                if roles[v] in WOLF_ROLES:
                    if w_bloc_target is not None:
                        if cfg.wolf_bloc:
                            tally[w_bloc_target] += 1
                        else:
                            cand = [i for i in goods_alive if i != v] or [w_bloc_target]
                            tally[rng.choice(cand)] += 1
                    continue
                cand = [i for i in range(n) if alive[i] and i != v]
                if not cand:
                    continue
                pw = [i for i in cand if i in public_wolf]
                if pw:
                    tally[rng.choice(pw)] += 1
                else:
                    wts = [0.1 if i in cleared else 1.0 for i in cand]
                    tally[rng.choices(cand, weights=wts, k=1)[0]] += 1
            mx = max(tally)
            if mx > 0:
                tied = [i for i in range(n) if tally[i] == mx]
                on_vote_out(rng.choice(tied), days)

        # M1 发病出局（投票结束后）
        for i in range(n):
            if alive[i] and onset[i]:
                on_onset_out(i, days)

        e = check_end()
        if e:
            return (e, days, first_day_deaths, exp_rounds, exp_deaths,
                    exp_events, pep_saved)


# ================================================================ 批量
def _worker(args):
    cfg, runs, seed = args
    rng = random.Random(seed)
    good = days = first = er = ed = ee = pep = 0
    for _ in range(runs):
        w, d, fd, r_, e_d, e_e, p_ = run_game(cfg, rng)
        if w == "good":
            good += 1
        days += d
        first += fd
        er += r_
        ed += e_d
        ee += e_e
        pep += p_
    return (good, days, first, er, ed, ee, pep, runs)


def wilson(k: int, n: int):
    p = k / n
    z = 1.96
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - r) / d, (c + r) / d)


def simulate(cfg: Cfg, runs: int, workers: int = 10, seed: int = 20261104) -> dict:
    chunks = max(1, workers)
    per, rem = divmod(runs, chunks)
    tasks = [(cfg, per + (1 if i < rem else 0), seed + i * 7919) for i in range(chunks)]
    tasks = [t for t in tasks if t[1] > 0]
    with Pool(len(tasks)) as pool:
        res = pool.map(_worker, tasks)
    good = sum(r[0] for r in res)
    days = sum(r[1] for r in res)
    first = sum(r[2] for r in res)
    er = sum(r[3] for r in res)
    ed = sum(r[4] for r in res)
    ee = sum(r[5] for r in res)
    pep = sum(r[6] for r in res)
    lo, hi = wilson(good, runs)
    return {
        "name": cfg.name,
        "players": cfg.n,
        "runs": runs,
        "good_win": good / runs,
        "ci": (lo, hi),
        "wolf_win": 1 - good / runs,
        "avg_days": days / runs,
        "first_deaths": first / runs,
        "first_share": (first / runs) / cfg.n,
        "exposed_rounds": (er / ed) if ed else float("nan"),
        "exposed_death_rate": ed / runs,
        "exposures": ee / runs,
        "exposure_conv": (ed / ee) if ee else float("nan"),
        "pep_used": pep / runs,
        "cfg": cfg,
    }


# ================================================================ 报告片段
def pct(x):
    return f"{x * 100:.2f}%"


def t_main(rows):
    L = ["| 配置 | 实际人数 | 好人胜率 (95% CI) | 病毒胜率 | 平均轮数 | 首日出局人数占比 | 被暴露者平均存活轮数 | 每局暴露人次 | 暴露转化率 | PEP 使用次数 |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lo, hi = r["ci"]
        L.append(f"| {r['name']} | {r['players']} | **{pct(r['good_win'])}** "
                 f"({lo*100:.2f}–{hi*100:.2f}) | {pct(r['wolf_win'])} | "
                 f"{r['avg_days']:.2f} | {pct(r['first_share'])} "
                 f"({r['first_deaths']:.2f}人) | {r['exposed_rounds']:.2f} | "
                 f"{r['exposures']:.2f} | {pct(r['exposure_conv'])} | "
                 f"{r['pep_used']:.2f} |")
    return "\n".join(L)


def t_axis(rows_by_level, levels, label):
    """rows_by_level: [(level_value, [cfg1,cfg2,cfg3 rows])]"""
    sizes = ["8人", "10人", "12人"]
    head = "| 人数档 | " + " | ".join(f"{label}={lv}" for lv in levels) + " | 极差 (pp) |"
    sep = "|---" * (len(levels) + 2) + "|"
    out = [head, sep]
    for i, s in enumerate(sizes):
        vals = [rows_by_level[j][1][i]["good_win"] for j in range(len(levels))]
        rng_pp = (max(vals) - min(vals)) * 100
        cells = " | ".join(pct(v) for v in vals)
        out.append(f"| {s} | {cells} | {rng_pp:+.2f} |")
    return "\n".join(out)


# ================================================================ 主程序
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=20000)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--seed", type=int, default=20261104)
    ap.add_argument("--suite", default="main",
                    choices=["main", "sensitivity", "ablation", "tuning",
                             "wolfcount", "layouts", "all"])
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    R, W, S = a.runs, a.workers, a.seed
    out = {}
    t0 = time.time()
    base = make_cfgs()
    picks = [base[0], base[2], base[4]]     # 8 / 10 / 12 修正版

    if a.suite in ("main", "all"):
        print(f"## 主表（每档 {R} 局）\n")
        print("### A. 纯机制层（p_reveal=0：信息只有法官知道，不做任何公开认领）\n")
        rows_pure = [simulate(replace(c, p_reveal=0.0), R, W, S) for c in base]
        print(t_main(rows_pure))
        print()
        print("### B. 机制+发言代理 p_reveal=0.55（查验/身份信息 55% 概率被全场采信）\n")
        rows = [simulate(c, R, W, S) for c in base]
        print(t_main(rows))
        print(f"\n[main {time.time()-t0:.1f}s]\n")
        out["main_pure"] = rows_pure
        out["main_speech"] = rows

    if a.suite in ("sensitivity", "all"):
        print("## 敏感性扫描\n")

        def axis(label, levels, mk):
            data = []
            for lv in levels:
                cfgs = [replace(c, name=f"{c.name}·{label}={lv}", **mk(lv)) for c in picks]
                data.append((lv, [simulate(c, R, W, S) for c in cfgs]))
            print(f"### {label}\n")
            print(t_axis(data, levels, label))
            print()
            return data

        s1 = axis("PEP时机", [0.0, 0.5, 1.0], lambda v: {"pep_timing": v})
        s2 = axis("毒命中", [0.0, 0.33, 0.5], lambda v: {"poison_hit": v})
        s3 = axis("筛查策略", ["random", "smart"], lambda v: {"seer_strategy": v})
        s4 = axis("ART服药", [0.0, 0.25, 0.5], lambda v: {"art_prob": v})
        s5 = axis("信息公开率", [0.0, 0.55, 1.0], lambda v: {"p_reveal": v})
        s6 = axis("狼队投票", [False, True], lambda v: {"wolf_bloc": v})
        s7 = axis("尸检公开", [False, True], lambda v: {"reveal_on_death": v})
        s8 = axis("刺客策略", ["dominant", "public", "yolo"],
                  lambda v: {"assassin_mode": v})
        s9 = axis("卫士开枪可否被体质豁免", [False, True],
                  lambda v: {"exempt_vs_shot": v})
        out["sensitivity"] = {
            "PEP时机": [(lv, r) for lv, r in s1],
            "毒命中": [(lv, r) for lv, r in s2],
            "筛查策略": [(lv, r) for lv, r in s3],
            "ART服药": [(lv, r) for lv, r in s4],
            "信息公开率": [(lv, r) for lv, r in s5],
            "狼队投票": [(lv, r) for lv, r in s6],
            "尸检公开": [(lv, r) for lv, r in s7],
            "刺客策略": [(lv, r) for lv, r in s8],
            "卫士开枪可否被体质豁免": [(lv, r) for lv, r in s9],
        }
        print(f"[sensitivity {time.time()-t0:.1f}s]\n")

    if a.suite in ("ablation", "all"):
        print("## 角色消融（干净版）：把该角色换成『空白神职』\n")
        print("> 空白神职仍计入神职数（因此不影响\"神职全灭\"败因），但没有任何技能。"
              "所以 Δ = **该角色技能本身的净价值**，不含神职名额效应。\n")
        out["ablation"] = {}
        for c in (base[0], base[2], base[4]):
            b = simulate(c, R, W, S)
            rows = [b]
            for label, role in (("筛查员换成空白神职", SEER), ("医师换成空白神职", DOCTOR),
                                ("免疫卫士换成空白神职", HUNTER),
                                ("刺客换成空白神职", ASSASSIN),
                                ("体质豁免居民换成空白神职", EXEMPT)):
                if role not in c.gods:
                    continue
                cc = replace(c, name=label,
                             gods=tuple((DUMMY if g == role else g) for g in c.gods))
                rows.append(simulate(cc, R, W, S))
            if c.wolves_h:
                rows.append(simulate(replace(c, name="去掉高阶(换普通潜伏者)",
                                             wolves_n=c.wolves_n + 1, wolves_h=0),
                                     R, W, S))
            if EXEMPT in c.gods:
                rows.append(simulate(replace(c, name="体质豁免技能失效(角色仍在)",
                                             exempt_on=False), R, W, S))
            else:
                rows.append({"name": "（本配置无体质豁免居民，不适用）",
                             "good_win": b["good_win"], "avg_days": b["avg_days"],
                             "_na": True})
            print(f"### {c.name}（基线 {pct(b['good_win'])}）\n")
            L = ["| 消融项 | 好人胜率 | Δ vs 基线 (pp) | 平均轮数 | 判定 |",
                 "|---|---|---|---|---|"]
            for r in rows:
                if r.get("_na"):
                    L.append(f"| {r['name']} | — | — | — | 不适用 |")
                    continue
                d = (r["good_win"] - b["good_win"]) * 100
                if r is b:
                    v = "基线"
                elif abs(d) < 2.0:
                    v = "**机制层无效（<2pp）**"
                elif d > 0:
                    v = "有正贡献"
                else:
                    v = "有负贡献"
                L.append(f"| {r['name']} | {pct(r['good_win'])} | {d:+.2f} | "
                         f"{r['avg_days']:.2f} | {v} |")
            print("\n".join(L))
            print()
            out["ablation"][c.name] = rows
        print(f"[ablation {time.time()-t0:.1f}s]\n")

    if a.suite in ("tuning", "all"):
        print("## 反推 50:50：哪些参数能把胜率拉回中间\n")
        rows = []
        # 8 人档
        c = base[0]
        rows.append(simulate(replace(c, name="8人 基线(1暴/延迟1日)"), R, W, S))
        rows.append(simulate(replace(c, name="8人 暴露→次日发病", onset_days=0), R, W, S))
        rows.append(simulate(replace(c, name="8人 病毒3(2普+1高)", wolves_n=2, civilians=2), R, W, S))
        rows.append(simulate(replace(c, name="8人 病毒3+当晚发病", wolves_n=2, civilians=2,
                                     onset_days=0), R, W, S))
        rows.append(simulate(replace(c, name="8人 2暴/夜", exposures=2), R, W, S))
        # 10 人档
        c = base[2]
        rows.append(simulate(replace(c, name="10人 基线"), R, W, S))
        rows.append(simulate(replace(c, name="10人 暴露→次日发病", onset_days=0), R, W, S))
        rows.append(simulate(replace(c, name="10人 病毒4(3普+1高)", wolves_n=3, civilians=2), R, W, S))
        rows.append(simulate(replace(c, name="10人 病毒4+当晚发病", wolves_n=3, civilians=2,
                                     onset_days=0), R, W, S))
        rows.append(simulate(replace(c, name="10人 2暴/夜", exposures=2), R, W, S))
        # 12 人档
        c = base[4]
        rows.append(simulate(replace(c, name="12人 基线"), R, W, S))
        rows.append(simulate(replace(c, name="12人 暴露→次日发病", onset_days=0), R, W, S))
        rows.append(simulate(replace(c, name="12人 病毒4(3普+1高)", wolves_n=3, civilians=3), R, W, S))
        rows.append(simulate(replace(c, name="12人 病毒4+当晚发病", wolves_n=3, civilians=3,
                                     onset_days=0), R, W, S))
        rows.append(simulate(replace(c, name="12人 2暴/夜", exposures=2), R, W, S))
        rows.append(simulate(replace(c, name="12人 2暴/夜+当晚发病", exposures=2,
                                     onset_days=0), R, W, S))
        L = ["| 变体 | 好人胜率 | 病毒胜率 | 平均轮数 | 离 50% 的距离 (pp) |",
             "|---|---|---|---|---|"]
        for r in rows:
            L.append(f"| {r['name']} | **{pct(r['good_win'])}** | {pct(r['wolf_win'])} | "
                     f"{r['avg_days']:.2f} | {abs(r['good_win']-0.5)*100:.2f} |")
        print("\n".join(L))
        print()

        print("### 关键二维扫描：暴露次数 × 延迟（p_reveal=0 纯机制 / 0.55 含发言）\n")
        print("| 人数档 | 暴1延迟 | 暴1当夜发病 | 暴2延迟 | 暴2当夜发病 | 狼+1 |")
        print("|---|---|---|---|---|---|")
        grid = {}
        for idx, label in ((0, "8人"), (2, "10人"), (4, "12人")):
            c = base[idx]
            for pr, tag in ((0.0, "纯机制"), (0.55, "含发言")):
                vals = []
                for kw in (dict(exposures=1, onset_days=1),
                           dict(exposures=1, onset_days=0),
                           dict(exposures=2, onset_days=1),
                           dict(exposures=2, onset_days=0),
                           dict(exposures=1, onset_days=1,
                                wolves_n=c.wolves_n + 1,
                                civilians=c.civilians - 1)):
                    rr = simulate(replace(c, p_reveal=pr, **kw), R, W, S)
                    vals.append(pct(rr["good_win"]))
                print(f"| {label} {tag} | " + " | ".join(vals) + " |")
                grid[f"{label}-{tag}"] = vals
        print()
        out["tuning"] = rows
        out["grid"] = grid
        print(f"[tuning {time.time()-t0:.1f}s]\n")

    if a.suite in ("wolfcount", "all"):
        print("## 狼数扫描：每 +1 狼的边际影响（总人数随狼数浮动）\n")
        G = {8: (SEER, DOCTOR, HUNTER),
             10: (SEER, DOCTOR, HUNTER, ASSASSIN),
             12: (SEER, DOCTOR, HUNTER, ASSASSIN, EXEMPT)}
        CIV = {8: 3, 10: 3, 12: 4}
        print("| 人数档 | 1狼(白1+普0) | 2狼(白1+普1) | 3狼(白1+普2) | 4狼(白1+普3) |")
        print("|---|---|---|---|---|")
        wc = {}
        for size in (8, 10, 12):
            cells = []
            for wn in (0, 1, 2, 3):
                c = Cfg(f"{size}人 狼{wn+1}", wn, 1, G[size], CIV[size])
                r = simulate(c, R, W, S)
                cells.append(pct(r["good_win"]))
            print(f"| {size} 人（总 {size-1}–{size+2}） | " + " | ".join(cells) + " |")
            wc[size] = cells
        print()
        out["wolfcount"] = wc

    if a.suite in ("layouts", "all"):
        print("## 10 人档排布备选（狼占比 vs 神职数，谁是真杠杆）\n")
        G4 = (SEER, DOCTOR, HUNTER, ASSASSIN)
        G5 = G4 + (EXEMPT,)
        cands = [
            ("原稿 3狼+4神+3民", 2, 1, G4, 3),
            ("方案1 3狼+5神+2民", 2, 1, G5, 2),
            ("方案2 2狼+4神+4民", 1, 1, G4, 4),
            ("方案2b 2狼+5神+3民", 1, 1, G5, 3),
            ("方案3 2狼+4神+5民", 1, 1, G4, 5),
        ]
        print("| 方案 | 总人数 | 狼占比 | 含发言胜率 | 纯机制胜率 |")
        print("|---|---|---|---|---|")
        lay = []
        for name, mn, mh, gods, civ in cands:
            c = Cfg(name, mn, mh, gods, civ)
            sp = simulate(c, R, W, S)
            pu = simulate(replace(c, p_reveal=0.0), R, W, S)
            print(f"| {name} | {c.n} | {(mn+mh)/c.n*100:.1f}% | "
                  f"{pct(sp['good_win'])} | {pct(pu['good_win'])} |")
            lay.append({"name": name, "n": c.n,
                        "wolf_share": (mn + mh) / c.n,
                        "speech": sp["good_win"], "pure": pu["good_win"]})
        print()
        out["layouts"] = lay

    if a.json:
        def conv(o):
            if isinstance(o, dict):
                return {k: conv(v) for k, v in o.items()}
            if isinstance(o, (list, tuple)):
                return [conv(v) for v in o]
            if isinstance(o, Cfg):
                return o.__dict__
            return o
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(conv(out), f, ensure_ascii=False, indent=1, default=str)
        print(f"json -> {a.json}")
    print(f"total {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
