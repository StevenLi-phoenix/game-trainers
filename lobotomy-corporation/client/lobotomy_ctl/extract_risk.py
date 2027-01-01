"""抽取风险分级（plan.md 第 10 节；表格 docs/wiki/extract_risk.md 由本文件生成：python -m lobotomy_ctl.extract_risk md）。

第 5 周目第 18–32 天，设施里收进一批"出逃后打不动、计数器又被别人推着掉"的异想体（贪婪之王、白雪公主的苹果、小红帽雇佣兵、
次元衍射变体……），紫色黎明自爆把整部门计数器清零时它们一起出来，马库特 104 连续 3 天打不下来。本表按
"出逃代价 × 失控概率"给抽取池（CreatureGenerateInfo.all）里每只 TETH 以上的异想体分级，另加两只会变成 ALEPH 级威胁的 ZAYIN（疫医、粉红小分队）。

- never：第 6 周目任何阶段都不收。插件要求 force（knowledge.export 导出为 level "force"）；play 只在三选一全部被拦时按
  fallback_pick 兜底（先重抽，再选 cost×p 最小的）。
- late：第 from 天起才收（队伍能处理它的出逃以后）。导出为 level "force" + fromDay：插件（Rules.ExtractProblem）在 from 天之前
  要 force，从 from 天起条目失效、不用 force（之后只看表外的通用规则 lateExtract）。
- ok：不导出，不拦。

字段：tier、from（late 的起始天）、cost（一次失控出逃的损失，员工当量）、p（一天内失控出逃的概率估计：熔毁超时、紫色黎明/正午、
连锁、死人、别的出逃——不是自己工作结果）、un（不受控的掉计数器条件）、esc（出逃后）、link（联动）、why（分级理由）、src（源码依据）。
所有异想体共有的不受控条件不逐条重复：熔毁超时 CreatureModel.ExplodeOverload:660 设 0；紫色黎明 OutterGodDawn.cs:324 部门内设 0；
紫色正午 OutterGodNoon.cs:98 部门内随机 −1；猩红黎明 CircusDawn.cs:192 −1；恐慌员工开门 PanicOpenIsolate.cs:102 15%×等级 −1；
粉红小分队 BlackCorps.cs:226 部门 −1；无名怪婴哭泣部门 −1。所以计数器 1 的出逃者在这些事件里必出。
阶段：A = 第 1–10 天（L1–3，TETH/HE 装备）、B = 第 11–20 天（少数 L4，HE 护甲）、C = 第 21–35 天（8–13 名 L5，6–10 件 WAW 护甲；
第 5 周目实测 5 人 L5 队约 70 伤害/秒，打不动小红帽、次元衍射变体、白雪公主的苹果、贪婪之王）。
"""
from __future__ import annotations

import os
import re
import sys

NEVER, LATE, OK = "never", "late", "ok"

