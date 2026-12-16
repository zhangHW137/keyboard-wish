full=True
from pathlib import Path
import json,math,collections,zipfile,re,hashlib
k=Path('examples/keyboard');t=Path('Temp/jlc_contest/ecr007');d=t.parent/'independent_ecr007';src=k/'project';o=Path('D:/OneDrive/Desktop/00.dianzi/会计键盘-v1')
read=lambda f:json.loads(f.read_text(encoding='utf-8-sig'))
md=lambda f:hashlib.md5(f.read_bytes()).hexdigest()
def parse(pcb):
 A=collections.defaultdict(dict);on=False
 for a in pcb.read_text(encoding='utf-8-sig').split('\n'):
  if '||' not in a:continue
  h,b=a.split('||',1);h=json.loads(h);ty=h['type']
  if ty=='DOCHEAD':on='"PCB"' in b
  if not on or ty not in ['PAD_NET','COMPONENT','ATTR','LINE','VIA','POUR','FILL']:continue
  b=b.rstrip('\r|');id=h.get('id')
  if b:A[ty][id]=json.loads(b)
  else:A[ty].pop(id,None)
 return A

fab=k/'fab'
manifest=read(fab/'export_report.json')
f=src/'pcb/PCB1.epcb2';A=parse(f);z=zipfile.ZipFile(fab/'KWB_FILL_Gerber')
assert md(f)==manifest['project_fingerprint']['pcb/PCB1.epcb2'] .lower()=='9c625066fec4f3cdcfc882505fe72444'
assert z.testzip()==None
refs={a['parentId']:a['value']for a in A['ATTR'].values()if a['key']=='Designator'}
actual={(refs[i]+'.'+pin,b['padNet']) for id,b in A['PAD_NET'].items() for _,i,pin,_ in [json.loads(id)] if b['padNet']}
n=read(k/'网表_P1_v2.json')['nets'];expected={(pin,a['net'])for a in n for pin in a['pins']}
probe=json.loads(z.read('FlyingProbeTesting.json'));fp={(a[1].replace('_','.'),a[6])for a in probe['pins']['rows']if a[6]and not re.fullmatch(r'NET_\d+',a[6])}
print(md(f),len(actual),len(expected),len(fp),actual==expected==fp)
assert actual==expected==fp
from shapely.geometry import Point,LineString,Polygon,box
from shapely.ops import unary_union,linemerge
from shapely import STRtree
import itertools as it,csv
from collections import defaultdict,Counter
root=k/'reviews/PCB全板零直角专项_48be21ff_20261214'

layers={1:'Top',15:'Inner1',16:'Inner2',2:'Bottom'}
suf={1:'GTL',2:'GBL',15:'G1',16:'G2'}
tracks=[];pads=[];vias=[];planes={};flashes=[];parts=defaultdict(list)
sources=[]
for id,b in A['LINE'].items():
 a,c=[tuple(round(b[u+v]*.0254,5)for v in 'XY') for u in ['start','end']]
 sources.append((b['layerId'],b['netName'],a,c,round(b['width']*.0254,5),id))
def flash(p,ap):
 x,y=p
 if ap.startswith('Polygon'):return Polygon([(x+a,y+b) for a,b in macros[ap]])
 w,*h=map(float,ap[2:].split("X"))
 if ap[0]=='C':return Point(p).buffer(w/2,48)
 h=h[0]
 if ap[0]=='O':
  r=min(w,h)/2
  return LineString([(x-w/2+r,y-h/2+r),(x+w/2-r,y+h/2-r)]).buffer(r,48)
 assert ap[0]=='R'
 return box(x-w/2,y-h/2,x+w/2,y+h/2)
