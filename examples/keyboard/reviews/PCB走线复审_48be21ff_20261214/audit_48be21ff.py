"""只读审核会计键盘 48be21ff 版。请在仓库根目录使用 Windows Python 3.10+，Shapely 2.1、NumPy、Pillow 和微软雅黑运行。需要原始正式工程及制造包。会重建同目录的表格和 PNG，其他版本需更新规则及坐标再审核。"""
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
  if not on or ty not in ['PAD_NET','COMPONENT','ATTR','LINE','VIA','POUR']:continue
  b=b.rstrip('\r|');id=h.get('id')
  if b:A[ty][id]=json.loads(b)
  else:A[ty].pop(id,None)
 return A

fab=k/'fab/48be21ff';manifest=read(fab/'MANIFEST.json')
f=o/'pcb/PCB1.epcb2';A=parse(f);z=zipfile.ZipFile(fab/'KWB_Gerber.zip')
refs={a['parentId']:a['value']for a in A['ATTR'].values()if a['key']=='Designator'}
actual={(refs[i]+'.'+pin,b['padNet']) for id,b in A['PAD_NET'].items() for _,i,pin,_ in [json.loads(id)] if b['padNet']}
n=read(k/'网表_P1_v2.json')['nets'];expected={(pin,a['net'])for a in n for pin in a['pins']}
probe=json.loads(z.read('FlyingProbeTesting.json'));fp={(a[1].replace('_','.'),a[6])for a in probe['pins']['rows']if a[6]and not re.fullmatch(r'NET_\d+',a[6])}
print(md(f),len(actual),len(expected),len(fp),actual==expected==fp)
assert actual==expected==fp and md(f)==manifest['pcb_md5']
assert all(hashlib.sha256((fab/p).read_bytes()).hexdigest()==v for p,v in manifest['sha256'].items())

from shapely.geometry import Point,LineString,Polygon,box
from shapely.ops import unary_union,linemerge
from shapely import STRtree
import itertools as it,numpy as np,csv
from collections import defaultdict,Counter
root=k/'reviews/PCB走线复审_48be21ff_20261214'
root.mkdir(exist_ok=True)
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

def angle(a,p,b):
 u,v=complex(*a)-complex(*p),complex(*b)-complex(*p)
 q=u/v
 return abs(math.degrees(math.atan2(q.imag,q.real)))
def cls(ang):
 if ang<89.95:return 'A'
 if ang<=90.05:return 'R'
 if ang<134.95:return 'B'
 if ang<=135.05:return 'F'
 if ang>179.95:return 'S'
 return 'W'
gr=defaultdict(list)
for l,n,a,b,w,u in tracks:gr[l,n].append((a,b,w,u))
nodes=[];over=[]
for (l,n),lst in gr.items():
 segs=[LineString([a,b])for a,b,w,u in lst]
 for x,y in it.combinations(segs,2):
  inter=x.intersection(y)
  if inter.length>1e-6:over.append((l,n,inter))
 ns=defaultdict(list)
 for seg in getattr(unary_union(segs),'geoms',[unary_union(segs)]):
  for a,b in it.pairwise(seg.coords):ns[a].append(b);ns[b].append(a)
 for p,arms in ns.items():
  if len(arms)<2:continue
  ang,a,b=min((angle(a,p,b),a,b)for a,b in it.combinations(arms,2))
  label=next((h for L,N,P,s,h in pads+vias if l==L and N==n and s.buffer(.00002).covers(Point(p))),'-')
  kind='branch' if len(arms)>2 else 'turn'
  nodes.append((l,n,p,round(ang,4),cls(ang),kind,label,arms))
print('over',over)
print(Counter((k,'pad/via' if h!='-' else 'free',c)for l,n,p,a,c,k,h,arms in nodes))
def show(nd):
 for l,n,p,a,c,k,h,arms in nd:print(l,n,tuple(round(i,4)for i in p),a,c,k,h,','.join(str(round(math.dist(p,q),3))for q in arms))

from shapely.geometry.polygon import orient
from shapely.ops import nearest_points
from shapely import get_parts
copper={key:unary_union([s for name,s in lst]) for key,lst in parts.items()}
def concave(geo,limit=89.95):
 for poly in get_parts(geo):
  if poly.geom_type!='Polygon':continue
  g=orient(poly,1.)
  for ring in [g.exterior,*g.interiors]:
   ps=list(ring.coords)[:-1]
   for a,p,b in zip(ps[-1:]+ps[:-1],ps,ps[1:]+ps[:1]):
    if math.dist(p,a)<1e-8 or math.dist(p,b)<1e-8:continue
    if (p[0]-a[0])*(b[1]-p[1])<(p[1]-a[1])*(b[0]-p[0]):
     ang=angle(a,p,b)
     if ang<limit:yield (p,ang,a,b)
