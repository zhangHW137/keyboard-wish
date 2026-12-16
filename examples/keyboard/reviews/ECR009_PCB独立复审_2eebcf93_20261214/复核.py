full=True
from pathlib import Path
repo=Path('examples/keyboard/reviews/ECR009_PCB独立复审_2eebcf93_20261214');repo.mkdir(exist_ok=True)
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

fab=k/'evidence/03_pcb/zerocorner_48be21ff'
manifest=read(fab/'export_report.json')
f=src/'pcb/PCB1.epcb2';A=parse(f);z=zipfile.ZipFile(fab/'KWB_ZC_Gerber')
assert md(f)==manifest['project_fingerprint']['pcb/PCB1.epcb2']=='2eebcf933ff98079733c5dddf6803fed'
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
def support(cu,ls):
 edge=LineString([(0,0),(0,75.2),(174,75.2),(174,0),(154.039,0),(154.039,6),(139.039,6),(139.039,0),(0,0)])
 npth=[]
 for line in z.read('Drill_NPTH_Through.DRL').decode().splitlines():
  if re.match(r'T\d+C',line):continue
  if re.fullmatch(r'T\d+',line):rad=float(re.search(line+r'C([.\d]+)',z.read('Drill_NPTH_Through.DRL').decode()).group(1))/2
  if line.startswith('X'):npth.append((Point(*map(float,line[1:].split('Y'))),rad))
 
 print('edge min',min((round(LineString([a,b]).distance(edge)-w/2,5),n,l)for l,n,a,b,w,u in ls),'npth',len(npth),min((round(s.distance(pt)-r,5),n,l)for (l,n),s in cu.items() for pt,r in npth))
 print('inner via',min((round(Point(mil(v['centerX']),mil(v['centerY'])).distance(g)-mil(v['holeDiameter'])/2,5),v['netName'],n)for v in A['VIA'].values() for (L,n),g in cu.items() if L in (15,16) and n!=v['netName']))
 print('trace min',min(w for l,n,a,b,w,u in ls),'minlength',min(math.dist(a,b)for l,n,a,b,w,u in ls))
 print('non-ground change',min((round(cu[l,n].distance(g),5),n,m)for (l,n),s in cu.items()for (L,m),g in cu.items()if l==L and m>n and n!='GND'and m!='GND'))
 print('overlaps',[(n,a,b)for (l,n,a,b,w,u),(L,N,A1,B1,W1,I1)in it.combinations(ls,2) if l==L and n==N and LineString([a,b]).intersection(LineString([A1,B1])).length>1e-6])
 for net,L,refs in [('USB_DP',15,[1,16]),('USB_DN',15,[1,16]),('LCD_SCL',16,[2,15]),('LCD_SDA',16,[2,15])]:
  route=unary_union([LineString([a,b])for l,n,a,b,w,u in ls if n==net and l==L])
  print('ref',net,round(route.length,3),[round(route.difference(cu[j,'GND']).length,3) for j in refs])
 for net in ['USB_DP','USB_DN']:
  for l,n,a,b,w,u in ls:
   if n==net and l==1 and a[1]>65:
    length=sum(math.dist(x,y)for L,m,x,y,w1,uu in ls if m in [n,n+'_MCU'] and not (L==1 and x[1]>65))- (0 if a[0]<160 else next(math.dist(x,y)for x,y,w,uid in gr[15,n]if x[0]<160))+math.dist(a,b)
    print(n,a,round(length,4))
support(copper,tracks)
print(len(origconn),Counter(tuple(o)for o in origconn.values()),len(be),len(bs),min((q[0],n,p)for l,n,p,h,q,ar in be))
print('loose',[(l,n,p)for l,n,p,h in beends if h=='-'])
tips=tiplist(copper,tracks,90.05)
print('tips',len(tips),Counter((n,a)for l,n,p,a,h in tips if not h or a<89.95))
print([v for v in tips if v[3]<89.95 or not v[-1]][:20])
print('pure',[(l,sum(1 for p in concave(copper[l,'GND']))) for l in layers])
print('GND',[(id,p['netName'])for id,p in A['POUR'].items()])
old=zipfile.ZipFile(k/'fab/48be21ff/KWB_Gerber.zip')
def mask(z,sf):
 s=z.read(next(x for x in z.namelist() if x.endswith('.'+sf))).decode()
 aps=dict(re.findall(r'%ADD(\d+)(.*?)\*%',s));reg=None;shapes=[];labels=[]
 for row in s.splitlines():
  if row.startswith('G54D'):ap=aps[row[4:-1]]
  elif row=='G36*':reg=[]
  elif row=='G37*':shapes.append(Polygon(reg).buffer(0));labels.append(tuple(reg));reg=None
  elif row.startswith('G01'):
   x,y,c=map(int,re.fullmatch(r'G01X(\d+)Y(\d+)D0([123])\*',row).groups());p=(x/1e5,y/1e5)
   if c==3:
    labels.append((p,ap))
    if ap.startswith('RoundRect'):
     d,h,w,*_=map(float,ap.split(',')[1].split('X'));h=abs(h);w=abs(w)
     sh=box(p[0]-h,p[1]-w,p[0]+h,p[1]+w).buffer(d/2,48)
    else:sh=flash(p,ap)
    shapes.append(sh)
   else:reg.append(p)
 return shapes,Counter(labels)
