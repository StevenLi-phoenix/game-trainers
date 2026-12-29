"""把 UE4SS 导出的 game.jmap 转成按模块划分的可读头文件（类、字段偏移、函数签名、枚举、CDO 默认值）。

  python tools/jmap_headers.py decompiled/dump/game.jmap decompiled/native Bacchus ChobiScript LocalizeSystem
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

SHORT = {"IntProperty": "int32", "FloatProperty": "float", "DoubleProperty": "double", "BoolProperty": "bool", "NameProperty": "FName", "StrProperty": "FString",
         "TextProperty": "FText", "ByteProperty": "uint8", "Int64Property": "int64", "UInt32Property": "uint32", "UInt64Property": "uint64", "Int8Property": "int8"}


def short(p):
    return p.rsplit(".", 1)[-1] if p else "?"


def ty(p):
    t = p["type"]
    if t == "EnumProperty" or (t == "ByteProperty" and p.get("enum")):
        return short(p.get("enum"))
    if t in SHORT:
        return SHORT[t]
    if t == "StructProperty":
        return "F" + short(p.get("struct"))
    if t == "ArrayProperty":
        return f"TArray<{ty(p['inner'])}>"
    if t == "SetProperty":
        return f"TSet<{ty(p.get('key_prop') or p.get('element_prop') or p.get('inner'))}>"
    if t == "MapProperty":
        return f"TMap<{ty(p['key_prop'])}, {ty(p['value_prop'])}>"
    if "Class" in t and p.get("meta_class"):
        return ("TSoftClass<" if "Soft" in t else "TSubclassOf<") + short(p["meta_class"]) + ">"
    if p.get("property_class"):
        c = short(p["property_class"])
        return {"SoftObjectProperty": f"TSoftObject<{c}>", "WeakObjectProperty": f"TWeakObject<{c}>"}.get(t, c + "*")
    if p.get("signature_function"):
        return f"{t.replace('Property', '')}<{short(p['signature_function'])}>"
    if p.get("interface_class"):
        return "TScriptInterface<" + short(p["interface_class"]) + ">"
    return t


def sig(name, f):
    ret, args = "void", []
    for p in f.get("properties", []):
        fl = p.get("flags", "")
        if "CPF_ReturnParm" in fl:
            ret = ty(p)
        elif "CPF_Parm" in fl:
            out = "CPF_OutParm" in fl and "CPF_ConstParm" not in fl
            args.append(f"{'out ' if out else ''}{ty(p)} {p['name']}")
    fl = f.get("function_flags", "")
    tags = [t for t in ("Static", "BlueprintCallable", "BlueprintPure", "BlueprintEvent", "Exec", "Delegate", "Const") if f"FUNC_{t}" in fl]
    return f"{ret} {name}({', '.join(args)});  // {' '.join(tags)}"


def main():
    src, out, mods = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    o = json.loads(src.read_text(encoding="utf-8"))["objects"]
    out.mkdir(parents=True, exist_ok=True)
    funcs = defaultdict(list)
    for k, v in o.items():
        if v["type"] == "Function" and ":" in k:
            funcs[k.rsplit(":", 1)[0]].append((k.rsplit(":", 1)[1], v))
    for m in mods:
        pre, L = f"/Script/{m}.", []
        for k in sorted(x for x in o if x.startswith(pre) and ":" not in x):
            v = o[k]
            if v["type"] == "Enum":
                L.append(f"enum {short(k)} {{ " + ", ".join(f"{n.rsplit('::', 1)[-1]}={i}" for n, i in v["names"]) + " };\n")
            elif v["type"] in ("Class", "ScriptStruct"):
                cdo = o.get(f"{pre}Default__{short(k)}", {}).get("property_values", {}) if v["type"] == "Class" else {}
                L.append(f"{'class' if v['type'] == 'Class' else 'struct'} {short(k)} : {short(v.get('super_struct'))}\n{{")
                for p in v.get("properties", []):
                    d = cdo.get(p["name"])
                    ds = "" if d in (None, [], {}, "", False, 0, "None") else " = " + json.dumps(d, ensure_ascii=False)[:160]
                    L.append(f"    /*{p['offset']:#06x}*/ {ty(p)} {p['name']}{ds};")
                if funcs[k]:
                    L.append("")
                    L += ["    " + sig(n, f) for n, f in sorted(funcs[k], key=lambda x: x[0])]
                L.append("};\n")
        (out / f"{m}.h").write_text("\n".join(L), encoding="utf-8")
        print(m, len(L), "lines")


main()
