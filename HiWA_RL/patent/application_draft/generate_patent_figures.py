"""Generate cleaner patent-style grayscale figures for the application draft.

The figures are intentionally rendered as simple numbered line drawings. They
are not presentation graphics; they are meant to be readable after insertion
into a patent Word draft and easy for an agent or draftsperson to redraw.
"""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path
from typing import Sequence

TEMP_PILLOW = Path(os.environ.get("TEMP", "")) / "codex_pillow"
if TEMP_PILLOW.exists():
    sys.path.insert(0, str(TEMP_PILLOW))

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parent
OUT = ROOT / "figures"
OUT.mkdir(parents=True, exist_ok=True)

W, H = 2600, 1700
BLACK = (0, 0, 0)
DARK = (70, 70, 70)
MID = (155, 155, 155)
LIGHT = (238, 238, 238)
PALE = (248, 248, 248)
WHITE = (255, 255, 255)


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    bold_candidates = [
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
    ]
    regular_candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
    ]
    for path in (bold_candidates if bold else []) + regular_candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


F_MARK = load_font(38, True)
F_CODE = load_font(26, True)
F_LABEL = load_font(34)
F_SMALL = load_font(28)
F_TINY = load_font(22)
F_AXIS = load_font(20)


def text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
    bbox = draw.multiline_textbbox((0, 0), text, font=font, spacing=6)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def center_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    center: tuple[float, float],
    font: ImageFont.ImageFont = F_LABEL,
    fill=BLACK,
    spacing: int = 7,
) -> None:
    bbox = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing, align="center")
    x = center[0] - (bbox[2] - bbox[0]) / 2
    y = center[1] - (bbox[3] - bbox[1]) / 2
    draw.multiline_text((x, y), text, font=font, fill=fill, spacing=spacing, align="center")


def left_text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font=F_SMALL, fill=BLACK) -> None:
    draw.multiline_text(xy, text, font=font, fill=fill, spacing=7)


def new_canvas(mark: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), WHITE)
    draw = ImageDraw.Draw(img)
    draw.rectangle([55, 55, W - 55, H - 55], outline=BLACK, width=3)
    draw.text((95, 88), mark, font=F_MARK, fill=BLACK)
    return img, draw


def save(img: Image.Image, filename: str) -> None:
    path = OUT / filename
    img.save(path, "PNG", optimize=True, dpi=(300, 300))
    print(path)


def draw_box(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int, int, int],
    code: str,
    label: str,
    fill=LIGHT,
    width: int = 4,
) -> None:
    draw.rectangle(xy, fill=fill, outline=BLACK, width=width)
    tag_w = max(64, text_size(draw, code, F_CODE)[0] + 24)
    tag_h = 42
    draw.rectangle([xy[0], xy[1], xy[0] + tag_w, xy[1] + tag_h], fill=BLACK, outline=BLACK)
    draw.text((xy[0] + 12, xy[1] + 6), code, font=F_CODE, fill=WHITE)
    center_text(draw, label, ((xy[0] + xy[2]) / 2, (xy[1] + xy[3]) / 2 + 12), F_LABEL)


def draw_chip(draw: ImageDraw.ImageDraw, xy: tuple[int, int, int, int], code: str, label: str) -> None:
    draw.rounded_rectangle(xy, radius=22, fill=PALE, outline=BLACK, width=3)
    draw.text((xy[0] + 22, xy[1] + 16), code, font=F_CODE, fill=BLACK)
    center_text(draw, label, ((xy[0] + xy[2]) / 2 + 24, (xy[1] + xy[3]) / 2), F_SMALL)