drill=z.read('Drill_PTH_Through_Via.DRL').decode()
holes=[]
for row in drill.splitlines():
 if re.fullmatch(r'T\d+',row):rad=float(re.search(row+r'C([.\d]+)',drill).group(1))/2
 if row.startswith('X'):holes.append((tuple(map(float,row[1:].split('Y'))),rad))
assert len(holes)==88
for sf in ['GTP','GTS','GBS']:
 shapes,labels=mask(z,sf);os,ol=mask(old,sf)
 print(sf,len(shapes),'diff',len(ol-labels),list((labels-ol).keys())[:3],list((ol-labels).keys())[:3])
 dd=sorted((round(Point(p).distance(g)-r,6),p)for p,r in holes for g in shapes)
 print('over',sum(d<=0 for d,p in dd),dd[:4])
for l in [1,15,16,2]:
 print('edge',l,min((g.distance(LineString([(0,0),(0,75.2),(174,75.2),(174,0),(154.039,0),(154.039,6),(139.039,6),(139.039,0),(0,0)])),n)for (L,n),g in copper.items()if L==l))
for net in ['USB_DP','USB_DN']:
 line=LineString([(164.98824 if net=='USB_DP' else 165.49624,y)for y in [30.988,65.532]])
 print('trunk',net,line.distance(copper[15,'GND'])-.1143)
 for L in [1,16]:
  print('under',L,line.difference(copper[L,'GND']).length, line.difference(copper[L,'GND']).bounds)
print('angles')
for p,a,b,c in concave(copper[1,'GND'],90.05):
 if any(math.dist(pos,p)<.00001 for l,n,pos,ang,h in tips if not h or ang<89.95): print(p,a,b,c)
print('U1',[(p,g.bounds)for l,n,p,g,h in pads if h=='U1.41'])
print('smallholes',[(round(Polygon(r).area,7),pct(Polygon(r).centroid.coords[0])) for g in get_parts(copper[1,'GND']) for r in g.interiors if Polygon(r).area<.05][:15])
print('patch coverage')
rootplan=read(root/'方案.json')
for q in rootplan['top_copper_only']:
 g=Polygon(q['outline']);print(q['id'],g.area,g.difference(copper[1,'GND']).area)
gnd=copper[1,'GND']
polys=[Polygon(q['outline'])for q in rootplan['top_copper_only'][1:]]
polys+=[box(164.23313,15.73,165.13313,15.88)]
trial=unary_union([gnd,*polys])
cu2=dict(copper);cu2[1,'GND']=trial
def bad(cs):return [(pct(p),a,h)for l,n,p,a,h in cs if a<89.95 or not h]
post=tiplist(cu2,tracks,90.05)
print('new tips',len(post),bad(post))
print('trial',[(p,ang) for p,ang,*_ in concave(trial,90.05)if 164<p[0]<165.5 and 15.5<p[1]<16.2])
print('loc',[(p,ang)for p,ang,*_ in concave(gnd,110)if 164<p[0]<165.5 and 15.5<p[1]<16.2])
print('distance',[(g.difference(gnd).area,min((g.distance(g1),n)for (l,n),g1 in copper.items() if l==1 and n!='GND'))for g in polys])

for l,n,p,g,h in vias:
 if l==1 and 'USB' in n:
  print(n,p,'GND vias',sorted((round(math.dist(p,q),2),q)for L,N,q,_,_ in vias if L==1 and N=='GND')[:2], 'pins',sorted((round(math.dist(p,q),2),hh)for L,N,q,_,hh in pads if L==1 and N=='GND' and (hh.startswith('SW')or hh.startswith('J1.')))[:2])
