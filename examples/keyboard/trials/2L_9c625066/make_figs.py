# 生成 J1 USB 汇合局部图 + U1 出口/回流示意图（SVG 嵌 HTML）
import json, math
from pathlib import Path

k = Path('examples/keyboard')
out = k / 'trials/2L_9c625066/analysis'
geom = json.load(open(out/'usb_route_geom.json'))
res = json.load(open(out/'USB_试走结果.json'))
W = geom['W']

def pts_attr(pts, color, width_mm, label, dash=''):
    d = 'M' + ' L'.join(f'{x:.4f} {y:.4f}' for x, y in pts)
    da = f' stroke-dasharray="{dash}"' if dash else ''
    return (f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width_mm}" '
            f'stroke-linecap="round" stroke-linejoin="round"{da}><title>{label}</title></path>')

def hole(x, y, r, color, label, fill=None):
    f = fill or color
    return (f'<circle cx="{x}" cy="{y}" r="{r}" fill="{f}" stroke="{color}" '
            f'stroke-width=".04"><title>{label}</title></circle>')

# ================= 图 1: J1 汇合局部 =================
x0, x1, y0, y1 = 155.5, 172.5, 26.5, 70.5
vw, vh = 170, 44   # 视图 mm 尺寸
svg1 = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {y0} {x1-x0} {y1-y0}" font-family="sans-serif">']
# 天线禁区（X=154.039~172.310 Y=0~7，不在本图 y 范围）→ 标注即可
# 板框缺口提示线 (y=6, 不在范围)
# J1 焊盘（顶层已有, 灰）
pads = [('A5',161.24993),('A6',160.24994),('A7',159.75006),('A8',158.75032),
        ('B5',158.24994),('B6',159.24994),('B7',160.75006),('B8',161.75006)]
for nm, px in pads:
    svg1.append(f'<rect x="{px-0.15}" y="67.855" width="0.3" height="1.3" fill="#9aa7b2" stroke="#5c6b78" stroke-width=".03"><title>J1.{nm}</title></rect>')
    svg1.append(f'<text x="{px}" y="69.35" font-size=".9" text-anchor="middle" fill="#445059">{nm}</text>')
# 大焊盘（VBUS/GND）
for nm, px in [('B1A12',156.79985),('B4A9',157.59970),('A4B9',162.40005),('A1B12',163.19989)]:
    svg1.append(f'<rect x="{px-0.25}" y="67.855" width="0.5" height="1.3" fill="#b3bec8" stroke="#5c6b78" stroke-width=".03"><title>J1.{nm}</title></rect>')
# CC1/CC2 顶层竖线（板上已有, 深灰）
svg1.append(pts_attr([(161.24936,68.5038),(161.24936,63.5)], '#7c8894', 0.2032, 'CC1 顶层(已有)'))
svg1.append(pts_attr([(158.24962,68.5038),(158.24962,63.5)], '#7c8894', 0.2032, 'CC2 顶层(已有)'))
# 顶层已有 D+/D- 竖扇出（板上已有, 蓝/橙细线）
svg1.append(pts_attr([(159.25038,68.5038),(159.25038,66.07556)], '#0a7dc4', 0.2032, 'USB_DP B6 顶层(已有)'))
svg1.append(pts_attr([(160.25114,68.5038),(160.25114,66.07556)], '#0a7dc4', 0.2032, 'USB_DP A6 顶层(已有)'))
svg1.append(pts_attr([(159.75006,68.5038),(159.75006,66.83756)], '#e08a2e', 0.2032, 'USB_DN A7 顶层(已有)'))
svg1.append(pts_attr([(160.74898,68.5038),(160.74898,66.83756)], '#e08a2e', 0.2032, 'USB_DN B7 顶层(已有)'))
# 新增: D+ 顶层汇合（实蓝, 稍粗）
for arm in geom['DP_top']:
    svg1.append(pts_attr(arm, '#0a7dc4', W, 'USB_DP 顶层汇合(新增)'))
