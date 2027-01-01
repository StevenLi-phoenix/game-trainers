"""玩家知识库：从游戏内已解锁的「管理须知」整理出的规则（玩家同样能看到这些文字）。

键为异想体 metaId。字段：
- min_level: 派工所需的员工属性等级下限，如 {"R": 2}（R=勇气 W=谨慎 B=自律 P=正义）
- max_level: 派工所需的员工属性等级上限（高于它会触发坏效果），如 {"B": 2}
- avoid:     不做的工作类型
- counter:   工作结果掉计数器的概率 {"BAD": p, "NORM": p}（源码各脚本的 OnReleaseWork/OnWorkCoolTimeEnd）。
             play 按它和当前计数器算掉计数器概率（play/workvalue.py），不再用一刀切的成功率门槛
- min_prob:  可选的硬性最低成功率（只在结果差会直接出逃等场合用）
- no_work:   日常派工不碰（需要专人或特殊打法；熔毁仍按 no_meltdown 决定）。玩家可用 play 的 --work-override 覆盖
- farm:      no_work 的例外：WAW+ 护甲或武器没买满时，普通日（workday.farm_day）按 ARMOR_FARM 派工攒 PE；买满、或 PE 到 farm_pe 就恢复不碰
- blesses:   结果"优"会祝福做它的人，他死亡/恐慌就出逃（绝望骑士）：play 当天把他留在收容室，不派工、不参战
- no_meltdown: 熔毁时也不派人（超时代价小于派工代价）
- no_repeat_agent: 不派上一个对它工作的人（快乐泰迪；realtime.LAST_WORKER）
- lock_after: 员工对它工作后，这么多秒内不派去别的异想体
- camera_away: 工作前要把镜头移开（幸灾乐祸）
- no_suppress: 出逃时不派人镇压（会自己回去，或镇压本身致命）
- suppress_min_level: 出逃时镇压者的属性等级下限
- work_drop: 日常派工的掉计数器概率上限 {"计数器": 上限}，比默认（workvalue.MAX_DROP）更严时生效（703 的 ALEPH）
- panic_drops: 精神 ≤0 也掉计数器（CENSORED）：workvalue 把恐慌概率并进掉计数器概率
- facility_sp_floor: 它在设施里时，日常工作做完后员工预期精神不低于最大精神的这个比例（碧蓝新星出逃后全设施白伤、恐慌即死；workday.sp_floor_reject）
- pe_priority: E.G.O 没买满时的日常派工加分（代替默认的 1.5；703 的 ALEPH 优先攒 PE）
- provoke_min_level: 霍德 10 / 703 逼出逃时代替 min_level 的属性等级下限（碧蓝新星：熔毁要 W5 B5，逼出逃用 W4 B5 做完 −1）
- extract:   抽取硬规则。"never" = 插件硬拒绝（只有管理员标志能放行；只给别碰我）。按出逃风险的分级（never/late/ok，导出为要 force）
             在 extract_risk.EXTRACT_RISK，EXTRACT_RISK 也从本模块引出
- why:       extract 规则的理由（拒绝信息里原样给出）
- good_kills: 属性低于该等级的员工工作结果为“优”时死亡（workvalue 把 P(优) 算进死亡概率）
- bad_kills: 工作结果为“差”时员工死亡（韦尔奇乐牌汽水；workvalue 把 P(差) 算进死亡概率）
- kit_hold / kit_needs_work: 工具；用了以后至少拿着（祷告）这么多秒、期间还要对普通异想体工作过一次，才能停 / 归还，否则死（binah._release_kits）
- panic_kills_reader: 工具；当天用过它的人恐慌即死（人皮启示录）
- death_cap: 只为装备做的异想体：单次死亡概率上限（代替 workvalue.MAX_DEATH 和练级日的 TRAIN_RISK）
- infect: {结果: 概率}，做完时按 概率 × 已损失生命比例 感染致死（裸巢；同样算进死亡概率）
- specialist: 设施里有它时，部署阶段保证至少一名主力达到这些属性等级（不够就花 LOB 补，play/prepare.specialist_upgrades）
- meltdown_fallback: 熔毁时没有合格员工可派（或专人赶不及）时，放宽 min_level 让其他员工去做；
             wait = 剩余秒数少于它才放宽（专人在世时先等专人），death_cap = {计数器: 允许的死亡概率}
- counter_once: counter 里每种结果当天只掉一次计数器（黑天鹅之梦）；play 记下当天出现过的结果，之后不再计入
- meltdown_min_escape: 熔毁时选期望损失最低的 (员工, 工作)，死亡 ≤0.3；都超过时和"不处理"比损失（realtime.min_escape_pick；超时必定出逃的计数器 1 异想体）
- escape_loss: 出逃一次的损失（员工当量，realtime.melt_loss；默认 2.0）
- forbid_gift: 身上有这些饰品（giftIds）的员工不派（冰雪女皇：有冰之碎片的人再被亲会冻住）
- zero_harm: 不会出逃，但计数器归零的效果和出逃一样要命（无名怪婴哭泣降同部门计数器、魔弹射手射穿走廊、面壁女全部门白伤）；
             零出逃日、小红帽计数器 1 时按"可能引发出逃"处理（workday.escape_guard）
- escape_harmless: 出逃无害、也不让小红帽雇佣兵掉计数器（惩戒鸟：RedHood.OnNotice 排除 SmallBird）
- camera_on: 镜头要一直对着它（穿刺乐园）；workday.camera_lock 锁镜头，没进画面时不派工
- once_per_melt: 护甲来源也一个熔毁等级只做一次（没观察过时估的成功率不含 −4%/次的过载减益）
- drop_cap: {计数器: 掉 1 概率上限}，代替 workvalue 的通用上限
- enter_trap: 计数器 0 时进门的人中招（老妇人：失控 30 秒、每 6 秒白 4–6，失控 = IsCrazy，同房间的人会自动打他）；
             计数器在员工走过去的路上还会被别处完成的工作压低，所以日常和熔毁都要求 计数器 > 正在工作的人数 + 1（enter_trap_blocked）
             "zero"：别处的工作不压计数器，只在计数器已经 ≤0 时不派（歌唱机）
- 缺 counter 规则：有计数器、不在 NO_RESULT_DROP 白名单的，rule() 补 UNKNOWN_COUNTER（差 100%、普通 50%）并标 counter_assumed
- seq_drop: 连续第 3 次不是这种工作就必掉计数器（大蘑菇 "W"）；realtime.work_blocked 按当天派出的工作拦第 3 次
- stack_kill: 同一员工净做 N 次（做别的异想体一次抵一次）就被转化死亡（大蘑菇 5）；realtime.work_blocked 拦第 N 次
- extract_penalty: 抽取打分扣分（不拒绝，只让 play 的默认选择避开；fundamentals.md 5.3 的"慎选"）

本文件的规则经 schedule.py 导出到 lc-plan.json，由插件在 extract.choose / agent.suppress 上强制执行。

熔毁（过载）时规则放宽：熔毁失败会让计数器减 1，危险异想体出逃的代价通常大于冒险派工。
"""

from . import extract_risk  # noqa: E402
from .extract_risk import EXTRACT_RISK  # noqa: E402,F401

