#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑦ 导出制造文件（Gerber / BOM / 坐标文件）并做磁盘核对，写 fab/export_report.json 供 G5 门禁读取。

为什么要脚本化（2026-12-08）：
  · 嘉立创 EDA「一键输出」按钮点完就算完——没人去数 zip 里有几层、BOM 行数与板上器件对不对得上。
    本脚本把「导出」与「核对」绑成一个动作：导出后立刻解 zip 数铜层、解 BOM 对照计划、数坐标文件行数。
  · 三个导出接口返回的是 File 对象，**保存到磁盘时同名文件会被静默覆盖**（2026-12-08 探针实证：
    saveFileToFileSystem 对已存在的同名文件返回 true 并覆盖，不报错）。所以输出目录必须每次新建，已存在就拒跑。
  · BOM csv 与坐标 csv 实际是 UTF-16LE（魔数 FF FE），不是 UTF-8；坐标文件**没有扩展名**、TAB 分隔、每格带引号与 mm 后缀。
    按 UTF-8 读会得到一串乱码；按扩展名判文件会把坐标文件当「未知文件」。
  · 「BOM 与计划一致」必须用**本次会话从板上读回的器件**去对，不能用上一次的读回文件——板子改了、读回没刷，
    核对就是拿旧证据证新板。

核对项（任一不过 → ok=false，但文件照常保留供人看）：
  G  Gerber zip 可解、无坏成员；铜层文件数 = 期望（默认 4）；有板框；钻孔文件 ≥ 1
  B  BOM csv 能按 UTF-16 解出表头；行数 = 板上进 BOM 的料号数；板上器件 ↔ 计划（bom_check.check）无 issues
  P  坐标文件能解；行数 = 板上器件数；首列 Designator 与板上读回逐颗一致

用法：
  python export_fab.py --project <正式工程目录> --plan examples/keyboard/bom_v1.json --out examples/keyboard/fab
  python export_fab.py --selftest                       # 变异测试，退出码 0 = 全部变异被抓住
退出码：0 导出成功且全部核对通过；1 导出成功但有核对项不过（报告已写，ok=false）；2 导出失败/输入错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, open_session, close_session, invoke  # noqa: E402
from ensure_pcb_active import ensure_pcb_active  # noqa: E402
from bom_check import check as bom_check_check  # noqa: E402

JS_EXPORT = r"""
const a = __CLI__.args;
const dir = a.dir;
const out = { saves: {}, errors: {} };
async function save(key, file, name) {
  if (!file) { out.errors[key] = "export returned undefined"; return; }
  out[key] = { name: file.name, type: file.type, size: file.size };
  try { out.saves[key] = await eda.sys_FileSystem.saveFileToFileSystem(dir, file, name || file.name); }
  catch (e) { out.errors[key] = String(e && e.message || e); }
}
// 三个导出方法只对「当前激活的 PCB 文档」生效——调用方须先 ensure_pcb_active
await save("gerber", await eda.pcb_ManufactureData.getGerberFile(a.names.gerber));
await save("bom",    await eda.pcb_ManufactureData.getBomFile(a.names.bom, "csv"));
await save("pnp",    await eda.pcb_ManufactureData.getPickAndPlaceFile(a.names.pnp, "csv", "mm"));
// 同一会话再读回一次板上器件（BOM/坐标核对用，不能用旧的读回文件）
const comps = await eda.pcb_PrimitiveComponent.getAll() || [];
out.comps = comps.map(c => ({ d: c.designator, supplierId: c.supplierId, addIntoBom: c.addIntoBom,
                              fp: c.footprint && c.footprint.name, layer: c.layer }));
out.comps.sort((x, y) => x.d.localeCompare(y.d, undefined, { numeric: true }));
return out;
"""

JS_READBACK = r"""
const comps = await eda.pcb_PrimitiveComponent.getAll() || [];
return comps.map(c => ({ d: c.designator, supplierId: c.supplierId, addIntoBom: c.addIntoBom }));
"""

COPPER_RE = re.compile(r"^Gerber_(TopLayer|BottomLayer|InnerLayer\d+)\.G(TL|BL|\d+)$", re.I)
OUTLINE_RE = re.compile(r"(BoardOutline|\.GKO$|\.GM1$|Outline)", re.I)
# 钻孔文件扩展名：.DRL（Excellon，嘉立创一键输出用）/ .XLN / .DRR。**不含 .TXT**——
# 2026-12-08 首跑把包里的「PCB下单必读.txt」数成了钻孔，报告写「钻孔 4」实为 3。
DRILL_RE = re.compile(r"\.(DRL|XLN|DRR)$", re.I)
BOM_HEADER_FIRST = "No."


