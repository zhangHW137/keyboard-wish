"""会计键盘 ECR-005，USB 主干二维准静态工程估算。Python 3 + NumPy。
仅用于复核公式和筛选候选线宽，不能替代实际下单叠层、阻抗控制及 TDR。
对称奇模半截面。中线虚地，右线 +1 V，参考面接地。横坐标从两线中点向右。
铜厚 15.2 μm，近参考面介质 PP 210.4 μm，远面芯板 1065 μm，侧地间隙约 155 μm。
等效介电分界放在铜厚中间，实际蚀刻断面、粗糙度、玻纤分布、过孔和扇出未建模。
离散 div(ε grad V)=0，用对角预条件共轭梯度求解，导体总电荷给出奇模单位长度电容。
真空和介质分别求解，Zdiff = 2 / (c sqrt(C0 C))。mesh 越大网格越密。
"""
import math
import numpy as np
def estimate(mesh,side=True,pp=.2104,width=13.5):
 # odd mode, x=0 virtual ground, dimensions in um
 def axis(seq):
  out=[0.]
  for v,step in seq:out.extend(np.linspace(out[-1],v,math.ceil((v-out[-1])*mesh/step)+1)[1:])
  return np.array(out)
 left=(20-width)*12.7; right=(20+width)*12.7
 a=pp*1000;b=a+15.2
 x=axis([(left,5),(left+24,3),(right-30,8),(right,3),(right+95,6),(right+155.09,7),(900,16),(1800,45),(3500,85)])
 y=axis([(a-25,9),(a,3),(b,4),(b+25,3),(b+200,9),(b+500,22),(b+1065,36)])
 X,Y=np.meshgrid(x,y)
 active=(Y>=a)&(Y<=b)&(X>=left)&(X<=right)
 g=(X==0)|(X==x[-1])|(Y==0)|(Y==y[-1])
 if side:g|=(X>=right+155.09)&(Y>=a)&(Y<=b)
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

if __name__ == "__main__":
 for width in (13.5,9,8.5,8,7.5):
  for mesh in ((.65,1.,1.6) if width==13.5 else (1.,)):
   print(f"w={width:g} mil, s={20-width:g} mil, mesh={mesh}, Zdiff={estimate(mesh,width=width):.2f} ohm")
 print(f"No coplanar ground, original width: {estimate(1.,False):.2f} ohm")
 print(f"PP 8.1 mil, original width: {estimate(1.,True,.20574):.2f} ohm")
