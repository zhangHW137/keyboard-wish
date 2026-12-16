"""ECR-011 双层板 359ad539 专用。仓库根目录运行。EDA 副本只读回的机械参数见 inputs.json。"""
from pathlib import Path
import hashlib
import json
import math
import re
import sys
import zipfile

HERE = Path(__file__).resolve().parent
KB = HERE.parents[2]
sys.path.insert(0, str(KB.parents[1] / "skills/keyboard-wish/scripts"))
import enclosure_plan as ep


def md5(path):
    return hashlib.md5(path.read_bytes()).hexdigest()


def check_inputs():
    fab = KB / "fab"
    m = ep.load(fab / "MANIFEST_v4.json")
    pcb = md5(KB / "project/pcb/PCB1.epcb2")
    data = ep.load(HERE / "inputs.json")
    assert pcb == m["pcb_fingerprint"] == data["source_md5"] == "359ad53997605155e89ed9f77f4cd3aa"
    for item in m["files"].values():
        assert md5(fab / item["name"]) == item["md5"]
    with zipfile.ZipFile(fab / m["files"]["Gerber"]["name"]) as z:
        gko = z.read("Gerber_BoardOutlineLayer.GKO").decode()
        assert "%FSLAX45Y45*%" in gko and "%MOMM*%" in gko
        outline = [[int(x)/1e5, int(y)/1e5] for x,y in re.findall(r"G01X(\d+)Y(\d+)D0[12]", gko)]
        assert outline == [[0,0],[0,75.2],[174,75.2],[174,0],[154.039,0],[154.039,6],[139.039,6],[139.039,0],[0,0]]
        drill = z.read("Drill_PTH_Through_Via.DRL").decode()
        holes = [(float(x),float(y)) for x,y in re.findall(r"X([\d.]+)Y([\d.]+)",drill)]
        assert len(holes) == len(data["vias"]) == 94
        for v in data["vias"]:
            xy = (v["x"]*ep.MIL,v["y"]*ep.MIL)
            near = min(holes,key=lambda p:math.dist(xy,p))
            assert math.dist(xy,near) < .002
            holes.remove(near)
    return data, outline


def validate(p, vias):
    assert not p["issues"] and p["n_keys"]==24
    assert p["plate"]["seated_plate_to_board_mm"] == 5.00
    assert len(p["mount"]["screws"])==5
    assert p["clamps"]["n"]==3 and len(p["stops"]["items"])==6
    assert p["usb_boot_relief"]["width"]==13
    assert p["usb_boot_relief"]["lid_pocket"]["roof_left"]>=1.4
    assert min(p["plate"]["key_plate_top_case"]-r["floor_z"] for r in p["relief_zones"])>=1.4999
    assert p["lcd"]["window"][0] > p["keyfield_cap"][2]+p["lcd"]["chamfer"]["expand"]
    # 板上、板下的受力区均用真实缺口、通孔、过孔外径复核。含板在外壳内 ±0.2 的平移余量。
    holes = [(v["x"]*ep.MIL,v["y"]*ep.MIL,v["dia"]*ep.MIL/2) for v in vias]
    holes += [(q["x"],q["y"],q["r"]) for q in p["below_pts"]]
    keepout = [139.039,0,154.039,6]
    rects = p["supports"]["rects"] + p["supports"]["midspan"]["rects"]
    for i,rect in enumerate(rects + [it["rect"] for it in p["clamps"]["items"]]):
        x,y,u,v = rect
        outer = [x-.2,y-.2,u+.2,v+.2]
        assert not ep.overlap2d(outer,keepout), ("缺口",rect)
        assert not ep.overlap2d(outer,[154.039,0,172.31,7]), ("天线区",rect)
        assert x>=.2 and y>=.2 and u<=173.8 and v<=75
        gap = min(math.hypot(max(x-a,0,a-u),max(y-b,0,b-v))-r for a,b,r in holes)
        assert gap > (1.0 if i < len(rects) else .28), ("孔",rect,gap)
        if i>=len(rects):
            for c in p["top_obstacles"]:
                assert not ep.overlap2d(outer,c["rect"]), (rect,c)
        print("支承" if i<len(rects) else "压条",rect,"距孔边界",round(gap,3))


