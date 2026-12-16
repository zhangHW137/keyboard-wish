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
import itertools as it,csv
from collections import defaultdict,Counter
root=k/'reviews/PCB全板零直角专项_48be21ff_20261214'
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
def vec(a,b,t):return pct([x+t*(y-x)/math.dist(a,b)for x,y in zip(a,b)])
def sid(l,n,a,b,w):return (l,n,*sorted([pct(a),pct(b)]),w)
orig={sid(l,n,a,b,w):u for l,n,a,b,w,u in tracks}
new=[]
def add(l,n,pts,w=.254):
 for a,b in it.pairwise(pts):
  a=pct(a);b=pct(b);assert a!=b
  new.append((l,n,a,b,w,orig.get(sid(l,n,a,b,w),'new')))
def chain(n,pts,w=.254):add(1,n,pts,w)
def outside(x,y):return x>160 and 12<y<18
# U1.41 solid GND land using copper only, not a solder mask edit
zone=Polygon([(162.20,14.5),(162.95,13.51),(166.39,13.51),(167.19,14.5),(167.19,16.23),(166.39,17.19),(162.95,17.19),(162.20,16.23)])
cut={};ignored=set()
for l,n,p,h,angs,arms in be:
 if not any(cls(a)=='R' for a in angs) or h!='-'or len(arms)>2:continue
 if l==1 and (n.startswith('ROW') or n in ['3V3','REXT','COL1']):continue
 d=.254
 if n in ('LCD_SDA','LCD_SCL'):d=.508
 if n.startswith('COL')and l==2:d=.254
 if n=='BL_A':d=.381
 if l==2 and (n=='EN' or n=='COL5' and p[1]==19.05):d=.127
 pi,pj=[vec(p,q,d)for q in arms]
 for q,i in zip(arms,[pi,pj]):cut[l,n,p,q]=i
 add(l,n,[pi,pj],next(w for a,b,w,u in gr[l,n]if p in (a,b)))
for l,n,a,b,w,u in tracks:
 if l==1:
  if n.startswith('COL') and a[0]>170:
   chain(n,[a,(b[0],a[1])],w);continue
  if n in ('LCD_SDA','LCD_SCL') and a[0]==152.908:
   chain(n,[a,(b[0],a[1])],w);continue
  if n=='GND' and a[1]<35 and a[0]<160 and b not in [(138.7094,18.5166),(139.0142,13.4874),(150.1648,9.398)]:
   chain(n,[(a[0],b[1]) if abs(a[0]-b[0])>.5 else (b[0],a[1]),b],w);continue
  if n.startswith('K'):
   x=b[0]+2.4;chain(n,[b,(x,b[1]),(x+a[1]-b[1],a[1]),a]);continue
  if n=='GND'and (outside(*a)or a[1]>35 or b in [(138.7094,18.5166),(139.0142,13.4874),(150.1648,9.398)]):continue
  if n.startswith('ROW') and a[0]<120:continue
  if n in ('3V3','VBUS','REXT','BL_EN','LEDK'):continue
  if n=='EN' and a[0]<170:continue
  if n=='COL1' and 141<a[0]<150:continue
  if n=='BL_A' and (a in [(137.414,27.178),(140.462,30.226),(136.906,26.67),(136.99998,23.85568),(136.906,26.162)]):continue
  if n=='USB_DN_MCU':continue
 if l==2 and n=='3V3' and a[0]<150:continue
 if l==15 and n.startswith('COL')and a[0]==155.956:b=(round(b[0]-.01143,5),b[1])
 aa=cut.get((l,n,a,b),a);bb=cut.get((l,n,b,a),b)
 add(l,n,[aa,bb],w)