data=probe['pins']['rows']
def mil(x):return round(x*.0254,5)
def sig(l,a,b,w):return l,*sorted((a,b)),w
found=set()
for l in layers:
 s=z.read(next(x for x in z.namelist()if x.endswith('.'+suf[l]))).decode()
 assert '%FSLAX45Y45' in s and '%MOMM' in s and '%LP' not in s
 aps=dict(re.findall(r'%ADD(\d+)(.*?)\*%',s))
 macros={nm:list(zip(*[iter(map(float,st.split(',')[:-1]))]*2))for nm,st in re.findall(r'%AM(.*?)\*4,1,8,(.*?)\*%',s)}
 regs=[];strokes=defaultdict(list)
 for part in ['Pad','Via','Track','Copper']:
  if part=='Copper' and not globals().get('full',False):continue
  sect=s.split('G04 '+part+' Start*')[1].split('G04 '+part+' End*')[0]
  reg=None
  for row in sect.splitlines():
   if not row:continue
   if row.startswith('G54D'):ap=aps[row[4:-1]];continue
   if row=='G36*':reg=[];continue
   if row=='G37*':
    poly=Polygon(reg).buffer(0);regs.append(poly);reg=None;continue
   m=re.fullmatch(r'G0([13])X(-?\d+)Y(-?\d+)(?:I(-?\d+)J(-?\d+))?D0([123])\*',row)
   assert m,row
   op,x,y,i,j,cmd=m.groups();p=(int(x)/1e5,int(y)/1e5)
   if cmd=='3':
    shape=flash(p,ap)
    if part=='Pad':
     pr=min(data,key=lambda r:math.dist(p,(r[2]*.0254,r[3]*.0254)))
     assert math.dist(p,(pr[2]*.0254,pr[3]*.0254))<.003
     net=pr[6];label=pr[1].replace('_','.')
     if pr[1].endswith('_999'):continue
     pads.append((l,net,p,shape,label))
    else:
     v=min(A['VIA'].values(),key=lambda r:math.dist(p,(r['centerX']*.0254,r['centerY']*.0254)))
     assert math.dist(p,(v['centerX']*.0254,v['centerY']*.0254))<.0001
     net=v['netName'];label='via'
     vias.append((l,net,p,shape,label))
    parts[l,net].append((label,shape))
   elif reg!=None:reg.append(p)
   elif cmd=='1':
    assert ap[0]=='C'
    w=float(ap[2:])
    if part=='Track':
     q=min(sources,key=lambda e: (e[0]!=l or e[4]!=w,min(math.dist(prev,e[2])+math.dist(p,e[3]),math.dist(prev,e[3])+math.dist(p,e[2]))))
     dev=min(math.dist(prev,q[2])+math.dist(p,q[3]),math.dist(prev,q[3])+math.dist(p,q[2]))
     assert dev<.0001
     found.add(q[-1]);tracks.append((l,q[1],prev,p,w,q[-1]))
     parts[l,q[1]].append(('track',LineString([prev,p]).buffer(w/2,48)))
    else:
     pts=[prev,p]
     if op=='3':
      cx=prev[0]+int(i)/1e5;cy=prev[1]+int(j)/1e5
      a=math.atan2(prev[1]-cy,prev[0]-cx);da=(math.atan2(p[1]-cy,p[0]-cx)-a)%(2*math.pi)
      r=math.dist(prev,(cx,cy));nn=math.ceil(da/.04)
      pts=[prev]+[(cx+r*math.cos(a+da*k/nn),cy+r*math.sin(a+da*k/nn))for k in range(1,nn)]+[p]
     strokes[w].append(LineString(pts))
   prev=p
 if regs:
  planes[l]=unary_union(regs+[linemerge(ss).buffer(w/2,36) for w,ss in strokes.items()])
  parts[l,'GND'].append(('pour',planes[l]))
print('match',len(found),len(tracks),len(pads),len(vias))
for q in sources:
 if q[-1]not in found:assert q[1]=='GND' and math.dist(q[2],q[3])<.0005 and any(s.covers(LineString(q[2:4]).buffer(q[4]/2))for L,N,P,s,h in pads if h=='U1.41')


out=k/'reviews/双层板改版建议_9c625066_20261214'
out.mkdir(exist_ok=True)
assert len(sources)==len(found)==len(tracks)==535
assert md(fab/'KWB_FILL_Gerber')==read(fab/'MANIFEST_当前版.json')['gerber_md5'].lower()
inner=[q for q in tracks if q[0]in(15,16)]
def track(q):return LineString(q[2:4]).buffer(q[4]/2,32)
obst=[(l,n,h,s)for l,n,p,s,h in pads+vias if l in [1,2]]+[(q[0],q[1],'线'+q[5],track(q))for q in tracks if q[0] in [1,2]]
for j,v in A['FILL'].items():
 for a in v['path']:
  xy=[x*.0254 for x in a if isinstance(x,(float,int))]
  obst.append((v['layerId'],v['netName'],'填铜'+j,Polygon(list(zip(xy[::2],xy[1::2])))))
tree=STRtree([v[-1]for v in obst])
def coll(q,l):
 sh=track(q)
 return sorted((round(sh.distance(obst[i][-1]),6),obst[i][1],obst[i][2])for i in tree.query(sh,predicate='dwithin',distance=.15)if obst[i][0]==l and obst[i][1]!=q[1]and sh.distance(obst[i][-1])<.15-1e-6)
