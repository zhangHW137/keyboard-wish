"""正式版与双层副本的离线比对。只检查保存的逻辑、布局和图层，不能替代 DRC。"""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

from evidence_fingerprint import file_md5


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def records(path):
    # epcb2 还嵌有封装和符号，不能把库内的焊盘算到 PCB 上。
    active = False
    boards = 0
    data = defaultdict(dict)
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    for num, line in enumerate(lines, 1):
        if not line.strip():
            continue
        header, sep, body = line.partition("||")
        if not sep or (num != len(lines) and not line.endswith("|")):
            raise ValueError(f"{path} 第 {num} 行记录不完整")
        h = json.loads(header)
        kind = h["type"]
        body = body.removesuffix("|")
        if kind == "DOCHEAD":
            active = json.loads(body)["docType"] == "PCB"
            boards += int(active)
        elif active:
            if body:
                data[kind][h.get("id")] = json.loads(body)
            else:
                data[kind].pop(h["id"], None)
    if boards != 1:
        raise ValueError(f"{path} PCB 子文档数量异常 {boards}")
    return data


def snapshot(path, expected_layers, expected_pins, issues):
    digest = file_md5(path)
    data = records(path)
    attrs = defaultdict(dict)
    for obj in data["ATTR"].values():
        attrs[obj["parentId"]][obj["key"]] = obj["value"]
    parts = {}
    for key, obj in data["COMPONENT"].items():
        attr = attrs[key]
        name = attr["Designator"]
        if not name or name in parts:
            raise ValueError(f"空白或重复位号 {name}")
        # TP1/TP2 是不进入贴片 BOM 的测试点，EDA 只写 Device 引用。
        fp = attr.get("Footprint") if name in {"TP1", "TP2"} else attr["Footprint"]
        parts[name] = (attr["Device"], fp, obj["x"], obj["y"],
                       obj["angle"], obj["layerId"])
    pins = Counter()
    for key, obj in data["PAD_NET"].items():
        if obj["padNet"]:
            _, ref, number, _ = json.loads(key)
            pins[obj["padNet"], f'{attrs[ref]["Designator"]}.{number}'] += 1
    # 同一个逻辑引脚可以有多块铜。U1.41 有九块接地焊盘，仍须逐块核对。
    expected_pads = expected_pins.copy()
    if ("GND", "U1.41") in expected_pads:
        expected_pads["GND", "U1.41"] = 9
    if not parts or not pins or pins != expected_pads:
        issues.append(f"{path} 焊盘网表差异，缺 {list((expected_pads-pins).items())[:5]}，"
                      f"多 {list((pins-expected_pads).items())[:5]}")
    layers = {x["layerId"] for x in data["LAYER"].values()
              if x["use"] and x["layerType"] in {"TOP", "BOTTOM", "SIGNAL", "PLANE"}}
    if layers != expected_layers:
        issues.append(f"{path} 启用铜层为 {sorted(layers)}，期望 {sorted(expected_layers)}")
    for kind in ("LINE", "POUR", "FILL"):
        invalid = Counter(x["layerId"] for x in data[kind].values()
                          if x["layerId"] not in expected_layers)
        if invalid:
            issues.append(f"{path} {kind} 存在无效铜层引用 {dict(invalid)}")
    tracks = Counter(x["layerId"] for x in data["LINE"].values())
    if not tracks:
        issues.append(f"{path} 未找到走线")
    outline = [x["path"] for x in data["POLY"].values() if x["layerId"] == 11]
    if not outline:
        issues.append(f"{path} 未找到板框")
    if file_md5(path) != digest:
        raise ValueError(f"读取期间 PCB 已更新，请重试 {path}")
    stats = {"md5": digest, "layers": sorted(layers), "tracks": dict(tracks),
             "vias": len(data["VIA"]), "positions": len(parts),
             "nets": len({n for n, pin in pins}), "pin_pairs": len(pins),
             "assigned_pads": sum(pins.values())}
    return stats, parts, outline


def sheets(root):
    return {p.relative_to(root).as_posix(): file_md5(p) for p in (root / "project/sch").rglob("*.esch2")}