# 共同来源：docs/wiki/codex.json（计数器上限、HP、抗性）、resources.assets 里的异想体 XML。
EXTRACT_RISK: dict[int, dict] = {
    # ======================= never =======================
    100039: dict(tier=NEVER, cost=4.0, p=0.5,
                 un="计数器 1：任何通用掉计数器事件即出逃；熔毁处理也有 40–70% 出逃",
                 esc="HP 1500，R0 W0.5 B1.2 P1.5（免疫红）；穿走廊直线冲锋，正面 0.75 内红 390–410（一口一个），也吞出逃异想体",
                 link="出逃触发小红帽 −1、炎雀（同部门）−1、世界树 30%",
                 why="第 5 周目第 18–32 天反复出逃、吞掉 L5；打不动",
                 src="MagicalGirl_2.cs:483-504,171-330"),
    100023: dict(tier=NEVER, cost=3.0, p=0.5,
                 un="计数器 1：熔毁超时、紫色正午一下就出逃",
                 esc="HP 800，R0.5 W1 B0 P1.5（免疫黑）；瞬移到随机走廊铺藤蔓，藤蔓上每 4 秒黑 20–25，不回家",
                 link="出逃触发小红帽 −1",
                 why="第 24 天击杀队打不动（HOD10_ALL off），第 26、32 天各死 2 人以上",
                 src="SnowWhite.cs:169-173,195-343,447-462"),
    100032: dict(tier=NEVER, cost=9.0, p=0.4,
                 un="别的异想体每出逃一次 −1（计数器 3），大灰狼嚎叫直接设 0",
                 esc="HP 1000，R0.9 W0.6 B0.8 P1.2；远程红 15–18 打正面整条走廊 + 流血，近战红 9–12",
                 link="把任何一次出逃放大成两次；和大灰狼互相放出",
                 why="第 28/29/32 天共杀 15 人（含 5 名 L5），6 秒打死两名穿 WAW 护甲的 L5；第 10 周目第 46 天被黑归零放出来，25 秒打死 9 名 L5",
                 src="RedHood.cs:1017-1023,668-733,837-883"),
    100004: dict(tier=NEVER, cost=4.0, p=0.6,
                 un="熔毁等级每升一级（上一级死人 <3）−1：几乎每天必掉；计数器 1 时每次工作成功率 −20% 且 <70% 就出逃",
                 esc="HP 1200，R0.7 W1.2 B0.3 P1.5（抗黑）；激光每 0.5 秒黑 4–10 并给自己回血，瞬移落地黑 20–26",
                 link="警报 2 级时以英雄形态出去打别的出逃者，死人多了转反派",
                 why="掉计数器跟着熔毁等级走，不受控；反派打不动",
                 src="MagicalGirl.cs:886-921,524-542,1340-1380"),
    100005: dict(tier=NEVER, cost=8.0, p=0.5,
                 un="计数器 1；正义 ≤3 做完必掉、勇气 <4 进门恐慌必掉",
                 esc="三段各 2000 HP（每次变形回满）：LV1 红 18–21 → 蛋（免疫红）→ LV2 每 10 秒回血、30% 红 300 一击、长枪红 50–60 整条走廊",
                 link="伪装形态要鼠标狙击（插件没有命令）",
                 why="计数器 1 + 三段 2000 HP，第 6 周目没有能处理的队伍",
                 src="Nothing.cs:255-258,339-367,609-713"),
    100063: dict(tier=NEVER, cost=6.0, p=0.6,
                 un="恋人死亡设 0；全设施被感染者 ≥50% 设 0；普通/差都 −1（压迫成功率 0）",
                 esc="HP 1500，R−1（红伤回血）W1 B1.5 P0.8；黑 15–60，吃被感染者回 200，恋人被杀则暴怒回满",
                 link="收容中恋人就在传染：感染者 100–120 秒后死亡变成出逃子单位，持续制造死亡（喂大鸟/风云/尸山）",
                 why="收容时也在杀人，出逃打不动",
                 src="SlimeGirl.cs:240-258,315-319,359-376; SlimeLoverBuf.cs; SlimePawnBuf.cs:39-41"),
    100014: dict(tier=NEVER, cost=10.0, p=0.3,
                 un="计数器 1：差必掉；任何通用归零事件、以及每个“优”结果都 +1 名使徒（跨天保存）",
                 esc="12 名使徒后变白夜 T-03-46：HP 12000，W−2（白伤回血），使徒打不死、镰刀红 150–200 一击",
                 link="唯一解是设施里有一罪与百善 O-03-03 做忏悔；每天和别的部门异想体换房间",
                 why="使徒数单调增加且跨天保存，最终必出白夜",
                 src="WhiteNightSpace/PlagueDoctor.cs:158-213,241-322; DeathAngel.cs:609-711"),
    100064: dict(tier=NEVER, cost=5.0, p=0.3,
                 un="设施每死 5 人（含文职）−1；压迫工作做完、差、保护请求各 −1",
                 esc="4 支小队（各 450 HP）去 4 个部门中心，到点自爆：整部门白 30–40，并让该部门所有异想体计数器 −1",
                 link="设施级连锁出逃放大器（4 个部门同时 −1）",
                 why="死亡驱动（DEATH_DRIVEN，兜底也排除）+ 一次出逃给 4 个部门降计数器；703 按 ALEPH 计数（ALEPH_703），第 8 周目算过不值得当第三只（plan.md 12.11）",
                 src="PinkCorps.cs:538-573,669-704; BlackCorps.cs:151-226"),
    100054: dict(tier=NEVER, cost=2.0, p=0.4,
                 un="计数器 1；差必掉，40 秒内做完也掉（高等级员工做得快）",
                 esc="HP 330；瞬移到随机走廊不动、隐身，3.1 内有人就对 4 内所有单位红 500",
                 link="自动寻路的员工路过就死",
                 why="熔毁一次就放出一个看不见的一击必杀陷阱",
                 src="Bunny.cs:65-75,121-243"),
    100042: dict(tier=NEVER, cost=6.0, p=0.3,
                 un="设施每死 10 人（含文职）−1；带伤员工进门、差各 −1",
                 esc="HP 500 起，每吃 3 具尸体升级回满：1000 HP 黑 20–27 整条走廊 → 2000 HP 30% 黑 120–150 整条走廊",
                 link="死人越多越容易出、出来以后越吃越强；它杀的人再喂别人的死亡计数",
                 why="死亡驱动（DEATH_DRIVEN，兜底也排除）：第 7 周目第 38 天兜底收进，4 次尝试 4 次被考验杀文职推出来、每次吃 7–15 人",
                 src="DangoCreature.cs:186-220,856-895,673-713"),
    100008: dict(tier=NEVER, cost=3.0, p=0.3,
                 un="设施每死 5 人（含文职）−1；警报 ≥2 级直接设 0（考验、别的出逃都会拉警报）",
                 esc="HP 1600，R0.8 W1.2 B0.5 P1.5；不打人但每 10–12 秒魅惑部门里最低 HP 的员工 40 秒后吃掉，正面 HP ≤30% 处决",
                 link="和惩戒鸟、审判鸟同在：两只同时在外就召唤终末鸟；出逃触发小红帽/炎雀/世界树",
                 why="死亡驱动（DEATH_DRIVEN，兜底也排除）：第 7 周目第 23 天兜底收进，第 29/33/35/37/38 天被文职死亡推出来；碧蓝新星 703 当天必出",
                 src="BigBird.cs:289-306,969-998,308-420; BossBird.cs:444-485"),
    100033: dict(tier=NEVER, cost=5.0, p=0.2,
                 un="小红帽进它门口走廊 −2，带流血的人进门口走廊各 −1",
                 esc="HP 1600（2000×80%），每挨 300 伤害就瞬移到别的部门；咬红 10–16，嚎叫白 15–20 并回血",
                 link="HP ≤50% 时嚎叫让感知范围内所有收容中异想体计数器 −1；嚎叫传到小红帽让她满血出来",
                 why="打它的过程本身就在降别人的计数器",
                 src="BigBadWolf.cs:263-292,412-428,826-829,461-471"),
    100045: dict(tier=NEVER, cost=4.0, p=0.2,
                 un="当天第 5 次死亡、第 5 次恐慌、第 3 次出逃各 −1（计数器 5，每种一天一次）",
                 esc="妹妹 HP 1500，R1 W0.8 B1.5 P1，近战红 5–8 + 反伤；≤40% 后每 25 秒全部门白 30–45",
                 link="妹妹经过收容室门口就让那只异想体 −1（每室 30 秒一次）：设施级连锁",
                 why="只在坏日子出逃，一出来就满设施降计数器（第 5 周目第 29 天和小红帽一起出）",
                 src="BlackSwan.cs:183-212; BlackSwanSister.cs:208-235,373-452"),
    100017: dict(tier=NEVER, cost=3.0, p=0.4,
                 un="计数器 1：熔毁、紫色正午一下就哭",
                 esc="不出逃；哭泣时每 10 秒全部门白 8–12，10 秒后起每 40 秒全部门异想体计数器 −1，直到轮盘献祭一人（插件没有轮盘命令）",
                 link="部门连锁出逃源（第 5 周目第 19 天哭泣放出贪婪之王）",
                 why="计数器 1 + 部门级降计数器，停哭要轮盘",
                 src="NamelessFetus.cs:141-157,265-353"),
    100029: dict(tier=NEVER, cost=3.0, p=0.4,
                 un="计数器 1；优、差都 70% 掉（只有普通安全）",
                 esc="HP 1000，R1.2 W0 B0.5 P1.5（免疫白）；瞬移到随机走廊，15 秒读条后整条走廊白 50–70，恐慌者直接死",
                 link="杀人/恐慌喂黑天鹅、大鸟",
                 why="计数器 1，1000 HP 要 15 秒内打完，第 5 周目队伍做不到",
                 src="Alriune.cs:120-143,209-282"),
    100055: dict(tier=NEVER, cost=3.0, p=0.25,
                 un="（工作可控：差、工作 >40 秒各 −1）；熔毁超时、紫色黎明",
                 esc="HP 600，R0 W1.5 B0.8 P1（免疫红）；隐身，满设施游荡，1 内每 1.2 秒红 40",
                 link="出逃触发小红帽 −1",
                 why="第 32 天 5 人 L5 队打不动，出逃 = 整天在外杀人",
                 src="Wraith.cs:136-168,258-301"),
    100044: dict(tier=NEVER, cost=6.0, p=0.2,
                 un="工作时收容室不在镜头里立刻 −1、之后每 10 秒 −1（开工默认镜头 ortho 55 能看到整个设施，第 9 周目第 28–30 天一次没掉；出画面时由 workday.camera_lock 移回，还没触发过）",
                 esc="HP 800，R0 W1.2 B0.5 P1.5；镜头外每 3 秒整条走廊黑 150 并瞬移到有人的走廊",
                 link="和幸灾乐祸抢唯一的镜头",
                 why="镜头一离开就清走廊；镜头锁没在游戏里触发过，也没测过它出逃",
                 src="BloodyTree.cs:73-110,175-268"),
    # --- 第 5 周目第 33 天复查（plan.md 10.2）：计数器/出逃条件被不受控事件（死人、考验、别的出逃）推着走、后果要人命的，从 late 升上来 ---
    100105: dict(tier=NEVER, cost=3.0, p=0.5,
                 un="设施每死 10 人（员工+文职，处决除外，跨来源累计）−1；阴/阳出逃到它 15 内设 0；普通 30%、差必掉",
                 esc="HP 1200，R1.2 W0.8 B0.8 P1.5；近战红 23，6 秒读条冲锋第一个人红 250（冲锋时挨 100 伤害会眩晕），约 25 秒抓死一人",
                 link="出逃触发小红帽 −1；考验杀文职就在给它降计数器",
                 why="熔毁推到高等级的日子每层考验都杀文职，计数器 3 必被死人推到 0；第 5 周目第 33 天两次自行出逃并连带放出小红帽",
                 src="FengYun.cs:118-134,516-580,297-410"),
    # 第 9 周目第 40 天由 never 改成 late 40：原来的理由"祝福避不开"只在要对它工作时成立。观察满、E.G.O 不缺以后 no_work + no_meltdown，
    # 没有祝福（ParamInit 每天清掉）就没有出逃的路：没有计数器，熔毁爆了只扣能源（CreatureModel.ExplodeOverload），第 46 天黑清零也放不出它。
    100048: dict(tier=LATE, frm=40, cost=1.0, p=0.1,
                 un="没有计数器；工作结果“优”就给该员工上祝福（不能再派工），受祝福者当天死亡或恐慌（任何原因：考验、别的出逃）即出逃",
                 esc="HP 800，R1.2 W1 B0.8 P0.5；对走廊里随机单位扔剑苍 50（2–3 秒一下）",
                 link="考验、别的出逃杀了受祝福的人就放出它；苍伤无视护甲",
                 why="出逃条件是受祝福者的死亡/恐慌，考验日不受控；第 40 天起只收来放着，不对它工作",
                 src="KnightOfDespair.cs:150-157,187-199,235-240; KnightOfDespairBuf.cs:21-29"),
    100062: dict(tier=NEVER, cost=3.0, p=0.6,
                 un="计数器 1：别的异想体每出逃一次 30% −1；没人在做它时别处每做完 5 次 −1；做完它的工作本身也给做的人上祝福",
                 esc="不出逃；归零祝福一人；当天祝福满 5 人 → 全部失控变树苗死亡（树苗 400 HP，整条走廊白 9–12×棵数）",
                 link="出逃越多祝福越多；祝福死人再喂死亡计数",
                 why="计数器 1 被别处的工作和出逃推着掉，几乎天天归零；满 5 人就是 5 条命",
                 src="Yggdrasil.cs:345-360,565-680,698-705"),
    # ======================= late =======================
    100035: dict(tier=LATE, frm=18, cost=2.0, p=0.2,
                 un="终末鸟事件设 0（要惩戒鸟+大鸟都在）",
                 esc="HP 800，R0.8 W0.8 B0.8 P2；遇人停下 5 秒读条，整条走廊苍 30–40，冷却 20 秒",
                 link="和惩戒鸟、大鸟组成终末鸟（大鸟是 never）",
                 why="计数器可控；苍伤无视护甲，要 C 阶段的 HP",
                 src="LongBird.cs:184-300,377-444"),
    100047: dict(tier=LATE, frm=21, cost=2.0, p=0.2,
                 un="（工作可控：自律 1、恐慌必掉）；熔毁超时、紫色黎明",
                 esc="HP 200，R1.5；每个部门下药一条走廊，读条 8 秒后 24 倍速冲过，路线 3 内红 150",
                 link="冲锋也打出逃异想体",
                 why="第 32 天紫色黎明放出、冲死人；C 阶段在它停的 18 秒里打死",
                 src="Shark.cs:183-200,296-438"),
    100057: dict(tier=LATE, frm=21, cost=2.0, p=0.2,
                 un="（工作可控：差 −1、优 +1）；熔毁超时",
                 esc="HP 830，R1 W0.5 B1 P1.5；随机走廊不动，5.5 内最远的人 自律≤3 白 9–24，只受 5.5 内伤害",
                 link="无",
                 why="工作和镇压都要自律 4（第 8 天抽到时没人够）",
                 src="Porccu.cs:92-186,227-333"),
    100026: dict(tier=LATE, frm=18, cost=1.5, p=0.3,
                 un="计数器 1：通用事件即爆孢子",
                 esc="不出逃；归零给部门 3–5 人（含文职）上孢子：20 秒红 8×10，死者变工蜂（120 HP，红 6–10），工蜂杀人再生工蜂",
                 link="文职死亡喂大鸟/风云/尸山的死亡计数",
                 why="L1–2 成功率 0；孢子连锁要 C 阶段清",
                 src="QueenBee.cs:100-187; QueenBeeBuf.cs:73-131"),
    # 第 7 周目起 never（plan.md 10.6）：第 6 周目第 37、38 天三次出逃（熔毁超时、猩红黎明的小丑、第 4 次熔毁超时）共死 29 名 L5，
    # 阳在设施里时打倒阴 30 秒后复活、两只走到一起合体成龙（Yin.cs:248-310；YinAndYangDragonCollider），没有可行打法；
    # 它在中层/下层部门会熔毁，处理人赶不到就出逃。阴的 E.G.O 不在任何计划里，收它没有收益。
    100104: dict(tier=NEVER, cost=10.0, p=0.15,
                 un="（工作可控：差 −1）；装备阳每 30 秒 −1",
                 esc="HP 800，R0.5 W1.5 B0 P1（免疫黑）；触碰黑 25/3 秒，每 60 秒激光黑 100",
                 link="阳在设施里时 30 秒后复活；阴阳合体的龙交换 HP/SP（满血的人死）；出逃到风云 15 内让风云设 0",
                 why="第 6 周目第 37–38 天三次出逃死 29 名 L5（阳在时复活 + 合体成龙），没有打法",
                 src="Yin.cs:186-238,262-310; Yang.cs:78-155; FengYun.cs:485-494"),
    100046: dict(tier=LATE, frm=18, cost=1.0, p=0.2,
                 un="没有计数器（熔毁超时只扣能源）",
                 esc="不出逃；结果非优、做完时掉血就按比例感染，感染者 40–55 秒后变怪物（该员工损失）、靠近传染 30%",
                 link="感染者死亡喂死亡计数",
                 why="只能给满血、高成功率、有护甲的人做",
                 src="ViscusSnake.cs:68-142; ViscusSnakeBuf.cs:179-265"),
    100019: dict(tier=LATE, frm=18, cost=4.0, p=0.2,
                 un="（工作可控：优、差都 −1，只有普通安全）；熔毁超时",
                 esc="HP 2000，每乐章只吃一种伤害；部门中心不动，半径 1→35 白 30–50；第 4 乐章清空当天能源，终章杀死全设施恐慌者；约 110 秒后自己回去",
                 link="终章的死亡喂死亡计数",
                 why="仅作格布拉 703 的 ALEPH 目标（schedule.ALEPH_TARGETS），第 18 天起（第 18 天进聂扎克：上层核心已完成，不熔毁）",
                 src="SilentOrchestra.cs:224-231,278-302,604-650"),
    100056: dict(tier=LATE, frm=18, cost=5.0, p=0.2,
                 un="（工作可控：L≤4 进门恐慌必掉、差必掉）；熔毁超时",
                 esc="HP 1500，R0.6 W0.8 B0.4 P1；近战黑 23–26，杀人时无敌并生子体（300 HP），看见它 L≤4 和所有文职恐慌",
                 link="恐慌喂碧蓝新星、黑天鹅",
                 why="只有 L5 能做能打；仅作 703 目标，第 18 天起",
                 src="Censored.cs:126-172,275-399; CensoredCreatureBase.cs:189-243"),
    100058: dict(tier=LATE, frm=18, cost=5.0, p=0.2,
                 un="（工作可控：谨慎 ≤4 做完必掉）；熔毁超时",
                 esc="HP 2200，R0.4 W0.2 B0.8 P1.2；随机部门中心不动，每 5–8 秒全设施白 15–20，在外期间任何恐慌即死",
                 link="把全设施的恐慌变成死亡",
                 why="只有谨慎 5 能做；仅作 703 目标，第 18 天起",
                 src="BlueStar.cs:103-174,231-333"),
    100040: dict(tier=LATE, frm=11, cost=1.0, p=0.2,
                 un="（工作可控：差、连续 3 次非洞察 −1）",
                 esc="不出逃；归零吸引 4 人，第一个死并变成 545 HP 子单位（黑 5–10），其余恐慌",
                 link="子单位死亡给走廊里的人上孢子，恐慌者再被吸引",
                 why="R/B/P 在 L1–2 成功率 0",
                 src="YoungPrince.cs:236-269,469-611"),
    100001: dict(tier=LATE, frm=11, cost=1.0, p=0.3,
                 un="（工作可控：差 70%、普通 50%）；熔毁超时",
                 esc="HP 120，R0.5 W2 B1 P2；走到员工 8 内停 4.5–5.5 秒后自爆，整条走廊红 300（自爆回收不算镇压）",
                 link="自爆也打出逃异想体",
                 why="A 阶段 5 秒内打不掉 120 HP 就死一走廊",
                 src="MatchGirl.cs:96-176,220-276"),
    100011: dict(tier=LATE, frm=11, cost=1.0, p=0.3,
                 un="（工作可控：差 70%、普通 50%）；熔毁超时",
                 esc="HP 300，R0.5 W1 B2 P2；蓄力 3 秒冲到走廊尽头，1.5 内红 20–30，然后倒地 4 秒",
                 link="冲刺也打出逃异想体",
                 why="A 阶段一冲一个 L1–3",
                 src="Helper.cs:180-189,256-416,551-569"),
    100050: dict(tier=LATE, frm=11, cost=1.0, p=0.5,
                 un="计数器 1：通用事件即出逃",
                 esc="HP 500，R0.8 W0.5 B1.2 P2（抗白）；追 15 内的人，近战黑 3–7，杀人后回血 13",
                 link="无",
                 why="计数器 1；500 HP 抗白超出 A 阶段",
                 src="Scarecrow.cs:63-67,121-142,232-289"),
    100043: dict(tier=LATE, frm=11, cost=1.0, p=0.3,
                 un="（工作可控：正义 <3、勇气 >3 必掉，差 80%）；熔毁超时",
                 esc="HP 400，R0.5 W1.5 B1 P2；15 内最远的人白 10–15，蝴蝶白 3–4 连打，恐慌者被打即死",
                 link="蝴蝶也打出逃异想体",
                 why="第 5 周目 B 阶段打得动，A 阶段不行",
                 src="Butterfly.cs:236-265,384-557"),
    100060: dict(tier=LATE, frm=11, cost=1.0, p=0.3,
                 un="（工作可控：差必掉）；熔毁超时",
                 esc="HP 250；羊形态让走廊里的人睡着（收工时睡着的人死，唤醒要点 5 下，插件没有），50–70 秒后自己回去；挨打变鸡，哭叫白 3–5 并惊醒睡着的人",
                 link="被哭醒的人恐慌（喂惩戒鸟）",
                 why="出逃要马上打成鸡，A 阶段做不到",
                 src="Baku.cs:160-202,237-566"),
    100103: dict(tier=LATE, frm=11, cost=1.5, p=0.3,
                 un="（工作可控：普通/差必掉，正义 <3 再掉）；熔毁超时",
                 esc="不出逃；归零向随机走廊开一枪，穿透整条走廊黑 80（第 5 周目第 14 天一枪死 5 人）",
                 link="子弹也打异想体",
                 why="只有正义 III 以上做出“优”才不掉，A 阶段没人",
                 src="Freischutz.cs:54-121; FreischutzBullet.cs:22-80"),
    # ======================= ok =======================
    100018: dict(tier=OK, cost=0.5, p=0.4, un="计数器 1：通用事件即出逃", esc="HP 270，近战单体，4.5 秒一下", link="无",
                 why="A 阶段打得动", src="StraitJacket.cs:105-176"),
    100020: dict(tier=OK, cost=0.1, p=0.9, un="别的异想体开工 20% −1，员工恐慌必 −1", esc="HP 200；只啄不工作的人（累计 8–12 后自己回去）；被打则狂暴一口红 800–1200",
                 link="不让小红帽掉计数器；和大鸟、审判鸟组成终末鸟", why="不镇压就无害（knowledge no_suppress）", src="SmallBird.cs:30-145,656-694"),
    100021: dict(tier=OK, cost=0.2, p=0.5, un="别的异想体每做完一次 −1", esc="不出逃；归零后下一个进门的人失控 30 秒、白 20–30", link="无",
                 why="不出逃，不致命", src="OldLady.cs:50-87"),
    100036: dict(tier=OK, cost=0.5, p=0.3, un="（工作可控）；熔毁超时", esc="HP 230；整条走廊每 2 秒白 2–4", link="施法也打出逃异想体",
                 why="A 阶段打得动", src="Cosmos.cs:88-123,140-330"),
    100012: dict(tier=OK, cost=0.0, p=0.0, un="没有计数器", esc="不出逃", link="无", why="不做洞察、谨慎 ≥2", src="SpiderMom.cs:90-172"),
    100013: dict(tier=OK, cost=0.0, p=0.0, un="没有计数器", esc="不出逃", link="无", why="不连做两次压迫", src="BeautyBeast.cs:77-145"),
    100022: dict(tier=OK, cost=0.5, p=0.3, un="（工作可控）；熔毁超时", esc="不出逃；归零一次全部门白 18–24", link="自律 <2 的人做完恐慌", why="一次性部门白伤", src="LadyLookingAtWall.cs:55-147"),
    100027: dict(tier=OK, cost=0.0, p=0.0, un="没有计数器", esc="不出逃", link="无", why="勇气、自律 ≥2 才做", src="BloodBath.cs:38-110"),
    100037: dict(tier=OK, cost=0.0, p=0.0, un="没有计数器", esc="不出逃", link="压迫给的标记让持有者做沟通即死", why="不做压迫、勇气 ≥2", src="ArmorCreature.cs:111-247"),
    100007: dict(tier=OK, cost=0.5, p=0.3, un="（工作可控）；熔毁超时", esc="不出逃；归零起噪音每 20 秒扩一条走廊，白 4/3 秒，做回满 4 才停", link="恐慌喂惩戒鸟", why="不出逃", src="Mhz_1_76.cs:167-302"),
    100052: dict(tier=OK, cost=0.0, p=0.0, un="没有计数器", esc="不出逃", link="无", why="无害", src="ShyThing.cs:90-134"),
    100059: dict(tier=OK, cost=1.0, p=0.2, un="（工作可控：优、恐慌 −1）；熔毁超时", esc="不出逃；归零吸引最多 5 人，第一个到的死（常是文职）", link="之后一次工作全设施回满", why="最多死一人", src="Sakura.cs:127-214"),
    100106: dict(tier=OK, cost=0.5, p=0.3, un="（工作可控：非本能进门 50%、差必掉）；熔毁超时", esc="HP 230；红 3–4，吃掉一人就回去", link="无", why="A 阶段打得动", src="Ppodae.cs:123-192,354-386"),
    100002: dict(tier=OK, cost=0.0, p=0.0, un="没有计数器", esc="不出逃", link="无", why="不派上一个做它的人", src="HappyTeddy.cs:47-94"),
    100003: dict(tier=OK, cost=1.0, p=0.3, un="计数器 1：通用事件即附身", esc="附身一名自律 ≤2 的员工（HP×4.5），镇压 = 打死这人", link="算一次出逃（小红帽 −1）", why="每次损失一人，可控", src="RedShoes.cs:40-102; RedShoesSkill.cs:41-268"),
    100016: dict(tier=OK, cost=0.5, p=0.3, un="（工作可控）；熔毁超时", esc="HP 450，R1.5；整条走廊每 3 秒白 5–7，只在本部门", link="无", why="第 5 周目打过多次", src="Rudolph.cs:195-349"),
    100041: dict(tier=OK, cost=0.5, p=0.0, un="没有计数器", esc="持心的人当天去做别的异想体就死并生 350 HP 怪物", link="无", why="专人做", src="LittleWitch.cs:104-215; LittleWitchBuf.cs:68-93"),
    100102: dict(tier=OK, cost=0.5, p=0.0, un="没有计数器", esc="不出逃；吻两次冻住，决斗输两人死", link="穿荣耀之羽的人进门即死", why="选人可控（knowledge forbid_armor/forbid_gift）", src="SnowQueen.cs:205-389"),
    100049: dict(tier=OK, cost=1.0, p=0.2, un="镜头对着收容室工作每 5 秒 −1", esc="HP 800；只在镜头里行动，红 5–7", link="和穿刺乐园抢镜头", why="镜头移开就不动", src="LookAtMe.cs:77-176,304-356"),
    100051: dict(tier=OK, cost=1.0, p=0.1, un="（工作可控：自律 ≥3、差 −1）；通用事件只让它待命", esc="归零后下一个进门的人死、5 秒后出逃：HP 430，红 5–20，吃尸体回血", link="打出逃异想体", why="计数器 0 时不派人就不出逃", src="Lumberjack.cs:130-176,302-453"),
    100031: dict(tier=OK, cost=1.0, p=0.1, un="每天从 1 开始；持石者死亡 −4", esc="不出逃；归零所有持石者死", link="无", why="不做就没有持石者（knowledge no_work）", src="GalaxyBoy.cs:80-251; FriendTokenBuf.cs:50-128"),
    100006: dict(tier=OK, cost=1.0, p=0.1, un="（工作可控：差 −1）", esc="归零后下一个进门的人被扔进去，随后一名员工变袭击者（HP×2，红 16+）", link="袭击者杀的人再触发", why="计数器 0 时不派人", src="SingingMachine.cs:83-205"),
    100061: dict(tier=OK, cost=0.5, p=0.4, un="同部门别的异想体出逃 −1", esc="HP 1500；所在走廊每秒红 5，45–90 秒后自己回去；被打才冲锋白 90–110", link="出逃触发小红帽 −1", why="不打它就自己回去（knowledge no_suppress）", src="FireBird.cs:294-312,987-992,38-145"),
    100065: dict(tier=OK, cost=1.0, p=0.1, un="（工作可控：普通 30%、差、演奏各 −1）", esc="不出逃；归零生 1300 HP 子单位 95 秒后自己消失（红 14–16，黑 30–45）", link="无", why="不做演奏，子单位会自己走", src="Piano.cs:196-277,456-582"),
}