def draw_diamond(
    draw: ImageDraw.ImageDraw,
    center: tuple[int, int],
    size: tuple[int, int],
    code: str,
    label: str,
) -> None:
    x, y = center
    w, h = size
    pts = [(x, y - h // 2), (x + w // 2, y), (x, y + h // 2), (x - w // 2, y)]
    draw.polygon(pts, fill=LIGHT, outline=BLACK)
    draw.line(pts + [pts[0]], fill=BLACK, width=4)
    draw.text((x - w // 2 + 32, y - h // 2 + 22), code, font=F_CODE, fill=BLACK)
    center_text(draw, label, (x, y + 14), F_SMALL)


def arrow(draw: ImageDraw.ImageDraw, p1: tuple[int, int], p2: tuple[int, int], width=5, fill=BLACK) -> None:
    draw.line([p1, p2], fill=fill, width=width)
    ang = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
    length = 28
    spread = 0.50
    pts = [
        p2,
        (p2[0] - length * math.cos(ang - spread), p2[1] - length * math.sin(ang - spread)),
        (p2[0] - length * math.cos(ang + spread), p2[1] - length * math.sin(ang + spread)),
    ]
    draw.polygon(pts, fill=fill)


def polyline_arrow(draw: ImageDraw.ImageDraw, pts: Sequence[tuple[int, int]], width=5, fill=BLACK) -> None:
    for a, b in zip(pts[:-2], pts[1:-1]):
        draw.line([a, b], fill=fill, width=width)
    arrow(draw, pts[-2], pts[-1], width=width, fill=fill)


def dashed_line(
    draw: ImageDraw.ImageDraw,
    p1: tuple[int, int],
    p2: tuple[int, int],
    dash: int = 28,
    gap: int = 18,
    width: int = 3,
    fill=DARK,
) -> None:
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    dist = math.hypot(dx, dy)
    if dist == 0:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0
    while pos < dist:
        end = min(pos + dash, dist)
        draw.line(
            [(p1[0] + ux * pos, p1[1] + uy * pos), (p1[0] + ux * end, p1[1] + uy * end)],
            fill=fill,
            width=width,
        )
        pos += dash + gap


def label(draw: ImageDraw.ImageDraw, xy: tuple[int, int], code: str, text: str, font=F_TINY) -> None:
    draw.text(xy, f"{code} {text}", font=font, fill=BLACK)


def hatch_polygon(draw: ImageDraw.ImageDraw, pts: Sequence[tuple[int, int]], step: int = 34) -> None:
    draw.polygon(pts, fill=PALE, outline=BLACK)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    for x in range(min_x - (max_y - min_y), max_x + step, step):
        draw.line([(x, max_y), (x + max_y - min_y, min_y)], fill=MID, width=2)
    draw.line(list(pts) + [pts[0]], fill=BLACK, width=4)


def draw_axis_bars(
    draw: ImageDraw.ImageDraw,
    area: tuple[int, int, int, int],
    title: str,
    items: Sequence[tuple[str, float, str]],
    ymax: float,
    note: str,
) -> None:
    x1, y1, x2, y2 = area
    draw.rectangle(area, outline=BLACK, width=3)
    center_text(draw, title, ((x1 + x2) / 2, y1 + 45), F_SMALL)
    base = y2 - 90
    top = y1 + 110
    draw.line([(x1 + 78, top), (x1 + 78, base), (x2 - 45, base)], fill=BLACK, width=3)
    bar_w = 92
    gap = 90
    start = x1 + 155
    fills = [WHITE, LIGHT, (225, 225, 225), (205, 205, 205)]
    for i, (name, val, val_text) in enumerate(items):
        h = int((base - top) * max(0, min(val / ymax, 1)))
        bx = start + i * (bar_w + gap)
        draw.rectangle([bx, base - h, bx + bar_w, base], fill=fills[i % len(fills)], outline=BLACK, width=3)
        if i % 2 == 1:
            for yy in range(base - h + 12, base - 6, 20):
                draw.line([(bx + 6, yy), (bx + bar_w - 6, yy)], fill=MID, width=2)
        center_text(draw, val_text, (bx + bar_w / 2, base - h - 28), F_AXIS)
        center_text(draw, name, (bx + bar_w / 2, base + 42), F_AXIS)
    center_text(draw, note, ((x1 + x2) / 2, y2 - 32), F_AXIS)


def figure_1() -> None:
    img, draw = new_canvas("图1")
    draw_box(draw, (130, 260, 480, 430), "101", "无人机/目标")
    draw_box(draw, (130, 575, 480, 745), "102", "环境约束")
    draw_box(draw, (130, 890, 480, 1060), "103", "风场信息")
    draw_box(draw, (700, 255, 1060, 425), "110", "状态获取")
    draw_box(draw, (700, 575, 1060, 745), "120", "风状态构建")
    draw_box(draw, (1280, 330, 1660, 520), "130", "上层决策")
    draw_chip(draw, (1280, 585, 1660, 700), "131", "waypoint偏移")
    draw_box(draw, (1280, 880, 1660, 1070), "140", "事件触发")
    draw_box(draw, (1900, 455, 2290, 645), "150", "下层执行")
    draw_box(draw, (1900, 880, 2290, 1070), "160", "轨迹输出")

    arrow(draw, (480, 345), (700, 345))
    arrow(draw, (480, 660), (700, 660))
    polyline_arrow(draw, [(480, 975), (590, 975), (590, 660), (700, 660)])
    arrow(draw, (880, 425), (880, 575))
    polyline_arrow(draw, [(1060, 660), (1175, 660), (1175, 425), (1280, 425)])
    arrow(draw, (1470, 520), (1470, 585))
    polyline_arrow(draw, [(1660, 642), (1780, 642), (1780, 550), (1900, 550)])
    arrow(draw, (2095, 645), (2095, 880))
    polyline_arrow(draw, [(1900, 575), (1765, 575), (1765, 975), (1660, 975)])
    polyline_arrow(draw, [(1280, 975), (1165, 975), (1165, 425), (1280, 425)])
    label(draw, (1715, 770), "141", "安全距离/TTC反馈")
    label(draw, (1105, 812), "142", "触发后重规划")
    save(img, "fig1_system_architecture.png")


def figure_2() -> None:
    img, draw = new_canvas("图2")
    x1, x2 = 880, 1710
    ys = [195, 385, 575, 765, 955, 1185, 1445]
    boxes = [
        ("S101", "获取无人机/目标/环境/风场"),
        ("S102", "风速向量投影到机体系"),
        ("S103", "构建风感知上层状态"),
        ("S104", "输出 waypoint 偏移"),
        ("S105", "下层风扰积分与避障"),
        ("S106", "满足触发条件？"),
        ("S107", "输出可执行路径"),
    ]
    for i, (code, text) in enumerate(boxes):
        if code == "S106":
            draw_diamond(draw, ((x1 + x2) // 2, ys[i]), (620, 170), code, text)
        else:
            draw_box(draw, (x1, ys[i] - 75, x2, ys[i] + 75), code, text)
    for i in range(5):
        arrow(draw, ((x1 + x2) // 2, ys[i] + 75), ((x1 + x2) // 2, ys[i + 1] - (85 if i == 4 else 75)))
    arrow(draw, ((x1 + x2) // 2, 1270), ((x1 + x2) // 2, 1370))
    draw.text((1375, 1315), "完成后输出", font=F_TINY, fill=BLACK)
    polyline_arrow(draw, [(980, 1185), (690, 1185), (690, 955), (880, 955)])
    label(draw, (565, 1060), "N", "继续当前 waypoint")
    polyline_arrow(draw, [(1605, 1185), (1915, 1185), (1915, 575), (1710, 575)])
    label(draw, (1935, 880), "Y", "重规划")
    save(img, "fig2_method_flow.png")


def figure_3() -> None:
    img, draw = new_canvas("图3")
    origin = (820, 850)
    draw.ellipse([origin[0] - 58, origin[1] - 58, origin[0] + 58, origin[1] + 58], fill=LIGHT, outline=BLACK, width=4)
    center_text(draw, "UAV", origin, F_SMALL)
    arrow(draw, origin, (1280, 850), width=7)
    arrow(draw, origin, (820, 390), width=6)
    arrow(draw, (420, 1240), origin, width=7)
    dashed_line(draw, (420, 850), (820, 850), width=3)
    dashed_line(draw, (820, 1240), (820, 850), width=3)
    arrow(draw, (420, 850), (820, 850), width=5, fill=DARK)
    arrow(draw, (820, 1240), (820, 850), width=5, fill=DARK)
    label(draw, (1030, 785), "301", "航向")
    label(draw, (850, 515), "302", "横向")
    label(draw, (385, 1190), "303", "环境风")
    label(draw, (520, 790), "304", "沿航向风")
    label(draw, (845, 1080), "305", "横向风")
    draw.arc([610, 640, 1030, 1060], start=315, end=360, fill=BLACK, width=4)
    label(draw, (1040, 1010), "306", "投影分解")

    draw_box(draw, (1535, 375, 2225, 535), "310", "基础状态 37D")
    draw_box(draw, (1535, 710, 2225, 870), "311", "机体系风分量 2D")
    draw_box(draw, (1535, 1075, 2225, 1245), "312", "风感知状态 39D")
    arrow(draw, (1880, 535), (1880, 710))
    arrow(draw, (1880, 870), (1880, 1075))
    center_text(draw, "concat", (2025, 970), F_TINY)
    left_text(draw, (1580, 910), "[沿航向风, 横向风]", F_TINY)
    save(img, "fig3_body_frame_wind.png")


def figure_4() -> None:
    img, draw = new_canvas("图4")
    draw_box(draw, (160, 430, 560, 610), "401", "当前轨迹点")
    draw_box(draw, (770, 430, 1210, 610), "402", "计算距离/TTC")
    draw_diamond(draw, (1460, 520), (430, 190), "403", "低于阈值？")
    draw_box(draw, (1830, 310, 2260, 490), "404", "调用上层策略")
    draw_box(draw, (1830, 655, 2260, 835), "405", "新 waypoint")
    draw_box(draw, (835, 960, 1240, 1145), "406", "继续执行")
    draw_chip(draw, (1510, 1040, 1885, 1155), "407", "冷却步数")
    draw_chip(draw, (1510, 1220, 1885, 1335), "408", "最大次数")
    arrow(draw, (560, 520), (770, 520))
    arrow(draw, (1210, 520), (1245, 520))
    arrow(draw, (1675, 520), (1830, 400))
    arrow(draw, (2045, 490), (2045, 655))
    polyline_arrow(draw, [(1830, 745), (1460, 745), (1460, 615)])
    polyline_arrow(draw, [(1460, 615), (1460, 1050), (1240, 1050)])
    polyline_arrow(draw, [(835, 1050), (360, 1050), (360, 610)])
    label(draw, (1720, 435), "Y", "触发")
    label(draw, (1360, 830), "N", "未触发")
    draw.line([(390, 1350), (2220, 1350)], fill=BLACK, width=3)
    draw.line([(390, 1350), (390, 1225)], fill=BLACK, width=3)
    dashed_line(draw, (420, 1285), (2200, 1285), width=2)
    draw.line([(430, 1335), (700, 1320), (990, 1292), (1260, 1268), (1540, 1240), (1830, 1215), (2140, 1190)], fill=BLACK, width=4)
    label(draw, (420, 1180), "409", "指标曲线")
    label(draw, (1900, 1300), "410", "阈值线")
    save(img, "fig4_event_trigger.png")


def figure_5() -> None:
    img, draw = new_canvas("图5")
    draw.rectangle([125, 220, 2475, 1465], outline=BLACK, width=3)
    nfz = [(1660, 970), (1905, 760), (2185, 1115), (1880, 1345)]
    draw.polygon(nfz, fill=PALE, outline=BLACK)
    draw.line(nfz + [nfz[0]], fill=BLACK, width=4)
    for p1, p2 in [
        ((1785, 960), (1885, 875)),
        ((1715, 1035), (1965, 820)),
        ((1755, 1115), (2040, 875)),
        ((1810, 1200), (2110, 950)),
        ((1880, 1265), (2160, 1035)),
    ]:
        draw.line([p1, p2], fill=MID, width=2)
    label(draw, (1880, 1135), "507", "禁飞区")
    for x, y, r in [(780, 690, 90), (1180, 950, 105), (1700, 560, 80)]:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=LIGHT, outline=BLACK, width=4)
        center_text(draw, "506", (x, y - 8), F_CODE)
    draw.ellipse([420, 1260, 460, 1300], fill=BLACK)
    label(draw, (300, 1315), "501", "当前位置")
    draw.ellipse([1325, 600, 1375, 650], outline=BLACK, width=5)
    label(draw, (1300, 535), "502", "waypoint")
    draw.ellipse([2200, 430, 2250, 480], fill=BLACK)
    label(draw, (2165, 365), "509", "目标")
    path = [(440, 1280), (650, 1135), (895, 1025), (1130, 830), (1360, 625), (1680, 510), (1970, 465), (2225, 455)]
    draw.line(path, fill=BLACK, width=5)
    for p in path[1:-1]:
        draw.ellipse([p[0] - 12, p[1] - 12, p[0] + 12, p[1] + 12], fill=WHITE, outline=BLACK, width=3)
    label(draw, (980, 750), "508", "连续轨迹")
    arrow(draw, (455, 1280), (720, 1120), width=6)
    label(draw, (575, 1218), "503", "期望速度")
    arrow(draw, (455, 1280), (455, 980), width=6, fill=DARK)
    label(draw, (480, 1010), "504", "风速")
    arrow(draw, (455, 1280), (790, 1010), width=7)
    label(draw, (740, 1110), "505", "有效运动")
    arrow(draw, (900, 405), (1110, 525), width=5, fill=DARK)
    label(draw, (790, 350), "510", "动态障碍")
    draw.ellipse([1110 - 42, 525 - 42, 1110 + 42, 525 + 42], fill=PALE, outline=BLACK, width=4)
    save(img, "fig5_lower_execution.png")


def figure_6() -> None:
    img, draw = new_canvas("图6")
    draw_box(draw, (150, 390, 570, 585), "601", "39D状态")
    draw_chip(draw, (790, 210, 1240, 335), "602", "横风强度")
    draw_chip(draw, (790, 435, 1240, 560), "603", "漂移预测")
    draw_chip(draw, (790, 660, 1240, 785), "604", "风风险评分")
    draw_box(draw, (1465, 390, 1895, 585), "605", "42D状态")
    draw_box(draw, (1465, 850, 1895, 1045), "606", "阈值调节")
    draw_box(draw, (2055, 850, 2420, 1045), "607", "安全距离")
    draw_box(draw, (2055, 390, 2420, 585), "608", "提前触发")
    arrow(draw, (570, 490), (790, 272))
    arrow(draw, (570, 490), (790, 498))
    arrow(draw, (570, 490), (790, 722))
    arrow(draw, (1240, 272), (1465, 490))
    arrow(draw, (1240, 498), (1465, 490))
    arrow(draw, (1240, 722), (1465, 490))
    arrow(draw, (1678, 585), (1678, 850))
    arrow(draw, (1895, 948), (2055, 948))
    arrow(draw, (2238, 850), (2238, 585))
    polyline_arrow(draw, [(1240, 722), (1360, 722), (1360, 948), (1465, 948)])

    x1, y1, x2, y2 = 150, 1115, 1240, 1450
    draw.rectangle([x1, y1, x2, y2], outline=BLACK, width=3)
    draw.line([(x1 + 90, y2 - 70), (x2 - 60, y2 - 70)], fill=BLACK, width=3)
    draw.line([(x1 + 90, y2 - 70), (x1 + 90, y1 + 55)], fill=BLACK, width=3)
    draw.line([(x1 + 120, y2 - 115), (x1 + 320, y2 - 145), (x1 + 535, y2 - 190), (x1 + 750, y2 - 245), (x1 + 970, y2 - 290)], fill=BLACK, width=5)
    label(draw, (x1 + 135, y1 + 75), "609", "风险越高，阈值越大")
    draw.text((x2 - 275, y2 - 55), "风险", font=F_TINY, fill=BLACK)
    draw.text((x1 + 15, y1 + 65), "阈值", font=F_TINY, fill=BLACK)
    save(img, "fig6_wind_risk_trigger.png")


def figure_7() -> None:
    img, draw = new_canvas("图7")
    draw_axis_bars(
        draw,
        (140, 220, 1220, 760),
        "7(a) 重规划频率",
        [("periodic", 1.00, "1.000"), ("event", 0.255, "0.255"), ("event", 0.153, "0.153")],
        1.0,
        "下降 74.5%-84.7%",
    )
    draw_axis_bars(
        draw,
        (1380, 220, 2460, 760),
        "7(b) 强风成功率 ws=4",
        [("blind", 0.500, "0.500"), ("aware", 0.800, "0.800")],
        1.0,
        "成功率提升",
    )
    draw_axis_bars(
        draw,
        (140, 930, 1220, 1470),
        "7(c) 强风碰撞率 ws=4",
        [("blind", 0.133, "0.133"), ("aware", 0.033, "0.033")],
        0.16,
        "碰撞率下降",
    )
    draw_axis_bars(
        draw,
        (1380, 930, 2460, 1470),
        "7(d) 强横风 SR 增益",
        [("base", 0.000, "0"), ("risk", 0.208333, "+0.208333")],
        0.25,
        "风险增强",
    )
    save(img, "fig7_experiment_effects.png")


def main() -> None:
    figure_1()
    figure_2()
    figure_3()
    figure_4()
    figure_5()
    figure_6()
    figure_7()


if __name__ == "__main__":
    main()
