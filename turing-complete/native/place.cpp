// 图灵完备紧凑摆放：小画布放不下、或者照源码结构摆不开时用。元件按列对齐，模拟退火挪动和互换位置，让线最短、尽量从左往右走。
// g++ -shared -O2 -static -Wall -o native/place.dll native/place.cpp
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <random>
#include <vector>

struct Node { int l, r, t, u, x, y, free; };          // 占地相对位置（左右上下）、当前位置、能不能动
struct Wire { int a, ax, ay, b, bx, by, net; };       // 输出脚 → 输入脚

namespace {
struct Placer {
    std::vector<Node> n; std::vector<Wire> w; std::vector<double> weight;
    std::vector<std::vector<int>> of;                 // 每个元件连着哪些线
    std::vector<int> grid;                            // 每格被谁占着（含右边、下边的空隙），-1 空
    int x0, y0, W, H, gx, gy, pitch;
    std::mt19937 rng;

    double cost(const Wire& e) const {
        int dx = n[e.b].x + e.bx - n[e.a].x - e.ax, dy = std::abs(n[e.b].y + e.by - n[e.a].y - e.ay);
        if (dx > 0) return std::max(dx, dy) + 0.5 * std::min(dx, dy) + (dy ? 2 : 0) + (dy > dx ? 2 : 0);
        return -dx + dy + 16;                         // 往回走：要绕过两头的元件
    }
    double around(int i) const { double c = 0; for (int k : of[i]) c += weight[k] * cost(w[k]); return c; }
    double around(int i, int j) const { double c = around(i); for (int k : of[j]) if (w[k].a != i && w[k].b != i) c += weight[k] * cost(w[k]); return c; }

    // 这个位置能不能放 i：空的返回 -1，正好只压着一个返回它的编号，出界或压着多个返回 -2
    int hit(int i, int x, int y, int also = -1) const {
        const Node& a = n[i];
        int left = x + a.l - x0, top = y + a.t - y0, right = x + a.r - x0, bottom = y + a.u - y0, who = -1;
        if (left < 0 || top < 0 || right >= W || bottom >= H) return -2;
        for (int v = top; v <= std::min(H - 1, bottom + gy); v++)
            for (int u = left; u <= std::min(W - 1, right + gx); u++) {
                int g = grid[v * W + u];
                if (g < 0 || g == i || g == also) continue;
                if (who >= 0 && who != g) return -2;
                who = g;
            }
        return who;
    }
    void put(int i, int mark) {
        const Node& a = n[i];
        for (int v = std::max(0, a.y + a.t - y0); v <= std::min(H - 1, a.y + a.u - y0 + gy); v++)
            for (int u = std::max(0, a.x + a.l - x0); u <= std::min(W - 1, a.x + a.r - x0 + gx); u++) {
                int& g = grid[v * W + u];
                if (mark < 0 ? g == i : g < 0) g = mark < 0 ? -1 : i;
            }
    }
    int snap(int i, int x) const { return x0 + (int)std::lround((x + n[i].l - x0) / (double)pitch) * pitch - n[i].l; }  // 左边对齐到列

    bool start(const std::vector<int>& order) {       // 按先后从左往右一列列填，得到一个合法的开头
        for (int i : order) {
            bool ok = false;
            for (int c = 0; !ok && c * pitch < W; c++)
                for (int y = y0; !ok && y < y0 + H; y++) {
                    int x = x0 + c * pitch - n[i].l, yy = y - n[i].t;
                    if (hit(i, x, yy) == -1) { n[i].x = x; n[i].y = yy; put(i, 1); ok = true; }
                }
            if (!ok) return false;
        }
        return true;
    }