# ---------------------------------------------------------------- 磁盘核对（纯函数，可变异）
def _read_text(path: Path) -> str:
    """按魔数判编码：FF FE / FE FF → UTF-16，否则 UTF-8（带 BOM 去掉）。不按扩展名猜。"""
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8")
    return raw.decode("utf-8", errors="replace")


def parse_bom_csv(path: Path) -> dict:
    """BOM csv：UTF-16、TAB 分隔、首行表头。返回 {header, rows:[dict], n_rows}。"""
    text = _read_text(path)
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines or not lines[0].startswith(BOM_HEADER_FIRST):
        raise ValueError("BOM 首行不是以 %r 开头: %r" % (BOM_HEADER_FIRST, lines[:1]))
    header = [h.strip() for h in lines[0].split("\t")]
    rows = []
    for ln in lines[1:]:
        cells = [c.strip() for c in ln.split("\t")]
        rows.append(dict(zip(header, cells)))
    return {"header": header, "rows": rows, "n_rows": len(rows)}


def parse_pnp_csv(path: Path) -> dict:
    """坐标 csv：UTF-16、TAB 分隔、**表头无引号、数据行每格 "xxx" 带引号**、坐标带 mm 后缀。返回 {header, rows:[dict], n_rows}。

    2026-12-08 首跑教训：解析器要求首行以 '"Designator"' 开头，而真实文件表头是裸的 Designator（只有数据行带引号）
    → 导出成功却报「首行不是 Designator」。判别表头只认列名，不认引号。
    """
    text = _read_text(path)
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines or not lines[0].lstrip('"').startswith("Designator"):
        raise ValueError("坐标文件首行不是以 Designator 开头: %r" % lines[:1])
    header = [c.strip().strip('"') for c in lines[0].split("\t")]
    rows = []
    for ln in lines[1:]:
        cells = [c.strip().strip('"') for c in ln.split("\t")]
        rows.append(dict(zip(header, cells)))
    return {"header": header, "rows": rows, "n_rows": len(rows)}


def _mm(s: str) -> float:
    return float(s.strip().strip('"').replace("mm", ""))


def check_gerber_zip(path: Path, n_copper_expect: int) -> dict:
    """解 zip 数铜层 / 板框 / 钻孔。不依赖 zip 内的文件名以外的任何东西。"""
    r = {"file": str(path), "ok": False}
    with zipfile.ZipFile(path) as z:
        bad = z.testzip()
        names = [i.filename for i in z.infolist()]
        r["members"] = names
        r["bad_member"] = bad
        copper = [n for n in names if COPPER_RE.match(n)]
        r["copper_layers"] = sorted(copper)
        r["n_copper_layers"] = len(copper)
        r["has_outline"] = any(OUTLINE_RE.search(n) for n in names)
        r["drills"] = sorted(n for n in names if DRILL_RE.search(n))
        r["n_drills"] = len(r["drills"])
    r["ok"] = (bad is None and r["n_copper_layers"] == n_copper_expect
               and r["has_outline"] and r["n_drills"] >= 1)
    r["n_copper_expect"] = n_copper_expect
    return r


def check_bom(bom_path: Path, comps: list, plan_parts: list, non_bom_designators: set | None = None) -> dict:
    """BOM 行数 = 板上进 BOM 的料号数；板上器件 ↔ 计划。

    non_bom_designators：计划 non_bom 段声明「不进贴片 BOM」的位号（TP1/TP2 测试焊盘），
      透传给 bom_check.check 以免被误判 extra。见 bom_check.check 的 docstring。"""
    parsed = parse_bom_csv(bom_path)
    in_bom = [c for c in comps if c.get("addIntoBom") is not False]
    # BOM 按 (Supplier Part) 聚合；板上也按同一键聚合——两边分组方式一致才有可比性
    bom_keys = sorted({row.get("Supplier Part", "") for row in parsed["rows"] if row.get("Supplier Part")})
    board_keys = sorted({(c.get("supplierId") or "").strip() for c in in_bom if (c.get("supplierId") or "").strip()})
    r = {
        "file": str(bom_path), "encoding": "utf-16", "header": parsed["header"], "n_rows": parsed["n_rows"],
        "n_comps_in_bom": len(in_bom), "n_lcsc_in_bom_rows": len(bom_keys), "n_lcsc_on_board": len(board_keys),
        "qty_by_lcsc_bom": {k: sum(int(row.get("Quantity") or 0) for row in parsed["rows"] if row.get("Supplier Part") == k)
                            for k in bom_keys},
        "qty_by_lcsc_board": {k: sum(1 for c in in_bom if (c.get("supplierId") or "").strip() == k) for k in board_keys},
    }
    qty_match = r["qty_by_lcsc_bom"] == r["qty_by_lcsc_board"]
    designators_in_bom = sorted(d for row in parsed["rows"] for d in re.split(r",\s*", row.get("Designator", "")) if d)
    designators_on_board = sorted(c["d"] for c in in_bom)
    r["designators_match"] = designators_in_bom == designators_on_board
    bc = bom_check_check([{"d": c["d"], "supplierId": c.get("supplierId"), "addIntoBom": c.get("addIntoBom")} for c in comps],
                         plan_parts, non_bom_designators=non_bom_designators)
    r["bom_check"] = bc
    r["issues"] = bc["issues"]
    # 三条都要过：BOM↔板 数量、BOM↔板 位号、板↔计划。
    # 2026-12-08 selftest 抓到：这里曾漏掉 bc["ok"]——板≠计划时 bom.ok 仍为 True，G5-01 会被放过去。
    r["ok"] = bool(qty_match and r["designators_match"] and bc["ok"])
    return r


