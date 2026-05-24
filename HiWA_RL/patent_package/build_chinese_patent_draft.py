"""Build the Chinese patent draft package and DOCX.

The generated DOCX uses the group's lightning draft DOCX as the base package
so the output remains close to the internal draft format, while replacing the
body with this invention's Chinese patent text.
"""
from __future__ import annotations

import html
import math
import shutil
import subprocess
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import xml.etree.ElementTree as ET

import matplotlib.pyplot as plt
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch, Rectangle
from matplotlib.font_manager import FontProperties


ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parent
FIG_DIR = ROOT / "figures"
APPENDIX_DIR = ROOT / "appendix"
REFERENCE_DOCX = WORKSPACE / "reference_docs" / "lightning_patent_draft.docx"
OUT_DOCX = ROOT / "一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统_专利初稿_说明书规范版.docx"
OUT_MD = ROOT / "patent_draft.md"
TITLE = "一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统"


def _font():
    for fp in (
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simsun.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
    ):
        if fp.exists():
            return FontProperties(fname=str(fp))
    return None


FONT = _font()


def _configure_matplotlib_font():
    if FONT is None:
        return
    try:
        from matplotlib import font_manager
        font_file = FONT.get_file()
        if font_file:
            font_manager.fontManager.addfont(font_file)
        family = FONT.get_name()
    except Exception:
        family = "SimHei"
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = [
        family,
        "Microsoft YaHei",
        "SimHei",
        "Noto Sans SC",
        "STSong",
        "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False


_configure_matplotlib_font()


def _set_font(ax):
    if FONT is not None:
        for item in ([ax.title, ax.xaxis.label, ax.yaxis.label] +
                     ax.get_xticklabels() + ax.get_yticklabels()):
            item.set_fontproperties(FONT)


def _box(ax, xy, wh, text, fontsize=12):
    x, y = xy
    w, h = wh
    ax.add_patch(Rectangle((x, y), w, h, fill=False, lw=1.6, ec="black"))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
            fontsize=fontsize, fontproperties=FONT, linespacing=1.25)


def _arrow(ax, p1, p2, text=None, offset=(0, 0)):
    ax.add_patch(FancyArrowPatch(
        p1, p2, arrowstyle="->", mutation_scale=14, lw=1.4, color="black"))
    if text:
        mx = (p1[0] + p2[0]) / 2 + offset[0]
        my = (p1[1] + p2[1]) / 2 + offset[1]
        ax.text(mx, my, text, ha="center", va="center", fontsize=10,
                fontproperties=FONT)


def _generate_legacy_colored_figures():
    FIG_DIR.mkdir(parents=True, exist_ok=True)

    colors = {
        "blue": "#62a9df",
        "cyan": "#52c6c8",
        "green": "#aade8e",
        "orange": "#f3b266",
        "pink": "#f3b2b5",
        "yellow": "#f5de7a",
        "lavender": "#c9bce8",
        "pale_blue": "#d9ecfb",
        "pale_cyan": "#d8f2f1",
        "pale_green": "#e5f5d8",
        "pale_orange": "#fde9cf",
        "pale_pink": "#fde1e2",
        "pale_yellow": "#fff5cf",
        "white": "#ffffff",
    }

    def canvas(width=150, height=90, figsize=(12.6, 7.4)):
        fig, ax = plt.subplots(figsize=figsize, dpi=240)
        ax.set_xlim(0, width)
        ax.set_ylim(0, height)
        ax.axis("off")
        fig.patch.set_facecolor("white")
        return fig, ax

    def round_box(ax, x, y, w, h, text, fs=10.5, fill="#ffffff",
                  edge="#333333", lw=1.15, bold=False, radius=1.2):
        patch = FancyBboxPatch(
            (x, y), w, h,
            boxstyle=f"round,pad=0.02,rounding_size={radius}",
            linewidth=lw, edgecolor=edge, facecolor=fill)
        ax.add_patch(patch)
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
                fontsize=fs, fontproperties=FONT, linespacing=1.18,
                fontweight="bold" if bold else "normal")
        return patch

    def stage(ax, x, y, w, h, title, fill, fs=11):
        patch = FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.03,rounding_size=1.5",
            linewidth=1.35, edgecolor="#333333", facecolor=fill)
        ax.add_patch(patch)
        ax.text(x + w / 2, y + h - 3.0, title, ha="center", va="top",
                fontsize=fs, fontproperties=FONT, fontweight="bold")
        return patch

    def arrow(ax, p1, p2, rad=0.0, text=None, fs=8.5,
              color="#333333", lw=1.25, ms=14):
        ax.add_patch(FancyArrowPatch(
            p1, p2, arrowstyle="-|>", mutation_scale=ms, lw=lw,
            color=color, connectionstyle=f"arc3,rad={rad}"))
        if text:
            mx = (p1[0] + p2[0]) / 2
            my = (p1[1] + p2[1]) / 2
            ax.text(mx, my, text, ha="center", va="center", fontsize=fs,
                    fontproperties=FONT, bbox=dict(fc="white", ec="none", pad=0.7))

    def title(ax, text, x=75, y=86):
        ax.text(x, y, text, ha="center", va="center", fontsize=14,
                fontproperties=FONT, fontweight="bold")

    # 图1：彩色分区总体流程图
    fig, ax = canvas()
    title(ax, "低空无人机分层闭环路径规划总体流程")
    stage(ax, 4, 55, 34, 24, "S1：状态与环境输入", colors["blue"])
    stage(ax, 43, 55, 33, 24, "S2：风扰风险状态构建", colors["cyan"])
    stage(ax, 82, 55, 30, 24, "S3：上层 waypoint 策略", colors["green"])
    stage(ax, 18, 14, 45, 27, "S4：executor 执行与轨迹生成", colors["orange"])
    stage(ax, 78, 14, 50, 27, "S5：trigger 风险调度与重规划", colors["pink"])
    round_box(ax, 7, 66, 12, 7, "无人机\n状态", fill=colors["white"], fs=9.0)
    round_box(ax, 21, 66, 12, 7, "任务\n目标", fill=colors["white"], fs=9.0)
    round_box(ax, 7, 58, 12, 7, "障碍物\n状态", fill=colors["white"], fs=9.0)
    round_box(ax, 21, 58, 12, 7, "低空\n风场", fill=colors["white"], fs=9.0)
    round_box(ax, 47, 66, 12, 7, "world\nwind", fill=colors["white"], fs=9.0)
    round_box(ax, 61, 66, 12, 7, "当前航向/\n运动方向", fill=colors["white"], fs=8.7)
    round_box(ax, 48, 58, 22, 7, "机体系 headwind / crosswind", fill=colors["white"], fs=8.8)
    round_box(ax, 85, 66, 10, 7, "ASAC\npolicy", fill=colors["white"], fs=8.8)
    round_box(ax, 98, 66, 10, 7, "局部\nwaypoint", fill=colors["white"], fs=8.8)
    round_box(ax, 23, 27, 12, 7, "当前真实\n位置", fill=colors["white"], fs=8.7)
    round_box(ax, 38, 27, 12, 7, "风扰\n积分", fill=colors["white"], fs=8.7)
    round_box(ax, 48, 18, 11, 7, "executed\npath", fill=colors["white"], fs=8.6)
    round_box(ax, 82, 28, 10, 7, "clearance", fill=colors["white"], fs=8.0)
    round_box(ax, 94, 28, 10, 7, "TTC", fill=colors["white"], fs=8.5)
    round_box(ax, 106, 28, 10, 7, "drift", fill=colors["white"], fs=8.5)
    round_box(ax, 116, 18, 9, 7, "更新\npath", fill=colors["white"], fs=8.5)
    arrow(ax, (38, 67), (43, 67))
    arrow(ax, (76, 67), (82, 67))
    arrow(ax, (95, 66), (98, 66))
    arrow(ax, (97, 55), (50, 41), rad=0.08)
    arrow(ax, (50, 18), (78, 28), rad=-0.08)
    arrow(ax, (39, 27), (38, 27))
    arrow(ax, (50, 27), (48, 22))
    arrow(ax, (92, 31.5), (94, 31.5))
    arrow(ax, (104, 31.5), (106, 31.5))
    arrow(ax, (116, 28), (120, 25))
    ax.plot([125, 141, 141, 112], [21.5, 21.5, 67, 67],
            color="#333333", lw=1.25)
    arrow(ax, (112, 67), (108, 67), text=None)
    ax.text(137, 45, "以当前真实执行位置\n重规划", ha="center", va="center",
            fontsize=8.0, fontproperties=FONT,
            bbox=dict(fc="white", ec="none", pad=0.6))
    fig.savefig(FIG_DIR / "fig1_system_architecture_cn.png",
                bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)

    # 图2：机体系风场状态构建图
    fig, ax = canvas(width=140, height=82, figsize=(12.2, 7.0))
    title(ax, "机体系风场状态构建与 37D 到 39D 状态融合", x=70, y=78)
    stage(ax, 5, 48, 36, 23, "输入量", colors["blue"], fs=11)
    stage(ax, 48, 48, 38, 23, "坐标投影与风扰分解", colors["cyan"], fs=11)
    stage(ax, 94, 48, 38, 23, "风扰风险特征", colors["green"], fs=11)
    stage(ax, 25, 10, 88, 24, "上层策略网络输入", colors["orange"], fs=11)
    round_box(ax, 9, 58, 13, 6.5, "世界坐标风\nwx, wy, wz", fill=colors["white"], fs=8.8)
    round_box(ax, 24, 58, 13, 6.5, "当前航向\nψ", fill=colors["white"], fs=8.8)
    round_box(ax, 16, 50, 15, 6.5, "执行速度/\n目标方向", fill=colors["white"], fs=8.8)
    round_box(ax, 54, 57.5, 26, 7.5, "风向量投影到当前航向坐标系", fill=colors["white"], fs=9.2)
    round_box(ax, 54, 49.0, 26, 6.5, "相对风与有效地速计算", fill=colors["white"], fs=9.2)
    round_box(ax, 97, 58, 14, 6.8, "沿航向风\nheadwind", fill=colors["white"], fs=8.7)
    round_box(ax, 114, 58, 14, 6.8, "侧风分量\ncrosswind", fill=colors["white"], fs=8.7)
    round_box(ax, 97, 50, 14, 6.8, "有效地速\nv_eff", fill=colors["white"], fs=8.7)
    round_box(ax, 114, 50, 14, 6.8, "横向漂移\n估计", fill=colors["white"], fs=8.7)
    round_box(ax, 30, 20.5, 22, 7.8, "37D 基础状态向量\n位置/目标/距离/进度/净空等", fill=colors["white"], fs=8.8)
    round_box(ax, 61, 20.5, 18, 7.8, "拼接 + 归一化\n+ 风扰风险评分", fill=colors["white"], fs=8.8)
    round_box(ax, 88, 20.5, 18, 7.8, "39D wind-aware\n状态向量", fill=colors["white"], fs=8.8)
    arrow(ax, (41, 57), (48, 57))
    arrow(ax, (86, 57), (94, 57))
    arrow(ax, (111, 50), (78, 28), rad=-0.15)
    arrow(ax, (52, 24.5), (61, 24.5))
    arrow(ax, (79, 24.5), (88, 24.5))
    ax.text(70, 40, "将环境风场转换为与当前航迹耦合的风险状态",
            ha="center", va="center", fontsize=10.5, fontproperties=FONT,
            fontweight="bold")
    fig.savefig(FIG_DIR / "fig2_method_flow_cn.png",
                bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)

    # 图3：事件触发与 TTC 重规划机制图
    fig, ax = canvas(width=145, height=86, figsize=(12.4, 7.2))
    title(ax, "事件触发与 TTC 风险驱动重规划机制", x=72.5, y=82)
    stage(ax, 6, 51, 28, 23, "执行轨迹输入", colors["orange"], fs=11)
    stage(ax, 40, 51, 63, 23, "风险事件判断", colors["cyan"], fs=11)
    stage(ax, 110, 51, 28, 23, "重规划调度", colors["pink"], fs=11)
    stage(ax, 28, 12, 92, 26, "闭环输出", colors["green"], fs=11)
    round_box(ax, 10, 61, 9.5, 6.8, "当前真实\n位置", fill=colors["white"], fs=8.5)
    round_box(ax, 21.5, 61, 9.5, 6.8, "executed\npath", fill=colors["white"], fs=8.5)
    for x, label in zip([44, 55.5, 67, 78.5, 90],
                        ["clearance", "distance", "TTC", "cross-track", "dynamic\nprediction"]):
        round_box(ax, x, 60.8, 9.8, 6.8, label, fill=colors["white"], fs=7.7)
    ax.text(71.5, 54.5, "基于 actual executed path，而非仅基于 planned path",
            ha="center", fontsize=8.6, fontproperties=FONT)
    round_box(ax, 114, 61, 9.5, 6.8, "阈值/\n冷却", fill=colors["white"], fs=8.5)
    round_box(ax, 126, 61, 8.5, 6.8, "是否\n触发", fill=colors["white"], fs=8.5)
    round_box(ax, 35, 22, 17, 7, "否：继续执行\n当前 waypoint", fill=colors["white"], fs=8.5)
    round_box(ax, 63, 22, 19, 7, "是：当前真实位置\n作为新起点", fill=colors["white"], fs=8.3)
    round_box(ax, 93, 22, 15, 7, "调用 ASAC\n生成新 path", fill=colors["white"], fs=8.5)
    arrow(ax, (34, 62.5), (40, 62.5))
    arrow(ax, (103, 62.5), (110, 62.5))
    arrow(ax, (123.5, 64.3), (126, 64.3))
    arrow(ax, (130, 51), (102, 38), rad=-0.05, text="触发", fs=8.2)
    arrow(ax, (130, 51), (46, 38), rad=0.10, text="未触发", fs=8.2)
    arrow(ax, (52, 25.5), (63, 25.5))
    arrow(ax, (82, 25.5), (93, 25.5))
    arrow(ax, (100, 29), (94, 51), rad=0.12, text="更新 waypoint", fs=8.2)
    fig.savefig(FIG_DIR / "fig3_wind_risk_state_cn.png",
                bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)

    # 图4：planned path 与 executed path 闭环对比图
    fig, ax = canvas(width=145, height=86, figsize=(12.4, 7.2))
    title(ax, "规划路径与实际执行轨迹的闭环重规划对比", x=72.5, y=82)
    ax.add_patch(FancyBboxPatch((5, 10), 135, 62,
                                boxstyle="round,pad=0.03,rounding_size=1.8",
                                linewidth=1.2, edgecolor="#333333",
                                facecolor=colors["pale_blue"]))
    ax.add_patch(Circle((84, 43), 14, facecolor=colors["pale_pink"],
                        edgecolor="#d76d70", lw=1.4, alpha=0.9))
    ax.text(89, 62, "低净空 / TTC\n风险区域", fontsize=9.2,
            fontproperties=FONT, ha="center", va="center",
            bbox=dict(fc="white", ec="none", pad=0.6))
    ax.plot([18, 39, 63, 91, 126], [18, 32, 39, 55, 65],
            "--", color="#3d3d3d", lw=2.0)
    ax.plot([18, 32, 49, 66, 82, 96], [18, 25, 28, 35, 41, 47],
            color="#e38143", lw=3.0)
    ax.plot([66, 78, 93, 109, 126], [35, 45, 55, 61, 65],
            color="#2f9e44", lw=3.4)
    ax.scatter([18, 126, 66], [18, 65, 35], s=[45, 45, 55],
               c=["black", "black", "#2f9e44"], zorder=5)
    arrow(ax, (45, 22), (51, 31), text="风扰漂移", color="#e38143", fs=8.5)
    arrow(ax, (68, 36), (77, 45), text="触发重规划", color="#2f9e44", fs=8.5)
    round_box(ax, 12, 61, 24, 6, "规划路径：参考安全", fill=colors["white"], fs=8.8)
    round_box(ax, 12, 53, 26, 6, "无重规划 executed path：\n净空被快速吃掉", fill=colors["pale_orange"], fs=8.2)
    round_box(ax, 12, 44, 26, 6, "事件/TTC 重规划：\n从真实位置更新 path", fill=colors["pale_green"], fs=8.2)
    ax.text(14, 12.5, "起点", fontsize=9.5, fontproperties=FONT)
    ax.text(122, 68, "目标", fontsize=9.5, fontproperties=FONT)
    fig.savefig(FIG_DIR / "fig4_executed_replan_loop_cn.png",
                bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)

    shutil.copyfile(FIG_DIR / "fig2_method_flow_cn.png",
                    FIG_DIR / "fig2_wind_risk_state_cn.png")
    shutil.copyfile(FIG_DIR / "fig4_executed_replan_loop_cn.png",
                    FIG_DIR / "fig3_planned_executed_replan_cn.png")


