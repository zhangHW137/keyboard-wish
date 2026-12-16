"""从仓库根目录运行。依赖 Python 3.10+、Shapely 2、NetworkX 和项目 board_snapshot.py。仅输出本目录复核表与图。"""
full=True
from pathlib import Path
repo=Path(__file__).resolve().parent
import json,math,collections,zipfile,re,hashlib
k=Path('examples/keyboard');src=k/'project'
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

trial=k/'trials/2L_9c625066'
fab=trial/'fab_v2'
manifest=read(fab/'MANIFEST_v2.json')
for item in manifest['files'].values():assert md(fab/item['name'])==item['md5']
f=trial/'project_reopen/pcb/PCB1.epcb2';A=parse(f);z=zipfile.ZipFile(fab/'KWB_2L_v2_Gerber.zip')
assert md(f)==manifest['pcb_fingerprint']=='f8b55eceba469537e388dafd01f5e23c'
assert md(fab/'KWB_2L_v2_Gerber.zip')=='e370a814db4b2750d7b7c3806e4a8f92'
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


layers={1:'Top',2:'Bottom'}
suf={1:'GTL',2:'GBL'}
tracks=[];pads=[];vias=[];planes={};flashes=[];parts=defaultdict(list)
sources=[]
for id,b in A['LINE'].items():
 a,c=[tuple(round(b[u+v]*.0254,6)for v in 'XY') for u in ['start','end']]
 sources.append((b['layerId'],b['netName'],a,c,round(b['width']*.0254,6),id))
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
def mil(x):return round(x*.0254,6)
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
     q=min(sources,key=lambda e: (e[0]!=l or abs(e[4]-w)>.000011,min(math.dist(prev,e[2])+math.dist(p,e[3]),math.dist(prev,e[3])+math.dist(p,e[2]))))
     dev=min(math.dist(prev,q[2])+math.dist(p,q[3]),math.dist(prev,q[3])+math.dist(p,q[2]))
     assert dev<.0001 and abs(q[4]-w)<.000011,(dev,q,w,prev,p)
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
 if l==1:
  extra=s.split('G04 PolygonModel Start*')[1].split('G04 Pad Start*')[0]
  fills=[Polygon([(int(x)/1e5,int(y)/1e5)for x,y in re.findall(r'X(-?\d+)Y(-?\d+)',seg)])for seg in re.findall(r'G36\*(.*?)G37\*',extra,re.S)]
  assert len(fills)==5
  regs.extend(fills)
 if regs:
  planes[l]=unary_union(regs+[linemerge(ss).buffer(w/2,36) for w,ss in strokes.items()])
  parts[l,'GND'].append(('pour',planes[l]))
print('match',len(found),len(tracks),len(pads),len(vias))
assert len(found)==len(tracks)==len(sources)==771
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
print('over',len(over),over[:5])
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

def nodecheck(t):
 res=[];ends=[];groups=defaultdict(list)
 for l,n,a,b,w,u in t:groups[l,n].append(LineString([a,b]))
 for (l,n),ls in groups.items():
  g=unary_union(ls); ns=defaultdict(list)
  for e in get_parts(g):
   for a,b in it.pairwise(e.coords):ns[a].append(b);ns[b].append(a)
  for p,arms in ns.items():
   hs=next((h for L,N,P,s,h in pads+vias if l==L and N==n and s.distance(Point(p))<.00002),'-')
   if len(arms)==1:ends.append((l,n,p,hs));continue
   ang=sorted(round(angle(a,p,b),4) for a,b in it.combinations(arms,2))
   res.append((l,n,p,hs,ang,arms))
 return res,ends
def verdict(ns):
 print('90sites,90pairs,acutesites,acutepairs,total',sum(any(cls(v)=='R' for v in q) for *_,q,arms in ns),sum(cls(v)=='R' for *_,q,arms in ns for v in q),sum(q[0]<89.95 for *_,q,arms in ns),sum(v<89.95 for *_,q,arms in ns for v in q),sum(q[0]<90.05 for *_,q,arms in ns))
be,beends=nodecheck(tracks);bs,se=nodecheck(sources)
verdict(be);verdict(bs)
def pct(x):return tuple(round(k,5)for k in x)
def gaps(cu,threshold=.151):
 for (l,n),s in cu.items():
  for (L,m),g in cu.items():
   if l!=L or m<=n:continue
   if s.distance(g)<threshold:print('gap',l,n,m,round(s.distance(g),4),*(pct(tuple(p.coords)[0]) for p in nearest_points(s,g)))
