"""Persistent kOS telnet bridge.

Connects to the kOS telnet server, attaches to a CPU, and then:
  * keeps a VT100 screen model and writes it to run/screen.txt on every change
  * appends the text stream (escape codes stripped) to run/kos_out.log
  * sends every new line appended to run/cmd.txt as a terminal input line

Usage: python kosd.py [cpu_number] [run_dir]
Send a command:  echo 'RUN foo.' >> run/cmd.txt   (special lines: '^C', '^D')
A second bridge for another CPU can use its own run_dir (e.g. run2).
"""
import os
import re
import socket
import sys
import time

HOST, PORT = "127.0.0.1", 5410
RUN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", sys.argv[2] if len(sys.argv) > 2 else "run")
LOG = os.path.join(RUN, "kos_out.log")
SCREEN = os.path.join(RUN, "screen.txt")
CMD = os.path.join(RUN, "cmd.txt")
CPU = sys.argv[1] if len(sys.argv) > 1 else "1"
W, H = 100, 50

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
NAWS, TTYPE = 31, 24
CSI = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z@])")
JUNK = re.compile(r"\x1b\][^\x07]*\x07|\x1b\?[0-9]+[hl]")  # window title, malformed alt-screen


class Screen:
    def __init__(self):
        self.clear()

    def clear(self):
        self.rows = [[" "] * W for _ in range(H)]
        self.r = self.c = 0

    def scroll(self):
        self.rows.pop(0)
        self.rows.append([" "] * W)

    def put(self, ch):
        if ch == "\n":
            self.r += 1
            if self.r >= H:
                self.scroll()
                self.r = H - 1
        elif ch == "\r":
            self.c = 0
        elif ch == "\b":
            self.c = max(0, self.c - 1)
        elif ch >= " ":
            if self.c >= W:
                self.c = 0
                self.put("\n")
            self.rows[self.r][self.c] = ch
            self.c += 1

    def csi(self, args, cmd):
        nums = [int(x) if x.isdigit() else 0 for x in args.replace("?", "").split(";")] if args else []
        n = nums[0] if nums and nums[0] else 1
        if cmd in "Hf":
            self.r = min(H - 1, (nums[0] if nums and nums[0] else 1) - 1)
            self.c = min(W - 1, (nums[1] if len(nums) > 1 and nums[1] else 1) - 1)
        elif cmd == "J":
            if nums and nums[0] == 2:
                self.rows = [[" "] * W for _ in range(H)]
            else:
                self.rows[self.r][self.c:] = [" "] * (W - self.c)
                for i in range(self.r + 1, H):
                    self.rows[i] = [" "] * W
        elif cmd == "K":
            self.rows[self.r][self.c:] = [" "] * (W - self.c)
        elif cmd == "A":
            self.r = max(0, self.r - n)
        elif cmd == "B":
            self.r = min(H - 1, self.r + n)
        elif cmd == "C":
            self.c = min(W - 1, self.c + n)
        elif cmd == "D":
            self.c = max(0, self.c - n)
        elif cmd == "S":
            for _ in range(n):
                self.scroll()

    def feed(self, text):
        pos = 0
        for m in CSI.finditer(text):
            for ch in text[pos:m.start()]:
                self.put(ch)
            self.csi(m.group(1), m.group(2))
            pos = m.end()
        for ch in text[pos:]:
            self.put(ch)

    def dump(self):
        lines = ["".join(r).rstrip() for r in self.rows]
        with open(SCREEN, "w", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S") + "\n" + "\n".join(lines) + "\n")


def handle_telnet(buf, sock):
    """Strip telnet negotiation from buf; agree to NAWS and TTYPE, refuse the rest."""
    out = bytearray()
    i = 0
    while i < len(buf):
        b = buf[i]
        if b != IAC:
            out.append(b)
            i += 1
            continue
        if i + 1 >= len(buf):
            break
        c = buf[i + 1]
        if c in (DO, DONT, WILL, WONT) and i + 2 < len(buf):
            opt = buf[i + 2]
            if c == DO and opt == NAWS:
                sock.sendall(bytes([IAC, WILL, NAWS, IAC, SB, NAWS, 0, W, 0, H, IAC, SE]))
            elif c == DO and opt == TTYPE:
                sock.sendall(bytes([IAC, WILL, TTYPE]))
            elif c == DO:
                sock.sendall(bytes([IAC, WONT, opt]))
            i += 3
        elif c == SB:
            j = buf.find(bytes([IAC, SE]), i)
            if i + 2 < len(buf) and buf[i + 2] == TTYPE:
                sock.sendall(bytes([IAC, SB, TTYPE, 0]) + b"XTERM" + bytes([IAC, SE]))
            i = len(buf) if j < 0 else j + 2
        elif c == IAC:
            out.append(IAC)
            i += 2
        else:
            i += 2
    return bytes(out)


def log(text):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(text)


def main():
    os.makedirs(RUN, exist_ok=True)
    open(CMD, "a").close()
    cmd_pos = os.path.getsize(CMD)
    s = socket.create_connection((HOST, PORT))
    s.settimeout(0.2)
    scr = Screen()
    log(f"\n=== kosd connected {time.ctime()} ===\n")
    attached = False
    menu_seen = None
    while True:
        try:
            data = s.recv(65536)
            if not data:
                log("\n=== connection closed ===\n")
                return
            text = handle_telnet(data, s).decode("utf-8", "replace").replace("", "")
            text = JUNK.sub("", text)
            if "Choose a CPU" in text:
                menu_seen = time.time()
            scr.feed(text)
            scr.dump()
            log(CSI.sub("", text).replace("\r", ""))
        except socket.timeout:
            pass
        if not attached and menu_seen and time.time() - menu_seen > 0.5:
            s.sendall((CPU + "\r").encode())
            attached = True
        size = os.path.getsize(CMD)
        if size > cmd_pos:
            with open(CMD, "r", encoding="utf-8") as f:
                f.seek(cmd_pos)
                new = f.read()
            cmd_pos = size
            for line in new.splitlines():
                key = line.strip()
                if key == "^C":
                    s.sendall(b"\x03")
                elif key == "^D":
                    s.sendall(b"\x04")
                elif key:
                    s.sendall((line + "\r").encode())
                    log(f"\n>>> {line}\n")
                time.sleep(0.3)


if __name__ == "__main__":
    main()