def generate_chinese_figures():
    """Generate patent-disclosure figures from real experiment outputs.

    These four images intentionally replace the previous architecture/principle
    drawings.  They are evidence figures for the internal disclosure draft.
    """
    FIG_DIR.mkdir(parents=True, exist_ok=True)

    import sys
    import numpy as np
    import pandas as pd
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    from matplotlib.text import Text

    if str(WORKSPACE) not in sys.path:
        sys.path.insert(0, str(WORKSPACE))

    palette = {
        "main": "#2F80C0",
        "aware": "#2BA970",
        "blind": "#F28E2B",
        "periodic": "#D66767",
        "planner": "#7B6FD0",
        "rrt": "#7A7A7A",
        "astar": "#8CB7D9",
        "ttc": "#22A06B",
        "event": "#4C78A8",
        "grid": "#DDE3EA",
        "risk": "#F4A7A7",
    }

    variant_labels = {
        "event_wind_aware": "事件触发-风感知",
        "event_wind_blind": "事件触发-无风感知",
        "periodic_wind_aware_h5": "固定周期h5-风感知",
        "periodic_wind_blind_h5": "固定周期h5-无风感知",
        "planner_only_wind_blind": "仅初始规划",
        "rrtstar": "RRT*",
        "astar_3d": "A*-3D",
        "flat_asac": "Flat ASAC",
    }

    def apply_font(fig):
        if FONT is not None:
            for obj in fig.findobj(Text):
                obj.set_fontproperties(FONT)

    def style_ax(ax):
        ax.grid(True, axis="y", color=palette["grid"], lw=0.8, alpha=0.9)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.tick_params(labelsize=9)

    def save(fig, name):
        apply_font(fig)
        fig.savefig(FIG_DIR / name, dpi=300, bbox_inches="tight",
                    pad_inches=0.18, facecolor="white")
        plt.close(fig)

    def tech_canvas(figsize=(14.2, 7.2), xlim=(0, 120), ylim=(0, 72)):
        fig, ax = plt.subplots(figsize=figsize, dpi=300)
        ax.set_xlim(*xlim)
        ax.set_ylim(*ylim)
        ax.axis("off")
        fig.patch.set_facecolor("white")
        return fig, ax

    def tech_box(ax, x, y, w, h, text, fill="#FFFFFF", edge="#3A3A3A",
                 fs=9.4, bold=False, radius=1.2, lw=1.1):
        patch = FancyBboxPatch(
            (x, y), w, h,
            boxstyle=f"round,pad=0.025,rounding_size={radius}",
            facecolor=fill, edgecolor=edge, linewidth=lw)
        ax.add_patch(patch)
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
                fontsize=fs, fontproperties=FONT, linespacing=1.16,
                fontweight="bold" if bold else "normal")
        return patch

    def tech_arrow(ax, start, end, text=None, rad=0, color="#333333",
                   fs=8.2, lw=1.3):
        ax.add_patch(FancyArrowPatch(
            start, end, arrowstyle="-|>", mutation_scale=14, lw=lw,
            color=color, connectionstyle=f"arc3,rad={rad}"))
        if text:
            ax.text((start[0] + end[0]) / 2, (start[1] + end[1]) / 2,
                    text, ha="center", va="center", fontsize=fs,
                    fontproperties=FONT,
                    bbox=dict(facecolor="white", edgecolor="none", pad=0.8))

    tech_colors = {
        "blue": "#D8ECFA",
        "cyan": "#D9F2F1",
        "green": "#E2F3D8",
        "orange": "#FCE8CF",
        "pink": "#F9DDE3",
        "lav": "#E6E1F5",
        "yellow": "#FFF2C8",
        "line": "#334155",
    }

    # 图1：低空风扰闭环导航方法流程图。
    fig, ax = tech_canvas(figsize=(14.4, 7.2), xlim=(0, 128), ylim=(0, 74))
    ax.text(64, 70, "低空风扰闭环导航方法流程图", ha="center",
            va="center", fontsize=15, fontproperties=FONT, fontweight="bold")
    steps = [
        (5, 48, 17, 10, "状态获取\n无人机/目标/障碍物/风场", tech_colors["blue"]),
        (28, 48, 18, 10, "风场信息转换\n航向耦合风险状态", tech_colors["cyan"]),
        (52, 48, 17, 10, "上层航点决策\n局部航点", tech_colors["green"]),
        (75, 48, 17, 10, "下层风扰执行\n实际轨迹片段", tech_colors["orange"]),
        (98, 48, 18, 10, "风险事件检测\n净空/TTC/漂移", tech_colors["pink"]),
    ]
    for x0, y0, w0, h0, label, fill in steps:
        tech_box(ax, x0, y0, w0, h0, label, fill=fill, fs=8.9, bold=True)
    for (x1, _, w1, _, _, _), (x2, _, _, _, _, _) in zip(steps, steps[1:]):
        tech_arrow(ax, (x1 + w1, 53), (x2, 53))
    tech_box(ax, 38, 22, 19, 10, "未触发\n继续执行当前航点", fill="#FFFFFF", fs=9.0)
    tech_box(ax, 70, 22, 22, 10, "触发重规划\n当前真实位置作新起点", fill=tech_colors["yellow"], fs=8.9, bold=True)
    tech_box(ax, 99, 22, 18, 10, "输出更新路径\n或实际执行轨迹", fill="#FFFFFF", fs=9.0)
    tech_arrow(ax, (107, 48), (92, 32), text="满足风险事件", rad=-0.08)
    tech_arrow(ax, (98, 48), (57, 32), text="未满足", rad=0.10)
    tech_arrow(ax, (57, 27), (70, 27))
    tech_arrow(ax, (92, 27), (99, 27))
    tech_arrow(ax, (81, 32), (52, 48), text="选择性调用上层策略", rad=0.20)
    ax.text(64, 11, "闭环要点：风扰风险状态 -> 实际执行轨迹评估 -> 风险触发调度 -> 真实位置重规划",
            ha="center", va="center", fontsize=10.5, fontproperties=FONT,
            bbox=dict(facecolor="#F8FAFC", edgecolor="#CBD5E1", pad=5))
    save(fig, "fig1_method_flow_cn.png")

    # 图2：低空无人机闭环导航系统模块结构图。
    fig, ax = tech_canvas(figsize=(14.2, 7.2), xlim=(0, 126), ylim=(0, 74))
    ax.text(63, 70, "低空无人机闭环导航系统模块结构图", ha="center",
            va="center", fontsize=15, fontproperties=FONT, fontweight="bold")
    tech_box(ax, 5, 44, 19, 12, "状态获取模块\n位置/速度/航向\n目标/障碍物/风场", fill=tech_colors["blue"], fs=8.6, bold=True)
    tech_box(ax, 31, 44, 22, 12, "风扰风险状态\n构建模块\n投影/归一化/融合", fill=tech_colors["cyan"], fs=8.6, bold=True)
    tech_box(ax, 60, 44, 22, 12, "上层航点决策模块\n策略网络/规划策略\n输出局部航点", fill=tech_colors["green"], fs=8.5, bold=True)
    tech_box(ax, 89, 44, 22, 12, "下层执行模块\n风扰运动模型\n形成实际轨迹", fill=tech_colors["orange"], fs=8.5, bold=True)
    tech_box(ax, 33, 20, 23, 11, "实际轨迹评估模块\n净空/碰撞/TTC/漂移", fill=tech_colors["pink"], fs=8.5, bold=True)
    tech_box(ax, 65, 20, 24, 11, "事件触发调度模块\n选择性调用上层策略", fill=tech_colors["lav"], fs=8.5, bold=True)
    tech_box(ax, 97, 20, 19, 11, "轨迹输出模块\n更新航点路径\n实际执行轨迹", fill="#FFFFFF", fs=8.5)
    for sx, ex in [((24, 50), (31, 50)), ((53, 50), (60, 50)), ((82, 50), (89, 50))]:
        tech_arrow(ax, sx, ex)
    tech_arrow(ax, (100, 44), (51, 31), text="实际执行轨迹", rad=-0.15)
    tech_arrow(ax, (56, 25.5), (65, 25.5))
    tech_arrow(ax, (89, 25.5), (97, 25.5))
    tech_arrow(ax, (77, 31), (71, 44), text="触发时调度", rad=0.12)
    ax.text(63, 9, "实际部署时，实际执行轨迹可来自仿真下层执行器，也可来自真实飞控、定位或状态估计反馈。",
            ha="center", va="center", fontsize=10.2, fontproperties=FONT,
            bbox=dict(facecolor="#F8FAFC", edgecolor="#CBD5E1", pad=4))
    save(fig, "fig2_system_modules_cn.png")

    # 图3：风扰风险状态构建示意图。
    fig, ax = tech_canvas(figsize=(14.2, 7.2), xlim=(0, 126), ylim=(0, 74))
    ax.text(63, 70, "风扰风险状态构建示意图", ha="center", va="center",
            fontsize=15, fontproperties=FONT, fontweight="bold")
    tech_box(ax, 5, 48, 21, 12, "输入量\n世界坐标风向量 w_t\n当前位置 p_t / 速度 v_t\n当前航向 h_t", fill=tech_colors["blue"], fs=8.4, bold=True)
    tech_box(ax, 35, 50, 28, 10, "航向投影计算\n沿航向风 / 侧风\n公式见正文实施例", fill=tech_colors["cyan"], fs=9.0, bold=True)
    tech_box(ax, 72, 50, 22, 10, "派生风险量\n有效地速\n横向漂移估计", fill=tech_colors["green"], fs=9.0, bold=True)
    tech_box(ax, 101, 50, 18, 10, "风扰风险状态\n相对风/侧风/评分", fill=tech_colors["orange"], fs=8.5, bold=True)
    tech_arrow(ax, (26, 54), (35, 54))
    tech_arrow(ax, (63, 55), (72, 55))
    tech_arrow(ax, (94, 55), (101, 55))
    tech_box(ax, 16, 22, 28, 12, "基础航点规划状态向量\n位置、目标方向、距离、进度\n净空、高度图、禁飞区等", fill="#FFFFFF", fs=8.4)
    tech_box(ax, 52, 22, 23, 12, "风扰风险分量\n沿航向风、侧风\n有效地速、漂移估计等", fill=tech_colors["yellow"], fs=8.5)
    tech_box(ax, 84, 22, 25, 12, "融合状态向量\n输入上层航点决策网络\n例如：37D + 2D -> 39D", fill=tech_colors["lav"], fs=8.4, bold=True)
    tech_arrow(ax, (44, 28), (52, 28))
    tech_arrow(ax, (75, 28), (84, 28))
    ax.text(96, 17, "优选实施例，不限定基础状态维度、风扰分量维度或拼接方式",
            ha="center", va="center", fontsize=9.2, fontproperties=FONT,
            bbox=dict(facecolor="#FFF7ED", edgecolor="#FDBA74", pad=3))
    ax.text(63, 9, "核心作用：将环境风场转换为与当前航迹风险耦合的状态，而不是仅把风向量作为普通输入变量。",
            ha="center", va="center", fontsize=10.1, fontproperties=FONT,
            bbox=dict(facecolor="#F8FAFC", edgecolor="#CBD5E1", pad=4))
    save(fig, "fig3_wind_state_construction_cn.png")

    # 图4：事件触发与当前真实位置重规划流程图。
    fig, ax = tech_canvas(figsize=(14.2, 7.2), xlim=(0, 126), ylim=(0, 74))
    ax.text(63, 70, "事件触发与当前真实位置重规划流程图", ha="center",
            va="center", fontsize=15, fontproperties=FONT, fontweight="bold")
    tech_box(ax, 6, 48, 20, 10, "实际执行轨迹片段\nτ_exec", fill=tech_colors["orange"], fs=9.0, bold=True)
    tech_box(ax, 34, 50, 15, 8, "最小净空\n< d_safe", fill="#FFFFFF", fs=8.6)
    tech_box(ax, 53, 50, 15, 8, "TTC\n< τ_safe", fill="#FFFFFF", fs=8.6)
    tech_box(ax, 72, 50, 15, 8, "横向漂移\n> e_cross", fill="#FFFFFF", fs=8.3)
    tech_box(ax, 91, 50, 18, 8, "组合风险评分\n> R_th（可选）", fill="#FFFFFF", fs=8.2)
    tech_arrow(ax, (26, 53), (34, 53))
    for sx in [49, 68, 87]:
        tech_arrow(ax, (sx, 54), (sx + 4, 54))
    tech_box(ax, 49, 30, 27, 10, "风险事件是否满足\n且超过冷却间隔\n且未超过最大重规划次数", fill=tech_colors["pink"], fs=8.4, bold=True)
    tech_arrow(ax, (71, 50), (65, 40), rad=-0.08)
    tech_box(ax, 13, 16, 26, 10, "否\n继续跟踪当前航点\n并更新实际执行轨迹", fill=tech_colors["blue"], fs=8.7)
    tech_box(ax, 55, 14, 29, 12, "是\n以当前真实执行位置 p_exec\n作为新的规划起点", fill=tech_colors["yellow"], fs=8.5, bold=True)
    tech_box(ax, 94, 16, 22, 10, "选择性调用上层策略\n生成更新航点路径", fill=tech_colors["green"], fs=8.5, bold=True)
    tech_arrow(ax, (55, 35), (39, 24), text="未触发", rad=0.08)
    tech_arrow(ax, (70, 30), (70, 26), text="触发")
    tech_arrow(ax, (84, 20), (94, 21))
    tech_arrow(ax, (105, 26), (72, 50), text="进入下一闭环周期", rad=0.23)
    ax.text(63, 8, "组合评分、阈值自适应、冷却间隔属于可选增强机制，不替代净空/TTC/漂移等基础触发规则。",
            ha="center", va="center", fontsize=9.8, fontproperties=FONT,
            bbox=dict(facecolor="#F8FAFC", edgecolor="#CBD5E1", pad=4))
    save(fig, "fig4_risk_replan_flow_cn.png")

    summary_path = WORKSPACE / "results" / "patent_evidence" / "summary.csv"
    periodic_path = WORKSPACE / "results" / "patent_evidence" / "periodic_sweep.csv"
    ttc_pair_path = WORKSPACE / "results" / "_ttc_sanity" / "main_results_pair_level.csv"
    ttc_full_path = WORKSPACE / "results" / "_ttc_sanity" / "main_results.csv"

    summary = pd.read_csv(summary_path)
    primary = summary[summary["wind_dir_deg"].eq(90.0)].copy()

    # 图1：风速增强时任务成功率实验结果。
    selected = [
        "event_wind_aware",
        "event_wind_blind",
        "periodic_wind_aware_h5",
        "planner_only_wind_blind",
        "rrtstar",
        "astar_3d",
    ]
    colors = {
        "event_wind_aware": palette["aware"],
        "event_wind_blind": palette["blind"],
        "periodic_wind_aware_h5": palette["periodic"],
        "planner_only_wind_blind": palette["planner"],
        "rrtstar": palette["rrt"],
        "astar_3d": palette["astar"],
    }
    fig, axes = plt.subplots(1, 2, figsize=(12.8, 5.2), sharey=True)
    for ax, sc in zip(axes, [3, 4]):
        sub = primary[primary["scenario"].eq(sc)]
        for variant in selected:
            v = sub[sub["variant"].eq(variant)].sort_values("wind_speed")
            if v.empty:
                continue
            ax.plot(v["wind_speed"], v["SR"], marker="o", lw=2.4,
                    ms=6, color=colors[variant],
                    label=variant_labels.get(variant, variant))
        ax.set_title(f"S{sc} 动态障碍场景", fontsize=13, fontweight="bold")
        ax.set_xlabel("风速 / (m·s$^{-1}$)", fontsize=11)
        ax.set_ylim(-0.04, 1.04)
        ax.set_xticks(sorted(sub["wind_speed"].unique()))
        style_ax(ax)
    axes[0].set_ylabel("任务成功率", fontsize=11)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=3, frameon=False,
               fontsize=9, bbox_to_anchor=(0.5, -0.03))
    fig.suptitle("风扰强度变化下的任务成功率实验结果", fontsize=15,
                 fontweight="bold", y=1.02)
    fig.tight_layout(rect=[0, 0.08, 1, 0.96])
    save(fig, "fig5_wind_speed_success_cn.png")

    # 图2：风险驱动调度与固定周期重规划的资源/安全对比。
    periodic = pd.read_csv(periodic_path)
    rows = []
    base = primary[
        primary["wind_speed"].eq(4.0)
        & primary["scenario"].isin([3, 4])
    ]
    for name, variant in [
        ("事件触发\n风感知", "event_wind_aware"),
        ("仅初始\n规划", "planner_only_wind_blind"),
        ("RRT*", "rrtstar"),
    ]:
        sub = base[base["variant"].eq(variant)]
        rows.append({
            "method": name,
            "SR": sub["SR"].mean(),
            "collision": sub["collision_rate"].mean(),
            "trigger": sub["trigger_count"].mean(),
        })
    for interval in [5, 10, 20]:
        sub = periodic[
            periodic["scenario"].isin([3, 4])
            & periodic["wind_speed"].eq(4.0)
            & periodic["wind_dir_deg"].eq(90.0)
            & periodic["actor_kind"].eq("wind_aware")
            & periodic["periodic_interval_sweep"].eq(interval)
        ]
        rows.append({
            "method": f"固定周期\nh={interval}",
            "SR": sub["SR"].mean(),
            "collision": sub["collision_rate"].mean(),
            "trigger": sub["trigger_count"].mean(),
        })
    sched = pd.DataFrame(rows)
    order = ["事件触发\n风感知", "固定周期\nh=5", "固定周期\nh=10",
             "固定周期\nh=20", "仅初始\n规划", "RRT*"]
    sched = sched.set_index("method").loc[order].reset_index()

    fig, axes = plt.subplots(1, 2, figsize=(12.6, 5.2))
    x = np.arange(len(sched))
    w = 0.36
    axes[0].bar(x - w / 2, sched["SR"], width=w, color=palette["aware"],
                label="成功率")
    axes[0].bar(x + w / 2, sched["collision"], width=w,
                color=palette["risk"], label="碰撞率")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels(sched["method"], fontsize=9)
    axes[0].set_ylim(0, 1.0)
    axes[0].set_ylabel("比例", fontsize=11)
    axes[0].set_title("同一强侧风条件下的安全结果", fontsize=13,
                      fontweight="bold")
    axes[0].legend(frameon=False, fontsize=9)
    style_ax(axes[0])

    axes[1].bar(x, sched["trigger"], color=[
        palette["aware"], palette["periodic"], palette["periodic"],
        palette["periodic"], palette["planner"], palette["rrt"],
    ])
    axes[1].set_xticks(x)
    axes[1].set_xticklabels(sched["method"], fontsize=9)
    axes[1].set_ylabel("平均上层策略调用次数", fontsize=11)
    axes[1].set_title("风险驱动调度减少无效调用", fontsize=13,
                      fontweight="bold")
    style_ax(axes[1])
    for xi, val in zip(x, sched["trigger"]):
        axes[1].text(xi, val + max(sched["trigger"]) * 0.025, f"{val:.1f}",
                     ha="center", va="bottom", fontsize=8.5)
    fig.suptitle("事件触发重规划相对于固定周期重规划的实验效果",
                 fontsize=15, fontweight="bold", y=1.02)
    fig.tight_layout(rect=[0, 0, 1, 0.95])
    save(fig, "fig6_trigger_periodic_compare_cn.png")

    # 图3：TTC/事件触发/固定周期的安全-调用预算实验图。
    ttc = pd.read_csv(ttc_pair_path)
    alg_order = [
        "TAP (Event-TTC)",
        "TAP (Event-Trigger)",
        "TAP (Periodic Replan)",
        "Flat ASAC",
        "RRT*",
        "APF",
    ]
    labels = {
        "TAP (Event-TTC)": "Event-TTC",
        "TAP (Event-Trigger)": "Distance\nEvent",
        "TAP (Periodic Replan)": "Periodic\nReplan",
        "Flat ASAC": "Flat\nASAC",
        "RRT*": "RRT*",
        "APF": "APF",
    }
    ttc_avg = (
        ttc[ttc["algorithm"].isin(alg_order)]
        .groupby("algorithm")
        .agg(success_pct=("success_pct", "mean"),
             collision_pct=("collision_pct", "mean"),
             trigger_count=("trigger_count", "mean"),
             total_time_ms=("total_time_ms", "mean"),
             min_clearance=("min_clearance", "mean"))
        .reindex(alg_order)
        .reset_index()
    )

    fig, axes = plt.subplots(1, 3, figsize=(14.0, 4.8))
    x = np.arange(len(ttc_avg))
    axes[0].bar(x, ttc_avg["success_pct"] / 100.0, color=palette["ttc"])
    axes[0].plot(x, ttc_avg["collision_pct"] / 100.0, color=palette["risk"],
                 marker="o", lw=2.0, label="碰撞率")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels([labels[a] for a in ttc_avg["algorithm"]],
                            fontsize=8.5)
    axes[0].set_ylim(0, 1.08)
    axes[0].set_ylabel("比例", fontsize=10.5)
    axes[0].set_title("安全结果", fontsize=12.5, fontweight="bold")
    axes[0].legend(frameon=False, fontsize=8.5)
    style_ax(axes[0])

    axes[1].bar(x, ttc_avg["trigger_count"], color=[
        palette["ttc"], palette["event"], palette["periodic"],
        palette["planner"], palette["rrt"], "#B9A0D9",
    ])
    axes[1].set_xticks(x)
    axes[1].set_xticklabels([labels[a] for a in ttc_avg["algorithm"]],
                            fontsize=8.5)
    axes[1].set_ylabel("平均触发/重规划次数", fontsize=10.5)
    axes[1].set_title("调用预算", fontsize=12.5, fontweight="bold")
    style_ax(axes[1])

    axes[2].scatter(ttc_avg["trigger_count"], ttc_avg["success_pct"],
                    s=np.clip(ttc_avg["collision_pct"] + 8, 8, 95) * 9,
                    c=[palette["ttc"], palette["event"], palette["periodic"],
                       palette["planner"], palette["rrt"], "#B9A0D9"],
                    alpha=0.82, edgecolor="white", linewidth=1.0)
    for _, r in ttc_avg.iterrows():
        axes[2].annotate(labels[r["algorithm"]].replace("\n", " "),
                         (r["trigger_count"], r["success_pct"]),
                         xytext=(5, 4), textcoords="offset points",
                         fontsize=8.5)
    axes[2].set_xlabel("平均触发/重规划次数", fontsize=10.5)
    axes[2].set_ylabel("成功率 / %", fontsize=10.5)
    axes[2].set_title("安全性-调用预算折中", fontsize=12.5, fontweight="bold")
    style_ax(axes[2])
    fig.suptitle("TTC触发机制与固定周期/传统基线的实验对比",
                 fontsize=15, fontweight="bold", y=1.02)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    save(fig, "fig7_ttc_trigger_evidence_cn.png")

    # 图4：使用保存的真实执行轨迹文件绘制路径对比。
    def draw_obstacles(ax, terrain):
        for b in getattr(terrain, "buildings", []):
            x0, x1 = b.x_range
            y0, y1 = b.y_range
            ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0,
                                   facecolor="#A8C7E8", edgecolor="#5C88B6",
                                   lw=0.7, alpha=0.55))
        for sb in getattr(terrain, "skybridges", []):
            x0, x1 = sb.x_range
            y0, y1 = sb.y_range
            ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0,
                                   facecolor="#F5C49B", edgecolor="#C98856",
                                   lw=0.8, alpha=0.65, hatch="///"))
        for nfz in getattr(terrain, "no_fly_zones", []):
            ax.add_patch(Circle((nfz.center_xy[0], nfz.center_xy[1]),
                                nfz.radius, facecolor="#D8C6EE",
                                edgecolor="#8E6BB3", lw=1.0,
                                alpha=0.28, linestyle="--"))
        for dt in getattr(terrain, "dynamic_threats", []):
            cx, cy = dt.center[0], dt.center[1]
            ax.add_patch(Circle((cx, cy), dt.radius,
                                facecolor="#F4A7A7", edgecolor="#CB5A5A",
                                lw=1.0, alpha=0.32))

    try:
        from problem.terrain import create_terrain_scenario_3, create_terrain_scenario_4
        terrain_builders = {
            3: lambda: create_terrain_scenario_3(freeze_dynamic=False),
            4: lambda: create_terrain_scenario_4(freeze_dynamic=False),
        }
    except Exception:
        terrain_builders = {}

    full = pd.read_csv(ttc_full_path)
    case = full[
        full["scenario"].eq(3)
        & full["pair_id"].eq(2)
        & full["seed"].eq(42)
        & full["algorithm"].isin([
            "TAP (Event-TTC)",
            "TAP (Event-Trigger)",
            "TAP (Periodic Replan)",
            "Flat ASAC",
            "RRT*",
        ])
    ].copy()
    if case.empty:
        case = full[full["algorithm"].isin([
            "TAP (Event-TTC)",
            "TAP (Event-Trigger)",
            "TAP (Periodic Replan)",
        ])].head(6).copy()

    fig, axes = plt.subplots(1, 2, figsize=(13.2, 5.4),
                             gridspec_kw={"width_ratios": [1.25, 0.9]})
    ax = axes[0]
    terrain = terrain_builders.get(int(case.iloc[0]["scenario"]), lambda: None)()
    if terrain is not None:
        draw_obstacles(ax, terrain)
    line_colors = {
        "TAP (Event-TTC)": palette["ttc"],
        "TAP (Event-Trigger)": palette["event"],
        "TAP (Periodic Replan)": palette["periodic"],
        "Flat ASAC": palette["planner"],
        "RRT*": palette["rrt"],
    }
    legend_handles = [
        Patch(facecolor="#A8C7E8", edgecolor="#5C88B6", alpha=0.55,
              label="建筑/障碍物"),
        Patch(facecolor="#F4A7A7", edgecolor="#CB5A5A", alpha=0.32,
              label="动态风险区"),
    ]
    plotted = []
    for _, r in case.iterrows():
        path_file = WORKSPACE / str(r["path_file"])
        if not path_file.exists():
            path_file = Path(str(r["path_file"]))
        if not path_file.exists():
            continue
        path = np.load(path_file)
        label = labels.get(r["algorithm"], r["algorithm"])
        ax.plot(path[:, 0], path[:, 1], lw=2.2,
                color=line_colors.get(r["algorithm"], "#555555"),
                alpha=0.94, label=label)
        ax.scatter(path[0, 0], path[0, 1], marker="^", s=70,
                   color="#2E7D32", edgecolor="white", linewidth=0.8, zorder=6)
        ax.scatter(path[-1, 0], path[-1, 1], marker="*", s=120,
                   color="#C62828", edgecolor="white", linewidth=0.8, zorder=6)
        plotted.append(r)
    ax.set_xlim(0, 1000)
    ax.set_ylim(0, 1000)
    ax.set_aspect("equal")
    ax.set_title("真实执行轨迹对比", fontsize=13, fontweight="bold")
    ax.set_xlabel("X / m", fontsize=10.5)
    ax.set_ylabel("Y / m", fontsize=10.5)
    ax.grid(True, color=palette["grid"], lw=0.6, alpha=0.75)
    line_handles = [
        Line2D([0], [0], color=line_colors[a], lw=2.4,
               label=labels.get(a, a).replace("\n", " "))
        for a in line_colors
        if a in set(case["algorithm"])
    ]
    ax.legend(handles=legend_handles + line_handles, loc="upper right",
              fontsize=8.2, frameon=True)

    metric = case.set_index("algorithm").reindex([
        "TAP (Event-TTC)",
        "TAP (Event-Trigger)",
        "TAP (Periodic Replan)",
        "Flat ASAC",
        "RRT*",
    ]).dropna(how="all").reset_index()
    y = np.arange(len(metric))
    axm = axes[1]
    axm.barh(y - 0.18, metric["trigger_count"], height=0.34,
             color=palette["periodic"], label="触发/重规划次数")
    axm2 = axm.twiny()
    axm2.barh(y + 0.18, metric["min_clearance"], height=0.34,
              color=palette["ttc"], alpha=0.72, label="最小净空/m")
    axm.set_yticks(y)
    axm.set_yticklabels([labels.get(a, a).replace("\n", " ")
                         for a in metric["algorithm"]], fontsize=8.8)
    axm.invert_yaxis()
    axm.set_xlabel("触发/重规划次数", fontsize=10.5)
    axm2.set_xlabel("最小净空 / m", fontsize=10.5)
    axm.set_title("同一任务样本的执行指标", fontsize=13, fontweight="bold")
    axm.grid(True, axis="x", color=palette["grid"], lw=0.7)
    axm.spines["right"].set_visible(False)
    axm.spines["top"].set_visible(False)
    axm2.spines["right"].set_visible(False)
    axm2.spines["top"].set_visible(False)
    h1, l1 = axm.get_legend_handles_labels()
    h2, l2 = axm2.get_legend_handles_labels()
    axm.legend(h1 + h2, l1 + l2, loc="lower right", frameon=False,
               fontsize=8.5)
    fig.suptitle("实际执行轨迹与闭环重规划效果图", fontsize=15,
                 fontweight="bold", y=1.02)
    fig.tight_layout(rect=[0, 0, 1, 0.95])
    save(fig, "fig8_executed_replan_effect_cn.png")

    # Compatibility copies keep older external references usable, while the
    # generated DOCX uses the new figure numbering.
    shutil.copyfile(FIG_DIR / "fig1_method_flow_cn.png",
                    FIG_DIR / "fig1_system_architecture_cn.png")
    shutil.copyfile(FIG_DIR / "fig3_wind_state_construction_cn.png",
                    FIG_DIR / "fig2_wind_risk_state_cn.png")
    shutil.copyfile(FIG_DIR / "fig8_executed_replan_effect_cn.png",
                    FIG_DIR / "fig3_planned_executed_replan_cn.png")
    shutil.copyfile(FIG_DIR / "fig8_executed_replan_effect_cn.png",
                    FIG_DIR / "fig4_executed_replan_loop_cn.png")