RULES: dict[int, dict] = {
    # 韦尔奇乐牌汽水 F-05-52（Wellcheers.cs OnReleaseWork）：结果“差”（≤4 箱）或做完时恐慌，喝下饮料 10 秒后死亡（FinishDeadScene）。
    # 第 9 周目第 9 天：P 工作做出“差”，7.5 秒后当天收工，员工才没死。
    100028: {"bad_kills": True},
    # 人皮启示录 T-09-90（ProphecyOfSkin.cs OnNotice）：今天读过它的人一恐慌当场死，读一次白伤多受 25%。日常从不用工具；
    # 比纳核心解工具熔毁时只让一个人反复读（binah._solve 按 panic_kills_reader 排），client 拒绝别处的 agent.kit。
    300103: {"panic_kills_reader": True},
    # 血肉偶像（MeatIdol.OnReleaseWork）：祷告不满 20 秒就停 -> 当场死（第 43 天 1 人）；超过 90 秒也死
    300004: {"kit_hold": 21.5},
    # 癫狂研究员的笔记本（ResearcherNote.cs）：拿着不满 30 秒、或拿着时没对普通异想体工作过就归还 -> 自爆；拿着时累计受伤 >60 也自爆（第 43 天 3 人）
    300002: {"kit_hold": 31.0, "kit_needs_work": True},
    # 蜂后 T-04-50（QueenBee.cs OnWorkCoolTimeEnd / EmitSpore，计数器 1，不出逃）：冷却结束时差 70%、普通 50% 掉 1 -> 归零立刻给本部门
    # 随机 3–5 名员工/文职挂孢子：20 秒里每 2 秒红 8（共 80，再乘护甲和等级差），移动 ×0.5，在电梯里不计时；带着孢子死的人生出工蜂。
    # 22 箱要 ≥17 才是优，最好的人（洞察 V 60%）也多半只出普通 -> 每次工作约 45% 放孢子，文职基本必死。第 9 周目第 11 天以前没有规则，
    # 掉计数器的概率被算成 0。
    # 第 9 周目第 33 天自动抽取收了进来（观察 0）：904 要它观察满，还差 81 PE，约 5 次工作。自律 115 以上的 L5 做洞察成功率约 85%，
    # 一次放孢子的概率 6–8%（drop_cap）。攒到 farm_pe 就停。第 36 天早上观察买满，farm 关掉：装备不缺，不再冒险。
    100026: {"counter": {"BAD": 0.7, "NORM": 0.5}, "zero_harm": True, "escape_loss": 3.0,
             "drop_cap": {"1": 0.08}, "no_work": True, "farm": False, "farm_pe": 88, "once_per_melt": True},
    # 一无所有 O-06-20（Nothing.cs OnReleaseWork:255-300，计数器 1）：正义 ≤3 的人做完 −1（出逃）；正义 ≥4 只有结果差或恐慌才出事（做的人死，
    # 它套上皮）；勇气 <4 进已套皮的收容室会恐慌。出逃三段各 2000 HP。第 9 周目第 37 天重抽出三只 never，收它：往届存着 107 PE，观察只差
    # 30 PE，进来当天买满（904），日常不做；熔毁（只有比纳核心完成前）派勇气、正义 4 级以上的人。
    100005: {"no_work": True, "bad_kills": True, "min_level": {"R": 4, "P": 4}, "meltdown_min_escape": True, "escape_loss": 8.0,
             "end_day_if_out": True, "why": "Nothing There O-06-20: counter 1; justice <= 3 releases it; a BAD result kills the worker"},
    # 高鸟 O-02-62（LongBird.cs OnWorkCoolTimeEnd，计数器 2，出逃）：差 70%、普通 50% 掉 1；出逃后走廊里一见到人就蓄力 5 秒，
    # 打整条走廊所有人苍伤 30–40，冷却 20 秒。回收容室时计数器回满。第 9 周目第 11 天以前没有规则。
    # 第 9 周目第 23 天抽到：904 要它观察满（98 PE），一件 5 级护甲 120 PE、武器 150 PE（903 的余量）。计数器每天回满，所以计数器 2 时才做（drop_cap）：
    # 一次最多掉 1，剩 1 当天就不碰了，不会出逃。工作伤害是苍伤（按最大生命的百分比），workvalue 按没有子弹估；
    # 实际 HP ≤35% 就打回复子弹，所以上限放到 0.5%（只有 HP 高、洞察 75% 以上的 L5 过线）。
    100035: {"counter": {"BAD": 0.7, "NORM": 0.5}, "meltdown_min_escape": True, "escape_loss": 3.0,
             "drop_cap": {"2": 1.0, "1": 0.0}, "death_cap": 0.005},
    # 裸巢 O-02-74（ViscusSnake.cs GetSkillProb，Result_ProbValue）：感染者 40–55 秒后变怪物，等于死亡。
    # 第 9 周目只为红伤武器「蜕落之皮」（60 PE ×3，plan.md 12.23）做：no_work + farm，攒到 观察约 100 + 180 + 一点余量 就停；
    # 单次感染概率 ≤1.2%（满血、红抗 ≤0.5 的 L5 做本能才够低），约 20 次工作。
    100046: {"infect": {"BAD": 0.6, "NORM": 0.3}, "death_cap": 0.012, "no_work": True, "farm": True, "farm_pe": 300},
    # 老妇人 O-01-12（OldLady.cs:50-87、OldLadySpecialBuf.cs）：收容室没人时别处每完成一次工作 −1；计数器 ≤0 时进门的人
    # 被"孤独"缠上：LoseControl 30 秒（AgentModel.IsCrazy 为真）、每 6 秒白 4–6，工作取消。第 6 周目第 6 天伊果瑞（L2）
    # 从耶索德走过去的路上计数器归零，进门失控，被同房间的梅森用黑伤武器自动打死。
    100021: {"enter_trap": True},
    # 破裂盔甲：勇气 1 级完成工作即被斩首；压迫工作会附身“破裂盔甲-01”（携带者做沟通工作即死）
    100037: {"min_level": {"R": 2}, "avoid": ["P"]},
    # 棘刺公交（Porccu.cs，计数器上限 2，PE 区间 [8,14,18]：≤8 差、9–14 普通、15–18 优）：
    # - OnSkillGoalComplete：temperanceLevel ≤3（含 E.G.O 加成，即 state 的 B）的员工结果“优”时被杀；
    # - OnReleaseWork：结果差计数器 −1、优 +1（普通不变）；计数器归零即出逃；每天开工计数器重置为 2。
    # - 出逃后原地不动，攻击 5.5 内最远的员工：B≤3 受 9–24 白伤，B4 受 3–8；只受 5.5 内的伤害。打不动，不派人镇压。
    # 处理：日常工作只给 B≥4 的专人（specialist：部署时用 LOB 补出一名）；
    # 熔毁：先等专人；专人不在/剩余时间 < wait 秒时，让 B≤3 的员工按 P(优)=死亡、P(差)=掉计数器 选工作，
    # 死亡概率不超过 death_cap[当前计数器]（计数器 1 时出逃在即，可多冒险；2 时掉 1 也不会出逃）。
    100057: {"min_level": {"B": 4}, "suppress_min_level": {"B": 4}, "counter": {"BAD": 1.0},
             "good_kills": {"B": 4}, "specialist": {"B": 4},
             "meltdown_fallback": {"wait": 25, "death_cap": {1: 0.05, 2: 0.015}}},
    # 冰雪女皇 F-01-37（SnowQueen.OnEnterRoom）：穿炎雀护甲「荣耀之羽」（300061）的员工一进门就死（第 32 天第 3 次：Kim Nari
    # 熔毁派去做它，当场死亡）。state 只给护甲名字，按名字比。
    # 吻（OnReleaseWork）：结果差 100%、普通 50% 亲一下；第一次给冰之碎片（饰品 1021），已有碎片的人再被亲就冻住（_isBlockWork）；
    # 冻住后下一个来工作的人要和她决斗，胜率按勇气等级 10/30/50/80/100%，输了两人都死（KillTwoAgents），没人救的冻住者收工时死。
    # 所以有冰之碎片的人不做（forbid_gift）。她不会出逃（codex escapable=false），熔毁超时只扣能源（ExplodeOverload 计数器本来就是 0）。
    100102: {"forbid_armor": ["荣耀之羽"], "forbid_gift": [1021]},
    # 美女和野兽：连续压迫工作会让员工突变
    100013: {"avoid": ["P"]},
    # 无名怪婴（NamelessFetus.cs）：差 90%、普通 30% 掉计数器，归零后哭泣。
    # 哭泣（StartCrying）10 秒后、之后每 40 秒 SubAllQliphothCounters：同部门所有异想体计数器 −1。
    # 第 19 天：熔毁派了成功率 0.71 的人，结果掉计数器 -> 哭 -> 同在霍德的贪婪之王（计数器 1）出逃。
    # 熔毁超时同样归零，所以熔毁按 meltdown_min_escape 选掉计数器概率最低的组合。
    100017: {"counter": {"BAD": 0.9, "NORM": 0.3}, "meltdown_min_escape": True, "zero_harm": True, "escape_loss": 2.0},
    # 惩戒鸟（SmallBird.cs，第 18 天按源码复核，结论：不镇压）：
    # - 出逃：计数器 4，工作结果不影响；别的异想体每次开工 20% 掉 1（自己收容室有人工作时不掉），员工恐慌必掉 -> 几乎每天出逃。
    # - 普通出逃：HP 200（四抗 2.0），只啄不在工作中的员工，每下红 1，累计让员工掉 8–12 点 HP 就自己飞回收容室；
    #   在电梯里待 10 秒也回去。飞回走的是 Suppressed() 但 HP>0，不算镇压任务。恐慌员工出现时它飞去给那人回精神。
    # - 被打：第一个出手的非恐慌员工让它狂暴 60 秒（SmallBirdMadBuf）：HP 变 1000、霸体 5 秒，直奔那名员工，
    #   一口红 800–1200（任何人都秒杀），咬完立刻变成不可攻击并回家。要在它飞到出手者身边前打掉 1000 HP（四抗 2.0 = 500 实伤），
    #   近战出手者 1–2 秒内就被咬，做不到；所以镇压 = 死一人且多半打不死。
    # - 代价对比：不镇压只是收工时在外扣 1 LOB、插件加班阻断（escaped）；镇压是每次死一人。霍德 10 也不用它凑数（schedule.HOD10_ESCAPERS）。
    # 对策（plan.md 9.1）：出逃时让 1–2 名闲着的低级员工站到它所在走廊给它啄，满 8–12 点它就回去，加班阻断随之解除。
    100020: {"no_suppress": True, "escape_harmless": True},
    # 焦化少女（MatchGirl.cs）：差 70%、普通 50%
    100001: {"counter": {"BAD": 0.7, "NORM": 0.5}},
    # 1.76 兆赫（Mhz_1_76.cs）：差 80%、普通 40%、员工恐慌必掉；良 +1，满箱再 +1
    100007: {"counter": {"BAD": 0.8, "NORM": 0.4}},
    # 被遗弃的杀人魔（StraitJacket.cs）：差必掉
    100018: {"counter": {"BAD": 1.0}},
    # 宇宙碎片（Cosmos.cs）：OnWorkCoolTimeEnd 差 70%、普通 50%；OnReleaseWork 员工精神 0/恐慌必掉。计数器 2，HP 230（TETH）
    100036: {"counter": {"BAD": 0.7, "NORM": 0.5}, "meltdown_min_escape": True, "escape_loss": 0.7},
    # 白雪公主的苹果 F-04-42（SnowWhite.cs，计数器 1，第 23 天抽到，为了 WAW 护甲绿色枝干 50 PE ×2、W3）：
    # OnWorkCoolTimeEnd 差 70%、普通 50% 掉 1 -> 出逃（和贪婪之王一样）。出逃 HP 800、免疫黑伤，藤蔓上的员工挨黑 20–25。
    # 所以：日常不做、不镇压；熔毁按出逃概率最低选人；在外而能源已满就收工。PE 只用抽到时的库存买护甲。
    # 例外：霍德 10 当天它是第 4 种（HOD10 by_weapon），只由击杀队打（workday.fighters_for 的 only；不在外面时 end_day_if_out 照旧）。
    # 出逃行为（SnowWhite.cs UniqueEscape / ProcessVineAttack，第 24 天核实）：不移动；瞬移到任一开放部门的随机走廊
    # （不含部门主房间、电梯、HUBSHORT），从落点每 2 秒向两侧各铺 0.5 的藤蔓；藤蔓铺满这条走廊就施法 6 秒瞬移到下一条
    # （施法期间不攻击）。攻击只打和它同一条走廊、离任一段藤蔓 <1 的员工：每人每 4 秒黑 20–25（等级差按 WAW 算）；
    # 藤蔓上移动速度 ×0.4，藤蔓当天不消失但它走后不再伤人。出逃防御 R0.5 W1 B0 P1.5（codex），HP 800。
    # 所以：用远程 W（余香、刺耳嚎叫，射程 20）站在藤蔓外打；近战要站进藤蔓挨打，打对折算。
    100023: {"no_work": True, "no_suppress": True, "counter": {"BAD": 0.7, "NORM": 0.5}, "meltdown_min_escape": True,
             "end_day_if_out": True, "why": "Snow White's Apple F-04-42: counter 1, NORM 50% / BAD 70% escape; HP 800 immune to black"},
    # 炎雀 O-02-101（FireBird.cs，计数器 3，HP 1500）：OnReleaseWork 优 -1、普通 30% -1、差 +1；同部门别的异想体出逃 -1。
    # 出逃后 45–90 秒（ComeBackTime）自己回去；所在走廊始终每秒红 5（FireBird.cs:38-80,141）；被打（OnTakeDamage）才 annoyed、
    # 冲锋白 90–110 并致盲。所以不镇压、人离开它的走廊，等它回去。
    # 护甲荣耀之羽（WAW，50 PE ×2，R3 L3）是 104 要的 WAW 护甲来源（schedule.ARMOR_FARM），第 23 天抽到。
    100061: {"no_suppress": True, "counter": {"GOOD": 1.0, "NORM": 0.3}, "meltdown_min_escape": True, "escape_loss": 0.8,
             "why": "Firebird O-02-101: returns by itself in 45-90 s unless damaged; HP 1500"},
    # 小红帽雇佣兵 F-01-57（RedHood.cs，计数器 3，HP 1000，WAW；第 26 天记忆日抽到）：
    # OnNotice(OnEscape)：别的异想体每出逃一次（不含惩戒鸟、子单位、考验单位）计数器 −1，工作只有"上一个工作对象是大灰狼"才掉（OnWorkCoolTimeEnd）。
    # 出逃后（EscapeUpdate）在附近随机挑可伤害的单位追打，近战/远程/投掷三种特殊伤害。
    # 霍德 10 当天它是第 4 种目标（HOD10 的 self_escape：不用逼，第 3 只别的出逃时自己出来），由穿 WAW 护甲的 L5 击杀队打。
    # 其他日子：在外面而能源已满就收工（WAW 在外扣 5 LOB，比和 1000 HP 的 WAW 硬拼便宜）。日常工作不掉计数器，照常做（WAW 护甲 60 PE，L4 R3 P3）。
    # 零出逃（第 33 天起）：工作不掉计数器（场上没有大灰狼），熔毁超时 ExplodeOverload 设 0 -> 出逃，所以熔毁要处理，谁去都行。
    # 它的计数器由 workday.red_hood_watch 监控：降到 1 时停掉所有可能引发出逃的工作。
    100032: {"end_day_if_out": True, "meltdown_min_escape": True, "escape_loss": 4.0,
             "why": "Red Hood F-01-57: counter 3, -1 whenever another abnormality escapes; HP 1000 WAW"},
    # 梦中的洋流 T-02-71（Shark.cs OnReleaseWork，计数器 2）：自律等级 1 的员工做完必掉 1；做的人精神 0/恐慌必掉 1（恐慌由 workvalue 的门槛管）。
    # 出逃：每个开放部门挑一条横向走廊下药（泡泡：每 2 秒红 2–3、回精神 2–3、移速 ×0.4），施法 8 秒后以 24 倍速冲过一条，
    # 冲锋路线上 3 内的每个单位红 150（谁都一口死）；冲完全部走廊停 10 秒再掉头。HP 200（R1.5）但追着打会被冲死 -> 不放它，不当霍德 10 目标。
    # 护甲沉醉（WAW，40 PE ×3，L2 B2，观察 3）是 104 的 WAW 护甲来源（schedule.ARMOR_FARM）。
    100047: {"min_level": {"B": 2}, "meltdown_min_escape": True, "escape_loss": 3.0,
             "why": "Dreaming Current T-02-71: B1 worker drops its counter; escaped it dashes hallways for red 150"},
    # 次元衍射变体 O-03-88（第 27 天抽到）：管理须知 结果差立刻掉 1、工作超过 40 秒掉 1；出逃 HP 600 免疫红、员工和设备都感知不到。
    # 次元衍射变体（Wraith.cs）：OnWorkCoolTimeEnd 结果差掉 1；OnEnterRoom 起 40 秒计时，工作 40 秒还没结束再掉 1（workvalue 没算这一项）。
    # 出逃 600 HP、看不见，5 人队打不动（第 32 天第 3 次）-> 熔毁按出逃概率最低选人（meltdown_min_escape），出逃损失 3。
    # 第 6 周目第 27 天三选一全是 never，按兜底抽进来（第 28 天起在设施里）：计数器只有 2，40 秒掉 1 这条 workvalue 不算
    # （cubeSpeed 不在 codex 里，算不出时长），观察已满、E.G.O 武器已有 -> 日常不做（no_work），只按 meltdown_min_escape 处理熔毁。
    # 工作超过 40 秒掉 1（第 33 天补上）：时长 = 22 箱 / (XML workSpeed 0.35 × (1 + (观察速度加成 2+2 + 自律数值)/100))，
    # 自律 ≤49 的人 ≥41 秒必掉（雇人时自律压到 2 级：约 43 秒；不压的新人主属性 45 + 称号 6 + 2 = 53：40.04 秒，贴线）；现有 L4–L5 自律 ≥57，38.8 秒以下不掉。
    100055: {"counter": {"BAD": 1.0}, "no_work": True, "meltdown_min_escape": True, "escape_loss": 3.0,
             "agent_drop": [{"work_over": 40, "cubes": 22, "cube_speed": 0.35, "obs_speed": 4}],
             "why": "Dimensional Refraction O-03-88: BAD drops its counter; escaped it is invisible, 600 HP immune to red"},
    # D-02-107（Ppodae.cs，计数器 2）：OnEnterRoom 非本能工作 50% 掉 1；结果差再必掉 1。
    # workvalue 只按结果算：普通/优 0.5（进门那一下），差 1.0（进门 0.5 + 差 1，上限 1）
    100106: {"counter": {"BAD": 1.0, "NORM": 0.5, "GOOD": 0.5}, "counter_works": "WBP"},
    # 亡蝶葬仪 T-01-68（Butterfly.cs OnReleaseWork，计数器 2）：员工 justiceLevel <3 必掉 1、fortitudeLevel >3 必掉 1（都含 E.G.O 加成，
    # 即 state 的 P、R），结果差再 80% 掉 1。所以 P≤2 的人做两次就出逃，P≤2 且 R≥4 的人做一次就出逃。
    100043: {"counter": {"BAD": 0.8}, "agent_drop": [{"stat": "P", "lt": 3}, {"stat": "R", "gt": 3}],
             "meltdown_min_escape": True, "escape_loss": 1.0},
    # 雪橇鲁道夫 F-02-49（Rudolph.cs OnWorkCoolTimeEnd，计数器 2）：差 70%、普通 50% 掉 1
    100016: {"counter": {"BAD": 0.7, "NORM": 0.5}, "meltdown_min_escape": True, "escape_loss": 1.0},
    # 今天也很害羞 O-01-92（ShyThing.cs）：没有计数器（codex qliphothMax 0，脚本无计数器代码；extract_risk 核实），不设规则
    # 歌唱机 O-05-30（SingingMachine.cs，计数器上限 1，第 6 周目第 22 天按源码复核）：
    # - OnReleaseWork（100-113）：勇气等级 ≥4 或自律 ≤2（Rstat/Bstat = 含 E.G.O 的等级）的员工完成工作后被扔进去（InsertWorker）；
    #   结果差 −1，普通、优不变。别处的工作不影响它（没有 OnNotice）。
    # - OnEnterRoom（83-90）：计数器 ≤0 时进门的人被扔进去、计数器重置；5 秒后 ActivateMachine 让本部门一名空闲员工失控成袭击者。
    #   计数器不自动回满（没有 ActivateQliphothCounter 重写），所以计数器 0 时不派人进门（enter_trap "zero"）。
    # - 一律不派人（第 9 周目第 36 天）：L5 的勇气都是 IV 以上，做完就被扔进去；熔毁归零本身没有后果（没人进门什么都不发生），派人去解，
    #   晚到 3.6 秒，计数器已是 0，进门就死（Helligun）。
    100006: {"no_work": True, "no_meltdown": True, "min_level": {"B": 3}, "max_level": {"R": 3}, "counter": {"BAD": 1.0}, "enter_trap": "zero"},
    # 银河之子：拿了鹅卵石的员工去别的收容室会受伤并降它的计数器，归零时持石者全死 -> 只能专人做
    100031: {"no_work": True, "no_meltdown": True, "why": "pebble holders are hurt in other cells; needs a dedicated worker"},
    # 面壁女：自律 1 级进门即恐慌；沟通工作进门就掉计数器
    # （LadyLookingAtWall.cs）冷却结束时：普通 50%、差 70% 掉计数器；归零时对整个部门白伤
    100022: {"min_level": {"B": 2}, "avoid": ["B"], "counter": {"BAD": 0.7, "NORM": 0.5}, "zero_harm": True},
    # 蜘蛛巢：谨慎 1 级或做洞察工作会被缠成茧
    100012: {"min_level": {"W": 2}, "avoid": ["W"]},
    # 空虚之梦 T-02-99（Baku.cs，计数器 2）：自律 <2 级完成工作后永久沉睡；结果差掉计数器。
    # 出逃时不打：羊形态只让同走廊的人睡着（点 5 下就醒），50–70 秒后自己走回收容室；被打一下就变成鸡，叫声让睡着的人全部恐慌。
    # 第 9 周目第 22 天派 14 人去打：7 人恐慌，路易斯（L5）卡在睡着又恐慌的状态 140 秒叫不醒，收工时死（Uncontrollable_Baku.OnStageEnd）。
    100060: {"min_level": {"B": 2}, "counter": {"BAD": 1.0}, "no_suppress": True},
    # 热心的樵夫 F-05-32（Lumberjack.cs，计数器 1）：自律 ≥3 的人做完就 −1；归零时它只是等着，下一个进门的人死、5 秒后出逃（enter_trap "zero"：
    # 归零就不派人）。收工时 ParamInit 把计数器补满，所以每天做一次没有风险，攒伐木者（武器 3/3 已满，现在攒护甲：黑抗 0.8，比纳核心用，plan.md 12.26）。
    100051: {"counter": {"BAD": 1.0}, "enter_trap": "zero"},
    # 索求智慧的稻草人 F-01-87（Scarecrow.cs，计数器 1）：OnReleaseWork 员工 prudenceLevel ≥3 记 1、结果差再记 1，
    # OnWorkCoolTimeEnd 一次扣掉 -> 谨慎 III 以上的人做一次必出逃（agent_drop），结果差也必出逃。日常只给 W≤2 的人（max_level）；
    # 霍德 10 逼出逃时反过来用 W≥3 的人（HOD10 的 provoke_any_level）。
    100050: {"max_level": {"W": 2}, "min_prob": 0.75, "counter": {"BAD": 1.0}, "agent_drop": [{"stat": "W", "gt": 2}],
             "meltdown_min_escape": True, "escape_loss": 1.5},
    # 小帮手 T-05-41（Helper.cs OnWorkCoolTimeEnd，计数器 2）：差 70%、普通 50% 掉 1
    100011: {"counter": {"BAD": 0.7, "NORM": 0.5}},
    # 血浴缸 T-05-51（BloodBath.cs:47-66）：OnFinishWork 员工 fortitudeLevel 或 temperanceLevel == 1 就被拉进浴缸（死亡），手 +1；
    # 3 只手时进门的人都死（OnEnterRoom）。手每天开工清零。第 6 周目第 19 天新雇的萨摩（L1）开工第一件就做它，死亡。
    100027: {"min_level": {"R": 2, "B": 2}},
    # 大蘑菇 O-04-66（YoungPrince.cs:172-279，计数器 2，WAW，第 18 天抽到）：OnWorkCoolTimeEnd 结果差掉 1；OnReleaseWork 连续第 3 次
    # 非洞察（W，skill id 2）的工作掉 1 并重新计数（seq_drop）；每名员工做它一次 workStack +20、做别的异想体一次 −20，到 100
    # （净 5 次）这人被转化成 545 HP 的"大蘑菇-1"（stack_kill）。归零吸引 4 人，第一个到的被转化，其余恐慌。
    # workStack 每天开工清空；oldWorkId 不在 ParamInit 里重置（跨天是否保留未核实，play 按每天从 0 数）。
    100040: {"counter": {"BAD": 1.0}, "zero_harm": True, "escape_loss": 2.0, "seq_drop": "W", "stack_kill": 5},
    # 月光女神 D-01-105（Piano.cs:196-277，计数器 3，WAW，抽取白名单）：OnReleaseWork 普通 30%、差必掉 1。
    # 演奏（skill id 7）不是独立按钮：HasUniqueWorkSelect(2) 把洞察（W，按钮 2）换成演奏。演奏结束 OnFinishWork：员工
    # HP 减半，自律（prudenceLevel = W 等级，含霍德核心减益）<3 时精神清零、恐慌；计数器必掉 1，当天第 3 次演奏进门就归零。
    # 第 6 周目第 25 天霍德核心两次都派艾卡沙（W4，减益后 W2）做 W，恐慌，第 2 次被同事"打醒"打死。W 一律不做。
    # 归零生 1300 HP 子单位（红 14–16，黑 30–45），95 秒后自己消失。
    100065: {"counter": {"BAD": 1.0, "NORM": 0.3}, "avoid": ["W"], "zero_harm": True, "escape_loss": 2.0},
    # 樱下墓 O-04-100（Sakura.cs，计数器 3，不出逃）：OnWorkCoolTimeEnd 结果"优"必掉 1，OnReleaseWork 员工恐慌/精神 0 掉 1；
    # 只有 Reset（献祭/取消吸引之后）才回满，每天开工重置。归零 ActivateSkill：从没在工作、没恐慌的员工和文职里随机吸引最多 5 人
    # 走向它，第一个到的被吸进树里死亡（OnArrive -> Sacrifice -> Die），其余解除并受白 15–18。第 6 周目第 14、16 天各死一名 L2：
    # 以前没有 counter 规则，workvalue 把它的掉计数器概率算成 0，一天做出 3 次"优"。zero_harm：归零的代价按出逃算。
    100059: {"counter": {"GOOD": 1.0}, "zero_harm": True, "escape_loss": 1.0},
    # 红舞鞋：自律 <3 级完成工作会穿上鞋子
    # RedShoes.cs:50-70、RedShoesSkill.TryAttract：计数器 1，冷却结束时普通 50%、差 70% 掉 1；归零附身一名自律 ≤2 的员工/文职
    # （失控走向它，HP×4.5，镇压 = 打死这人）。第 6 周目第 21 天以前没有 counter 规则，掉计数器概率算成 0，开工 168 秒就附身。
    100003: {"min_level": {"B": 3}, "suppress_min_level": {"B": 3}, "counter": {"BAD": 0.7, "NORM": 0.5}, "zero_harm": True,
             "escape_loss": 1.5, "meltdown_min_escape": True},
    # （第 6 周目第 22 天第 2 次：熔毁按通用规则派了成功率 ~0.8 的 R，结果掉计数器，附身提法列特的新人苏珊（B1），被同事打死。
    #  熔毁改按 meltdown_min_escape 选附身概率最低的组合。附身目标先找本部门 B≤2 的空闲员工，再全设施，最后文职：RedShoesSkill.GetTargetList）
    # 碧蓝新星 O-03-93（BlueStar.cs:103-134，计数器 2，第 6 周目第 23 天高危日三选一全是单外 WAW+，按分数被抽进来）：
    # - OnEnterRoom：自律 ≤3 的人进门即死；OnWorkClosed：谨慎 ≤4 做完 −1；进门起 ≥60 秒才做完 −1 并且做的人死。
    # - 工作时长：33 箱，每秒 cubeSpeed 0.32（XML workSpeed）×(1 + (观察速度加成 + 员工自律数值)/100)：自律 85 约 56 秒、70 约 61 秒（死）。
    #   所以只给 谨慎 V、自律 V（数值 ≥85）的人做；日常不做（只为 703 攒观察），熔毁按出逃代价最低派。出逃：2200 HP，全设施白伤，在外时恐慌即死。
    # - 霍德核心日全员属性 −15/−25/−35，没人够 W5 B5：它的熔毁没人能处理，两次超时就出逃（主控注意）。
    #   熔毁超时 ExplodeOverload 直接设 0（出逃），谨慎 IV、自律 V 的人做完只 −1，比超时好：agent_drop 让 min_escape_pick 算进去。
    #   时长看自律数值（UseSkill.workSpeed ≈ 自律数值，含霍德核心的 −15/−25/−35）：min_stat B 78（约 57.6 秒）。
    #   state 里没有数值时按等级保守（78 -> 要 V）；熔毁时 realtime.handle_meltdowns 用 manage.state full 补上 stats。
    #   出逃后 UniqueEscape -> CheckNearWorkerEncounting：同一 passage 里 temperanceLevel ≤2 且 prudenceLevel ≤3 的人直接进死亡动画
    #   （含 E.G.O 加成的等级；管理须知写"或"，源码是"且"）-> 镇压者至少自律 III（suppress_min_level，插件 agent.suppress 也拒绝）。
    #   第 7 周目（2026-12-14 主控定）：熔毁只派 W5 B5、自律数值 ≥78 的人（不掉计数器、做得完），W4 只在 703 逼出逃时用（provoke_min_level）。
    # all_hands（workday.fighters_for）：出逃后只有全设施白伤（BlueStar.GiveGlobalDamage），在它身边打不比别处危险 -> 能镇压的人全上，
    # 不看精神门槛、不撤（第 7 周目第 33 天第 2 次：3–6 人打 48 秒只掉 975 HP，全设施精神被磨空，恐慌即死 8 人）
    100058: {"all_hands": True, "min_level": {"W": 5, "B": 5}, "min_stat": {"B": 78}, "provoke_min_level": {"B": 5},
             "agent_drop": [{"stat": "W", "lt": 5}], "no_work": True, "counter": {},
             # farm（第 8 周目第 38 天起）：新星之声武器 222 PE，第 37 天已有 192，差 30（1–2 次工作）。W5 B5、自律 ≥78 的人做不掉计数器。
             # 704 能打的人合计输出：红龛 +23%、苍龛 +27%、琥珀虫 +23%（plan.md 12.13）
             # 第 9 周目第 18 天进设施：要买甲 150 + 武器 222 ×2（903），一天能攒够，上限放到总价。第 8 周目实测一次 44–55 秒、23–31 PE。
             "farm": True, "farm_pe": 594,
             "suppress_min_level": {"B": 3}, "facility_sp_floor": 0.7,
             "meltdown_min_escape": True, "escape_loss": 8.0, "end_day_if_out": True, "restart_if_out": "before_quota",
             # drain（hod10.drain_*，源码出处见 hod10 "全设施白伤" 一节）：每下白 15–20 × 护甲 W × 等级差（攻击等级 5），传送完 ~9 秒第一下、
             # 平均 6.4 秒一下（第 33 天实测）；每下每个文职 20% 必死（BlueStarBuf lazyStart 没存）-> 第 2 下左右大鸟出逃。
             "drain": {"type": "W", "min": 15, "max": 20, "attack_level": 5, "first": 9.0, "period": 6.4, "officer_kill": 0.2},
             "why": "Blue Star O-03-93: B<=3 dies on entry, W<=4 drops its counter, >=60 s of work kills; escaped it turns every panic into death"},
    # CENSORED O-03-89（Censored.cs:126-148，计数器 2；第 7 周目 703 目标）：OnEnterRoom 员工等级 ≤4 -> 精神 0、恐慌；
    # OnReleaseWork 精神 ≤0 或结果差各 −1。工作 4（压迫 P，WorkTypes：1 R / 2 W / 3 B / 4 P）被换成"V 工作"轮盘（HasUniqueCommandAction -> SelectVictim），avoid。
    # 出逃：HP 1500，R0.6 W0.8 B0.4 P1（XML defense 1）；追 30 内的人，3.5 内近战黑 23–26；杀人时吃尸体、整个动画期间不受伤害
    # （CanTakeDamage：_childOrigin 非空）并生 300 HP 子体；CensoredCreatureBase.CheckNear：看见它的 L≤4 员工精神 0 恐慌、文职全恐慌
    # -> 做、熔毁、镇压都只给 L5（min_agent_level / suppress_min_agent_level）。熔毁按出逃代价最低派。
    # end_day_if_out（三只都有，第 7 周目第 29 天加）：不是 703 当天出逃（熔毁超时、考验）时能源一满就收工，不去硬打——
    # 703 要三只同一天打完，平时打死一只没有用；第 29 天第 1 次 CENSORED 熔毁超时出逃，5 人一组 + 零散补人去打，死 6 人、吃尸体生子体。
    # 703 当天 HOD10 目标不算 roamer（workday.stop 的 h10_now 排除），照常由击杀队打。
    # 第 7 周目（主控 2026-12-14）：日常要给 703 的三只攒 PE（pe_priority），但只做算过安全的：计数器 2 时掉计数器 ≤10%、
    # 计数器 1 时不做（work_drop）；精神 ≤0 也掉 1（panic_drops：恐慌概率并进掉计数器概率）。
    # 恐惧伤害（workvalue.horror_damage，第 8 周目第 29 天）：L5 每次进门、每次它出逃后第一次照面各扣最大精神的 60%，不减伤。
    # 进门后还要扛 32 箱的黑伤：WAW 以上、B 系数 0.4 的护甲（月光、新星之声）+ 满精神才稳；B 0.6 勉强，再差的做到一半就恐慌、一次掉 2。
    100056: {"min_agent_level": 5, "suppress_min_agent_level": 5, "avoid": ["P"], "counter": {"BAD": 1.0},
             "panic_drops": True, "work_drop": {"1": 0.0, "2": 0.1}, "pe_priority": 3.0,
             # 第 8 周目第 31 天第 1 次：t=115（能源 269/840）熔毁超时出逃，零散去打 120 秒死 11 名 L5、本体只掉 85 HP、生 8 只子体
             "meltdown_min_escape": True, "escape_loss": 6.0, "end_day_if_out": True, "restart_if_out": "before_quota",
             # 照面扣 60% 后剩 40%，HE 护甲再挨一下剩 ~17%，再一下恐慌：挨过一下就撤，换下一个人
             "retreat_sp": 0.3, "retreat_hp": 0.4,
             "why": "CENSORED O-03-89: L<=4 panics on entry and on sight; kills spawn 300-HP children; L5 only"},
    # 沉默乐团 T-01-31（SilentOrchestra.cs，计数器 2；第 7 周目 703 目标）：OnWorkCoolTimeEnd 冷却结束时状态 ≤优 或 ≥差 各 −1
    # （优、差都掉，只有普通安全）-> 两次非普通结果就出逃。出逃（Escape:337-352）：6 秒后在本部门走廊中点现身，不移动；
    # 乐章 1–4 + 终章（OnMovementEnd:354-396），每 5 秒对半径内（1→10→15→20→35，按与它的距离分圈）的员工白 30–60 × 圈系数；
    # 每个乐章只吃一种伤害（SetDefenseType + XML defense 1–5）：乐章 1 只吃苍（×2）、2 只吃黑、3 只吃白、4 只吃红，终章全免疫；
    # 乐章 4 开始（OnFinale）清空当天全部能源；终章杀死全设施恐慌的员工（OnFinaleStartDead），之后自己回收容室（ForcelyReturn，
    # HP 没到 0 不算镇压）。HP 2000。熔毁按出逃代价最低派；703 当天能源达标前逼（hod10 early_only）。
    # 第 7 周目：日常攒 PE（pe_priority），只做结果多半是普通的组合（work_drop：计数器 2 时掉计数器 ≤10%，计数器 1 时不做）。
    100019: {"retreat_sp": 0.35, "counter": {"GOOD": 1.0, "BAD": 1.0}, "work_drop": {"1": 0.0, "2": 0.1}, "pe_priority": 3.0,
             "meltdown_min_escape": True, "escape_loss": 6.0, "end_day_if_out": True,
             "why": "Silent Orchestra T-01-31: GOOD and BAD both drop; escape drains all energy at movement 4 and kills the panicked"},
    # 阴 O-05-102（Yin.cs:196-208，计数器 2）：冷却结束时状态为差 −1（普通、优不变）；装备阳（不在设施里）才有每 30 秒 −1。
    # L1–2 成功率 0（codex），workvalue 按成功率自然排除。出逃 800 HP、免疫黑。
    # 阳 O-07-103（工具，第 24 天抽到）在设施里时（Yin.Escape/OnSuppressed/UniteYinAngYang）：阴出逃阳也跟着出来、走到同一处合体成龙；
    # 只打倒阴 30 秒后复活。所以阴日常不做（只剩 PE/经验，不值），熔毁按出逃代价最低派，出逃代价按龙算。
    # 第 6 周目第 37 天两次：阴出逃（t=114 熔毁超时、t=207 猩红黎明的小丑），阳跟着出来合体，十几秒内死 10 名 L5
    # （Yin.DamageToUnits 黑 30/次 + 合体后全图）。restart_if_out：一出来就判失败重开（有重开额度时），不去打。
    # 第 38 天第 4 次（没有重开额度，按打法上去打）死 19 名 L5。源码：阴黑伤免疫（B 0）、光环黑 25/3 秒、每 60 秒激光黑 100；
    # 打倒一只只会 DeathBrink，30 秒后满血复活并 MoveToNode(DstNode)（两只的共同目的地）-> 合体。两只不在同一 passage 时
    # Arrive 只在自己所在的 passage 里随机走，不会凑到一起；合体 = 龙飞过，碰到的员工 hp = maxHp − hp（满血的直接死）、
    # 收容中异想体计数器 c -> max − c（满计数器归零出逃）（YinAndYangDragonCollider）。阳（下面 300109）挨打把伤害按白伤反弹给出手的人、
    # 每 3 秒给身边单位回 20 HP/SP。所以都不打（no_suppress）：不打就不复活、不往一处走；人避开它们所在的走廊，在收容室里凑能源收工。
    100104: {"counter": {"BAD": 1.0}, "meltdown_min_escape": True, "escape_loss": 6.0, "no_work": True, "restart_if_out": True,
             "no_suppress": True,
             "why": "Yin O-05-102: with Yang in the facility an escape becomes the Yin-Yang dragon and Yin revives"},
    # 泰迪熊（HappyTeddy.OnEnterRoom）：进门的人 == 上一个做它的人（lastAgent）就被抱死 -> 日常不派；
    # 熔毁照常处理但不派上一个做它的人（no_repeat_agent，realtime.LAST_WORKER；第 29 天第 2 次艾西拉 L4 连做两次熔毁被抱死）
    100002: {"no_work": True, "no_repeat_agent": True, "why": "the same agent working it repeatedly is killed; needs rotation"},
    # 害羞的小孩：结果良时送礼物，持礼物的员工再去别的收容室会被体内的东西杀死
    100041: {"no_work": True, "no_meltdown": True, "why": "gift holders die when they work elsewhere; needs a dedicated worker"},
    # 精灵盛宴：工作后一段时间内去别的收容室有危险（第 4 周目实测）
    100053: {"lock_after": 45},
    # 幸灾乐祸：收容室在镜头里时成功率为 0（fundamentals.md 第 9 节）
    100049: {"camera_away": True},
    # 穿刺乐园 O-04-72（BloodyTree.cs，计数器 3）：只有「有人在里面工作、收容室不在画面里」时计数器才掉（立刻 −1，之后每 10 秒 −1），归零时里面的人死；
    # 工作结果只加不减。出逃后在画面里什么都不做，离开画面 3 秒就对整条走廊黑 150 并瞬移。所以镜头整天锁在它身上（camera_on）就没有风险。
    # 武器穿刺极乐是红 WAW，40 PE 一把、最多 4 把，对黑调律者每把 11.4（plan.md 12.25）。第 9 周目第 28 天抽取兜底收进。
    100044: {"camera_on": True, "counter": {}},
    # 魔弹射手 F-01-69（zero_harm：归零的效果和出逃一样要命）（Freischutz.cs，计数器 3）：结果普通、差必掉 1（OnReleaseWork）；正义 <3 的员工完成工作再必掉 1（OnFinishWork）；
    # 归零在随机走廊从左到右射穿一整条，黑伤大量（第 14 天第 1 次：P1 员工处理熔毁后一发打死耶索德 4 人 + 1 人）。
    # 所以只给正义 III 以上的人（日常和熔毁都是；没人合格时熔毁超时也只掉 1，和 P<3 去做至少掉 1 一样）。
    100103: {"min_level": {"P": 3}, "counter": {"BAD": 1.0, "NORM": 1.0}, "zero_harm": True},
    # 黑天鹅之梦 F-02-70（BlackSwan.cs，计数器 5，每天开工 ParamInit 重置）：五个兄弟各对应一个触发条件，每个只生效一次：
    # 工作结果普通（4 号）、差（3 号）各掉 1；设施累计 5 人死亡（不含处决弹）、5 人恐慌、3 只异想体出逃（不含子单位）各掉 1；
    # 别的原因（熔毁失败等）掉计数器时随机变一个兄弟。归零 -> 妹妹（子单位）在随机走廊出逃，镇压妹妹后本体回收。
    # 成功率：属性 I–II 全是 0，沟通任何等级都是 0；工作伤害白 5–6 × 24 箱 -> 只给 III 以上的人，靠 workvalue 的恐慌门槛筛。
    # counter_once：普通/差各自当天只掉一次，play 记下当天已出现过的结果（creature.feeling），之后不再算掉计数器。
    100045: {"avoid": ["B"], "counter": {"BAD": 1.0, "NORM": 1.0}, "counter_once": True},
    # 贪婪之王 O-01-64（MagicalGirl_2.cs，游戏内译名“魔法少女”，第 18 天抽到，在霍德；plan.md 9.5）：
    # - 计数器 1。OnWorkCoolTimeEnd：结果差 70%、普通 50% 掉 1（Prob(70)/Prob(50)），优不掉 -> 掉了就出逃（ActivateQliphothCounter -> Escape）。
    #   PE 区间 [7,15,22]：22 箱，成功 ≥16 箱才是优。成功率 R 50/50/55、B 50/50/55、P 40（属性 III–V），W 0。
    # - 出逃：HP 1500，防御 R0（免疫红伤）W0.5 B1.2 P1.5；随机挑一条横向走廊传送过去直线冲锋，正面 0.75 内的单位
    #   每次红 390–410（Swallow，谁都一口死）。只在 HP 打到 0 时 OnReturn。这支队伍打不动 -> no_suppress。
    # - 熔毁超时（CreatureModel.ExplodeOverload）：SetQliphothCounter(0) -> 必定出逃。处理熔毁的出逃概率最多 0.7，
    #   所以熔毁通常要处理（第 29 天起：死亡 ≤0.3 里选期望损失最低的；都超过就和不处理比损失）：meltdown_min_escape 让 realtime.min_escape_pick 在空闲员工里选出逃概率
    #   （= 0.7·P(差) + 0.5·P(普通)，按显示成功率的二项分布算）最低的 (员工, 工作)，死亡概率 ≤ MELT_DEATH_CAP 的优先；
    #   哪怕最好的组合也有 40% 出逃，也比不处理的 100% 低。不排除 L5 候选（出逃一次可能死好几个人）。
    # - 日常 no_work：每做一次约四到五成出逃，收益（WAW 护甲 60 PE、要 B4/L4）抵不过。
    # - 出逃后（第 18 天第 1 次：熔毁没处理，霍斯 L5 和 3 名 L1–2 在走廊被吞）：NodeSelection 只挑 HORIZONTAL 走廊，
    #   收容室（ISOLATEROOM）和部门主房间安全。end_day_if_out：能源已满就立刻收工（不等加班暂缓），在外收工扣 LOB 比死人便宜。
    # - escape_loss 2.0（员工当量，realtime.melt_loss）：能源没满时出逃，第 18 天死 4 人、第 26 天霍斯和狄瓦诺被吞；
    #   之后有 roamers 停派跨部门，按 2 人算。能源满了就立刻收工，按 MELT_ESCAPE_LOSS_QUOTA 算。
    100039: {"no_work": True, "no_suppress": True, "counter": {"BAD": 0.7, "NORM": 0.5}, "meltdown_min_escape": True,
             "end_day_if_out": True, "escape_loss": 2.0,
             "why": "King of Greed O-01-64: NORM 50% / BAD 70% escape at counter 1; HP 1500, immune to red"},
    # ---- 抽取规则（fundamentals.md 5.3）----
    # 别碰我：打开工作窗口本身就是"触碰"，设施直接毁灭
    100024: {"extract": "never", "why": "Don't Touch Me O-05-47: opening its work window destroys the facility"},
    # 死人/警报降计数器的几只（大鸟、风云、粉红小分队、尸山）的抽取规则在 extract_risk.EXTRACT_RISK（第 6 周目分级），这里只留派工规则
    # 大鸟 O-02-40（BigBird.cs，第 7 周目第 23 天 703 重抽后三选一全是 never 的兜底）：OnReleaseWork 结果差 −1、优 +1（普通不变）；
    # 设施每死 5 人（不含处决）−1；警报（EmergencyController）≥ LEVEL2 直接设 0（:289-306，分数 >50：死人 +4、恐慌 +2、
    # 出逃/考验 +风险分/开放部门数，state.emergency 可读）。出逃 HP 1600（R0.8 W1.2 B0.5 P1.5），不直接打人：本部门停电、
    # 摇灯魅惑员工，被魅惑的走到它面前被咬头。可以打。
    # 出逃后（第 7 周目第 33 天被吃 4 人）：attract_sefira -> workday.bird_sefiras：它所在部门的非战斗员工全撤出、收容室不躲那里；
    # retreat_hp 0.45：HP ≤30% 的人在它 2.75 以内直接被吃（CheckDeadScene），提早撤。击杀队一次 8 人（FIGHT_GROUP_BY_META），打死即解除全部魅惑。
    # hold_while：这些异想体在外时不打大鸟（workday.held）——碧蓝新星每下杀 ~20% 文职，打回去计数器回 5 再死 25 人又出来；
    # 在外的大鸟不再听死亡、不直接伤人，大家避开它的部门即可，碧蓝新星死了再打。它走进碧蓝新星所在部门时照常打（击杀队在那里会被魅惑）。
    100008: {"counter": {"BAD": 1.0}, "meltdown_min_escape": True, "escape_loss": 2.0, "attract_sefira": True, "retreat_hp": 0.45,
             "hold_while": [100058],
             "stage_at": 2,         # 计数器 ≤2（再死 10 人或一次差就出逃）：一组人先去提法列特 2 主房间等着（workday.stage_targets）
             "refill_good": True,   # 计数器没满时先派"优"概率最高的工作补回去（workday.refill_good；死人/结果差会一点点掉）
             "why": "Big Bird O-02-40: BAD drops, GOOD raises; every 5 deaths -1; emergency LEVEL2 sets 0"},
    # 微笑的尸山 T-01-75（DangoCreature.cs，计数器 2，出逃 HP 1000；第 7 周目第 38 天抽取兜底收进）：OnWorkCoolTimeEnd 结果差 −1；
    # 进门的人 hp < maxHp 立刻 −1（CheckEnterState）；工作中的人死亡 −1；设施里每死 10 人（员工 + 文职，处决弹不算）−1
    # （ReduceAliveAgent，开工重置）——紫色正午一下压死 20 个文职（OutterGodNoon.GiveAttackDmg），绿色正午 20 秒死 25 个，
    # 两次就出逃。成功率只有 R/P 4–5 级 50–55%：日常不做（PE 只为 904 观察，不值）；熔毁只派满血 L5（full_hp），按出逃概率最低选。
    100042: {"no_work": True, "counter": {"BAD": 1.0}, "full_hp": True, "min_agent_level": 5, "avoid": ["W", "B"],
             "meltdown_min_escape": True, "escape_loss": 6.0, "end_day_if_out": True,
             "why": "Mountain of Smiling Bodies T-01-75: BAD -1, injured entrant -1, every 10 deaths (officers too) -1; escape grows on corpses"},
    # 风云法师 D-01-110（FengYun.cs，计数器 3，出逃 HP 1200）：OnReleaseWork 结果差必掉 1、普通 30% 掉 1；设施里每死 10 人（含文职）掉 1。
    # 第 33 天抽取三选一（大灰狼 计数器 2 且和小红帽联动、微笑的尸山 ALEPH）里最不坏的。观察 0：日常不做，熔毁按出逃概率最低选人。
    100105: {"why": "D-01-110: deaths lower its counter (chain escapes)",
             "no_work": True, "counter": {"BAD": 1.0, "NORM": 0.3}, "meltdown_min_escape": True, "escape_loss": 3.0},
    # 绝望骑士 O-01-73（KnightOfDespair.cs，没有计数器；第 8 周目第 28 天三个全是 never 的兜底）：只有一条出逃路：工作结果"优"祝福
    # 做的人（:151-158,188-199），受祝福者当天死亡/恐慌就出逃（KnightOfDespairBuf.cs:21-29）。一次都不做就没有祝福，永远不出逃；
    # 熔毁超时只扣 5 × 熔毁等级 的能源（CreatureModel.ExplodeOverload:648-662，没有计数器可清零）-> 日常和熔毁都不派人。
    # farm（第 8 周目第 31 天起）：盈泪之剑护甲（WAW，60 PE、观察 4）没买时，普通日照常派工攒 PE。第一个"优"祝福一个人，之后当天不再祝福别人
    # （CheckBless:BlessedWorker != null）；受祝福的人当天不能派工（KnightOfDespairBuf.Check），play 让他整天待在收容室里
    # （workday._hide_blessed），不死不恐慌就不出逃，收工自动清掉。703、核心、黄昏/午夜日不做（workday.farm_day）。
    100048: {"no_work": True, "no_meltdown": True, "farm": True, "farm_pe": 70, "blesses": True,
             "why": "Knight of Despair O-01-73: GOOD blesses the worker; it escapes when that worker dies or panics; no work = no blessing = never escapes"},
    # 时限或干扰型工具（fundamentals.md 5.3）：要定期使用；信念与承诺失败会毁掉 E.G.O；汁液有概率秒杀
    300108: {"extract_penalty": 100, "why": "T-09-97: failure destroys E.G.O"},
    # HellTrain.cs：没人进去用就每 150 秒发一班，对路线上没在工作的人各打 100 黑，躲在收容室里也中。打法程序不用工具，收进来就每天死人
    # （第 12 周目第 14 天：两班各死 1 人）。unattended_harm：抽取时排在所有别的工具后面，剩下的也不好就重抽。
    300102: {"extract_penalty": 400, "unattended_harm": True, "why": "T-09-86: departs every 150 s unless used, 100 black to anyone on its path"},
    # BigTreeSap.cs：爆炸概率 = (explodeLevel − 1)×15%，OnStageStart 重置成 1 -> 每天第一次是 0%。观察 4 级要用 10 次（observeData care_3），一天一次
    300005: {"extract_penalty": 100, "why": "T-09-80: chance of instant death", "daily_safe_field": ("explodeLevel", 1), "observe_to": 5},
    # 阳 O-07-103（Yang.cs:39-155）：装备者每 30 秒让阴 −1；阴出逃时阳一起出逃并合体（Yin.cs:248-310）。第 6 周目第 24 天三选一里被选上。
    300109: {"extract_penalty": 150, "no_suppress": True,
             "why": "Yang O-07-103: escapes with Yin and fuses into the dragon; equipping it drains Yin's counter; "
                    "hits on it are reflected as white damage (Yang.OnTakeDamage)"},
    # 回溯之钟：比纳第三阶段最简单的解法（fundamentals.md 5.2）
    # 904 的观察：用 5 次就满（observeData care_3 = 5）。每用一次亮一盏灯，四盏全亮后下一个进门的人启动它、自己会死（ReverseClock.cs
    # OnEnterRoom / Retrograde；不是 L5 启动则全设施一半人死一半恐慌）。灯每天开工清零，所以第三盏没亮才用（一天 3 次，两天观察满）。
    # 它不会熔毁（CreatureOverloadManager.cs:138、BinahCoreScript.cs:626）。
    300110: {"extract_penalty": -60, "why": "D-09-104: Binah phase 3", "daily_safe_field": ("_animScript.lampSlots[2].isActivated", False), "observe_to": 5},
}

