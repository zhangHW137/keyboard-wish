"""从仓库根目录运行。依赖 Python 3.10+、Shapely 2、NetworkX、openpyxl 和项目 board_snapshot.py。仅输出本目录复核表与图。"""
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
fab=trial/'fab'
f=src/'pcb/PCB1.epcb2';A=parse(f);z=zipfile.ZipFile(fab/'KWB_2L_Gerber.zip')
assert md(f)==md(trial/'project/pcb/PCB1.epcb2')=='d63d92ddb98ce296aa1c36c169c287f1'
assert md(fab/'KWB_2L_Gerber.zip')=='7e47b49b87d34e2db47f4b02b49fe4e6'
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
 assert '%FSLAX46Y46' in s and '%MOMM' in s and '%LP' not in s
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
   op,x,y,i,j,cmd=m.groups();p=(int(x)/1e6,int(y)/1e6)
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
     q=min(sources,key=lambda e: (e[0]!=l or abs(e[4]-w)>.000005,min(math.dist(prev,e[2])+math.dist(p,e[3]),math.dist(prev,e[3])+math.dist(p,e[2]))))
     dev=min(math.dist(prev,q[2])+math.dist(p,q[3]),math.dist(prev,q[3])+math.dist(p,q[2]))
     assert dev<.0001 and abs(q[4]-w)<.000005,(dev,q,w,prev,p)
     found.add(q[-1]);tracks.append((l,q[1],prev,p,w,q[-1]))
     parts[l,q[1]].append(('track',LineString([prev,p]).buffer(w/2,48)))
    else:
     pts=[prev,p]
     if op=='3':
      cx=prev[0]+int(i)/1e6;cy=prev[1]+int(j)/1e6
      a=math.atan2(prev[1]-cy,prev[0]-cx);da=(math.atan2(p[1]-cy,p[0]-cx)-a)%(2*math.pi)
      r=math.dist(prev,(cx,cy));nn=math.ceil(da/.04)
      pts=[prev]+[(cx+r*math.cos(a+da*k/nn),cy+r*math.sin(a+da*k/nn))for k in range(1,nn)]+[p]
     strokes[w].append(LineString(pts))
   prev=p
 if l==1:
  extra=s.split('G04 PolygonModel Start*')[1].split('G04 Pad Start*')[0]
  fills=[Polygon([(int(x)/1e6,int(y)/1e6)for x,y in re.findall(r'X(-?\d+)Y(-?\d+)',seg)])for seg in re.findall(r'G36\*(.*?)G37\*',extra,re.S)]
  assert len(fills)==5
  regs.extend(fills)
 if regs:
  planes[l]=unary_union(regs+[linemerge(ss).buffer(w/2,36) for w,ss in strokes.items()])
  parts[l,'GND'].append(('pour',planes[l]))
print('match',len(found),len(tracks),len(pads),len(vias))
assert len(found)==len(tracks)==len(sources)==773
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
print('base',s0,s1,b0==b1,o0==o1,issues,sheets(k)==sheets(trial))
netfile=read(fab/'KWB_2L_Netlist.zip')['components']
outnets={(c['props']['Designator']+'.'+x['number'],x['net'])for c in netfile.values()for x in c['pinInfoMap'].values()if x['net'] and not re.fullmatch(r'NET_\d+',x['net'])}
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
  p=(int(x)/1e6,int(y)/1e6)
  if cmd=='3':
   if ap.startswith('RoundRect'):
    w,a,b,c,d=map(float,ap.split(',')[1].split('X'))
    fs.append(MultiPoint([(p[0]+i,p[1]+j)for i,j in [(a,b),(c,d),(-a,-b),(-c,-d)]]).convex_hull.buffer(w/2,32))
   else:fs.append(flash(p,ap))
  else:
   assert reg!=None
   if op!='1':
    cx=prev[0]+int(i)/1e6;cy=prev[1]+int(j)/1e6
    a=math.atan2(prev[1]-cy,prev[0]-cx);da=(math.atan2(p[1]-cy,p[0]-cx)-a)%((-2 if op=='2' else 2)*math.pi)
    r=math.dist(prev,(cx,cy));reg.extend((cx+r*math.cos(a+da*k/32),cy+r*math.sin(a+da*k/32))for k in range(1,32))
   reg.append(p)
  prev=p
 return unary_union(fs)
masks=[mask(i) for i in ('GTP','GTS','GBS')]
vr=[]
for p,r in drills('PTH_Through_Via'):
 l,n,P,s,h=min(vias,key=lambda q:math.dist(q[2],p))
 assert math.dist(p,P)<.00001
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