CLAIMS_MD = f"""# 权利要求书

## 权利要求1

1. 一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法，其特征在于，包括如下步骤：

S1、获取无人机当前状态、任务目标状态、低空环境约束信息、障碍物状态信息以及风场信息；

S2、根据所述风场信息和无人机当前运动方向，生成与当前航迹耦合的风扰风险状态；

S3、将所述风扰风险状态以及至少部分无人机当前状态、任务目标状态和低空环境约束信息输入上层航点决策网络，生成局部航点决策结果；

S4、由下层执行器在风扰运动模型下执行所述局部航点决策结果，得到实际执行轨迹；

S5、基于所述实际执行轨迹判断是否满足与净空、碰撞、到碰撞时间、横向漂移或障碍物相对运动相关的风险事件；

S6、当满足所述风险事件时，选择性调用所述上层航点决策网络，并以无人机当前真实执行位置作为新的起点、以原任务目标作为终点生成更新后的航点路径；

S7、输出所述实际执行轨迹或所述更新后的航点路径。

## 从属权利要求

2. 根据权利要求1所述的方法，其特征在于，所述风扰风险状态包括世界坐标系风向量、机体系风分量、相对风分量、有效地速分量、横向漂移估计量或风扰风险评分中的至少一种。

3. 根据权利要求1所述的方法，其特征在于，所述风扰风险状态包括沿无人机当前航向的风分量以及垂直于当前航向的侧风分量。

4. 根据权利要求3所述的方法，其特征在于，所述沿当前航向的风分量和所述侧风分量经归一化后拼接至基础航点规划状态向量中。

5. 根据权利要求1所述的方法，其特征在于，所述上层航点决策网络为强化学习策略网络，用于输出航点偏移量而非完整连续轨迹。

6. 根据权利要求5所述的方法，其特征在于，所述强化学习策略网络采用软演员评论家策略、自适应软演员评论家策略、PPO策略、TD3策略、DDPG策略、模型预测策略或其组合策略。

7. 根据权利要求1所述的方法，其特征在于，所述下层执行器采用离散运动学积分模型、连续运动学模型、动力学模型、飞控跟踪模型或含执行延迟的模型生成实际执行轨迹。

8. 根据权利要求1所述的方法，其特征在于，所述风险事件包括实际执行轨迹上的最小净空低于预设阈值。

9. 根据权利要求1所述的方法，其特征在于，所述风险事件包括基于无人机与动态障碍物相对运动确定的到碰撞时间低于预设阈值。

10. 根据权利要求9所述的方法，其特征在于，所述到碰撞时间基于有效地速、相对速度、预测位移、风扰速度、障碍物速度或其组合计算。

11. 根据权利要求1所述的方法，其特征在于，所述风险事件包括横向航迹偏差或预测横向漂移量超过预设阈值。

12. 根据权利要求1所述的方法，其特征在于，所述风险事件由净空、到碰撞时间、侧风强度、预测漂移量和障碍物相对运动共同形成组合风险评分。

13. 根据权利要求1所述的方法，其特征在于，根据风扰风险状态调整风险事件阈值，使较强侧风或较大预测漂移对应更高的重规划敏感度。

14. 根据权利要求1所述的方法，其特征在于，所述上层航点决策网络仅在初始规划时或满足风险事件时被调用。

15. 根据权利要求1所述的方法，其特征在于，设置冷却间隔或最大重规划次数，以抑制连续风险事件导致的重复重规划。

16. 根据权利要求1所述的方法，其特征在于，安全评估作用于实际执行轨迹，而非仅作用于规划路径、参考路径或规划器生成的样条曲线。

17. 一种低空无人机闭环导航系统，其特征在于，包括：状态获取模块、风扰风险状态构建模块、上层航点决策模块、下层执行模块、事件触发调度模块以及轨迹输出模块；其中，所述事件触发调度模块用于基于实际执行轨迹中的风险事件选择性调用上层航点决策模块，并在重规划时以当前真实执行位置作为新的起点。

18. 一种电子设备，包括处理器和存储器，所述存储器存储有计算机程序，其特征在于，所述计算机程序被处理器执行时实现权利要求1至16任一项所述的方法。

19. 一种计算机可读存储介质，其上存储有计算机程序，其特征在于，所述计算机程序被处理器执行时实现权利要求1至16任一项所述的方法。
"""


DISCLOSURE_MD = f"""# 发明交底书

## 一、发明名称

{TITLE}

## 二、技术领域

本发明涉及低空无人机自主导航、强化学习路径规划、风扰环境下的轨迹执行与安全评估技术领域，尤其涉及一种将低空风场转换为与当前航迹耦合的风扰风险状态，并基于实际执行轨迹触发上层航点策略重规划的闭环导航方法及系统。

## 三、背景技术

低空无人机在城市峡谷、山地边界层、建筑尾流和动态障碍物共存的环境中执行任务时，风扰对轨迹安全的影响并不表现为简单的位置偏移。强侧风会改变有效地速、造成横向漂移、扩大航点跟踪误差，并使到碰撞时间和净空评估出现偏差。

现有基于强化学习或分层规划的无人机导航方法通常更关注规划器输出的参考路径、样条曲线或理想航迹。该类方法即使在规划路径上满足净空约束，也可能在真实执行过程中因为风扰、跟踪滞后、执行延迟或动态障碍物相对运动而进入低净空区域或发生碰撞。因此，仅基于规划路径评估安全性会高估系统在低空风扰环境下的真实安全裕度。

另外，现有事件触发或周期重规划方法多将触发逻辑理解为简单的调用时机选择。固定周期调用上层策略会带来大量无效重规划、航点抖动和计算负担；每一步调用上层策略也不一定改善安全性，反而可能引入轨迹振荡。需要一种风险驱动的高层策略调度机制，使上层航点策略仅在实际执行轨迹出现净空、到碰撞时间或漂移风险时被选择性调用。

## 四、发明目的

本发明旨在解决如下技术问题：

（1）世界坐标风向量难以直接表征当前航迹风险的问题；

（2）固定周期或高频调用上层策略导致无效重规划、计算负载和航点抖动的问题；

（3）规划路径安全与实际执行轨迹安全之间存在失配的问题。

## 五、技术方案

本发明提出一种分层闭环导航体系。该体系将风场信息转换为与无人机当前航向或运动方向相关的风扰风险状态，由上层航点决策网络生成局部航点；下层执行器在风扰运动模型下形成实际执行轨迹；系统不只检查规划路径，而是基于实际执行轨迹中的净空、碰撞、TTC、横向漂移和动态障碍物相对运动判断风险事件；当风险事件满足时，以当前真实执行位置作为新的起点、以原任务目标作为终点重新生成航点路径。

首次申请说明书中预埋的实施变体包括：风场表达可以为无风输入、世界坐标风向量、机体系沿航向/侧风分量、相对风、有效地速、横向漂移估计量或组合风险评分；触发条件可以为净空阈值、距离阈值、TTC阈值、横向漂移阈值、动态障碍物预测或组合阈值；执行器可以采用离散运动学、连续运动学、动力学或飞控跟踪模型；实际执行轨迹可用于碰撞检测、净空评估、漂移评估、TTC评估和重规划触发。

## 六、有益效果

与现有技术相比，本发明至少具有如下有益效果：

（1）将风场信息转换为与当前航迹耦合的风扰风险状态，使输入状态能够直接反映沿航向速度变化、侧向漂移强度和轨迹跟踪风险；

（2）将事件触发机制提升为风险驱动的高层策略调度机制，减少固定周期或高频调用造成的无效重规划；

（3）基于实际执行轨迹而非理想规划路径进行安全评估，能够发现和缓解规划安全与执行安全之间的失配；

（4）重规划以当前真实执行位置为新的起点，避免从旧参考路径或理想位置重规划导致的闭环不一致；

（5）不依赖特定强化学习算法，ASAC、SAC、PPO、TD3、DDPG或模型预测策略均可作为上层航点决策网络的具体实施例。
"""