for i in range(4):
 n='ROW'+str(i)
 cols=sorted([(a,b)for a,b,w,u in gr[1,n]if a[0]<115 and a[0]==b[0]])
 assert len(cols)==6
 y=cols[0][1][1]
 x=cols[0][0][0]
 path=[cols[0][0],(x,y-.508),(x+.508,y)]
 for start,stop in cols[1:5]:
  x=start[0];mid=(x,y-.381)
  path.extend([(x-.66,y),mid,(x+.66,y)])
  chain(n,[start,mid])
 x=cols[-1][0][0];via=next(p for L,N,p,s,h in vias if L==1 and n==N and p[0]<120)
 sign=1 if i<3 else -1
 path.extend([(x-.508,y),(x,y-.508),(x,via[1]+.25),(x+sign*.25,via[1]),via])
 chain(n,path)
chain('COL1',[(141.224,8.89),(141.986,8.89),(142.748,8.128)])
chain('BL_A',[(136.906,26.162),(136.906,26.826)])
chain('BL_A',[(140.462,30.226),(138.096,27.86),(138,27.50),(137.32,27.24),(136.906,26.826)])
chain('BL_A',[(138,27.50),(138.411,27.178),(141.986,27.178)])
chain('USB_DN_MCU',[(171.66336,28.194),(172.55211,28.194),(173.18711,27.559),(173.18711,23.24862),(172.80611,22.86762),(171.9326,22.86762)],.2286)
chain('REXT',[(141.986,24.892),(136.906,24.892),(136.398,25.4),(136.398,25.908),(136.144,26.162)])
chain('EN',[(144.018,13.97),(144.018,12.7),(144.018,10.96),(143.70,10.64),(143.70,9.588),(143.002,8.89)])
chain('EN',[(144.018,10.96),(144.444,10.714),(146.522,8.636),(150.495,8.636),(151.003,9.144),(151.003,12.573),(145.003,18.573),(144.018,18.573)])
chain('BL_EN',[(136.144,18.034),(136.144,16.035),(135.89,15.781),(135.89,13.97)])
chain('BL_EN',[(136.144,16.035),(136.9,15.5985),(137.2585,15.24),(146.05,15.24),(149.098,12.192)])
chain('BL_EN',[(171.9326,17.78),(173.228,17.78)])
chain('LEDK',[(137.15,38.86454),(137.15,28.946),(135.382,27.178),(135.382,21.186),(136.568,20),(136.972,20)])
def pw(n,pts):chain(n,pts,.508)
pw('3V3',[(118.11,13.97),(118.872,14.732),(118.872,14.986),(119.126,15.24),(123.24,15.24),(123.952,15.00),(124.57,15.618),(124.57,17.636),(125.73,18.796),(125.73,20.574),(125.19,21.114),(124.79,21.78)])
pw('3V3',[(123.952,15.0),(123.952,13.97)])
pw('3V3',[(118.03126,22),(122.82,22),(123,22.23),(124.79,21.78),(125.0,22.098),(127.508,22.098)])
pw('3V3',[(123,22.23),(122.682,22.987),(122.428,22.987),(121.539,23.876),(121.539,24.638),(129.54,32.639),(133.858,32.639),(135.382,34.163),(135.382,35.306),(135.70599,35.62999),(135.70599,38.86454)])
pw('3V3',[(138.938,22.098),(144.907,16.129),(146.431,16.129),(149.86,12.7),(149.86,11.684),(149.606,11.43),(147.32,11.43),(147.066,11.176),(147.066,9.906)])
add(2,'3V3',[(147.066,11.176),(147.32,11.43),(153.67,11.43)],.508)
pw('3V3',[(171.9326,8.89),(173.228,8.89)])
pw('VBUS',[(129.032,20.066),(129.032,24.655),(129.032,24.97),(129.794,25.732),(129.794,26.289)])
pw('VBUS',[(129.032,24.97),(128.672,25.101),(124.669,25.101),(123.952,24.384)])
pw('VBUS',[(137.95,25.908),(138.938,25.908),(139.319,26.289),(141.859,26.289)])
pw('VBUS',[(145.161,26.289),(144.48,26.289),(144.018,26.025),(144.018,24.892)])
pw('VBUS',[(144.018,26.025),(143.60,26.26633),(143.60,26.78),(144.018,27.198),(144.018,53.848),(157.607,67.437),(157.607,68.50491)])
chain('VBUS',[(157.607,68.50491),(157.607,69.24),(159.04479,70.67779),(160.96221,70.67779),(162.4,69.24),(162.4,68.50491)])
chain('GND',[(137.85,38.86454),(138.93546,38.86454),(139.7,38.1)])
chain('GND',[(134.45,38.86454),(134.45,36.746),(134.62,36.576)])
chain('GND',[(135.05,38.86454),(135.05,41.02),(134.62,41.148)])
chain('GND',[(130.15,38.1),(128.27,38.1)])