def generate():
    data,outline=check_inputs()
    ms=ep.load(ep.DATA)
    ms["pcb"]["thickness_total_mm"]=1.600
    # 先用旧规划器计算 5.00 mm 轴肩高度。再把外框降到同一平面，保留底壳壁高和卡扣工作厚。
    ms["mx_switch"]["keyfield_drop_mm"]=ms["fdm"]["fit_clearance_mm"]
    ms["usbc_16p"]["plug_boot_relief"]["y_start_from_board_back_mm"]=.40
    dims=[max(axis) for axis in zip(*outline)]
    p,issues=ep.plan(dict(board_mil=[d/ep.MIL for d in dims]),ep.comps_index(data["comps"]),ms,
                    inputs=dict(place="fab/KWB_2L_v4_Gerber.zip:GKO",comps="inputs.json"),
                    bodies_doc=ep.load(ep.BODIES),via_list=data["vias"])
    assert not issues, issues
    p["inputs"].update(pcb_md5=data["source_md5"],n_vias=len(data["vias"]),outline=outline)
    p["board"]["_thickness_note"]="双层 STEP 原始板体 1.600，首件按成品板厚和实际板托高度复测。"
    p["note"]="v9 试装，尺寸 mm。零件坐标为外壳坐标。板上位置加 pcb_origin，Z 以坐实顶面 7.400 为准。"
    z,plate=p["z"],p["plate"]
    top=plate["key_plate_top_case"]
    hb=z["base_height"]
    plate.update(keyfield_drop=0.0,flat_seated=True, keyfield_drop_rect=None,keyfield_drop_rect_case=None)
    z.update(top_cover_total=round(top-hb,3),top_cover_relief_depth=round(top-hb-plate["ledge"],3),
             seated_top_case=p["clamps"]["z"]["seated_board_top_case"],switch_travel=3.7)
    assert (top,hb,z["seated_top_case"])==(12.4,9.3,7.4)
    lp=p["usb_boot_relief"]["lid_pocket"]
    lp["roof_left"]=round(top-lp["z_top_case"],3)
    # 不把输入 PCB 当矩形。前压条止于板框凹口之前，右压条让出加宽后的 U1 凹槽。
    ox,oy=p["outer"]["pcb_origin"]
    cl=p["clamps"]
    cl.pop("bands")
    for it in cl["items"]:
        r=it["rect"]
        if it["edge"]=="front":
            r[2]=round(min(outline[5][0],outline[6][0])-.6,3)
        if it["edge"]=="right":
            r[1]=30.3
        if it["edge"]=="back":
            r[2]=153.7  # 避开 J1 的金属壳长孔
        it["rect_case"]=[round(a+b,3) for a,b in zip(r,(ox,oy,ox,oy))]
        it["len"]=round(max(r[2]-r[0],r[3]-r[1]),3)
        assert it["len"]>=cl["min_len"]
    ep.check_clamps(cl["items"],p["pcb_rect"],2,issues)
    # 四个主托，右前移出天线区。中间两台下沉 0.20 mm，作为按压时的限位。
    s=p["supports"]
    s["rects"][1]=[162,7.6,167,12.6]
    s.pop("size")
    s["midspan"]=dict(rects=[[73,16,78,21],[73,54,78,59]],gap=.20)
    # 屏框两侧导向，沿用角部凸台构造工具。净宽 30.90，不接触玻璃。折弯朝 -Y。
    lcd=p["lcd"]
    xmid=round((lcd["body"][0]+lcd["body"][2])/2,3)
    lcd["window"]=[xmid-16,28.14,xmid+16,66.49]
    lcd["fit"]=None
    lcd["aa"]=[round(xmid-13.985,3),32.4,round(xmid+13.985,3),65.03]
    lcd["chamfer"]=dict(expand=1.2,z_from=11.2,z_to=top)
    lcd["hooks"]=dict(size_xy=7.5,inset_wall=.05,protrude=.50,z_bot=8.0,z_top=10.0,
                      role="侧向导向，不承担向上限位。须另在背框固定。")
    lcd["fpc"].pop("bend_h_max")
    lcd["fpc"].update(projection_y_max=.8,source="ZJY169T-IG01 Rev.A p.5 背面折弯图")
    lcd["mounting"]=dict(center_eda=[xmid,47.315],width=30.07,height=37.43,tol=.1,spacer=.50)
    p["mount"]["forbid"]["lcd_window"]=[round(a+b,3) for a,b in zip(lcd["window"],(ox,oy,ox,oy))]
    # U1、U2 扩出 0.50 的侧间隙。U1 顶面按板顶 7.4 + 3.25 + 0.25。U2 同时覆盖库模型高 1.95。
    assert [r["part"] for r in p["relief_zones"]]==["U1","U2"]
    for r in p["relief_zones"]:
        r["rect"]=[round(a+b,3) for a,b in zip(r["rect"],(-.5,-.5,.5,.5))]
        r["floor_z"]={"U1":10.9,"U2":9.7}[r["part"]]
        r["depth"]=round(r["floor_z"]-hb,3)
    p["relief_zones"].insert(0,dict(part="LCD1_FPC",rect=[131.6,28.6,155.6,30.55],floor_z=9.9,depth=.6))
    z["relief_zones"]=[dict(part=r["part"],depth=r["depth"],floor_eda=round(r["floor_z"]-7.4,3),
        rect=[round(a-b,3) for a,b in zip(r["rect"],(ox,oy,ox,oy))]) for r in p["relief_zones"]]
    validate(p,data["vias"])
    return p


if __name__=="__main__":
    dst=Path(sys.argv[1]) if len(sys.argv)>1 else HERE/"plan_v9.json"
    dst.write_text(json.dumps(generate(),ensure_ascii=False,indent=1),encoding="utf8")
    print("PLAN PASS",dst)