# 第 5 周目第 18–33 天收进设施、被这张表定为 never 的（plan.md 10.1 回顾用）
RUN5_TROUBLE = (100039, 100023, 100032, 100055, 100045, 100017, 100105)

ESCAPE_COST_BY_RISK = {"ZAYIN": 0.2, "TETH": 0.5, "HE": 1.0, "WAW": 2.0, "ALEPH": 4.0}
DEFAULT_P = 0.3


def tier(meta_id: int) -> str:
    return (EXTRACT_RISK.get(meta_id) or {}).get("tier", OK)


def allowed(meta_id: int, day: int) -> bool:
    """按风险表这一天能不能收（不看插件其他规则）。"""
    r = EXTRACT_RISK.get(meta_id)
    if not r or r["tier"] == OK:
        return True
    return r["tier"] == LATE and day >= r["frm"]


# 终末鸟（BossBird）：只有大鸟、惩戒鸟、审判鸟三只都在设施里才会生成（LongBird.cs:110-128 找齐另外两只才 GenerateBoss），
# 之后任意两只同时在外就召唤（BossBird.OnBirdEscape：escapedCreatures ≥2 且没人拿薄暝武器 200038）。
# 第 7 周目第 23 天兜底收了大鸟：凑齐第三只的候选一律不收（story.blocked / score_candidate / fallback_pick）。
BIRDS = (100008, 100020, 100035)   # 大鸟 O-02-40、惩戒鸟 O-02-56、审判鸟 O-02-62