chain('GND',[(137.95,18.05),(138.48,18.05),(138.7094,18.5166)],.3048)
chain('GND',[(138,13.87),(138.75,13.87),(139.0142,13.4874)],.3048)
chain('GND',[(149,9.398),(150.1648,9.398)],.3048)

an,ae=nodecheck(new)
verdict(an)
print('bad angles',[(n,p,q) for l,n,p,h,q,arms in an if min(q)<=90.05])
print('loose',[(l,n,p)for l,n,p,h in ae if h=='-'])
def build(lines,fill=True,new=False):
 ds=defaultdict(list)
 for l,n,a,b,w,u in lines:ds[l,n].append(LineString((a,b)).buffer(w/2,48))
 for l,n,p,s,h in pads+vias:ds[l,n].append(s)
 if new:ds[1,'GND'].append(zone)
 if fill:
  for l,g in planes.items():ds[l,'GND'].append(g)
 return {key:unary_union(v)for key,v in ds.items()}
def gaps(cu,threshold=.151):
 for (l,n),s in cu.items():
  for (L,m),g in cu.items():
   if l!=L or m<=n:continue
   if s.distance(g)<threshold:print('gap',l,n,m,round(s.distance(g),4),*(pct(tuple(p.coords)[0]) for p in nearest_points(s,g)))
cc=build(new,False,True)
gaps(cc)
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
def recu(base,ls):
 c=dict(base)
 for l in layers:
  moved=unary_union([LineString([a,b]).buffer(w/2+.254,32)for L,n,a,b,w,u in ls if l==L and n!='GND' and u=='new'])
  pl=planes[l].difference(moved)
  c[l,'GND']=unary_union([c[l,'GND'],pl])
 return c
cn=recu(cc,new)

def flare(x,y,sx,sy):
 return Polygon([(x-.05*sx,y-.05*sy),(x-.05*sx,y+.17*sy),(x+.17*sx,y-.05*sy)])
zones=[zone,flare(129.64346,37.973,1,-1),flare(129.64346,38.227,1,1),flare(138.35652,38.73754,-1,-1),box(134.40,40.855,134.55,40.935)]
rawislands=[]
for l in layers:
 via_or_pin=[Point(p)for L,N,p,s,h in vias+pads if l==L and N=='GND']
 keep=[]
 for g in get_parts(cn[l,'GND']):
  if any(g.covers(q)for q in via_or_pin):keep.append(g)
  else:rawislands.append((l,g))
 cn[l,'GND']=unary_union(keep+(zones[1:]if l==1 else []))
print('iso discard',[(l,g.area,g.bounds)for l,g in rawislands])
pre_tips=tiplist(copper,tracks,90.05)
post_tips=tiplist(cn,new,90.05)
print('tip check',[(n,pct(p),a,h)for l,n,p,a,h in post_tips if not h or a<89.95][:10],len(post_tips))
print('enclosed slivers',[(l,pct(Polygon(r).centroid.coords[0]),Polygon(r).area)for l in layers for g in get_parts(cn[l,'GND'])for r in g.interiors if Polygon(r).area<.01])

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
simmin,simconn=geomcheck(cn)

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
support(copper,tracks);support(cn,new)
print('network stats',len(tracks),len(new),sum(u=='new'for *_,u in new),sum(math.dist(a,b)for l,n,a,b,w,u in tracks),sum(math.dist(a,b)for l,n,a,b,w,u in new))
print('length',[(n,round(sum(math.dist(a,b)for l,N,a,b,w,u in tracks if N==n),2),round(sum(math.dist(a,b)for l,N,a,b,w,u in new if N==n),2))for n in ['COL1','ROW0','3V3','EN','GND','VBUS','BL_A']])

