# -*- coding: utf-8 -*-
"""STL 包围盒直接从三角面片读（不信文件名/大小）。v3/v4 KWB_Base.stl 字节数相同但 z 上沿不同。"""
import json, os, struct, sys

def stl_bbox(path):
    with open(path, "rb") as f:
        head = f.read(84)
        n = struct.unpack("<I", head[80:84])[0]
        mn = [1e30] * 3
        mx = [-1e30] * 3
        for _ in range(n):
            d = f.read(50)
            v = struct.unpack("<12f", d[:48])
            for i in range(3):
                for c in range(3):
                    x = v[3 + i * 3 + c]
                    if x < mn[c]: mn[c] = x
                    if x > mx[c]: mx[c] = x
        return {"tris": n, "bytes": os.path.getsize(path),
                "bbox": [round(mn[0], 2), round(mx[0], 2), round(mn[1], 2), round(mx[1], 2), round(mn[2], 2), round(mx[2], 2)]}

root = "Z:/03.3D打印文件/会计键盘外壳"
out = {"note": "STL 包围盒直接从三角面片读（不信文件名/大小：v3 与 v4 的 KWB_Base.stl 字节数相同 133884，但 z 上沿 9.10 vs 9.30）",
       "versions": {}}
for v in ("大赛v2", "大赛v3", "大赛v4"):
    d = os.path.join(root, v)
    out["versions"][v] = {fn: stl_bbox(os.path.join(d, fn)) for fn in ("KWB_Base.stl", "KWB_Lid.stl") if os.path.exists(os.path.join(d, fn))}
d4 = os.path.join(root, "大赛v4")
out["export_dir_v4"] = {"path": d4, "files": {fn: os.path.getsize(os.path.join(d4, fn)) for fn in sorted(os.listdir(d4))}}
json.dump(out, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for v in out["versions"]:
    for fn, r in out["versions"][v].items():
        print(v, fn, r["tris"], r["bytes"], r["bbox"])
print("v4 files:", len(out["export_dir_v4"]["files"]))
