// 图灵完备自动布线：少拐弯；穿过别的线可以，但尽量不和别的线重叠着走。
// neat：同一信号的线合成一根主干再分叉，并和旁边的线、元件隔开。1 只走横竖；2 长线走横竖，拐角和错开几行的短接走 45° 斜线。
// 全部布完后逐根拆掉重布几遍，让先布的线也能给后布的让路。
// g++ -shared -O2 -static -Wall -o native/route3.dll native/route.cpp
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <queue>
#include <vector>

namespace {
const int DX[8] = {1, 1, 0, -1, -1, -1, 0, 1}, DY[8] = {0, 1, 1, 1, 0, -1, -1, -1};
struct Use { int net, axis, count; };               // 这一格上有哪个网、沿哪个轴走、几根
struct Item { int f, cost, state; bool operator<(const Item& o) const { return f > o.f || (f == o.f && cost < o.cost); } };

struct Router {
    int n;                                          // 画布是 n x n 格
    const uint8_t* block;                           // 1 元件，2 引脚（只有终点那个能进）
    std::vector<std::vector<Use>> used;
    std::vector<int> best, came, stamp;
    int now = 0;
    int neat = 0;
    explicit Router(int n, const uint8_t* b) : n(n), block(b), used(n * n), best(n * n * 9), came(n * n * 9), stamp(n * n * 9) {}

    void mark(const std::vector<int>& path, int net, int add) {
        for (size_t i = 0; i < path.size(); i++)
            for (int side = 0; side < 2; side++) {  // 进来和出去两个方向都记
                size_t a = side ? i : i - 1;
                if ((!side && !i) || a + 1 >= path.size()) continue;
                int dx = path[a + 1] % n - path[a] % n, dy = path[a + 1] / n - path[a] / n, axis = 0;
                for (int d = 0; d < 8; d++) if (DX[d] == dx && DY[d] == dy) axis = d % 4;
                auto& u = used[path[i]];
                auto it = std::find_if(u.begin(), u.end(), [&](const Use& x) { return x.net == net && x.axis == axis; });
                if (it == u.end()) { if (add > 0) u.push_back({net, axis, 1}); }
                else if ((it->count += add) <= 0) u.erase(it);
            }
    }

    int crossing(int cell, int net, int axis) const {
        int c = 0;
        for (const Use& x : used[cell]) if (x.net != net) c += x.axis == axis ? 45 : 12;
        return c;
    }

    bool shared(int cell, int net, int axis) const {
        for (const Use& x : used[cell]) if (x.net == net && x.axis == axis) return true;
        return false;
    }

    int crowd(int x, int y, int net, int i) const {  // 两侧紧挨着别的线或元件
        int c = 0;
        for (int s = 2; s <= 6; s += 4) {
            int u = x + DX[(i + s) % 8], v = y + DY[(i + s) % 8];
            if (u < 0 || v < 0 || u >= n || v >= n) continue;
            if (block[v * n + u]) { c += 4; continue; }
            for (const Use& o : used[v * n + u]) if (o.net != net && o.axis == i % 4) { c += 5; break; }
        }
        return c;
    }

    bool find(int s, int g, int net, std::vector<int>& path) {
        now++;
        std::priority_queue<Item> heap;
        int gx = g % n, gy = g / n;
        auto left = [&](int p) { int a = std::abs(p % n - gx), b = std::abs(p / n - gy); return neat ? 6 * (a + b) : 10 * std::max(a, b) + 4 * std::min(a, b); };
        auto put = [&](int state, int cost, int from) {
            if (stamp[state] == now && best[state] <= cost) return;
            stamp[state] = now; best[state] = cost; came[state] = from;
            heap.push({cost + left(state / 9), cost, state});
        };
        put(s * 9 + 8, 0, -1);
        while (!heap.empty()) {
            Item it = heap.top(); heap.pop();
            if (best[it.state] != it.cost) continue;
            int p = it.state / 9, d = it.state % 9, x = p % n, y = p / n;
            if (p == g) {
                path.clear();
                for (int k = it.state; k >= 0; k = came[k]) path.push_back(k / 9);
                std::reverse(path.begin(), path.end());
                return true;
            }
            for (int i = 0; i < 8; i += neat == 1 ? 2 : 1) {
                int u = x + DX[i], v = y + DY[i];
                if (u < 0 || v < 0 || u >= n || v >= n) continue;
                int q = v * n + u, step = i % 2 ? (neat ? 24 : 14) : 10;
                if (block[q] && q != g) continue;
                if (d < 8 && i != d) {
                    int turn = std::min((i - d + 8) % 8, (d - i + 8) % 8);
                    if (turn > 2) continue;
                    step += neat == 2 ? (turn == 1 ? 8 : 34) : (neat ? 14 : 6) * turn;
                }
                if (neat) {
                    if (shared(q, net, i % 4)) step -= 4;
                    else if (q != g) step += crowd(u, v, net, i);
                }
                put(q * 9 + i, it.cost + step + crossing(q, net, i % 4), it.state);
            }
        }
        return false;
    }
};
}  // namespace

// wires：每根 5 个数（起点 x y、终点 x y、网号），坐标从 0 开始。out：依次写 每根的格数、各格编号。
// 返回写了多少个数；-k 表示第 k 根（从 1 数）不通；0 表示 out 不够大。
extern "C" __declspec(dllexport) int route(int n, const uint8_t* block, int count, const int* wires, int passes, double seconds, int* out, int room, int neat) {
    Router r(n, block);
    r.neat = neat;
    std::vector<std::vector<int>> paths(count);
    auto end = std::chrono::steady_clock::now() + std::chrono::duration<double>(seconds);
    for (int pass = 0; pass < passes; pass++)
        for (int k = 0; k < count; k++) {
            if (pass && std::chrono::steady_clock::now() > end) break;  // 第一遍一定布完，后面几遍有时间才做
            const int* w = wires + 5 * k;
            std::vector<int> path;
            if (pass) r.mark(paths[k], w[4], -1);
            if (!r.find(w[1] * n + w[0], w[3] * n + w[2], w[4], path)) return -(k + 1);
            r.mark(path, w[4], 1);
            paths[k] = path;
        }
    int at = 0;
    for (auto& p : paths) {
        if (at + 1 + (int)p.size() > room) return 0;
        out[at++] = (int)p.size();
        for (int c : p) out[at++] = c;
    }
    return at;
}