# ---- E.G.O 装备规则（第 15 天后按源码一次性排查：EquipmentScriptBase 的全部 117 个子类 + resources.assets 里 217 件装备的 XML）----
# 排查方法：splash 穿透/溅射在 splashInfo.iff=false 时不分敌我（WeaponModel.cs 116 行 `actor.IsHostile(unit) || !splashInfo.iff`）；
# XML 里只有 200103 写了 iff="false"，脚本里改 iff 的只有大灰狼、小红帽（BossBirdWeapon 的 skillInfo 从未被使用）；
# 再搜各脚本里对持有者自己的 TakeDamage、扣精神、debuff。护甲、饰品里没有伤害队友或自己的效果（饰品的危险在异想体脚本里，见各异想体规则）。
# 字段：never = 不买不配、身上有就卸下；min_level = 低于这些属性等级不配；ally_hit_below_hp = 持有者 HP 比例低于它时会打到同事
# （play：参战门槛和撤退线都提到它之上）；note = 只记录、不限制。
EGO_RULES: dict[int, dict] = {
    # 魔弹（F-01-69 武器）：XML <splash type="penetration" iff="false"/>，黑 20–22 穿透整条走廊连同事一起打。
    # 第 14 天达科塔、第 15 天莱因哈特拿着它打考验，交接记录里 8 名同事"死于 持枪人（B）"。
    200103: {"never": True, "why": "Magic Bullet pierces the corridor and hits coworkers (XML splash iff=false)"},
    # 猩红之疤（小红帽雇佣兵 F-01-57 武器，RedHoodWeapon.cs）：HP ≤50% 时 isRaged -> splashInfo.iff=false，30% 的攻击是射程 15 的穿透。
    200032: {"ally_hit_below_hp": 0.5, "why": "Crimson Scar: at <=50% HP its piercing shots hit coworkers"},
    # 钴蓝之疤（大灰狼 F-02-58 武器，BigBadWolfWeapon.cs）：HP ≤50% 时 20% 的攻击是 iff=false 的穿透。
    200033: {"ally_hit_below_hp": 0.5, "why": "Cobalt Scar: at <=50% HP its piercing attacks hit coworkers"},
    # 红舞鞋武器（RedShoesWeapon.cs）：自律 <3 的持有者每次出手扣自己最大精神的 4%（白伤，打满一场就恐慌）。
    200003: {"min_level": {"B": 3}, "why": "Red Shoes weapon: B<3 wielder loses 4% max SP per hit"},
    # 面壁女武器（LadyLookingAtWallWeapon.cs）：勇气、谨慎都 <3 时每次出手扣自己 0.1 精神，可忽略。
    200022: {"note": "R<3 and W<3: -0.1 SP per attack (negligible)"},
    # O-01-64 魔法少女武器（MagicalGirl_2Weapon.cs）：10% 概率攻击加成，同时 120 秒内工作成功率、速度 -50%（显示成功率已含）。
    200039: {"note": "10% per hit: work success/speed -50% for 120s"},
}
NO_EQUIP = {i: r["why"] for i, r in EGO_RULES.items() if r.get("never")}