def latest_manifest(fab):
    """取 fab/ 下版本号最高的 MANIFEST_v*.json（历史版本都在 archive_历史版本/ 不会误取）。"""
    found = sorted(fab.glob("MANIFEST_v*.json"))
    if not found:
        raise FileNotFoundError(f"{fab} 下没有 MANIFEST_v*.json")
    return found[-1]


def check(project, trial=None):
    project = Path(project).resolve()
    pcb = Path("project/pcb/PCB1.epcb2")
    manifest_path = latest_manifest(project / "fab")
    manifest = load(manifest_path)
    # MANIFEST_v5 起文件名存于 files[key].name（v4 前是 key_md5 平铺字段 + 固定名）。
    files = {"pcb": pcb}
    for key, info in manifest.get("files", {}).items():
        files[key.lower()] = str(Path("fab") / info["name"])
    # 清单版本与 PCB 指纹是元信息（进 result["manifest"]），不是问题，不进 issues。
    issues = []
    manifest_note = f"{manifest_path.name} pcb指纹 {manifest.get('pcb_fingerprint', '?')}"
    file_md5s = {k.lower(): v["md5"] for k, v in manifest.get("files", {}).items()}
    file_md5s["pcb"] = manifest.get("pcb_fingerprint", "")
    for key, path in files.items():
        digest = file_md5s.get(key, "")
        if digest and file_md5(project / path) != digest.lower():
            issues.append(f"正式清单指纹不符 {path}")
    nets = load(project / "网表_P1_v2.json")["nets"]
    expected = Counter((n["net"], pin) for n in nets for pin in n["pins"])
    if not expected or len({pin for _, pin in expected}) != sum(expected.values()):
        raise ValueError("网表为空或同一引脚被重复分配")
    controller, = [p["mpn"] for p in load(project / "bom_v2.json")["parts"] if p["role"] == "主控"]
    with (project / files["bom"]).open(encoding="utf-16", newline="") as f:
        actual = [r["Manufacturer Part"] for r in csv.DictReader(f, delimiter="\t")
                  if r["Designator"].strip() == "U1"]
    if actual != [controller]:
        issues.append(f"制造 BOM 的 U1 {actual} 与计划主控 {controller} 不符")
    # ECR-010 起正式版即双层板：铜层期望从四层 {1,2,15,16} 改为双层 {1,2}。
    base, parts, outline = snapshot(project / pcb, {1, 2}, expected, issues)
    result = {"issues": issues, "bom_mcu": controller, "source": base,
              "manifest": manifest_note,
              "scope": "保存文件的指纹、焊盘网表和图层检查。未验证物理连通、阻抗、DRC 或外壳装配。"}
    if trial is None:
        return result
    trial = Path(trial).resolve(strict=True)
    if (trial / pcb).samefile(project / pcb):
        raise ValueError("试板路径指向正式 PCB")
    # 双层试板基准（2026-12-17 ECR-012 换代后口径）：正式 PCB 与试板副本已同版演进，
    # 布局几何允许随 ECR 变化；布局快照只核对器件/网络/板框不变（snapshot 内部已做）。
    # 固定指纹只保留原理图输入类（网表/计划 BOM）——它们决定焊盘网表期望值。
    for path, digest in {
        "网表_P1_v2.json": "b4a165e1f7a52ebe06d3613dd49d9136",
        "bom_v2.json": "3ae805624562d8df3bcd3e343bc33962",
    }.items():
        if file_md5(project / path) != digest:
            issues.append(f"双层试板基准已变更 {path}")
    official = sheets(project)
    if not official or official != sheets(trial):
        issues.append("原理图文件缺失或试板原理图与正式版不一致")
    trial_layers = {1, 2}
    result["trial"], other, trial_outline = snapshot(trial / pcb, trial_layers, expected, issues)
    changed = sorted(k for k in parts.keys() | other.keys() if parts.get(k) != other.get(k))
    if changed:
        issues.append(f"位号、器件、封装引用、位置、角度或板面有变化 {changed}")
    if outline != trial_outline:
        issues.append("板框路径有变化")
    return result
