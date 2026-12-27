#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
《阻断七十二小时》V2.0 —— 机制层蒙特卡洛平衡仿真（第二轮）
==========================================================
唯一真源：V2机制规格.md（下称"规格"，引用即其条目号）

与 V1 仿真（sim.py）的关系
--------------------------
sim2.py 把 V1/V2 的全部机制差异做成 **C 开关 + 策略旋钮**：
    - 全部 C 开关关闭 = 复现 V1（原稿）语义
    - 全部 C 开关打开 = V2.0
因此"C 开关单独拨动"就能直接测出每一项改动的净贡献（消融）。

用法
----
    python3 sim2.py                        # V2 三档 + V1 对照
    python3 sim2.py --runs 50000
    python3 sim2.py --suite compare        # V2 vs V1 对比
    python3 sim2.py --suite ablate         # C1/C2/C3/C4/C5/C8/C10 逐项消融
    python3 sim2.py --suite claim          # p_claim 扫描
    python3 sim2.py --suite noise          # 角色噪音（空白神职法）
    python3 sim2.py --suite size10         # 10 人档判定
    python3 sim2.py --suite all --json v2.json

关键建模点（规格 §"仿真必须新增的建模点"）
----------------------------------------
- p_claim：被标记者主动公开"我被标记了"的概率；狼自标后可伪造同样的宣言。
- claim_trust：一段无矛盾的自曝被全场采信的概率。
- 潜伏者三选一启发式：藏匿好人 / 藏匿自己（破金水） / 全队服药 / 静默。
- 医师盲发 PEP 的目标策略：random / likely_good。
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
WOLF_N, WOLF_H, SEER, DOCTOR, HUNTER, IMMUNE, CIVILIAN, DUMMY = range(8)

RNAME = {
    WOLF_N: "普通潜伏者", WOLF_H: "头目",
    SEER: "检测员", DOCTOR: "医师", HUNTER: "猎人",
    IMMUNE: "免疫体", CIVILIAN: "普通市民", DUMMY: "空白神职(无技能)",
}
WOLF_ROLES = frozenset((WOLF_N, WOLF_H))
GOD_ROLES = frozenset((SEER, DOCTOR, HUNTER, IMMUNE, DUMMY))


# ================================================================ 配置
@dataclass(frozen=True)
class Cfg:
    name: str
    wolves_n: int
    wolves_h: int
    gods: tuple
    civilians: int

    # ---------------- C 开关（True=V2.0 语义，False=V1 语义） ----------------
    c1_selfmark: bool = True      # C1 可指定任意玩家（含队友/自己）
    c2_notify: bool = True        # C2 被标记者当夜知情
    c3_lastwords: bool = True     # C3 出局者 60 秒遗言（机制通道：信息传递）
    c4_blind_pep: bool = True     # C4 医师盲发 PEP（不再被报号码）
    c5_art: bool = True           # C5 服药当夜被查验显示【健康】
    c8_keep_vote: bool = True     # C8 免疫体免死且保票（公开身份）
    c10_report: bool = True       # C10 每日疫情通报（含"串供矛盾"检测）
    c14_tie: bool = True          # C14 平票则无人出局（False=随机破平, V1 行为）
    a_endgame: bool = True        # A 补充裁决：存活≤5 时被藏匿者"急性发作"当夜发病
    d_flip: bool = True           # D 补充裁决：出局即公开身份（翻牌）
    g_immune2: bool = True        # G 免疫体终版：免死+保票+公开+二次被投出即出局
    f_only_voters: bool = True    # F 终局只算"有投票权"的存活者
    flip_bonus: float = 0.15      # D 翻牌的机制代理：误票好人后次日起好人复盘加成（p_coord+）
    endgame_n: int = 5            # A：进入残局的人数阈值
    # ---- V2.1 三项修正 ----
    v21_falsifiable: bool = False   # 修正1：自曝可证伪
    v21_mode: str = "exposed"       # exposed=伪造者次轮被公开证伪(裁决原文) / death=次轮必发病死(Lead口径)
    v21_halffield: bool = False     # 修正2：医师额外获知被标记者在前半场/后半场
    # ---- V2.2 ----
    w22_wolf_intel: bool = False    # C 方案：潜伏方"静默"时获知昨夜检测员查了谁

    # ---------------- 策略旋钮 ----------------
    p_reveal: float = 0.55        # 查验/身份信息转化为全场共识的概率
    p_claim: float = 0.50         # 被标记者自曝的概率
    p_fake_claim: float = 0.15    # 潜伏者"假自曝"（自己没被标记却宣称被标记）的概率
    claim_trust: float = 0.80     # 无矛盾自曝被采信的概率
    p_coord: float = 0.75         # 好人投票达成共识的概率（发言层代理）
    wolf_selfmark: float = 0.12   # 潜伏者"自标"（破金水/伪造自曝）的概率
    art_prob: float = 0.10        # 潜队选"全队服药"的概率
    silent_prob: float = 0.05     # 潜队选"静默"的概率
    pep_target: str = "likely_good"  # 医师盲发目标: random / likely_good
    poison_hit: float = 0.33
    poison_night: int = 3
    seer_strategy: str = "smart"
    hunter_smart: float = 0.35
    high_bomb: bool = True
    wolf_bloc: bool = True

    @property
    def n(self) -> int:
        return self.wolves_n + self.wolves_h + len(self.gods) + self.civilians


def build_deck(cfg: Cfg) -> list:
    d = [WOLF_N] * cfg.wolves_n + [WOLF_H] * cfg.wolves_h
    d += list(cfg.gods) + [CIVILIAN] * cfg.civilians
    return d


G8 = (SEER, DOCTOR, HUNTER)
G10 = (SEER, DOCTOR, HUNTER, IMMUNE)
G12 = (SEER, DOCTOR, HUNTER, IMMUNE)   # 同 G10：V2 12 人档 4 神


def v2_cfgs() -> list:
    return [
        Cfg("V2 8人新手局", 2, 0, G8, 3),            # 2 潜伏 + 3 神 + 3 民 = 8
        Cfg("V2 10人(3潜伏/4神/3民)", 2, 1, G10, 3),  # 2普+1头 + 4 神 + 3 民 = 10
        Cfg("V2 12人标准局", 2, 1, G12, 5),          # 2普+1头 + 4 神 + 5 民 = 12
    ]


def v21_cfgs() -> list:
    """V2.1 = V2 + 修正1(可证伪) + 修正2(半场情报) + 删除 F。"""
    return [replace(c, name=c.name.replace("V2", "V2.1"),
                    v21_falsifiable=True, v21_halffield=True,
                    f_only_voters=False)
            for c in v2_cfgs()]