def table(file,head,rows):
 with (root/file).open('w',encoding='utf-8-sig',newline='')as ff:
  ww=csv.writer(ff);ww.writerow(head.split());ww.writerows(rows)
def co(p):return f'{p[0]:.5f}, {p[1]:.5f}'
def angles(q):return ' / '.join(f'{v:.3f}' for v in q)
def right(q):return sum(abs(v-90)<=.05 for v in q)
def acute(q):return sum(v<89.95 for v in q)
def priority(l,n,p,h):
 if n=='GND':return 'U1.41 网格改为 Z1 实心 GND，禁止改变阻焊和钢网'
 if n.startswith('ROW'):return '行线中部对称 Y 接'if 30<p[0]<100 else '行线端部斜切，末列同时整理焊盘引出'
 if n=='COL1'and l==1:return '三处阶梯整体改成一根斜线'
 if n.startswith('COL'):return '斜切并统一内层端点' if l==15 else '缩短直角两臂并加入斜线'
 if n.startswith('LCD'):return '时钟数据同步斜切，复核回流地'if l==16 else 'LCD 控制线成组斜切'
 if n=='3V3':return '保持 20 mil，重整供电分叉和过孔接入'
 if n=='VBUS':return '调整供电分叉和出线，保留 VBUS 换层过孔'
 if n=='EN':return '改为钝角分叉，保留 TP2 和复位电容'if l==1 else '过孔旁双 45°'
 if n=='REXT':return '合并细碎折段接 U3.6'
 if n=='BL_A':return '背光支路改为钝角分叉，清除重叠短线'if p[0]<138 else '背光支路倒角'
 return '栅极和下拉支路改 Y 接'if l==1 else '背光使能线双 45°'
def ids(l,n,p,lines):
 return ' '.join(str(u)for L,N,a,b,w,u in lines if l==L and n==N and LineString([a,b]).distance(Point(p))<.000001)
smap={(l,n,p):q for l,n,p,h,q,ar in bs}
issues=sorted([v for v in be if min(v[4])<=90.05],key=lambda r:(list(layers).index(r[0]),r[1],-r[2][1],r[2][0]))
indexed=[(f'P{i:02d}',*v)for i,v in enumerate(issues,1)]
keepids=set(u for *_,u in new if u!='new')
def code(i):return f'T{i:03d}'
dropped=[u for *_,u in sources if u not in keepids]
def near(l,n,p):
 return ', '.join(code(i) for i,(L,N,a,b,w,u)in enumerate(new,1) if l==L and n==N and u=='new' and LineString([a,b]).distance(Point(p))<1.6) or 'Z1'