print('smallholesAll',[(l,round(Polygon(r).area,7),pct(Polygon(r).centroid.coords[0])) for l in layers for g in get_parts(copper[l,'GND']) for r in g.interiors if Polygon(r).area<.01][:20])
print('viaDia',Counter((mil(v['holeDiameter']),mil(v['viaDiameter']))for v in A['VIA'].values()))

print('via min edge',min(math.dist(p,q)-r-r1 for (p,r),(q,r1) in it.combinations(holes,2)))
print('4layer',Counter(l for l,n,p,h,q,arms in be),Counter(l for l,n,p,h,q,arms in be for a in q))
print('zone holes',[(pct(Polygon(r).centroid.coords[0]),Polygon(r).area,Polygon(r).bounds)for g in get_parts(gnd)for r in g.interiors if Polygon(r).area<.01])
print('usb',[(l,n,p,h)for l,n,p,g,h in pads if l==1 and h.startswith('J1.')and n=='GND'])
print('via count',len(vias))
print('ignored',[(x[1],x[6])for x in data if x[1].endswith('_999')][:6])
print('trial components',len(list(get_parts(trial))),len(list(get_parts(gnd))))

def writecsv(name,fields,rs):
 with (repo/name).open('w',encoding='utf-8-sig',newline='')as ff:
  wr=csv.writer(ff);wr.writerow(fields);wr.writerows(rs)
writecsv('01_走线节点.csv',['层','网络','X_mm','Y_mm','焊盘或过孔','线臂数','角度对数','全部夹角_deg'],[[layers[l],n,*pct(p),h,len(arms),len(q),' / '.join(map(str,q))]for l,n,p,h,q,arms in be])
writecsv('02_铜边凹口.csv',['层','网络','X_mm','Y_mm','凹口_deg','接触对象','分类'],[[layers[l],n,*pct(p),a,' '.join(h),'锐角' if a<89.95 else ('焊盘或孔接入' if h else '线接地铜')]for l,n,p,a,h in tips])
writecsv('03_全网连通.csv',['网络','网表引脚','走线段','过孔','铜连通分量','含焊盘分量'],[[n,sum(nn==n for pin,nn in expected),sum(row[1]==n for row in tracks),sum(v['netName']==n for v in A['VIA'].values()),*values]for n,values in origconn.items()])
writecsv('04_过孔.csv',['网络','X_mm','Y_mm','孔径_mm','孔边至顶阻焊开窗_mm','孔边至顶钢网开窗_mm'],[[next(n for l,n,q,_,_ in vias if l==1 and math.dist(p,q)<.0001),*p,r*2,*[round(min(Point(p).distance(g)for g in maskset)-r,6)for maskset in (s1,s2)]]for s1,s2 in [(mask(z,'GTS')[0],mask(z,'GTP')[0])]for p,r in holes])
print('GND notches',sum(1 for p,*_ in concave(gnd)),sum(1 for p,*_ in concave(trial)))
print('new small holes',[(round(Polygon(r).area,7),pct(Polygon(r).centroid.coords[0])) for g in get_parts(trial)for r in g.interiors if Polygon(r).area<.01])
print('Y verts',[v for v in be if v[1]=='GND' and 164<v[2][0]<165])
for nm in ('GKO','GTS','GTP','GBS','DRL'):
 for name in z.namelist():
  if name.endswith('.'+nm) and nm in ['GKO','DRL']:
   clean=lambda arc:[row for row in arc.read(name).decode().splitlines()if row and not row.startswith(('G04',';','%ADD11C,'))]
   assert clean(z)==clean(old)
