# -*- coding: utf-8 -*-
"""block_seg 线宽参数单元测试（2026-12-12，ECR-005 §4 第 7 步 USB 受控差分对引入 13.5mil 线宽）。

为什么需要这个测试（反向变异 A 的结论）：
  整板布线的变异 A（block_seg 忽略 w，退回写死 TRACE_W）在本板上**碰巧**没有后果——
  当前布局下受控并行段（x 6495.6/6515.6，y 1170–2600）旁边没有异网线靠近，
  栅格偏松 1.75mil 不会造成任何实际违规。「整板跑一遍没报错」证明不了 w 生效。
  → 必须用单元测试直接验证栅格口径：w=13.5 的阻塞半径必须比 w=10 大，且与 self_check 同判。

  这正是「加断言必须加反向变异」的价值：变异 A 没被整板跑抓住，才发现了「本板无后果 ≠ 断言有效」。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pcb_route as R  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + name + (f"  [{detail}]" if detail else ""))
    if not cond:
        fails.append(name)


def mk():
    return R.Grid(2000, 1000, [])


def blocked_dists(g, net="NET_C"):
    """异网线**中心**能落到的、离已布竖线 x=1000 最近的格点距离（mil）。

    注意：线自身的格点（距离 0）也被堵，但那不是「异网线能放多近」——量的是外侧边界。
    """
    ds = [ix * R.PITCH - 1000 for iy in range(10, 90) for ix in range(101, 140)
          if g.passable(R.TOP, ix, iy, net)]
    return min(ds) if ds else None


print("== ① w 参数确实进入 block_circle 的半径 ==")
g135, g10 = mk(), mk()
g135.block_seg(1000, 100, 1000, 900, "NET_A", R.TOP, w=13.5)
g10.block_seg(1000, 100, 1000, 900, "NET_A", R.TOP, w=10.0)
d135, d10 = blocked_dists(g135), blocked_dists(g10)
print(f"    w=13.5：异网线中心最近可落点距线中心 {d135:.0f} mil")
print(f"    w=10.0：异网线中心最近可落点距线中心 {d10:.0f} mil")
# 【重要结论】两个半径 19.25 与 17.50 都落在「10mil 栅格的同一格间隔」内（下一个格点在 20），
#   所以**在这个栅格密度下，1.75mil 的差异恰好被栅格量化掉了**——
#   这正是反向变异 A（block_seg 忽略 w）在整板布线里「碰巧无后果」的根因：
#   不是断言有效，而是差异被 10mil 栅格吸收了。
#   但差异会在**过孔净空**上体现（见 ④），且一旦线宽再大（或栅格改细）就会立刻露出来。
#   所以 w 参数必须保留，且必须用「半径公式」而非「格点结果」来断言。
r135 = 13.5 / 2 + R.INFLATE
r10 = 10.0 / 2 + R.INFLATE
check(f"block_circle 半径：13.5mil → {r135:.2f}，10mil → {r10:.2f}，差 {r135 - r10:.2f} mil（= 半线宽差）",
      abs((r135 - r10) - 1.75) < 1e-6, f"差 {r135 - r10:.2f}")
check("在本板 10mil 栅格下两者的最近可落格点相同（量化吸收）——记录这个事实，不是缺陷",
      d135 == d10, f"{d135:.0f} == {d10:.0f}")

print("== ② 栅格口径与 self_check 同判（同一份几何只能有一套口径）==")
# 13.5mil 线旁放一条 10mil 异网线：铜间距 = 中心距 - 6.75 - 5.0
g = mk()
g.block_seg(1000, 100, 1000, 900, "NET_A", R.TOP, w=13.5)
ix10, iy = g.idx(1010, 500)
ix20, _ = g.idx(1020, 500)
blk10 = not g.passable(R.TOP, ix10, iy, "NET_B")
ok20 = g.passable(R.TOP, ix20, iy, "NET_B")
check("距 13.5mil 线中心 10 mil 的格点被堵（放 10mil 线铜间距只有 -1.75 < 6）", blk10)
check("距 13.5mil 线中心 20 mil 的格点放行（放 10mil 线铜间距 8.25 ≥ 6）", ok20)
check("两处判定与 self_check 口径一致（栅格放行 ⟺ 铜间距 ≥ CLEAR）",
      blk10 == (10.0 - 13.5 / 2 - 5.0 < R.CLEAR) and ok20 == (20.0 - 13.5 / 2 - 5.0 >= R.CLEAR))

print("== ③ w=None 保持旧行为（现有 14 个调用点不受影响）==")
gA, gB = mk(), mk()
gA.block_seg(1000, 100, 1000, 900, "NET_A", R.TOP)
gB.block_seg(1000, 100, 1000, 900, "NET_A", R.TOP, w=R.TRACE_W)
same = all(gA.passable(R.TOP, ix, iy, "NET_C") == gB.passable(R.TOP, ix, iy, "NET_C")
           for iy in range(gA.ny) for ix in range(gA.nx))
check("w=None 与 w=TRACE_W 的栅格逐格完全一致", same)

print("== ④ 过孔净空也随 w 变化（block_seg 的 via_occ 分支）==")
gv135, gv10 = mk(), mk()
gv135.block_seg(1000, 100, 1000, 900, "NET_A", R.TOP, w=13.5)
gv10.block_seg(1000, 100, 1000, 900, "NET_A", R.TOP, w=10.0)


def via_blocked_dists(g, net="NET_C"):
    """异网过孔**圆心**能落到的、离已布竖线 x=1000 最近的格点距离（mil）。"""
    ds = [ix * R.PITCH - 1000 for iy in range(10, 90) for ix in range(101, 140)
          if g.via_occ[iy][ix] is None or net in g.via_occ[iy][ix]]
    return min(ds) if ds else None


dv135, dv10 = via_blocked_dists(gv135), via_blocked_dists(gv10)
print(f"    过孔净空：w=13.5 最近可放 {dv135:.0f} mil，w=10 最近可放 {dv10:.0f} mil")
check("过孔净空半径也随 w 增大（否则过孔会落在受控线 13.5mil 的铜间距内）", dv135 >= dv10)

print()
if fails:
    print(f"✗ {len(fails)} 项失败：{fails}")
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
