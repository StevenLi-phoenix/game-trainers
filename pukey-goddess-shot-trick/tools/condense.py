"""压缩 CUE4Parse 的蓝图伪代码：按跳转标签切块、内联临时变量、去掉 IsValid/委托绑定样板。

  python tools/condense.py <文件.cpp> [...]
"""
import re
import sys

NOISE = re.compile(r"^(return;|goto EntryPoint;|\{|\}|public:|private:|protected:|FindObject.*Play(SE|Sound)|.*ReadyForActivation\(\);|class UFunction\* UberGraph|struct FPointerToUberGraphFrame)")
ASSIGN = re.compile(r"^((?:CallFunc_|K2Node_|Temp_|___)\w+) = (.*);$")
SUBS = [
    (re.compile(r'USubsystemBlueprintLibrary::Get(?:World|GameInstance|Engine)Subsystem\(this, FindObject<UClass>\(nullptr, "/Script/Bacchus\.BCS_(\w+)"\)\)'), r"$\1"),
    (re.compile(r'FindObject<\w+>\(nullptr, "[^"]*?([^/".]+)(?:\.[^"]*)?"\)'), r"@\1"),
    (re.compile(r'FGameplayTag\("([^"]*)"\)'), r"#\1"),
    (re.compile(r"FGameplayEventData\(.*?FGameplayAbilityTargetDataHandle\(\)\)"), "{}"),
    (re.compile(r"U?(?:Kismet\w*Library|BlueprintGameplayTagLibrary|GameplayStatics|AbilityTask_WaitDelay|BCS_AbilityTask_\w+|BCS_\w+Library)::"), ""),
    (re.compile(r"FCBS_ScriptArgs\(TMap \{ \}, TMap \{ \}, TMap \{ \}\)"), "{}"),
]


def tidy(s):
    for r, t in SUBS:
        s = r.sub(t, s)
    return s


def condense(text):
    out, env = [], {}
    bind = {}

    def inline(s):
        for _ in range(4):
            n = re.sub(r"\b(?:CallFunc_|K2Node_|Temp_)\w+", lambda m: env.get(m[0], m[0]), s)
            if n == s or len(n) > 600:
                break
            s = n
        return s

    for raw in text.splitlines():
        s = raw.strip()
        if re.match(r"^(private|public|protected) .*\)$", s):
            env = {}
            out.append("\n## " + s)
            continue
        if not s or NOISE.match(s) or s.startswith("// ("):
            continue
        m = re.match(r"^(K2Node_\w+)->BindUFunction\(this, FName\(\"([^\"]+)\"\)\);", s)
        if m:
            bind[m[1]] = m[2]
            continue
        s = tidy(s)
        if re.match(r"^Label_\d+:$", s):
            env = {k: v for k, v in env.items() if "IsValid" not in k}
            out.append(s)
            continue
        m = ASSIGN.match(s)
        if m:
            v = inline(m[2])
            env[m[1]] = v if len(v) < 260 else m[1]
            if re.search(r"\w\(", v) and not re.search(r"IsValid|::Get|->Get|^\$|^Get|Cast<", v):
                out.append(f"  {m[1].replace('CallFunc_', '').replace('_ReturnValue', '')} := {v}")
            continue
        s = inline(s)
        for k, v in bind.items():
            s = re.sub(rf"\b{k}\b", "=> " + v, s)
        out.append("  " + s)
    return "\n".join(out)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for p in sys.argv[1:]:
        print(f"\n######## {p.replace(chr(92), '/').rsplit('/', 1)[-1]}")
        print(condense(open(p, encoding="utf-8").read()))