def tiplist(cu,ls,upper=89.95):
 ret=[]
 for (l,n),g in cu.items():
  tm=[LineString([a,b]).buffer(w/2,48) for L,N,a,b,w,u in ls if L==l and n==N]
  if not tm:continue
  for p,ang,a,b in concave(g,upper):
   r=Point(p)
   labels=[h for L,N,P,s,h in pads+vias if l==L and n==N and s.distance(r)<.00001]
   if any(t.distance(r)<.00001 for t in tm):ret.append((l,n,p,round(ang,2),labels))
 return ret
def geomcheck(cu):
 gaps(cu,.15)
 gmins={l:min((round(g.distance(h),5),n,m) for (L,n),g in cu.items()for (M,m),h in cu.items() if L==l==M and n<m)for l in layers}
 print("layer-min",gmins)
 vs=defaultdict(list)
 for l,n,p,s,h in pads+vias:
  if h=='via' or h.startswith('SW')or h in ('J1.1','J1.2','J1.3','J1.4'):vs[n].append(p)
 results={}
 for n in sorted(set(q[1]for q in actual)):
  gs=[(l,g)for (l,N),c in cu.items() if n==N for g in get_parts(c)]
  groups=[]
  for l,g in gs:
   comps=set()
   for P in set(vs[n]):
    if g.covers(Point(P)):comps.add(P)
   for L,N,p,s,h in pads:
    if L==l and n==N and g.covers(Point(p)):comps.add((p,h))
   groups.append([comps,g.area])
  again=True
  while again:
   again=False
   for i,j in it.combinations(range(len(groups)),2):
    if groups[i][0]&groups[j][0]:
     groups[i][0].update(groups[j][0]);groups[i][1]+=groups[j][1];del groups[j];again=True;break
  terms=[set(x for x in items if type(x[0])==tuple) for items,a in groups]
  count=len([q for q in terms if q])
  if count!=1 or len(groups)!=1:print('components',n,len(groups),count,[(len(itm),round(a,3))for itm,a in groups][:10])
  results[n]=[len(groups),count]
 return gmins,results

origmin,origconn=geomcheck(copper)

print('loose',[(l,n,p)for l,n,p,h in beends if h=='-'][:20])
print('short',sum(math.dist(a,b)<.254 for l,n,a,b,w,u in tracks))
print('nodes by net',Counter(n for l,n,p,h,q,arms in be if q[0]<=90.05))
tips=tiplist(copper,tracks,90.05)
print('tips',len(tips),Counter((l,'pad' if h else 'free',cls(a))for l,n,p,a,h in tips))
print('sharpest',sorted(tips,key=lambda v:v[3])[:8])


from shapely.geometry import MultiPoint
import sys
sys.path.insert(0,"skills/keyboard-wish/scripts")
from board_snapshot import snapshot,sheets
import networkx as nx
def table(name,header,rows):
 with (repo/name).open('w',encoding='utf-8-sig',newline='')as fcsv:
  writer=csv.writer(fcsv);writer.writerow(header.split());writer.writerows(rows)
def xy(p):return '%.6f,%.6f'%tuple(p)
def ids(l,n,p):return ' '.join(uid for L,N,a,b,w,uid in tracks if l==L and n==N and LineString([a,b]).distance(Point(p))<.000001)
def export_nodes():
 rows=[]
 for l,n,p,h,q,ar in sorted(be):
  if min(q)>90.05:continue
  rows.append([l,n,*pct(p),h,'分支' if len(ar)>2 else '拐点',sum(v<89.95 for v in q),sum(abs(v-90)<=.05 for v in q),' / '.join(map(str,q)), ' / '.join(f'{math.dist(p,a):.6f}' for a in ar),ids(l,n,p)])
 table('01_全部违规节点.csv','层 网络 X_mm Y_mm 焊盘或孔 类型 锐角对 直角对 全部角度_deg 各臂长_mm 线段ID',rows)
 print('free nodes',[(l,n,p,q,le)for l,n,x,y,h,t,a,r,q,le,i in rows if h=='-' for p in [(x,y)]])
 print('node-types',Counter(('free' if h=='-' else 'pad',typ)for _,_,x,y,h,typ,*_ in rows))
 print('netcount',len(set(r[1] for r in rows)))
 table('02_走线铜边凹口.csv','层 网络 X_mm Y_mm 角度_deg 相交焊盘或孔',[(l,n,*pct(p),a,' '.join(h) or '-')for l,n,p,a,h in sorted(tips)])
 table('03_全网连通.csv','网络 飞针逻辑引脚数 铜网络分量 有引脚分量 走线总长_mm 过孔数',[(n,sum(y==n for x,y in actual),*origconn[n],round(sum(math.dist(a,b)for l,N,a,b,w,u in tracks if n==N),5),sum(l==1 and N==n for l,N,*_ in vias))for n in sorted(origconn)])