# ---- 霍德 10（一天镇压 4 种不同的异想体，plan.md 9.3；play/hod10.py）----
# Mission.cs OnCreatureSuppressed：只数 HP 打到 0 的异想体本体（考验单位、子单位不算），每个 CreatureModel 只数一次。
# 下面是能主动逼出逃、4 人击杀队打得动的异想体：order 小的先放（越好打越先）；
# 怎么逼出逃 = 派工让计数器掉到 0（knowledge 的 counter / agent_drop，hod10.provoke_pick 按掉计数器概率选人选工作）。
# 出逃后的打法（脚本核实）：
# - 宇宙碎片 O-03-60（Cosmos.cs）：TETH，HP 230，防御 R1 W1.5 B1 P2；出逃后施法，对周围员工白 2–4。最好打，先放。
# - 亡蝶葬仪 T-01-68（Butterfly.cs）：HE，HP 400，防御 R0.5 W1.5 B1 P2；对 15 内最远的员工白 10–15、每 20 秒放蝴蝶（白 3–4 连打）。
#   用白伤武器，SP 低的人别上。
# - 雪橇鲁道夫 F-02-49（Rudolph.cs）：HE，HP 450，防御 R1.5 W0.5 B1 P2；每 3 秒对附近员工白 5–7，沿路线移动。用红伤武器。
# 不用（plan.md 9.3 表）：惩戒鸟（一打就狂暴秒人）、棘刺公交（只有 B4 能打）、贪婪之王（HP 1500 免疫红）、
# 焦化少女（自爆红 300 整条走廊，自爆回收 HP>0 不计数）、陆生鮟鱇（4 内红 500，近战必死）、红舞鞋/热心的樵夫（出逃要先搭进一个人）、
# 粉红小分队（计数但 4 个子单位到点自爆，全设施降计数器）、幸灾乐祸（要镜头对着它工作才出逃，没实现）——都不在表里。
# 新抽到的出逃者核实脚本后再加进来。
HOD10 = {
    # 第 23 天白名单（schedule.HOD10_ESCAPERS），抽到就是第 4 种：
    100018: {"order": 0, "why": "StraitJacket T-01-54: TETH 270 HP; counter 1, BAD -> escape"},
    100060: {"order": 1, "why": "Baku T-02-99: TETH 250 HP; BAD drops (workers need B2)"},
    100106: {"order": 1, "why": "Ppodae D-02-107: TETH 230 HP; non-R work 50% drop on entering, BAD drops"},
    # 第 25 天放宽白名单（plan.md 9.3 表，脚本核实）：
    # - 小帮手 T-05-41（Helper.cs）：HE，HP 300，防御 R0.5 W1 B2 P2；走廊里有人就蓄力 3 秒冲到走廊尽头，1.5 内每人红 20–30（每次冲刺一下），
    #   冲完倒地（EndAttack + AfterDown 4 秒）可以围打。HP 打到 0 才回去（OnReturn），计数。
    100011: {"order": 1, "why": "Helper T-05-41: HE 300 HP; BAD 70% / NORM 50%; dash red 20-30, then lies down"},
    # - 稻草人 F-01-87（Scarecrow.cs）：HE，HP 500，防御 R0.8 W0.5 B1.2 P2（抗白：by_weapon 配红/黑武器）；追 15 内的人，近战黑 3–7；
    #   每杀一人回血 13、杀人动画期间无敌。谨慎 III+ 的人做一次必出逃（provoke_any_level 放开日常的 W≤2 上限）。
    100050: {"order": 2, "by_weapon": True, "provoke_any_level": True,
             "why": "Scarecrow F-01-87: HE 500 HP, resists white; any work by W3+ escapes it; melee black 3-7"},
    100036: {"order": 1, "why": "Cosmos: TETH 230 HP"},
    100043: {"order": 2, "why": "Butterfly: HE 400 HP; P<=2 workers drop its counter for sure"},
    100016: {"order": 3, "why": "Rudolph: HE 450 HP; BAD 70% / NORM 50%"},
    # 第 24 天加入（第 4 种）：最难打，最先放（队伍最满、时间最多；打不动就别再白放另外三只）。by_weapon：部署时 hod10.loadout 配武器，
    # 击杀队按武器对它的伤害挑（黑伤 0、红 0.5）；ranged：射程 <10 的武器打对折（近战要站进藤蔓）。
    # 第 24 天实测（第 1 次尝试，logs/play/run5-day24.log）：打不动，停用（off）。击杀队 霍斯 余香 + Kim Nari、莱因哈特 刺耳嚎叫 + 罗伯特斯
    # 悲惨圣诞，约 60 秒把 HP 800 打到 544；远程的人也站进了藤蔓（agent.move 只能指定走廊，控不了站位），黑伤同时扣 HP 和 SP：
    # 霍斯（荣耀之羽 B1.3）每 4 秒挨 25–31，约 16 秒 HP 115→32 撤退；罗伯特斯（近战）死亡；它瞬移到别的走廊，
    # 路过的 杰尼、艾西拉 被藤蔓打死。按这个速度要约 200 秒，击杀队撑不到。
    # 第 28 天加入（plan.md 9.3，RedHood.cs 核实）：小红帽雇佣兵 F-01-57 是第 4 种。
    # - 不用逼（self_escape）：OnNotice(OnEscape) 别的异想体每出逃一次（不含惩戒鸟、子单位、考验单位）计数器 −1，计数器 3，
    #   每天开工、每次回收容室（OnReturn）重置。所以先放的 3 只普通目标里，第 3 只出逃时它跟着出来（之前有别的出逃就更早）。
    # - 出逃（ESCAPE 状态 EscapeUpdate）：在自己所在走廊里随机挑一个可攻击的单位（员工、出逃的异想体都算）追着打，
    #   走廊里没人就去随机节点游荡。攻击：66% 近战（2 内正面，30% 是强力一击），34% 远程（正面 50 内整条走廊的人），10% 掷斧
    #   （之后 10 秒只能远程）。伤害（资源 XML specialDamage）近战红 9–12、远程红 15–18、掷斧红 7–13；近战/掷斧叠流血（最多 3 层），
    #   远程命中 0.5 秒后按层数再红 5/10/15 并清层。HP 1000，防御 R0.9 W0.6 B0.8 P1.2（怕苍、红其次，抗白）。
    # - 只在 HP 打到 0 时 Suppressed 算数（OnAfterSuppressed 返回 hp>0 才回家）。
    # 打法：击杀队 = 穿 WAW 护甲的 L5（team_armor / team_level），最多 5 人，按武器对它的每击伤害挑（by_weapon），
    # 和打普通目标的击杀队分开（hod10.kill_team 的 exclude），它和第 3 只普通目标同时在外时两队各打各的。
    # 第 28 天实测（第 1 次尝试，logs/play/run5-day28.log、agent.damage）：打不动，停用（off）。宇宙碎片、亡蝶葬仪按计划打死（2/4），
    # 雪橇鲁道夫 t=1058 出逃，它 t=1061 跟着出来（计数器预测正确）。击杀队里先到的 Kim Nari（荣耀之羽 R0.6）、塔西亚（黑天鹅 R0.6）
    # 同时挨打：每 1.2 秒两下、每下红 9–10.7（护甲后），即每人约 17 HP/秒（远程打正面整条走廊，人多不分摊）；
    # 95 HP 在 6 秒内打空，HP 25 时触发撤退，0.5 秒后两人同时死亡。全队 5 人估计约 70 伤害/秒，打 1000 HP 要 15 秒以上，
    # 站在它正面的人 6 秒就死；304 前死一名 L4+ 就要重开，所以这支队伍打不了。
    100032: {"order": 9, "self_escape": True, "by_weapon": True, "team_armor": 4, "team_level": 5, "team_size": 5,
             "timeout": 420,
             "off": "day 28: ~17 HP/s to every kill-team member in front (ranged R 15-18 x2 per 1.2 s through WAW armor); two L5 dead in 6 s",
             "why": "Red Hood F-01-57: WAW 1000 HP, escapes on the 3rd other escape; red 9-18 + bleed; weak to P/R"},
    # 第 6 周目第 31 天加入：格布拉 15（WAW，hod10.MISSIONS[15] 的 min_risk/max_risk 只让它给 15 计数）。次元衍射变体 O-03-88（Wraith.cs）：
    # - 逼出逃：OnWorkCoolTimeEnd 结果差 −1，OnEnterRoom 起 40 秒还在做再 −1，计数器 2（provoke_pick 按 counter BAD 挑成功率低的组合）；
    # - 出逃（UniqueEscape）：在随机漫游节点间走，同一走廊 1 以内有可攻击的单位就停下，每 1.2 秒对 1 以内的全部单位红 40（damageInfo），
    #   IsAutoSuppressable/IsSuppressableByRoom 都是 false（不会自动开打，只能下 agent.suppress），看不见（IsSensoredInPassage false）；
    # - HP 600，防御 R0 W1.5 B0.8 P1（免疫红、怕白）。HP 打到 0 才回去，Mission.cs 按本体 HP ≤0 计数（WAW，可重复同一只）。
    # 打法：击杀队 = 穿 WAW 护甲的 L5 5 人，按白伤武器挑（by_weapon：虚无衍射体、谐奏放射器、月光、悲惨圣诞、荧光菌孢……红伤 0）。
    # 第 5 周目第 32 天：当时 5 人队（多为红伤）打不动、残血撤退；现在 23 名 L5、白伤武器 ×10 以上。
    100055: {"order": 5, "by_weapon": True, "team_armor": 4, "team_level": 5, "team_size": 5, "timeout": 300,
             "why": "Dimensional Refraction O-03-88: WAW 600 HP, immune to red, weak to white; BAD drops; red 40 / 1.2 s within 1"},
    100023: {"order": -1, "by_weapon": True, "ranged": 10,
             "off": "day 24: kill team lost (HP+SP both drained by vines, ~4 dmg/s team output vs 800 HP)",
             "why": "Snow White's Apple F-04-42: WAW 800 HP, immune to black, vines hit B 20-25/4s in its hallway"},
    # ---- 第 7 周目：格布拉 703（一天镇压 3 种 ALEPH，hod10.MISSIONS[703]；plan.md 第 0 节第 7 周目）----
    # 三只轮流放（同一时间只有一只在外：shared 击杀队可以重叠，hod10.teams shared）。顺序：
    # 0 沉默乐团：乐章 4 清空当天能源 -> 只在能源达标前逼（early_only；达标后不再逼它）；队伍要四种伤害都有（mixed：每乐章只吃一种）；
    #   不动、只打半径内的人：击杀队站在它走廊里挨白 30–60/5 秒，L5 + WAW 护甲；约 110 秒后自己回去（timeout）。
    # 1 碧蓝新星：出逃期间每 5–8 秒全设施所有员工白 15–20、恐慌即死 -> 放之前全设施员工精神 ≥ facility_sp（不只是击杀队）；
    #   免疫白（W0.2）、红 0.4：按武器挑苍/黑（by_weapon）；传送到随机开放部门中心不动；进同一 passage 的 B≤2 且 W≤3 即死（suppress_min_level）。
    # 2 CENSORED：只有 L5 能靠近（看见它 L≤4 恐慌）；黑 0.4：mixed 队里黑伤的人效率低，但不另配武器（共用普通击杀队）。
    # 第 8 周目第 33 天后重做（plan.md 12.12，hod10 的 ORCH_*）：movement 按乐章 1 苍 / 2 黑 / 3 白能打出的总伤害挑人；stage：苍伤的人
    # 先进它的主房间，其余人在乐章 1 打不到的走廊等（hod10.outer_stage），各自掐着自己颜色的乐章到场、打完就离开（hod10.orchestra_role）；
    # 乐章 3 结束前全部撤走（乐章 4 清能源、终章杀正在恐慌的人）。放之前按现在的精神估计乐章 1–3 合计 ≥ 2000 × 1.2（orchestra_estimate）。
    100019: {"order": 0, "early_only": True, "mixed": True, "movement": True, "stage": True,
             "team_level": 5, "team_armor": 3, "team_size": 17, "timeout": 130,
             "why": "Silent Orchestra T-01-31: ALEPH 2000 HP; each movement takes one damage type (P, B, W, R); movement 4 drains energy"},
    # 碧蓝新星（第 33 天后重做，hod10 drain_*）：team_size 12 = 部署时把对它每秒 ≥3 的武器（CENSORED、不和×2、决死之心、月光、猩红创痕、
    # 猎头长耙×2、黑天鹅×2……按真实挥击合计约 60/秒，旧的 ~140 是把伤害条目加起来的错算法）配到穿 WAW 护甲的 L5 身上（挨一下 7–14，HE 护甲 13–27）；出逃后只有这些人去打（drain_fighter），
    # 其余人在没有出逃者的部门主房间回精神（drain_shelter）。放之前：击杀队分两半在提法列特 1、2 主房间集合（DRAIN_STAGES）、全设施精神 ≥90%、
    # 子弹 ≥12、按所有开放部门落点估计（drain_expected / drain_go）：估计死亡 <2 的落点 ≥75% 且这些落点平均 ≤1；落在估计死 ≥2 的地方就重开。
    100058: {"order": 1, "by_weapon": True, "team_level": 5, "team_armor": 3, "team_size": 12, "timeout": 200, "facility_sp": 0.9, "bullets": 12,
             "why": "Blue Star O-03-93: ALEPH 2200 HP, R0.4 W0.2 B0.8 P1.2; facility-wide white 15-20 every 5-8 s, panic = death"},
    # CENSORED 只打最近的一个人（Censored.OnAttackDamageTimeCalled: GetNearest），每 2.4 秒黑 23–26；第一个人死之前打完就没有子体：
    # 击杀队按武器挑 10 人（名义 ~70/秒，1500 HP 约 26 秒），先在它部门主房间集合再放；放它的人穿黑抗最好的护甲（tank）
    # stage "door"：在它门外的走廊等，不是主房间——第 8 周目第 36 天第 1 次在主房间等，出来后走 13–16 秒才到，放它的人 20 秒被打死、
    # 生子体，9 人各再扣 30% 精神全退下来，它吃尸体回满
    100056: {"order": 2, "mixed": True, "by_team": True, "stage": "door", "team_level": 5, "team_armor": 3, "team_size": 10, "timeout": 240,
             "provoke_panic": True,
             "why": "CENSORED O-03-89: ALEPH 1500 HP, R0.6 W0.8 B0.4 P1; melee black 23-26; L<=4 panic on sight"},
}
HOD10_ALL = HOD10
# 实际启用的目标（off 的只留数据和打法代码，不放、不打）
HOD10 = {m: v for m, v in HOD10_ALL.items() if not v.get("off")}