test={q[-1]:[coll(q,L)for L in [1,2]]for q in inner}
def fmt(x):return ' / '.join(f'{n} {h} {d:.5f}' for d,n,h in x) or '未命中'
def stat(t):return sum(bool(t[0]) *1+bool(t[1])*2 for _ in [1])
def rows(fi,h,vals):
 with (out/fi).open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.writer(f);w.writerow(h);w.writerows(vals)
rows('02_94段内层线投影检查.csv',['原层','网络','起X','起Y','终X','终Y','宽mm','长mm','原ID','平移到顶层冲突项和净距mm','平移到底层冲突项和净距mm','结果'],[[layers[l],n,*a,*b,w,round(math.dist(a,b),4),u,*map(fmt,test[u]),['均未命中','顶层冲突','底层冲突','两层均冲突'][stat(test[u])]]for l,n,a,b,w,u in inner])
stats=[]
for n in sorted(set(q[1]for q in inner)):
 ls=[q for q in inner if q[1]==n]
 ds=[test[q[-1]]for q in ls]
 stats.append([n,len(ls),*[round(sum(math.dist(q[2],q[3])for q in ls if q[0]==l),3)for l in [15,16]],sum(bool(t[0]) for t in ds),sum(bool(t[1])for t in ds),sum(stat(t)==3 for t in ds),', '.join(sorted(pin for pin,N in actual if N==n))])
rows('01_20网迁移表.csv',['网络','内层段数','Inner1长mm','Inner2长mm','移顶冲突段数','移底冲突段数','两者都冲突段数','网络引脚'],stats)

from shapely.ops import nearest_points
combo=[]
for q in inner:
 if q[0]!=15:continue
 for r in inner:
  if r[0]!=16 or r[1]==q[1]:continue
  a,b=track(q),track(r)
  if a.distance(b)<.149999:
   p1,p2=nearest_points(a,b);combo.append([q[1],q[5],r[1],r[5],round(a.distance(b),6),round(p1.x,4),round(p1.y,4)])
rows('03_两内层同面冲突.csv',['Inner1网','Inner1段ID','Inner2网','Inner2段ID','净距mm','位置X示例','位置Y示例'],combo)
print('pairs',len(combo),'intersect',sum(r[4]==0 for r in combo))
usb=[q for q in inner if q[1].startswith('USB')]
objs=obst+[(2,q[1],q[-1],track(q))for q in usb]
for q in usb:
 sh=track(q)
 m=min((sh.distance(g),n,h)for L,n,h,g in objs if L==2 and n!=q[1])
 print(q[1],q[2],q[3],m,round(sh.difference(planes[1]).area,4))
print('j1 region spacing',min((a.distance(b),n,h,m,u)for i,(l,n,h,a)in enumerate(objs) if l==2 and n.startswith('USB') for L,m,u,b in objs if L==2 and n!=m))
ground=unary_union([planes[1]]+[g for l,n,h,g in obst if l==1 and n=='GND'])
for y0,y1 in [(32,65),(30.988,65.532)]:
 window=box(164.87394,y0,165.61054,y1)
 print('window',y0,y1,window.difference(ground).area,window.distance(ground.boundary))
for n in ['USB_DP','USB_DN']:
 rr=unary_union([LineString(q[2:4])for q in usb if q[1]==n])
 print(n,rr.difference(ground).length,[(tuple(round(v,3)for v in x.bounds),round(x.length,3)) for x in getattr(rr.difference(ground),'geoms',[])])
