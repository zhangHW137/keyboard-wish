"""生成首件与整壳打印网格。交付 STL 和无切片参数的 3MF，校验切面和对应钻孔。"""
import csv,json,math,re,sys,zipfile,shutil
from pathlib import Path
import numpy as np
import trimesh as tm

wd=Path(sys.argv[1])
out=Path(sys.argv[2])
ev=Path(__file__).parent
p=json.loads((ev/'plan_v9.json').read_text(encoding='utf8'))
trial=out/'01_试装小样'
full=out/'02_整壳打印'
cad=out/'03_装配CAD'
audit=out/'04_检查记录'
for d in [trial,full,cad,audit]:
    d.mkdir(parents=True,exist_ok=True)
for ext in ('FCStd','step'):
    shutil.copy2(wd/'model'/('KWB_v9_Enclosure.'+ext),cad)
def valid(s):
    assert s.is_volume and s.is_watertight and s.body_count==1 and s.is_winding_consistent
    assert np.isfinite(s.vertices).all()
    assert abs(s.bounds[0,2])<1e-4

def plate(folder,name,parts):
    scene=tm.Scene()
    items={}
    for file,label,x,y in parts:
        s=tm.load(file)
        if 'Lid' in file.stem:
            s.apply_transform(np.diag([1,-1,-1,1]))
        s.apply_translation(-s.bounds[0])
        valid(s)
        target=folder/(label+'.stl')
        s.export(target)
        r=tm.load(target)
        valid(r)
        assert np.allclose(s.extents,r.extents,atol=1e-4)
        r.apply_translation([x,y,0])
        items[file.stem]=dict(mm=r.extents.round(3).tolist(),mm3=round(r.volume,2),triangles=len(r.faces))
        scene.add_geometry(r,node_name=file.stem,geom_name=file.stem)
    path=folder/(name+'.3mf')
    scene.export(path)
    reread=tm.load_scene(path).dump()
    assert len(reread)==len(parts)
    for i,a in enumerate(reread):
        valid(a)
        assert np.all(a.bounds[0,:2]>20) and np.all(a.bounds[1,:2]<236)
        for b in reread[:i]:
            assert np.max(np.maximum(a.bounds[0,:2]-b.bounds[1,:2],b.bounds[0,:2]-a.bounds[1,:2]))>=4
    return items

model=wd/'model'
coupons=wd/'samples'
info=plate(full,'整壳_两件排好_纯模型',[
    (model/'KWB_v9_Base.stl','底壳_外底朝下',31.4,41.4),
    (model/'KWB_v9_Lid.stl','顶盖_外表面朝下',31.4,134.0)])
info.update(plate(trial,'小样_五件排好_纯模型',[
    (coupons/'A_Lid.stl','A_四键_顶盖',54,113),
    (coupons/'A_Base.stl','A_四键_底壳',108,113),
    (coupons/'B_Lid.stl','B_USB_顶盖',70,91),
    (coupons/'B_Base.stl','B_USB_底壳',111,91),
    (coupons/'C_Lid.stl','C_屏窗_顶盖',162,102)]))
(audit/'打印网格.json').write_text(json.dumps(info,indent=1),encoding='utf8')
# 从厂包直接读取直径约4mm的非金属化孔。成品顶盖已经翻面，先将切面坐标反变换。
with zipfile.ZipFile('examples/keyboard/fab/KWB_2L_v4_Gerber.zip') as z:
    txt=z.read('Drill_NPTH_Through.DRL').decode()
tools=dict(re.findall(r'^(T\d+)C([\d.]+)',txt,re.M))
centers=[]
for line in txt.splitlines():
    if line in tools:
        dia=float(tools[line])
    if line.startswith('X') and abs(dia-4)<.01:
        centers.append([float(n) for n in re.findall(r'[\d.]+',line)])
mesh=tm.load(full/'顶盖_外表面朝下.stl')
def mouths(depth,dim):
    section=mesh.section(plane_normal=[0,0,1],plane_origin=[0,0,depth])
    loops=[]
    for pts in section.discrete:
        sz=np.ptp(pts,axis=0)[:2]
        if np.max(abs(sz-dim))<.002:
            x,y=(pts.min(axis=0)+pts.max(axis=0))[:2]/2
            loops.append((x-9.6,80.6-y-2.2,*sz))
    return loops
outer=mouths(.05,14.10)
clips=mouths(1.498,14.10)
reliefs=mouths(1.502,15.00)
assert len(outer)==len(clips)==len(reliefs)==len(centers)==24
rows=[]
for d,xy in sorted(p["key_axes"].items()):
    matches=[]
    for group in (centers,outer,clips,reliefs):
        h=min(group,key=lambda t:math.dist(t[:2],xy))
        group.remove(h)
        assert math.dist(xy,h[:2])<.002
        matches.append(h)
    (x,y),(u,v,a,b),clip,rel=matches
    rows.append([d,x,y,u,v,math.hypot(x-u,y-v),a,b,clip[2],clip[3],rel[2],rel[3]])
with (audit/'24轴孔对位.csv').open('w',encoding='utf-8-sig',newline='') as f:
    w=csv.writer(f)
    w.writerow(['轴位','钻孔X','钻孔Y','顶盖X','顶盖Y','中心偏差mm','孔宽','孔高','深1.498宽','高','深1.502宽','高'])
    w.writerows([[r[0]]+[f'{a:.6f}' for a in r[1:]] for r in rows])
print("STL PASS",len(info),"3MF PASS",2,"axis max mm",max(r[5] for r in rows))