table('01_80个问题位置.csv','编号 层 网络 X_mm Y_mm 焊盘或过孔 Gerber全部夹角_deg 源文件全部夹角_deg 直角对数 锐角对数 方案 附近候选段 源线ID',[[idx,layers[l],n,*p,h,angles(q),angles(smap[l,n,p]),right(q),acute(q),priority(l,n,p,h),near(l,n,p),ids(l,n,p,sources)]for idx,l,n,p,h,q,arms in indexed])
table('02_全节点逐对核查.csv','对象 层 网络 X_mm Y_mm 焊盘或过孔 方向数 全部夹角_deg 直角对数 锐角对数 邻点_mm',[[name,layers[l],n,*p,h,len(ar),angles(q),right(q),acute(q),' | '.join(map(co,ar))]for name,nd in [('PCB',bs),('Gerber',be),('方案',an)] for l,n,p,h,q,ar in nd])
table('03_原工程线段.csv','源ID 层 网络 起X_mm 起Y_mm 止X_mm 止Y_mm 宽_mm 长_mm 输出情况 处置',[[u,layers[l],n,*a,*b,w,round(math.dist(a,b),6),'Gerber' if u in found else 'U1.41极短段','原位保留'if u in keepids else '由方案替换'] for l,n,a,b,w,u in sources])
table('04_全板候选线段.csv','编号 层 网络 起X_mm 起Y_mm 止X_mm 止Y_mm 宽_mm 长_mm 原ID或新增',[[code(i),layers[l],n,*a,*b,w,round(math.dist(a,b),6),u]for i,(l,n,a,b,w,u)in enumerate(new,1)])
table('05_铜边复核.csv','对象 层 网络 X_mm Y_mm 内凹夹角_deg 接触对象 处置',[[mode,layers[l],n,*pct(p),ang,' / '.join(h)or '线或覆铜','焊盘正交入线'if ang==90 and h and h[0]!='via' else '核对接入或填角'] for mode,tt in [('Gerber',pre_tips),('方案',post_tips)] for l,n,p,ang,h in tt])
def length(ls,n):return round(sum(math.dist(a,b)for l,N,a,b,w,u in ls if N==n),5)
table('06_54网逐网复审.csv','网络 具名引脚数 过孔数 原线总长_mm 方案总长_mm 原直角位置 原锐角位置 方案直角位置 方案锐角位置 原含焊盘连通组 方案含焊盘连通组',[[n,sum(N==n for pin,N in actual),sum(l==1 and N==n for l,N,p,s,h in vias),length(tracks,n),length(new,n),*[sum(N==n and f1(q)>0 for l,N,p,h,q,ar in nd)for nd in [be,an]for f1 in (right,acute)],origconn[n][1],simconn[n][1]] for n in sorted(origconn)])
table('07_过孔和焊盘.csv','层 网络 焊盘或过孔 X_mm Y_mm 原触及线段数 方案触及线段数',[[layers[l],n,h,*p,*[sum(l==L and n==N and LineString([a,b]).distance(s)<=w/2 for L,N,a,b,w,u in ls)for ls in (tracks,new)]]for l,n,p,s,h in pads+vias])
plan={'revision':md(f),'status':'offline simulation only','gerber_sha256':manifest['sha256']['KWB_Gerber.zip'],'units':'mm','origin':'board lower left, +Y up, top view for every layer','layers':layers,'keep_source_ids':sorted(keepids),'superseded_source_ids':dropped,'complete_centerlines':[{'id':code(i),'layer':l,'net':n,'start':a,'end':b,'width':w,'source':u} for i,(l,n,a,b,w,u) in enumerate(new,1)],'top_copper_only':[{'id':f'Z{i}','layer':1,'net':'GND','outline':[pct(pt) for pt in g.exterior.coords]}for i,g in enumerate(zones,1)],'repour':'Rebuild all GND pours in EDA, discard floating copper, verify netlist and clearances. Keep pad, drill, mask and paste geometry unchanged.','simulation_discarded_island_bbox_mm':[g.bounds for l,g in rawislands]}
(root/'方案.json').write_text(json.dumps(plan,indent=2,ensure_ascii=False),encoding='utf8')
assert len(issues)==80 and len(set((l,n,p)for l,n,p,h,q,ar in bs+be if q[0]<=90.05))==80
assert len(set(dropped))==255 and len(keepids)==169 and len(new)==532
assert len(origconn)==len(simconn)==54 and all(r==[1,1]for r in simconn.values())
assert min(q[0]for l,n,p,h,q,ar in an)>104 and not any(h=='-'for l,n,p,h in ae)
assert all(a==90 and h and h[0]!='via'for l,n,p,a,h in post_tips)
assert min(d[0] for d in simmin.values())>=.15
print('table_ok',len(issues),len(pre_tips),len(post_tips),len(keepids),len(dropped))
print('ids',[(idx,n,p) for idx,l,n,p,h,q,ar in indexed if n in ('BL_A','EN','COL1','3V3','LCD_SCL','VBUS')or n=='GND' and p[0]>164 and p[1]>15 and p[1]<16])