def v22a_cfgs() -> list:
    """V2.2-A（主方案）：V2.0 全部机制 + 删 F + 修正2（医师半场）。
    修正1 降级为纯规则文字（不建模任何机制）。"""
    return [replace(c, name=c.name.replace("V2", "V2.2-A"),
                    f_only_voters=False,      # 删 F
                    v21_halffield=True,        # 修正2
                    v21_falsifiable=False,     # 修正1 仅文字，无机制
                    w22_wolf_intel=False)
            for c in v2_cfgs()]


def v22b_cfgs() -> list:
    """V2.2-B（保守对照）：V2.0 + 删 F，什么都不加。应复现 V2.0 基线。"""
    return [replace(c, name=c.name.replace("V2", "V2.2-B"),
                    f_only_voters=False)      # 仅删 F（已知 0.00pp）
            for c in v2_cfgs()]


def v22c_cfgs() -> list:
    """V2.2-C：V2.2-A + 潜伏方静默时获知"昨夜检测员查了谁"。"""
    return [replace(c, name=c.name.replace("V2", "V2.2-C"),
                    f_only_voters=False,
                    v21_halffield=True,
                    v21_falsifiable=False,
                    w22_wolf_intel=True)
            for c in v2_cfgs()]


def v1_cfgs() -> list:
    """同样的角色构成，但全部 C 开关关闭 = V1 语义。"""
    return [replace(c, name=c.name.replace("V2", "V1机制"),
                    c1_selfmark=False, c2_notify=False, c3_lastwords=False,
                    c4_blind_pep=False, c5_art=False, c8_keep_vote=False,
                    c10_report=False, c14_tie=False,
                    a_endgame=False, d_flip=False, g_immune2=False,
                    f_only_voters=False, flip_bonus=0.0)
            for c in v2_cfgs()]


