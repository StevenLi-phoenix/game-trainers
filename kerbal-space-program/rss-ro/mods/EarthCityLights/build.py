"""用 NASA Black Marble 2016（500 m 灰度分块）生成 EVE 的 EarthCities.dds。

EVE 用近似反正切算经度，最多偏 0.086°。这里按同一公式反向偏移贴图，画出来正好落在真实经度上。
用法：uv run --no-project --with numpy --with pillow python build.py <分块目录> <输出.dds>
"""
import math, struct, sys
import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None
W, H, M = 16384, 8192, 32768
LOW, HIGH, GAMMA = 45.0, 255.0, 1.2   # 压掉 NASA 灰度里的暗地面，保留市中心到郊区的明暗层次


def fast_atan2(y, x):
    """EVE FastMath.cginc 的 fastAtan2。"""
    ax, ay = np.abs(x), np.abs(y)
    q = np.minimum(ax, ay) / np.maximum(ax, ay)
    t = q * (-0.1784 * q - 0.0663 * q * q + 1.0301)
    t = np.where(ay > ax, np.pi / 2 - t, t)
    t = np.where(x < 0, np.pi - t, t)
    return np.where(y < 0, -t, t)


def bc_gray(img):
    """灰度图编成 DXT5（alpha 全 255，灰度在颜色块）。"""
    h, w = img.shape
    img = np.pad(img, ((0, -h % 4), (0, -w % 4)), "edge")
    h, w = img.shape
    b = img.reshape(h // 4, 4, w // 4, 4).transpose(0, 2, 1, 3).reshape(-1, 16).astype(np.float32)
    g0 = np.rint(b.max(1) * 63 / 255).astype(np.uint16)
    g1 = np.rint(b.min(1) * 63 / 255).astype(np.uint16)
    pack = lambda g: ((np.rint(g * 31 / 63).astype(np.uint16) << 11) | (g << 5) | np.rint(g * 31 / 63).astype(np.uint16))
    a, z = g0 * 255 / 63, g1 * 255 / 63
    pos = np.clip(np.rint((b - z[:, None]) / np.maximum(a - z, 1e-3)[:, None] * 3), 0, 3).astype(np.uint8)
    idx = np.array([1, 3, 2, 0], np.uint32)[pos]
    bits = (idx << (2 * np.arange(16, dtype=np.uint32))).sum(1, dtype=np.uint32)
    out = np.zeros(len(b), np.dtype([("al", "u1", 8), ("c0", "<u2"), ("c1", "<u2"), ("ix", "<u4")]))
    out["al"][:, :2] = 255
    out["c0"], out["c1"], out["ix"] = pack(g0), pack(g1), bits
    return out.tobytes()


def main(src, dst):
    full = np.zeros((H, M), np.float32)
    for i, c in enumerate("ABCD"):
        for j, r in enumerate("12"):
            im = Image.open(f"{src}/{c}{r}.jpg").convert("L").resize((M // 4, H // 2), Image.BOX)
            full[j * H // 2:(j + 1) * H // 2, i * M // 4:(i + 1) * M // 4] = np.asarray(im)
            print("分块", c + r, flush=True)
    # 每列边界的取样角 -> 真实角 -> 经度，再按积分取平均
    th = np.linspace(-np.pi, np.pi, 2_000_001)
    f = fast_atan2(np.sin(th), np.cos(th)); f[0], f[-1] = -np.pi, np.pi
    f = np.maximum.accumulate(f)
    true = np.interp(2 * np.pi * (np.arange(W + 1) / W - 0.5), f, th)
    print("最大偏移 %.4f°" % np.degrees(np.abs(true - 2 * np.pi * (np.arange(W + 1) / W - 0.5)).max()))
    u = true / (2 * np.pi) + 0.5                       # 文件里的横坐标（左右反向、起点差 90°）
    lon = 90.0 - u * 360.0                             # u=0 -> 东经 90°，向西递减
    x = (lon + 180.0) / 360.0 * M                      # NASA 图横坐标，可能为负
    ext = np.concatenate([full, full, full], 1).astype(np.float64)
    cum = np.concatenate([np.zeros((H, 1)), np.cumsum(ext, 1)], 1); del ext
    xe = x + M; i0 = np.floor(xe).astype(int); fr = xe - i0
    edge = cum[:, i0] * (1 - fr) + cum[:, i0 + 1] * fr; del cum
    img = (edge[:, :-1] - edge[:, 1:]) / (xe[:-1] - xe[1:])
    img = np.clip((img - LOW) / (HIGH - LOW), 0, 1) ** GAMMA * 255
    img = img[::-1].astype(np.float32)                 # 文件第一行是南极
    mips, data = [], []
    while True:
        data.append(bc_gray(img)); mips.append(img.shape)
        h, w = img.shape
        if h == 1 and w == 1: break
        if h > 1: img = (img[0::2] + img[1::2]) / 2
        if w > 1: img = (img[:, 0::2] + img[:, 1::2]) / 2
    head = struct.pack("<4s7I44x", b"DDS ", 124, 0xA1007, H, W, W * H, 0, len(mips))
    head += struct.pack("<2I4s5I", 32, 4, b"DXT5", 0, 0, 0, 0, 0) + struct.pack("<5I", 0x401008, 0, 0, 0, 0)
    assert len(head) == 128
    with open(dst, "wb") as fo:
        fo.write(head); [fo.write(d) for d in data]
    print("mips", len(mips), "字节", 128 + sum(map(len, data)))


main(*sys.argv[1:])
