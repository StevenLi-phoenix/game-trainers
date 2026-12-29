"""玩家逻辑（唯一的一份）：一条命令走完一天的标准流程（plan.md 第 3 节）。

    python -m lobotomy_ctl.play day        # 部署 → 工作日 → 结算 → 交接 → 下一天剧情/抽取/扩建，停在下一天部署阶段
    python -m lobotomy_ctl.play status     # 当前阶段的决策摘要（只读）

模块：
- story.py     剧情、抽取打分（score_candidate）、扩建
- prepare.py   研究、核心抑制、E.G.O、观察、LOB、分配、配装、开工
- workday.py   工作日：HybridLoop 回合式推进、熔毁、子弹、恐慌、出逃/考验、日常派工、加班/收工、失败判定
- handoff.py   logs/handoff/run<N>.md 每日条目
- common.py    上下文（决策摘要输出到 stdout，详细日志写 logs/play/）

复用库里的 schedule（计划）、policy（加班）、knowledge（异想体规则、codex）、realtime（HybridLoop、handle_meltdowns）。
用法和覆盖文件格式见 docs/game-api.md「玩家命令 play」。
"""