tips=[]
for key,g in copper.items():
 l,n=key
 if n.startswith('NET_'):continue
 tm=[s for name,s in parts[key]if name=='track']
 for p,ang,a,b in concave(g):
  if not any(u.distance(Point(p))<.00001 for u in tm):continue
  arms=[name for name,u in parts[key] if u.distance(Point(p))<.00001]
  tips.append((l,n,p,round(ang,2),arms))

out=[]
for l,n,p,ang,c,kd,h,arms in nodes:
 if c!='R' or h!='-'or kd!='turn':continue
 w=max(w for a,b,w,u in gr[l,n] if p in [a,b])
 opt=[]
 for dlen in (.508,.381,.254,.127):
  if min(math.dist(p,q) for q in arms)<dlen+.01:continue
  pts=[tuple(round(x+(y-x)*dlen/math.dist(p,q),5)for x,y in zip(p,q))for q in arms]
  new=LineString(pts).buffer(w/2,48)
  mind,mnet=min((g.distance(new),net)for (L,net),g in copper.items() if L==l and net!=n)
  if mind>=.2-1e-6:opt=[dlen,*pts,round(mind,5),mnet];break
 out.append((l,n,p,opt))

def csvout(name,fields,rows):
 with (root/name).open('w',newline='',encoding='utf-8-sig')as fo:
  wt=csv.writer(fo);wt.writerow(fields);wt.writerows(rows)
def fmt(p):
 return ', '.join(f'{x:.5f}' for x in p)
def action(n,l,p):
 if n.startswith('LCD_'):return 'P2 优先处理时钟和数据，其他控制线跟随'
 if n=='COL1' and l==1:return 'P1 合并三拐为一条斜线，忽略单点退距'
 if n=='REXT':return 'P2 结合焊盘出线，避免新增碎段'
 return 'P2 可按空间倒角'
csvout('01_直角44处.csv',['编号','层','网络','中心X_mm','中心Y_mm','建议','单侧试退_mm','斜线起点XY_mm','斜线终点XY_mm','与现有异网铜最小间隙_mm','相邻网','原线段ID'],[[f'R{i:02d}',layers[l],n,*p,action(n,l,p),q[0],fmt(q[1]),fmt(q[2]),q[3],q[4],' / '.join(u for a,b,w,u in gr[l,n]if p in [a,b])] for i,(l,n,p,q)in enumerate(out,1)])
csvout('02_中心线节点.csv',['层','网络','X_mm','Y_mm','最小夹角_deg','类别','覆盖焊盘或过孔','相邻点XY_mm'],[[layers[l],n,*p,a,'分支'if kd=='branch'else '两臂',h,' | '.join(map(fmt,arms))]for l,n,p,a,c,kd,h,arms in nodes])
def category(n,p,h,a):
 if a>=89:return '近直角，按精度观察'
 if h==['track','track']:return 'P1 线线交汇'
 if n.startswith('USB'):return 'P1 USB 焊盘接入'
 if a<60:return 'P2 焊盘或覆铜过渡复核'
 return 'P3 工艺观察'
csvout('03_铜边内凹角.csv',['编号','层','网络','铜边X_mm','铜边Y_mm','凹口夹角_deg','构成','建议'],[[f'C{i:02d}',layers[l],n,*[round(v,5)for v in p],a,' + '.join(h),category(n,p,h,a)]for i,(l,n,p,a,h)in enumerate(sorted(tips,key=lambda r:r[3]),1)])
checks=[('COL1',[(141.986,8.89),(142.748,8.128)],.254),('BL_A',[(137.795,27.559),(138.176,27.178),(141.986,27.178)],.254),('EN',[(144.018,10.668),(144.399,10.668),(146.431,8.636),(150.495,8.636)],.254),('3V3',[(148.082,11.176),(147.066,11.176)],.508),('USB_DN_MCU',[(173.18711,23.24862),(172.80611,22.86762),(171.9326,22.86762)],.2286)]
shapes=[(n,LineString(pts).buffer(w/2,48)) for n,pts,w in checks]
candidates=[]
for n,pts,w in checks:
 g=dict(shapes)[n]
 dist,near=min((g.distance(geom),net) for (L,net),geom in copper.items()if L==1 and net!=n)
 print('trial',n,dist,near)
 candidates.append([n,w,' → '.join(fmt(p)for p in pts),round(dist,5),near])