def completes_birds(meta_id, facility) -> bool:
    """收下 meta_id 后三只鸟都在设施里（facility = 设施里已有的 metaId）。"""
    fac = set(facility or ())
    return meta_id in BIRDS and meta_id not in fac and all(b in fac for b in BIRDS if b != meta_id)


# ---------------- 死亡驱动的计数器（第 7 周目第 37–38 天的教训，plan.md 12.2）----------------
# 系统排查（decompiled/Assembly-CSharp 全部 `Observe(NoticeName.OnAgentDead / OnOfficerDie / OnAgentPanic / OnOfficerPanic)`
# 和全部 Sub/SetQliphothCounter 调用点）：计数器被"设施里任何人的死亡（含文职）"推着掉的只有下面五只。
# 文职死亡不受控：绿色正午、紫色正午一下能压死约 20 个文职，碧蓝新星在外时全设施伤害每下 20% 命中每个文职、恐慌的员工和文职直接处死（BlueStar.GiveGlobalDamage :307-331、OnNotice :287-293、OnTeleportEnd :248-272），
# 所以这五只在考验日几乎必出、拦不住（第 7 周目：大鸟第 29/33/35/37 天出逃，尸山第 38 天 4 次尝试 4 次出逃、死 7–15 人）。
# n = 每多少人死亡计数器 −1；处决弹（DeadType.EXECUTION）不算；每天开工重置（ParamInit / OnStageStart）。
DEATH_DRIVEN: dict[int, dict] = {
    100008: dict(n=5, qmax=5, src="BigBird.cs:969-998（Observe :958-959）；另：警报 ≥LEVEL2 直接设 0（OnFixedUpdate :289-306）",
                 note="大鸟 O-02-40：每 5 人 −1，25 人出逃；警报 LEVEL2 设 0"),
    100042: dict(n=10, qmax=2, src="DangoCreature.cs:856-895（ReduceAliveAgent :888-895；Observe :150-151，开工重置 :141-152）",
                 note="微笑的尸山 T-01-75：每 10 人 −1，20 人出逃；出逃后吃尸体升级（2000 HP）"),
    100105: dict(n=10, qmax=3, src="FengYun.cs:561-580（Observe :502-505）",
                 note="风云法师 D-01-110：每 10 人 −1，30 人出逃"),
    100064: dict(n=5, qmax=3, src="PinkCorps.cs:538-573（SubDeadCounter :566-573；Observe :162-164，开工重置 :174-182）",
                 note="粉红小分队 D-01-106：每 5 人 −1，15 人出逃；4 支小队到点自爆，所在部门全部异想体 −1（BlackCorps.cs:201-247）"),
    100045: dict(n=5, qmax=5, src="BlackSwan.cs:181-212（Observe :66-70）",
                 note="黑天鹅之梦 F-02-70：当天第 5 次死亡、第 5 次恐慌（都含文职）、第 3 次出逃各 −1"),
}
# 排查到、但不算"死亡驱动"的（已在表里分级，记在这里免得下次重查）：
# - 贪婪之王 O-01-04（MagicalGirl.cs:886-948）也听死亡，但方向相反：每升一级熔毁、上一级死人 <3 才 −1（never）；
# - 惩戒鸟 O-02-56（SmallBird.cs:654-671）：员工恐慌 −1（不含文职），出逃只啄不工作的人（ok，no_suppress）；
# - 绝望骑士（KnightOfDespairBuf.cs:21）、溶解之爱（SlimeLoverBuf.cs:45 -> SlimeGirl.cs:315-318）、银河之子（FriendTokenBuf.cs:113-118）：
#   只听"自己标记过的那名员工"的死亡；
# - 异世的肖像（OtherWorldPortrait.cs:217-254）、人皮启示录（ProphecyOfSkin.cs:161-176）听死亡/恐慌，但不碰计数器；
# - 工具 血肉偶像 T-09-79（MeatIdol.cs:98-103：用满 90 秒全设施计数器设 0）、3月27日的避难所 T-09-82（Shelter.cs:44-69：使用中每 5 秒
#   随机一只设 0）、别碰我（DontTouchMe.cs:247-261）：只在使用时触发，play 不用工具。
# 考验对所有异想体共有的掉计数器（紫色黎明 OutterGodDawn.cs:324 部门设 0、紫色正午 OutterGodNoon.cs:98 −1、猩红黎明 CircusDawn.cs:192 −1）
# 不单独分级；只被它们压低的计数器 1 出逃者按出逃后果分级（plan.md 10.2）。


