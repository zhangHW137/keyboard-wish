"""从发布用 STEP 裁试装片。输出各件仍在装配坐标系，交付时统一翻转顶盖并排版。"""
import sys
from pathlib import Path
import FreeCAD as App
import Part,MeshPart

wd=Path(sys.argv[1])
dest=wd/'samples'
dest.mkdir(exist_ok=True)
s=Part.Shape()
s.read(str(wd/'model/KWB_v9_Enclosure.step'))
base,lid=sorted(s.Solids,key=lambda p:p.BoundBox.ZMin)
for name,rect,parts in [('A',(0,0,47.19,39.79),[base,lid]),('B',(161.7,65.3,193.2,80.6),[base,lid]),
                        ('C',(124.3,26.0,162.1,72.5),[lid])]:
    x,y,u,v=rect
    cutter=Part.makeBox(u-x,v-y,18,App.Vector(x,y,-1))
    for p in parts:
        piece=p.common(cutter).removeSplitter()
        print(name,piece.BoundBox,len(piece.Solids))
        assert len(piece.Solids)==1 and piece.isValid()
        m=MeshPart.meshFromShape(Shape=piece,LinearDeflection=.025,AngularDeflection=.12,Relative=False)
        assert m.isSolid() and not m.hasNonManifolds() and not m.hasSelfIntersections()
        m.write(str(dest/(name+('_Lid' if p is lid else '_Base')+'.stl')))