print('mask flash/region equality',all(mask(z,sf)[1]==mask(old,sf)[1] for sf in ['GTS','GTP','GBS']))
print('via position and diameter match',all(any(math.dist(p,(mil(v['centerX']),mil(v['centerY'])))<.00002 and abs(2*r-mil(v['holeDiameter']))<.00001 for v in A['VIA'].values())for p,r in holes))
print('usb equal segments',Counter(q[0] for q in tracks))
print('for reference only',Counter(h for l,n,p,a,hh in tips for h in hh if h=='via'))
print('USB same gap',[(y, [round(Point(x,y).distance(copper[15,'GND'].intersection(LineString([(160,y),(169,y)])))-.1143,5)for x in (164.98824,165.49624)])for y in (32,48,65)])
print('old positions',len(list(csv.reader((root/'01_80个问题位置.csv').open(encoding='utf-8-sig'))))-1)
print('drill mask and copper',len(data))
print('comparison',[(ty,len(A[ty]),A[ty]==parse(t.parent/'backup_official/PCB1_48be21ff_official_before_zerocorner.epcb2')[ty])for ty in ['COMPONENT','VIA','PAD_NET']])
print('trial results',geomcheck(cu2)[0])
(repo/'05_局部补铜试算.json').write_text(json.dumps(dict(note='仅离线试算，沿用原焊盘、钢网和阻焊，需在副本上重建、DRC、复扫 Gerber。顶视图板左下原点，向右X正，向上Y正。',pcb=md(f),gerber=md(fab/'KWB_ZC_Gerber'),layer='Top',net='GND',units='mm',regions=[dict(label=id,vertices=[pct(p)for p in poly.exterior.coords],increment_mm2=round(poly.difference(gnd).area,9))for id,poly in zip(['Z2','Z3','Z4','Z5','U1.41-edge'],polys)]),ensure_ascii=False,indent=2),encoding='utf8')
def diagram(x,y,w,patches,view):
 h=w*.58
 crop=box(x-w/2,y-h/2,x+w/2,y+h/2)
 def xy(p):return ((p[0]-x)/w*500+250,145-(p[1]-y)/w*500)
 def paths(g,color):
  shapes=[]
  for part in get_parts(g.intersection(crop)):
   if part.geom_type!='Polygon':continue
   path=''.join('M'+'L'.join('%.4f,%.4f'%xy(p)for p in ring.coords)+'Z'for ring in [part.exterior,*part.interiors])
   shapes.append(f'<path fill="{color}" fill-rule="evenodd" d="{path}"/>')
  return ''.join(shapes)
 out='<svg viewBox="0 0 500 290" xmlns="http://www.w3.org/2000/svg"><rect width="500" height="290" fill="#122a3c"/>'
 out+=paths(gnd,'#87cabc')
 if view:
  for j in patches:out+=paths(polys[j].difference(gnd),'#ffbf4b')
 else:
  for p in [p for l,n,p,a,hs in tips if not hs or a<89.95]+[(134.48671,40.86951)]:
   if not crop.contains(Point(p)):continue
   a,b=xy(p)
   out+=f'<circle cx="{a}" cy="{b}" r="17" fill="none" stroke="#ff5450" stroke-width="3"/>'
 return out+'</svg>'
body=''
for desc,x,y,w,patches in [('U1.41 · 靠左的尖口',164.24441,15.79712,.092,[4]),('U1.41 · 靠右的尖口',165.12055,15.79712,.092,[4]),('Z2 + Z3 · 地线接入铺铜',129.64346,38.1,1.10,[0,1]),('Z4 · 地线接入铺铜',138.35652,38.73754,.87,[2]),('Z5 · 封闭微缝',134.48671,40.86951,.146,[3])]:
 body+=f'<h2>{desc}</h2><p>中心 ({x:.5f}, {y:.5f}) mm　·　视野宽 {w:.3f} mm</p><section><div>实际导出{diagram(x,y,w,patches,0)}</div><div>补铜试算{diagram(x,y,w,patches,1)}</div></section>'
(repo/'局部铜形对比.html').write_text("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>顶层 GND 复核</title><style>body{max-width:1020px;margin:auto;padding:24px;background:#f5f7f6;font:16px/1.7 'Microsoft YaHei',sans-serif;color:#173546}section{display:grid;grid-template-columns:1fr 1fr;gap:14px}h2{margin:26px 0 0;font-size:20px}p{margin:5px 0}svg{width:100%;display:block;border-radius:9px;margin-top:5px}div{font-weight:bold}@media(max-width:650px){section{grid-template-columns:1fr}}@media print{section{break-inside:avoid}h2,p{break-after:avoid}}</style><h1>顶层 GND 局部放大图</h1>2EEBCF93　/　2026-12-14　/　板左下角为原点，向上为 Y 正方向。<p>青色为 Gerber 重建的地铜，深蓝为局部无地铜处，红圈标位置，橙色为建议新增的地铜。各组放大倍数不同，均为钻孔前顶层铜图形。试算未改工程，也不表示板厂成品能保留这么小的缝。</p>"""+body+'</html>',encoding='utf8')