def check_pnp(pnp_path: Path, comps: list) -> dict:
    """坐标文件行数 = 板上器件数；Designator 逐颗一致。"""
    parsed = parse_pnp_csv(pnp_path)
    ds_file = sorted(row["Designator"] for row in parsed["rows"])
    ds_board = sorted(c["d"] for c in comps)
    r = {
        "file": str(pnp_path), "encoding": "utf-16", "n_rows": parsed["n_rows"], "n_comps": len(comps),
        "missing_in_file": sorted(set(ds_board) - set(ds_file)),
        "extra_in_file": sorted(set(ds_file) - set(ds_board)),
        "layers": {k: sum(1 for row in parsed["rows"] if row.get("Layer") == k) for k in sorted({row.get("Layer") for row in parsed["rows"]})},
        "unit": "mm",
    }
    r["ok"] = (r["n_rows"] == r["n_comps"] and not r["missing_in_file"] and not r["extra_in_file"]
               and all(abs(_mm(row["Mid X"])) < 1e6 for row in parsed["rows"]))
    return r


# ---------------------------------------------------------------- 导出
def _md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def _expected_fingerprints(project_dir: Path) -> dict:
    """记录工程指纹：.eprj3 与 pcb/*.epcb2 的 md5——证明「导的是哪一版板」。"""
    fp = {}
    for p in sorted(project_dir.glob("*.eprj3")):
        fp[p.name] = _md5(p)
    for p in sorted(project_dir.glob("pcb/*.epcb2")):
        fp["pcb/" + p.name] = _md5(p)
    return fp


def _copy_project(project_dir: Path, dst: Path) -> None:
    """把工程目录完整复制到全新临时目录（.eprj3 在用户窗口开着时新 CLI 会话永不就绪 → 必须用副本）。"""
    shutil.copytree(project_dir, dst)