assert min(x.distance(y) for (n,x),(m,y)in it.combinations(shapes,2)if n!=m)>.2
csvout('04_顶层局部建议.csv',['网络','原线宽_mm','候选折线XY_mm','与现有异网铜最小间隙_mm','相邻网'],candidates)
print('node_count',len(nodes),'tips',len(tips))
for i,(l,n,p,q)in enumerate(out,1):
 if n in ('COL1','LCD_SDA','LCD_SCL','3V3','BL_A','REXT'):print(i,n,p,q[0])
print('min chamfer pairs', min((LineString(q[1:3]).distance(LineString(s[1:3]))-max(w for a,b,w,u in gr[l,n]if p in [a,b])/2-max(w for a,b,w,u in gr[L,N]if P in [a,b])/2,n,N)for (l,n,p,q),(L,N,P,s)in it.combinations(out,2) if l==L and n!=N))


# Local simulations, replace centerlines before repeating copper boolean operations.
patches={
 'BL_A': ([(137.414,27.178),(141.986,27.178)],checks[1][1]),
 'EN': ([(144.018,10.668),(146.05,8.636),(150.495,8.636)],checks[2][1]),
 '3V3': ([(148.082,11.176),(147.066,10.16)],checks[3][1]),
 'USB_DN_MCU': ([(173.18711,27.686),(173.18711,23.37562),(172.67911,22.86762),(171.9326,22.86762)],[(173.18711,27.686)]+checks[4][1]),
 'COL1': ([(141.224,8.89),(142.24,8.89),(142.24,8.636),(142.494,8.636),(142.494,8.382),(142.748,8.128)],[(141.224,8.89)]+checks[0][1])}
for n,(orig,repl)in patches.items():
 w=next(w for N,P,w in checks if N==n)
 exclude=[{a,b}for a,b in it.pairwise(orig)]
 left=[LineString([a,b]).buffer(W/2,48)for a,b,W,u in gr[1,n] if {a,b} not in exclude]
 assert len(gr[1,n])-len(left)==len(exclude)
 sim=unary_union(left+[s for h,s in parts[1,n] if h!='track']+[LineString(repl).buffer(w/2,48)])
 print(n,'acute after',[(tuple(round(f,3)for f in p),round(ang,2)) for p,ang,a,b in concave(sim,60)],'parts',len(get_parts(copper[1,n])),len(get_parts(sim)))
 assert len(get_parts(copper[1,n]))==len(get_parts(sim))
for l,n,p,a,h in tips:
 if n=='GND' and a<11:
  poly=next(g for g in get_parts(copper[1,'GND'])if g.distance(Point(p))<.0001)
  print('lcd notch',[(r.bounds,Polygon(r).area)for r in poly.interiors if r.distance(Point(p))<.0001])
print('unnamed pads sample',[(l,n,p)for l,n,p,s,h in pads if n.startswith('NET_')][:6])

def diff_min(l,which):
 arr=[(n,s,h) for (L,n),lst in parts.items()if L==l and not n.startswith('NET_') for h,s in lst if h!='pour' and ((h=='track')if which=='track' else h not in ['via','track'])]
 c,n,m,p,q=min((s.distance(g),n,m,h,H)for (n,s,h),(m,g,H)in it.combinations(arr,2)if n!=m)
 return (round(c,5),n,m,p,q)
for l in layers:
 print('gaps',l,diff_min(l,'track'),diff_min(l,'pad'),Counter(n for L,n,p,a,c,k,h,arms in nodes if L==l and c=='R' and k=='turn' and h=='-'))
for l,n,a,b,w,u in tracks:
 if n in ['USB_DP','USB_DN'] and l==15 and abs(a[1]-b[1])>30:
  line=LineString([a,b]);print('ref',n,a,b)
  for L in (1,16):
   diff=line.difference(copper[L,'GND'])
   print(L,round(diff.length,3),[(tuple(round(i,3)for i in h.bounds))for h in get_parts(diff)if h.length>.001][:15])