export_nodes()
print('match-check',len(origconn),Counter(tuple(v)for v in origconn.values()))
issues=[]
s1,b1,o1=snapshot(f,{1,2},Counter((n,p) for p,n in expected),issues)
s0,b0,o0=snapshot(src/'archive_4layer_9c625066_20261215/PCB1.epcb2',{1,2,15,16},Counter((n,p) for p,n in expected),issues)
print('base',s0,s1,b0==b1,o0==o1,issues,all(md(a)==md(trial/'project_reopen'/a.relative_to(src))for a in src.glob('sch/*/*.esch2')))
netfile=(fab/'KWB_2L_v2_Netlist.net').read_text(encoding='utf-8-sig')
netsets=[x.split('\n)')[0].strip().splitlines() for x in netfile.split('\n(\n')[1:]]
outnets={(r.split()[0].replace('-','.'),group[0].strip()) for group in netsets for r in group[1:]}
print('outnets',len(outnets),list(outnets-expected)[:5],list(expected-outnets)[:5])
print('pads full',len(set(h for _,n,p,s,h in pads if n and not n.startswith('NET_'))),set(x for x,n in expected)-set(h for _,_,_,_,h in pads))
edge=LineString([(0,0),(0,75.2),(174,75.2),(174,0),(154.039,0),(154.039,6),(139.039,6),(139.039,0),(0,0)])
ant=box(154.039,0,172.310,7)
print('antenna copper',[(l,n,round(g.intersection(ant).area,5))for (l,n),g in copper.items() if g.intersects(ant)])
print('edge min',min((round(g.distance(edge),5),l,n)for(l,n),g in copper.items()),min((round(LineString([a,b]).distance(edge)-w/2,5),n,l)for l,n,a,b,w,u in tracks))
def drills(suffix):
 src=z.read('Drill_'+suffix+'.DRL').decode()
 sizes={i:float(w) for i,w in re.findall(r'T(\d+)C([0-9.]+)',src)}
 for row in src.splitlines():
  if re.fullmatch('T[0-9]+',row):rad=sizes[row[1:]]/2
  if row.startswith('X'):
   pt=re.match(r'X([-.\d]+)Y([-.\d]+)',row)
   yield tuple(map(float,pt.groups())),rad
npth=list(drills('NPTH_Through'))
print('npth',len(npth),min((round(g.distance(Point(p))-r,6),l,n,p) for p,r in npth for (l,n),g in copper.items()))
print('shortwidth',[(n,round(math.dist(a,b),3))for l,n,a,b,w,u in tracks if w<.15])
def mask(suf):
 s=z.read(next(x for x in z.namelist()if x.endswith('.'+suf))).decode()
 aps=dict(re.findall(r'%ADD(\d+)(.*?)\*%',s));fs=[];reg=None
 for row in s.splitlines():
  if row.startswith('G54D'):ap=aps[row[4:-1]];continue
  if row=='G36*':reg=[];continue
  if row=='G37*':fs.append(Polygon(reg).buffer(0));reg=None;continue
  if not row.startswith(('G01X','G02X','G03X')):continue
  op,x,y,i,j,cmd=re.fullmatch(r'G0([123])X(-?\d+)Y(-?\d+)(?:I(-?\d+)J(-?\d+))?D0([123])\*',row).groups()
  p=(int(x)/1e5,int(y)/1e5)
  if cmd=='3':
   if ap.startswith('RoundRect'):
    w,a,b,c,d=map(float,ap.split(',')[1].split('X'))
    fs.append(MultiPoint([(p[0]+i,p[1]+j)for i,j in [(a,b),(c,d),(-a,-b),(-c,-d)]]).convex_hull.buffer(w/2,32))
   else:fs.append(flash(p,ap))
  else:
   assert reg!=None
   if op!='1':
    cx=prev[0]+int(i)/1e5;cy=prev[1]+int(j)/1e5
    a=math.atan2(prev[1]-cy,prev[0]-cx);da=(math.atan2(p[1]-cy,p[0]-cx)-a)%((-2 if op=='2' else 2)*math.pi)
    r=math.dist(prev,(cx,cy));reg.extend((cx+r*math.cos(a+da*k/32),cy+r*math.sin(a+da*k/32))for k in range(1,32))
   reg.append(p)
  prev=p
 return unary_union(fs)