import openpyxl
bom=[r for r in list(openpyxl.load_workbook(fab/'KWB_2L_BOM.xlsx',read_only=True).active.values)[1:]if r[3]]
origin=list(csv.reader((k/'fab/KWB_FILL_BOM.csv').read_text(encoding='utf16').splitlines(),delimiter='\t'))[1:]
bomkey=lambda rows:sorted((r[3],int(r[1]),r[4],r[6],r[8])for r in rows if len(r)>8 and r[3])
print('bom match',bomkey(bom)==bomkey(origin),len(bom),sum(r[1]for r in bom))
print('PnP',md(fab/'KWB_2L_PnP.zip')==md(k/'fab/KWB_FILL_PickAndPlace.csv'))
zfp=zipfile.ZipFile(fab/'KWB_2L_FPT.zip')
print('FPT match',json.loads(zfp.read(zfp.namelist()[0]))['pins']==probe['pins'])
print('small npth',[(p,r)for p,r in npth if r<.36])
print('GND guard',[(h,p,tuple(round(t,3)for t in g.bounds))for l,n,p,g,h in pads+vias if l==1 and 152<p[0]<160 and p[1]<10.5])
def probe_path(net,via,top,bot):
 for l,pts in [(1,top),(2,bot)]:
  geom=LineString(pts).buffer(.127,32).union(Point(via).buffer(.30501,48))
  obstacles=sorted((round(g.distance(geom),4),n,kind,xy(nearest_points(g,geom)[0].coords[0]))for (L,n),gs in parts.items()if L==l and n!=net for kind,g in gs if kind!='pour')
  print(net,via,l,'ant',geom.distance(ant),'fixed',obstacles[:4], 'mask', min(Point(via).distance(g) for g in masks)-.1525)
probe_path('GND',(156.799763,67.20),[(156.799763,68.5038),(156.799763,67.20)],[(157.349762,62.403812),(157.349762,66.650001),(156.799763,67.20)])
print('short pads',[(x[1],x[2])for x in pads if x[-1]=='J1.B1A12'])
print('tip_free',[(n,p,a)for l,n,p,a,h in tips if not h and a<89.95])



# Local reroute: move EN parallel to itself; move COL4 via left of the exclusion.
def local_test(cy,ey,x):
 cy0=6.653924
 via=Point(x,cy0)
 cx=157.249762+cy-cy0
 colbot=[(167.099742,16.503904),(cx,cy),(x+cy-cy0,cy),(x,cy0)]
 enbot=[(151.899772,7.353922),(151.899772+ey-7.353922,ey),(155.149766+ey-7.353922,ey),(157.649761,9.853917)]
 coltop=[(114.749847,cy0),(x,cy0)]
 cg=LineString(colbot).buffer(.127,32).union(via.buffer(.30501,48))
 tg=LineString(coltop).buffer(.127,32).union(via.buffer(.30501,48))
 eg=LineString(enbot).buffer(.127,32)
 ignore={'58ceaa356c5a7277','b336752c96cf0167','7f2aefb3a3b1aeae','2f02f5afe9eca8c1'}
 print('candidate',colbot,enbot,'via/edge',via.distance(edge)-.30501,'antenna',cg.distance(ant),'c-e',cg.distance(eg),'mask',min(via.distance(m)for m in masks)-.1525)
 for shape,L,N in [(cg,2,'COL4'),(tg,1,'COL4'),(eg,2,'EN')]:
  obs=[(h,n,g)for l,n,p,g,h in pads+vias if l==L and n!=N and not(n=='COL4'and math.dist((157.249762,6.653924),p)<.001)]
  obs+=[(u,n,LineString([a,b]).buffer(w/2,32))for l,n,a,b,w,u in tracks if n!=N and l==L and u not in ignore]
  if L==1:obs+=[('fill','GND',g)for g in fills]
  print('check',L,N,sorted((round(g.distance(shape),5),n,h)for h,n,g in obs)[:4])
 return coltop,colbot,enbot
ct,cb,eb=local_test(7.30,7.85,153.0)



assert len(vr)==94 and len(npth)==74
pth=list(drills('PTH_Through'))
assert len(pth)==146
missing=[p for p,r in pth if not all(any(L==l and g.covers(Point(p)) for (L,n),g in copper.items()) for l in layers)]
print('plated holes with missing side',missing)
print('via hole sublist',all((p,r) in pth for p,r in drills('PTH_Through_Via')))
print('SMD board',len(bom),sum(x[1] for x in bom),len((fab/'KWB_2L_PnP.zip').read_text(encoding='utf16').splitlines())-1)
print('J1 mask/paste drill containment', [g.covers(Point(156.799763,68.5538).buffer(.152499))for g in masks])
print('usb source diagonal',[(n,pct(p),pct(q))for l,n,p,q,w,u in tracks if n=='VBUS' and l==2 and q[0]>161])
for (l,n),g in copper.items():
 if n=='GND':print('plane info',l,len(get_parts(g)),round(g.area,2))