# 熔毁处理顺序（第 32 天第 3 次的连锁出逃；workday 零出逃）：出逃代价高的先挑人。表外的按 escape_loss 排在后面。
# 冰雪女皇不出逃（熔毁超时只扣能源），按主控的要求仍排在稻草人前面，但她的熔毁不拉正在镇压的人（不是 meltdown_min_escape）。
MELT_PRIORITY = (100039, 100032, 100055, 100023, 100047, 100102, 100050, 100003, 100017, 100043, 100016, 100036, 100061)
RED_HOOD = 100032


def escapable(meta_id) -> bool:
    return bool((codex().get(meta_id) or {}).get("escapable"))


def escape_risky(meta_id) -> bool:
    """计数器归零会带来出逃（或同等要命的效果）的异想体：能出逃（惩戒鸟除外）或 zero_harm。"""
    r = rule(meta_id)
    if r.get("escape_harmless"):
        return False
    return escapable(meta_id) or bool(r.get("zero_harm"))


def melt_rank(meta_id) -> tuple:
    """熔毁处理的先后（小的先）：MELT_PRIORITY 里的按表；其余能引发出逃的按 escape_loss（默认 1）；不会出逃的最后。"""
    if meta_id in MELT_PRIORITY:
        return (0, MELT_PRIORITY.index(meta_id))
    if escape_risky(meta_id):
        return (1, -float(rule(meta_id).get("escape_loss", 1.0)))
    return (2, 0)