for n in ['LCD_SCL','LCD_SDA']:
 for L in (15,2):
  trace=unary_union([LineString((a,b))for a,b,w,u in gr[16,n]])
  missing=trace.difference(copper[L,'GND'])
  print('ref',n,L,round(trace.length,3),round(missing.length,3),[(round(item.length,3),tuple(round(x,2)for x in item.bounds))for item in get_parts(missing) if item.length>1])
for n in ['USB_DP','USB_DN']:
 for l,N,a,b,w,u in tracks:
  if n==N and l==1 and a[1]>65:
   dm=sum(math.dist(x,y)for L,m,x,y,w1,uu in tracks if m in [n,n+'_MCU'] and not (L==1 and x[1]>65))- (0 if a[0]<160 else next(math.dist(x,y)for x,y,w,uid in gr[15,n]if x[0]<160)) +math.dist(a,b)
   print(n,a,dm)
for l in (15,16):
 print('minhole',min((round(Point(mil(v['centerX']),mil(v['centerY'])).distance(g)-mil(v['holeDiameter'])/2,5),v['netName'],n)for v in A['VIA'].values() for (L,n),g in copper.items() if L==l and n!=v['netName']))
print('trace edge',min((round(LineString((a,b)).distance(LineString([(0,0),(0,75.2),(174,75.2),(174,0),(154.039,0),(154.039,6),(139.039,6),(139.039,0),(0,0)]))-w/2,5),n,l)for l,n,a,b,w,u in tracks))
for h in (1,15,16,2):
 print('track min pad',min((round(g.distance(s),6),name,N,n)for (L,N),lst in parts.items()if L==h for t,g in lst if t=='track' for l,n,p,s,name in pads if l==h and n!=N))
for L in layers:
 print('copper_min',L,min((round(a.distance(b),6),n,m)for (l,n),a in copper.items()for (j,m),b in copper.items()if L==l==j and n<m))
for l,n,p,s,h in vias:
 if l==1 and n.startswith('USB'):print(n,p,sorted((round(math.dist(p,q),3),q)for L,N,q,S,H in vias if L==1 and N=='GND')[:2])
assert len(tracks)==len(found)==418 and not over and len(out)==44 and len(tips)==73
assert not any(c in 'RA'and n.startswith('USB')for l,n,p,a,c,kd,h,arms in nodes)
from PIL import Image,ImageDraw,ImageFont
from shapely import affinity
navy='#142c40';r='#c03921';tq='#007c79';bg='#eff3f6';orange='#ed9831'
font=lambda sz,b: ImageFont.truetype('C:/Windows/Fonts/msyh'+('bd'if b else '')+'.ttc',sz)
def put(d,x,y,txt,sz,col=navy,b=False,anc='lm'):d.text((x,y),txt,font=font(sz,b),fill=col,anchor=anc)
def view(l,n,center,span,marks,W,H,trial=False):
 X,Y=center;f=W/span
 def pos(p):return round(W/2+(p[0]-X)*f),round(H/2-(p[1]-Y)*f)
 region=box(X-W/f/2,Y-H/f/2,X+W/f/2,Y+H/f/2)
 v=Image.new('RGB',(W,H),'#122837');pnt=ImageDraw.Draw(v)
 for (L,N),g in copper.items():
  if L!=l or not region.intersects(g):continue
  color='#4f7680' if N=='GND' else '#7e909e'
  if N==n:color='#f5b85b'
  if n=='LCD_SCL' and N=='LCD_SDA':color='#efd3a6'
  mask=Image.new('L',(W,H),0);dp=ImageDraw.Draw(mask)
  for sh in sorted(get_parts(g.intersection(region)),key=lambda g:-g.area):
   if sh.geom_type!='Polygon':continue
   dp.polygon([pos(pt)for pt in sh.exterior.coords],fill=255)
   for h in sh.interiors:dp.polygon([pos(pt)for pt in h.coords],fill=0)
  v.paste(color,(0,0,W,H),mask)
 for L,N,P,s,h in vias:
  if L==l and region.contains(Point(P)):
   xx,yy=pos(P);rad=f*(.10 if (s.bounds[2]-s.bounds[0])<.5 else .1524)
   pnt.ellipse((xx-rad,yy-rad,xx+rad,yy+rad),fill='#122837')
 if trial:
  for net,pts,w in checks:
   if net==n:pnt.line([pos(u)for u in pts],fill='#62f5c9',width=5,joint='curve')
 for pt in marks:
  x,y=pos(pt);rad=19
  pnt.ellipse((x-rad,y-rad,x+rad,y+rad),outline='#ff574f',width=5)
 return v