print('power widths',[(n,Counter(w for L,N,p,q,w,u in tracks if N==n))for n in ['VBUS','3V3']])
print('5 mil total',sum(math.dist(a,b)for L,n,a,b,w,u in tracks if w<.15))
def savejson(name,data):
 (repo/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
savejson('06_核验指纹.json',{'note':'本次审查输入，不代表投板批准','files_md5':{str(p):md(p)for p in [f,trial/'project/pcb/PCB1.epcb2',src/'archive_4layer_9c625066_20261215/PCB1.epcb2',k/'网表_P1_v2.json',k/'bom_v2.json',*src.glob('sch/*/*.esch2'),*fab.glob('*.*')] if p.is_file()},'source':s1,'nets':len(origconn),'vias':len(vr),'angles':len([1 for l,n,p,h,q,ar in be if q[0]<=90.05]),'USB_lengths_mm':paths})
jtop=[(156.799763,68.5038),(156.799763,67.2)]
jbot=[(157.349762,62.403812),(157.349762,66.650001),(156.799763,67.2)]
savejson('07_改线候选.json',{'units':'mm, PCB 左下为原点，Y 向上，按实际端点吸附。固定铜初筛，尚未重铺与 DRC。','via_diameter_drill_mm':[.610001,.304998],'width_mm':.254,'COL4':{'via_id':'87b825761ea36f46','via':ct[-1],'top':ct,'bottom':cb,'replace':['58ceaa356c5a7277','b336752c96cf0167']},'EN':{'bottom':eb,'replace':['7f2aefb3a3b1aeae','2f02f5afe9eca8c1']},'GND':{'via_id':'77c7866daa933f31','via':jtop[-1],'top':jtop,'bottom':jbot,'replace':['b86303a66d10617b','b849ae3828e49905','ffb9e846c156790a']}})
# Render only measured geometry. Local trial sketches omit pours because they must be regenerated.
import html
colors={'COL4':'#ce4127','EN':'#007e7b','USB_DP':'#145bd5','USB_DN':'#d73724','VBUS':'#ac5e00','3V3':'#c48217','GND':'#416b67'}
def line(points,stroke,width,extra=''):
 pts=' '.join(f'{x:.5f},{y:.5f}'for x,y in points)
 return f'<polyline points="{pts}" fill="none" stroke="{stroke}" stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round" {extra}/>'
def circ(p,r,c,extra=''):
 return f'<circle cx="{p[0]}" cy="{p[1]}" r="{r}" fill="{c}" {extra}/>'
def area(geom,color):
 out=[]
 for poly in get_parts(geom):
  if poly.geom_type!='Polygon':continue
  d=''.join('M'+' '.join('%.4f,%.4f'%pt for pt in r.coords)+'Z' for r in [poly.exterior,*poly.interiors])
  out.append(f'<path d="{d}" fill="{color}" fill-rule="evenodd"/>')
 return ''.join(out)
def render(view,L,typ,proposed=False):
 x,y,w,h=view
 window=box(x,y,x+w,y+h)
 o=[f'<svg viewBox="{x} {-y-h} {w} {h}"><g transform="scale(1,-1)">']
 if typ=='usb':
  o.append(area(copper[2,'GND'].intersection(window).simplify(.003),'#b7dfca'))
 if typ=='ant':
  o.append(area(ant.intersection(window),'#ffdec9'))
  o.append(area(box(139.039,0,154.039,6).intersection(window),'#cbd4dd'))
 remove={'58ceaa356c5a7277','b336752c96cf0167','7f2aefb3a3b1aeae','2f02f5afe9eca8c1','b86303a66d10617b','b849ae3828e49905','ffb9e846c156790a'}
 for l,n,a,b,sz,uid in tracks:
  if not window.intersects(LineString([a,b])) or (proposed and uid in remove):continue
  if typ=='usb':
   if not (l==1 and n.startswith('USB') or l==2 and n=='VBUS'):continue
  elif l!=L:continue
  col=colors.get(n,'#9baec1')
  if typ=='whole':col='#a5b7c4' if n not in ('COL4','USB_DP','USB_DN')else col
  o.append(f'<g><title>{n} · {uid}</title>'+line([a,b],col,sz)+'</g>')
 if typ=='usb':o.append(line([(160.049756,63.234455),(160.049756,64.678478)],'#ffbe00',.52))
 for l,n,p,g,name in pads+vias:
  if l!=L or not g.intersects(window):continue
  if typ=='usb' and not n.startswith('USB'):continue
  if proposed and name=='via'and any(math.dist(p,s)<.002 for s in [(157.249762,6.653924),(156.799763,68.5538)]):continue
  c=colors.get(n,'#96a5b4')
  o.append(f'<g><title>{name} {n} {xy(p)}</title>'+area(g.simplify(.003),c)+'</g>')
  if name=='via':o.append(circ(p,.1525,'white'))
 if typ=='jack' and L==1:
  o.append(area(masks[0].intersection(window),'#ffc14b'))
  if not proposed:o.append(circ((156.799763,68.5538),.1525,'#bf1924'))
 if proposed:
  for n,pts in ([('COL4',ct)]if L==1 else [('COL4',cb),('EN',eb)]) if typ=='ant' else [('GND',jtop if L==1 else jbot)]:
   o.append(line(pts,colors[n],.254))
  p=ct[-1] if typ=='ant' else jtop[-1]
  o.append(circ(p,.305,'#134564')+circ(p,.1525,'white'))
 if typ=='whole':
  o.append(line(edge.coords,'#516b82',.13))
  for l,n,p,h1,q,ar in sorted(be):
   if l!=L or min(q)>90.05:continue
   col=('#d82e16'if min(q)<89.95 else '#254cdb')if h1=='-'else '#ac9d8e'
   o.append(f'<g><title>{n} · {xy(p)} · {h1} · {q}°</title>'+circ(p,.72 if h1=='-'else .42,col,'stroke="white" stroke-width=".10"')+'</g>')
 o.append('</g></svg>')
 return ''.join(o)
page="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>双层键盘 · 铜形复核</title><style>body{font:16px/1.6 'Microsoft YaHei',sans-serif;max-width:1250px;margin:auto;padding:30px;background:#f6f8fa;color:#163452}h1{margin:0}h2{margin:32px 0 4px}p{margin:4px 0 12px}svg{display:block;width:100%;background:white;border:1px solid #dae3eb}section{display:grid;grid-template-columns:1fr 1fr;gap:18px}small{color:#56748b}b{color:#a93b21}aside{float:right;width:35%;margin:0 0 20px 28px}article{clear:both}svg:hover{border-color:#7896ad}</style><small>ECR-010　/　D63D92DD　/　2026-12-15　/　单位 mm</small><h1>双层键盘 · 铜形复核</h1><p>两面均按顶视坐标，鼠标指向线段或标记可查网络。局部候选图省略待重铺的铜皮，不能用于生产。</p>"""
for typ,title,view,desc in [('ant','01　天线区的 COL4',(150,5.6,10,5.1),'橙底为天线禁区，灰底为板框缺口。红色 COL4 的过孔现位于禁区内。候选将它移至左侧，并抬高底层青色 EN。'),('jack','02　USB-C 地孔',(155.0,66.3,4.4,3.7),'顶层黄色为钢网开口，红点为当前钻孔。候选孔位下移，连接器位置不变。')]:
 page+=f'<h2>{title}</h2><p>{desc}</p><section>'
 for l in [1,2]:
  for candidate in [False,True]:
   page+='<div>'+layers[l]+' · '+('改线候选' if candidate else '现板')+render(view,l,typ,candidate)+'</div>'
 page+='</section>'
page+='<h2>03　USB 走线与回流</h2><aside>'+render((156,21,18,52),1,'usb')+'</aside><p>蓝色 D+，红色 D−。绿色为底层地铜，棕色为底层 VBUS。黄色标记 D+ 下方地铜缺口。</p><p>两线同在顶层，长直段却相距约 4.65 mm。左图坐标均取自实际制造包。</p>'.replace('左图','右图')+'<p>优先规划成对通道，再调整底层 VBUS 并核对回流。不要通过给短支路加蛇形掩盖参考地中断。</p><article><h2>04　全板夹角位置</h2><p>红点代表焊盘外锐角，蓝点代表焊盘外直角，灰褐色为焊盘或孔环内节点。所有坐标详见 01 表。</p>'
for l in [1,2]:page+=f'<h3>{layers[l]}</h3>'+render((-1,-1,176,77.2),l,'whole')
(repo/'08_定位及改线对照.html').write_text(page+'</article></html>',encoding='utf8')