def ego_banned(meta_id: int, typ: str) -> bool:
    """这只异想体的这类 E.G.O（armor/weapon）是否在 NO_EQUIP 里（按 codex 的 ego id 判断）。"""
    return any(g["id"] in NO_EQUIP and g["type"] == typ.upper() for g in (codex().get(meta_id) or {}).get("ego") or [])


def ego_ok(agent: dict, ego_id: int) -> bool:
    """这名员工能不能配这件 E.G.O（游戏的属性要求之外的规则）。"""
    r = EGO_RULES.get(ego_id, {})
    return not r.get("never") and meets(agent, r.get("min_level"))


def ally_hit_hp(ego_id) -> float:
    return EGO_RULES.get(ego_id, {}).get("ally_hit_below_hp", 0.0)


# 携带这些 E.G.O 饰品（破裂盔甲-01 的各阶段）的员工，对任何异想体做沟通(B)工作都会死亡
NO_ATTACHMENT_GIFTS = {4000371, 4000372, 4000373, 4000374}


# ---- 缺计数器规则时的兜底（第 6 周目第 21 天：红舞鞋没有 counter 规则，掉计数器概率被当成 0，照常派人，4 人死亡）----
# 设施里有计数器（codex qliphothMax > 0）的异想体，knowledge 里既没有 counter 也没有 agent_drop、又不在 NO_RESULT_DROP 白名单里，
# rule() 一律补上这个保守值（并标 counter_assumed），workvalue / 熔毁选人都按它算。
UNKNOWN_COUNTER = {"BAD": 1.0, "NORM": 0.5}

