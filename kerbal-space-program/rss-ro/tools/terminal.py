"""连到本机 kOS 的 telnet 终端（127.0.0.1:5410），附着到名字匹配的那颗 CPU。

python terminal.py "飞船名 (零件名"                 # 只看屏幕；名字是 kOS 菜单里那一行的一部分
echo 'print altitude.' | python terminal.py "飞船名" send
可加 break（先发 Ctrl+C）、full（多显示一些）。
"""
import socket
import time
import sys
import re

if len(sys.argv) < 2 or sys.argv[1] in ('-h', '--help'):
    raise SystemExit(__doc__)
WHO = sys.argv.pop(1)

def collect(delay):
    time.sleep(delay)
    out = bytearray()
    while True:
        try:
            data = sock.recv(65536)
            if not data:
                break
            out.extend(data)
        except socket.timeout:
            break
    return bytes(out)

with socket.create_connection(('127.0.0.1',5410),3) as sock:
    sock.settimeout(.22)
    sock.sendall(b'\xff\xfb\x18\xff\xfa\x18\x00VT100\xff\xf0\xff\xfb\x1f\xff\xfa\x1f\x00\x78\x00\x28\xff\xf0')
    menu=collect(.55)
    match=re.search(rb'\[(\d+)\][^\n]*'+re.escape(WHO.encode()),menu)
    if not match:
        raise SystemExit(repr(menu[-1024:]))
    sock.sendall(match[1]+b'\r\n')
    init=collect(.65)
    if 'break' in sys.argv:
        sock.sendall(b'\x03')
        init+=collect(.55)
    if 'send' in sys.argv:
        cmd=sys.stdin.read().strip().replace('\r','')
        sock.sendall(cmd.replace('\n','\r\n').encode()+b'\r\n')
        init=collect(1.15)
    sock.shutdown(socket.SHUT_WR)
    out=re.sub(rb'\x1b\[[0-9;]*[A-Za-z]',b'\n',init).decode('utf8','replace')
    print('\n'.join(line for line in out.splitlines() if line.strip())[-(1200 if 'full' in sys.argv else 530):])
