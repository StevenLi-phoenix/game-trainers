"""把 state 渲染成紧凑文本：只留与当前决策有关的信息。"""
from __future__ import annotations


def drink(d: dict | None) -> str:
    if not d:
        return "?"
    a = d.get("final", d["alcohol"])
    return f"{d['name']}({a}度{'·特' if d.get('special') else ''}{'·祝福×' + str(d['blessed']) if d.get('blessed') else ''})"


def trick(t: dict) -> str:
    if t.get("faceDown"):
        return f"{t['index']}.[背面朝上]"
    s = f"{t['index']}.{t['name']}Lv{t['level']}" + ("" if t["usable"] else f"[不可用:{t['deny']}]")
    return s + (f"（剩{t['remainTurns']}回合）" if t.get("remainTurns") is not None else "")


def glass(g: dict) -> str:
    s = f"{g['index']}:" + (drink(g.get("drink")) if g.get("open") else "未知")
    if g.get("multiplier"):
        s += f"×{g['multiplier']:g}"
    return s + (f"[{g['takenBy']}已选]" if g.get("takenBy") else "") + (f"「{g['label']}」" if g.get("label") else "")


def render(st: dict, transcript: list[str] | None = None, result=None) -> str:
    a = st.get("awaiting") or {"kind": "busy"}
    k, L = a["kind"], []
    if isinstance(result, dict) and "name" in result:           # 用牌的返回值只留名字，说明在手牌里已经有了
        L.append(f"结果: 使用 {result['name']}Lv{result.get('level', 1)}")
    elif result not in (None, "ok"):
        L.append(f"结果: {result}")
    if transcript:
        L.append("途中:")
        L += [f"  {t}" for t in transcript[-40:]]
    r = st.get("run")
    if r:
        L.append(f"[进度] {'挑战 ' if r.get('challenge') else ''}Level{r['level']} 胜{r['levelWins']} 第{r['round']}局 | 金币{r['coins']} 蜡烛{r['lp']}/{r['maxLP']} 玩家Lv{r['playerLevel']}(差{r['xpToNext']}XP) 手牌上限{r['handLimit']} 醉酒上限{r['alcoholMax']} {r['difficulty']}"
                 + (f" | 钥匙物:{'、'.join(r['keyItems'])}" if r.get("keyItems") else ""))
    b = st.get("battle")
    if b:
        p, f = b["player"], b["fam"]
        L.append(f"[对局] 回合{b['turn']} | 你 {p['alcohol']}/{p['max']} | 梵 {f['alcohol']}/{f['max']} | 梵诡计量 {b['famGauge']}" + (f" | 生效梵诡: {'；'.join(x['name'] + '=' + (x['desc'] or '') for x in b['famTricks'])}" if b.get("famTricks") else ""))
        if b.get("hand"):
            L.append("[手牌] " + " ".join(trick(t) for t in b["hand"]) + (f" | 每张需{b['trickCoinCost']}金币" if b.get("trickCoinCost") else ""))
        if b.get("glasses"):
            L.append("[桌上] " + "  ".join(glass(g) for g in b["glasses"]))
        if b.get("tableDrinks") and k in ("tricks", "glass", "glass_target"):
            L.append("[本轮三杯] " + "、".join(drink(d) for d in b["tableDrinks"]))
    s = st.get("search")
    if s and k in ("search", "soul", "hand_choice"):
        L.append(f"[探索] {'胜利后' if s['won'] else '失败后'} 剩余探索 {s['remaining']}/{s['max']}")
        if k == "search":
            for o in s["objects"]:
                so = o.get("soul")
                L.append(f"  - {o['spot']} {o.get('action') or ''}" + (f" ⇒ {so['name']} {so.get('cost')}金币：{(so.get('sub') or '').replace(chr(10), ' ')}" if so else " ⇒ 有灵魂（靠近互动后才知道是哪个，拒绝免费）" if o.get("hasSoul") else " ⇒ 兔子（互动得50金币）" if o.get("rabbit") else f" {(o.get('text') or '').replace(chr(10), ' ')}") + (f" 距{o['dist']}" if o.get("dist") is not None else ""))
    L.append(f"== 等待: {k} → {a.get('how', '自动推进')}")
    if k == "bottles":
        L.append("  三瓶酒: " + "、".join(drink(d) for d in a.get("drinks") or []) + f" | 组合奖励 {a.get('bonusCoins')} 金币 | 换一组 " + (f"{a['left']['cost']} 金币" if a.get("left") else "金币不足"))
    elif k == "fam_trick":
        L.append("  梵诡提案: " + " ＋ ".join(f"{x['name']}：{x['desc']}" for x in (a.get("suggested"), a.get("partner")) if x) + " | 更改 " + (f"{a['left']['cost']} 金币" if a.get("left") else "金币不足"))
    elif k in ("glass", "glass_target"):
        L.append("  " + "  ".join(glass(g) for g in a["glasses"]) + f" | 可选 {a['selectable']}" + (f" | 为「{a['trick']['name']}」指定目标" if a.get("trick") else ""))
    elif k == "discard":
        L.append(f"  需弃 {a['need']} 张: " + " ".join(trick(t) for t in a["cards"]))
    elif k == "choice":
        L += [f"  {o['index']}. {o['text']}" for o in a["options"]]
    elif k in ("hand_choice", "soul"):
        for side in ("left", "right"):
            if a.get(side):
                L.append(f"  {side}: {a[side]['text']}" + (f"（{a[side]['cost']}金币）" if a[side].get("cost") else ""))
            elif a.get(side + "Disabled"):
                L.append(f"  {side}: {a[side + 'Disabled']}（不可选）")
        if a.get("soul"):
            L.append(f"  灵魂: {a['soul'].get('name')}：{(a['soul'].get('sub') or '').replace(chr(10), ' ')}")
        if st.get("dialogue"):
            L.append("  台词: " + st["dialogue"].replace("\n", " "))
    elif k == "tricks":
        L += [f"  {t['index']}. {t['name']}Lv{t['level']} {'可用' if t['usable'] else '不可用:' + str(t['deny'])}：{(t.get('desc') or '').replace(chr(10), ' ')}" for t in (b or {}).get("hand", []) if not t.get("faceDown")]
    elif k in ("confirm", "difficulty", "dialog", "skip_confirm"):
        L.append("  " + " / ".join(x.replace("\n", " ") for x in a.get("text") or []))
    elif k == "busy":
        L.append(f"  状态 {st.get('state')} 剧本 {st.get('scripts')} 窗口 {st.get('windows')}")
        if st.get("buttons"):
            L.append("  按钮: " + "、".join(f"{x['name']}「{x.get('text', '')}」" for x in st["buttons"]))
    return "\n".join(L)
