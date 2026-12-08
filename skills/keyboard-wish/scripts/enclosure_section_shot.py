# -*- coding: utf-8 -*-
# 板下净空间剖面近景：只切左端 46 mm（含左壁、左挡块、左板托、板左边缘），正视正交，画幅按比例铺满。
import json, time
import FreeCAD as App, Part
import FreeCADGui as Gui
V = App.Vector
E = r"D:/dianzi/嘉立创大赛/examples/keyboard/evidence/05c_enclosure/v4/"
OUT = r"Z:/03.3D打印文件/会计键盘外壳/大赛v4/v4_板下净空间剖面_左端近景.png"
p = json.load(open(E + "plan_v4.json", encoding="utf-8"))
b = json.load(open(E + "build_out.json", encoding="utf-8"))
z = p["z"]; po = p["outer"]["pcb_origin"]; s12 = b["results"]["_S12"]
doc = App.getDocument("KWB_Enclosure_v4")
base = doc.getObject("KWB_Base") or [o for o in doc.Objects if "Base" in o.Name][0]
lid = doc.getObject("KWB_Lid") or [o for o in doc.Objects if "Lid" in o.Name][0]
zb = z["pcb_bottom"] + z["eda_to_case"]; zt = zb + p["board"]["thickness_total"]
pcb = Part.makeBox(p["board"]["size"][0], p["board"]["size"][1], p["board"]["thickness_total"], V(po[0], po[1], zb - 0.2))
# 切片：左端 x∈[0,46]，y 取左挡块所在 y（27.60，v3 剖面同位，可对比）
yc = 27.60; t = 2.0
sl = Part.makeBox(52, t, 40, V(0, yc - t / 2, -2))
tmp = App.newDocument("KWB_SectionShot2")
def cut(name, shp, color):
    o = tmp.addObject("Part::Feature", name); o.Shape = shp.common(sl)
    o.ViewObject.ShapeColor = color; return o
cut("sec_base", base.Shape, (0.72, 0.72, 0.74))
cut("sec_pcb", pcb, (0.15, 0.45, 0.20))
cut("sec_lid", lid.Shape, (0.90, 0.75, 0.35))
# z 链参考线（红色细线，从 x=48 到 60，每条一个高度）
fit = 0.2
seat_bot = round(zb - fit, 3); seat_top = round(seat_bot + p["board"]["thickness_total"], 3)
assert abs(seat_top - p["stops"]["z"]["seated_board_top"]) < 1e-6, (seat_top, p["stops"]["z"])
lines = {"floor_top": z["case_floor_t"], "seated_board_bottom": seat_bot, "seated_board_top": seat_top, "bar_bottom": s12["bar_z"][0], "base_h": b["results"]["_S3"]["lid_body_z_at_corner_col"][0], "total_h": b["results"]["_S3"]["lid_body_z_at_corner_col"][1]}
for k, zz in lines.items():
    tmp.addObject("Part::Feature", "ref_" + k).Shape = Part.makeLine(V(53, yc, zz), V(72, yc, zz))
tmp.recompute()
for o in tmp.Objects:
    if o.Name.startswith("ref_"): o.ViewObject.LineColor = (1.0, 0.1, 0.1); o.ViewObject.LineWidth = 3.0
App.setActiveDocument(tmp.Name); Gui.updateGui()
v = Gui.getDocument(tmp.Name).ActiveView
v.setCameraType("Orthographic"); v.viewFront(); Gui.updateGui(); time.sleep(0.6); v.fitAll(); Gui.updateGui(); time.sleep(0.6)
v.saveImage(OUT, 1600, 1000, "White"); Gui.updateGui()
App.closeDocument(tmp.Name)
json.dump({"png": OUT, "slice_x": [0, 52], "slice_y": yc, "slice_t": t, "ref_lines": lines}, open(E + "section_shot_left.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("shot saved", OUT, lines)