# ================================================================ 单局
def run_game(cfg: Cfg, rng: random.Random):
    roles = build_deck(cfg)
    n = len(roles)
    rng.shuffle(roles)

    alive = [True] * n
    marked = [False] * n        # 观察名单（当夜知情，次夜升级）
    onset = [False] * n         # 确诊，当日投票结算后发病
    mark_day = [-1] * n
    votes_lost = [False] * n
    immune_used = [False] * n
    immune_used_vote = [False] * n   # G：已用过一次免死（第二次被投出即出局）
    checked = [False] * n

    public_wolf = set()   # 被公开确认为潜伏者
    cleared = set()       # 被公开洗清 / 身份公开
    claimed = set()       # 公开自曝"我被标记了"
    fake_deadline = {}    # V2.1 修正1：伪造自曝者的证伪截止日 {i: day}
    wolf_burned = set()   # V2.2-C：已暴露的己方狼（下夜优先自标破金水）
    known_watched = set() # V2.2-C：已被检测员查过的好人（狼队知道该人已是"干净金水"，不再浪费刀）
    contradicted = set()  # 被疫情通报判定为串供矛盾的自曝者
    seer_know = []        # [(target, is_wolf)]

    pep_left, poison_left = 1, 1
    bomb_left = 1 if (cfg.high_bomb and WOLF_H in roles) else 0
    pep_uses = pep_hits = 0
    claims = 0

    idx = {}
    for i, r in enumerate(roles):
        idx.setdefault(r, []).append(i)

    days = 0
    first_day_deaths = 0
    mark_rounds = 0       # 被标记后存活轮数累计
    mark_deaths = 0
    mark_events = 0
    guard = 0

    def counts_for_end(i):
        # F：终局只算"仍有投票权"的存活者
        if not alive[i]:
            return False
        if cfg.f_only_voters and votes_lost[i]:
            return False
        return True

    def n_side(want_wolf):
        return sum(1 for i in range(n)
                   if counts_for_end(i)
                   and (roles[i] in WOLF_ROLES) == want_wolf)

    def check_end():
        w, g = n_side(True), n_side(False)
        if w == 0:
            return "good"
        if w >= g:
            return "wolf"
        if sum(1 for i in range(n) if counts_for_end(i) and roles[i] in GOD_ROLES) == 0:
            return "wolf"
        return None

    def kill(i):
        alive[i] = False
        marked[i] = onset[i] = False

    def release_info(prob):
        """把死者掌握的情报播出去（C3 遗言的机制通道）"""
        nonlocal seer_know
        for t, is_w in seer_know:
            if rng.random() < prob:
                if is_w and alive[t]:
                    public_wolf.add(t)
                elif not is_w:
                    cleared.add(t)
        seer_know = []

    def on_vote_out(i, day):
        nonlocal first_day_deaths
        if roles[i] == IMMUNE and not immune_used[i]:
            immune_used[i] = True
            if cfg.g_immune2:
                # G 终版：免死 + 保票 + 身份永久公开；二次被投出直接出局
                cleared.add(i)
                immune_used_vote[i] = True
            elif cfg.c8_keep_vote:
                cleared.add(i)      # 中间版：免死+保票+公开，但可无限免死
            else:
                votes_lost[i] = True  # V1：免死但永久失票
            return
        was_seer = (roles[i] == SEER)
        kill(i)
        if day == 1:
            first_day_deaths += 1
        if roles[i] in WOLF_ROLES:
            public_wolf.add(i)
        if cfg.c3_lastwords and was_seer:
            release_info(0.90)
        if roles[i] == HUNTER:
            hunter_shoot(i)

    def on_onset_out(i, day):
        nonlocal first_day_deaths, mark_rounds, mark_deaths
        lived = days - mark_day[i] + 1
        was_seer = (roles[i] == SEER)
        kill(i)
        mark_rounds += lived
        mark_deaths += 1
        if day == 1:
            first_day_deaths += 1
        if roles[i] in WOLF_ROLES:
            public_wolf.add(i)
        if cfg.c3_lastwords and was_seer:
            release_info(0.90)
        if roles[i] == HUNTER:
            hunter_shoot(i)

    def hunter_shoot(dead_i):
        pool = [i for i in range(n) if alive[i]]
        if not pool:
            return
        pw = [i for i in pool if i in public_wolf]
        if pw:
            t = rng.choice(pw)
        elif rng.random() < cfg.hunter_smart:
            ws = [i for i in pool if roles[i] in WOLF_ROLES]
            t = rng.choice(ws) if ws else rng.choice(pool)
        else:
            gs = [i for i in pool if roles[i] not in WOLF_ROLES]
            t = rng.choice(gs) if gs else rng.choice(pool)
        kill(t)

    def suspicion_weights():
        """好人投票的可疑度权重：越高越容易被投"""
        w = []
        for i in range(n):
            x = 1.0
            if i in public_wolf:
                x = 50.0
            elif i in cleared:
                x = 0.10
            elif i in claimed:
                x = 0.10 if i not in contradicted else 2.0
            elif i in contradicted:
                x = 3.0
            w.append(x)
        return w

    while True:
        guard += 1
        if guard > 80:
            return ("good", days, first_day_deaths, mark_rounds, mark_deaths,
                    mark_events, pep_uses, pep_hits, claims)
        days += 1

        # ================= 夜晚 =================
        # 次夜升级：观察名单 → 确诊
        for i in range(n):
            if alive[i] and marked[i]:
                marked[i] = False
                onset[i] = True

        wolves = [i for i in range(n) if alive[i] and roles[i] in WOLF_ROLES]
        normals = [w for w in wolves if roles[w] == WOLF_N]

        hide_target = None
        art_night = False
        wolves_silent = False
        if wolves:
            # --- 策略选择：藏匿好人 / 自标 / 全队服药 / 静默 ---
            selfmark_p = cfg.wolf_selfmark if cfg.c1_selfmark else 0.0
            if public_wolf and len(public_wolf) > 0:
                selfmark_p *= 3.0        # 被点名时更想"破金水"
            if cfg.w22_wolf_intel and wolf_burned:
                selfmark_p *= 2.0        # 己方已被查明 → 更激进地自标
            if len(wolves) < 2:
                selfmark_p = 0.0         # 只剩 1 狼自标=自杀
            art_p = cfg.art_prob if normals else 0.0
            silent_p = cfg.silent_prob
            hide_p = max(0.0, 1.0 - selfmark_p - art_p - silent_p)
            r = rng.random()
            if r < hide_p:
                # 理性的"藏匿"= 打好人（打队友属于 selfmark 分支，单独建模）
                pool = [i for i in range(n) if alive[i]
                        and roles[i] not in WOLF_ROLES
                        and not marked[i] and not onset[i]]
                if cfg.w22_wolf_intel and pool:
                    # C 方案：已知被查过的好人已"暴露在阳光下"，
                    # 刀他价值下降（他已被洗清，杀他反而帮好人聚焦）
                    fresh = [i for i in pool if i not in known_watched]
                    pool = fresh or pool
                if pool:
                    hide_target = rng.choice(pool)
            elif r < hide_p + selfmark_p:
                pool = [w for w in wolves]
                if pool:
                    hide_target = rng.choice(pool)
            elif r < hide_p + selfmark_p + art_p:
                art_night = True
            else:
                wolves_silent = True

        # --- 检测员查验 ---
        seer_target = None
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
            seer_target = t
            # 判定：观察名单上的人一律显示健康；C5 服药夜显示健康
            shows_healthy = (t == hide_target) or marked[t]
            if cfg.c5_art and art_night and roles[t] in WOLF_ROLES:
                shows_healthy = True
            is_wolf = roles[t] in WOLF_ROLES
            reported = "健康" if shows_healthy else ("携带者" if is_wolf else "健康")
            if reported == "携带者":
                seer_know.append((t, True))
                if rng.random() < cfg.p_reveal:
                    public_wolf.add(t)
            else:
                seer_know.append((t, False))
                if rng.random() < cfg.p_reveal:
                    cleared.add(t)

        # --- V2.2-C 静默情报：潜伏方得知昨夜检测员查了谁 ---
        if cfg.w22_wolf_intel and wolves_silent and wolves and seer_target is not None:
            st = seer_target
            if roles[st] in WOLF_ROLES:
                # 自查到己方：该狼已成弃子，下夜优先自标破金水
                wolf_burned.add(st)
            else:
                # 查到好人：该好人已进入视野，狼队转打"未被查过"的盲区
                known_watched.add(st)

        # --- 医师 ---
        for d in idx.get(DOCTOR, []):
            if not alive[d]:
                continue
            used_pep = False
            someone_marked = hide_target is not None
            if cfg.c4_blind_pep:
                # 只被告知"今夜有人被列入观察名单"，盲指定一人
                if someone_marked and pep_left > 0:
                    pool = [i for i in range(n) if alive[i]]
                    if cfg.v21_halffield:
                        # 修正2：法官告知"前半场/后半场"，把盲猜范围砍半
                        half = n // 2
                        if hide_target < half:
                            pool = [i for i in pool if i < half]
                        else:
                            pool = [i for i in pool if i >= half]
                        pool = pool or [i for i in range(n) if alive[i]]
                    if cfg.pep_target == "likely_good":
                        pool2 = [i for i in pool
                                 if i not in public_wolf and i not in contradicted]
                        pool = pool2 or pool
                    if pool:
                        t = rng.choice(pool)
                        pep_left = 0
                        pep_uses += 1
                        used_pep = True
                        if t == hide_target:
                            pep_hits += 1
                            hide_target = None       # 阻断成功
                            if rng.random() < cfg.p_reveal:
                                cleared.add(t)       # 次日公开"阻断成功"→ 金水
            else:
                # V1：法官直接报号码
                if someone_marked and pep_left > 0:
                    t = hide_target
                    pep_left = 0
                    pep_uses += 1
                    used_pep = True
                    pep_hits += 1
                    hide_target = None
                    if rng.random() < cfg.p_reveal:
                        cleared.add(t)

            if poison_left > 0 and not used_pep:
                pw = [i for i in public_wolf if alive[i]]
                if pw:
                    t = rng.choice(pw)
                elif days >= cfg.poison_night:
                    if rng.random() < cfg.poison_hit:
                        wl = [i for i in range(n) if alive[i] and roles[i] in WOLF_ROLES]
                        t = rng.choice(wl) if wl else None
                    else:
                        gl = [i for i in range(n) if alive[i]
                              and roles[i] not in WOLF_ROLES]
                        t = rng.choice(gl) if gl else None
                else:
                    t = None
                if t is not None and alive[t]:
                    poison_left = 0
                    if roles[t] == IMMUNE and not immune_used[t]:
                        immune_used[t] = True     # 毒死不可豁免（C8 只保投票）
                    kill(t)

        # --- 标记结算 ---
        if hide_target is not None and alive[hide_target]:
            mark_events += 1
            mark_day[hide_target] = days
            # A 补充裁决：场上存活 ≤ endgame_n 时进入残局，标记改为"急性发作"（当夜发病）
            living = sum(1 for i in range(n) if alive[i])
            if cfg.a_endgame and living <= cfg.endgame_n:
                kill(hide_target)
                mark_rounds += 1
                if days == 1:
                    first_day_deaths += 1
                if roles[hide_target] in WOLF_ROLES:
                    public_wolf.add(hide_target)   # D 翻牌
                if roles[hide_target] == HUNTER:
                    hunter_shoot(hide_target)
            else:
                marked[hide_target] = True

        e = check_end()
        if e:
            return (e, days, first_day_deaths, mark_rounds, mark_deaths,
                    mark_events, pep_uses, pep_hits, claims)

        # ================= 白天 =================
        # C10 疫情通报：昨夜新增观察人数（0/1）
        report_new = 1 if (hide_target is not None) else 0

        # C2 自曝：被标记者当夜知情，白天可发言自曝
        todays_claimants = []
        if cfg.c2_notify:
            for i in range(n):
                if alive[i] and marked[i] and i not in claimed:
                    if rng.random() < cfg.p_claim:
                        claimed.add(i)
                        todays_claimants.append(i)
                        claims += 1
        # 潜伏者可"假自曝"：自己没被标记却宣称被标记（伪造金水位）
        fake_claimants = []
        if cfg.c2_notify:
            for w in wolves:
                if alive[w] and w not in claimed and not marked[w]:
                    if rng.random() < cfg.p_fake_claim:
                        claimed.add(w)
                        todays_claimants.append(w)
                        fake_claimants.append(w)
                        claims += 1
                        if cfg.v21_falsifiable:
                            # 自曝"第 N 夜被标记" → 应于第 N+1 日投票后发病
                            fake_deadline[w] = days + 1

        # claim_trust：无矛盾的自曝被采信 → 自曝者被洗清（金水）；
        # 不被采信 → 仍按普通可疑度处理（狼可借此混水）
        for i in todays_claimants:
            if i not in contradicted and rng.random() < cfg.claim_trust:
                cleared.add(i)

        # C10 疫情通报的"对账"作用：
        #   通报给出昨夜新增观察人数的**真值**（0/1），因此可校验自曝真伪。
        #   - 通报=0 却有人自曝 → 自曝必为伪造 → 该自曝者被识破
        #   - 通报=1 却有 ≥2 人自曝 → 至少一个在撒谎 → 全部标疑
        if cfg.c10_report:
            if report_new == 0 and todays_claimants:
                for i in todays_claimants:
                    contradicted.add(i)
            elif report_new >= 1 and len(todays_claimants) >= 2:
                for i in todays_claimants:
                    contradicted.add(i)

        # 头目自爆（首个白天禁用）
        if bomb_left and days >= 2:
            for h in idx.get(WOLF_H, []):
                if not alive[h]:
                    continue
                w, g = n_side(True), n_side(False)
                if (w + 1 >= g) or (h in public_wolf) or (h in contradicted):
                    pool = [i for i in range(n) if alive[i]
                            and roles[i] not in WOLF_ROLES]
                    if pool:
                        gods = [i for i in pool if roles[i] in GOD_ROLES]
                        t = rng.choice(gods) if gods else rng.choice(pool)
                        bomb_left = 0
                        kill(h)
                        kill(t)     # 自爆带走：不可豁免/不开枪
                        e = check_end()
                        if e:
                            return (e, days, first_day_deaths, mark_rounds,
                                    mark_deaths, mark_events, pep_uses, pep_hits,
                                    claims)

        # ---------------- 投票（C14：同时举手，唯一最高票出局） ----------------
        voters = [i for i in range(n) if alive[i] and not votes_lost[i]]
        if voters:
            wts = suspicion_weights()
            cand = [i for i in range(n) if alive[i]]
            good_voters = [v for v in voters if roles[v] not in WOLF_ROLES]
            wolf_voters = [v for v in voters if roles[v] in WOLF_ROLES]

            # 好人公共目标：有金狼则无条件集火（这是"信息公开"的直接后果，
            # 不受 p_coord 影响；p_coord 只管"没有硬信息时能否聊出共识"）
            confirmed = [i for i in cand if i in public_wolf]
            if confirmed:
                common = rng.choice(confirmed)
            else:
                pool = [i for i in cand if i not in cleared]
                pool = pool or cand
                common = rng.choice(pool)

            tally = [0] * n
            pcoord_eff = cfg.p_coord + (cfg.flip_bonus if cfg.d_flip else 0.0)
            pcoord_eff = min(1.0, pcoord_eff)
            coord = rng.random() < pcoord_eff
            for v in good_voters:
                if confirmed:
                    tgt = common            # 有金狼：全员集火（信息硬约束）
                elif coord:
                    tgt = common            # 无金狼但聊出共识
                else:
                    pool = [i for i in cand if i != v]
                    ww = [(0.1 if i in cleared else 1.0) for i in pool]
                    tgt = rng.choices(pool, weights=ww, k=1)[0]
                tally[tgt] += 1
            # 狼队投票
            goods = [i for i in cand if roles[i] not in WOLF_ROLES]
            if wolf_voters and goods:
                if cfg.wolf_bloc:
                    wt = rng.choice(goods)
                    for _ in wolf_voters:
                        tally[wt] += 1
                else:
                    for v in wolf_voters:
                        tally[rng.choice(goods)] += 1

            mx = max(tally)
            if mx > 0:
                tied = [i for i in range(n) if tally[i] == mx]
                if len(tied) == 1:
                    on_vote_out(tied[0], days)
                elif cfg.c14_tie:
                    pass                     # C14：平票无人出局，不重投
                else:
                    on_vote_out(rng.choice(tied), days)

        # V2.1 修正1 结算：伪造自曝者到期
        for i, dl in list(fake_deadline.items()):
            if days < dl or not alive[i]:
                if not alive[i]:
                    fake_deadline.pop(i, None)
                continue
            fake_deadline.pop(i, None)
            if cfg.v21_mode == "death":
                # Lead 口径：伪造者"必然发病出局，不能逃"
                was_seer = (roles[i] == SEER)
                kill(i)
                mark_deaths += 0
                if roles[i] in WOLF_ROLES:
                    public_wolf.add(i)          # 被公开标记记录
                if cfg.c3_lastwords and was_seer:
                    release_info(0.90)
                if roles[i] == HUNTER:
                    hunter_shoot(i)
            else:
                # 裁决原文口径：到时没发病 = 当场证伪 → 公开为潜伏者（不一定死）
                if roles[i] in WOLF_ROLES:
                    public_wolf.add(i)
                else:
                    cleared.add(i)   # 好人自曝未发病且被证伪=其实没被标记，仍算好人

        # 投票结算完毕后，才结算发病
        for i in range(n):
            if alive[i] and onset[i]:
                on_onset_out(i, days)

        e = check_end()
        if e:
            return (e, days, first_day_deaths, mark_rounds, mark_deaths,
                    mark_events, pep_uses, pep_hits, claims)