def death_driven(meta_id) -> bool:
    return meta_id in DEATH_DRIVEN


# 一天里"文职 + 员工死亡 ≥ k 人"的概率（按天分段，第 7 周目实测估计，plan.md 12.2）：
# - 第 1–10 天只有黎明，几乎不死文职；第 11–20 天正午（绿色正午 20 秒 25 个文职）偶尔；
# - 第 21 天起：大鸟（25 人）第 23–38 天 16 天里出逃 5 天（29/33/35/37/38），尸山（20 人）第 38 天 4 次尝试 4 次出逃；
# - 第 37 天起（核心日推到 L8–L10、黄昏/午夜）按更高算。703 碧蓝新星日（每下 20% 命中每个文职、恐慌即处死）按必定（P_DEATH_703）。
P_DEATH = ((1, {15: 0.05, 20: 0.02, 25: 0.0, 30: 0.0}),
           (11, {15: 0.25, 20: 0.15, 25: 0.1, 30: 0.05}),
           (21, {15: 0.6, 20: 0.5, 25: 0.3, 30: 0.2}),
           (37, {15: 0.85, 20: 0.8, 25: 0.6, 30: 0.4}))
P_DEATH_703 = 1.0
RUN_END_DAY = 45          # 第 46 天起不再进入（每个周目第 45 天结算后开新档）
CHAIN_FACTOR = 0.5        # 设施里每多一只死亡驱动的异想体，出逃损失 +50%（它们互相喂死亡计数）


