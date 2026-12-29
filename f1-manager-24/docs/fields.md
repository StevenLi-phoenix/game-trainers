# 数值定位表

依据：**先例** = 现有存档里出现过的值；**社区** = [DatabaseEditor](https://github.com/IUrreta/DatabaseEditor) 改同一字段；**推断** = 按字段含义，待进游戏确认。
所有写法都通过了结构校验；**没有一项由本项目进游戏确认过**。

“我的车队”= `Player.TeamID`。当前赛季 = `Player_State.CurrentSeason`。

| 项目 | 表.列 | 定位 | 单位与范围 | 依据 |
|---|---|---|---|---|
| 资金 | `Finance_TeamBalance.Balance` | TeamID | 美元，工具限 ±20 亿 | 社区 |
| 成本上限已用 | `Finance_Transactions.Value` 求和 | TeamID，`AffectsCostCap=1`，本赛季 | 支出为负 | 社区读法一致；清零方式（标志改 0）为推断 |
| 成本上限额度 | `Regulations_Enum_Changes.CurrentValue` | ChangeID=2 | 美元，规则内 1.25 亿–1.75 亿，对全部车队生效 | 推断 |
| 董事会信心 | `Board_Confidence.Confidence` | Season | 0–100 | 社区、先例 |
| 能力 | `Staff_PerformanceStats.Val`（上限在 `Max`） | StaffID, StatID | 1–100 | 社区 |
| 士气 | `Staff_State.Mentality`、`MentalityOpinion` | StaffID | 0–100；看法 0 最好、4 最差 | 社区、先例 |
| 士气成因 | `Staff_Mentality_AreaOpinions`、`_Statuses`、`_Events` | StaffID | 看法 0–4，对应值 +10 / +3 / 0 / −4 / −10 | 社区 |
| 未用经验 | `Staff_State.UnspentXP` | StaffID | 存档里最高 4222 | 推断 |
| 成长性、攻击性、市场价值 | `Staff_DriverData` | StaffID | 0–100 | 社区 |
| 退休年龄 | `Staff_GameData.RetirementAge` | StaffID | 岁 | 社区 |
| 合同 | `Staff_Contracts.Salary/EndSeason/RaceBonus/RaceBonusTargetPos` | StaffID, TeamID, `ContractType=0` | 年薪美元；到期赛季见过 2030 | 推断 |
| 工程师默契 | `Staff_RaceEngineerDriverAssignments.RelationshipLevel` | `IsCurrentAssignment=1` | 0–100 | 先例 |
| 维修组 | `Staff_PitCrew_PerformanceStats.Val` | TeamID, StatID | 0–100；38 是疲劳，见过 135 | 社区 |
| 部件状况 | `Parts_Items.Condition` | ItemID | 0–1，含发动机、ERS、变速箱 | 社区（动力单元）、先例 |
| 部件故障 | `Parts_Items_Faults` | ItemID | 满寿命时删除对应行 | 推断 |
| 部件性能 | `Parts_Designs_StatValues.Value/UnitValue` | DesignID, PartStat | 0–1000，换算见 save-format.md | 社区、先例 |
| 研发专长 | `Parts_TeamExpertise.Expertise` | TeamID, PartType, PartStat | 0–1000 | 社区、先例 |
| 下赛季专长 | `Parts_TeamExpertise.NextSeasonExpertise` | 同上 | 存档里见过 58.7 | 字段来自社区；+100 的幅度为推断 |
| 风洞、CFD 时数 | `Parts_Resources.WindTunnelBlocksRemaining/CfdBlocksRemaining` | 上赛季名次 | 9999 / 99999 | 先例 |
| 设计进度 | `Parts_Designs.DesignWork` / `DesignWorkMax` | `DayCompleted=-1` | 设为上限减 1 | 推断 |
| 制造进度 | `Parts_Items.BuildWork` / `Parts_Designs.BuildWorkMax` | ItemID | 设为上限减 1 | 推断 |
| 设施等级 | `Buildings_HQ.BuildingID` → `Buildings.UpgradeLevel` | TeamID, BuildingType | 0–5 | 社区 |
| 设施状况 | `Buildings_HQ.DegradationValue` | 同上 | 0–1，1 最好 | 社区 |
| 在建设施 | `Buildings_HQ.BuildingState/WorkDone` | 同上 | 2 = 运营；直接改等级会结束施工 | 推断 |
| 车队、车手积分 | `Races_TeamStandings`、`Races_DriverStandings` | SeasonID, `RaceFormula=1` | 改完重排 `Position` | 推断 |
| 冠名赞助满意度 | `Sponsorship_ActivePackages.Engagement` | TeamID, `SponsorType=0` | 见过 2353–21873 | 推断 |
| 赛车调校 | `Save_CarConfig.PerfectSetup*` | LoadoutID 0/1，TeamID（自建车队记为 11） | 0–1，对应滑块刻度；存档里是最近一站的 | 先例，仅用于核对公式 |

一键调校直接读写游戏内存，结构与换算公式见 `f1m24_trainer/memory.py` 开头。公式对存档数据误差 1e-7。

## 持续生效开关

触发器名都以 `f1mt_` 开头，只作用于当前执教的车队。社区编辑器用同样机制在游戏里生效。每个开关都在副本上模拟过游戏的 UPDATE / INSERT；游戏实际用哪种语句写这些表，要进游戏才能确认。

| 开关 | 挂在 | 依据 |
|---|---|---|
| 部件不磨损 | `Parts_Items` | 推断 |
| 士气锁定 100 | `Staff_State`、`Staff_Mentality_AreaOpinions` | 社区有同表做法 |
| 资金保底 2 亿 | `Finance_TeamBalance` | 推断 |
| 支出不计成本上限 | `Finance_Transactions` | 推断 |
| 风洞与 CFD 时数不减 | `Parts_Resources` | 推断 |
| 设施不老化 | `Buildings_HQ` | 社区有同表做法 |
| 维修组不疲劳 | `Staff_PitCrew_PerformanceStats` | 推断 |