# ================================================================ 批量
def _worker(args):
    cfg, runs, seed = args
    rng = random.Random(seed)
    good = days = first = mr = md = me = pu = ph = cl = 0
    for _ in range(runs):
        w, d, fd, r_, d_, e_, u_, h_, c_ = run_game(cfg, rng)
        if w == "good":
            good += 1
        days += d
        first += fd
        mr += r_
        md += d_
        me += e_
        pu += u_
        ph += h_
        cl += c_
    return (good, days, first, mr, md, me, pu, ph, cl, runs)


def wilson(k, n):
    p = k / n
    z = 1.96
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - r) / d, (c + r) / d)


def simulate(cfg: Cfg, runs, workers=10, seed=20261105):
    chunks = max(1, workers)
    per, rem = divmod(runs, chunks)
    tasks = [(cfg, per + (1 if i < rem else 0), seed + i * 7919) for i in range(chunks)]
    tasks = [t for t in tasks if t[1] > 0]
    with Pool(len(tasks)) as pool:
        res = pool.map(_worker, tasks)
    good = sum(r[0] for r in res)
    days = sum(r[1] for r in res)
    first = sum(r[2] for r in res)
    mr = sum(r[3] for r in res)
    md = sum(r[4] for r in res)
    me = sum(r[5] for r in res)
    pu = sum(r[6] for r in res)
    ph = sum(r[7] for r in res)
    cl = sum(r[8] for r in res)
    lo, hi = wilson(good, runs)
    return {
        "name": cfg.name, "players": cfg.n, "runs": runs,
        "good_win": good / runs, "ci": (lo, hi), "wolf_win": 1 - good / runs,
        "avg_days": days / runs,
        "first_share": (first / runs) / cfg.n,
        "first_deaths": first / runs,
        "mark_rounds": (mr / md) if md else float("nan"),
        "mark_conv": (md / me) if me else float("nan"),
        "marks": me / runs,
        "pep_use": pu / runs,
        "pep_hit": (ph / pu) if pu else float("nan"),
        "claims": cl / runs,
        "cfg": cfg,
    }


