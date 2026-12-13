"""会计键盘 ECR-005，USB 主干二维准静态工程估算。Python 3 + NumPy。
仅用于复核公式和筛选候选线宽，不能替代实际下单叠层、阻抗控制及 TDR。
对称奇模半截面。中线虚地，右线 +1 V，参考面接地。横坐标从两线中点向右。
铜厚 15.2 μm，近参考面介质 PP 210.4 μm，远面芯板 1065 μm，侧地间隙从指定 Gerber 的 D10/D20 线宽、中心和间距求得，默认 256.54 μm。
等效介电分界放在铜厚中间，实际蚀刻断面、粗糙度、玻纤分布、过孔和扇出未建模。
离散 div(ε grad V)=0，用对角预条件共轭梯度求解，导体总电荷给出奇模单位长度电容。
真空和介质分别求解，Zdiff = 2 / (c sqrt(C0 C))。mesh 越大网格越密。
"""
import math
import numpy as np
def estimate(mesh,side=True,pp=.2104,width=13.5,gap=256.54):
 # odd mode, x=0 virtual ground, dimensions in um
 def axis(seq):
  out=[0.]
  for v,step in seq:out.extend(np.linspace(out[-1],v,math.ceil((v-out[-1])*mesh/step)+1)[1:])
  return np.array(out)
 left=(20-width)*12.7; right=(20+width)*12.7
 a=pp*1000;b=a+15.2
 x=axis([(left,5),(left+24,3),(right-30,8),(right,3),(right+95,6),(right+gap,7),(900,16),(1800,45),(3500,85)])
 y=axis([(a-25,9),(a,3),(b,4),(b+25,3),(b+200,9),(b+500,22),(b+1065,36)])
 X,Y=np.meshgrid(x,y)
 active=(Y>=a)&(Y<=b)&(X>=left)&(X<=right)
 g=(X==0)|(X==x[-1])|(Y==0)|(Y==y[-1])
 if side:g|=(X>=right+gap)&(Y>=a)&(Y<=b)
 free=~(active|g)
 def cap(air):
  dx=np.diff(x);dy=np.diff(y)
  er=np.ones((len(dy),1)) if air else np.where(((y[1:]+y[:-1])/2)[:,None]<a+7.6,4.4,4.6)
  h=np.zeros((len(y),len(dx)));v=np.zeros((len(dy),len(x)))
  h[:-1]+=0.5*dy[:,None]/dx*er;h[1:]+=0.5*dy[:,None]/dx*er
  v[:,:-1]+=0.5*dx/dy[:,None]*er;v[:,1:]+=0.5*dx/dy[:,None]*er
  dg=np.zeros(X.shape);dg[:-1]+=v;dg[1:]+=v;dg[:,:-1]+=h;dg[:,1:]+=h
  def op(u):
   m=u*dg;m[1:]-=v*u[:-1];m[:-1]-=v*u[1:];m[:,1:]-=h*u[:,:-1];m[:,:-1]-=h*u[:,1:]
   return m
  u=active.astype(float);r=-op(u)*free;p=r/dg;val=(r*p).sum()
  for ii in range(2600):
   q=op(p)*free;al=val/(p*q).sum();u+=al*p;r-=al*q
   zz=r/dg;vv=(zz*r).sum()
   if vv<1e-15:break
   p=zz+(vv/val)*p;val=vv
  if vv>=1e-15: raise RuntimeError('CG failed to converge')
  return op(u)[active].sum()*8.8541878128e-12
 c0=cap(True);c1=cap(False)
 return 2/(299792458*math.sqrt(c0*c1))


from pathlib import Path
import re
from zipfile import ZipFile
from hashlib import sha256

def read_gap(gbr):
    """对本版 G1 的中段做水平截面，只取直线。端部的弧和焊盘不在取样范围。"""
    assert '%FSLAX45Y45*%' in gbr and '%MOMM*%' in gbr and '%LPC' not in gbr
    apertures={int(code):float(d) for code,d in re.findall(r'%ADD(\d+)C,([.0-9]+)\*%',gbr)}
    code=None
    region=False
    lines=[]
    pt=None
    for idx,l in enumerate(gbr.splitlines(),1):
        if l.startswith('G36'): region=True
        if l.startswith('G37'): region=False
        if l.startswith('G54D'): code=int(l[4:-1])
        m=re.fullmatch(r'G0([123])X(-?\d+)Y(-?\d+)(?:I-?\d+J-?\d+)?D0([123])\*',l)
        if not m: continue
        mode,x,y,op=map(int,m.groups())
        curr=(x/1e5,y/1e5)
        if not region and pt and mode==1 and op==1 and pt[0]==curr[0] and 164<curr[0]<167:
            lo,hi=sorted([pt[1],curr[1]])
            if lo<50<hi:
                lines.append((curr[0],code,apertures[code],lo,hi,idx))
        pt=curr
    lines.sort()
    assert [l[1] for l in lines]==[10,20,20,10],lines
    for x,code,diam,lo,hi,idx in lines:
        print(f'G1 line {idx}: D{code} x={x:.5f} diameter={diam:.5f} y=[{lo:.5f},{hi:.5f}] mm')
    def separation(a,b):return b[0]-a[0]-(a[2]+b[2])/2
    left,pair,right=[separation(a,b) for a,b in zip(lines,lines[1:])]
    assert abs(left-right)<1e-6 and abs(pair-.1651)<1e-6
    print(f'Edge gaps [mm]: {left:.5f} / {pair:.5f} / {right:.5f}')
    return round(1000*left,5)

if __name__ == '__main__':
    import sys
    package=Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parents[4]/'Temp/jlc_contest/s44_pcb/ecr005_work/fab_fix3/KWB_Gerber'
    if sha256(package.read_bytes()).hexdigest()!='71e4f390f9b9021e513badf2a23b58da1f8289a380026cc69be9d9a889d52751':
        raise ValueError('仅适用于复审时的 fab_fix3 原包，请对新版重新取截面')
    with ZipFile(package) as z:
        gap=read_gap(z.read('Gerber_InnerLayer1.G1').decode())
    for width in (13.5,9,8.5,8):
        print(f'{width}/{20-width} mil')
        for label,g in [('repour',gap),('fixed ground',gap+(13.5-width)*12.7),('without D10',358.14),('old estimate',155.09)]:
            meshes=(1.,1.6) if label=='repour' else (1.,)
            print(label,round(g,3),'um, Zdiff (ohm)',[round(estimate(m,width=width,gap=g),2) for m in meshes])
