# 《贴贴病毒》与《阻断七十二小时》

![License](https://img.shields.io/badge/license-MIT-blue.svg) ![Type](https://img.shields.io/badge/type-board--game-7c5cff.svg) ![Balance](https://img.shields.io/badge/balance-Monte%20Carlo-c88a2e.svg) [![CI](https://github.com/suantea/tietie-virus/actions/workflows/test.yml/badge.svg)](https://github.com/suantea/tietie-virus/actions/workflows/test.yml)

![demo](assets/demo.png)

一款关于 **HIV 防护与流行病学调查** 的社交推理桌游。两个规则版本同步公开：

- **《贴贴病毒》v0.2**：最新迭代版本，主题为「接触追踪 + 密接管理」
- **《阻断七十二小时》v2.2**：定稿版本，主题为「暴露后 72 小时窗口内的追踪与救治」

> 定位：**防艾科普教具**，不是医疗建议。涉及真实防护问题请咨询当地疾控中心。

---

## 一句话规则

**贴贴不是亲亲，是病毒传播。** 夜里没人被杀，只有人被标红。
医疗方要在散播者贴满所有人之前，靠一张公开的流调表，揪出他。

和狼人杀最大的不同：**这游戏夜里不杀人**，仅有的出局方式是白天投票。

## 适合谁玩

8–12 人 ｜ 20–45 分钟 ｜ 需 1 名法官（照脚本念即可，不用记规则）

需要：身份卡、一张病程/流调公示表、一支笔。

## 版本说明

| 版本 | 定位 | 三档好人胜率（仿真） |
|---|---|---|
| 《阻断七十二小时》v2.2 | 定稿，含三档配置与完整流程 | 51.67% / 47.80% / 53.17% |
| 《贴贴病毒》v0.2 | 主题与机制迭代（接触追踪向） | 详见对应规则书 |

## 环境要求

- **Python 3.8+**，仿真脚本只用标准库（`argparse/json/math/random/multiprocessing`），**无需安装任何第三方包**。
- 默认每档 20,000 局；想快速试跑可用 `--runs 300`，几秒出结果（小样本数值会有波动，不能当定稿依据）。

## 平衡性是怎么保证的

**不靠手感，靠仿真。** 每个配置跑 20,000 局蒙特卡洛模拟，Wilson 95% 置信区间，固定随机种子可复跑：

```bash
cd 仿真/
python3 sim2.py --suite v22               # V2.2 三变体复验
python3 sim2.py --suite v22 --runs 50000  # 加大样本量
```

四轮仿真轨迹与结论见 `仿真/` 目录报告，核心结论：三档胜率全部落在 45–55% 区间，极差仅 5.37pp。

## 目录结构

```
规则书/
  《贴贴病毒》规则书-v0.2.md   接触追踪向，最新迭代
  《阻断七十二小时》规则书-v2.2.md  定稿版
  法官手册-v2.1.md             法官念白脚本，照着读即可
  速查卡-v2.2.md               玩家速查，三分钟学会
仿真/
  00-胜率仿真报告.md           原始规则基线
  01-V2胜率仿真报告.md         V2 首轮达标
  02-V2.1复验报告.md           过冲否决
  03-V2.2终验报告.md           定稿依据
  sim.py / sim2.py             仿真脚本，可复跑
```

## 设计理念（三点）

1. **机制层平衡用仿真说话**，不用"玩起来感觉还行"。四轮迭代，每轮用数据决定去留。
2. **术语合规、隐喻温和**。游戏术语与真实医学概念的对应写在规则书里，玩家玩一局就能理解密接、窗口期、阻断药这些概念。
3. **法官负担最小化**。法官不用记规则，全部用念白脚本，降低开桌门槛。

## 使用与分享

- 免费使用、自由传播，欢迎试玩后反馈
- 真人 playtest 是定稿后最后一步：仿真能给出机制层骨架，但真实玩家的投票协调度、新手对公示表的理解，只有真人局能测

> 本仓库内容为原创桌游设计作品。规则书与文档由 AI 辅助整理，经多轮仿真验证。

---

## 更多作品

本仓库是 [suantea 作品集](https://suantea.github.io/portfolio/) 的一部分。

- [ai-doc-kit](https://github.com/suantea/ai-doc-kit) · 长文档三层拆解 + PDF 拆页
- [meeting-minutes-kit](https://github.com/suantea/meeting-minutes-kit) · 会议纪要三层提炼
- [file-organizer](https://github.com/suantea/file-organizer) · 文件自动归档（可撤销）
- [writing-checklist](https://github.com/suantea/writing-checklist) · AI 写作自检清单 + 体检脚本
- [ai-tool-guide](https://github.com/suantea/ai-tool-guide) · AI 工具选型对照表

> 全部作品免费开源（MIT）。