print('topobs',[(n,h,g.bounds)for l,n,h,g in obst if l==1 and n!='GND' and g.intersects(box(164,32,166.5,65))][:12])
print('Antenna',[x*.0254 for x in read(Path('Temp/jlc_contest/s44_pcb/pcb_place_s44.json'))['antenna_keepout_mil']])
print('board actual',[(n,[pin for pin,m in sorted(actual) if m==n])for n in ['BL_A','LEDK','VBUS','3V3','EN','BOOT','BL_EN','REXT','USB_DP','USB_DN','USB_DP_MCU','USB_DN_MCU']])
from html import escape
def color(n):return '#006c92' if n.startswith('USB') else '#22745b' if n.startswith('LCD') else '#906128' if n in ['3V3','VBUS'] else '#778ca0'
def render(mode,bounds):
 x,y,w,h=bounds
 o=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x} {75.2-y-h} {w} {h}" role="img"><g transform="translate(0 75.2) scale(1 -1)">','<path d="M0 0H139.039V6H154.039V0H174V75.2H0Z" fill="#f4f7f9" stroke="#8e9ca9" stroke-width=".15"/>','<rect x="154.039" y="0" width="18.271" height="7" fill="#f9ced2"/>']
 def seg(q,c,width,txt):
  l,n,a,b,w,u=q
  return f'<line x1="{a[0]}" y1="{a[1]}" x2="{b[0]}" y2="{b[1]}" stroke="{c}" stroke-width="{width}" stroke-linecap="round"><title>{escape(txt)}</title></line>'
 for l,n,p,g,h0 in pads:
  if l==1:
   a,b,c,d=g.bounds;o.append(f'<rect x="{a}" y="{b}" width="{c-a}" height="{d-b}" rx=".07" fill="#c3ccd6"><title>{escape(h0)}</title></rect>')
 for n,vv in A['VIA'].items():
  a,b=[vv['center'+i]*.0254 for i in ['X','Y']]
  o.append(f'<circle cx="{a}" cy="{b}" r="{vv["viaDiameter"]*.0127}" fill="#9caab7"><title>{escape(vv["netName"])}</title></circle>')
 for row in z.read('Drill_NPTH_Through.DRL').decode().splitlines():
  if re.fullmatch(r'T\d+',row):r=float(re.search(row+r'C([.\d]+)',z.read('Drill_NPTH_Through.DRL').decode()).group(1))/2
  if row.startswith('X'):
   a,b=map(float,row[1:].split('Y'));o.append(f'<circle cx="{a}" cy="{b}" r="{r}" fill="white" stroke="#ccd6db" stroke-width=".12"/>')
 for q in sorted(inner,key=lambda q:stat(test[q[-1]])==3):
  l,n,a,b,wi,u=q;blocked=stat(test[u])==3
  txt=f'{layers[l]} {n}  {u}  顶层 {fmt(test[u][0])}  底层 {fmt(test[u][1])}'
  o.append(seg(q,'#d02944' if blocked else color(n),max(wi,.5 if blocked else .25),txt))
 if mode==2:
  for n,u,n1,u1,dist,xx,yy in combo:
   o.append(f'<circle cx="{xx}" cy="{yy}" r=".36" fill="#ffdd7f" stroke="#b25c00" stroke-width=".08"><title>{n} / {n1}</title></circle>')
 o.append('</g></svg>')
 return ''.join(o)
page="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>双层改版 · 旧内层障碍</title><style>body{font:16px/1.65 'Microsoft YaHei',sans-serif;color:#183548;max-width:1200px;padding:18px;margin:auto}small{color:#4c6373}h1{font-size:26px}h2{font-size:20px}b{margin-right:20px}svg{display:block;width:100%;margin:16px 0}line:hover{stroke:#a12ae1;stroke-width:.65}section{break-inside:avoid}p{margin:6px 0}</style><small>会计键盘　/　ECR-009b　/　9C625066</small><h1>哪些内层线需要重新找路</h1><p>顶视图，左下角为原点，悬停线段可读网络、原线 ID 和障碍。只绘原 94 段内线，外层线和地铜隐藏。红色表示整段按原线宽平移到任一外层均存在障碍，局部可另找路径。</p><p><b style="color:#d02944">红　两面均冲突</b><b style="color:#006c92">蓝　USB</b><b style="color:#22745b">绿　屏幕</b><b style="color:#906128">棕　电源</b>灰蓝　其他内线　 /　粉底　天线禁布</p>"""+render(1,(-1,-1,176,77.2))+"""<section><h2>右下局部　行列线、背光与屏幕线交叉</h2><p>黄色圆点标两内层直接叠至同一面后相交的线段对，每对取一个位置。重叠的圆点可能遮挡，详见 03 表。左侧长红线是 COL0。</p>"""+render(2,(111,0,64,42))+"""</section><small>颜色只表示旧线原位投影测试结果。此图不含新线和重铺后的回流路径，不能用于生产。</small></html>"""
(out/'04_内层迁移难点图.html').write_text(page,encoding='utf8')
print('inner sums',Counter(map(stat,test.values())),sum(math.dist(q[2],q[3])for q in inner))
print('cross per net',Counter(q[0]for q in combo))
print('J1 count',[(m,round(sum(math.dist(a,b)for l,n,a,b,w,u in inner if n in m),3))for m in [['COL'+str(i)for i in range(6)]+['ROW'+str(i)for i in range(4)],['BL_EN','LCD_SCL','LCD_SDA','LCD_CS','LCD_RST','LCD_DC']]])
print('orig count',len(usb),len([1 for t in test.values() if all(x and x[0][0]==0 for x in t)]))