im=Image.new('RGB',(1800,1500),bg);di=ImageDraw.Draw(im)
put(di,50,54,'键盘 PCB   /   需要优先复核的六处走线',39,navy,True)
put(di,1740,55,'48be21ff     ·     Gerber 铜形重建',24,tq,True,'rm')
put(di,50,113,'金色为目标网络，红圈标出现状。薄荷绿线为建议中心线，仅供改线定位。各图按局部放大，坐标单位为 mm。',23)
arr=[('BL_A   ·   U3 背光支路','45° 分叉   /   将横支路移到斜线上接入',1,'BL_A',(137.85,27.38),4.0,[(137.7206,27.305)]),
 ('EN   ·   复位与 TP2','45° 分叉   /   先水平引出，再向右下转向',1,'EN',(144.55,10.4),4.5,[(144.145,10.361)]),
 ('3V3   ·   电源支路','45° 凹口   /   横线直接接到现有过孔',1,'3V3',(147.50,10.85),3.6,[(147.32,10.7732)]),
 ('USB_DN_MCU   ·   U1.13','45° 贴焊盘   /   提前结束斜段，水平入脚',1,'USB_DN_MCU',(172.59,23.09),2.55,[(172.68305,23.0332)]),
 ('COL1   ·   R13–R15','连续三处直角   /   合并为一条斜线',1,'COL1',(142.33,8.63),2.95,[(142.24,8.89),(142.24,8.636),(142.494,8.636)]),
 ('LCD_SCL 与 LCD_SDA   ·   Inner2','时钟与数据线   /   此处各有一个直角',16,'LCD_SCL',(128.98,36.23),5.2,[(128.27,36.576),(129.032,35.814)])]
for j,(name,txt,l,n,mid,span,marks)in enumerate(arr):
 x=48+j%2*866;y=160+j//2*433
 di.rounded_rectangle((x,y,x+838,y+410),16,fill='white')
 put(di,x+20,y+34,name,26,navy,True)
 put(di,x+810,y+34,layers[l],22,tq,True,'rm')
 im.paste(view(l,n,mid,span,marks,798,278,True),(x+20,y+66))
 put(di,x+20,y+377,txt,23)
im.save(root/'局部铜形.png')
im=Image.new('RGB',(1850,1515),bg);di=ImageDraw.Draw(im)
put(di,45,55,'四层走线   /   44 处独立直角与 2 处分支锐角',40,navy,True)
put(di,45,112,'红圈为独立直角，蓝点为矩阵 T 接，橙色菱形为锐角分支。左图显示全板，其他三图放大右侧布线区，全部按顶视方向。',24)
for j,l in enumerate(layers):
 x=45+(j%2)*904;y=170+(j//2)*657
 di.rounded_rectangle((x,y,x+862,y+627),18,fill='white')
 arr=[p for L,n,p,q in out if l==L]
 put(di,x+20,y+38,f'L{j+1}    {layers[l]}    /    {len(arr)} 处',28,navy,True)
 if j==0:cx,cy,sc=87,37.6,4.55
 else:cx,cy,sc=147.5,23,10.4
 def xy(p):return x+431+sc*(p[0]-cx),y+343-sc*(p[1]-cy)
 if j==0:
  di.rectangle([xy((0,75.2)),xy((174,0))],outline='#bccbd1',width=2)
 for L,n,a,b,w,u in tracks:
  if L!=l:continue
  if j and (min(a[0],b[0])<108 or min(a[1],b[1])>47):continue
  if j and max(a[1],b[1])>47:
   if a[0]!=b[0]:continue
   a,b=[(pt[0],min(pt[1],47))for pt in [a,b]]
  di.line([xy(a),xy(b)],fill=('#077674'if n.startswith('USB')else '#879ba8'),width=2 if j==0 else 3)
 for L,n,p,a,c,kd,h,arms in nodes:
  if h!='-'or l!=L or c not in 'AR':continue
  X,Y=xy(p)
  if kd=='turn':di.ellipse((X-8,Y-8,X+8,Y+8),outline=r,width=4)
  elif c=='R':di.ellipse((X-5,Y-5,X+5,Y+5),fill='#2860bc')
  else:di.polygon([(X-9,Y),(X,Y+9),(X+9,Y),(X,Y-9)],fill=orange)
 put(di,x+23,y+596,'全板，右侧密集标记见局部铜形图'if not j else '仅示右侧走线区，绿色为 USB 数据线',20)
im.save(root/'四层拐角.png')