PRIOR_ART_MD = """# 现有技术对比分析

## 一、最接近现有技术类型

本发明可能面对的最接近现有技术包括：

（1）基于强化学习的无人机路径规划方法；

（2）考虑风场输入的无人机导航或路径跟踪方法；

（3）事件触发式重规划方法；

（4）基于TTC的动态障碍物避碰方法；

（5）分层式全局/局部无人机规划系统。

## 二、区别特征

本发明不应被表述为“ASAC加两个风特征”或“把周期重规划换成事件重规划”。其区别特征应集中在：

（1）将风场信息转换为与当前航迹耦合的风扰风险状态；

（2）基于实际执行轨迹中的风险事件选择性调度上层航点策略；

（3）在触发重规划时以当前真实执行位置作为新的起点；

（4）使用执行轨迹而非规划路径完成净空、碰撞、TTC和漂移评估。

## 三、避免写窄的点

独立权利要求不限定ASAC，不限定必须为body-frame，也不限定具体TTC公式。body-frame headwind/crosswind、ASAC、有效地速TTC、相对速度TTC等均作为优选实施例或从属权利要求。

`periodic_h3/h5/h10/h20`、`always_replan`、`planner_only`仅作为实验基线，用于证明固定周期或最大频率调用不是本发明的技术方案。
"""


EVIDENCE_MD = """# 实验证据整理

## 一、已有证据

当前已有 `results/patent_evidence/full_trials.csv`，共12800行试验数据，覆盖S3/S4低空动态障碍物场景、不同风速、不同风向、多个随机种子和多种规划/重规划策略。

已有对照包括：`event_wind_blind`、`event_wind_aware`、`periodic_wind_blind_h5`、`periodic_wind_aware_h5`、`planner_only_wind_blind`、`flat_asac`、`rrtstar`、`astar_3d`等。

## 二、已有主要结论

（1）事件触发相对于固定周期重规划，在已有S3/S4实验中能够减少无效上层策略调用，并在相同风扰执行条件下降低碰撞风险或提高任务完成率。

（2）`event_wind_aware`相对于`periodic_wind_aware_h5`的平均成功率增量为正，平均碰撞率降低，平均重规划率降低。

（3）现有证据已经能支撑“风险驱动调度比固定周期调用更适合低空风扰闭环导航”的技术效果。

具体百分比和显著性结果宜放入实验附录，不直接写入摘要或独立权利要求。

当前Word初稿中的4张附图均采用已有实验结果生成：图1展示风速增强下的成功率变化，图2展示事件触发与固定周期重规划的安全性和调用次数对比，图3展示TTC触发与多类基线的安全-调用预算折中，图4展示同一任务样本的真实执行轨迹和执行指标。

## 三、其他实施方式中可采用的验证方式

### 1. body-frame vs world-frame

新增 `wind_frame=none|world|body`，指标包括成功率、碰撞率、横向漂移、TTC violation、重规划次数和重规划率。若world-frame与body-frame结果接近，独立权利要求仍保持“与当前运动方向相关的风扰风险状态”的宽表达。

### 2. planned path vs executed trajectory

同时展示规划路径、无重规划执行轨迹、事件/TTC重规划后的执行轨迹，证明规划安全与执行安全之间存在失配，并证明闭环机制能够缓解该问题。

### 3. TTC trigger evidence

对照包括`periodic_h3/h5/h10/h20`、`distance_event`、`event_ttc`、`always_replan`、`planner_only`。指标包括成功率、碰撞率、TTC violation、replan count、replan rate和trigger overhead。
"""


EXAMINER_MD = """# 审查意见预案

## 一、不是抽象算法

本发明并非单纯训练强化学习模型，而是面向低空无人机物理导航闭环：获取风场、障碍物和当前真实执行位置，生成航点决策，通过风扰执行器形成实际执行轨迹，并基于执行轨迹风险事件选择性触发重规划。

## 二、不是普通特征工程

本发明的风扰风险状态并非简单增加输入变量，而是将环境风场转换为与当前航迹耦合的风险状态，使其能够表征沿航向速度变化、横向漂移、有效地速和跟踪误差风险。

## 三、不是简单触发条件

本发明的触发机制是高层策略资源调度机制。其技术效果在于减少固定周期或高频调用造成的无效重规划、航点抖动和计算负担，同时保持或提升风扰下的安全性。

## 四、不是只看规划路径

本发明强调基于实际执行轨迹进行净空、碰撞、TTC和漂移评估。该点用于解决规划路径与真实执行轨迹之间的安全性失配，是工程闭环一致性问题。

## 五、核心表达

本发明区别于普通事件触发分层无人机导航方法之处在于：将风场信息转换为与当前航迹耦合的风扰风险状态，并结合实际执行轨迹中的clearance/TTC风险事件选择性调度上层航点策略；触发重规划时，以当前真实执行位置作为新的起点更新航点路径，从而在低空风扰环境下实现规划、执行与安全评估一致的闭环导航。
"""


TERMS_MD = """# 术语定义

| 术语 | 定义 |
|---|---|
| 低空风扰环境 | 无人机在近地、建筑物、山地或动态障碍物附近飞行时受到空间或时间变化风场影响的环境。 |
| 风扰风险状态 | 由风场信息与无人机当前航向、速度、目标方向或轨迹误差耦合得到的风险表达。 |
| 世界坐标风向量 | 以固定世界坐标系表示的风速分量，例如wx、wy。 |
| 机体系风分量 | 按无人机当前航向投影得到的沿航向风分量和侧风分量。 |
| 上层航点决策网络 | 输出局部航点或航点偏移的策略网络，可采用ASAC、SAC、PPO、TD3、DDPG等。 |
| 下层执行器 | 将航点决策转换为实际执行轨迹的运动学、动力学或飞控跟踪模块。 |
| 实际执行轨迹 | 考虑风扰、跟踪滞后、执行时间和动态障碍物运动后形成的真实轨迹序列。 |
| 风险事件 | 净空不足、碰撞风险、TTC不足、横向漂移过大或障碍物相对运动风险。 |
| TTC | 到碰撞时间，或预测到达碰撞/安全边界的剩余时间。 |
| 以当前真实执行位置重规划 | 触发重规划时使用无人机当前实际执行位置作为新起点，而非使用理想规划路径上的位置。 |
"""


EVIDENCE_MAP_MD = """# 权利要求到证据映射

| 权利要求特征 | 证据模块 | 指标 | 图表 |
|---|---|---|---|
| 风扰风险状态与当前航迹耦合 | wind-aware消融、后续wind-frame消融 | 成功率、碰撞率、横向漂移、TTC violation | 图1、future body/world表 |
| 风险驱动高层策略调度 | event vs periodic实验 | replan count、replan rate、成功率、碰撞率 | 图2、`effect_size.csv`、Pareto图 |
| 基于实际执行轨迹评估 | executed-path evaluator、保存轨迹文件 | executed clearance、collision、drift | 图4、planned/executed表 |
| 以当前真实执行位置重规划 | planned/executed补强实验 | path safety gap、重规划成功率 | 图4 |
| TTC风险事件 | TTC补强实验 | TTC violation、trigger overhead、安全-调用预算 | 图3、future TTC表 |
| ASAC优选实施例 | 当前模型实施例 | 成功率、碰撞率 | `summary.csv`、训练日志 |
| periodic/always-replan基线 | 非权利要求实验对照 | SR与replan rate权衡 | `periodic_sweep.csv`、future always-replan表 |
"""


CODE_MAP_MD = """# 权利要求到代码映射（内部）

本文件仅供内部和代理人理解代码来源，不建议直接作为申请文件提交。

| 技术特征 | 代码/结果位置 | 说明 |
|---|---|---|
| 37D基础航点规划状态 | `rl/waypoint_planner_env.py`, `_get_state()` | 位置、目标方向、距离、进度、净空、高度图、禁飞区特征。 |
| 39D风感知状态 | `rl/waypoint_planner_env.py`, `wind_frame` | 支持`none/world/body`，body为沿航向/侧风优选实施例。 |
| 上层航点策略 | `rl/train_planner.py`, `load_planner()` | ASAC actor为当前实施例。 |
| 下层执行器 | `rl/hierarchical_planner.py`, `_step_kinematics()` | event、TTC、planner-only、periodic共用执行积分器。 |
| 事件触发 | `rl/hierarchical_planner.py`, `plan_with_event_trigger()` | 基于局部距离/净空风险。 |
| TTC触发 | `rl/hierarchical_planner.py`, `plan_with_ttc_trigger()` | 基于动态障碍物相对运动和风修正有效运动。 |
| 实际执行轨迹评估 | `utils/rl_eval.py`, `evaluate_with_executed_path()` | 优先使用`extra_info['executed_path']`计算安全指标。 |
| 风坐标消融入口 | `_wind_frame_ablation.py` | 输出`wind_frame_ablation_full.csv`和summary。 |
| 现有证据包 | `results/patent_evidence/` | 12800行试验数据及统计输出。 |
"""


README_MD = f"""# HiWA_RL 中国发明专利材料包

本目录用于整理“{TITLE}”的中国发明专利初稿与补强实验材料。

## 文件说明

- `01_invention_disclosure.md`：中文发明交底书。
- `02_claims_v0.md`：中文权利要求书草案。
- `03_prior_art_analysis.md`：现有技术对比和区别特征。
- `04_experimental_evidence.md`：现有实验证据和补强实验计划。
- `05_examiner_argument.md`：审查意见预案。
- `06_term_definition.md`：术语定义。
- `07_claim_to_evidence_map.md`：给代理人使用的权利要求到证据映射。
- `07_claim_to_code_map_internal.md`：内部代码映射，不建议直接提交。
- `figures/`：专利附图草图。
- `appendix/`：申请检查表、实验补强方案和法律节奏说明。

## 核心表达

本发明区别于普通事件触发分层无人机导航方法之处在于：将风场信息转换为与当前航迹耦合的风扰风险状态，并结合实际执行轨迹中的clearance/TTC风险事件选择性调度上层航点策略；触发重规划时，以当前真实执行位置作为新的起点更新航点路径，从而在低空风扰环境下实现规划、执行与安全评估一致的闭环导航。

## 生成的Word初稿

`一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统_专利初稿.docx`

## 风坐标消融实验入口

```powershell
python train_planner_windaware.py --wind-frame world
python _wind_frame_ablation.py --frames none world body
```
"""


FIG_README_MD = """# 附图说明

本目录包含专利初稿使用的中文实验效果图。当前目标是给代理人展示技术效果和证据链，不是CNIPA最终提交用黑白线描附图稿。

本版已废弃上一版以架构图、原理图为主的4张图，改为从现有实验结果文件生成的效果图：

- `fig1_system_architecture_cn.png`：风扰强度变化下的任务成功率实验结果。
- `fig2_method_flow_cn.png`：事件触发重规划相对于固定周期重规划的成功率、碰撞率和上层调用次数对比。
- `fig3_wind_risk_state_cn.png`：TTC触发机制与固定周期、距离事件触发及传统基线的安全-调用预算对比。
- `fig4_executed_replan_loop_cn.png`：基于真实保存轨迹文件绘制的实际执行轨迹与闭环重规划效果图。

兼容文件：`fig2_wind_risk_state_cn.png`对应图2内容，`fig3_planned_executed_replan_cn.png`对应图4内容。
"""


CHECKLIST_MD = """# 申请前检查表

## 立即保密冻结

- 不公开论文、代码、状态向量、trigger逻辑、实验图和答辩/组会外发材料。
- 不上传包含核心状态编码、TTC触发和executed path闭环评估逻辑的公开仓库。
- 外部交流只使用不含实现细节的高层描述。

## 7天内提交包

- 完成中文发明交底书。
- 完成中文权利要求书草案。
- 完成核心附图4张。
- 整理12800行已有实验摘要。
- 整理最接近现有技术对比表。

## 提交后补强

- 补body/world/none风坐标消融。
- 补planned path vs executed trajectory图。
- 补TTC、distance、periodic、always-replan、planner-only对照。
"""


PROTOCOL_MD = """# 实验补强方案

## 一、body-frame vs world-frame

目的：证明风场需要转换为与当前航迹耦合的风险状态，同时保留主权利要求的宽保护范围。

实验变体：

- `wind_frame=none`
- `wind_frame=world`
- `wind_frame=body`

实现入口：

- 训练body模型：`python train_planner_windaware.py --wind-frame body`
- 训练world模型：`python train_planner_windaware.py --wind-frame world`
- 评估：`python _wind_frame_ablation.py --frames none world body`

指标：成功率、碰撞率、横向漂移、最小净空、TTC violation、trigger count、replan rate。

## 二、planned vs executed

目的：证明规划路径安全与实际执行轨迹安全存在失配，并证明事件/TTC闭环重规划能够缓解失配。

需要展示：规划路径、无重规划执行轨迹、event/TTC重规划后的执行轨迹、风险区域和重规划点。

## 三、TTC trigger evidence

目的：证明TTC触发不是距离阈值的简单替换，也不是“重规划越多越好”。

对照：`planner_only`、`distance_event`、`event_ttc`、`periodic_h3/h5/h10/h20`、`always_replan`。

指标：成功率、碰撞率、TTC violation、replan count、replan rate、trigger overhead。
"""


LEGAL_MD = """# 法律节奏说明

## 中国首次发明申请

本项目以中国发明专利首次申请为优先路径。申请前应避免论文、代码、状态向量、触发逻辑和实验图公开，以免影响新颖性和创造性判断。

参考：CNIPA Patent Law。

## PCT/海外布局

提交中国首次申请后，再根据论文计划、项目价值和经费安排评估PCT或海外布局。PCT路径参考WIPO规则。

## USPTO provisional

美国临时申请仅在考虑美国临时申请或美国后续布局时参考，不作为中国首次申请的主路径。
"""


# The following v2 content overrides the earlier drafting constants.  It keeps
# the claim scope broad while adding enough implementation detail for an agent
# to draft a concrete Chinese invention disclosure.
CLAIMS_MD = f"""# 权利要求书

## 权利要求1

1. 一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法，其特征在于，包括如下步骤：

S1、获取无人机当前状态、任务目标状态、低空环境约束信息、障碍物状态信息以及风场信息；

S2、根据所述风场信息和无人机当前运动方向，生成与当前航迹耦合的风扰风险状态；

S3、将所述风扰风险状态以及至少部分无人机当前状态、任务目标状态和低空环境约束信息输入上层航点决策网络，生成局部航点决策结果；

S4、由下层执行器在风扰运动模型下执行所述局部航点决策结果，得到实际执行轨迹；

S5、基于所述实际执行轨迹判断是否满足与净空、碰撞、到碰撞时间、横向漂移或障碍物相对运动相关的风险事件；

S6、当满足所述风险事件时，选择性调用所述上层航点决策网络，并以无人机当前真实执行位置作为新的起点、以原任务目标作为终点生成更新后的航点路径；

S7、输出所述实际执行轨迹或所述更新后的航点路径。

## 从属权利要求

2. 根据权利要求1所述的方法，其特征在于，所述风扰风险状态包括世界坐标系风向量、机体系风分量、相对风分量、有效地速分量、横向漂移估计量或风扰风险评分中的至少一种。

3. 根据权利要求1所述的方法，其特征在于，所述风扰风险状态包括沿无人机当前航向的风分量以及垂直于当前航向的侧风分量。

4. 根据权利要求3所述的方法，其特征在于，所述沿当前航向的风分量和所述侧风分量经归一化后拼接至基础航点规划状态向量中；在一个优选实施例中，所述基础航点规划状态向量为37维，拼接两个风扰分量后形成39维状态输入，但所述基础状态维度、风扰分量维度和拼接方式能够根据无人机型号、任务场景或障碍物表达方式调整。

5. 根据权利要求1所述的方法，其特征在于，所述上层航点决策网络用于输出局部航点或航点偏移量，而非直接输出完整连续控制序列。

6. 根据权利要求5所述的方法，其特征在于，所述上层航点决策网络采用强化学习策略网络、模型预测控制策略、采样式规划策略或其组合；在一个优选实施例中，所述强化学习策略网络采用自适应软演员评论家策略。

7. 根据权利要求1所述的方法，其特征在于，所述实际执行轨迹由下层执行器基于风扰运动模型积分得到，或者由真实无人机飞控系统、定位模块或状态估计模块反馈得到。

8. 根据权利要求1所述的方法，其特征在于，所述下层执行器采用离散运动学积分模型、连续运动学模型、动力学模型、飞控跟踪模型或含执行延迟的模型生成实际执行轨迹。

9. 根据权利要求1所述的方法，其特征在于，所述风险事件包括实际执行轨迹上的最小净空低于预设安全净空阈值。

10. 根据权利要求1所述的方法，其特征在于，所述风险事件包括基于无人机与动态障碍物相对运动确定的到碰撞时间低于预设时间阈值。

11. 根据权利要求10所述的方法，其特征在于，所述到碰撞时间基于相对位置、相对速度、有效地速、预测位移、风扰速度、障碍物速度或其组合计算。

12. 根据权利要求1所述的方法，其特征在于，所述风险事件包括实际执行轨迹相对于规划路径的横向航迹偏差或预测横向漂移量超过预设阈值。

13. 根据权利要求1所述的方法，其特征在于，所述风险事件能够由净空风险、到碰撞时间风险、侧风强度、预测漂移量和障碍物相对运动共同形成组合风险评分。

14. 根据权利要求1所述的方法，其特征在于，根据风扰风险状态调整风险事件阈值，使较强侧风或较大预测漂移对应更高的重规划敏感度。

15. 根据权利要求1所述的方法，其特征在于，所述上层航点决策网络仅在初始规划时或满足风险事件时被调用。

16. 根据权利要求1所述的方法，其特征在于，设置冷却间隔或最大重规划次数，以抑制连续风险事件导致的重复重规划。

17. 根据权利要求1所述的方法，其特征在于，安全评估作用于实际执行轨迹，而非仅作用于规划路径、参考路径或规划器生成的样条曲线。

18. 一种低空无人机闭环导航系统，其特征在于，包括：状态获取模块、风扰风险状态构建模块、上层航点决策模块、下层执行模块、实际轨迹评估模块、事件触发调度模块以及轨迹输出模块；其中，所述事件触发调度模块用于基于实际执行轨迹中的风险事件选择性调用上层航点决策模块，并在重规划时以当前真实执行位置作为新的起点。

19. 一种电子设备，包括处理器和存储器，所述存储器存储有计算机程序，其特征在于，所述计算机程序被处理器执行时实现权利要求1至17任一项所述的方法。

20. 一种计算机可读存储介质，其上存储有计算机程序，其特征在于，所述计算机程序被处理器执行时实现权利要求1至17任一项所述的方法。
"""