masks=[mask(i) for i in ('GTP','GTS','GBS')]
vr=[]
for p,r in drills('PTH_Through_Via'):
 l,n,P,s,h=min(vias,key=lambda q:math.dist(q[2],p))
 assert math.dist(p,P)<.00002,(p,P)
 pt=Point(p)
 clear=[round(pt.distance(g)-r,6)for g in masks]
 closest=min((round(pt.distance(g)-r,6),m) for (j,m),g in copper.items() if m!=n)
 near=min((round(pt.distance(sh)-r,6),label)for l,m,pp,sh,label in pads if l==1)
 vr.append([n,*p,r*2,*clear,*closest,*near])
print('vias',len(vr), [sum(q[i]<0 for q in vr)for i in range(4,7)],'closest',min(vr,key=lambda q:q[7]))
print('via risk',[q for q in vr if min(q[4:7])<0][:30])
table('04_过孔开窗.csv','网 X_mm Y_mm 孔径 GTP孔缘间距 GTS孔缘间距 GBS孔缘间距 最近异网铜距 该网络 顶层焊盘距 位号',vr)
refrows=[]
for net in ['USB_DP','USB_DN','USB_DP_MCU','USB_DN_MCU','LCD_SCL','LCD_SDA','3V3','VBUS']:
 for l in layers:
  legs=[LineString([a,b])for L,n,a,b,w,u in tracks if n==net and L==l]
  if not legs:continue
  route=unary_union(legs);other=3-l;bad=route.difference(copper[other,'GND'])
  crossings=[(m,round(route.intersection(g).length,4))for (L,m),g in copper.items() if L==other and m!='GND' and route.intersection(g).length>0]
  print('ref',net,l,round(route.length,4),round(bad.length,4),crossings)
  for geo in get_parts(linemerge(bad)if bad.geom_type=='MultiLineString' else bad):
   if geo.length>1e-5:refrows.append([net,l,xy(geo.coords[0]),xy(geo.coords[-1]),round(geo.length,5),' '.join(m for m,_ in crossings if geo.intersects(copper[other,m])) or '间隙'])
table('05_参考地缺口.csv','网 走线层 起点mm 终点mm 长度mm 正投影遇到的异网',refrows)
paths={}
for net,goal,pins in [('USB_DP','R2.1',['J1.A6','J1.B6']),('USB_DN','R3.1',['J1.A7','J1.B7']),('USB_DP_MCU','U1.14',['R2.2']),('USB_DN_MCU','U1.13',['R3.2'])]:
 graph=nx.Graph()
 for l,n,a,b,w,u in tracks:
  if n==net:graph.add_edge(a,b,weight=math.dist(a,b))
 for a,b in it.combinations(list(graph),2):
  if math.dist(a,b)<.0001 and not graph.has_edge(a,b):
   print('USB submicron join',net,a,b)
   graph.add_edge(a,b,weight=math.dist(a,b))
 def pt(label):
  center=next(pp for l,n,pp,s,h in pads if n==net and h==label)
  nd=min(graph,key=lambda p:math.dist(p,center))
  assert math.dist(nd,center)<.1
  return nd
 for label in pins:
  paths[label]=nx.shortest_path_length(graph,pt(label),pt(goal),weight='weight')
print('USB paths',paths)
for x in 'AB':
 dp=paths['J1.'+x+'6']+paths['R2.2'];dn=paths['J1.'+x+'7']+paths['R3.2'];print(x,dp,dn,dn-dp)