def pct(x):
    return f"{x * 100:.2f}%"


def t_main(rows):
    L = ["| 配置 | 人数 | 好人胜率 (95% CI) | 病毒胜率 | 平均轮数 | 首日出局占比 | 被标记者存活轮数 | 标记转化率 | 自曝/局 | PEP 命中率 |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lo, hi = r["ci"]
        L.append(f"| {r['name']} | {r['players']} | **{pct(r['good_win'])}** "
                 f"({lo*100:.2f}–{hi*100:.2f}) | {pct(r['wolf_win'])} | "
                 f"{r['avg_days']:.2f} | {pct(r['first_share'])} | "
                 f"{r['mark_rounds']:.2f} | {pct(r['mark_conv'])} | "
                 f"{r['claims']:.2f} | "
                 f"{pct(r['pep_hit']) if r['pep_hit']==r['pep_hit'] else '—'} |")
    return "\n".join(L)


# ================================================================ 主程序
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=20000)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--seed", type=int, default=20261105)
    ap.add_argument("--suite", default="compare",
                    choices=["compare", "ablate", "claim", "noise", "size10",
                             "sensitivity", "verdict", "v21", "v22", "all"])
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    R, W, S = a.runs, a.workers, a.seed
    t0 = time.time()
    out = {}
    v2 = v2_cfgs()
    v1 = v1_cfgs()

    if a.suite in ("compare", "all"):
        print(f"## V2.0 主表（每档 {R} 局）\n")
        print("### V2.0（全部 C 开关打开）\n")
        r2 = [simulate(c, R, W, S) for c in v2]
        print(t_main(r2))
        print()
        print("### V1 机制对照（同样角色构成，C 开关全关）\n")
        r1 = [simulate(c, R, W, S) for c in v1]
        print(t_main(r1))
        print()
        print("### V2 vs V1 净变化\n")
        print("| 配置 | V1 机制 | V2.0 | Δ (pp) | 判定 |")
        print("|---|---|---|---|---|")
        for x, y in zip(r1, r2):
            d = (y["good_win"] - x["good_win"]) * 100
            vd = "无显著变化" if abs(d) < 1.4 else ("好人受益" if d > 0 else "狼受益")
            print(f"| {y['name']} | {pct(x['good_win'])} | {pct(y['good_win'])} "
                  f"| {d:+.2f} | {vd} |")
        print()
        out["v2"] = r2
        out["v1"] = r1
        print(f"[compare {time.time()-t0:.1f}s]\n")

    if a.suite in ("ablate", "all"):
        print("## 逐项消融：从 V1 基线逐个打开 C 开关\n")
        for label, v2c in (("8人", v2[0]), ("12人", v2[2])):
            v1c = replace(v2c, name=f"{label} V1基线",
                          c1_selfmark=False, c2_notify=False, c3_lastwords=False,
                          c4_blind_pep=False, c5_art=False, c8_keep_vote=False,
                          c10_report=False, c14_tie=False,
                          a_endgame=False, d_flip=False, g_immune2=False,
                          f_only_voters=False, flip_bonus=0.0)
            b = simulate(v1c, R, W, S)
            rows = [b]
            switches = [("C1 可自标/可指定任意人", "c1_selfmark"),
                        ("C2 被标记者知情", "c2_notify"),
                        ("C3 遗言", "c3_lastwords"),
                        ("C4 医师盲发PEP", "c4_blind_pep"),
                        ("C5 服药显健康", "c5_art"),
                        ("C10 疫情通报", "c10_report"),
                        ("C14 平票无人出局", "c14_tie")]
            for lbl, field in switches:
                cc = replace(v1c, name=lbl, **{field: True})
                rows.append(simulate(cc, R, W, S))
            if IMMUNE in v2c.gods:
                cc = replace(v1c, name="C8 免疫体免死保票", c8_keep_vote=True)
                rows.append(simulate(cc, R, W, S))
            rows.append(simulate(replace(v2c, name="V2 全开"), R, W, S))
            print(f"### {label}（V1 基线 = {pct(b['good_win'])}）\n")
            print("| 单独打开 | 好人胜率 | Δ vs V1 基线 (pp) | 判定 |")
            print("|---|---|---|---|")
            for r in rows:
                d = (r["good_win"] - b["good_win"]) * 100
                if r is b:
                    vd = "V1 基线"
                elif abs(d) < 2.0:
                    vd = "**安慰剂（<2pp）**"
                elif d > 0:
                    vd = "好人受益"
                else:
                    vd = "狼受益"
                print(f"| {r['name']} | {pct(r['good_win'])} | {d:+.2f} | {vd} |")
            print()
            out.setdefault("ablate", {})[label] = rows
        print(f"[ablate {time.time()-t0:.1f}s]\n")

    if a.suite in ("claim", "all"):
        print("## p_claim 扫描：自曝率对胜率的影响\n")
        print("| 配置 | p_claim=0 | 0.5 | 1.0 | 极差 (pp) |")
        print("|---|---|---|---|---|")
        for idx_, label in ((0, "8人"), (2, "12人")):
            c = v2[idx_]
            vals = []
            for v in (0.0, 0.5, 1.0):
                vals.append(simulate(replace(c, p_claim=v), R, W, S)["good_win"])
            print(f"| {label} | {pct(vals[0])} | {pct(vals[1])} | {pct(vals[2])} "
                  f"| {(max(vals)-min(vals))*100:+.2f} |")
            out.setdefault("claim", {})[label] = vals
        print()
        print("### 加上狼伪造自曝（wolf_selfmark）后的对照\n")
        print("| 配置 | 无伪造 | 自标12% | 自标30% |")
        print("|---|---|---|---|")
        for idx_, label in ((0, "8人"), (2, "12人")):
            c = v2[idx_]
            vals = [simulate(replace(c, wolf_selfmark=v), R, W, S)["good_win"]
                    for v in (0.0, 0.12, 0.30)]
            print(f"| {label} | {pct(vals[0])} | {pct(vals[1])} | {pct(vals[2])} |")
            out.setdefault("claim_fake", {})[label] = vals
        print()
        print(f"[claim {time.time()-t0:.1f}s]\n")

    if a.suite in ("noise", "all"):
        print("## 角色噪音（空白神职法，V2.0）\n")
        for c in (v2[0], v2[2]):
            b = simulate(c, R, W, S)
            rows = [b]
            for lbl, role in (("检测员→空白", SEER), ("医师→空白", DOCTOR),
                              ("猎人→空白", HUNTER), ("免疫体→空白", IMMUNE)):
                if role not in c.gods:
                    continue
                cc = replace(c, name=lbl,
                             gods=tuple((DUMMY if g == role else g) for g in c.gods))
                rows.append(simulate(cc, R, W, S))
            if c.wolves_h:
                rows.append(simulate(replace(c, name="头目→普通潜伏者",
                                             wolves_n=c.wolves_n + 1, wolves_h=0),
                                     R, W, S))
            print(f"### {c.name}（基线 {pct(b['good_win'])}）\n")
            print("| 消融项 | 好人胜率 | Δ vs 基线 (pp) | 判定 |")
            print("|---|---|---|---|")
            for r in rows:
                d = (r["good_win"] - b["good_win"]) * 100
                if r is b:
                    vd = "基线"
                elif abs(d) < 2.0:
                    vd = "**机制层无效（<2pp）**"
                elif d > 0:
                    vd = "有正贡献"
                else:
                    vd = "有负贡献"
                print(f"| {r['name']} | {pct(r['good_win'])} | {d:+.2f} | {vd} |")
            print()
            out.setdefault("noise", {})[c.name] = rows
        print(f"[noise {time.time()-t0:.1f}s]\n")

    if a.suite in ("size10", "all"):
        print("## 10 人档判定：3 潜伏者在 V2.0 下是否可用\n")
        print("| 排布 | 狼占比 | V2 胜率 | V1 机制胜率 | 是否落在 45–55% |")
        print("|---|---|---|---|---|")
        cands = [
            ("2潜+1头/4神/3民", 2, 1, G10, 3),
            ("3潜(无头目)/4神/3民", 3, 0, G10, 3),
            ("2潜+1头/5神/2民", 2, 1, G10 + (IMMUNE,), 2),
            ("2潜(无头目)/4神/4民", 2, 0, G10, 4),
        ]
        for name, wn, wh, gods, civ in cands:
            c = Cfg(name, wn, wh, gods, civ)
            r2_ = simulate(c, R, W, S)
            c1_ = replace(c, c1_selfmark=False, c2_notify=False, c3_lastwords=False,
                          c4_blind_pep=False, c5_art=False, c8_keep_vote=False,
                          c10_report=False, c14_tie=False,
                          a_endgame=False, d_flip=False, g_immune2=False,
                          f_only_voters=False, flip_bonus=0.0)
            r1_ = simulate(c1_, R, W, S)
            ok = "✅ 可用" if 0.45 <= r2_["good_win"] <= 0.55 else "❌ 不可用"
            print(f"| {name} | {(wn+wh)/c.n*100:.1f}% | {pct(r2_['good_win'])} | "
                  f"{pct(r1_['good_win'])} | {ok} |")
            out.setdefault("size10", []).append(
                {"name": name, "v2": r2_["good_win"], "v1": r1_["good_win"]})
        print()
        print(f"[size10 {time.time()-t0:.1f}s]\n")

    if a.suite in ("sensitivity", "all"):
        print("## V2.0 敏感性\n")
        print("| 变量 | 8人 低 | 8人 高 | 12人 低 | 12人 高 |")
        print("|---|---|---|---|---|")
        axes = [
            ("p_reveal 0→1", {"p_reveal": 0.0}, {"p_reveal": 1.0}),
            ("claim_trust 0→1", {"claim_trust": 0.0}, {"claim_trust": 1.0}),
            ("p_coord 0.5→1", {"p_coord": 0.5}, {"p_coord": 1.0}),
            ("PEP策略 random vs likely_good",
             {"pep_target": "random"}, {"pep_target": "likely_good"}),
            ("服药率 0→0.3", {"art_prob": 0.0}, {"art_prob": 0.3}),
        ]
        for lbl, lo_kw, hi_kw in axes:
            cells = []
            for idx_ in (0, 2):
                a_ = simulate(replace(v2[idx_], **lo_kw), R, W, S)["good_win"]
                b_ = simulate(replace(v2[idx_], **hi_kw), R, W, S)["good_win"]
                cells += [pct(a_), pct(b_)]
            print(f"| {lbl} | " + " | ".join(cells) + " |")
        print()
        print(f"[sensitivity {time.time()-t0:.1f}s]\n")

    if a.suite in ("verdict", "all"):
        print("## ★ 裁决表：7 项改动逐个从 V2 全开状态**关掉**，看各自贡献\n")
        print("> 读法：基线 = V2.0 全开。每行 = 只关掉该项（其余全开）。")
        print("> Δ>0 表示「关掉它好人胜率上升」= 该项原本在压好人（狼受益项）；")
        print("> Δ<0 表示「关掉它好人胜率下降」= 该项原本在帮好人。\n")
        items = [("A 残局提速(≤5人急性发作)", "a_endgame"),
                 ("D 出局翻牌", "d_flip"),
                 ("G 免疫体终版(免死保票+二次出局)", "g_immune2"),
                 ("C1 可自标/可指定任意人", "c1_selfmark"),
                 ("C4 医师盲发PEP", "c4_blind_pep"),
                 ("C5 服药欺骗(查验显健康)", "c5_art"),
                 ("C10 每日疫情通报", "c10_report"),
                 ("C2 被标记者知情", "c2_notify"),
                 ("C3 遗言", "c3_lastwords"),
                 ("C14 平票无人出局", "c14_tie"),
                 ("F 终局只算有票者", "f_only_voters")]
        for label, c in (("8人", v2[0]), ("12人", v2[2])):
            base = simulate(c, R, W, S)
            print(f"### {label}（V2 全开基线 = {pct(base['good_win'])}）\n")
            print("| 改动 | 关掉后好人胜率 | Δ vs V2基线 | 该项净效果 | 判定 |")
            print("|---|---|---|---|---|")
            rows = []
            for name, field in items:
                kw = {field: False}
                if field == "d_flip":
                    kw["flip_bonus"] = 0.0
                if field == "g_immune2":
                    # 必须一并关掉中间版 c8，否则 g_immune2=False 会落到
                    # "免死+保票+公开"分支 = 与 G 行为完全相同（测不出差异）
                    kw["c8_keep_vote"] = False
                cc = replace(c, name=name, **kw)
                r = simulate(cc, R, W, S)
                d = (r["good_win"] - base["good_win"]) * 100
                # if removing it RAISES good win, the change was hurting good
                if abs(d) < 2.0:
                    vd = "安慰剂"
                    verdict = "**安慰剂（<2pp）**"
                elif d > 0:
                    vd = f"原为狼受益（压好人 {d:.1f}pp）"
                    verdict = "有效·拉向狼"
                else:
                    vd = f"原为好人受益（提好人 {-d:.1f}pp）"
                    verdict = "有效·拉向好人"
                print(f"| {name} | {pct(r['good_win'])} | {d:+.2f} | {vd} | {verdict} |")
                rows.append({"name": name, "good": r["good_win"], "delta": d})
            print()
            out.setdefault("verdict", {})[label] = {
                "base": base["good_win"], "rows": rows}
        print(f"[verdict {time.time()-t0:.1f}s]\n")

    if a.suite in ("v21", "all"):
        print("## V2.1 复验：三处修正\n")
        v21 = v21_cfgs()

        # Q1: 三档胜率
        print("### Q1. V2.1 三档胜率\n")
        print("| 配置 | 人数 | V2.0 | V2.1 | Δ (pp) | 落在45–55% |")
        print("|---|---|---|---|---|---|")
        for i in range(3):
            r2_ = simulate(v2[i], R, W, S)
            r21 = simulate(v21[i], R, W, S)
            d = (r21["good_win"] - r2_["good_win"]) * 100
            ok = "✅" if 0.45 <= r21["good_win"] <= 0.55 else "❌"
            print(f"| {v21[i].name} | {v21[i].n} | {pct(r2_['good_win'])} | "
                  f"**{pct(r21['good_win'])}** | {d:+.2f} | {ok} |")
            out.setdefault("v21_main", []).append(
                {"name": v21[i].name, "v2": r2_["good_win"], "v21": r21["good_win"]})
        print()

        # Q1b: 均衡情景（理性狼停止伪造）
        print("### Q1b. 均衡情景：理性狼发现伪造伤狼后停止伪造（fake→0）\n")
        print("| 场景 | 8人 | 10人 | 12人 |")
        print("|---|---|---|---|")
        for tag, fake in (("诚实均衡 fake=0", 0.0),
                          ("Lead 建模值 fake=0.15", 0.15),
                          ("极端 fake=0.30", 0.30)):
            vals = [simulate(replace(v21[i], p_fake_claim=fake), R, W, S)["good_win"]
                    for i in range(3)]
            print(f"| {tag} | " + " | ".join(pct(x) for x in vals) + " |")
            out.setdefault("v21_equilibrium", {})[tag] = vals
        print()

        # Q2: claim_trust 是否仍反向
        print("### Q2. claim_trust 扫描：V2.0 vs V2.1（修正1 是否解除反向）\n")
        print("| 配置 | 版本 | trust=0 | trust=0.5 | trust=1.0 | 极差(0→1) | 方向 |")
        print("|---|---|---|---|---|---|---|")
        for i, lab in ((0, "8人"), (2, "12人")):
            for tag, base_c in (("V2.0", v2[i]), ("V2.1", v21[i])):
                vals = [simulate(replace(base_c, claim_trust=v), R, W, S)["good_win"]
                        for v in (0.0, 0.5, 1.0)]
                delta = (vals[2] - vals[0]) * 100
                direction = ("✅ 正向" if delta > 1.4 else
                             ("🔴 反向" if delta < -1.4 else "⚪ 中性"))
                print(f"| {lab} | {tag} | {pct(vals[0])} | {pct(vals[1])} | "
                      f"{pct(vals[2])} | {delta:+.2f} | {direction} |")
                out.setdefault("claim_trust_v21", {}).setdefault(lab, {})[tag] = vals
        print()
        print("### Q2b. 修正1 两种建模口径对比（8/12人，claim_trust=0.8）\n")
        print("| 配置 | V2.0 无修正 | V2.1-exposed(裁决原文:证伪) | V2.1-death(Lead:必死) |")
        print("|---|---|---|---|")
        for i, lab in ((0, "8人"), (2, "12人")):
            a_ = simulate(v2[i], R, W, S)["good_win"]
            b_ = simulate(replace(v21[i], v21_mode="exposed"), R, W, S)["good_win"]
            c_ = simulate(replace(v21[i], v21_mode="death"), R, W, S)["good_win"]
            print(f"| {lab} | {pct(a_)} | {pct(b_)} | {pct(c_)} |")
        print()

        # Q3: 医师消融
        print("### Q3. 医师消融（修正2 是否把医师拉出噪音区）\n")
        print("| 配置 | V2.1 基线 | 医师→空白 | Δ (pp) | V2.0 的 Δ | 判定 |")
        print("|---|---|---|---|---|---|")
        for i, lab in ((0, "8人"), (2, "12人")):
            b = simulate(v21[i], R, W, S)
            cc = replace(v21[i], gods=tuple(
                (DUMMY if g == DOCTOR else g) for g in v21[i].gods))
            r = simulate(cc, R, W, S)
            d = (r["good_win"] - b["good_win"]) * 100
            v2cc = replace(v2[i], gods=tuple(
                (DUMMY if g == DOCTOR else g) for g in v2[i].gods))
            d2 = (simulate(v2cc, R, W, S)["good_win"] - simulate(v2[i], R, W, S)["good_win"]) * 100
            verdict = ("✅ 脱离噪音区" if abs(d) >= 2.0 else "⚠️ 仍是噪音")
            print(f"| {lab} | {pct(b['good_win'])} | {pct(r['good_win'])} | "
                  f"**{d:+.2f}** | {d2:+.2f} | {verdict} |")
            out.setdefault("doctor_v21", {})[lab] = {"delta": d, "delta_v2": d2}
        print()
        print("### Q3b. PEP 命中率变化\n")
        print("| 配置 | V2.0 命中率 | V2.1 命中率 |")
        print("|---|---|---|")
        for i, lab in ((0, "8人"), (2, "12人")):
            r2_ = simulate(v2[i], R, W, S)
            r21 = simulate(v21[i], R, W, S)
            print(f"| {lab} | {pct(r2_['pep_hit'])} | **{pct(r21['pep_hit'])}** |")
        print()

        # Q3c: 伪造的边际效果（判断伪造是否仍是理性策略）
        print("### Q3c. 伪造自曝在 V2.1 下是否仍有利可图（决定 p_fake_claim 的均衡值）\n")
        print("| 版本 | 配置 | fake=0 | 0.15 | 0.30 | 伪造的边际效果 |")
        print("|---|---|---|---|---|---|")
        for i, lab in ((0, "8人"), (2, "12人")):
            for tag, cs in (("V2.0", v2), ("V2.1", v21)):
                vals = [simulate(replace(cs[i], p_fake_claim=v), R, W, S)["good_win"]
                        for v in (0.0, 0.15, 0.30)]
                d = (vals[2] - vals[0]) * 100
                eff = f"好人{d:+.2f}pp → 伪造{'有利狼' if d < 0 else '伤狼'}"
                print(f"| {tag} | {lab} | " + " | ".join(pct(x) for x in vals)
                      + f" | {eff} |")
        print()
        print("> 若伪造伤狼，理性狼队会停止伪造 → 均衡点落在 fake=0 一列。\n")

        # Q4: G 在删 F 后是否仍为正
        print("### Q4. 删除 F 后，G 的 Δ 是否仍为正\n")
        print("| 配置 | V2.1 基线 | G关掉 | G 的 Δ (pp) |")
        print("|---|---|---|---|")
        for i, lab in ((0, "8人"), (2, "12人")):
            b = simulate(v21[i], R, W, S)
            cc = replace(v21[i], g_immune2=False, c8_keep_vote=False)
            r = simulate(cc, R, W, S)
            d = (r["good_win"] - b["good_win"]) * 100
            print(f"| {lab} | {pct(b['good_win'])} | {pct(r['good_win'])} | {d:+.2f} |")
        print()
        print(f"[v21 {time.time()-t0:.1f}s]\n")

    if a.suite in ("v22", "all"):
        print("## V2.2 复验：三个变体\n")
        A, B, C = v22a_cfgs(), v22b_cfgs(), v22c_cfgs()
        v2 = v2_cfgs()

        print("### Q1. 三变体三档胜率（每格 20000 局）\n")
        print("| 配置 | 人数 | V2.0(参考) | **V2.2-B** 保守 | **V2.2-A** 主方案 | **V2.2-C** A+狼对冲 |")
        print("|---|---|---|---|---|---|")
        for i in range(3):
            r2 = simulate(v2[i], R, W, S)
            rb = simulate(B[i], R, W, S)
            ra = simulate(A[i], R, W, S)
            rc = simulate(C[i], R, W, S)
            print(f"| {A[i].name} | {A[i].n} | {pct(r2['good_win'])} | "
                  f"{pct(rb['good_win'])} | **{pct(ra['good_win'])}** | "
                  f"{pct(rc['good_win'])} |")
            out.setdefault("v22", []).append({
                "name": A[i].name, "v2": r2["good_win"], "B": rb["good_win"],
                "A": ra["good_win"], "C": rc["good_win"]})
        print()

        print("### Q2. V2.2-B 是否复现 V2.0 基线（验证模型稳定）\n")
        print("| 配置 | V2.0 | V2.2-B | 差 (pp) | 是否复现 |")
        print("|---|---|---|---|---|")
        for i in range(3):
            r2 = simulate(v2[i], R, W, S)
            rb = simulate(B[i], R, W, S)
            d = (rb["good_win"] - r2["good_win"]) * 100
            print(f"| {B[i].name} | {pct(r2['good_win'])} | {pct(rb['good_win'])} "
                  f"| {d:+.2f} | {'✅ 完全复现' if abs(d) < 1.4 else '⚠️ 有差异'} |")
        print()

        print("### Q3. V2.2-A 的医师消融（验证：平衡修好后医师价值是否回归）\n")
        print("| 配置 | V2.2-A 基线 | 医师→空白 | **Δ (pp)** | V2.0 的 Δ | 判定 |")
        print("|---|---|---|---|---|---|")
        for i in (0, 2):
            b = simulate(A[i], R, W, S)
            cc = replace(A[i], gods=tuple(
                (DUMMY if g == DOCTOR else g) for g in A[i].gods))
            r = simulate(cc, R, W, S)
            d = (r["good_win"] - b["good_win"]) * 100
            v2cc = replace(v2[i], gods=tuple(
                (DUMMY if g == DOCTOR else g) for g in v2[i].gods))
            d2 = (simulate(v2cc, R, W, S)["good_win"]
                  - simulate(v2[i], R, W, S)["good_win"]) * 100
            verdict = "✅ 回到 >2pp" if abs(d) >= 2.0 else "⚠️ 仍是噪音"
            print(f"| {A[i].name} | {pct(b['good_win'])} | {pct(r['good_win'])} "
                  f"| **{d:+.2f}** | {d2:+.2f} | {verdict} |")
        print()

        print("### Q4. 三变体的其他关键角色 Δ（V2.2-A）\n")
        print("| 配置 | 检测员 | 医师 | 猎人 | 免疫体 | 头目 |")
        print("|---|---|---|---|---|---|")
        for i in (0, 2):
            b = simulate(A[i], R, W, S)
            cells = []
            for role in (SEER, DOCTOR, HUNTER, IMMUNE):
                if role not in A[i].gods:
                    cells.append("—")
                    continue
                cc = replace(A[i], gods=tuple(
                    (DUMMY if g == role else g) for g in A[i].gods))
                d = (simulate(cc, R, W, S)["good_win"] - b["good_win"]) * 100
                cells.append(f"{d:+.2f}")
            if A[i].wolves_h:
                cc = replace(A[i], wolves_n=A[i].wolves_n + 1, wolves_h=0)
                d = (simulate(cc, R, W, S)["good_win"] - b["good_win"]) * 100
                cells.append(f"{d:+.2f}")
            else:
                cells.append("—")
            print(f"| {A[i].name} | " + " | ".join(cells) + " |")
        print()

        print("### Q5. 最终采纳判定\n")
        print("| 变体 | 8人 | 10人 | 12人 | 全部落在45–55% | 建议 |")
        print("|---|---|---|---|---|---|")
        for tag, cs in (("V2.2-A", A), ("V2.2-C", C)):
            vals = [simulate(cs[i], R, W, S)["good_win"] for i in range(3)]
            ok = all(0.45 <= v <= 0.55 for v in vals)
            print(f"| {tag} | " + " | ".join(pct(v) for v in vals)
                  + f" | {'✅ 是' if ok else '❌ 否'} | "
                  + ("可直接定稿" if ok else "需再调") + " |")
        print()
        print(f"[v22 {time.time()-t0:.1f}s]\n")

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