DISCLOSURE_MD = f"""# 发明交底书

## 一、发明名称

{TITLE}

## 二、技术领域

本发明涉及低空无人机自主导航、强化学习路径规划、风扰环境下的轨迹执行与安全评估技术领域，尤其涉及一种将低空风场转换为与当前航迹耦合的风扰风险状态，并基于实际执行轨迹触发上层航点策略重规划的闭环导航方法及系统。

## 三、背景技术

低空无人机在城市峡谷、山地边界层、建筑尾流和动态障碍物共存的环境中执行任务时，风扰对轨迹安全的影响并不表现为简单的位置偏移。强侧风会改变有效地速、造成横向漂移、扩大航点跟踪误差，并使到碰撞时间和净空评估出现偏差。

现有基于强化学习或分层规划的无人机导航方法通常更关注规划器输出的参考路径、样条曲线或理想航迹。该类方法即使在规划路径上满足净空约束，也可能在真实执行过程中因为风扰、跟踪滞后、执行延迟或动态障碍物相对运动而进入低净空区域或发生碰撞。因此，仅基于规划路径评估安全性会高估系统在低空风扰环境下的真实安全裕度。

另外，现有事件触发或周期重规划方法多将触发逻辑理解为简单的调用时机选择。固定周期调用上层策略会带来大量无效重规划、航点抖动和计算负担；每一步调用上层策略也不一定改善安全性，反而可能引入轨迹振荡。需要一种风险驱动的高层策略调度机制，使上层航点策略仅在实际执行轨迹出现净空、到碰撞时间或漂移风险时被选择性调用。

## 四、发明目的

本发明旨在解决如下技术问题：

（1）世界坐标风向量难以直接表征当前航迹风险的问题；

（2）固定周期或高频调用上层策略导致无效重规划、计算负载和航点抖动的问题；

（3）规划路径安全与实际执行轨迹安全之间存在失配的问题。

## 五、技术方案

本发明提出一种分层闭环导航体系。该体系将风场信息转换为与无人机当前航向或运动方向相关的风扰风险状态，由上层航点决策网络生成局部航点；下层执行器在风扰运动模型下形成实际执行轨迹；系统不只检查规划路径，而是基于实际执行轨迹中的净空、碰撞、TTC、横向漂移和动态障碍物相对运动判断风险事件；当风险事件满足时，以当前真实执行位置作为新的起点、以原任务目标作为终点重新生成航点路径。

首次申请说明书中预埋的实施变体包括：风场表达可以为无风输入、世界坐标风向量、机体系沿航向/侧风分量、相对风、有效地速、横向漂移估计量或组合风险评分；触发条件可以为净空阈值、距离阈值、TTC阈值、横向漂移阈值、动态障碍物预测或组合阈值；执行器可以采用离散运动学、连续运动学、动力学或飞控跟踪模型；实际执行轨迹可用于碰撞检测、净空评估、漂移评估、TTC评估和重规划触发。

### 5.1 现有技术问题与本发明解决方式

| 现有问题 | 本发明对应解决方式 |
|---|---|
| 世界坐标风向量与当前航迹风险不直接对应 | 构建沿航向风、侧风、有效地速、横向漂移估计量等风扰风险状态 |
| 规划路径安全不等于实际执行安全 | 基于下层执行器或飞控反馈形成的实际执行轨迹进行安全评估 |
| 固定周期重规划调用频繁且可能无效 | 采用风险事件触发机制选择性调用上层航点决策网络 |
| 重规划起点与真实位置不一致 | 以当前真实执行位置作为新的起点重新生成航点路径 |
| 强侧风和动态障碍物共同作用下风险变化快 | 引入净空、TTC、横向漂移和组合风险评分等触发规则 |

### 5.2 风扰风险状态构建方法

在一个实施例中，设无人机当前位置为p_t，执行速度为v_t，当前航向或运动方向的单位向量为h_t，世界坐标系风场向量为w_t。可将w_t投影到当前航向相关坐标中，得到沿航向风分量w_parallel = w_t · h_t；侧风分量可表示为w_cross = ||w_t - w_parallel h_t||。沿航向风分量用于表征顺风或逆风造成的有效地速变化，侧风分量用于表征横向漂移和航点跟踪误差风险。

在一个实施例中，有效地速可根据无人机执行速度与风扰速度合成得到，例如v_eff = v_t + w_t，或者根据无人机相对于目标航向的速度投影得到。横向漂移估计量可由侧风分量与预测时间窗口ΔT相乘得到，例如e_cross = w_cross · ΔT，也可以由实际执行轨迹相对于规划路径的横向偏差统计得到。

在一个可选实施例中，可以将净空风险r_clear、TTC风险r_ttc、侧风风险r_wind和漂移风险r_drift加权形成组合风险评分R = a1 r_clear + a2 r_ttc + a3 r_wind + a4 r_drift，并在R超过阈值R_th时触发重规划。组合风险评分属于可选触发方式，不替代净空、TTC或横向漂移等基础触发规则。

在一个优选实施例中，基础航点规划状态向量为37维，将沿航向风分量和侧风分量归一化后拼接至基础状态向量，形成39维状态输入。需要说明的是，基础状态向量维度、风扰风险状态维度以及拼接方式可以根据无人机型号、任务场景和障碍物表达方式进行调整。

### 5.3 风险事件触发规则

基础触发规则包括净空触发、TTC触发和横向漂移触发。在一个实施例中，当实际执行轨迹中任一点与障碍物边界之间的最小距离小于预设安全净空阈值d_safe时，触发重规划。

在一个实施例中，TTC根据无人机与动态障碍物的相对位置向量、相对速度向量以及安全距离阈值计算。当相对速度方向指向障碍物，且预测到达安全距离边界的时间小于预设阈值τ_safe时，判定满足TTC风险事件。该TTC计算方式仅为示例，也可以基于有效地速、预测位移、障碍物速度、风扰速度或其组合确定。

在一个实施例中，当预测横向漂移量大于漂移阈值e_cross，或者实际执行轨迹相对于规划航迹的横向偏差超过阈值时，触发重规划。在另一实施例中，可以将净空风险、TTC风险、侧风风险和横向漂移风险加权形成组合风险评分，并在组合风险评分超过阈值时触发重规划。系统还可以设置冷却间隔或最大重规划次数，以抑制连续风险事件造成的重复调用。

### 5.4 规划路径与实际执行轨迹的区别

规划路径是上层航点决策网络或规划器生成的局部航点序列、参考路径或样条曲线；实际执行轨迹是下层执行器在风扰运动模型、执行延迟、跟踪误差和动态障碍物相对运动影响下形成的真实轨迹片段。实际执行轨迹可以由仿真executor积分得到，也可以由真实无人机飞控系统、定位模块或状态估计模块反馈得到。

因此，本发明不以规划路径上的最小距离作为唯一安全依据，而是以实际执行轨迹为安全评估对象。当实际执行轨迹出现低净空、TTC降低或横向漂移增大的风险事件时，系统以当前真实执行位置作为新的起点重新调用上层航点决策网络，避免从理想路径位置或旧参考点重规划造成闭环不一致。

### 5.5 上层航点决策网络与下层执行器

上层航点决策网络用于根据当前融合状态输出局部航点或航点偏移量，该网络可以采用强化学习策略网络、模型预测控制策略、采样式规划策略或其组合。在一个优选实施例中，上层航点决策网络采用自适应软演员评论家策略，但本发明不依赖该具体算法。

下层执行器不直接改变上层策略输出的保护范围，而是将局部航点作为阶段性目标，根据无人机当前位置、速度、航向、风扰速度和目标航点进行若干步运动积分，得到实际执行轨迹片段。该实际执行轨迹片段用于后续风险事件检测和重规划判断。

### 5.6 伪代码实施例

输入：无人机状态x_t，目标g，障碍物集合O_t，风场w_t。初始化当前位置p_t，重规划次数n = 0。

1. 根据当前速度或航向计算航向单位向量h_t；

2. 将风场w_t投影为沿航向风分量和侧风分量；

3. 构建包含风扰风险状态的融合状态向量s_t；

4. 上层航点决策网络根据s_t输出局部航点q_t；

5. 下层执行器在风扰运动模型下向q_t执行若干步，得到实际执行轨迹片段τ_exec；

6. 根据τ_exec计算最小净空、TTC、横向漂移和可选组合风险评分；

7. 若满足风险事件且超过冷却间隔且未超过最大重规划次数，则以当前真实执行位置为新起点重新调用上层航点决策网络；

8. 重复执行，直至到达目标或满足终止条件。

### 5.7 完整实施例

在一个具体实施例中，无人机在低空动态障碍物环境中获得当前位置、速度、航向、目标位置、障碍物位置和风场向量。系统先根据航向单位向量将世界坐标风场投影为沿航向风和侧风分量，并对该分量归一化后与基础航点规划状态拼接，形成融合状态向量。上层航点决策网络根据融合状态向量输出下一局部航点。下层执行器以该局部航点为阶段性目标，在考虑风扰速度和执行步长的运动模型下积分得到实际执行轨迹片段。系统随后基于该实际执行轨迹片段计算最小净空、TTC和横向漂移。如果最小净空低于安全阈值、TTC低于时间阈值或横向漂移超过阈值，则触发事件调度，以无人机当前真实执行位置作为新的起点，以原任务目标作为终点，重新调用上层航点决策网络生成更新后的航点路径。

## 六、有益效果

与现有技术相比，本发明至少具有如下有益效果：

（1）将风场信息转换为与当前航迹耦合的风扰风险状态，使输入状态能够直接反映沿航向速度变化、侧向漂移强度和轨迹跟踪风险；

（2）将事件触发机制提升为风险驱动的高层策略调度机制，减少固定周期或高频调用造成的无效重规划；

（3）基于实际执行轨迹而非理想规划路径进行安全评估，能够发现和缓解规划安全与执行安全之间的失配；

（4）重规划以当前真实执行位置为新的起点，避免从旧参考路径或理想位置重规划导致的闭环不一致；

（5）不依赖特定强化学习算法，ASAC、SAC、PPO、TD3、DDPG、模型预测策略或采样式规划策略均可作为上层航点决策网络的具体实施例。
"""


EVIDENCE_MD = """# 实验证据整理

## 一、已有证据

当前已有 `results/patent_evidence/full_trials.csv`，共12800行试验数据。该数据基于多组低空动态障碍物场景、不同风速、不同风向、多个随机种子以及多种规划/重规划策略形成，用于说明本发明在风扰执行条件下的技术效果。

已有对照包括：`event_wind_blind`、`event_wind_aware`、`periodic_wind_blind_h5`、`periodic_wind_aware_h5`、`planner_only_wind_blind`、`flat_asac`、`rrtstar`、`astar_3d`等。

## 二、已有主要结论

（1）实施例结果表明，相比固定周期重规划方式，本发明能够减少无效上层策略调用，并在相同风扰执行条件下降低碰撞风险或提高任务完成率。

（2）实施例结果表明，在风扰环境下引入风扰风险状态和实际执行轨迹闭环评估，有助于缓解规划路径安全与执行轨迹安全之间的失配。

（3）实施例结果表明，风险驱动调度比固定周期调用更适合低空风扰闭环导航。

具体百分比和显著性结果宜放入实验附录，不直接写入摘要或独立权利要求。

当前Word初稿中的实验效果图均采用已有实验结果生成：图5展示风速增强下的成功率变化，图6展示事件触发与固定周期重规划的安全性和调用次数对比，图7展示TTC触发与多类基线的安全-调用预算折中，图8展示同一任务样本的真实执行轨迹和执行指标。

## 三、其他实施方式中可采用的验证方式

在其他实施方式中，可以通过不同风坐标表达、规划路径与实际执行轨迹对比、TTC触发与距离触发对比、固定周期重规划与事件触发重规划对比等方式验证本方法的技术效果。上述实验方式仅用于说明本发明的可选实施方式，不构成对保护范围的限制。
"""


TERMS_MD = """# 术语定义

| 术语 | 定义 |
|---|---|
| 低空风扰环境 | 无人机在近地、建筑物、山地或动态障碍物附近飞行时受到空间或时间变化风场影响的环境。 |
| 风扰风险状态 | 由风场信息与无人机当前航向、速度、目标方向或轨迹误差耦合得到的风险表达。 |
| 世界坐标风向量 | 以固定世界坐标系表示的风速分量，例如wx、wy、wz。 |
| 机体系风分量 | 按无人机当前航向或运动方向投影得到的沿航向风分量和侧风分量。 |
| 有效地速 | 无人机执行速度与风扰速度耦合后形成的地面运动速度或其沿目标方向的投影。 |
| 横向漂移估计量 | 根据侧风分量、预测时间窗口或实际执行轨迹偏差估计得到的横向偏移风险量。 |
| 组合风险评分 | 由净空风险、TTC风险、侧风风险、漂移风险等指标加权形成的可选触发评分。 |
| 规划路径 | 上层策略网络或规划器输出的局部航点序列、参考路径或样条曲线。 |
| 实际执行轨迹 | 考虑风扰、跟踪滞后、执行时间和动态障碍物运动后形成的真实轨迹序列，可来自仿真执行器或真实飞控反馈。 |
| 上层航点决策网络 | 输出局部航点或航点偏移的策略网络，可采用ASAC、SAC、PPO、TD3、DDPG、模型预测或采样式规划策略。 |
| 下层执行器 | 将航点决策转换为实际执行轨迹的运动学、动力学或飞控跟踪模块。 |
| 风险事件 | 净空不足、碰撞风险、TTC不足、横向漂移过大或障碍物相对运动风险。 |
| TTC | 到碰撞时间，或预测到达碰撞/安全边界的剩余时间。 |
| 以当前真实执行位置重规划 | 触发重规划时使用无人机当前实际执行位置作为新起点，而非使用理想规划路径上的位置。 |
"""


EVIDENCE_MAP_MD = """# 权利要求到证据映射

| 权利要求特征 | 证据模块 | 指标 | 图表 |
|---|---|---|---|
| 分层闭环导航方法流程 | 技术方案流程图 | 规划、执行、评估、重规划闭环 | 图1 |
| 系统模块结构 | 系统模块图 | 状态获取、风险状态、上层决策、执行、评估、调度 | 图2 |
| 风扰风险状态与当前航迹耦合 | 风状态构建图、wind-aware消融 | 成功率、碰撞率、横向漂移、TTC violation | 图3、图5 |
| 风险驱动高层策略调度 | event vs periodic实验 | replan count、replan rate、成功率、碰撞率 | 图4、图6 |
| 基于实际执行轨迹评估 | executed-path evaluator、保存轨迹文件 | executed clearance、collision、drift | 图8 |
| 以当前真实执行位置重规划 | 闭环重规划流程、轨迹对比 | path safety gap、重规划成功率 | 图4、图8 |
| TTC风险事件 | TTC补强实验 | TTC violation、trigger overhead、安全-调用预算 | 图7 |
| ASAC优选实施例 | 当前模型实施例 | 成功率、碰撞率 | `summary.csv`、训练日志 |
| periodic/always-replan基线 | 非权利要求实验对照 | SR与replan rate权衡 | `periodic_sweep.csv`、future always-replan表 |
"""


README_MD = f"""# HiWA_RL 中国发明专利材料包

本目录用于整理“{TITLE}”的中国发明专利初稿与补强实验材料。

## 文件说明

- `01_invention_disclosure.md`：中文说明书正文稿，包含技术领域、背景技术、发明内容、附图说明、具体实施方式和摘要。
- `02_claims_v0.md`：中文权利要求书草案，仅作为代理人整理正式权利要求时的参考材料，不并入新版说明书DOCX正文。
- `03_prior_art_analysis.md`：现有技术对比和区别特征。
- `04_experimental_evidence.md`：现有实验证据和可选验证方式。
- `05_examiner_argument.md`：审查意见预案。
- `06_term_definition.md`：术语定义。
- `07_claim_to_evidence_map.md`：给代理人使用的权利要求到证据映射。
- `07_claim_to_code_map_internal.md`：内部代码映射，不建议直接提交。
- `figures/`：专利技术方案图和实验效果图。
- `appendix/`：申请检查表、实验补强方案和法律节奏说明。

## 核心表达

本发明区别于普通事件触发分层无人机导航方法之处在于：将风场信息转换为与当前航迹耦合的风扰风险状态，并结合实际执行轨迹中的净空、到碰撞时间、横向漂移等风险事件选择性调度上层航点策略；触发重规划时，以当前真实执行位置作为新的起点更新航点路径，从而在低空风扰环境下实现规划、执行与安全评估一致的闭环导航。

## 生成的Word初稿

`一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统_专利初稿_说明书规范版.docx`

该DOCX为“仅说明书”版本，不包含权利要求书正文；权利要求草稿保留在 `02_claims_v0.md` 中供代理人参考。
"""


FIG_README_MD = """# 附图说明

本目录包含专利初稿使用的中文技术方案图和实验效果图。当前目标是给代理人展示技术方案、实施链路和证据链，不是CNIPA最终提交用黑白线描附图稿。

技术方案图：

- `fig1_method_flow_cn.png`：低空风扰闭环导航方法流程图。
- `fig2_system_modules_cn.png`：低空无人机闭环导航系统模块结构图。
- `fig3_wind_state_construction_cn.png`：风扰风险状态构建示意图。
- `fig4_risk_replan_flow_cn.png`：事件触发与当前真实位置重规划流程图。

实验效果图：

- `fig5_wind_speed_success_cn.png`：风扰强度变化下的任务成功率实验结果。
- `fig6_trigger_periodic_compare_cn.png`：事件触发重规划相对于固定周期重规划的成功率、碰撞率和上层调用次数对比。
- `fig7_ttc_trigger_evidence_cn.png`：TTC触发机制与固定周期、距离事件触发及传统基线的安全-调用预算对比。
- `fig8_executed_replan_effect_cn.png`：基于真实保存轨迹文件绘制的实际执行轨迹与闭环重规划效果图。

兼容文件：旧版文件名仍会保留对应副本，避免已有外部引用失效；正式DOCX采用图1至图8的新编号。
"""