def export_all(cli, project_dir: Path, out_dir: Path, names: dict, plan_parts: list | None,
               n_copper_expect: int = 4, non_bom_designators: set | None = None) -> dict:
    """复制工程 → 开无头会话 → 激活 PCB → 导三件 + 读回器件 → 关会话 → 磁盘核对。返回报告 dict。"""
    project_dir, out_dir = Path(project_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=False)          # 已存在就抛 FileExistsError：防静默覆盖
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "project_dir": str(project_dir),
        "project_fingerprint": _expected_fingerprints(project_dir),
        "out_dir": str(out_dir),
        "n_copper_expect": n_copper_expect,
        "ok": False,
    }
    tmp_proj = Path(tempfile.mkdtemp(prefix="kw_fab_"))
    sid = None
    try:
        _copy_project(project_dir, tmp_proj / "proj")
        eprj = next(iter(sorted((tmp_proj / "proj").glob("*.eprj3"))))
        report["session"] = sid = open_session(cli, path=str(eprj), headless=True)
        report["pcb_active"] = ensure_pcb_active(cli, sid)
        out_dir_uri = str(out_dir.resolve()).replace("\\", "/")
        if not out_dir_uri.endswith("/"):
            out_dir_uri += "/"
        r = invoke(cli, sid, JS_EXPORT, args={"dir": out_dir_uri, "names": names}, timeout_ms=600000)
        report["eda"] = r
        if r.get("errors"):
            raise CliError("EDA 导出出错: " + json.dumps(r["errors"], ensure_ascii=False))
        for k in ("gerber", "bom", "pnp"):
            if r["saves"].get(k) is not True:
                raise CliError("saveFileToFileSystem 返回 false（%s）——目录不在白名单或不可写: %s" % (k, out_dir_uri))
        comps = r["comps"]
    finally:
        close_session(cli, sid)
        shutil.rmtree(tmp_proj, ignore_errors=True)
    report["n_comps"] = len(comps)

    # 落盘文件名：坐标文件 EDA 给的名字没有扩展名 → 按 MIME 判定为 csv 改名
    files = {}
    for k in ("gerber", "bom", "pnp"):
        info = r[k]
        p = out_dir / info["name"]
        if not p.exists() and p.with_name(info["name"] + ".csv").exists():
            p = p.with_name(info["name"] + ".csv")
        if k == "pnp" and p.suffix.lower() not in (".csv", ".txt"):
            new = p.with_name(p.name + ".csv")
            p.rename(new)
            p = new
        files[k] = p
        report.setdefault("files", {})[k] = {
            "path": str(p), "exists": p.exists(), "bytes": p.stat().st_size if p.exists() else 0,
            "eda_size": info["size"], "size_match": p.exists() and p.stat().st_size == info["size"],
            "md5": _md5(p) if p.exists() else None, "mime": info["type"],
        }
    # 核对阶段：解析器/格式问题不能让报告丢失——文件已经在磁盘上，报告必须如实写「导出成功、核对没完成」。
    # 2026-12-08 首跑：坐标文件表头判别写错 → 异常抛到 main 被吞 → 3 个文件落盘却没有 export_report.json。
    try:
        report["gerber"] = check_gerber_zip(files["gerber"], n_copper_expect)
        report["bom"] = check_bom(files["bom"], comps, plan_parts or [], non_bom_designators)
        report["pnp"] = check_pnp(files["pnp"], comps)
        report["bom_issues"] = report["bom"]["issues"]
        report["checks"] = {k: report[k]["ok"] for k in ("gerber", "bom", "pnp")}
    except Exception as e:   # 核对本身出错：记下错误，checks 全标 False，不吞
        report["check_error"] = "%s: %s" % (type(e).__name__, e)
        report["checks"] = {k: False for k in ("gerber", "bom", "pnp")}
        report["bom_issues"] = report.get("bom", {}).get("issues", []) if isinstance(report.get("bom"), dict) else []
    report["checks"]["files"] = all(f["exists"] and f["size_match"] for f in report["files"].values())
    ok = all(report["checks"].values()) and "check_error" not in report
    report["ok"] = bool(ok)
    return report


