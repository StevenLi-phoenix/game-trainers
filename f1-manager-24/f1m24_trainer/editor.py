"""在内存里的数据库上做修改。每一步都记录逆操作，可逐步撤销；写盘由 store 负责。"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field

from . import labels as L
from .savefile import SaveError, SaveFile, open_db, sha256

log = logging.getLogger("trainer")
SEASON_POS = """coalesce((select Position from Races_TeamStandings where RaceFormula=1
 and TeamID=(select TeamID from Player) and SeasonID=(select CurrentSeason-1 from Player_State)),11)"""
MINE = "(select TeamID from Player)"
WT_MAX, CFD_MAX = 9999, 99999

# UnitValue = 基准 + 每 1000 点的跨度 × Value/1000。由四个存档的全部设计拟合，误差只有取整。
_STD = {**{s: (0, 100) for s in (0, 1, 2, 3, 4, 5, 13)}, 7: (3, 2), 8: (5, 2), 9: (7, 1)}
_ENGINE = {6: (50, 50), 10: (80, 20), 11: (85, -20), 12: (70, 15), 14: (60, 20)}
_WEIGHT = {3: (3800, 2700), 4: (1250, 2750), 5: (1650, 2950), 6: (2750, 2750), 7: (2100, 2900), 8: (1700, 2400)}


def unit_value(part: int, stat: int, value: float) -> float:
    if part == 0:
        base, span = _ENGINE[stat]
    elif stat == 15:
        base, span = _WEIGHT.get(part, (50, 20))
    else:
        base, span = _STD[stat]
    return base + span * value / 1000


def opinion_of(m: float) -> int:
    return 0 if m >= 80 else 1 if m >= 65 else 2 if m >= 40 else 3 if m >= 15 else 4


OPINION_VALUE = {0: 10, 1: 3, 2: 0, 3: -4, 4: -10}

# ---- 可直接编辑的字段：表、列、定位条件、类型、下限、上限 ----
FIELDS = {
    "balance": ("Finance_TeamBalance", "Balance", "TeamID=?", int, -2_000_000_000, 2_000_000_000),
    "cap_limit": ("Regulations_Enum_Changes", "CurrentValue", "ChangeID=2 and 0=?", int, 1_000_000, 2_000_000_000),
    "confidence": ("Board_Confidence", "Confidence", "Season=?", int, 0, 100),
    "wt": ("Parts_Resources", "WindTunnelBlocksRemaining", "StandingPosition=?", int, 0, WT_MAX),
    "cfd": ("Parts_Resources", "CfdBlocksRemaining", "StandingPosition=?", int, 0, CFD_MAX),
    "stat": ("Staff_PerformanceStats", "Val", "StaffID=? and StatID=?", int, 1, 100),
    "xp": ("Staff_State", "UnspentXP", "StaffID=?", int, 0, 100_000),
    "improvability": ("Staff_DriverData", "Improvability", "StaffID=?", int, 0, 100),
    "aggression": ("Staff_DriverData", "Aggression", "StaffID=?", int, 0, 100),
    "marketability": ("Staff_DriverData", "Marketability", "StaffID=?", int, 0, 100),
    "retire_age": ("Staff_GameData", "RetirementAge", "StaffID=?", int, 18, 99),
    "salary": ("Staff_Contracts", "Salary", "ContractType=0 and StaffID=? and TeamID=?", int, 0, 100_000_000),
    "end_season": ("Staff_Contracts", "EndSeason", "ContractType=0 and StaffID=? and TeamID=?", int, 2024, 2060),
    "race_bonus": ("Staff_Contracts", "RaceBonus", "ContractType=0 and StaffID=? and TeamID=?", int, 0, 10_000_000),
    "bonus_pos": ("Staff_Contracts", "RaceBonusTargetPos", "ContractType=0 and StaffID=? and TeamID=?", int, 1, 20),
    "pit": ("Staff_PitCrew_PerformanceStats", "Val", "TeamID=? and StatID=?", float, 0, 300),
    "condition": ("Parts_Items", "Condition", "ItemID=?", float, 0, 1),
    "expertise": ("Parts_TeamExpertise", "Expertise", "TeamID=? and PartType=? and PartStat=?", float, 0, 1000),
    "degradation": ("Buildings_HQ", "DegradationValue", "TeamID=? and BuildingType=?", float, 0, 1),
    "engagement": ("Sponsorship_ActivePackages", "Engagement", "SponsorType=0 and TeamID=?", int, 0, 30_000),
}
FIELD_NAMES = {
    "balance": "资金", "cap_limit": "成本上限", "confidence": "董事会信心", "wt": "风洞时数", "cfd": "CFD 时数",
    "stat": "能力", "xp": "未用经验", "improvability": "成长性", "aggression": "攻击性", "marketability": "市场价值",
    "retire_age": "退休年龄", "salary": "年薪", "end_season": "合同到期", "race_bonus": "比赛奖金",
    "bonus_pos": "奖金名次", "pit": "维修组", "condition": "部件状况", "expertise": "研发专长",
    "degradation": "设施状况", "engagement": "赞助商满意度", "mentality": "士气", "part_stat": "部件性能",
    "building": "设施等级", "team_points": "车队积分", "driver_points": "车手积分",
}

# ---- 一键项 ---- ev: game=存档里有游戏接受过的先例；community=社区工具长期在改；guess=按字段含义推断
QUICK = [
    dict(id="money", group="财务", title="加 1 亿资金", ev="community", desc="余额 +100,000,000，可重复点"),
    dict(id="cap", group="财务", title="成本上限已用清零", ev="guess", desc="本赛季的支出不再计入成本上限，流水金额保留"),
    dict(id="board", group="财务", title="董事会信心拉满", ev="community", mine=True, desc="当前赛季信心 100"),
    dict(id="morale", group="人员", title="全员满士气", ev="community", desc="车手和员工士气 100，各项看法全部转为正面"),
    dict(id="ability", group="人员", title="全员能力上限", ev="community", desc="车手和员工全部能力 100"),
    dict(id="contract", group="人员", title="合同全部续 5 年", ev="guess", desc="到期赛季改为当前赛季 +5，薪资不变"),
    dict(id="pit", group="人员", title="维修组满级、零疲劳", ev="community", desc="七项技能 100，疲劳 0"),
    dict(id="rapport", group="人员", title="工程师默契拉满", ev="game", desc="现任车手与比赛工程师默契 100"),
    dict(id="parts", group="赛车", title="部件满寿命", ev="community", desc="全部部件状况 100%，清除故障；含发动机、ERS、变速箱"),
    dict(id="car", group="赛车", title="车身性能拉满", ev="community", desc="当前装车的六类部件性能 1000、重量最轻，本赛季研发专长同步到 1000"),
    dict(id="engine", group="赛车", title="动力单元性能拉满", ev="community", desc="发动机、ERS、变速箱各项 1000"),
    dict(id="god", group="赛车", title="超神车（突破上限）", ev="guess", desc="你车队装车的车身部件实际性能推到上限的两倍，引擎马力 120%。只改你自己的车；换上新研发的部件后要再点一次"),
    dict(id="windtunnel", group="研发", title="风洞与 CFD 时数拉满", ev="game", mine=True, desc="9999 / 99999，每个测试周期开始时游戏会重置"),
    dict(id="rush", group="研发", title="进行中的项目明天完成", ev="guess", desc="设计、制造、设施建造都只差最后一点进度"),
    dict(id="next", group="研发", title="下赛季研发 +100", ev="guess", desc="每类部件的下赛季专长 +100"),
    dict(id="hq", group="设施", title="设施满级满状态", ev="community", desc="全部设施 5 级、状况 100%，在建的直接完工"),
]

# ---- 持续生效：写进存档的 SQLite 触发器，由游戏自己的数据库引擎执行 ----
_ITEM_MINE = f"(select TeamID from Parts_Designs where DesignID=NEW.DesignID)={MINE}"
_STAFF_MINE = f"exists(select 1 from Staff_Contracts where StaffID=NEW.StaffID and ContractType=0 and TeamID={MINE})"
TOGGLES = {
    "wear": dict(title="部件不磨损", desc="状况一下降就恢复 100%", ev="guess", sql=[
        f"AFTER UPDATE OF Condition ON Parts_Items WHEN NEW.Condition<1 AND {_ITEM_MINE} "
        "BEGIN UPDATE Parts_Items SET Condition=1 WHERE ItemID=NEW.ItemID; END"]),
    "morale": dict(title="士气锁定 100", desc="你车队的人，士气下降立即恢复", ev="community", sql=[
        f"AFTER UPDATE ON Staff_State WHEN NEW.Mentality<100 AND {_STAFF_MINE} "
        "BEGIN UPDATE Staff_State SET Mentality=100, MentalityOpinion=0 WHERE StaffID=NEW.StaffID; END",
        f"AFTER UPDATE OF Opinion ON Staff_Mentality_AreaOpinions WHEN NEW.Opinion<>0 AND {_STAFF_MINE} "
        "BEGIN UPDATE Staff_Mentality_AreaOpinions SET Opinion=0 WHERE StaffID=NEW.StaffID AND Category=NEW.Category; END"]),
    "money": dict(title="资金保底 2 亿", desc="余额低于 2 亿时补到 2 亿", ev="guess", sql=[
        f"AFTER UPDATE OF Balance ON Finance_TeamBalance WHEN NEW.TeamID={MINE} AND NEW.Balance<200000000 "
        "BEGIN UPDATE Finance_TeamBalance SET Balance=200000000 WHERE TeamID=NEW.TeamID; END"]),
    "cap": dict(title="支出不计成本上限", desc="你车队的新支出都不占成本上限", ev="guess", sql=[
        f"AFTER INSERT ON Finance_Transactions WHEN NEW.TeamID={MINE} AND NEW.AffectsCostCap=1 "
        "BEGIN UPDATE Finance_Transactions SET AffectsCostCap=0 WHERE rowid=NEW.rowid; END"]),
    "windtunnel": dict(title="风洞与 CFD 时数不减", desc="用掉或周期重置后都回到 9999 / 99999", ev="guess", sql=[
        f"AFTER {ev} ON Parts_Resources WHEN NEW.StandingPosition={SEASON_POS} "
        f"AND (NEW.WindTunnelBlocksRemaining<{WT_MAX} OR NEW.CfdBlocksRemaining<{CFD_MAX}) "
        f"BEGIN UPDATE Parts_Resources SET WindTunnelBlocksRemaining={WT_MAX}, CfdBlocksRemaining={CFD_MAX} "
        "WHERE StandingPosition=NEW.StandingPosition; END" for ev in ("UPDATE", "INSERT")]),
    "hq": dict(title="设施不老化", desc="你的设施状况保持 100%", ev="community", sql=[
        f"AFTER UPDATE OF DegradationValue ON Buildings_HQ WHEN NEW.DegradationValue<1 AND NEW.TeamID={MINE} "
        "BEGIN UPDATE Buildings_HQ SET DegradationValue=1 WHERE BuildingType=NEW.BuildingType AND TeamID=NEW.TeamID; END"]),
    "fatigue": dict(title="维修组不疲劳", desc="疲劳保持 0", ev="guess", sql=[
        f"AFTER UPDATE OF Val ON Staff_PitCrew_PerformanceStats WHEN NEW.StatID=38 AND NEW.Val>0 AND NEW.TeamID={MINE} "
        "BEGIN UPDATE Staff_PitCrew_PerformanceStats SET Val=0 WHERE TeamID=NEW.TeamID AND StatID=38; END"]),
}


def trigger_names(tid: str) -> list[str]:
    return [f"f1mt_{tid}_{i}" for i in range(len(TOGGLES[tid]["sql"]))]


@dataclass
class Op:
    label: str
    undo: list[tuple[str, tuple]] = field(default_factory=list)
    tables: set[str] = field(default_factory=set)
    cells: int = 0


class Editor:
    def __init__(self, name: str, data: bytes):
        self.name = name
        self.save = SaveFile.parse(data)
        self.sha = sha256(data)
        self.db = open_db(self.save.dbs[0])
        self.ops: list[Op] = []
        self._op: Op | None = None

    def close(self):
        self.db.close()

    # ---------- 基础 ----------
    def rows(self, sql: str, *p) -> list[tuple]:
        return self.db.execute(sql, p).fetchall()

    def one(self, sql: str, *p):
        r = self.db.execute(sql, p).fetchone()
        return r[0] if r else None

    @property
    def player(self) -> int:
        return self.one("select TeamID from Player")

    @property
    def season(self) -> int:
        return self.one("select CurrentSeason from Player_State")

    @property
    def standing(self) -> int:
        """风洞/CFD 时数按上赛季车队名次分配。"""
        return self.one(f"select {SEASON_POS}")

    def _update(self, table: str, values: dict, where: str, *p):
        cols = list(values)
        old = self.rows(f"select rowid,{','.join(cols)} from {table} where {where}", *p)
        assign = ",".join(f"{c}=?" for c in cols)
        new = tuple(values[c] for c in cols)
        for rid, *vals in old:
            n = sum(a != b for a, b in zip(vals, new))
            if not n:
                continue
            self.db.execute(f"update {table} set {assign} where rowid=?", (*new, rid))
            self._op.undo.append((f"update {table} set {assign} where rowid=?", (*vals, rid)))
            self._op.tables.add(table)
            self._op.cells += n

    def _delete(self, table: str, where: str, *p):
        cols = [r[1] for r in self.rows(f"pragma table_info({table})")]
        for rid, *vals in self.rows(f"select rowid,* from {table} where {where}", *p):
            self.db.execute(f"delete from {table} where rowid=?", (rid,))
            self._op.undo.append((f"insert into {table}(rowid,{','.join(cols)}) values({','.join('?' * (len(cols) + 1))})",
                                  (rid, *vals)))
            self._op.tables.add(table)
            self._op.cells += 1

    def _run(self, label: str, fn) -> int:
        """执行一步修改；出错整步回滚；没有实际变化就不留记录。返回改动格数。"""
        op = self._op = Op(label)
        # 已开启的触发器只该在游戏里生效，这里先摘下，避免它干扰手动编辑
        trig = self.rows("select name,sql from sqlite_master where type='trigger'")
        self.db.execute("begin")
        try:
            for n, _ in trig:
                self.db.execute(f'drop trigger "{n}"')
            fn()
            have = {r[0] for r in self.rows("select name from sqlite_master where type='trigger'")}
            for n, s in trig:
                if n not in have:
                    self.db.execute(s)
            self.db.execute("commit")
        except BaseException:
            self.db.execute("rollback")
            raise
        finally:
            self._op = None
        if op.cells:
            self.ops.append(op)
            log.info("%s：%s，%d 处", self.name, label, op.cells)
        return op.cells

    def undo(self) -> str | None:
        if not self.ops:
            return None
        op = self.ops.pop()
        trig = [] if op.label.startswith("持续生效") else self.rows("select name,sql from sqlite_master where type='trigger'")
        self.db.execute("begin")
        for n, _ in trig:
            self.db.execute(f'drop trigger "{n}"')
        for sql, p in reversed(op.undo):
            self.db.execute(sql, p)
        for _, s in trig:
            self.db.execute(s)
        self.db.execute("commit")
        return op.label

    def touched(self) -> set[str]:
        return set().union(*(o.tables for o in self.ops)) if self.ops else set()

    def pack(self) -> bytes:
        return self.save.pack(bytes(self.db.serialize())) if self.ops else self.save.data

    # ---------- 单项编辑 ----------
    def set(self, fld: str, key: list[int], value) -> int:
        label = FIELD_NAMES.get(fld)
        try:
            value = float(value)
            key = [int(k) for k in key]
        except (TypeError, ValueError):
            raise SaveError("请输入数字") from None
        if value != value or abs(value) == float("inf"):
            raise SaveError("请输入数字")
        if fld in FIELDS:
            table, col, where, typ, lo, hi = FIELDS[fld]
            if not lo <= value <= hi:
                raise SaveError(f"{label}的范围是 {lo:,} 到 {hi:,}")
            v = int(round(value)) if typ is int else value
            if not self.one(f"select count(*) from {table} where {where}", *key):
                raise SaveError(f"存档里没有这一项：{label}")
            return self._run(f"{label} → {v:,}", lambda: self._update(table, {col: v}, where, *key))
        fn = {"mentality": self._mentality, "part_stat": self._part_stat, "building": self._building,
              "team_points": self._team_points, "driver_points": self._driver_points}.get(fld)
        if not fn:
            raise SaveError("未知字段")
        return self._run(f"{label} → {value:g}", lambda: fn(key, value))

    @staticmethod
    def _range(v, lo, hi, what):
        if not lo <= v <= hi:
            raise SaveError(f"{what}的范围是 {lo} 到 {hi}")

    def _mentality(self, key, v):
        self._range(v, 0, 100, "士气")
        o = opinion_of(v)
        w = ("StaffID=?", key[0])
        self._update("Staff_State", {"Mentality": int(v), "MentalityOpinion": o}, *w)
        self._update("Staff_Mentality_AreaOpinions", {"Opinion": o}, *w)
        for t in ("Staff_Mentality_Statuses", "Staff_Mentality_Events"):
            self._update(t, {"Opinion": o, "Value": OPINION_VALUE[o]}, *w)

    def _part_stat(self, key, v):
        self._range(v, 0, 1000, "部件性能")
        design, stat = key
        part = self.one("select PartType from Parts_Designs where DesignID=?", design)
        if part is None:
            raise SaveError("设计不存在")
        self._update("Parts_Designs_StatValues", {"Value": v, "UnitValue": unit_value(part, stat, v)},
                     "DesignID=? and PartStat=?", design, stat)

    def _building(self, key, lv):
        team, typ = key
        bid = self.one("select BuildingID from Buildings where Type=? and UpgradeLevel=?", typ, int(lv))
        if bid is None:
            raise SaveError("没有这个等级")
        self._update("Buildings_HQ", {"BuildingID": bid, "BuildingState": 2, "WorkDone": None},
                     "TeamID=? and BuildingType=?", team, typ)

    def _rerank(self, table, idcol, key, v):
        self._range(v, 0, 2000, "积分")
        w = f"SeasonID=? and RaceFormula=1 and {idcol}=?"
        self._update(table, {"Points": int(v)}, w, self.season, key[0])
        order = self.rows(f"select {idcol} from {table} where SeasonID=? and RaceFormula=1 "
                          "order by Points desc, Position", self.season)
        for i, (x,) in enumerate(order, 1):
            self._update(table, {"Position": i}, w, self.season, x)

    def _team_points(self, key, v):
        self._rerank("Races_TeamStandings", "TeamID", key, v)

    def _driver_points(self, key, v):
        self._rerank("Races_DriverStandings", "DriverID", key, v)

    # ---------- 一键项 ----------
    def quick(self, qid: str, team: int) -> int:
        q = next((q for q in QUICK if q["id"] == qid), None)
        if not q:
            raise SaveError("未知的一键项")
        if q.get("mine"):
            team = self.player
        if not self.one("select count(*) from Finance_TeamBalance where TeamID=?", team):
            raise SaveError("一键项只用于 F1 车队")
        return self._run(f"{q['title']}（{self.team_name(team)}）", lambda: getattr(self, "_q_" + qid)(team))

    def _staff(self, team):
        return [r[0] for r in self.rows("select StaffID from Staff_Contracts where ContractType=0 and TeamID=?", team)]

    def _q_money(self, t):
        bal = self.one("select Balance from Finance_TeamBalance where TeamID=?", t)
        self._update("Finance_TeamBalance", {"Balance": min(bal + 100_000_000, 2_000_000_000)}, "TeamID=?", t)

    def _q_cap(self, t):
        self._update("Finance_Transactions", {"AffectsCostCap": 0},
                     "TeamID=? and AffectsCostCap=1 and Day>=(select min(Day) from Seasons_Deadlines where SeasonID=?)",
                     t, self.season)

    def _q_board(self, t):
        self._update("Board_Confidence", {"Confidence": 100}, "Season=?", self.season)

    def _q_morale(self, t):
        for s in self._staff(t):
            self._mentality([s], 100)

    def _q_ability(self, t):
        for s in self._staff(t):
            self._update("Staff_PerformanceStats", {"Val": 100}, "StaffID=?", s)

    def _q_contract(self, t):
        self._update("Staff_Contracts", {"EndSeason": self.season + 5},
                     "ContractType=0 and TeamID=? and EndSeason<?", t, self.season + 5)

    def _q_pit(self, t):
        self._update("Staff_PitCrew_PerformanceStats", {"Val": 100}, "TeamID=? and StatID<>38", t)
        self._update("Staff_PitCrew_PerformanceStats", {"Val": 0}, "TeamID=? and StatID=38", t)

    def _q_rapport(self, t):
        self._update("Staff_RaceEngineerDriverAssignments", {"RelationshipLevel": 100},
                     "IsCurrentAssignment=1 and DriverID in (select StaffID from Staff_Contracts "
                     "where ContractType=0 and TeamID=?)", t)

    def _q_parts(self, t):
        mine = "ItemID in (select ItemID from Parts_Items join Parts_Designs using(DesignID) where TeamID=?)"
        self._update("Parts_Items", {"Condition": 1}, mine, t)
        self._delete("Parts_Items_Faults", mine, t)

    def _loadout(self, t, lo, hi):
        return self.rows("select DesignID,PartType from Parts_Designs where TeamID=? and PartType between ? and ? "
                         "and DesignID in (select DesignID from Parts_CarLoadout where TeamID=?)", t, lo, hi, t)

    def _max_design(self, t, lo, hi):
        for d, part in self._loadout(t, lo, hi):
            for stat, unit in self.rows("select PartStat,UnitValue from Parts_Designs_StatValues where DesignID=?", d):
                v = 0 if stat == 15 and part >= 3 else 1000
                u = unit_value(part, stat, v)
                if v and (part >= 3 or stat == 10):
                    u = max(u, unit)  # 游戏允许实际值超过 1000 点对应的数，已经更高就保留
                self._update("Parts_Designs_StatValues", {"Value": v, "UnitValue": u},
                             "DesignID=? and PartStat=?", d, stat)

    def _q_god(self, t):
        """研发点数封顶 1000，实际值 UnitValue 没有封死（游戏自己能到 105），所以只把 UnitValue 推过上限。"""
        self._q_car(t)
        self._q_engine(t)
        for d, part in self._loadout(t, 0, 8):
            for (stat,) in self.rows("select PartStat from Parts_Designs_StatValues where DesignID=?", d):
                if part >= 3 and stat != 15 or (part, stat) == (0, 10):
                    self._update("Parts_Designs_StatValues", {"UnitValue": unit_value(part, stat, 2000)},
                                 "DesignID=? and PartStat=?", d, stat)

    def _q_car(self, t):
        self._max_design(t, 3, 8)
        self._update("Parts_TeamExpertise", {"Expertise": 1000}, "TeamID=? and PartType between 3 and 8", t)

    def _q_engine(self, t):
        self._max_design(t, 0, 2)

    def _q_windtunnel(self, t):
        self._update("Parts_Resources", {"WindTunnelBlocksRemaining": WT_MAX, "CfdBlocksRemaining": CFD_MAX},
                     "StandingPosition=?", self.standing)

    def _q_rush(self, t):
        for d, m in self.rows("select DesignID,DesignWorkMax from Parts_Designs where TeamID=? and DayCompleted<0 "
                              "and DesignType=1 and DesignWork<DesignWorkMax-1", t):
            self._update("Parts_Designs", {"DesignWork": m - 1}, "DesignID=?", d)
        for i, m in self.rows("select ItemID,BuildWorkMax from Parts_Items join Parts_Designs using(DesignID) "
                              "where TeamID=? and BuildWork<BuildWorkMax-1", t):
            self._update("Parts_Items", {"BuildWork": m - 1}, "ItemID=?", i)
        for typ, w in self.rows("select h.BuildingType, case h.BuildingState when 3 then b.RefurbishWork else "
                                "b.ConstructionWork end from Buildings_HQ h join Buildings b using(BuildingID) "
                                "where TeamID=? and BuildingState<>2 and WorkDone is not null", t):
            if self.one("select WorkDone from Buildings_HQ where TeamID=? and BuildingType=?", t, typ) < w - 1:
                self._update("Buildings_HQ", {"WorkDone": w - 1}, "TeamID=? and BuildingType=?", t, typ)

    def _q_next(self, t):
        for part, stat, v in self.rows("select PartType,PartStat,NextSeasonExpertise from Parts_TeamExpertise "
                                       "where TeamID=? and PartType between 3 and 8", t):
            self._update("Parts_TeamExpertise", {"NextSeasonExpertise": min(v + 100, 1000)},
                         "TeamID=? and PartType=? and PartStat=?", t, part, stat)

    def _q_hq(self, t):
        for typ, in self.rows("select BuildingType from Buildings_HQ where TeamID=?", t):
            self._building([t, typ], self.one("select max(UpgradeLevel) from Buildings where Type=?", typ))
        self._update("Buildings_HQ", {"DegradationValue": 1}, "TeamID=?", t)

    # ---------- 持续生效 ----------
    def toggles(self) -> dict[str, bool]:
        have = {r[0] for r in self.rows("select name from sqlite_master where type='trigger'")}
        return {t: set(trigger_names(t)) <= have for t in TOGGLES}

    def toggle(self, tid: str, on: bool) -> int:
        if tid not in TOGGLES:
            raise SaveError("未知开关")
        if self.toggles()[tid] == on:
            return 0
        names = trigger_names(tid)
        op = Op(f"持续生效·{TOGGLES[tid]['title']}：{'开' if on else '关'}", cells=len(names))
        self.db.execute("begin")
        try:
            for n in names:
                old = self.one("select sql from sqlite_master where type='trigger' and name=?", n)
                self.db.execute(f"drop trigger if exists {n}")
                op.undo.append((f"drop trigger if exists {n}", ()) if not old else (old, ()))
            if on:
                for n, body in zip(names, TOGGLES[tid]["sql"]):
                    self.db.execute(f"CREATE TRIGGER {n} {body}")
            self.db.execute("commit")
        except BaseException:
            self.db.execute("rollback")
            raise
        self.ops.append(op)
        log.info("%s：%s", self.name, op.label)
        return op.cells

    # ---------- 读取 ----------
    def team_name(self, t: int) -> str:
        r = self.rows("select TeamName,TeamNameLocKey from Teams where TeamID=?", t)
        if not r:
            return f"#{t}"
        lit = L.name(r[0][1])
        return r[0][0] if lit.startswith("[") else lit

    def state(self, team: int | None = None) -> dict:
        me, season = self.player, self.season
        day = self.one("select Day from Player_State")
        teams = [dict(id=t, f=f, name=self.team_name(t)) for t, f in
                 self.rows("select TeamID,Formula from Teams order by Formula, TeamID<>?, TeamName", me)]
        if team not in {t["id"] for t in teams}:
            team = me
        f1 = bool(self.one("select count(*) from Finance_TeamBalance where TeamID=?", team))
        pos = self.standing
        res = self.rows("select WindTunnelBlocksRemaining,CfdBlocksRemaining from Parts_Resources "
                        "where StandingPosition=?", pos) or [(None, None)]
        spent = self.one("select -coalesce(sum(Value),0) from Finance_Transactions where TeamID=? and AffectsCostCap=1 "
                         "and Day>=(select min(Day) from Seasons_Deadlines where SeasonID=?)", team, season)
        s = dict(
            save=self.name, team=team, me=me, f1=f1, season=season, teams=teams,
            date=(dt.date(1899, 12, 30) + dt.timedelta(days=day)).isoformat(),
            manager=" ".join(L.name(x) for x in self.rows("select FirstName,LastName from Player")[0]),
            finance=dict(balance=self.one("select Balance from Finance_TeamBalance where TeamID=?", team),
                         cap_limit=self.one("select CurrentValue from Regulations_Enum_Changes where ChangeID=2"),
                         cap_spent=spent,
                         confidence=self.one("select Confidence from Board_Confidence where Season=?", season),
                         wt=res[0][0], cfd=res[0][1], standing=pos,
                         engagement=self.one("select Engagement from Sponsorship_ActivePackages "
                                             "where TeamID=? and SponsorType=0", team),
                         sponsor=self.one("select SponsorID from Sponsorship_ActivePackages "
                                          "where TeamID=? and SponsorType=0", team)),
            staff=self._read_staff(team), car=self._read_car(team) if f1 else [],
            items=self._read_items(team) if f1 else [],
            pit=[dict(id=i, name=L.STATS.get(i, i), v=v) for i, v in
                 self.rows("select StatID,Val from Staff_PitCrew_PerformanceStats where TeamID=?", team)],
            hq=[dict(type=t, name=L.BUILDINGS.get(t, t), level=lv, cond=c, state=L.BUILDING_STATE.get(st, st)) for t, lv, c, st in
                self.rows("select BuildingType,UpgradeLevel,DegradationValue,BuildingState from Buildings_HQ "
                          "join Buildings using(BuildingID) where TeamID=? order by 1", team)],
            standings=dict(
                teams=[dict(id=t, name=self.team_name(t), pts=p, pos=x) for t, p, x in
                       self.rows("select TeamID,Points,Position from Races_TeamStandings where SeasonID=? "
                                 "and RaceFormula=1 order by Position", season)],
                drivers=[dict(id=d, name=f"{L.name(a)} {L.name(b)}", pts=p, pos=x) for d, a, b, p, x in
                         self.rows("select DriverID,FirstName,LastName,Points,Position from Races_DriverStandings "
                                   "join Staff_BasicData on StaffID=DriverID where SeasonID=? and RaceFormula=1 "
                                   "order by Position", season)]),
            quick=[{**q, "mine": bool(q.get("mine"))} for q in QUICK],
            toggles=[dict(id=k, title=v["title"], desc=v["desc"], ev=v["ev"], on=on)
                     for (k, v), on in zip(TOGGLES.items(), self.toggles().values())],
            ops=[dict(label=o.label, n=o.cells) for o in self.ops],
        )
        return s

    def _read_staff(self, team):
        stats: dict[int, list] = {}
        for s, i, v in self.rows("select StaffID,StatID,Val from Staff_PerformanceStats join Staff_Contracts using(StaffID) "
                                 "where ContractType=0 and TeamID=? order by StatID", team):
            stats.setdefault(s, []).append(dict(id=i, name=L.STATS.get(i, str(i)), v=v))
        cols = ("id type pos first last mentality xp salary end_season race_bonus bonus_pos retire_age "
                "improvability aggression marketability").split()
        out = []
        for r in self.rows("""select c.StaffID,g.StaffType,c.PosInTeam,b.FirstName,b.LastName,s.Mentality,s.UnspentXP,
              c.Salary,c.EndSeason,c.RaceBonus,c.RaceBonusTargetPos,g.RetirementAge,d.Improvability,d.Aggression,d.Marketability
              from Staff_Contracts c join Staff_GameData g using(StaffID) join Staff_BasicData b using(StaffID)
              left join Staff_State s using(StaffID) left join Staff_DriverData d using(StaffID)
              where c.ContractType=0 and c.TeamID=? order by g.StaffType,c.PosInTeam""", team):
            p = dict(zip(cols, r))
            p["name"] = f"{L.name(p.pop('first'))} {L.name(p.pop('last'))}".strip()
            p["role"] = L.STAFF.get(p["type"], "员工")
            p["stats"] = stats.get(p["id"], [])
            out.append(p)
        return out

    def _read_car(self, team):
        exp = {(p, s): e for p, s, e in self.rows("select PartType,PartStat,Expertise from Parts_TeamExpertise where TeamID=?", team)}
        out = []
        for d, part in sorted(self._loadout(team, 0, 8), key=lambda r: r[1]):
            out.append(dict(design=d, part=part, name=L.PARTS[part], no=self.one("select DesignNumber from Parts_Designs where DesignID=?", d),
                            stats=[dict(id=s, name="重量" if s == 15 and part >= 3 else L.PART_STATS.get(s, str(s)),
                                        v=round(v, 1), unit=round(u, 3), exp=exp.get((part, s)))
                                   for s, v, u in self.rows("select PartStat,Value,UnitValue from Parts_Designs_StatValues "
                                                            "where DesignID=? order by PartStat", d)]))
        return out

    def _read_items(self, team):
        fitted = {i: lo for i, lo in self.rows("select ItemID,LoadoutID from Parts_CarLoadout where TeamID=?", team)}
        return [dict(id=i, part=p, name=L.PARTS[p], design=no, no=n, cond=c, built=w >= m, car=fitted.get(i))
                for i, p, no, n, c, w, m in self.rows(
                    "select ItemID,PartType,DesignNumber,ManufactureNumber,Condition,BuildWork,BuildWorkMax from Parts_Items "
                    "join Parts_Designs using(DesignID) where TeamID=? and ValidFrom=(select max(ValidFrom) from Parts_Designs e "
                    "where e.TeamID=Parts_Designs.TeamID and e.PartType=Parts_Designs.PartType and e.DayCompleted>=0) "
                    "order by PartType,DesignNumber desc,ManufactureNumber", team)]
