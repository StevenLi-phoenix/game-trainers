"""从反编译源码中抽取所有 enum 定义，输出 docs/enums.md 与 docs/enums.json。"""
import re, json, sys, pathlib
root = pathlib.Path(sys.argv[1]); out = pathlib.Path(sys.argv[2])
pat = re.compile(r'(?:public|internal|private|protected)?\s*enum\s+(\w+)\s*(?::\s*(\w+))?\s*\{(.*?)\}', re.S)
res = {}
for f in sorted(root.rglob('*.cs')):
    src = f.read_text(encoding='utf-8', errors='ignore')
    ns = re.search(r'^namespace\s+([\w.]+)', src, re.M)
    for m in pat.finditer(src):
        body = re.sub(r'//.*', '', m.group(3))
        body = re.sub(r'\[[^\]]*\]', '', body)
        members, val = [], -1
        for part in [p.strip() for p in body.split(',') if p.strip()]:
            if '=' in part:
                n, v = [x.strip() for x in part.split('=', 1)]
                try: val = int(v, 0)
                except ValueError: val = v
            else:
                n = part; val = val + 1 if isinstance(val, int) else val
            members.append([n, val])
        key = (ns.group(1) + '.' if ns else '') + m.group(1)
        # 嵌套 enum 用文件名区分
        if key in res: key = f'{f.stem}.{m.group(1)}'
        res[key] = {'file': str(f.relative_to(root)).replace('\\', '/'), 'members': members}
out.mkdir(parents=True, exist_ok=True)
(out / 'enums.json').write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding='utf-8')
with open(out / 'enums.md', 'w', encoding='utf-8') as w:
    w.write(f'# Lobotomy Corporation 枚举全集（{len(res)} 个）\n\n由 tools/extract_enums.py 从反编译源码自动生成。\n\n')
    for k in sorted(res):
        v = res[k]
        w.write(f'## {k}\n`{v["file"]}`\n\n' + ', '.join(f'{n}={x}' for n, x in v['members']) + '\n\n')
print(len(res))
