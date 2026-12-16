"""FreeCAD 自带 Python，从仓库根执行。构建与 STEP 回读分开运行。"""
from pathlib import Path
import sys,json
import FreeCAD
import Part
sys.path.insert(0,'skills/keyboard-wish/scripts')
import enclosure_build as build
import enclosure_verify_step as verify

here=Path(__file__).parent.relative_to(Path.cwd())
plan=str(here / 'plan_v9.json')
mode,work=sys.argv[1:3]
work=Path(work)
case=work/'model'
if mode=='build':
    case.mkdir(parents=True,exist_ok=False)
    res=build.build_all(plan,str(case),doc_name='KWB_v9',prefix='KWB_v9')
    res.pop('log')
    (case/'build.json').write_text(json.dumps(res,ensure_ascii=False,indent=1),encoding='utf8')
    assert res["ok"]
elif mode=='verify':
    res=verify.verify(str(work/'eda/PCB_359ad539.step'),str(case/'KWB_v9_Enclosure.step'),plan,str(work/'check9'),min_pcb_solids=297)
    assert res['ok'] and res['pcb_solids']==297 and res['n_bars']==3
else:
    raise ValueError(mode)
