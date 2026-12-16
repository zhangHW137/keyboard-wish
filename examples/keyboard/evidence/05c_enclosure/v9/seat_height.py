"""根据实板厚度重算 v9 底壳托台，只生成独立候选件。用 FreeCAD 自带 Python 执行。

python seat_height.py <v9装配.step> <实板厚度mm> <新目录>
"""
import json
import sys
from pathlib import Path

import FreeCAD as App
import MeshPart
import Part


def tune(step, thickness, dest):
    if not 1.44 <= thickness <= 1.76:
        raise ValueError("只核过标称 1.6 mm 板的 1.44 至 1.76 mm 厚度范围")
    p = json.loads(Path(__file__).with_name("plan_v9.json").read_text(encoding="utf8"))
    sh = Part.Shape()
    sh.read(str(step))
    base, lid = sorted(sh.Solids, key=lambda s: s.BoundBox.ZMin)
    if abs(base.Volume - 43905.2) > .1 or abs(lid.Volume - 27754.3) > .1:
        raise ValueError("输入不是已核过的 v9 两件装配 STEP")
    ox, oy = p["outer"]["pcb_origin"]
    supports = p["supports"]
    pads = [(r, 0) for r in supports["rects"]]
    pads.extend((r, supports["midspan"]["gap"]) for r in supports["midspan"]["rects"])
    delta = round(1.6 - thickness, 5)
    for (x, y, u, v), gap in pads:
        def block(lo, hi):
            return Part.makeBox(u-x, v-y, hi-lo, App.Vector(x+ox, y+oy, lo))

        current = 5.8 - gap
        goal = current + delta
        if delta > 0:
            base = base.fuse(block(current-.15, goal))
        elif delta < 0:
            base = base.cut(block(goal, current+.15))
        top = base.common(block(2.1, 6.2)).BoundBox.ZMax
        assert abs(top + thickness + gap - 7.4) < .0001
    base = base.removeSplitter()
    assert base.isValid() and len(base.Solids) == 1 and base.common(lid).Volume < 1e-6
    board = Part.makeBox(174, 75.2, thickness, App.Vector(ox, oy, 7.4-thickness))
    assert board.common(base).Volume < 1e-6
    # 在每个引脚和固定腿下探测净空。厚度变化只改板底，板面高度不变。
    for q in p["below_pts"]:
        if q["d"].startswith("SW"):
            rod = Part.makeCylinder(q["r"], 6.0, App.Vector(q["x"]+ox, q["y"]+oy, 0))
            floor = base.common(rod).BoundBox.ZMax
            assert board.BoundBox.ZMax - 3.30 - floor >= 2.0
    mesh = MeshPart.meshFromShape(Shape=base, LinearDeflection=.025,
                                  AngularDeflection=.12, Relative=False)
    assert mesh.isSolid() and not mesh.hasSelfIntersections() and not mesh.hasNonManifolds()
    dest.mkdir(parents=True, exist_ok=False)
    name = f"KWB_v9_base_for_{thickness:.4f}mm"
    base.exportStep(str(dest / (name + ".step")))
    mesh.write(str(dest / (name + ".stl")))
    print(name, "四个板托顶", round(5.8 + delta, 4), "中部限位顶", round(5.6 + delta, 4))


if __name__ == "__main__":
    tune(Path(sys.argv[1]), float(sys.argv[2]), Path(sys.argv[3]))