def deaths_to_escape(meta_id) -> int:
    d = DEATH_DRIVEN[meta_id]
    return d["n"] * d["qmax"]


def p_death_escape(meta_id, day: int) -> float:
    """死亡驱动的异想体在 day 这一天被死亡推出来的概率（P_DEATH 按 n×计数器上限取最近的档）。"""
    k = deaths_to_escape(meta_id)
    tab = [t for d0, t in P_DEATH if day >= d0][-1]
    key = min(tab, key=lambda x: (abs(x - k), x))
    p = tab[key]
    if meta_id == 100045:     # 黑天鹅要死亡、恐慌、出逃三种各凑满一次才 −3，单靠死亡到不了 0
        p *= 0.3
    return p


def p_day(meta_id, day: int, risk: str | None = None) -> float:
    """一天内失控出逃的概率：表里的 p；死亡驱动的取 max(p, 死亡推出来的概率)。表外的按 DEFAULT_P。"""
    r = EXTRACT_RISK.get(meta_id)
    p = r["p"] if r else DEFAULT_P
    if death_driven(meta_id):
        p = max(p, p_death_escape(meta_id, day))
    return p


def expected_loss(meta_id: int, risk: str | None = None) -> float:
    """一天的期望损失 = 失控出逃的损失 × 概率（表里的 p）。表外的按风险等级估。"""
    r = EXTRACT_RISK.get(meta_id)
    if r:
        return r["cost"] * r["p"]
    return ESCAPE_COST_BY_RISK.get(str(risk), 1.0) * DEFAULT_P