PROTOCOL_MD = """# 实验补强方案

本文件记录可选验证方式，用于补强创造性论证，不构成独立权利要求的必要限定。

## 一、body-frame vs world-frame

目的：证明风场需要转换为与当前航迹耦合的风险状态，同时保留主权利要求的宽保护范围。

实验变体：

- `wind_frame=none`
- `wind_frame=world`
- `wind_frame=body`

实现入口：

- 训练body模型：`python train_planner_windaware.py --wind-frame body`
- 训练world模型：`python train_planner_windaware.py --wind-frame world`
- 评估：`python _wind_frame_ablation.py --frames none world body`

指标：成功率、碰撞率、横向漂移、最小净空、TTC violation、trigger count、replan rate。

## 二、planned vs executed

目的：证明规划路径安全与实际执行轨迹安全存在失配，并证明事件/TTC闭环重规划能够缓解失配。

需要展示：规划路径、无重规划执行轨迹、event/TTC重规划后的执行轨迹、风险区域和重规划点。

## 三、TTC trigger evidence

目的：证明TTC触发不是距离阈值的简单替换，也不是“重规划越多越好”。

对照：`planner_only`、`distance_event`、`event_ttc`、`periodic_h3/h5/h10/h20`、`always_replan`。

指标：成功率、碰撞率、TTC violation、replan count、replan rate、trigger overhead。
"""


# Final Chinese disclosure text used by Markdown/Pandoc generation. The older
# OOXML builder below is kept as a fallback reference, but main() no longer uses
# it for DOCX output because formulas must become Word equation objects.
CLAIMS_MD = f"""# 权利要求书

1. 一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法，其特征在于，包括如下步骤：
获取无人机当前状态、任务目标、障碍物状态和低空风场信息；
将所述低空风场信息转换为与无人机当前航向或当前运动方向相关的风扰风险状态；
将包含所述风扰风险状态的融合状态输入上层航点决策网络，由所述上层航点决策网络生成局部航点或航点偏移量；
由下层执行器根据所述局部航点或航点偏移量，在包含风扰影响的运动模型或飞控跟踪模型下形成实际执行轨迹片段；
基于所述实际执行轨迹片段判断净空、碰撞、到碰撞时间TTC、横向漂移或动态障碍物相对运动风险事件；
当满足所述风险事件时，选择性调用所述上层航点决策网络，并以无人机当前真实执行位置作为新的规划起点、以原任务目标作为终点生成更新后的航点路径。

2. 根据权利要求1所述的方法，其特征在于，所述风扰风险状态包括沿当前航向的风分量、侧风分量、相对风分量、有效地速、横向漂移估计量或组合风险评分中的至少一种。

3. 根据权利要求2所述的方法，其特征在于，所述沿当前航向的风分量和所述侧风分量由世界坐标系下的等效风扰速度向量相对于当前航向单位向量投影得到。

4. 根据权利要求3所述的方法，其特征在于，所述沿当前航向的风分量和所述侧风分量经归一化后拼接至基础航点规划状态向量中。

5. 根据权利要求1所述的方法，其特征在于，所述实际执行轨迹片段由仿真下层执行器积分得到，或者由真实无人机飞控系统、定位模块或状态估计模块反馈得到。

6. 根据权利要求1所述的方法，其特征在于，所述上层航点决策网络采用强化学习策略网络、模型预测控制策略、采样式规划策略或其组合；在一个实施例中，所述强化学习策略网络采用自适应软演员评论家策略ASAC。

7. 根据权利要求1所述的方法，其特征在于，所述风险事件包括最小净空低于阈值、到碰撞时间TTC低于阈值、横向漂移超过阈值、动态障碍物预测进入安全边界，或者上述指标形成的组合风险评分超过阈值。

8. 根据权利要求7所述的方法，其特征在于，所述到碰撞时间TTC基于无人机与动态障碍物的相对位置、相对速度和安全距离阈值计算。

9. 根据权利要求1所述的方法，其特征在于，所述事件触发重规划设置冷却间隔或最大重规划次数，以减少连续风险事件导致的重复上层策略调用。

10. 一种低空无人机闭环导航系统，其特征在于，包括状态获取模块、风扰风险状态构建模块、上层航点决策模块、下层执行模块、实际轨迹评估模块、事件触发调度模块和轨迹输出模块，各模块被配置为执行权利要求1至9任一项所述的方法。

11. 一种计算机可读存储介质，其上存储有程序，其特征在于，所述程序被处理器执行时实现权利要求1至9任一项所述的方法。
"""


DISCLOSURE_MD = r"""## 技术领域

本发明涉及低空无人机自主导航、路径规划、风扰环境下轨迹执行与安全评估技术领域，尤其是一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统。

## 背景技术

低空无人机在城市峡谷、山地边界层、建筑尾流以及动态障碍物共存环境中执行任务时，风扰会改变无人机有效地速，造成横向漂移，扩大航点跟踪误差，并使净空和到碰撞时间评估出现偏差。世界坐标系下的风向量本身难以直接表达当前航迹方向上的顺风、逆风和侧风风险。

现有基于路径规划或分层决策的无人机导航方法通常更关注规划模块输出的参考路径、样条曲线或理想航迹。该类方法即使在规划路径上满足净空约束，也可能在真实执行过程中因为风扰、跟踪滞后、执行延迟或动态障碍物相对运动而进入低净空区域或发生碰撞。

此外，固定周期重规划会带来大量无效上层策略调用、航点抖动和计算负担；持续高频重规划也不一定改善安全性，反而可能引入轨迹振荡。因此，需要一种能够把风扰风险状态、实际执行轨迹和事件触发调度结合起来的闭环导航方法。

## 发明内容

本发明克服了现有技术的不足，提出一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统，以解决低空风扰环境中世界坐标系风场信息与当前航迹安全风险不直接对应、规划路径安全与实际执行轨迹安全不一致、固定周期重规划调用冗余的问题。

为达到上述目的，本发明采用的技术方案为：一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法，包括以下步骤：

S1：获取无人机当前状态、任务目标、障碍物状态和低空风场信息；

S2：根据无人机当前航向或当前运动方向，将所述低空风场信息转换为与当前航迹耦合的风扰风险状态；

S3：将包含所述风扰风险状态的融合状态输入上层航点决策模块，由所述上层航点决策模块生成局部航点或航点偏移量；

S4：由下层执行模块根据所述局部航点或航点偏移量，在包含风扰影响的运动模型或飞控跟踪模型下形成实际执行轨迹片段；

S5：基于所述实际执行轨迹片段判断净空、碰撞、到碰撞时间、横向漂移或动态障碍物相对运动风险事件；

S6：当满足所述风险事件时，选择性调用所述上层航点决策模块，并以无人机当前真实执行位置作为新的规划起点、以原任务目标作为终点生成更新后的航点路径。

优选的，在步骤S2中，设无人机当前位置为 $p_t$，执行速度为 $\mathbf{v}_t$，当前航向或运动方向的单位向量为 $\mathbf{h}_t$，世界坐标系风场向量为 $\mathbf{w}_t$。其中，$\mathbf{w}_t$ 表示在世界坐标系下作用于无人机运动的等效风扰速度，其方向取为风扰对地运动贡献方向；在其他实施方式中，也可以根据风向定义对符号进行相反处理。当前航向单位向量 $\mathbf{h}_t$ 可以由无人机机头朝向、当前速度方向或当前位置指向目标航点的方向确定。当速度模长低于预设阈值时，可以采用上一时刻航向或目标方向作为 $\mathbf{h}_t$，以避免低速状态下方向归一化不稳定。

进一步优选的，将风场向量投影到当前航向相关坐标中，得到沿航向风分量：

$$
w_{\parallel,t} = \mathbf{w}_t^\top \mathbf{h}_t
$$

进一步得到与航向正交的侧向风向量：

$$
\mathbf{w}_{\perp,t} = \mathbf{w}_t - w_{\parallel,t}\mathbf{h}_t
$$

当仅用于风险强度评估时，侧风分量采用范数形式：

$$
w_{\mathrm{cross},t} = \left\|\mathbf{w}_{\perp,t}\right\|_2
$$

其中，$w_{\parallel,t}$ 表示沿当前航向的风分量，$\mathbf{w}_{\perp,t}$ 表示与航向正交的侧向风向量，$w_{\mathrm{cross},t}$ 表示侧风强度，$\left\|\cdot\right\|_2$ 表示二范数。当需要确定横向漂移方向时，可以基于当前航向的法向单位向量计算带符号侧风分量。

进一步优选的，有效地速可根据无人机执行速度与风扰速度合成得到：

$$
\mathbf{v}_{\mathrm{eff},t} = \mathbf{v}_t + \mathbf{w}_t
$$

横向漂移估计量可由侧风分量与预测时间窗口 $\Delta T$ 相乘得到：

$$
e_{\mathrm{cross},t} = w_{\mathrm{cross},t}\Delta T
$$

其中，$\mathbf{v}_{\mathrm{eff},t}$ 表示考虑风扰后的有效地速，$e_{\mathrm{cross},t}$ 表示预测时间窗口内的横向漂移估计量，$\Delta T$ 表示预测时间窗口长度。

进一步优选的，将沿航向风分量和侧风分量归一化后拼接至基础航点规划状态向量，形成融合状态输入：

$$
\mathbf{s}'_t = [\mathbf{s}_t,\ \hat{w}_{\parallel,t},\ \hat{w}_{\mathrm{cross},t}]
$$

其中，$\mathbf{s}_t$ 表示基础航点规划状态向量，$\mathbf{s}'_t$ 表示融合风扰风险状态后的状态向量，$\hat{w}_{\parallel,t}$ 和 $\hat{w}_{\mathrm{cross},t}$ 分别表示归一化后的沿航向风分量和侧风分量。基础状态向量维度、风扰风险状态维度以及拼接方式可以根据无人机型号、任务场景和障碍物表达方式进行调整。

进一步优选的，在步骤S5中，所述风险事件包括净空触发、到碰撞时间触发和横向漂移触发。当实际执行轨迹中任一点与障碍物边界之间的最小距离小于预设安全净空阈值 $d_{\mathrm{safe}}$ 时，触发重规划。

进一步优选的，到碰撞时间根据无人机与动态障碍物的相对位置向量、相对速度向量以及安全距离阈值计算。设动态障碍物位置为 $\mathbf{o}_t$，障碍物速度为 $\mathbf{v}_{o,t}$，无人机有效地速为 $\mathbf{v}_{\mathrm{eff},t}$，则相对位置和相对速度表示为：

$$
\mathbf{r}_t = \mathbf{o}_t - \mathbf{p}_t,\quad
\mathbf{u}_t = \mathbf{v}_{\mathrm{eff},t} - \mathbf{v}_{o,t}
$$

到碰撞时间由满足安全距离边界的正时间解确定：

$$
\mathrm{TTC}_t = \min \left\{ \tau>0 \mid \left\|\mathbf{r}_t - \mathbf{u}_t \tau\right\|_2 \le d_{\mathrm{safe}} \right\}
$$

其中，$\mathbf{r}_t$ 表示无人机指向动态障碍物的相对位置向量，$\mathbf{u}_t$ 表示相对接近速度向量，$\tau$ 表示预测时间，$d_{\mathrm{safe}}$ 表示安全距离阈值。当相对速度为零、相对速度方向远离障碍物，或者不存在进入安全距离边界的正时间解时，到碰撞时间可以设置为无穷大，或者判定为不触发到碰撞时间风险事件。

进一步优选的，当预测横向漂移量大于漂移阈值，或者实际执行轨迹相对于规划航迹的横向偏差超过阈值时，触发重规划。在另一实施方式中，可以将净空风险、到碰撞时间风险、侧风风险和横向漂移风险加权形成组合风险评分：

$$
R_t = \alpha_1 f_d(d_{\min,t}) + \alpha_2 f_{\mathrm{ttc}}(\mathrm{TTC}_t) + \alpha_3 f_w(w_{\mathrm{cross},t}) + \alpha_4 f_e(e_{\mathrm{cross},t})
$$

其中，$R_t$ 表示组合风险评分，$d_{\min,t}$ 表示实际执行轨迹片段中的最小净空，$\mathrm{TTC}_t$ 表示到碰撞时间，$f_d$、$f_{\mathrm{ttc}}$、$f_w$ 和 $f_e$ 分别表示净空、到碰撞时间、侧风和漂移的风险映射函数，$\alpha_1$ 至 $\alpha_4$ 表示权重。组合风险评分属于可选触发方式，不替代净空、到碰撞时间或横向漂移等基础触发规则。系统还可以设置冷却间隔或最大重规划次数，以抑制连续风险事件造成的重复调用。

本发明还提出一种低空无人机闭环导航系统，包括状态获取模块、风扰风险状态构建模块、上层航点决策模块、下层执行模块、实际轨迹评估模块、事件触发调度模块和轨迹输出模块。状态获取模块用于获取无人机当前位置、速度、航向、任务目标、障碍物状态和低空风场信息。风扰风险状态构建模块用于将低空风场信息转换为沿当前航向风分量、侧风分量、有效地速、横向漂移估计量或组合风险评分。上层航点决策模块用于根据当前融合状态输出局部航点或航点偏移量。下层执行模块用于将局部航点作为阶段性目标，并根据当前位置、速度、航向、风扰速度和目标航点进行若干步运动积分，得到实际执行轨迹片段。实际轨迹评估模块用于根据实际执行轨迹片段计算净空、碰撞、到碰撞时间、横向漂移和障碍物相对运动风险。事件触发调度模块用于在满足风险事件时选择性调用上层航点决策模块。轨迹输出模块用于输出无人机实际执行轨迹、更新后的航点路径和重规划状态。

与现有技术相比，本发明技术方案的有益效果体现在以下方面：

本发明将风场输入从普通环境变量转换为与当前航迹耦合的风扰风险状态，能够表征顺逆风、侧风、有效地速变化和横向漂移风险。

本发明以实际执行轨迹作为安全评估对象，能够发现和缓解规划路径安全与真实执行安全之间的失配。

本发明通过风险事件触发重规划，能够减少固定周期重规划造成的无效调用，并在风险接近时及时更新航点路径。

本发明在触发重规划时以当前真实执行位置作为新的起点，使规划、执行与安全评估保持闭环一致。

## 附图说明

图1为本发明实施例中低空风扰闭环导航方法流程图。

图2为本发明实施例中低空无人机闭环导航系统模块结构图。

图3为本发明实施例中风扰风险状态构建示意图。

图4为本发明实施例中事件触发与当前真实位置重规划流程图。

图5为本发明实施例中风扰强度变化下任务成功率实验结果图。

图6为本发明实施例中事件触发重规划相对于固定周期重规划的实验效果图。

图7为本发明实施例中到碰撞时间触发机制与固定周期、事件触发和传统方法实验对比图。

图8为本发明实施例中实际执行轨迹与闭环重规划效果图。

## 具体实施方式

下面将结合本发明实施例中的附图，对本发明实施例中的技术方案进行清楚、完整的描述，显然，所描述的实施例仅仅是本发明一部分实施例，而不是全部的实施例。基于本发明中的实施例，本领域普通技术人员在没有做出创造性劳动前提下所获得的所有其他实施例，均属于本发明保护的范围。

实施例：

如图1所示，本实施例的低空无人机闭环导航方法按照状态获取、风扰风险状态构建、上层航点决策、下层执行、实际轨迹评估和事件触发重规划的顺序形成闭环。

![图1 低空风扰闭环导航方法流程图](figures/fig1_method_flow_cn.png){width=6.3in}

本实施例中，无人机在低空动态障碍物环境中获得当前位置、速度、航向、目标位置、障碍物位置和风场向量。系统先根据航向单位向量将世界坐标风场投影为沿航向风和侧风分量，并对该分量归一化后与基础航点规划状态拼接，形成融合状态向量。上层航点决策模块根据融合状态向量输出下一局部航点。下层执行模块以该局部航点为阶段性目标，在考虑风扰速度和执行步长的运动模型下积分得到实际执行轨迹片段。系统随后基于该实际执行轨迹片段计算最小净空、到碰撞时间和横向漂移。如果最小净空低于安全阈值、到碰撞时间低于时间阈值或横向漂移超过阈值，则触发事件调度，以无人机当前真实执行位置作为新的起点，以原任务目标作为终点，重新调用上层航点决策模块生成更新后的航点路径。

如图2所示，本实施例的低空无人机闭环导航系统包括状态获取模块、风扰风险状态构建模块、上层航点决策模块、下层执行模块、实际轨迹评估模块、事件触发调度模块和轨迹输出模块。实际执行轨迹既可以由仿真下层执行模块在风扰模型下积分得到，也可以由真实无人机飞控系统、定位模块或状态估计模块反馈得到。

![图2 低空无人机闭环导航系统模块结构图](figures/fig2_system_modules_cn.png){width=6.3in}

如图3所示，风场信息先被转换为与当前航迹相关的风扰风险分量，再与基础航点规划状态融合。沿航向风分量用于表征顺风或逆风造成的有效地速变化，侧风分量用于表征横向漂移和航点跟踪误差风险。

![图3 风扰风险状态构建示意图](figures/fig3_wind_state_construction_cn.png){width=6.3in}

如图4所示，当实际执行轨迹满足净空、到碰撞时间、横向漂移或组合风险评分等风险事件时，系统以当前真实执行位置作为新的起点重新生成航点路径。规划路径是上层航点决策模块或路径规划模块生成的局部航点序列、参考路径或样条曲线；实际执行轨迹是下层执行模块在风扰运动模型、执行延迟、跟踪误差和动态障碍物相对运动影响下形成的真实轨迹片段。因此，本实施例不以规划路径上的最小距离作为唯一安全依据，而是以实际执行轨迹为安全评估对象。

![图4 事件触发与当前真实位置重规划流程图](figures/fig4_risk_replan_flow_cn.png){width=6.3in}

为评估本发明所提出方法的有效性，基于多组低空动态障碍物场景、不同风扰强度、不同风向、多个随机种子以及多种规划和重规划策略进行了对比验证。实施例结果表明，在相同风扰执行条件下，本发明能够减少无效上层策略调用，并改善任务完成率、碰撞率或安全裕度等指标。

![图5 风扰强度变化下任务成功率实验结果图](figures/fig5_wind_speed_success_cn.png){width=6.3in}

如图5所示，在低空动态障碍物场景中，随着风扰强度变化，不同方法的任务成功率出现差异。该结果用于说明风扰状态和实际执行轨迹评估对低空导航安全性的影响。

```{=openxml}
<w:p><w:r><w:br w:type="page"/></w:r></w:p>
```

![图6 事件触发重规划相对于固定周期重规划的实验效果图](figures/fig6_trigger_periodic_compare_cn.png){width=6.3in}

如图6所示，在相同风扰条件下，固定周期重规划会产生较多上层策略调用，而事件触发重规划仅在实际执行轨迹出现风险事件时调用上层航点决策模块。该结果表明，本发明能够在降低无效调用次数的同时，保持或改善任务完成率、碰撞率等安全指标。

```{=openxml}
<w:p><w:r><w:br w:type="page"/></w:r></w:p>
```

![图7 到碰撞时间触发机制与固定周期、事件触发和传统方法实验对比图](figures/fig7_ttc_trigger_evidence_cn.png){width=6.3in}

如图7所示，到碰撞时间触发、距离事件触发和固定周期重规划可以从安全结果、调用预算和安全与调用预算折中三个维度进行比较。该图用于说明本发明中的风险驱动高层策略调度机制，而不是单纯改变重规划周期。

```{=openxml}
<w:p><w:r><w:br w:type="page"/></w:r></w:p>
```

![图8 实际执行轨迹与闭环重规划效果图](figures/fig8_executed_replan_effect_cn.png){width=6.3in}

如图8所示，可以直接比较不同策略在同一任务样本中的实际执行轨迹、触发次数和最小净空。该图用于说明本发明关注的是实际执行轨迹上的安全闭环，而非仅对规划模块输出路径进行离线评价。

当然，对于本领域技术人员而言，本发明不限于上述示范性实施例的细节，而还包括在不背离本发明精神或基本特征的情况下，能够以其他具体形式实现的相同或类似结构。因此，上述实施例应理解为示范性的而非限制性的。

此外，应当理解，虽然本说明书按照实施方式加以描述，但并非每个实施方式仅包含一个独立技术方案，说明书的这种叙述方式仅仅是为清楚起见，本领域技术人员应当将说明书作为一个整体，各实施方式中的技术方案也可以经适当组合，形成本领域技术人员可以理解的其他实施方式。

本发明未详细描述的技术、结构和实现方式均可采用本领域公知技术。
"""


