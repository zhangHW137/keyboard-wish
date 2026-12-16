"""用 FreeCAD 直接量 STEP。独立于规划器的器件位置和尺寸，从 PCB / 外壳两个文件回读。"""
import json,sys,math
from pathlib import Path
import FreeCAD as App
import Part

V=App.Vector
wd=Path(sys.argv[1])
def read(f):
    s=Part.Shape()
    s.read(str(f))
    return s

def box(x0,y0,x1,y1,z0,z1):
    return Part.makeBox(x1-x0,y1-y0,z1-z0,V(x0,y0,z0))

def vol(a,b):
    return round(a.common(b).Volume,6)

def stats(s):
    b=s.BoundBox
    return [round(u,4) for u in (b.XMin,b.YMin,b.XMax,b.YMax,b.ZMin,b.ZMax)]

base,lid=sorted(read(wd/'model/KWB_v9_Enclosure.step').Solids,key=lambda s:s.BoundBox.ZMin)
pcb=read(wd/'eda/PCB_359ad539.step')
assert len(pcb.Solids)==297
board=max(pcb.Solids,key=lambda s:s.Volume).BoundBox
pcb.translate(V(96.60-board.Center.x,39.8-board.Center.y,5.80-board.ZMin))
results={}
assert base.isValid() and lid.isValid()
assert vol(base,lid)==0
results['base_lid_bbox']=[stats(base),stats(lid)]
# ±0.2 两轴同时偏移的屏最大包络，背框垫高 0.50，另留 0.10 抬升。
screen=box(143.6-15.085-.2,49.515-18.765-.2,143.6+15.085+.2,49.515+18.765+.2,7.4,7.4+.6+1.66)
fold=box(132.9,49.515-18.765-.2-.80,154.3,31.30,7.4,7.4+.6+1.66)
aa=box(143.6-13.985-.2,34.60-.2,143.6+13.985+.2,67.23+.2,8,13)
# 屏面到上方的视锥。以四边平移量包络所有方位，额外取安装偏差 0.2 mm。
def sight(angle):
    wires=[]
    for h in [9.26,12.41]:
        r=(h-9.26)*math.tan(math.radians(angle))+.2
        x,y,u,v=143.6-13.985-r,34.6-r,143.6+13.985+r,67.23+r
        wires.append(Part.makePolygon([V(a,b,h) for a,b in [(x,y),(u,y),(u,v),(x,v),(x,y)]]))
    return Part.makeLoft(wires,True,True)
results['lcd_hit_mm3']={k:vol(lid,s) for k,s in [('screen',screen),('fold',fold),('aa',aa),('angle30',sight(30)),('angle45',sight(45))]}
print('LCD',results['lcd_hit_mm3'])
# 壳与 PCB 移动有差别，USB 护套最前沿取实际 J1 最外伸点，并多包含 0.20 的向内偏移。
usb=[s for s in pcb.Solids if 163<s.BoundBox.XMin<174 and s.BoundBox.YMax>77.7]
print('USB', [stats(s) for s in usb][:4])
mouth=max(s.BoundBox.YMax for s in usb)
results['usb_nose_y']=round(mouth,4)
assert 78<mouth<78.5
results['usb_hit_mm3']={}
for w,h in [(10,5),(12.35,6.5),(13.4,6.5)]:
    env=box(169.60-w/2-.2,mouth-.2,169.60+w/2+.2,88,9.03-h/2-.1,9.03+h/2+.1)
    results['usb_hit_mm3'][str(w)]=[vol(s,env) for s in (base,lid)]
print('USB',results['usb_hit_mm3'])
# 老底壳和新顶盖试配。用独立实物文件，不使用本版规划中的挡块参数。
if len(sys.argv)>2:
    old=min(read(sys.argv[2]).Solids,key=lambda s:s.BoundBox.ZMin)
    results['old_base_hit_lid_pcb_mm3']=[vol(old,lid),vol(old,pcb)]
    assert results['old_base_hit_lid_pcb_mm3']==[0,0]
    print('old base',results['old_base_hit_lid_pcb_mm3'])
# 五处沉孔、螺钉通过孔和自攻导孔，分别在 z=12、10、6 检查内壁及孔轴。
results['screw_bores']=[]
for obj,z,d,n in [(base,6,1.7,5),(lid,10,2.2,5),(lid,12,4.2,5)]:
    sec=obj.section(Part.makePlane(200,90,V(-1,-1,z)))
    circles=set()
    for e in sec.Edges:
        c=e.Curve
        if isinstance(c,Part.Circle) and abs(c.Radius*2-d)<.002:
            circles.add((round(c.Center.x,3),round(c.Center.y,3)))
    assert len(circles)==n,(d,circles)
    results['screw_bores'].append(dict(d=d,z=z,centers=sorted(circles)))
assert len({str(r['centers']) for r in results['screw_bores']})==1
print('screws',results['screw_bores'][0])
# 轴位 SW30 局部厚度敏感性。其余器件不动，单测轴相对顶盖的最坏情况。
mx=[s for s in pcb.Solids if 10<s.BoundBox.XMin and s.BoundBox.XMax<27 and 3<s.BoundBox.YMin and s.BoundBox.YMax<20 and s.BoundBox.ZMax>10.5]
print('switch',len(mx),[stats(s) for s in mx][:5])
assert mx
part=lid.common(box(9.5,2,27.5,20.5,9,13))
results['SW30_sweep']=[]
for t in (1.44,1.54,1.58,1.60,1.62,1.65,1.694,1.76):
    test=Part.makeCompound(mx).copy()
    test.translate(V(0,0,t-1.6))
    hit=part.common(test)
    # 重叠薄于 0.05 也可能是整片轴肩。直接量超出孔壁附近 ±7.25 的体积。
    shoulder = hit.cut(box(18.615-7.25,11.215-7.25,18.615+7.25,11.215+7.25,9,13))
    results['SW30_sweep'].append(dict(t=t,hit=round(hit.Volume,5),shoulder_outside=round(shoulder.Volume,5)))
print('sweep',results['SW30_sweep'])
(wd/'extra.json').write_text(json.dumps(results,indent=1),encoding='utf8')
assert all(not results['lcd_hit_mm3'][k] for k in ('screen','fold','aa','angle30'))
assert results['lcd_hit_mm3']['angle45']>0 and all(results['usb_hit_mm3'][s]==[0,0] for s in ['10','12.35'])
assert sum(results['usb_hit_mm3']['13.4'])>0
assert results['SW30_sweep'][3]['shoulder_outside']==0 and results['SW30_sweep'][2]['shoulder_outside']>0
print('EXTRA PASS')