# 确认过"自己的工作结果不掉计数器"的异想体（每只都附源码依据）。计数器上限 0 的（codex qliphothMax=0：工具、没有计数器的）
# 不用列，自动豁免（CreatureModel.SetQliphothCounter 在 GetQliphothCounterMax() <= 0 时直接返回）。
NO_RESULT_DROP: dict[int, str] = {
    100005: "「一无所有」 Nothing.cs OnReleaseWork 只在正义 ≤3（min_level P4 挡住）或套皮后做的人恐慌时 −1；差 = 做的人死（bad_kills）",
    100021: "老妇人 OldLady.cs:61-66 OnReleaseWork 普通/差 +1、优不变；只有别处完成工作时 −1（OnNotice 81-87，enter_trap 处理）",
    100047: "梦中的洋流 Shark.cs:184-194 OnReleaseWork 只在员工自律 1 级（min_level B2 挡住）或精神 0/恐慌时 −1，和结果无关",
    100020: "惩戒鸟 SmallBird.cs:654-675 只在员工恐慌、别的异想体开工（20%）时 −1；没有 OnReleaseWork",
    100031: "银河之子 GalaxyBoy.cs:80-96 OnFinishWork 只加不减；持石者在别处工作时 −1（no_work）",
    100032: "小红帽雇佣兵 RedHood.cs:132-146,1016-1022 只在员工上一次工作是大灰狼、别的异想体出逃时 −1",
    100049: "幸灾乐祸 LookAtMe.cs:155-175 只在工作中收容室在镜头里时每 5 秒 −1（camera_away 处理）",
    300005: "巨树汁液 T-09-80 BigTreeSap.cs 工具，没有计数器（qliphothMax 0）；OnFinishWork 只加治疗和按次递增 15% 的爆炸 buf",
}