EVIDENCE_MD = """# 实验证据整理

## 一、现有实验数据

现有试验数据覆盖多组低空动态障碍物场景、不同风速、不同风向、多个随机种子以及多种规划和重规划策略。相关对照包括风扰感知事件触发方式、非风扰感知方式、固定周期重规划方式、仅初始规划方式以及传统路径规划方式等。

实施例结果表明，在相同风扰执行条件下，本发明能够减少无效上层策略调用，并改善任务完成率、碰撞率或安全裕度等指标。

## 二、实验效果图

图5展示风扰强度变化下的任务成功率变化，图6展示事件触发与固定周期重规划的安全性和调用次数对比，图7展示到碰撞时间触发与多类对照方式的安全和调用预算折中，图8展示同一任务样本的真实执行轨迹和执行指标。

## 三、其他实施方式中可采用的验证方式

在其他实施方式中，可以通过不同风坐标表达、规划路径与实际执行轨迹对比、TTC触发与距离触发对比、固定周期重规划与事件触发重规划对比等方式验证本方法的技术效果。上述实验方式仅用于说明本发明的可选实施方式，不构成对保护范围的限制。
"""


TERMS_MD = """# 术语定义

| 术语 | 定义 |
| --- | --- |
| 风扰风险状态 | 将低空风场信息转换为与当前航向、有效地速、侧向漂移和安全裕度相关的状态表达。 |
| 沿航向风分量 | 风扰速度在当前航向或运动方向上的投影，用于表征顺风或逆风影响。 |
| 侧风分量 | 风扰速度相对于当前航向的正交分量，可采用范数形式表征风险强度，也可采用带符号形式表征漂移方向。 |
| 有效地速 | 执行速度与等效风扰速度合成后的地面运动速度，或其沿目标方向的投影。 |
| 横向漂移估计量 | 基于侧风强度和预测窗口估计的横向偏移，也可以来自实际执行轨迹相对规划路径的横向偏差。 |
| 组合风险评分 | 由净空风险、到碰撞时间TTC风险、侧风风险、漂移风险等指标加权形成的可选触发评分。 |
| 规划路径 | 上层航点决策网络或规划器生成的航点序列、参考路径或样条曲线。 |
| 实际执行轨迹 | 下层执行器积分或真实飞控、定位、状态估计反馈形成的真实轨迹片段。 |
| 事件触发重规划 | 当实际执行轨迹满足风险事件时选择性调用上层航点决策网络的调度机制。 |
| 到碰撞时间TTC | 预测到达碰撞边界或安全距离边界的剩余时间。 |
"""


def _page_break():
    return """```{=openxml}
<w:p><w:r><w:br w:type="page"/></w:r></w:p>
```"""


def _fig(path, caption, width="6.3in"):
    return f"![{caption}](figures/{path}){{width={width}}}"


def _pandoc_executable():
    pandoc = shutil.which("pandoc")
    if pandoc is not None:
        return pandoc
    try:
        import pypandoc
    except ImportError:
        return None
    try:
        return pypandoc.get_pandoc_path()
    except OSError:
        return None


def build_patent_markdown():
    md = [
        "# 说明书",
        TITLE,
        DISCLOSURE_MD,
        _page_break(),
        "# 摘要",
        "本发明公开了一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统。该方法获取无人机状态、任务目标、低空环境约束、障碍物状态和风场信息，将风场信息转换为与当前航迹耦合的风扰风险状态，并输入上层航点决策网络生成局部航点；下层执行器在风扰运动模型下形成实际执行轨迹；系统基于实际执行轨迹中的净空、碰撞、到碰撞时间TTC、横向漂移或障碍物相对运动判断风险事件。当风险事件满足时，选择性调用上层航点决策网络，并以无人机当前真实执行位置作为新的起点、以原任务目标作为终点生成更新后的航点路径。该方法能够降低固定周期重规划造成的无效调用，缓解规划路径与实际执行轨迹之间的安全性失配，提高低空风扰环境下无人机导航的闭环一致性和安全性。",
    ]
    text = "\n\n".join(part.strip() for part in md if part is not None and part != "")
    OUT_MD.write_text(text + "\n", encoding="utf-8")
    return OUT_MD


def build_docx_with_pandoc(md_path=OUT_MD, docx_path=OUT_DOCX):
    pandoc = _pandoc_executable()
    if pandoc is None:
        raise RuntimeError(
            f"Pandoc is not installed. Markdown has been generated at {md_path}; "
            "install Pandoc or pypandoc_binary and run the conversion to create "
            "Word equation objects."
        )
    tmp = docx_path.with_suffix(".pandoc.tmp.docx")
    cmd = [
        pandoc,
        md_path.name,
        "-f", "markdown+tex_math_dollars+raw_attribute+link_attributes",
        "-t", "docx",
        "-o", str(tmp),
    ]
    if REFERENCE_DOCX.exists():
        cmd.extend(["--reference-doc", str(REFERENCE_DOCX)])
    subprocess.run(cmd, cwd=str(ROOT), check=True)
    normalized = docx_path.with_suffix(".pandoc.normalized.docx")
    with ZipFile(tmp, "r") as zin, ZipFile(normalized, "w", ZIP_DEFLATED) as zout:
        seen = set()
        for item in zin.infolist():
            if item.filename.endswith("/") or item.filename in seen:
                continue
            seen.add(item.filename)
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                text = data.decode("utf-8")
                text = text.replace(
                    '<Override PartName="/word/media/" '
                    'ContentType="application/octet-stream" />',
                    ''
                )
                data = text.encode("utf-8")
            zout.writestr(item, data)
    tmp.unlink()
    tmp = normalized
    try:
        if docx_path.exists():
            docx_path.unlink()
        tmp.rename(docx_path)
        return docx_path
    except PermissionError:
        fallback = docx_path.with_name(docx_path.stem + "_pandoc.docx")
        if fallback.exists():
            fallback.unlink()
        tmp.rename(fallback)
        return fallback


def write_markdown_files():
    files = {
        "README.md": README_MD,
        "01_invention_disclosure.md": DISCLOSURE_MD,
        "02_claims_v0.md": CLAIMS_MD,
        "03_prior_art_analysis.md": PRIOR_ART_MD,
        "04_experimental_evidence.md": EVIDENCE_MD,
        "05_examiner_argument.md": EXAMINER_MD,
        "06_term_definition.md": TERMS_MD,
        "07_claim_to_evidence_map.md": EVIDENCE_MAP_MD,
        "07_claim_to_code_map_internal.md": CODE_MAP_MD,
        "figures/README.md": FIG_README_MD,
        "appendix/filing_checklist.md": CHECKLIST_MD,
        "appendix/experiment_enhancement_protocol.md": PROTOCOL_MD,
        "appendix/legal_reference_notes.md": LEGAL_MD,
    }
    APPENDIX_DIR.mkdir(exist_ok=True)
    FIG_DIR.mkdir(exist_ok=True)
    for rel, content in files.items():
        (ROOT / rel).write_text(content.strip() + "\n", encoding="utf-8")


DOC_PARAS = [
    ("title", TITLE),
    ("subtitle", "中国发明专利初稿（技术交底稿）"),
    ("normal", "申请人：待填写"),
    ("normal", "发明人：待填写"),
    ("normal", "说明：本稿用于组内与代理人沟通，正式提交前应由专利代理人进行法律文本校核。"),
    ("pagebreak", ""),
    ("h1", "权利要求书"),
]


def _add_doc_claims():
    for line in CLAIMS_MD.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith("## "):
            DOC_PARAS.append(("h2", line[3:].strip()))
        else:
            DOC_PARAS.append(("normal", line.strip()))


def _add_doc_description():
    DOC_PARAS.extend([
        ("pagebreak", ""),
        ("h1", "说明书"),
        ("h2", "一、技术领域"),
        ("normal", "本发明涉及低空无人机自主导航、强化学习路径规划、风扰环境下的轨迹执行与安全评估技术领域，尤其涉及一种将低空风场转换为与当前航迹耦合的风扰风险状态，并基于实际执行轨迹触发上层航点策略重规划的闭环导航方法及系统。"),
        ("h2", "二、背景技术"),
        ("normal", "低空无人机在城市峡谷、山地边界层、建筑尾流和动态障碍物共存的环境中执行任务时，风扰会改变有效地速、造成横向漂移、扩大航点跟踪误差，并使到碰撞时间和净空评估出现偏差。"),
        ("normal", "现有基于强化学习或分层规划的无人机导航方法通常更关注规划器输出的参考路径、样条曲线或理想航迹。该类方法即使在规划路径上满足净空约束，也可能在真实执行过程中因为风扰、跟踪滞后、执行延迟或动态障碍物相对运动而进入低净空区域或发生碰撞。"),
        ("normal", "此外，固定周期调用上层策略会带来大量无效重规划、航点抖动和计算负担；每一步调用上层策略也不一定改善安全性，反而可能引入轨迹振荡。因此，需要一种风险驱动的高层策略调度机制。"),
        ("h2", "三、发明内容"),
        ("normal", "本发明的目的在于提供一种低空风扰环境下的分层闭环导航方法及系统，以解决世界坐标风向量与当前航迹风险不耦合、固定周期重规划调用无效以及规划路径安全与实际执行轨迹安全失配的问题。"),
        ("normal", "为实现上述目的，本发明将风场信息转换为与无人机当前航向或运动方向相关的风扰风险状态，由上层航点决策网络生成局部航点；下层执行器在风扰运动模型下形成实际执行轨迹；系统基于实际执行轨迹中的净空、碰撞、TTC、横向漂移和动态障碍物相对运动判断风险事件；当风险事件满足时，以当前真实执行位置作为新的起点、以原任务目标作为终点重新生成航点路径。"),
        ("normal", "首次申请说明书中覆盖的实施变体包括：不同风场坐标表达、不同事件触发条件、不同执行器积分模型和不同实际执行轨迹安全指标。后续实验用于筛选优选实施例和增强创造性论证。"),
        ("h2", "四、有益效果"),
        ("normal", "（1）本发明使风场输入从普通环境变量转化为与当前航迹耦合的风险状态，能够表征沿航向速度变化、侧向漂移和跟踪误差风险。"),
        ("normal", "（2）本发明将事件触发机制作为高层航点策略的风险驱动调度机制，减少固定周期或高频调用造成的无效重规划。"),
        ("normal", "（3）本发明基于实际执行轨迹进行安全评估，能够发现和缓解规划路径与真实执行轨迹之间的安全性失配。"),
        ("normal", "（4）本发明重规划时以当前真实执行位置作为新的起点，使规划、执行与安全评估保持闭环一致。"),
        ("h2", "五、附图说明"),
        ("normal", "图1为风扰强度变化下的任务成功率实验结果图。"),
        ("normal", "图2为事件触发重规划相对于固定周期重规划的实验效果图。"),
        ("normal", "图3为TTC触发机制与固定周期、事件触发和传统基线的实验对比图。"),
        ("normal", "图4为实际执行轨迹与闭环重规划效果图。"),
        ("h2", "六、具体实施方式"),
        ("normal", "本实施例中，系统以无人机状态、任务目标、障碍物状态和低空风场信息作为输入，先构建与当前航迹耦合的风扰风险状态，再由上层航点策略生成局部waypoint，由下层executor在风扰运动模型下生成实际执行轨迹，最后由trigger基于实际执行轨迹中的风险事件选择性调度上层策略。"),
        ("normal", "S1、获取无人机当前状态、目标状态、低空地形、静态障碍物、动态障碍物、禁飞区以及低空风场信息。"),
        ("normal", "S2、根据无人机当前航向或当前运动方向，将风场信息转换为风扰风险状态。该状态可以包括世界坐标风向量、沿航向风分量、侧风分量、相对风、有效地速、横向漂移估计量或组合风险评分。"),
        ("normal", "S3、将所述风扰风险状态输入上层航点决策网络，生成局部航点或航点偏移量。上层航点决策网络可以采用ASAC、SAC、PPO、TD3、DDPG或模型预测策略。"),
        ("normal", "S4、下层执行器按照风扰运动模型执行局部航点，得到实际执行轨迹。风扰运动模型可以采用离散积分、连续运动学、动力学或飞控跟踪模型。"),
        ("normal", "S5、基于实际执行轨迹计算最小净空、碰撞状态、到碰撞时间、横向漂移以及动态障碍物相对运动风险。"),
        ("normal", "S6、当满足风险事件时，系统选择性调用上层航点决策网络，并以当前真实执行位置作为新起点、以原任务目标作为终点生成更新航点路径。"),
        ("normal", "S7、重复执行上述过程，直至无人机到达目标、触发终止条件或输出最终实际执行轨迹。"),
        ("h2", "七、实验效果"),
        ("normal", "现有证据包包含12800行试验数据，覆盖S3/S4低空动态障碍物场景、不同风速、不同风向、多个随机种子和多种规划/重规划策略。已有结果表明，相比固定周期重规划方式，本方法能够减少无效上层策略调用，并在相同风扰执行条件下降低碰撞风险或提高任务完成率。"),
        ("image", str(FIG_DIR / "fig1_system_architecture_cn.png")),
        ("caption", "图1 风扰强度变化下的任务成功率实验结果"),
        ("normal", "如图1所示，在S3和S4动态障碍物场景中，随着风速增强，各对照方法的任务成功率出现差异。该实验用于说明风扰条件下仅比较静态规划路径并不能充分反映真实执行安全性，需要结合实际执行轨迹和风险事件进行闭环评估。"),
        ("image", str(FIG_DIR / "fig2_method_flow_cn.png")),
        ("caption", "图2 事件触发重规划相对于固定周期重规划的实验效果"),
        ("normal", "如图2所示，在强侧风条件下，固定周期重规划会产生大量上层策略调用；事件触发方式根据风险事件选择性调用上层策略，能够降低无效调用，并同步比较成功率与碰撞率。"),
        ("pagebreak", ""),
        ("image", str(FIG_DIR / "fig3_wind_risk_state_cn.png")),
        ("caption", "图3 TTC触发机制与固定周期及传统基线的实验对比"),
        ("normal", "如图3所示，TTC触发、距离事件触发和固定周期重规划可以从安全结果、调用预算和安全性-调用预算折中三个维度比较。该图用于支撑本发明中的风险驱动高层策略调度机制，而不是单纯改变重规划周期。"),
        ("pagebreak", ""),
        ("image", str(FIG_DIR / "fig4_executed_replan_loop_cn.png")),
        ("caption", "图4 实际执行轨迹与闭环重规划效果图"),
        ("normal", "如图4所示，基于保存的实验轨迹文件可以直接比较不同策略在同一任务样本中的实际执行轨迹、触发次数和最小净空。该图用于说明本发明关注的是executed trajectory上的安全闭环，而非仅对planner输出路径进行离线评价。"),
        ("normal", "在其他实施方式中，还可以通过none/world/body风坐标消融、planned path与executed trajectory安全失配对比、TTC触发与distance、periodic、always-replan、planner-only基线对比等方式验证本方法的技术效果。上述实验方式仅用于说明本发明的可选实施方式，不用于限制独立权利要求保护范围。"),
        ("pagebreak", ""),
        ("h1", "摘要"),
        ("normal", "本发明公开了一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统。该方法获取无人机状态、任务目标、低空环境约束、障碍物状态和风场信息，将风场信息转换为与当前航迹耦合的风扰风险状态，并输入上层航点决策网络生成局部航点；下层执行器在风扰运动模型下形成实际执行轨迹；系统基于实际执行轨迹中的净空、碰撞、到碰撞时间、横向漂移或障碍物相对运动判断风险事件；当风险事件满足时，选择性调用上层航点决策网络，并以无人机当前真实执行位置作为新的起点、以原任务目标作为终点生成更新后的航点路径。该方法能够降低固定周期重规划造成的无效调用，缓解规划路径与实际执行轨迹之间的安全性失配，提高低空风扰环境下无人机导航的闭环一致性和安全性。"),
    ])