def escape_cost(meta_id, risk: str | None = None) -> float:
    r = EXTRACT_RISK.get(meta_id)
    return r["cost"] if r else ESCAPE_COST_BY_RISK.get(str(risk), 1.0)


def horizon_loss(meta_id, day: int, risk: str | None = None, facility=(), run_end: int = RUN_END_DAY,
                 aleph_703_days=()) -> float:
    """收下后到周目结束的期望损失（兜底排序用）：出逃损失 × 剩余每天失控概率之和（期望出逃次数）×
    （1 + CHAIN_FACTOR × 设施里已有的死亡驱动异想体数）。死亡驱动的在 aleph_703_days（碧蓝新星 703 日）按必出算。
    旧的 expected_loss 只看一天、不看连锁：第 7 周目兜底选了大鸟（0.9）和尸山（1.8），实际一只放了 5 天、一只一天吃 15 人。"""
    days = range(day, max(day, run_end) + 1)
    esc = 0.0
    for d in days:
        p = p_day(meta_id, d, risk)
        if death_driven(meta_id) and d in aleph_703_days:
            p = P_DEATH_703
        esc += p
    chain = sum(1 for m in facility or () if death_driven(m) and m != meta_id)
    if death_driven(meta_id):
        chain += 1        # 它自己出逃杀的人又在喂别的死亡计数（文职死亡也算），按至少一层连锁算
    return escape_cost(meta_id, risk) * esc * (1 + CHAIN_FACTOR * chain)


def fallback_pick(cands: list[dict], day: int, facility=(), run_end: int = RUN_END_DAY) -> dict | None:
    """三选一全部被拦时的兜底（plan.md 12.2）：
    1. 硬拒绝（refused）的、凑齐终末鸟三只的（completes_birds）不选；
    2. 死亡驱动的（DEATH_DRIVEN）排除：只有在剩下的全是死亡驱动时才从里面选；
    3. 其余按 horizon_loss（到周目结束的期望损失，含连锁）最小，同分选风险等级低的、再按 index。
    late 且已到 from 天的不算被拦（调用方已放行）；这里只在"全部被拦"时调用。"""
    order = {"ZAYIN": 1, "TETH": 2, "HE": 3, "WAW": 4, "ALEPH": 5}
    pool = [x for x in cands if not str(x.get("extractRule") or "").startswith("refused")
            and not completes_birds(x.get("metaId"), facility)]
    if not pool:
        return None
    calm = [x for x in pool if not death_driven(x.get("metaId"))]
    return min(calm or pool, key=lambda x: (horizon_loss(x.get("metaId"), day, x.get("risk"), facility, run_end),
                                            order.get(str(x.get("risk")), 3), x.get("index", 0)))