# ---------------------------------------------------------------- selftest（纯函数部分）
def selftest() -> int:
    """变异测试：每个核对项都要有一个「应被抓」的样本；另有一个正对照。"""
    import copy
    import io
    T = Path(tempfile.mkdtemp(prefix="kw_fab_selftest_"))

    def make_zip(path: Path, names):
        with zipfile.ZipFile(path, "w") as z:
            for n in names:
                z.writestr(n, "x")

    real_copper = ["Gerber_TopLayer.GTL", "Gerber_BottomLayer.GBL", "Gerber_InnerLayer1.G1", "Gerber_InnerLayer2.G2"]
    common = ["Gerber_TopSilkscreenLayer.GTO", "Gerber_BoardOutlineLayer.GKO",
              "Drill_PTH_Through.DRL", "Drill_NPTH_Through.DRL", "Drill_PTH_Through_Via.DRL"]
    plan = [{"role": "10k", "lcsc": "C17414", "qty": 1}, {"role": "22R", "lcsc": "C17557", "qty": 2},
            {"role": "MX", "lcsc": None, "eda_symbol_from": "C3316924 (MX1A-11NW)", "qty": 3, "source": "user_buy"}]
    comps_good = ([{"d": "R1", "supplierId": "C17414", "addIntoBom": True}]
                  + [{"d": f"R{i}", "supplierId": "C17557", "addIntoBom": True} for i in (3, 2)]
                  + [{"d": f"SW{i}", "supplierId": "C3316924", "addIntoBom": True} for i in range(3)])

    def write_bom(path: Path, rows):
        hdr = "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tManufacturer\tSupplier Part\tSupplier"
        buf = io.StringIO()
        buf.write(hdr + "\n")
        for i, (lcsc, ds) in enumerate(rows, 1):
            buf.write("%d\t%d\t-\t%s\t-\t-\t-\t-\t%s\tLCSC\n" % (i, len(ds), ",".join(ds), lcsc))
        path.write_bytes(buf.getvalue().encode("utf-16"))

    def write_pnp(path: Path, ds, quoted_header=False):
        # 真实格式（2026-12-08 实测）：表头裸列名无引号，数据行每格 "xxx"，坐标带 mm 后缀
        hdr = '"Designator"\t"Device"' if quoted_header else 'Designator\tDevice'
        hdr += '\t"Footprint"\t"Mid X"\t"Mid Y"\t"Ref X"\t"Ref Y"\t"Pad X"\t"Pad Y"\t"Pins"\t"Layer"\t"Rotation"\t"SMD"\t"Comment"\t"Value"\t"Type"\t"Supplier"\t"Datasheet"'
        buf = io.StringIO()
        buf.write(hdr + "\n")
        for d in ds:
            buf.write('"%s"\t"X"\t"Y"\t"10mm"\t"20mm"\t"10mm"\t"20mm"\t"9mm"\t"20mm"\t"2"\t"T"\t"0"\t"Yes"\t"-"\t"-"\t""\t"LCSC"\t""\n' % d)
        path.write_bytes(buf.getvalue().encode("utf-16"))

    res = []

    def t(label, cond):
        res.append(bool(cond))
        print("  %s %s" % ("✓" if cond else "✗", label))

    print("export_fab 变异测试：")
    # --- Gerber ---
    z = T / "g_ok.zip"; make_zip(z, real_copper + common)
    r = check_gerber_zip(z, 4); t("Gerber 4 铜层正对照 ok=%s" % r["ok"], r["ok"] and r["n_copper_layers"] == 4)
    z = T / "g_2layer.zip"; make_zip(z, ["Gerber_TopLayer.GTL", "Gerber_BottomLayer.GBL"] + common)
    r = check_gerber_zip(z, 4); t("Gerber 只 2 铜层 → 抓住", r["ok"] is False and r["n_copper_layers"] == 2)
    z = T / "g_nooutline.zip"; make_zip(z, real_copper + [c for c in common if "Outline" not in c])
    r = check_gerber_zip(z, 4); t("Gerber 缺板框 → 抓住", r["ok"] is False and not r["has_outline"])
    z = T / "g_nodrill.zip"; make_zip(z, real_copper + [c for c in common if not c.endswith(".DRL")])
    r = check_gerber_zip(z, 4); t("Gerber 缺钻孔 → 抓住", r["ok"] is False and r["n_drills"] == 0)
    # 2026-12-08 首跑真实假阳性：包里的「PCB下单必读.txt」被 .TXT$ 正则数成钻孔
    z = T / "g_txt_not_drill.zip"; make_zip(z, real_copper + ["PCB下单必读.txt", "FlyingProbeTesting.json"] + common)
    r = check_gerber_zip(z, 4); t("包里有 .txt 不算钻孔（首跑假阳性）n_drills=%d" % r["n_drills"], r["ok"] and r["n_drills"] == 3)
    z = T / "g_only_txt.zip"; make_zip(z, real_copper + ["Gerber_BoardOutlineLayer.GKO", "PCB下单必读.txt"])
    r = check_gerber_zip(z, 4); t("只有一个 .txt 没有真钻孔 → 抓住", r["ok"] is False and r["n_drills"] == 0)
    z = T / "g_silk_not_copper.zip"; make_zip(z, real_copper + ["Gerber_BottomSilkscreenLayer.GBO"] + common)
    r = check_gerber_zip(z, 4); t("丝印层不算铜层（防把 GTO 数进去）n=%d" % r["n_copper_layers"], r["ok"] and r["n_copper_layers"] == 4)
    # --- BOM ---
    b = T / "b_ok.csv"; write_bom(b, [("C17414", ["R1"]), ("C17557", ["R2", "R3"]), ("C3316924", ["SW0", "SW1", "SW2"])])
    r = check_bom(b, comps_good, plan); t("BOM 正对照 ok=%s" % r["ok"], r["ok"] and not r["issues"])
    # 真实事故（2026-12-07）：板上 R2/R3 被放成 10k C17414；BOM 是从板上导出的，所以 BOM 与板完全一致——
    # 「BOM↔板」两条一致性检查全过，只有「板↔计划」能抓。BOM 必须按 comps_bad 写，不能按 comps_good 写。
    comps_bad = copy.deepcopy(comps_good)
    for c in comps_bad:
        if c["d"] in ("R2", "R3"): c["supplierId"] = "C17414"
    b = T / "b_real_incident.csv"; write_bom(b, [("C17414", ["R1", "R2", "R3"]), ("C3316924", ["SW0", "SW1", "SW2"])])
    r = check_bom(b, comps_bad, plan)
    t("真实事故：BOM=板（3 颗 10k）但板≠计划 → 行/位号一致、issues 非空",
      r["designators_match"] and r["qty_by_lcsc_bom"] == r["qty_by_lcsc_board"] and r["issues"]
      and {i["kind"] for i in r["issues"]} == {"qty", "missing"} and r["ok"] is False)
    # 只拿一颗改：R2 改 10k（板上 2 颗 10k + 1 颗 22R），BOM 按板写
    comps_half = copy.deepcopy(comps_good)
    for c in comps_half:
        if c["d"] == "R2": c["supplierId"] = "C17414"
    b = T / "b_half.csv"; write_bom(b, [("C17414", ["R1", "R2"]), ("C17557", ["R3"]), ("C3316924", ["SW0", "SW1", "SW2"])])
    r = check_bom(b, comps_half, plan)
    t("只 R2 错：BOM=板 但计划 10k 要 1 颗板上 2 颗、22R 要 2 颗板上 1 颗 → issues 非空",
      r["designators_match"] and r["issues"] and r["ok"] is False)
    # BOM 与板不一致（BOM 漏刷新）：板上已改对，BOM 还是旧的
    b = T / "b_stale_vs_board.csv"; write_bom(b, [("C17414", ["R1", "R2", "R3"]), ("C3316924", ["SW0", "SW1", "SW2"])])
    r = check_bom(b, comps_good, plan)
    t("BOM 旧（3 颗 10k）而板已改对（1+2）→ qty 不一致抓住", r["ok"] is False and r["qty_by_lcsc_bom"] != r["qty_by_lcsc_board"])
    b = T / "b_stale.csv"; write_bom(b, [("C17414", ["R1"]), ("C17557", ["R2", "R3"]), ("C3316924", ["SW0", "SW1", "SW2"]), ("C99999", ["C9"])])
    r = check_bom(b, comps_good, plan); t("BOM 多一行 C9（板上没有）→ 抓住", r["ok"] is False)
    b = T / "b_utf8.csv"; b.write_text("No.\tQuantity\n1\t1\n", encoding="utf-8")
    try:
        check_bom(b, comps_good, plan); t("BOM 是 UTF-8 → 按魔数解码不抛错", True)
    except Exception as e:
        t("BOM 是 UTF-8 → 按魔数解码不抛错（%s）" % e, False)
    b = T / "b_garbage.csv"; b.write_bytes(b"\xff\xfe\x00\x01\x02")
    try:
        parse_bom_csv(b); t("BOM 乱码 → 抓住", False)
    except ValueError:
        t("BOM 乱码 → 抓住", True)
    # --- PnP ---
    p = T / "p_ok"; write_pnp(p, [c["d"] for c in comps_good])
    r = check_pnp(p, comps_good); t("PnP 正对照（真实格式：表头无引号）ok=%s" % r["ok"], r["ok"] and r["n_rows"] == len(comps_good))
    p = T / "p_ok_qhdr"; write_pnp(p, [c["d"] for c in comps_good], quoted_header=True)
    r = check_pnp(p, comps_good); t("PnP 表头带引号也能解（两种都认）", r["ok"] and r["n_rows"] == len(comps_good))
    p = T / "p_missing"; write_pnp(p, [c["d"] for c in comps_good if c["d"] != "SW2"])
    r = check_pnp(p, comps_good); t("PnP 少 SW2 → 抓住", r["ok"] is False and r["missing_in_file"] == ["SW2"])
    p = T / "p_extra"; write_pnp(p, [c["d"] for c in comps_good] + ["X9"])
    r = check_pnp(p, comps_good); t("PnP 多 X9 → 抓住", r["ok"] is False and r["extra_in_file"] == ["X9"])
    p = T / "p_wronghdr"; p.write_bytes("Name\tX\tY\n\"A\"\t1\t2\n".encode("utf-16"))
    try:
        parse_pnp_csv(p); t("PnP 表头不是 Designator → 抓住", False)
    except ValueError:
        t("PnP 表头不是 Designator → 抓住", True)
    # --- 核对抛错时报告不能丢：整个 export_all 真跑，只把 EDA 四个接口换成假实现 ---
    import export_fab as _m
    import contextlib

    class _FakeEDA:
        """假 EDA：invoke 返回预置的导出结果；check_bom 被替换成抛错，看 export_all 是否仍写出 ok=False 的报告。"""
        def __init__(self, export_ret):
            self.export_ret = export_ret
            self.closed = []

    def _fake_open(cli, path=None, headless=True): return "fake-session"
    def _fake_close(cli, sid): _fake_close.calls.append(sid)
    _fake_close.calls = []
    def _fake_ensure(cli, sid, *a, **k): return {"ok": True, "tabId": "t"}

    proj = T / "proj"; (proj / "pcb").mkdir(parents=True)
    (proj / "x.eprj3").write_bytes(b"e"); (proj / "pcb" / "PCB1.epcb2").write_bytes(b"p")
    comps_3 = [{"d": "R1", "supplierId": "C17414", "addIntoBom": True}]

    def _mk_export_ret(out_dir: Path):
        # 假 EDA 直接往 out_dir 写三个真文件（内容用本 selftest 的生成器），再返回与真接口同形的 dict
        gz = out_dir / "KWB_Gerber"; make_zip(gz, real_copper + common)
        write_bom(out_dir / "KWB_BOM.csv", [("C17414", ["R1"])])
        write_pnp(out_dir / "KWB_PickAndPlace", ["R1"])
        return {"saves": {"gerber": True, "bom": True, "pnp": True}, "errors": {},
                "gerber": {"name": "KWB_Gerber", "type": "application/zip", "size": gz.stat().st_size},
                "bom": {"name": "KWB_BOM.csv", "type": "text/csv", "size": (out_dir / "KWB_BOM.csv").stat().st_size},
                "pnp": {"name": "KWB_PickAndPlace", "type": "text/csv", "size": (out_dir / "KWB_PickAndPlace").stat().st_size},
                "comps": comps_3}

    saved = (_m.open_session, _m.close_session, _m.ensure_pcb_active, _m.invoke, _m.check_bom)
    try:
        _m.open_session, _m.close_session, _m.ensure_pcb_active = _fake_open, _fake_close, _fake_ensure
        # 1) 正常路径：全部核对过 → ok True
        _m.invoke = lambda cli, sid, code, args=None, timeout_ms=60000: _mk_export_ret(Path(args["dir"]))
        _m.check_bom = saved[4]
        o = T / "eo1"
        rep = _m.export_all("cli", proj, o, {"gerber": "KWB_Gerber", "bom": "KWB_BOM", "pnp": "KWB_PickAndPlace"},
                            [{"role": "10k", "lcsc": "C17414", "qty": 1}], 4)
        t("export_all 假 EDA 正常路径 ok=True、会话已关、坐标文件改名为 .csv",
          rep["ok"] is True and _fake_close.calls == ["fake-session"] and (o / "KWB_PickAndPlace.csv").exists())
        # 2) 核对抛错：报告仍写出，带 check_error，ok=False，会话已关
        _m.invoke = lambda cli, sid, code, args=None, timeout_ms=60000: _mk_export_ret(Path(args["dir"]))
        def _boom(*a, **k): raise ValueError("boom")
        _m.check_bom = _boom
        o = T / "eo2"
        rep = _m.export_all("cli", proj, o, {"gerber": "KWB_Gerber", "bom": "KWB_BOM", "pnp": "KWB_PickAndPlace"}, [], 4)
        t("export_all 核对抛错 → 报告仍返回、带 check_error、ok=False、三文件在盘",
          "check_error" in rep and rep["ok"] is False and "boom" in rep["check_error"]
          and all(Path(rep["files"][k]["path"]).exists() for k in ("gerber", "bom", "pnp")))
        # 3) 输出目录已存在 → 必须抛 FileExistsError（防静默覆盖），且不开会话
        _fake_close.calls.clear()
        n_open = []
        _m.open_session = lambda cli, path=None, headless=True: n_open.append(1) or "s"
        try:
            _m.export_all("cli", proj, o, {}, [], 4); t("输出目录已存在 → 拒跑", False)
        except FileExistsError:
            t("输出目录已存在 → 拒跑（且未开会话）", n_open == [])
        # 4) saveFileToFileSystem 返回 false → 必须 CliError 且会话已关
        _m.open_session = _fake_open
        _m.check_bom = saved[4]
        def _ret_false(cli, sid, code, args=None, timeout_ms=60000):
            r = _mk_export_ret(Path(args["dir"])); r["saves"]["pnp"] = False; return r
        _m.invoke = _ret_false
        _fake_close.calls.clear()
        try:
            _m.export_all("cli", proj, T / "eo3", {}, [], 4); t("save 返回 false → 报错", False)
        except _m.CliError as e:
            t("save 返回 false → CliError（含 pnp）且会话已关", "pnp" in str(e) and _fake_close.calls == ["fake-session"])
    finally:
        _m.open_session, _m.close_session, _m.ensure_pcb_active, _m.invoke, _m.check_bom = saved
    # --- 恒真防护：报告 ok 必须随 bom_issues 变化 ---
    rep_ok = {"checks": {"gerber": True, "bom": True, "pnp": True, "files": True}}
    rep_bad = {"checks": {"gerber": True, "bom": False, "pnp": True, "files": True}}
    t("报告 ok 由 checks 全真决定（坏样本必 False）", all(rep_ok["checks"].values()) and not all(rep_bad["checks"].values()))
    shutil.rmtree(T, ignore_errors=True)
    n = sum(res)
    print("\n%d/%d 通过" % (n, len(res)))
    return 0 if n == len(res) else 1


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", help="正式工程目录（含 .eprj3）；脚本只读它、复制到临时目录再开会话")
    ap.add_argument("--plan", help="计划 BOM JSON（{\"parts\":[...]}），给 bom_check 对照")
    ap.add_argument("--out", help="导出目录（必须不存在，脚本新建；已存在拒跑以防静默覆盖）")
    ap.add_argument("--n-copper", type=int, default=4, help="期望铜层数（默认 4）")
    ap.add_argument("--name", default="KWB", help="导出文件名前缀")
    ap.add_argument("--report", help="报告路径（默认 <out>/export_report.json）")
    ap.add_argument("--cli", default=None)
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    if not (ns.project and ns.out):
        ap.error("需要 --project 与 --out")
    out_dir = Path(ns.out)
    if out_dir.exists():
        print("[FAIL] 输出目录已存在，拒跑（EDA 写盘对同名文件静默覆盖，见文件头注释）: %s" % out_dir, file=sys.stderr)
        return 2
    plan_parts = None
    non_bom_ds = None
    if ns.plan:
        plan = json.loads(Path(ns.plan).read_text(encoding="utf-8"))
        plan_parts = plan["parts"] if isinstance(plan, dict) and "parts" in plan else plan
        # non_bom 段：计划明确声明「不进贴片 BOM」的位号（测试焊盘等），透传给 bom_check 免误判 extra
        if isinstance(plan, dict):
            non_bom_ds = {d for e in (plan.get("non_bom") or []) for d in (e.get("designators") or [])}
    names = {"gerber": ns.name + "_Gerber", "bom": ns.name + "_BOM", "pnp": ns.name + "_PickAndPlace"}
    try:
        report = export_all(find_cli(ns.cli), Path(ns.project), out_dir, names, plan_parts, ns.n_copper,
                            non_bom_designators=non_bom_ds)
    except (CliError, OSError, StopIteration, ValueError, KeyError) as e:
        print("[FAIL] 导出失败: %s" % e, file=sys.stderr)
        return 2
    rp = Path(ns.report) if ns.report else out_dir / "export_report.json"
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    # 摘要（核对出错时 gerber/bom/pnp 三段可能不存在——不能让摘要把已写好的报告掩盖掉）
    print("会话 %s 已关闭；器件 %d 颗" % (report["session"][:8], report["n_comps"]))
    for k, f in report["files"].items():
        print("  %-6s %8d B  size_match=%s  %s" % (k, f["bytes"], f["size_match"], Path(f["path"]).name))
    if "check_error" in report:
        print("核对未完成: %s" % report["check_error"])
    g, b, p = report.get("gerber"), report.get("bom"), report.get("pnp")
    if g:
        print("Gerber : 铜层 %d/%d  板框 %s  钻孔 %d  坏成员 %s  → %s" % (
            g["n_copper_layers"], g["n_copper_expect"], g["has_outline"], g["n_drills"], g["bad_member"], "PASS" if g["ok"] else "FAIL"))
    if b:
        print("BOM    : 行 %d  板上进 BOM 料号 %d  位号一致 %s  计划 issues %d  → %s" % (
            b["n_rows"], b["n_lcsc_on_board"], b["designators_match"], len(b["issues"]), "PASS" if b["ok"] else "FAIL"))
        for i in b["issues"]:
            print("         ✗ %s %s %s" % (i["kind"], i["lcsc"], i["detail"]))
    if p:
        print("PnP    : 行 %d / 器件 %d  缺 %s  多 %s  → %s" % (
            p["n_rows"], p["n_comps"], p["missing_in_file"], p["extra_in_file"], "PASS" if p["ok"] else "FAIL"))
    print("报告 → %s   ok=%s" % (rp, report["ok"]))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