def _add_doc_description():
    DOC_PARAS.extend([
        ("pagebreak", ""),
        ("h1", "说明书"),
        ("h2", "一、技术领域"),
        ("normal", "本发明涉及低空无人机自主导航、强化学习路径规划、风扰环境下的轨迹执行与安全评估技术领域，尤其涉及一种将低空风场转换为与当前航迹耦合的风扰风险状态，并基于实际执行轨迹触发上层航点策略重规划的闭环导航方法及系统。"),
        ("h2", "二、背景技术"),
        ("normal", "低空无人机在城市峡谷、山地边界层、建筑尾流和动态障碍物共存的环境中执行任务时，风扰会改变有效地速、造成横向漂移、扩大航点跟踪误差，并使到碰撞时间和净空评估出现偏差。世界坐标风向量本身难以直接表达当前航迹方向上的顺风、逆风和侧风风险。"),
        ("normal", "现有基于强化学习或分层规划的无人机导航方法通常更关注规划器输出的参考路径、样条曲线或理想航迹。该类方法即使在规划路径上满足净空约束，也可能在真实执行过程中因为风扰、跟踪滞后、执行延迟或动态障碍物相对运动而进入低净空区域或发生碰撞。"),
        ("normal", "此外，固定周期调用上层策略会带来大量无效重规划、航点抖动和计算负担；每一步调用上层策略也不一定改善安全性，反而可能引入轨迹振荡。因此，需要一种风险驱动的高层策略调度机制。"),
        ("h2", "三、发明内容"),
        ("normal", "本发明的目的在于提供一种低空风扰环境下的分层闭环导航方法及系统，以解决世界坐标风向量与当前航迹风险不耦合、固定周期重规划调用无效以及规划路径安全与实际执行轨迹安全失配的问题。"),
        ("normal", "为实现上述目的，本发明将风场信息转换为与无人机当前航向或运动方向相关的风扰风险状态，由上层航点决策网络生成局部航点；下层执行器在风扰运动模型下形成实际执行轨迹；系统基于实际执行轨迹中的净空、碰撞、TTC、横向漂移和动态障碍物相对运动判断风险事件；当风险事件满足时，以当前真实执行位置作为新的起点、以原任务目标作为终点重新生成航点路径。"),
        ("normal", "现有问题与本发明对应解决方式如下：世界坐标风向量与当前航迹风险不直接对应时，构建沿航向风、侧风、有效地速和横向漂移估计量；规划路径安全不等于实际执行安全时，基于下层执行器或飞控反馈形成的实际执行轨迹进行安全评估；固定周期重规划调用频繁且可能无效时，采用风险事件触发机制选择性调用上层航点决策网络；重规划起点与真实位置不一致时，以当前真实执行位置作为新的起点重新生成航点路径。"),
        ("h2", "四、有益效果"),
        ("normal", "（1）本发明使风场输入从普通环境变量转化为与当前航迹耦合的风险状态，能够表征沿航向速度变化、侧向漂移和跟踪误差风险。"),
        ("normal", "（2）本发明将事件触发机制作为高层航点策略的风险驱动调度机制，减少固定周期或高频调用造成的无效重规划。"),
        ("normal", "（3）本发明基于实际执行轨迹进行安全评估，能够发现和缓解规划路径与真实执行轨迹之间的安全性失配。"),
        ("normal", "（4）本发明重规划时以当前真实执行位置作为新的起点，使规划、执行与安全评估保持闭环一致。"),
        ("h2", "五、附图说明"),
        ("normal", "图1为低空风扰闭环导航方法流程图。"),
        ("normal", "图2为低空无人机闭环导航系统模块结构图。"),
        ("normal", "图3为风扰风险状态构建示意图。"),
        ("normal", "图4为事件触发与当前真实位置重规划流程图。"),
        ("normal", "图5为风扰强度变化下的任务成功率实验结果图。"),
        ("normal", "图6为事件触发重规划相对于固定周期重规划的实验效果图。"),
        ("normal", "图7为TTC触发机制与固定周期、事件触发和传统基线的实验对比图。"),
        ("normal", "图8为实际执行轨迹与闭环重规划效果图。"),
        ("h2", "六、具体实施方式"),
        ("normal", "如图1所示，本实施例的闭环方法包括：状态获取、风场信息转换、风扰风险状态构建、上层航点决策、下层风扰执行、实际执行轨迹生成、风险事件检测、是否触发重规划、以当前真实位置作为新起点更新航点路径。"),
        ("image", str(FIG_DIR / "fig1_method_flow_cn.png")),
        ("caption", "图1 低空风扰闭环导航方法流程图"),
        ("normal", "如图2所示，本系统包括状态获取模块、风扰风险状态构建模块、上层航点决策模块、下层执行模块、实际轨迹评估模块、事件触发调度模块和轨迹输出模块。实际执行轨迹既可以由仿真executor在风扰模型下积分得到，也可以由真实无人机飞控系统、定位模块或状态估计模块反馈得到。"),
        ("image", str(FIG_DIR / "fig2_system_modules_cn.png")),
        ("caption", "图2 低空无人机闭环导航系统模块结构图"),
        ("normal", "在风扰风险状态构建过程中，设无人机当前位置为p_t，执行速度为v_t，当前航向或运动方向的单位向量为h_t，世界坐标系风场向量为w_t。可将w_t投影到当前航向相关坐标中，得到沿航向风分量w_parallel = w_t · h_t；侧风分量可表示为w_cross = ||w_t - w_parallel h_t||。沿航向风分量用于表征顺风或逆风造成的有效地速变化，侧风分量用于表征横向漂移和航点跟踪误差风险。"),
        ("normal", "有效地速可根据无人机执行速度与风扰速度合成得到，例如v_eff = v_t + w_t，或者根据无人机相对于目标航向的速度投影得到。横向漂移估计量可由侧风分量与预测时间窗口ΔT相乘得到，例如e_cross = w_cross · ΔT，也可以由实际执行轨迹相对于规划路径的横向偏差统计得到。"),
        ("image", str(FIG_DIR / "fig3_wind_state_construction_cn.png")),
        ("caption", "图3 风扰风险状态构建示意图"),
        ("normal", "在一个优选实施例中，基础航点规划状态向量为37维，将沿航向风分量和侧风分量归一化后拼接至基础状态向量，形成39维状态输入。该维度仅为优选实施例，基础状态向量维度、风扰风险状态维度以及拼接方式可以根据无人机型号、任务场景和障碍物表达方式进行调整。"),
        ("normal", "基础触发规则包括净空触发、TTC触发和横向漂移触发。当实际执行轨迹中任一点与障碍物边界之间的最小距离小于预设安全净空阈值d_safe时，触发重规划；当无人机与动态障碍物的相对速度方向指向障碍物，且预测到达安全距离边界的时间小于预设阈值τ_safe时，判定满足TTC风险事件；当预测横向漂移量大于漂移阈值，或者实际执行轨迹相对于规划航迹的横向偏差超过阈值时，触发重规划。"),
        ("normal", "在一个可选实施例中，可以将净空风险、TTC风险、侧风风险和横向漂移风险加权形成组合风险评分R，并在组合风险评分超过阈值时触发重规划。系统还可以设置冷却间隔或最大重规划次数，以抑制连续风险事件造成的重复调用。组合风险评分、阈值自适应和冷却间隔属于可选增强机制，不替代净空、TTC或横向漂移等基础触发规则。"),
        ("image", str(FIG_DIR / "fig4_risk_replan_flow_cn.png")),
        ("caption", "图4 事件触发与当前真实位置重规划流程图"),
        ("normal", "规划路径是上层航点决策网络或规划器生成的局部航点序列、参考路径或样条曲线；实际执行轨迹是下层执行器在风扰运动模型、执行延迟、跟踪误差和动态障碍物相对运动影响下形成的真实轨迹片段。因此，本发明不以规划路径上的最小距离作为唯一安全依据，而是以实际执行轨迹为安全评估对象。"),
        ("normal", "上层航点决策网络用于根据当前融合状态输出局部航点或航点偏移量，该网络可以采用强化学习策略网络、模型预测控制策略、采样式规划策略或其组合。在一个优选实施例中，上层航点决策网络采用自适应软演员评论家策略，但本发明不依赖该具体算法。下层执行器将局部航点作为阶段性目标，根据当前位置、速度、航向、风扰速度和目标航点进行若干步运动积分，得到实际执行轨迹片段。"),
        ("normal", "伪代码实施例为：1、根据当前速度或航向计算航向单位向量h_t；2、将风场w_t投影为沿航向风分量和侧风分量；3、构建包含风扰风险状态的融合状态向量s_t；4、上层航点决策网络根据s_t输出局部航点q_t；5、下层执行器在风扰运动模型下向q_t执行若干步，得到实际执行轨迹片段τ_exec；6、根据τ_exec计算最小净空、TTC、横向漂移和可选组合风险评分；7、若满足风险事件且超过冷却间隔且未超过最大重规划次数，则以当前真实执行位置为新起点重新调用上层航点决策网络；8、重复执行，直至到达目标或满足终止条件。"),
        ("h2", "七、实验效果"),
        ("normal", "在实施例验证中，基于多组低空动态障碍物场景、不同风速、不同风向、多个随机种子以及多种重规划策略形成12800行试验数据。实施例结果表明，在相同风扰执行条件下，本发明能够减少无效上层策略调用，并改善任务完成率、碰撞率或安全裕度等指标。"),
        ("image", str(FIG_DIR / "fig5_wind_speed_success_cn.png")),
        ("caption", "图5 风扰强度变化下的任务成功率实验结果"),
        ("normal", "如图5所示，在低空动态障碍物场景中，随着风速增强，各对照方法的任务成功率出现差异。该实验用于说明风扰条件下仅比较静态规划路径并不能充分反映真实执行安全性，需要结合实际执行轨迹和风险事件进行闭环评估。"),
        ("image", str(FIG_DIR / "fig6_trigger_periodic_compare_cn.png")),
        ("caption", "图6 事件触发重规划相对于固定周期重规划的实验效果"),
        ("image", str(FIG_DIR / "fig7_ttc_trigger_evidence_cn.png")),
        ("caption", "图7 TTC触发机制与固定周期及传统基线的实验对比"),
        ("normal", "如图7所示，TTC触发、距离事件触发和固定周期重规划可以从安全结果、调用预算和安全性-调用预算折中三个维度比较。该图用于支撑本发明中的风险驱动高层策略调度机制，而不是单纯改变重规划周期。"),
        ("image", str(FIG_DIR / "fig8_executed_replan_effect_cn.png")),
        ("caption", "图8 实际执行轨迹与闭环重规划效果图"),
        ("normal", "如图8所示，基于保存的实验轨迹文件可以直接比较不同策略在同一任务样本中的实际执行轨迹、触发次数和最小净空。该图用于说明本发明关注的是executed trajectory上的安全闭环，而非仅对planner输出路径进行离线评价。"),
        ("normal", "在其他实施方式中，还可以通过不同风坐标表达、规划路径与实际执行轨迹对比、TTC触发与距离触发对比、固定周期重规划与事件触发重规划对比等方式验证本方法的技术效果。上述实验方式仅用于说明本发明的可选实施方式，不构成对保护范围的限制。"),
        ("pagebreak", ""),
        ("h1", "摘要"),
        ("normal", "本发明公开了一种基于风扰风险状态与事件触发重规划的低空无人机闭环导航方法及系统。该方法获取无人机状态、任务目标、低空环境约束、障碍物状态和风场信息，将风场信息转换为与当前航迹耦合的风扰风险状态，并输入上层航点决策网络生成局部航点；下层执行器在风扰运动模型下形成实际执行轨迹，所述实际执行轨迹可由仿真执行器或真实飞控反馈获得；系统基于实际执行轨迹中的净空、碰撞、到碰撞时间、横向漂移或障碍物相对运动判断风险事件；当风险事件满足时，选择性调用上层航点决策网络，并以无人机当前真实执行位置作为新的起点、以原任务目标作为终点生成更新后的航点路径。该方法能够降低固定周期重规划造成的无效调用，缓解规划路径与实际执行轨迹之间的安全性失配，提高低空风扰环境下无人机导航的闭环一致性和安全性。"),
    ])


def _p(text="", style="normal"):
    if style == "pagebreak":
        return '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
    jc = "center" if style in ("title", "subtitle", "h1", "caption") else "left"
    size = {"title": 32, "subtitle": 24, "h1": 28, "h2": 24,
            "caption": 19}.get(style, 21)
    bold = style in ("title", "h1", "h2")
    spacing_before = {"title": 300, "h1": 260, "h2": 180,
                      "caption": 20}.get(style, 60)
    spacing_after = {"title": 220, "subtitle": 200, "h1": 160, "h2": 100,
                     "caption": 140}.get(style, 70)
    indent = "" if style in ("title", "subtitle", "h1", "h2") else ' w:firstLineChars="200"'
    bold_xml = "<w:b/>" if bold else ""
    escaped = html.escape(text)
    return (
        f'<w:p><w:pPr><w:jc w:val="{jc}"/><w:spacing w:before="{spacing_before}" '
        f'w:after="{spacing_after}" w:line="360" w:lineRule="auto"/>'
        f'<w:ind{indent}/></w:pPr>'
        f'<w:r><w:rPr>{bold_xml}<w:rFonts w:ascii="SimSun" w:eastAsia="SimSun" '
        f'w:hAnsi="SimSun"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr>'
        f'<w:t xml:space="preserve">{escaped}</w:t></w:r></w:p>'
    )


def _image_paragraph(rid, image_path, docpr_id):
    from PIL import Image

    img = Image.open(image_path)
    w_px, h_px = img.size
    width_in = 6.15
    height_in = width_in * h_px / max(w_px, 1)
    max_height_in = 7.05
    if height_in > max_height_in:
        height_in = max_height_in
        width_in = height_in * w_px / max(h_px, 1)
    cx = int(width_in * 914400)
    cy = int(height_in * 914400)
    name = html.escape(Path(image_path).name)
    return f'''
<w:p>
  <w:pPr><w:jc w:val="center"/><w:spacing w:before="80" w:after="160"/></w:pPr>
  <w:r>
    <w:drawing>
      <wp:inline distT="0" distB="0" distL="0" distR="0">
        <wp:extent cx="{cx}" cy="{cy}"/>
        <wp:effectExtent l="0" t="0" r="0" b="0"/>
        <wp:docPr id="{docpr_id}" name="{name}"/>
        <wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>
        <a:graphic>
          <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
            <pic:pic>
              <pic:nvPicPr>
                <pic:cNvPr id="{docpr_id}" name="{name}"/>
                <pic:cNvPicPr/>
              </pic:nvPicPr>
              <pic:blipFill>
                <a:blip r:embed="{rid}"/>
                <a:stretch><a:fillRect/></a:stretch>
              </pic:blipFill>
              <pic:spPr>
                <a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
              </pic:spPr>
            </pic:pic>
          </a:graphicData>
        </a:graphic>
      </wp:inline>
    </w:drawing>
  </w:r>
</w:p>'''


def _document_xml():
    _add_doc_claims()
    _add_doc_description()
    body = []
    rels = []
    image_idx = 1
    for style, text in DOC_PARAS:
        if style == "image":
            rid = f"rIdImage{image_idx}"
            body.append(_image_paragraph(rid, text, image_idx))
            rels.append((rid, Path(text)))
            image_idx += 1
        else:
            body.append(_p(text, style))
    sect = (
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
        'w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
        '</w:sectPr>'
    )
    xml = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:wpc="http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas"
 xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
 xmlns:o="urn:schemas-microsoft-com:office:office"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
 xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"
 xmlns:v="urn:schemas-microsoft-com:vml"
 xmlns:wp14="http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing"
 xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
 xmlns:w10="urn:schemas-microsoft-com:office:word"
 xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
 xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"
 xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
 xmlns:wpi="http://schemas.microsoft.com/office/word/2010/wordprocessingInk"
 xmlns:wne="http://schemas.microsoft.com/office/word/2006/wordml"
 xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"
 mc:Ignorable="w14 wp14"><w:body>{''.join(body)}{sect}</w:body></w:document>'''
    return xml, rels


def _rels_xml(image_rels):
    rel_items = [
        f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/{path.name}"/>'
        for rid, path in image_rels
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + ''.join(rel_items) +
        '</Relationships>'
    )


def _ensure_png_content_type(xml_bytes):
    if b'Extension="png"' in xml_bytes or b"Extension='png'" in xml_bytes:
        return xml_bytes
    text = xml_bytes.decode("utf-8")
    insert = '<Default Extension="png" ContentType="image/png"/>'
    pos = text.find(">")
    if pos != -1:
        text = text[:pos + 1] + insert + text[pos + 1:]
    return text.encode("utf-8")


def build_docx():
    if not REFERENCE_DOCX.exists():
        raise FileNotFoundError(f"缺少参考样稿：{REFERENCE_DOCX}")
    document_xml, image_rels = _document_xml()
    tmp = OUT_DOCX.with_suffix(".tmp.docx")
    target = OUT_DOCX
    with ZipFile(REFERENCE_DOCX, "r") as zin, ZipFile(tmp, "w", ZIP_DEFLATED) as zout:
        skip = {"word/document.xml", "word/_rels/document.xml.rels"}
        for item in zin.infolist():
            if item.filename in skip:
                continue
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = _ensure_png_content_type(data)
            zout.writestr(item, data)
        zout.writestr("word/document.xml", document_xml.encode("utf-8"))
        zout.writestr("word/_rels/document.xml.rels", _rels_xml(image_rels).encode("utf-8"))
        for _, img in image_rels:
            zout.write(img, f"word/media/{img.name}")
    try:
        if target.exists():
            target.unlink()
        tmp.rename(target)
    except PermissionError:
        candidates = [
            OUT_DOCX.with_name(OUT_DOCX.stem + "_v2.docx"),
            OUT_DOCX.with_name(OUT_DOCX.stem + "_v3.docx"),
            OUT_DOCX.with_name(OUT_DOCX.stem + "_v4.docx"),
        ]
        for candidate in candidates:
            try:
                if candidate.exists():
                    candidate.unlink()
                tmp.rename(candidate)
                target = candidate
                break
            except PermissionError:
                continue
        else:
            import time
            target = OUT_DOCX.with_name(
                OUT_DOCX.stem + f"_{int(time.time())}.docx")
            tmp.rename(target)
    return target


def main():
    write_markdown_files()
    generate_chinese_figures()
    md_path = build_patent_markdown()
    out_docx = build_docx_with_pandoc(md_path)
    print(f"已生成中文专利材料包：{ROOT}")
    print(f"已生成Markdown初稿：{md_path}")
    print(f"已生成Word初稿：{out_docx}")


if __name__ == "__main__":
    main()