# 新孔
svg1.append(hole(159.75076, 65.3, 0.225, '#0a7dc4', '新增换层孔 D+ 顶→底'))
# 底层 D+ 主干（蓝, 宽）
svg1.append(pts_attr(geom['DP_bot'][0], '#3aa0dd', W, 'USB_DP 底层主干→R2侧孔'))
# 底层 D- 横线汇合 + 主干（橙, 宽）
svg1.append(pts_attr(geom['DN_bot'][0], '#e08a2e', W, 'USB_DN 底层汇合横线'))
svg1.append(pts_attr(geom['DN_bot'][1], '#e08a2e', W, 'USB_DN 底层主干→R3侧孔'))
# R2/R3 侧换层孔 + 顶层末段（板上已有）
svg1.append(hole(164.98824, 29.718, 0.3048, '#0a7dc4', 'D+ 回顶层孔(已有)'))
svg1.append(hole(169.66184, 29.718, 0.3048, '#e08a2e', 'D- 回顶层孔(已有)'))
svg1.append(pts_attr([(164.98824,29.718),(164.98824,28.194)], '#0a7dc4', 0.254, 'USB_DP→R2.1 顶层(已有)'))
svg1.append(pts_attr([(169.66184,29.718),(169.66184,28.194)], '#e08a2e', 0.254, 'USB_DN→R3.1 顶层(已有)'))
# R2/R3 焊盘
for nm, px, c in [('R2.1',164.989,'#0a7dc4'),('R2.2',166.989,'#5c6b78'),
                  ('R3.1',169.663,'#e08a2e'),('R3.2',171.663,'#5c6b78')]:
    svg1.append(f'<rect x="{px-0.35}" y="27.9" width="0.7" height="0.6" fill="{c}" opacity=".75" stroke="#5c6b78" stroke-width=".03"><title>{nm}</title></rect>')
    svg1.append(f'<text x="{px}" y="27.6" font-size=".9" text-anchor="middle" fill="#445059">{nm}</text>')
# U1 USB 引脚末段示意（顶层已有）
svg1.append(pts_attr([(171.933,24.137),(171.933,26.162),(167.49776,26.67),(166.98976,27.178),(166.98976,28.194)], '#0a7dc4', 0.2286, 'USB_DP_MCU 顶层(已有)'))
svg1.append(pts_attr([(171.933,22.867),(172.80611,22.86762),(173.18711,23.24862),(173.18711,27.559),(172.55211,28.194),(171.66336,28.194)], '#e08a2e', 0.2286, 'USB_DN_MCU 顶层(已有)'))
# 地回流孔标注
for gx, gy in [(158.877,65.024),(161.925,65.151),(163.957,29.718),(168.529,29.591),(170.688,29.718)]:
    svg1.append(hole(gx, gy, 0.3048, '#3f9e63', 'GND 回流孔(已有)', fill='#cfe8d8'))
# 直线区禁切参考地窗口
svg1.append(f'<rect x="164.87394" y="30.988" width="0.7366" height="34.544" fill="#dff0df" opacity=".45" stroke="#3f9e63" stroke-width=".05" stroke-dasharray="1 .5"><title>直线区: 顶层参考地禁切窗口</title></rect>')
svg1.append(f'<text x="165.24" y="47" font-size=".8" fill="#2c6e46" transform="rotate(90 165.24 47)" text-anchor="middle">直线区·顶层参考地禁切</text>')
svg1.append('</svg>')