bom=list(csv.reader((fab/'KWB_2L_v2_BOM.csv').read_text(encoding='utf16').splitlines(),delimiter='\t'))[1:]
origin=list(csv.reader((k/'fab/KWB_FILL_BOM.csv').read_text(encoding='utf16').splitlines(),delimiter='\t'))[1:]
bomkey=lambda rows:sorted((r[3],int(r[1]),r[4],r[6],r[8])for r in rows if len(r)>8 and r[3])
print('bom match',bomkey(bom)==bomkey(origin),len(bom),sum(int(r[1])for r in bom))
print('PnP',md(fab/'KWB_2L_v2_PnP')==md(k/'fab/KWB_FILL_PickAndPlace.csv'))
print('tip_free',[(n,p,a)for l,n,p,a,h in tips if not h and a<89.95])



# Drill and data checks
assert len(vr)==94 and len(npth)==74
pth=list(drills('PTH_Through'))
assert len(pth)==146
missing=[p for p,r in pth if not all(any(L==l and g.covers(Point(p)) for (L,n),g in copper.items()) for l in layers)]
print('plated holes with missing side',missing)
print('via hole sublist',all((p,r) in pth for p,r in drills('PTH_Through_Via')))
print('SMD board',len(bom),sum(int(x[1]) for x in bom),len((fab/'KWB_2L_v2_PnP').read_text(encoding='utf16').splitlines())-1)
print('via J1', [r for r in vr if abs(r[1]-156.79976)<.01])
print('usb source diagonal',[(n,pct(p),pct(q))for l,n,p,q,w,u in tracks if n=='VBUS' and l==2 and q[0]>161])
for (l,n),g in copper.items():
 if n=='GND':print('plane info',l,len(get_parts(g)),round(g.area,2))