def counter_missing(meta_id, qliphoth_max=None) -> bool:
    """这只异想体有计数器，但 knowledge 里没有它的工作结果掉计数器规则（counter / agent_drop），也不在白名单里。
    qliphoth_max 不给时查 codex；codex 也没有就按有计数器算（保守）。"""
    if meta_id is None:
        return False
    r = RULES.get(meta_id, {})
    if "counter" in r or r.get("agent_drop") or meta_id in NO_RESULT_DROP:
        return False
    qm = qliphoth_max if qliphoth_max is not None else (codex().get(meta_id) or {}).get("qliphothMax")
    return qm is None or int(qm) > 0


def at_work(a: dict, *more: str) -> bool:
    """员工手上有工作（在路上或在收容室里）：AgentAIState 里只有 MANAGE。不能找 "WORK"：AgentAIState.SUPPRESS_WORKER（镇压员工）也含它，
    第 11 周目第 48 天 9 个人围着一个叫不醒的同事，全被当成在工作，黎明前的细流名额占满，1700 游戏秒没派出一个工作。
    more：另外也算忙的状态（OBSERVE、CANNOT）。"""
    st = str(a.get("state")).upper()
    return st in ("WORK", "WORKING") or any(k in st for k in ("MANAGE",) + more)


def rule(meta_id: int) -> dict:
    r = RULES.get(meta_id, {})
    if counter_missing(meta_id):
        return {**r, "counter": dict(UNKNOWN_COUNTER), "counter_assumed": True}
    return r


def missing_counter_rules(creatures: list[dict]) -> list[dict]:
    """设施里缺计数器规则的异想体（play prep 摘要逐日报出）。"""
    return [x for x in creatures or [] if not x.get("isKit") and counter_missing(x.get("metaId"), x.get("qliphothMax"))]


def agent_allowed(agent: dict, meta_id: int, ignore_max: bool = False, provoke: bool = False) -> bool:
    """ignore_max：不看 max_level（霍德 10 逼出逃时，max_level 防的正是出逃，如稻草人的 W≤2）。
    provoke：逼出逃时用 provoke_min_level 代替 min_level（有的话）。"""
    r = rule(meta_id)
    if provoke and "provoke_min_level" in r:
        r = {**r, "min_level": r["provoke_min_level"]}
    if agent.get("armor") in (r.get("forbid_armor") or ()):
        return False
    if set(r.get("forbid_gift") or ()) & set(agent.get("giftIds") or ()):
        return False
    if (agent.get("level") or 1) < r.get("min_agent_level", 0):    # 员工等级（CENSORED：L≤4 进门恐慌）
        return False
    if r.get("full_hp") and agent.get("hp") is not None and agent.get("maxHp") and agent["hp"] < agent["maxHp"]:
        return False   # 微笑的尸山：受伤的人进门计数器立刻 −1（DangoCreature.CheckEnterState: hp < maxHp）
    for k, v in r.get("min_level", {}).items():
        if agent.get(k, 0) < v:
            return False
    for k, v in (r.get("min_stat") or {}).items():   # 属性数值下限（碧蓝新星的工作时长）；没有数值时按等级下限保守
        st = (agent.get("stats") or {}).get(k)
        if st is None:
            if agent.get(k, 0) < level_for_stat(v):
                return False
        elif st < v:
            return False
    for k, v in ({} if ignore_max else r.get("max_level", {})).items():
        if agent.get(k, 0) > v:
            return False
    return True


STAT_BAND_LOW = (0, 30, 45, 65, 85)   # 属性等级 I–V 的数值下限（AgentModel.CalculateStatLevel）


def level_for_stat(v: int) -> int:
    """保证数值 ≥ v 的最低等级（等级下限 ≥ v）；没有就 5。"""
    return next((i + 1 for i, lo in enumerate(STAT_BAND_LOW) if lo >= v), 5)


def stat_level(v: int) -> int:
    """属性数值 -> 等级（AgentModel.CalculateStatLevel）。"""
    return sum(1 for lo in STAT_BAND_LOW[1:] if v >= lo) + 1


# 霍德核心（HodBossBase：_firstReduce 15 / _secondReduce 25 / _thirdReduce 35，OnOverloadActivated 两次换档；
# 实测第 6 周目第 25 天 L3 时 −25）：熔毁 L0–1 −15、L2–3 −25、L4 起 −35，减的是基础属性（HodBossBuf，最低到 10）。
# 第 6 周目第 25 天第 1 次：美惠派血浴缸时 B2（数值 ~30），做到一半升 L2 减到 B1，做完被拉进浴缸；
# 邵派歌唱机时 B3，升档后 B2，做完被塞进去。所以 L1、L3（下一次熔毁会换档）时按下一档的属性判规则。
def hod_reduce(level: int) -> int:
    return 15 if level < 2 else 25 if level < 4 else 35


def hod_project(agents: list, level: int) -> list:
    """霍德核心日：下一次熔毁会换档（L1、L3）时，把员工的属性数值和等级换成换档后的（规则检查按做完时的属性）；
    别的熔毁等级原样返回。agents 要带 stats（manage.state full）；没 stats 的人按等级下限估。"""
    d = hod_reduce(level + 1) - hod_reduce(level)
    return lower_stats(agents, d) if d > 0 else agents


def lower_stats(agents: list, d: int) -> list:
    """四项数值都减 d 之后的员工（等级跟着降）。"""
    out = []
    for a in agents:
        st = a.get("stats")
        if st is None:
            st = {k: STAT_BAND_LOW[max(0, min(5, a.get(k, 1)) - 1)] for k in "RWBP"}
        nst = {k: max(10, v - d) for k, v in st.items()}
        out.append({**a, "stats": nst, **{k: min(a.get(k, 1), stat_level(v)) for k, v in nst.items() if k in "RWBP"}})
    return out


def allowed_works(agent: dict, meta_id: int) -> set[str]:
    works = {"R", "W", "B", "P"} - set(rule(meta_id).get("avoid", []))
    if NO_ATTACHMENT_GIFTS & set(agent.get("giftIds") or []):
        works.discard("B")
    return works


def counter_today(r: dict, seen: set | frozenset = frozenset()) -> dict:
    """counter_once 的规则去掉当天已经出现过的结果（那个结果不会再掉计数器）；其他规则原样返回。"""
    if not r.get("counter_once") or not seen or not r.get("counter"):
        return r
    return {**r, "counter": {k: v for k, v in r["counter"].items() if k not in seen}}


def good_kills(agent: dict, meta_id: int) -> bool:
    """该员工对这只异想体做出“优”时会死（棘刺公交：自律 <4）。"""
    gk = rule(meta_id).get("good_kills") or {}
    return any(agent.get(k, 0) < v for k, v in gk.items())


def meets(agent: dict, levels: dict) -> bool:
    return all(agent.get(k, 0) >= v for k, v in (levels or {}).items())


def can_suppress(agent: dict, meta_id: int) -> bool:
    if (agent.get("level") or 1) < rule(meta_id).get("suppress_min_agent_level", 0):
        return False
    for k, v in rule(meta_id).get("suppress_min_level", {}).items():
        if agent.get(k, 0) < v:
            return False
    return True




_CODEX: dict | None = None


def codex() -> dict[int, dict]:
    """docs/wiki/codex.json（codex.dump 导出的游戏静态数据）按 metaId 索引：E.G.O 价格/上限/要求、各等级成功率、PE 区间。"""
    global _CODEX
    if _CODEX is None:
        import json
        import os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "wiki", "codex.json")
        try:
            with open(p, encoding="utf-8") as f:
                _CODEX = {x["id"]: x for x in json.load(f)}
        except OSError:
            _CODEX = {}
    return _CODEX


EGO_MAX_FIXED = (200038, 300038, 200015, 200061)     # 薄暝等：格布拉奖励不加


def ego_max(g: dict) -> int:
    """这件 E.G.O 最多能有几件（EquipmentTypeInfo.MaxNum:101-109）：格布拉核心（705，第 8 周目完成，全局保留）后每种 +1，最多 5。"""
    from . import schedule
    n = int(g.get("maxNum") or 1)
    return min(5, n + 1) if schedule.ACTIVE_RUN >= 9 and g.get("type") != "SPECIAL" and g.get("id") not in EGO_MAX_FIXED else n


def export() -> dict:
    """插件需要的规则子集（由 schedule.ensure_exported 写进 lc-plan.json）。"""
    extract, suppress = dict(extract_risk.export()), {}
    for mid, r in RULES.items():
        if "extract" in r:
            extract[str(mid)] = {"level": r["extract"], "why": r.get("why", "")}
        if "suppress_min_level" in r or r.get("no_suppress") or r.get("suppress_min_agent_level"):
            # HOD10 目标（白雪公主的苹果）：霍德 10 当天要由击杀队打，插件的规则是全天候静态的，所以不让插件拦 never；
            # 其他日子的"不镇压"由客户端执行（workday.fighters_for 只在 only=击杀队 时放开 no_suppress）。
            # 员工等级下限（CENSORED：L5）击杀队也要遵守，照常导出，插件 agent.suppress 拒绝低于它的人。
            e = {"minLevel": r.get("suppress_min_level", {}), "never": bool(r.get("no_suppress")) and mid not in HOD10}
            if r.get("suppress_min_agent_level"):
                e["minAgentLevel"] = int(r["suppress_min_agent_level"])
            suppress[str(mid)] = e
    return {"extract": extract, "suppress": suppress, "suppressMinAgentLevelVsWaw": 3, "ego": ego_export()}


def ego_export() -> dict:
    """EGO_RULES 里插件要执行的部分：never（equip.set、ego.extract 硬拒绝）和 min_level（equip.set 按员工属性等级硬拒绝）。
    ally_hit_below_hp、note 只给客户端用，不导出。"""
    out = {}
    for i, r in sorted(EGO_RULES.items()):
        if r.get("never") or r.get("min_level"):
            out[str(i)] = {"never": bool(r.get("never")), "minLevel": dict(r.get("min_level") or {}), "why": r.get("why", "")}
    return out


def enter_trap_blocked(cr: dict, agents: list[dict], extra: int = 0) -> bool:
    """enter_trap 的异想体（老妇人）：计数器 ≤ 正在工作的人数 + extra（同一批派出的其他工作）+ 1 时不派人进门（日常和熔毁都用）。
    正在工作的人完成时各让它 −1（OldLady.OnNotice），派出去的人走到门口前可能已经归零。"""
    trap = rule(cr.get("metaId")).get("enter_trap")
    if not trap or not cr.get("qliphothMax"):
        return False
    if trap == "zero":   # 歌唱机：别处的工作不压它的计数器，只在已经归零时进门中招
        return int(cr.get("qliphoth") or 0) <= 0
    busy = sum(1 for a in agents if not a.get("dead") and at_work(a))
    return int(cr.get("qliphoth") or 0) <= busy + extra + 1