html1 = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>J1 USB 两极汇合局部图 · 双层试走 v7</title>
<style>body{{font:15px/1.7 'Microsoft YaHei',sans-serif;color:#1c2b36;max-width:1080px;margin:24px auto;padding:0 18px}}
h1{{font-size:22px}} h2{{font-size:17px;margin-top:26px}} svg{{width:100%;background:#f7fafc;border:1px solid #d5dee5}}
.small{{color:#526270}} td{{padding:2px 14px 2px 0}}</style>
<small>会计键盘 / ECR-009b (9C625066) / 双层板改版第一次交付 / 2026-12-14</small>
<h1>J1 USB 两极汇合局部图（底层成对试走 v7）</h1>
<p>顶视图，左下原点。悬停各线段可读网络与层属。<b>蓝 = D+，橙 = D−</b>；宽线 = 新增走线，细线/灰 = 板上已有。</p>
{''.join(svg1)}
<h2>拓扑说明</h2>
<ul>
<li><b>D+（蓝）</b>：J1.B6/A6 顶层竖直扇出（已有）→ 孔下顶层 45° 汇交 (159.751, 65.40) → <b>新增换层孔 (159.751, 65.30)</b> → 底层主干 x=159.751 直下 → y=30.985 右横 → 45° → 回顶层孔 (164.988, 29.718)（已有）→ R2.1（顶层已有）。</li>
<li><b>D−（橙）</b>：J1.A7/B7 顶层竖直扇出（已有）→ 孔内换层 → 底层横线 y=66.838 汇合（159.751→160.749）→ 底层主干 x=160.749 直下 → y=31.618 右横 → 45° → 回顶层孔 (169.662, 29.718)（已有）→ R3.1（顶层已有）。</li>
<li>两极同名脚各自汇合，<b>全板无直角锐角</b>（全部正交/45°），D+ 与 D− 底层最小净距 0.404 mm；D− 主干经过 A6 孔旁净距 0.1585 mm 为全段最紧处，待阻抗定宽后复核。</li>
<li>顶层参考地：新增顶层铜仅 J1 下方汇合三角与新孔（x≤160.26），X≈165.24 直线区顶层零切割；底层主干不在直线区窗口内，D− 底部短横段从窗口下方底层穿过，顶层地铜完整。</li>
<li>回流：主干换层 3 处（新孔、R2/R3 侧孔）+ 汇合区两侧已有 GND 孔 (158.88,65.02)/(161.93,65.15)，底部换层处已有 GND 孔 (163.96/168.53/170.69, ≈29.6) 就近成对。</li>
</ul>
<h2>实测路径长度（试走几何，线宽 0.2286 旧值）</h2>
<table><tr><td>D+ 经 A6</td><td>43.52 mm</td><td>D+ 经 B6</td><td>43.53 mm</td><td>两反插支路差 0.00</td></tr>
<tr><td>D− 经 A7</td><td>48.85 mm</td><td>D− 经 B7</td><td>47.86 mm</td><td>两反插支路差 1.00</td></tr>
<tr><td>D+ 主干</td><td>40.45 mm</td><td>D− 主干</td><td>45.66 mm</td><td>主干差 5.21（四层旧值 3.21/1.21，仅比较）</td></tr></table>
<p class="small">注意：主干差 5.21 mm 超过四层旧值，90 Ω ±10% 与并行等长要求下需在首次布线后评估是否用 45° 蛇形微调 D−（禁止盲加）。焊盘→孔顶扇出长度按板上已有线计。</p>
<p class="small">本图为几何试算，非最终布线；线宽/间距待嘉立创双层阻抗参数确定后复验。</p></html>'''
(out/'07_J1汇合局部图.html').write_text(html1, encoding='utf-8')
print('saved 07')

# ================= 图 2: U1 出口与回流示意 =================
x0, x1, y0, y1 = 100.0, 176.0, 3.0, 32.0
svg2 = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {y0} {x1-x0} {y1-y0}" font-family="sans-serif">']
# 天线禁区
svg2.append(f'<rect x="154.039" y="0" width="18.271" height="7" fill="#f9ced2" opacity=".8" stroke="#c25a63" stroke-width=".06"><title>天线禁布区 X=154.039~172.310 Y=0~7.000 两面禁布线/铜/过孔</title></rect>')
svg2.append(f'<text x="163.2" y="4.2" font-size="1.1" text-anchor="middle" fill="#9c3540">天线禁布区（两面）</text>')
# 缺口
svg2.append(f'<path d="M139.039 3 L139.039 6 L154.039 6 L154.039 3" fill="none" stroke="#8e9ca9" stroke-width=".1" stroke-dasharray=".8 .4"><title>板框缺口 X=139.039~154.039 Y=0~6 禁绕 ROW/COL</title></rect>')
# U1 本体（0.5mm pitch 左右两列）
svg2.append(f'<rect x="154.0" y="6.5" width="18.4" height="20.5" rx=".8" fill="#eef3f7" stroke="#7c8894" stroke-width=".1"><title>U1 ESP32-S3 模组</title></rect>')
svg2.append(f'<text x="163.2" y="17" font-size="1.6" text-anchor="middle" fill="#445059">U1 ESP32-S3</text>')
# 右列引脚（x=171.93）
right_pins = [('1 GND','#3f9e63'),('2 3V3','#b8860b'),('3 EN','#5c6b78'),
              ('4 COL0','#4a5fa5'),('5 COL1','#4a5fa5'),('6 COL2','#4a5fa5'),
              ('7 COL3','#4a5fa5'),('8 COL4','#4a5fa5'),('9 BL_EN','#7a4f9e'),
              ('10 COL5','#4a5fa5'),('13 USB_DN','#e08a2e'),('14 USB_DP','#0a7dc4')]
for i,(pn,c) in enumerate(right_pins):
    y = 7.627 + i*1.27
    if pn=='10 COL5': y = 19.057
    if pn=='13 USB_DN': y = 22.867
    if pn=='14 USB_DP': y = 24.137
    svg2.append(f'<rect x="171.63" y="{y-0.3}" width="0.6" height="0.6" fill="{c}" opacity=".85"><title>U1.{pn}</title></rect>')
    svg2.append(f'<text x="172.5" y="{y+0.35}" font-size=".95" fill="#1c2b36">{pn}</text>')
# 左列引脚（x=154.43）
left_pins = [('40 GND','#3f9e63'),('39 ROW0','#8a5a2b'),('38 ROW1','#8a5a2b'),
             ('35 ROW3','#8a5a2b'),('34 ROW2','#8a5a2b'),('33 LCD_SDA','#22745b'),
             ('32 LCD_SCL','#22745b'),('27 BOOT','#5c6b78')]
ly = {'40':7.627,'39':8.897,'38':10.167,'35':13.977,'34':15.247,'33':16.517,'32':17.787,'27':24.137}
for pn, c in left_pins:
    p = pn.split()[0]
    y = ly[p]
    svg2.append(f'<rect x="153.9" y="{y-0.3}" width="0.6" height="0.6" fill="{c}" opacity=".85"><title>U1.{pn}</title></rect>')
    svg2.append(f'<text x="153.6" y="{y+0.35}" font-size=".95" text-anchor="end" fill="#1c2b36">{pn}</text>')
# U1.41 底部散热地
svg2.append(f'<circle cx="163.28" cy="16.75" r=".5" fill="#3f9e63" opacity=".85"><title>U1.41 GND 底部散热接地（保留 Y 形支路）</title></circle>')
svg2.append(f'<text x="163.28" y="18.4" font-size=".9" text-anchor="middle" fill="#2c6e46">U1.41</text>')
# 出口方向箭头标注
arrows = [
    (173.2, 11.5, 'COL0~5 → 六列出口（右）→ 底层竖骨架', '#4a5fa5'),
    (173.2, 15.0, 'BL_EN → Q1（改道绕开 EN/BOOT/REXT）', '#7a4f9e'),
    (173.2, 23.5, 'USB_DN/DP_MCU → R3.2/R2.2（顶层已有）', '#b36b1d'),
    (153.4, 12.0, 'ROW0~3 → 四行出口（左）→ 顶层横向', '#8a5a2b'),
    (153.4, 17.5, 'LCD_SCL/SDA → 屏（顶层短路径优先）', '#22745b'),
    (153.4, 24.8, 'BOOT → TP1（保留可测）', '#5c6b78'),
]
for ax, ay, txt, c in arrows:
    svg2.append(f'<text x="{ax}" y="{ay}" font-size="1.0" fill="{c}">← {txt}</text>')
# EN/3V3/VBUS 出口
svg2.append(f'<text x="173.2" y="8.2" font-size="1.0" fill="#5c6b78">← EN → TP2/C4/R1（可测）</text>')
svg2.append(f'<text x="173.2" y="9.5" font-size="1.0" fill="#b8860b">← 3V3 → U2/LDO 域（0.508 主干）</text>')
# 电源回流示意（虚线）
svg2.append(pts_attr([(171.933,8.897),(173.5,8.897),(173.5,22.0)], '#b8860b', .12, '3V3 出口示意', dash='1.2 .6'))
# 地回流示意
svg2.append(pts_attr([(171.933,7.627),(174.3,7.627),(174.3,29.0),(163.2,29.0)], '#3f9e63', .12, 'GND 回流示意: 换层处配地孔', dash='1.2 .6'))
svg2.append(hole(163.957, 29.718, 0.3048, '#3f9e63', '底部换层区 GND 孔(已有)', fill='#cfe8d8'))
svg2.append(hole(168.529, 29.591, 0.3048, '#3f9e63', '底部换层区 GND 孔(已有)', fill='#cfe8d8'))
svg2.append('</svg>')

html2 = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>U1 行列电源出口及回流示意 · 双层试算</title>
<style>body{{font:15px/1.7 'Microsoft YaHei',sans-serif;color:#1c2b36;max-width:1080px;margin:24px auto;padding:0 18px}}
h1{{font-size:22px}} svg{{width:100%;background:#f7fafc;border:1px solid #d5dee5}}
.small{{color:#526270}} li{{margin:4px 0}}</style>
<small>会计键盘 / ECR-009b (9C625066) / 双层板改版第一次交付 / 2026-12-14</small>
<h1>U1 行列电源出口及回流示意</h1>
{''.join(svg2)}
<h2>出口规划（与任务书 §三.3 对应）</h2>
<ul>
<li><b>COL0~5（U1.4/5/6/7/8/10，右列）</b>：从右侧出口后先在主控区右侧竖向分散，再分批进入键区底层竖骨架；禁止六列一起穿 U1 下方地平面。COL0 原 112.5 mm 长横段两面冲突，必须改道或拆段换层。</li>
<li><b>ROW0~3（U1.39/38/34/35，左列）</b>：顶层键区横向为主线，各键二极管短线就近。</li>
<li><b>电源</b>：3V3/VBUS 主干 0.508 起步，U2/U3 之间先试短底层桥接（原位底层初筛无冲突）；J1 局部扇出 0.254 单独核对压降。</li>
<li><b>BL_EN（U1.9）</b>：5 段中 2 段双面受阻，从 U1.9 向 Q1 找新通路，绕开 EN、BOOT、REXT，沿用 ECR-005 背光拓扑。</li>
<li><b>LCD_SCL/SDA（U1.32/33，左列）</b>：SPI 时钟/数据优先顶层短路径，底下留回流地；先确认 LCD1 焊盘到 U1 左列的地连续。</li>
<li><b>USB_DN/DP_MCU（U1.13/14）</b>：顶层末段到 R3.2/R2.2 已有走线保留。</li>
<li><b>EN/BOOT</b>：保留 TP1/TP2 可测性，避免与屏时钟/背光 PWM 长距离平行。</li>
<li><b>U1.41 散热地</b>与 Y 形支路保留；5 块顶层 GND FILL 重铺后逐处验证接地，不留悬铜。</li>
</ul>
<h2>回流原则</h2>
<ul>
<li>顶底同网地铜用回流过孔连接，<b>不按覆盖面积代替实际连通检查</b>；镀通孔跨层后所有 GND 铜必须归为一组。</li>
<li>USB 三处换层（新孔、R2/R3 侧孔）配地回流孔：J1 汇合区已有 (158.88,65.02)/(161.93,65.15)，底部换层区已有 (163.96,29.72)/(168.53,29.59)/(170.69,29.72)。</li>
<li>信号换层处就近配地孔；天线区（粉红）两面禁布线/铜/过孔；缺口区禁绕 ROW/COL。</li>
</ul>
<p class="small">示意图仅表达出口次序与回流路径原则，坐标以飞针表/网表为准，不作为布线依据。</p></html>'''
(out/'08_U1出口及回流示意.html').write_text(html2, encoding='utf-8')
print('saved 08')
