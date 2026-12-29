"""F1 Manager 2024 .sav 的拆包、打包与校验。

布局：GVAS 头 + 属性 | u32 0 | u32 压缩长度 | u32 主库 | u32 备份库1 | u32 备份库2 | zlib(level 6)
解压后是三个 SQLite 库首尾相接。GVAS 属性里三个 Checksum 依次是三个库的 MD5。
布局的前半部分参考了 IUrreta/DatabaseEditor（GPL-3.0）的 UESaveHandler.js，此处为独立实现。
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import struct
import zlib
from dataclasses import dataclass

MARK = b"None\0" + b"\0" * 4
CHECKSUM = re.compile(rb"Checksum\0.{1,60}?([0-9a-f]{32})\0", re.S)


class SaveError(Exception):
    """能直接给用户看的错误。"""


def md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@dataclass(frozen=True)
class SaveFile:
    data: bytes
    header: bytes  # 到四个零字节为止（含）
    dbs: tuple[bytes, bytes, bytes]
    checksum_at: tuple[int, int, int]

    @classmethod
    def parse(cls, data: bytes) -> "SaveFile":
        if data[:4] != b"GVAS":
            raise SaveError("不是 GVAS 存档")
        pos = -1
        while (pos := data.find(MARK, pos + 1)) >= 0:
            o = pos + len(MARK)
            if o + 16 > len(data):
                continue
            csize, *sizes = struct.unpack_from("<4I", data, o)
            if o + 16 + csize == len(data):
                break
        else:
            raise SaveError("没找到数据库段：存档格式不认识，或不是生涯存档")
        try:
            raw = zlib.decompress(data[o + 16:])
        except zlib.error as e:
            raise SaveError(f"数据库段解压失败：{e}") from e
        if len(raw) != sum(sizes):
            raise SaveError("解压后的长度和记录不符")
        a, b, _ = sizes
        dbs = (raw[:a], raw[a:a + b], raw[a + b:])
        if not dbs[0].startswith(b"SQLite format 3\0"):
            raise SaveError("主库不是 SQLite")
        header = data[:o]
        at = tuple(m.start(1) for m in CHECKSUM.finditer(header))
        if len(at) != 3:
            raise SaveError(f"应有 3 个 Checksum，实际 {len(at)} 个")
        return cls(data, header, dbs, at)

    def stored_checksums(self) -> list[str]:
        return [self.header[i:i + 32].decode() for i in self.checksum_at]

    def pack(self, main: bytes) -> bytes:
        """换掉主库重新打包；主库没变就原样返回。"""
        if main == self.dbs[0]:
            return self.data
        h = bytearray(self.header)
        h[self.checksum_at[0]:self.checksum_at[0] + 32] = md5(main).encode()
        comp = zlib.compress(main + self.dbs[1] + self.dbs[2], 6)
        sizes = struct.pack("<4I", len(comp), len(main), len(self.dbs[1]), len(self.dbs[2]))
        return bytes(h) + sizes + comp


def open_db(raw: bytes) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    con.deserialize(raw)
    return con


def table_diff(a: sqlite3.Connection, b: sqlite3.Connection) -> set[str]:
    """返回内容不同的表名。"""
    q = "select name from sqlite_master where type='table'"
    ta, tb = ({r[0] for r in c.execute(q)} for c in (a, b))
    out = ta ^ tb
    for t in ta & tb:
        s = f'select rowid,* from "{t}" order by rowid'
        if a.execute(s).fetchall() != b.execute(s).fetchall():
            out.add(t)
    return out


def verify(old: SaveFile, packed: bytes, touched: set[str]) -> list[tuple[str, bool]]:
    """把打包结果重新解析一遍，和原存档逐项比对。"""
    new = SaveFile.parse(packed)
    res = [("外壳长度与解压长度正确", True)]
    res.append(("三个 MD5 校验和正确", new.stored_checksums() == [md5(d) for d in new.dbs]))
    i = old.checksum_at[0]
    res.append(("存档头除主库校验和外不变",
                old.header[:i] == new.header[:i] and old.header[i + 32:] == new.header[i + 32:]))
    res.append(("两份内置备份库不变", old.dbs[1:] == new.dbs[1:]))
    a, b = open_db(old.dbs[0]), open_db(new.dbs[0])
    try:
        res.append(("SQLite integrity_check", b.execute("pragma integrity_check").fetchall() == [("ok",)]))
        res.append(("外键没有新增问题", set(b.execute("pragma foreign_key_check"))
                    <= set(a.execute("pragma foreign_key_check"))))
        extra = table_diff(a, b) - touched
        res.append(("没碰过的表逐行一致" + (f"（意外变化：{sorted(extra)}）" if extra else ""), not extra))
    finally:
        a.close()
        b.close()
    return res


def _fstring(b: bytes, o: int) -> tuple[str, int]:
    n = struct.unpack_from("<i", b, o)[0]
    o += 4
    if n < 0:
        return b[o:o - 2 * n].decode("utf-16-le").rstrip("\0"), o - 2 * n
    return b[o:o + n].decode("latin-1").rstrip("\0"), o + n


def peek(head: bytes) -> dict:
    """只读存档头几 KB，取列表里要显示的信息。"""
    def prop(name: bytes):
        i = head.find(struct.pack("<i", len(name) + 1) + name + b"\0")
        if i < 0:
            return None
        typ, o = _fstring(head, i + 4 + len(name) + 1)
        o += 9  # u64 长度 + u8 guid 标记
        if typ == "StrProperty":
            return _fstring(head, o)[0]
        if typ == "Int64Property":
            return struct.unpack_from("<q", head, o)[0]
        return head[o]
    try:
        return {"day": prop(b"Day"), "team": prop(b"Team"), "race": prop(b"CurrentRace"),
                "races": prop(b"RacesInSeason")}
    except (struct.error, UnicodeDecodeError, IndexError):
        return {}