from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
import base64
def drawpair(l,n,p,width=4.2):
 W,H=650,330;cx,cy=p;fac=W/width
 rect=box(cx-width/2,cy-H/2/fac,cx+width/2,cy+H/2/fac)
 def proj(u):return (round(W/2+(u[0]-cx)*fac),round(H/2-(u[1]-cy)*fac))
 def show(cu,ls,accent,before):
  im=Image.new('RGB',(W,H),'#11283A');dr=ImageDraw.Draw(im)
  for (L,N),g in cu.items():
   if l!=L or not rect.intersects(g):continue
   color=accent if N==n else '#32546A' if N=='GND'else '#6B8190'
   mask=Image.new('L',(W,H),0);m=ImageDraw.Draw(mask)
   for sh in sorted(get_parts(rect.intersection(g)),key=lambda e:-e.area):
    if sh.geom_type!='Polygon':continue
    m.polygon([proj(q)for q in sh.exterior.coords],fill=255)
    for hh in sh.interiors:m.polygon([proj(q)for q in hh.coords],fill=0)
   im.paste(color,(0,0,W,H),mask)
  for L,N,P,s,h in pads+vias:
   if L!=l or not rect.intersects(s):continue
   dr.line([proj(q)for q in s.exterior.coords],fill='#fff7d8'if N==n else '#89a7b6',width=2)
   if h=='via' or h.startswith('SW'):
    X,Y=proj(P)
    r=(.1 if s.bounds[2]-s.bounds[0]<.5 else .1524)*fac if h=='via'else .75*fac
    dr.ellipse((X-r,Y-r,X+r,Y+r),fill='#11283a')
  for L,N,a,b,w,u in ls:
   if N==n and L==l:dr.line([proj(a),proj(b)],width=2,fill='#623617'if before else '#005350')
  if before:dr.ellipse((W/2-24,H/2-24,W/2+24,H/2+24),outline='#ff443d',width=5)
  return im
 both=Image.new('RGB',(W*2+10,H),'white')
 both.paste(show(copper,tracks,'#ffbd69',True),(0,0));both.paste(show(cn,new,'#61d3b5',False),(W+10,0))
 return both
def pic(im):
 bio=BytesIO();im.save(bio,'PNG');return 'data:image/png;base64,'+base64.b64encode(bio.getvalue()).decode()
body=[];previews={}
def span(l,n,p):
 return 7.4 if n=='GND' else 5.6 if n.startswith('ROW') else 3.1 if n=='COL1'and l==1 else 5.5
for idx,l,n,p,h,q,ar in indexed:
 w=span(l,n,p);im=drawpair(l,n,p,w)
 if idx in ['P07','P11','P19','P26','P67']:previews[idx]=(im,n,l)
 body.append(f'<article id="{idx}"><h2><b>{idx}</b>　{layers[l]}　{n}　<small>({co(p)}) mm　·　单图宽 {w} mm</small></h2><p>投板内角 {angles(q)}°　|　{h if h!="-" else "线间"}　|　{priority(l,n,p,h)}</p><img loading="lazy" alt="{idx} 实际与候选对比" src="{pic(im)}"><footer>左侧为投板铜形　／　右侧为离线方案　 ·　 附近候选段 {near(l,n,p)}　<a href="#top">返回目录</a></footer></article>')