    void anneal(const std::vector<int>& movable, int steps) {
        std::uniform_real_distribution<double> uni(0, 1);
        double hot = 30, cold = 0.15, total = 0;
        for (size_t k = 0; k < w.size(); k++) total += weight[k] * cost(w[k]);
        double best = total; std::vector<Node> keep = n;
        for (int s = 0; s < steps; s++) {
            double f = s / (double)steps, T = hot * std::pow(cold / hot, f);
            int i = movable[rng() % movable.size()], x, y;
            double r = uni(rng);
            if (r < 0.45 && !of[i].empty()) {          // 挪到和某个邻居对齐的地方
                const Wire& e = w[of[i][rng() % of[i].size()]];
                int step = pitch * (1 + rng() % 2);
                if (e.a == i) { x = n[e.b].x + e.bx - e.ax - step + n[i].l; y = n[e.b].y + e.by - e.ay; }
                else { x = n[e.a].x + e.ax - e.bx + step + n[i].l; y = n[e.a].y + e.ay - e.by; }
                if (rng() % 3 == 0) y += (int)(rng() % 9) - 4;
            } else {
                double reach = std::max(0.06, 1 - f);
                x = n[i].x + (int)((uni(rng) - 0.5) * 2 * W * reach); y = n[i].y + (int)((uni(rng) - 0.5) * 2 * H * reach);
                if (rng() % 4 == 0) x = n[i].x;
            }
            x = snap(i, x);
            if (x == n[i].x && y == n[i].y) continue;
            int j = hit(i, x, y);
            if (j == -2) continue;
            if (j == -1) {
                double old = around(i); int ox = n[i].x, oy = n[i].y;
                n[i].x = x; n[i].y = y;
                double d = around(i) - old;
                n[i].x = ox; n[i].y = oy;
                if (d > 0 && uni(rng) >= std::exp(-d / T)) continue;
                put(i, -1); n[i].x = x; n[i].y = y; put(i, 1); total += d;
            } else {                                   // 和占着那里的元件互换
                if (!n[j].free) continue;
                int ix = n[i].x, iy = n[i].y, jx = n[j].x, jy = n[j].y;
                int nx = jx + n[j].l - n[i].l, ny = jy + n[j].t - n[i].t, mx = ix + n[i].l - n[j].l, my = iy + n[i].t - n[j].t;
                double old = around(i, j);
                put(i, -1); put(j, -1);
                bool ok = hit(i, nx, ny) == -1;
                if (ok) { n[i].x = nx; n[i].y = ny; put(i, 1); ok = hit(j, mx, my) == -1; if (!ok) put(i, -1); }
                if (ok) {
                    n[j].x = mx; n[j].y = my;
                    double d = around(i, j) - old;
                    if (d <= 0 || uni(rng) < std::exp(-d / T)) { put(j, 1); total += d; }
                    else { put(i, -1); ok = false; }
                }
                if (!ok) { n[i].x = ix; n[i].y = iy; n[j].x = jx; n[j].y = jy; put(i, 1); put(j, 1); }
            }
            if (total < best - 1e-6) { best = total; if (f > 0.5) keep = n; }
        }
        double now = 0, was = 0;
        for (size_t k = 0; k < w.size(); k++) now += weight[k] * cost(w[k]);
        std::swap(n, keep);
        for (size_t k = 0; k < w.size(); k++) was += weight[k] * cost(w[k]);
        if (now < was) std::swap(n, keep);
    }
};
}  // namespace

// nodes：每个 7 个数（同 Node）；order：能动的元件按信号先后排好；wires：每根 7 个数。区域是 [x0,x0+W) × [y0,y0+H)。
// gx、gy：元件右边、下边至少空几格。放得下就把新位置写回 nodes，返回总代价；放不下返回 -1。
extern "C" __declspec(dllexport) double place(int count, int* nodes, int movable, const int* order, int m, const int* wires,
                                              int x0, int y0, int W, int H, int gx, int gy, int steps, int seed) {
    Placer p;
    p.x0 = x0; p.y0 = y0; p.W = W; p.H = H; p.gx = gx; p.gy = gy; p.rng.seed(seed);
    p.grid.assign(W * H, -1); p.of.resize(count);
    for (int i = 0; i < count; i++) p.n.push_back({nodes[7*i], nodes[7*i+1], nodes[7*i+2], nodes[7*i+3], nodes[7*i+4], nodes[7*i+5], nodes[7*i+6]});
    std::vector<int> many, sizes;
    for (int k = 0; k < m; k++) {
        const int* e = wires + 7 * k;
        p.w.push_back({e[0], e[1], e[2], e[3], e[4], e[5], e[6]});
        if ((int)many.size() <= e[6]) many.resize(e[6] + 1);
        many[e[6]]++;
        p.of[e[0]].push_back(k); if (e[3] != e[0]) p.of[e[3]].push_back(k);
    }
    for (const Wire& e : p.w) p.weight.push_back(many[e.net] > 1 ? 0.35 + 0.65 / many[e.net] : 1);  // 同一信号的几根线有一段是共用的
    std::vector<int> ord(order, order + movable);
    for (int i : ord) sizes.push_back(p.n[i].r - p.n[i].l + 1);
    std::vector<int> s = sizes; std::sort(s.begin(), s.end());
    for (int i = 0; i < count; i++) if (!p.n[i].free) {  // 固定的元件左边、上边也留空
        Node& a = p.n[i]; Node old = a; a.l -= gx; a.t -= gy; p.put(i, 1); a = old;
    }
    const std::vector<Node> origin = p.n;
    const std::vector<int> bare = p.grid;
    bool ok = false;
    for (int pitch : {s[s.size() * 3 / 4] + gx, s[s.size() / 2] + gx, 2, 1}) {  // 列宽照多数元件定，更宽的占两列；塞不下再收紧
        p.n = origin; p.grid = bare; p.pitch = pitch;
        if ((ok = p.start(ord))) break;
    }
    if (!ok) return -1;
    p.anneal(ord, steps);
    double c = 0;
    for (size_t k = 0; k < p.w.size(); k++) c += p.weight[k] * p.cost(p.w[k]);
    for (int i : ord) { nodes[7*i+4] = p.n[i].x; nodes[7*i+5] = p.n[i].y; }
    return c;
}