# ---------------- 格布拉 703 认的 ALEPH（plan.md 12.3）----------------
# 任务条件 SUPPRESS_CREATURE_BY_KIND ≥3 + CREATURE_LEVEL 5（isGlobal）。Mission.OnNotice(OnCreatureSuppressed)（Mission.cs:489-558）：
# 本体 HP ≤0 才算——例外是红舞鞋和粉红小分队（:493）；CheckCreature 的 CREATURE_LEVEL 对粉红小分队固定给 5（:1029-1035），
# 其余按风险等级。粉红小分队"被镇压" = 4 支小队都被打死或到点自爆（BlackCorps.OnSuppressed :153-157、OnExplosionEnd :196-199
# -> PinkCorps.OnBlackCropsSuppressed :657-667 -> model.Suppressed -> Notice OnCreatureSuppressed，CreatureModel.cs:921-923）：
# 不用打，放出来等它炸完就算一种 ALEPH。
ALEPH_703 = {
    100019: "沉默乐团 T-01-31：2000 HP，每乐章只吃一种伤害，乐章 4 清空能源（第 7 周目目标）",
    100056: "CENSORED O-03-89：1500 HP，只 L5 能靠近（第 7 周目目标）",
    100058: "碧蓝新星 O-03-93：2200 HP，全设施白伤、每下每个文职 20% 必死（第 7 周目目标）",
    100042: "微笑的尸山 T-01-75：1000 HP（R1.2），吃尸体升级；死亡驱动（每 10 人 −1）",
    100064: "粉红小分队 D-01-106：ZAYIN 风险但任务按 5 级算，小队炸完即算镇压；死亡驱动（每 5 人 −1）；4 个部门白 30–40、部门内计数器 −1",
    100005: "「一无所有」O-06-20：计数器 1、三段各 2000 HP（never，不可行）",
    100063: "溶解之爱 D-03-109：红伤回血、恋人死亡设 0（never，不可行）",
    100015: "白夜 T-03-46：疫医 12 名使徒后出现，12000 HP、白伤回血（不可行）",
}


def export() -> dict[str, dict]:
    """插件的 knowledge.extract 条目：never、late 都导出为 level "force"（插件的 "never" 是硬拒绝，三选一全是时会卡死抽取）。
    late 带 fromDay：插件从那天起不再按这条拦（Rules.ExtractProblem）。tier 只给人看。"""
    from . import knowledge
    out = {}
    for mid, r in EXTRACT_RISK.items():
        if r["tier"] == OK:
            continue
        name = (knowledge.codex().get(mid) or {}).get("code", str(mid))
        head = "EXTRACT_RISK never" if r["tier"] == NEVER else f"EXTRACT_RISK late (from day {r['frm']})"
        e = {"level": "force", "tier": r["tier"], "why": f"{head}: {name} {r['why']}"}
        if r["tier"] == LATE:
            e["fromDay"] = r["frm"]
        out[str(mid)] = e
    return out


# ---------------- docs/wiki/extract_risk.md ----------------
def _phase_marks(r: dict) -> str:
    if r["tier"] == NEVER:
        return "✗ ✗ ✗"
    if r["tier"] == LATE:
        return " ".join("✓" if r["frm"] <= lo else "◐" if r["frm"] <= hi else "✗" for lo, hi in ((1, 10), (11, 20), (21, 35)))
    return "✓ ✓ ✓"


def _wiki_names() -> dict[int, str]:
    """docs/wiki/abnormalities.json 的中文名（codex 的 name 有的只是编号）。"""
    import json
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "wiki", "abnormalities.json")
    try:
        with open(p, encoding="utf-8") as f:
            return {x["id"]: re.sub(r"<[^>]+>", "", x["name"]) for x in json.load(f)}
    except OSError:
        return {}


def markdown() -> str:
    from . import knowledge
    cx = knowledge.codex()
    names = _wiki_names()
    risk_order = {"ALEPH": 0, "WAW": 1, "HE": 2, "TETH": 3, "ZAYIN": 4}
    tier_order = {NEVER: 0, LATE: 1, OK: 2}
    rows = sorted(EXTRACT_RISK.items(), key=lambda kv: (tier_order[kv[1]["tier"]], kv[1].get("frm", 0),
                                                         risk_order.get((cx.get(kv[0]) or {}).get("risk"), 9), kv[0]))
    out = ["# 抽取风险分级", "",
           "由 `client/lobotomy_ctl/extract_risk.py` 生成（`python -m lobotomy_ctl.extract_risk md`），不要手改。"
           "分级规则、兜底算法和插件接入见 plan.md 第 10 节。",
           "",
           "- 阶段列：A 第 1–10 天 / B 第 11–20 天 / C 第 21–35 天，✓ = 这一阶段可以收，◐ = 阶段中途起可以收。",
           "- 期望损失 = 失控出逃一次的损失（员工当量）× 一天内失控的概率；只用于三选一全被拦时的兜底排序。",
           "- 「不受控」只列这只特有的条件；熔毁超时设 0、紫色黎明部门设 0、紫色正午/猩红黎明/恐慌开门/粉红小分队/无名怪婴各 −1 对所有有计数器的异想体都成立，"
           "所以计数器 1 的出逃者在这些事件里必出。",
           "", "| 分级 | A B C | 异想体 | 风险 | 计数器 | 不受控掉计数器 | 出逃后 | 联动 | 期望损失 | 理由 | 源码 |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for mid, r in rows:
        c = cx.get(mid) or {}
        lvl = r["tier"] + (f" {r['frm']}" if r["tier"] == LATE else "")
        out.append(f"| {lvl} | {_phase_marks(r)} | {c.get('code', mid)} {names.get(mid) or c.get('name', '')} | {c.get('risk', '')} | "
                   f"{c.get('qliphothMax', '')} | {r['un']} | {r['esc']} | {r['link']} | {r['cost'] * r['p']:.2f} | {r['why']} | `{r['src']}` |")
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    if argv[:1] == ["md"]:
        here = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(here, "..", "..", "docs", "wiki", "extract_risk.md")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(markdown())
        print("docs/wiki/extract_risk.md updated")
        return 0
    print("usage: python -m lobotomy_ctl.extract_risk md")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