extra=[('X01',1,'USB_DN_MCU',(172.68305,23.0332),3.2,'D− 进入 U1.13，改动两个弯点抵消线长差'),('X02',1,'BL_EN',(137.24,16.24),6.8,'此处试让铜时出现孤岛，方案图已剔除'),('X03',1,'GND',(134.60,37.158),4.8,'LCD1.5 与 LCD1.6 同网，保留地过孔，分开引线'),('X04',1,'VBUS',(157.607,69.15379),4.6,'J1 电源口垂直出脚后斜切，注意定位孔间距'),('X05',1,'K00',(18.065,64.267),5.2,'24 组二极管以 K00 为例，改为垂直于焊盘边入线'),('X06',15,'COL5',(148.34171,22.352),1.7,'中心线中间原有 0.01143 mm 间断，铜有重叠，方案统一端点')]
for idx,l,n,p,w,desc in extra:
 im=drawpair(l,n,p,w);body.append(f'<article id="{idx}"><h2><b>{idx}</b>　{layers[l]}　{n}　<small>({co(p)}) mm　·　单图宽 {w} mm</small></h2><p>{desc}</p><img loading="lazy" alt="{idx} 附加检查" src="{pic(im)}"><footer>左侧为投板铜形　／　右侧为离线方案　 <a href="#top">返回目录</a></footer></article>')
 if idx=='X01':previews[idx]=(im,n,l)
links=' '.join(f'<a href="#{idx}">{idx} {n}</a>'for idx,l,n,*other in indexed+extra)
page="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>键盘 PCB · 全板走线对照</title>
<style>body{margin:auto;max-width:1220px;font:16px/1.6 "Microsoft YaHei",sans-serif;background:#edf3f7;color:#102a42;padding:18px}header,article{padding:20px;background:white;margin:18px 0;border-radius:14px;break-inside:avoid}nav{display:flex;gap:5px;flex-wrap:wrap}a,b{color:#016a64}nav a{font-size:13px;text-decoration:none;padding:6px;background:#edf6f5;border-radius:4px}article:target{box-shadow:inset 0 0 0 3px #009e88}h2{margin:0;font-size:21px}small,footer{color:#486576;font-weight:400}img{display:block;width:100%;margin-bottom:8px}footer{font-size:14px}header{border-top:7px solid #008678}footer a{float:right}</style>
<header id="top"><h1>80 处走线问题和 6 个补充样例</h1><p>会计键盘　·　48be21ff　·　2026-12-14<br>左侧橙色为原版 Gerber，红圈为检查中心。右侧绿色为拟议铜形，使用局部模拟地铜。深细线是走线中心，白线是焊盘及过孔边界，全部按顶视方向。图中未画阻焊或钢网。改后必须在 EDA 重铺并检查。</p><nav>"""+links+'</nav></header>'+''.join(body)+'</html>'
(root/'逐点对照.html').write_text(page,encoding='utf8')
summary=Image.new('RGB',(1500,1660),'#eef3f7')
dd=ImageDraw.Draw(summary)
def txt(x,y,t,sz,col='#162e42',bold=False):
 dd.text((x,y),t,anchor='lm',font=ImageFont.truetype('C:/Windows/Fonts/msyh'+('bd' if bold else '')+'.ttc',sz),fill=col)
txt(43,57,'全板走线复核     /     投板版与零直角候选',40,bold=True)
txt(44,116,'48be21ff    ·    左侧为原版铜形，红圈标记问题。右侧为离线候选，深色细线为走线中心。',25)
for i,(idx,desc)in enumerate([('P26','矩阵 T 接 → 对称 Y 接'),('P07','背光分叉 → 三臂钝角'),('P11','三处阶梯 → 一条斜线'),('P67','屏幕时钟 → 双 45° 转向'),('P19','模组接地网格 → 实心接地铜'),('X01','D− 斜线贴角 → 水平入脚')]):
 im,n,l=previews[idx];x=35+725*(i%2);y=167+494*(i//2)
 dd.rounded_rectangle((x,y,x+700,y+470),14,fill='white')
 txt(x+20,y+38,f'{idx}　{layers[l]}　{n}',25,'#00776d',True)
 txt(x+20,y+84,desc,26,bold=True)
 for side in [0,1]:
  ix=660*side
  summary.paste(im.crop((ix+160,0,ix+490,330)),(x+15+340*side,y+122))
summary.save(root/'关键位置对照.png')