print('power widths',[(n,Counter(w for L,N,p,q,w,u in tracks if N==n))for n in ['VBUS','3V3']])
print('5 mil total',sum(math.dist(a,b)for L,n,a,b,w,u in tracks if w<.15))
def savejson(name,data):
 (repo/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
savejson('06_核验指纹.json',{'note':'本次审查输入，不代表投板批准','files_md5':{str(p):md(p)for p in [f,src/'pcb/PCB1.epcb2',src/'archive_4layer_9c625066_20261215/PCB1.epcb2',k/'网表_P1_v2.json',k/'bom_v2.json',*(trial/'project_reopen').glob('sch/*/*.esch2'),*fab.glob('*')] if p.is_file()},'source':s1,'nets':len(origconn),'vias':len(vr),'angles':len([1 for l,n,p,h,q,ar in be if q[0]<=90.05]),'USB_lengths_mm':paths})

# Simulate removing a single COL4 trace. Do not modify the EDA project or pours.
remove='edfb3c63fbf1a91b'
cu=dict(copper)
cu[1,'COL4']=unary_union([g for h,g in parts[1,'COL4'] if h!='track']+[LineString([a,b]).buffer(w/2,48) for l,n,a,b,w,u in tracks if l==1 and n=='COL4' and u!=remove])
assert sum(u==remove for *_,u in tracks)==1
m2,simconn=geomcheck(cu)
print('trial',simconn['COL4'],simconn==origconn,cu[1,'COL4'].intersection(ant).area)
assert simconn==origconn and not cu[1,'COL4'].intersects(ant)
for l,n,a,b,w,u in tracks:
 if u=='ffb9e846c156790a':print('ground',LineString([a,b]).buffer(w/2).difference(planes[2]).area)
 if n in ['USB_DN','USB_DP','EN','COL4'] or (n=='VBUS' and min(a[0],b[0])>155) or any(pt in [a,b] and h=='-' for L,N,pt,h in beends):print('focus',l,n,a,b,w,u)
for l,n,p,h in beends:
 if h!='-':continue
 pt=Point(p)
 others=[(pt.distance(LineString([a,b])),w,nearest_points(pt,LineString([a,b]))[1].coords[0],u)for a,b,w,u in gr[l,n]if p not in (a,b)]
 if others:print('near',l,n,p,min(others))
for d in [.25,.35,.4,.5,.6,.75,1]:
 for x,sign in [(160.5498,1),(165.5079,-1)]:
  y=71.0538
  g=LineString([(x,y-d),(x+sign*d,y)]).buffer(.1524,48)
  print('chamfer',x,d,min((round(g.distance(s),5),m) for (L,m),s in copper.items() if L==1 and m!='USB_DN'))

# Check islands and all assigned pins with holes removed; only PTH wall connects layers.
holes=unary_union([Point(p).buffer(r,48)for p,r in pth+npth])
walls=[Point(p).buffer(r,48).boundary.buffer(.00002) for p,r in pth]
def drillcheck(cu):
 result={}; seen=set()
 for n in sorted(origconn):
  comps=[(L,a)for (L,N),g in cu.items() if N==n for a in get_parts(g.difference(holes)) if a.area>1e-8]
  graph=nx.Graph();graph.add_nodes_from(range(len(comps)))
  for i,(l,g) in enumerate(comps):
   for L,N,p,s,h in pads:
    if n==N and l==L and g.intersection(s).area>.00001:seen.add((h,n))
  for i,w in enumerate(walls):
   hit=[j for j,(l,g) in enumerate(comps) if w.intersects(g)]
   if hit:graph.add_edges_from((hit[0],j)for j in hit[1:])
  result[n]=nx.number_connected_components(graph)
 print('drilled',Counter(result.values()),'missing',expected-seen,[(n,c)for n,c in result.items()if c!=1])
 return result
dc=drillcheck(copper)
trialdc=drillcheck(cu)
print('extant',min((g.distance(ant),l,n) for (l,n),g in cu.items()))
print('U1 via',A['VIA']['87b825761ea36f46'])
print('USB nearest',[(m,round(s.distance(copper[1,'USB_DN']),5))for (l,m),s in copper.items()if l==1 and m!='USB_DN' and s.distance(copper[1,'USB_DN'])<.4])
print('fill checks',[(round(geom.area,3),round(geom.difference(unary_union([sh for nm,sh in parts[1,'GND'] if nm!='pour'])).area,3))for geom in fills])
savejson('08_离线试删.json',dict(removed_in_memory_only=remove,net='COL4',keepout_mm=list(ant.bounds),old_area_mm2=copper[1,'COL4'].intersection(ant).area,new_area_mm2=sum(g.intersection(ant).area for g in cu.values()),remaining_min_mm=min(g.distance(ant) for g in cu.values()),before=dc,after=trialdc))
fix={'BL_A':'两处T接合并规划，采用120度三叉或错开扇出，保持背光回路短。','EN':'重接附近悬空中心线，重画三向汇合，消除直角。','GND':'检查重叠短线。有等效地铜时删冗余段，否则斜接并复核回流。','USB_DN':'优先重排差分对。单独倒角可先两臂各退0.5毫米，再接45度斜线。','USB_DP':'连同J1正反插引脚一起调整，缩短支路并控制参考地。','3V3':'保留线宽，调整分叉角度，避免缩颈。','BL_EN':'短臂仅0.00001毫米，吸附到同一端点并合并冗余线。'}
table('07_焊盘外节点与处理.csv','层 网络 X_mm Y_mm 类型 角度_deg 处理 线段ID',[(l,n,*pct(p),'分支' if len(ar)>2 else '拐点',' / '.join(map(str,q)),fix[n],ids(l,n,p)) for l,n,p,h,q,ar in sorted(be) if h=='-' and min(q)<=90.05])

# Plot directly from measured polygons. Y increases upwards.
def panel(bounds,num,title,cap,features,markers,lines=()):
 x0,y0,x1,y1=bounds;W=740;H=(y1-y0)*W/(x1-x0)
 def xy2(x,y):return '%.2f,%.2f'%((x-x0)*W/(x1-x0),(y1-y)*W/(x1-x0))
 svg=[f'<svg role="img" aria-label="{title}" viewBox="0 0 {W} {H:.3f}">']
 for g,c in features:
  if g.is_empty:continue
  for part in get_parts(g.intersection(box(*bounds)).simplify(.001)):
   if part.geom_type!='Polygon':continue
   path=' '.join('M'+' '.join(xy2(*j)for j in ring.coords)+'Z'for ring in [part.exterior,*part.interiors])
   svg.append(f'<path d="{path}" fill="{c}" fill-rule="evenodd"/>')
 for pts,color in lines:
  svg.append('<polyline points="'+' '.join(xy2(*j)for j in pts)+f'" stroke="{color}" fill="none" stroke-width="2.5" stroke-dasharray="7 4"/>')
 for x,y,dx,dy,txt in markers:
  u,v=map(float,xy2(x,y).split(','));sx,sy=u+dx,v+dy
  width=sum(10.5 if ord(a)<128 else 18 for a in txt)+20
  svg.append(f'<path d="M{u} {v} L{sx} {sy}" stroke="#17293a" stroke-width="2"/><circle cx="{u}" cy="{v}" r="5" fill="white" stroke="#17293a" stroke-width="2"/><rect x="{sx-width/2}" y="{sy-16}" width="{width}" height="32" rx="7" fill="#17293a"/><text x="{sx}" y="{sy+6}" text-anchor="middle" fill="white" font-size="17">{txt}</text>')
 svg.append('</svg>')
 return f'<section><h2><b>{num}</b> {title}</h2>'+''.join(svg)+f'<p>{cap}</p></section>'
html="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>会计键盘 · 双层板复审</title>
<style>*{box-sizing:border-box}body{max-width:1480px;margin:0 auto;padding:3%;background:#edf2f7;font:16px/1.6 "Microsoft YaHei",sans-serif;color:#17293a}main{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}section{background:white;border:1px solid #d9e3ed;border-radius:16px;padding:0 4%}h1{font-size:clamp(24px,3vw,40px);margin:0}h2{font-size:20px}b{font-size:16px;color:#137064;margin-right:8px}p{color:#41556b}svg{display:block;background:#f4f6fa;width:100%;border-radius:8px}header{font-weight:bold;color:#137064;letter-spacing:1px;font-size:14px}@media(max-width:980px){main{grid-template-columns:1fr}}@media print{section{break-inside:avoid}body{padding:0;font-size:12px}h2{font-size:15px}}</style>
<header>2026.12.15　 /　 ECR-010　 /　 V2　 /　 F8B55ECE</header><h1>会计键盘双层板 · 改线定位图</h1><p>取自制造包 e370a814 的局部铜形。顶视，左下原点，单位 mm。各图单独缩放，仅展示相关图层和网络。</p><main>"""
red='#dc4652';teal='#008579';gold='#e99b33';blue='#2863bf';green='#b9dfcd';navy='#152e44'
stub=next(LineString([a,b]).buffer(w/2,48)for l,n,a,b,w,u in tracks if u==remove)
html+=panel((151.5,4.9,159,8.7),'01','天线区仍有 COL4 残线','橙底为项目禁布区。仅删除红色顶层残线，保留绿色顶层、蓝色底层和新过孔。离线试删后，区内铜面积从 0.84086 mm² 降至 0。',[(ant,'#ffe0b2'),(copper[2,'COL4'],blue),(stub,red),(cu[1,'COL4'],teal),(holes,'white')],[(153,6.65392,0,93,'保留新过孔'),(155.7,6.65392,20,95,'删除 4.24976 mm'),(154.039,7,5,-105,'禁区左上角')],[([(154.039,4.9),(154.039,7),(159,7)],'#be6d14')])
usb=[(copper[2,'GND'],green),(copper[2,'VBUS'],gold),(copper[1,'USB_DP'],blue),(copper[1,'USB_DN'],red)]
html+=panel((158.25,68.78,167.5,73.46),'02','USB D− 绕出两个直角','红色为顶层 D−，浅绿为底层地铜。黑色虚线为两臂各退 0.50 mm 的试算倒角。两处倒角合计仅缩短约 0.59 mm，仍需优化整对走线。',usb,[(160.5498,71.0538,0,-104,'160.550 / 71.054'),(165.5079,71.0538,-35,-104,'165.508 / 71.054')],[([(x,70.5538),(x+d,71.0538)],navy)for x,d in [(160.5498,.5),(165.5079,-.5)]])
html+=panel((156.5,61.3,164,65.1),'03','USB D+ 下方的底层地铜中断','蓝色为顶层 D+，橙色为底层 VBUS，浅绿为底层地铜。两层在此交叉，无直流短路。虚线一段正下方缺地，需调整回流路径。',usb,[(160.04976,63.95,174,-62,'缺地 1.444 mm'),(158.6,62.55,-65,-98,'底层 VBUS')],[([(160.04976,63.23446),(160.04976,64.67848)],'white')])
html+=panel((154.9,66.4,159.7,68.83),'04','J1 地孔已移出钢网开口','绿色为 GND 顶层铜，金色为钢网开口。白色为钻孔。J1.B1A12 新地孔孔缘至钢网约 0.503 mm，至顶层阻焊开口约 0.451 mm。',[(copper[1,'GND'],green),(masks[0],gold),(holes,'white')],[(156.79976,67.2,175,36,'新孔 Y 67.200'),(156.79976,68.5538,173,35,'原孔已移除')])
(repo/'10_改线定位图.html').write_text(html+'</main></html>',encoding='utf8')
