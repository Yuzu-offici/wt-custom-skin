"""
War Thunder 3D Custom Skin Production Toolkit (wt_skin_toolkit.py).
Provides:
  - 12 declarative PBR material presets (10 universal + 2 aircraft-calibrated: air_itasha_silk, air_stealth_ram)
  - 8 declarative livery composition styles (art / layout genres) that can be freely mixed with any PBR preset
  - Ground (Alpha=0) & Air (Alpha=255, auto _c/_a detection, optional _dmg, pylons/stores, clean detail overrides)
    128-byte classic DX9 A8R8G8B8 DDS writer
  - Unpacked *_n_normal.png + *_n_metal_rough.png -> multi-zone PBR _n.dds synthesizer
  - NormalY orientation verifier (check_normal_y_orientation)
  - Ground 4-face & Aircraft 6-zone UV mirror / wheel / mechanical-bay bleed isolators
  - Aircraft panel-line & rivet extractor + template .blk parser + uniform pylon/drop-tank/pod generator
  - Cycles 3D AO + micro-rivet + bevel edge compositor
  - Flexible <unit_id>.blk generator (supports custom from->to maps, multi-variant BLKs, camo_skin_tex param)
  - CLI `--list-styles [--json]` to inspect all selectable styles & PBR presets
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import time
import zipfile
from pathlib import Path
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFont


def sha256_file(path, chunk_size=1 << 20):
    """Return lowercase hex SHA-256 digest of a file (or None if missing)."""
    if not path or not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def sha256_json(obj):
    """Deterministic SHA-256 fingerprint for JSON-serializable specs/configs."""
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def run_subprocess_logged(cmd, log_path=None, brief=False):
    """
    Execute a subprocess cleanly. When brief=True and log_path is provided,
    redirect verbose child stdout/stderr (e.g. Blender Fra:1 Mem logs) into log_path
    to keep LLM context compact; on failure, echo the tail 30 lines so errors stay visible.
    """
    if brief and log_path:
        os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
        with open(log_path, "w", encoding="utf-8", errors="replace") as lf:
            res = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, check=False)
        if res.returncode != 0:
            try:
                tail = open(log_path, "r", encoding="utf-8", errors="replace").read().splitlines()[-30:]
                print(f"--- SUBPROCESS FAILED (rc={res.returncode}, log={log_path}) ---")
                print("\n".join(tail))
            except Exception:
                pass
        return res
    return subprocess.run(cmd, check=False)


# ======================== 声明式 12 套 PBR 漆面材质预设（经 WT Live 20 个高下载涂装实测校准） ========================
PBR_PRESETS = {
    "gloss_porcelain": {
        "label": "冰瓷钢琴清漆",
        "category": "高光清漆",
        "sample_hex": "#EDF3F8",
        "desc": "高抛光纯介质冰瓷清漆（低金属不发灰）× 镜面冷银/镀金装饰线（高明度痛车 / 冰雪 / 白蓝清透风）",
        "base":     (196.0, 10.0),
        "accent":   (198.0, 38.0),
        "dark":     (176.0, 14.0),
        "art":      (202.0, 4.0),
        "metal":    (234.0, 232.0),
        "hub":      (204.0, 148.0),
        "rubber":   (42.0,  2.0),
        "wood":     (76.0,  0.0),
        "ao_base":  0.38,
        "ao_art":   0.11,
        "gamma":    0.96,
        "edge_strength": 0.14,
        "edge_col": (0.92, 0.96, 1.00),
    },
    "gloss_metallic": {
        "label": "豪华珠光金属",
        "category": "高光清漆",
        "sample_hex": "#2B56C8",
        "desc": "豪华金属珠光漆 × 镜面香槟金镀层 × 纯介质清透立绘区（深蓝 / 星空 / 暗黑礼服 / 奢华黑金风）",
        "base":     (194.0, 74.0),
        "accent":   (204.0, 96.0),
        "dark":     (178.0, 56.0),
        "art":      (196.0, 6.0),
        "metal":    (232.0, 228.0),
        "hub":      (204.0, 142.0),
        "rubber":   (48.0,  4.0),
        "wood":     (76.0,  0.0),
        "ao_base":  0.42,
        "ao_art":   0.13,
        "gamma":    0.94,
        "edge_strength": 0.16,
        "edge_col": (0.93, 0.91, 0.86),
    },
    "candy_clearcoat": {
        "label": "糖果电镀清漆",
        "category": "高光清漆",
        "sample_hex": "#D9386A",
        "desc": "超跑糖果清漆 × 金属颗粒底漆 × 纯介质通透角色立绘（樱粉 / 赤红 / 赛车拉花 / 高饱和痛车）",
        "base":     (224.0, 108.0),
        "accent":   (228.0, 128.0),
        "dark":     (198.0, 68.0),
        "art":      (212.0, 6.0),
        "metal":    (242.0, 238.0),
        "hub":      (220.0, 182.0),
        "rubber":   (40.0,  2.0),
        "wood":     (80.0,  0.0),
        "ao_base":  0.35,
        "ao_art":   0.10,
        "gamma":    0.95,
        "edge_strength": 0.16,
        "edge_col": (1.00, 0.94, 0.97),
    },
    "ceramic_pastel": {
        "label": "奶油釉面微光",
        "category": "高光清漆",
        "sample_hex": "#F5D9E6",
        "desc": "温润纯介质瓷釉光泽（零金属不脏肤色）× 极浅 AO（马卡龙 / 水彩手绘 / 治愈粉彩痛车）",
        "base":     (176.0, 4.0),
        "accent":   (182.0, 10.0),
        "dark":     (156.0, 6.0),
        "art":      (184.0, 0.0),
        "metal":    (216.0, 212.0),
        "hub":      (188.0, 108.0),
        "rubber":   (44.0,  2.0),
        "wood":     (78.0,  0.0),
        "ao_base":  0.32,
        "ao_art":   0.08,
        "gamma":    0.97,
        "edge_strength": 0.10,
        "edge_col": (0.98, 0.95, 0.96),
    },
    "air_itasha_silk": {
        "label": "航空丝缎痛机漆",
        "category": "空战专用",
        "sample_hex": "#DCE6F2",
        "desc": "参照 WT Live 前五高下载痛机（F-4/F-15/F-14/MiG-21）实测校准：纯介质丝缎漆（R=138/B=0）防高空泛白 × 哑光雷达罩 × 裸金属喷口",
        "base":     (138.0, 0.0),
        "accent":   (156.0, 12.0),
        "dark":     (72.0,  0.0),     # 雷达罩 / 防眩光罩哑光纯介质
        "art":      (146.0, 0.0),     # 机背与垂尾立绘区：实测 R=102..145, B=0 通透不反白不灰脸
        "metal":    (212.0, 224.0),   # 尾喷口 / 航炮口 / 起落架支柱裸金属
        "hub":      (182.0, 168.0),
        "rubber":   (40.0,  2.0),
        "wood":     (60.0,  0.0),
        "ao_base":  0.36,
        "ao_art":   0.09,
        "gamma":    0.98,
        "edge_strength": 0.08,
        "edge_col": (0.90, 0.94, 0.98),
    },
    "air_stealth_ram": {
        "label": "五代机吸波隐身",
        "category": "空战专用",
        "sample_hex": "#545A62",
        "desc": "参照实机 F-35/Su-57/F/A-18 低可视隐身涂层实测校准：低金属哑缎吸波漆（R=104/B=14）× 锯齿口盖与尾喷口光泽反差",
        "base":     (104.0, 14.0),
        "accent":   (132.0, 28.0),
        "dark":     (74.0,  4.0),
        "art":      (128.0, 0.0),
        "metal":    (206.0, 220.0),
        "hub":      (138.0, 96.0),
        "rubber":   (36.0,  2.0),
        "wood":     (50.0,  0.0),
        "ao_base":  0.46,
        "ao_art":   0.16,
        "gamma":    1.00,
        "edge_strength": 0.11,
        "edge_col": (0.76, 0.80, 0.85),
    },
    "anodized_titanium": {
        "label": "阳极氧化钛金",
        "category": "金属机能",
        "sample_hex": "#4E5D72",
        "desc": "参照 WT Live 冠军 MECHA2077 强 PBR 材质反差校准：半哑结构底甲（R=96/B=16）× 高光高金属蜂巢/切块（R=186/B=192）",
        "base":     (96.0,  16.0),
        "accent":   (186.0, 192.0),
        "dark":     (78.0,  8.0),
        "art":      (152.0, 0.0),
        "metal":    (218.0, 232.0),
        "hub":      (184.0, 206.0),
        "rubber":   (38.0,  2.0),
        "wood":     (64.0,  0.0),
        "ao_base":  0.50,
        "ao_art":   0.16,
        "gamma":    0.98,
        "edge_strength": 0.19,
        "edge_col": (0.84, 0.92, 1.00),
    },
    "bare_aluminum": {
        "label": "拉丝原铝蒙皮",
        "category": "金属机能",
        "sample_hex": "#C8D0D8",
        "desc": "参照 8K 哈特曼佩刀实测校准：真实拉丝缎面航空原铝（R=82/B=204）× 哑光纯介质涂漆识别带与机徽（R=64/B=4）",
        "base":     (82.0,  204.0),
        "accent":   (64.0,  4.0),     # 涂漆识别带/闪电带为哑光纯介质，与裸铝形成强烈材质反差
        "dark":     (48.0,  0.0),     # 哑光黑机鼻郁金香 / 防眩光罩
        "art":      (76.0,  2.0),
        "metal":    (128.0, 224.0),   # 抛光不锈钢进气唇/尾喷口
        "hub":      (112.0, 198.0),
        "rubber":   (36.0,  2.0),
        "wood":     (64.0,  0.0),
        "ao_base":  0.44,
        "ao_art":   0.14,
        "gamma":    0.98,
        "edge_strength": 0.14,
        "edge_col": (0.94, 0.96, 0.98),
    },
    "tactical_satin": {
        "label": "机能半哑烤漆",
        "category": "金属机能",
        "sample_hex": "#2E3A4A",
        "desc": "现代军用半哑烤漆（纯介质低金属）× 丝缎立绘 × 拉丝金属结构件（现代数码迷彩 / 罗德岛工业风）",
        "base":     (128.0, 6.0),
        "accent":   (142.0, 16.0),
        "dark":     (102.0, 4.0),
        "art":      (148.0, 0.0),
        "metal":    (176.0, 196.0),
        "hub":      (142.0, 92.0),
        "rubber":   (42.0,  2.0),
        "wood":     (58.0,  0.0),
        "ao_base":  0.54,
        "ao_art":   0.18,
        "gamma":    1.00,
        "edge_strength": 0.13,
        "edge_col": (0.80, 0.86, 0.92),
    },
    "carbon_stealth": {
        "label": "碳纤暗夜隐身",
        "category": "暗夜隐身",
        "sample_hex": "#1B2028",
        "desc": "深邃哑缎黑漆（B=8）× 镜面香槟金/冷银高金属切边（R=198/B=192）强光泽反差（暗夜黑武士 / 极简黑金风）",
        "base":     (94.0,  8.0),
        "accent":   (198.0, 192.0),
        "dark":     (68.0,  4.0),
        "art":      (158.0, 0.0),
        "metal":    (224.0, 228.0),
        "hub":      (162.0, 152.0),
        "rubber":   (36.0,  2.0),
        "wood":     (54.0,  0.0),
        "ao_base":  0.50,
        "ao_art":   0.15,
        "gamma":    0.98,
        "edge_strength": 0.15,
        "edge_col": (0.92, 0.84, 0.64),
    },
    "weathered_matte": {
        "label": "写实军用哑光",
        "category": "写实战场",
        "sample_hex": "#4A5448",
        "desc": "参照博温顿虎131与海军海盗旗实测校准：纯介质军用哑漆（R=86/B=0）× 露钢掉漆棱边（B=204）与真实微光起伏",
        "base":     (86.0,  0.0),
        "accent":   (96.0,  0.0),
        "dark":     (62.0,  0.0),
        "art":      (94.0,  0.0),
        "metal":    (158.0, 204.0),
        "hub":      (96.0,  48.0),
        "rubber":   (34.0,  0.0),
        "wood":     (48.0,  0.0),
        "ao_base":  0.64,
        "ao_art":   0.28,
        "gamma":    1.00,
        "edge_strength": 0.18,
        "edge_col": (0.74, 0.76, 0.78),
    },
    "desert_dusty": {
        "label": "沙尘战损重旧化",
        "category": "写实战场",
        "sample_hex": "#A89372",
        "desc": "极低反光纯介质粗哑光（R=54/B=0）× 强 3D AO 积灰 × 暖砂砾棱边磨损（沙漠 / 严寒 / 重战损史实风）",
        "base":     (54.0,  0.0),
        "accent":   (64.0,  0.0),
        "dark":     (44.0,  0.0),
        "art":      (72.0,  0.0),
        "metal":    (138.0, 186.0),
        "hub":      (76.0,  36.0),
        "rubber":   (28.0,  0.0),
        "wood":     (42.0,  0.0),
        "ao_base":  0.70,
        "ao_art":   0.34,
        "gamma":    1.02,
        "edge_strength": 0.22,
        "edge_col": (0.82, 0.76, 0.66),
    },
}


# ======================== 声明式 8 套涂装构图流派 ========================
LIVERY_STYLES = {
    "itasha_clean": {
        "label": "清透痛车 · 四面精裁",
        "category": "二次元痛车",
        "recommended_pbr": "gloss_porcelain",
        "recommended_air_pbr": "air_itasha_silk",
        "alt_pbr": ["air_itasha_silk", "ceramic_pastel", "candy_clearcoat", "gloss_metallic"],
        "palette_rule": "60% 浅明基底 + 25% 氛围辅色 + 10% 深色压边 + 5% 高光金属线",
        "geometry_motifs": "超椭圆柔边羽化、首上/两侧/车尾（空战：机背双翼+双垂尾+机腹）精裁构图、干净标语排版",
        "desc": "突出角色面部清晰度与通透质感，大面积干净主漆留白配极简几何切线，杜绝杂乱堆叠。",
        "notes": [
            "首上斜面：高明度干净主底漆 + 居中角色特写（避开观察窗与折角）",
            "左右侧甲：大面积通透色块分层 + 等比精裁立绘 + 镜像 UV 零串图隔离",
            "炮塔与武器：前脸深色骨架压重 + 顶面主题徽记 + 抛光金属制退器",
            "车尾与轮组：无遮挡区域居中车尾图 + 3D 径向低反光黑胶胎与定制金属轮毂",
        ],
        "air_notes": [
            "机背与双主翼：高明度干净航空丝缎底漆 + 横跨机背/主翼核心角色立绘 + 保留 4K 蒙皮缝线",
            "双垂尾与进气道：左右垂尾独立正向立绘与工业编号（100% 隔离镜像反字）",
            "机腹与防眩光：机腹简洁主副色对称过渡 + 哑光深色雷达罩与防眩光机鼻",
            "挂载与机械保护：保留原版起落架舱/尾喷口金属细节 + 配套挂架/副油箱/去划痕细节覆写",
        ],
    },
    "astral_elegance": {
        "label": "星轨礼服 · 典雅几何",
        "category": "二次元痛车",
        "recommended_pbr": "gloss_metallic",
        "recommended_air_pbr": "air_itasha_silk",
        "alt_pbr": ["gloss_porcelain", "air_itasha_silk", "carbon_stealth"],
        "palette_rule": "50% 深邃宝蓝/星渊底 + 28% 礼服亮蓝/冰青 + 14% 珍珠冷白 + 8% 香槟金镀层",
        "geometry_motifs": "炮塔星盘同心金环、对角斜切几何棱面、极细 2px 香槟金/冷银镶边、渐变星空暗纹",
        "desc": "融合深邃珠光车漆、精密星盘同心环与镜面香槟金收边，兼顾高贵礼服感与军事几何张力。",
        "notes": [
            "首上斜面：对称斜切深蓝/冷白双色装甲 + 极细香槟金镶边 + 居中核心视觉",
            "左右侧甲：四段式几何斜切分层 + 贯通鎏金细线 + 角色/主题立绘自然融底",
            "炮塔与武器：顶面逐像素星轨同心金环 + 炮管阶梯镀金环带 + 镜面制退器",
            "车尾与轮组：提亮车尾过渡区块 + 3D 径向深蓝锻造轮毂配金属外唇环",
        ],
        "air_notes": [
            "机背与双主翼：对称斜切深蓝/冷白翼面分层 + 极细香槟金镶边与星盘暗纹",
            "双垂尾与进气道：垂尾高贵角色半身与星轨徽记 + 进气道鎏金细线收边",
            "机腹与防眩光：深邃星渊机腹配金色对称导流线条 + 哑黑防眩光机鼻",
            "挂载与机械保护：保留原版尾喷口与舱内机械 + 配套星渊蓝金副油箱与挂架",
        ],
    },
    "cyber_mecha": {
        "label": "赛博机甲 · 工业铭文",
        "category": "机能科幻",
        "recommended_pbr": "anodized_titanium",
        "recommended_air_pbr": "air_stealth_ram",
        "alt_pbr": ["tactical_satin", "air_stealth_ram", "carbon_stealth"],
        "palette_rule": "55% 冷灰/钛钢底 + 25% 炭黑结构块 + 12% 冰青/电蓝信号带 + 8% 警示亮黄/橙",
        "geometry_motifs": "硬边多边形装甲分缝、斜向警示条纹、工业编号/机身铭文（NO STEP / CAUTION）、棱边冷银高光",
        "desc": "硬核工业机能美学，用 4K 逐像素硬边折线与精密技术铭文强化装甲块面层次，适合现代战车与战机。",
        "notes": [
            "首上斜面：多边形装甲分色 + 警示斜纹边条 + 编号铭文与主视觉集成",
            "左右侧甲：机能模块分缝 + 等距工业标识与箭头涂装 + 强棱边金属倒角",
            "炮塔与武器：炭黑炮盾骨架 + 光学设备周边高对比信号条 + 钛金拉丝炮管",
            "车尾与轮组：散热口周边警示涂装 + 哑光黑胶胎配阳极氧化钛灰轮毂",
        ],
        "air_notes": [
            "机背与双主翼：硬边多边形机翼分块 + 翼面 NO STEP 工业铭文与高对比信号带",
            "双垂尾与进气道：垂尾战术编号与进气道口警示三角标 + 独立镜像防反字",
            "机腹与防眩光：机腹模块化分缝涂装 + 雷达罩吸波哑光分界线",
            "挂载与机械保护：保留起落架舱/喷口原生金属 + 配套钛灰工业风吊舱/挂架与去划痕覆写",
        ],
    },
    "racing_livery": {
        "label": "赛车拉花 · 竞速条纹",
        "category": "竞速潮流",
        "recommended_pbr": "candy_clearcoat",
        "recommended_air_pbr": "air_itasha_silk",
        "alt_pbr": ["gloss_porcelain", "air_itasha_silk", "carbon_stealth"],
        "palette_rule": "50% 糖果主色漆 + 25% 碳黑/冷白对比色 + 18% 高速斜切拉花 + 7% 荧光点缀",
        "geometry_motifs": "车头至车尾贯通双赛车条纹、流线动感斜切色带、车号方框铭牌、高对比轮毂外唇光环",
        "desc": "借鉴 GT 赛车与超跑拉花构图，用贯穿全车的动感速度条纹与撞色轮毂让重装甲呈现极致速度感。",
        "notes": [
            "首上斜面：贯穿式非对称竞速双条纹 + 车头赛车编号牌 + 糖果清漆反光",
            "左右侧甲：大角度高速斜切拉花 + 团队/角色标徽 + 底部碳纤风刀配色",
            "炮塔与武器：流线侧翼拉花延伸 + 撞色炮管分段条纹 + 镜面镀铬制退器",
            "车尾与轮组：车尾大号赛号与尾翼色带 + 黑胶胎配高饱和撞色轮毂外唇环",
        ],
        "air_notes": [
            "机背与双主翼：机头至尾椎贯通高速双条纹 + 翼尖大角度动感撞色拉花",
            "双垂尾与进气道：垂尾醒目赛号与车队徽章 + 机身侧流线拉花",
            "机腹与防眩光：机腹对称高速识别条纹 + 哑黑防眩光机鼻罩",
            "挂载与机械保护：保留尾喷口金属光泽 + 副油箱与挂架同色系拉花配套",
        ],
    },
    "splinter_camo": {
        "label": "现代几何 · 碎裂迷彩",
        "category": "现代战术",
        "recommended_pbr": "tactical_satin",
        "recommended_air_pbr": "air_stealth_ram",
        "alt_pbr": ["air_stealth_ram", "weathered_matte", "anodized_titanium"],
        "palette_rule": "40% 主迷彩底色 + 30% 中度冷灰/蓝灰 + 20% 深色折线块 + 10% 浅色破形块",
        "geometry_motifs": "4K 逐像素无锯齿大三角/折线碎裂迷彩（瑞典 M90 / 俄军苏-57 / 像素数码风）、低可视编号",
        "desc": "利用 ShaderNode Position 逐像素数学切割生成绝对锐利的 4K 几何碎裂/数码迷彩，告别低清锯齿与油污。",
        "notes": [
            "首上斜面：多角度锐利几何碎裂迷彩无缝跨面板延伸 + 低可视战术编号",
            "左右侧甲：3–4 色冷暖平衡破形几何块 + 干净半哑光无脏斑烤漆质感",
            "炮塔与武器：连贯碎裂迷彩覆盖炮塔与炮管 + 细节螺丝/焊缝保留原版法线",
            "车尾与轮组：全车统一迷彩收尾 + 纯黑低反光橡胶胎与半哑战术涂装轮毂",
        ],
        "air_notes": [
            "机背与双主翼：全翼面无缝 4K 碎裂/像素迷彩（参照苏-30SM2/苏-57 数码迷彩）+ 清晰蒙皮缝线",
            "双垂尾与进气道：垂尾连贯迷彩破形 + 低可视空军机徽与战术编号",
            "机腹与防眩光：浅灰蓝低可视反影机腹 + 哑光雷达罩分界",
            "挂载与机械保护：保留原生尾喷口/起落架舱 + 配套低可视哑光挂架与副油箱",
        ],
    },
    "historical_realistic": {
        "label": "历史写实 · 原厂战损",
        "category": "写实军事",
        "recommended_pbr": "weathered_matte",
        "recommended_air_pbr": "air_stealth_ram",
        "alt_pbr": ["desert_dusty", "tactical_satin", "air_stealth_ram"],
        "palette_rule": "75% 考证军用标准主漆 + 15% 战术识别带/双色迷彩 + 10% 棱边露钢与真实阴影",
        "geometry_motifs": "考证部队 tactical number、识别白带/条纹、强 3D AO 缝隙积灰、金属棱角轻微掉漆露钢",
        "desc": "还原真实部队历史涂装与干净写实旧化，保留全部 4K 铆钉焊缝法线，同时清除游戏自带的低分辨率糊斑。",
        "notes": [
            "首上斜面：考证军用标准底漆 + 真实 3D AO 焊缝压深 + 棱角露钢微旧化",
            "左右侧甲：历史战术编号与部队徽章（严格避开镜像 UV 倒字）+ 哑光质感",
            "炮塔与武器：炮塔战术标号/识别带 + 炮口熏黑自然过渡 + 裸金属机枪件",
            "车尾与轮组：排气管与散热网自然加深 + 重哑光防滑橡胶胎与军用涂装轮毂",
        ],
        "air_notes": [
            "机背与双主翼：考证空军标准灰/迷彩基调 + 真实 4K 蒙皮缝线与温和口盖色差",
            "双垂尾与进气道：考证中队垂尾徽记、战术机号与空军标识（无镜像倒字）",
            "机腹与防眩光：标准低可视浅色机腹 + 航炮口/减速板自然轻度旧化",
            "挂载与机械保护：保留原版机械内腔 + 配套军标挂架/副油箱/导弹涂装",
        ],
    },
    "stealth_blackgold": {
        "label": "暗夜黑武士 · 极简黑金",
        "category": "极简奢华",
        "recommended_pbr": "carbon_stealth",
        "recommended_air_pbr": "air_stealth_ram",
        "alt_pbr": ["air_stealth_ram", "gloss_metallic", "anodized_titanium"],
        "palette_rule": "80% 暗夜碳黑/曜石黑 + 12% 深枪灰结构层 + 8% 香槟金/赤红极细切边",
        "geometry_motifs": "通体曜石黑多层级反光差（哑光黑 vs 抛光黑）、极细香槟金棱线与徽章、零冗余视觉噪点",
        "desc": "以“同色不同光泽”的极简黑武士美学为核心，通过碳黑与亮黑层次叠加极细镜面金线打造高级压迫感。",
        "notes": [
            "首上斜面：深邃碳黑主甲 + 亮黑几何切块 + 极细镜面香槟金棱边勾勒",
            "左右侧甲：极简暗夜一体化侧裙 + 烫金极细标识/剪影 + 无杂乱图案",
            "炮塔与武器：曜石黑炮塔配镜面香槟金炮口环与同心微徽章",
            "车尾与轮组：全黑低反光橡胶胎 + 暗枪灰锻造轮毂配极细香槟金外唇环",
        ],
        "air_notes": [
            "机背与双主翼：深邃暗夜碳黑蒙皮配锯齿口盖光泽层次 + 极细香槟金翼缘线",
            "双垂尾与进气道：曜石黑垂尾烫金徽章 + 进气道边条极细赤红/香槟金切边",
            "机腹与防眩光：全黑低反光隐身机腹 + 雷达罩分界微光差",
            "挂载与机械保护：全黑化挂架/吊舱/副油箱（配套统一干净 _n.dds 与去划痕覆写）",
        ],
    },
    "bare_metal_ace": {
        "label": "王牌银翼 · 原铝涂装",
        "category": "空战经典",
        "recommended_pbr": "bare_aluminum",
        "recommended_air_pbr": "bare_aluminum",
        "alt_pbr": ["gloss_metallic", "candy_clearcoat", "air_itasha_silk"],
        "palette_rule": "68% 多板色差拉丝原铝 + 20% 机鼻/翼尖高可视识别色 + 12% 闪电带与王牌徽章",
        "geometry_motifs": "蒙皮分板轻微明度色差、防眩光哑黑机鼻罩、高可视赤红/宝蓝闪电翼尖带、垂直尾翼徽章",
        "desc": "专为空战飞机与金属原色载具打造，突出真实航空蒙皮金属反射、防眩光机鼻与高识别度王牌条纹。",
        "notes": [
            "机头与座舱：防眩光哑黑机鼻罩 + 金属蒙皮高光反射 + 机鼻王牌识别色",
            "机身与进气道：拉丝原铝蒙皮分板微色差 + 贯通机身闪电条纹与战术编号",
            "主翼与尾翼：高可视翼尖识别带 + 垂直尾翼主题/角色徽章 + Alpha=255 规范",
            "起落架与战损：全金属起落架支柱 + 哑黑机轮 + 可选同步输出 _dmg 战损贴图",
        ],
        "air_notes": [
            "机背与双主翼：分板色差拉丝原铝蒙皮 + 高可视翼尖识别带 + 清晰 4K 铆钉接缝",
            "双垂尾与进气道：贯通机身闪电条纹 + 垂尾王牌中队徽章（独立防镜像）",
            "机腹与防眩光：全原铝反射机腹 + 座舱前哑黑防眩光带",
            "挂载与机械保护：保留原生起落架/喷口金属 + 银翼风配套副油箱/挂架与去划痕细节",
        ],
    },
}


def get_pbr_preset(name="gloss_porcelain"):
    if name not in PBR_PRESETS:
        raise ValueError(f"Unknown PBR preset '{name}'. Available: {list(PBR_PRESETS.keys())}")
    return PBR_PRESETS[name]


def list_pbr_presets():
    return {
        k: {
            "label": v["label"],
            "category": v["category"],
            "sample_hex": v["sample_hex"],
            "base": v["base"],
            "art": v["art"],
            "metal": v["metal"],
            "rubber": v["rubber"],
            "desc": v["desc"],
        }
        for k, v in PBR_PRESETS.items()
    }


def get_livery_style(name="itasha_clean"):
    if name not in LIVERY_STYLES:
        raise ValueError(f"Unknown livery style '{name}'. Available: {list(LIVERY_STYLES.keys())}")
    return LIVERY_STYLES[name]


def list_livery_styles():
    return {
        k: {
            "label": v["label"],
            "category": v["category"],
            "recommended_pbr": v["recommended_pbr"],
            "recommended_air_pbr": v.get("recommended_air_pbr", v["recommended_pbr"]),
            "alt_pbr": v["alt_pbr"],
            "palette_rule": v["palette_rule"],
            "desc": v["desc"],
        }
        for k, v in LIVERY_STYLES.items()
    }


def resolve_style_combo(style=None, pbr_preset=None, vehicle_type="ground"):
    """
    解析“涂装流派 × PBR 材质预设”自由组合：
    - 仅指定 style 时，按 vehicle_type 自动采用 ground/air 对应的最佳推荐 PBR
    - 同时指定 style 与 pbr_preset 时，允许任意跨风格自由混搭
    """
    st_key = style or "itasha_clean"
    st = get_livery_style(st_key)
    default_pbr = st.get("recommended_air_pbr", st["recommended_pbr"]) if vehicle_type == "air" else st["recommended_pbr"]
    pbr_key = pbr_preset or default_pbr
    pbr = get_pbr_preset(pbr_key)
    return st_key, st, pbr_key, pbr


def load_design_blueprint(blueprint_path):
    """
    读取 analyze_ref_style.py 生成的 design_blueprint.json，返回可直接用于
    Blender 3D 烘焙与 _n.dds 合成的结构化色板、轮毂配色与校准后 PBR 参数字典。
    """
    with open(blueprint_path, 'r', encoding='utf-8-sig') as f:
        bp = json.load(f)
    role_map = {item["role"]: item for item in bp.get("palette_roles", [])}
    return {
        "raw": bp,
        "vehicle_type": bp.get("vehicle_type", "ground"),
        "style": bp["selected"]["style"],
        "pbr_preset": bp["selected"]["pbr_preset"],
        "pbr_calibrated": bp["pbr_calibrated"],
        "colors_rgb": {k: tuple(v["rgb"]) for k, v in role_map.items()},
        "colors_f32": {k: tuple(c / 255.0 for c in v["rgb"]) for k, v in role_map.items()},
        "wheel_rgb": {k: tuple(v["rgb"]) for k, v in bp.get("wheel_palette", {}).items()},
    }


def load_rgb(path, size=None):
    im = Image.open(path).convert('RGB')
    if size and im.size != size:
        im = im.resize(size, Image.Resampling.LANCZOS)
    return np.array(im, dtype=np.float32) / 255.0


def load_gray(path, size=None):
    im = Image.open(path).convert('L')
    if size and im.size != size:
        im = im.resize(size, Image.Resampling.LANCZOS)
    return np.array(im, dtype=np.float32) / 255.0


def radial_soft_mask(img_rgba, rx=0.49, ry=0.49, feather=0.26):
    """超椭圆柔和羽化蒙版，将立绘自然过渡至载具涂装背景。"""
    arr = np.array(img_rgba, dtype=np.float32)
    h, w, _ = arr.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    nx = (xx / w - 0.5) / rx
    ny = (yy / h - 0.5) / ry
    dist = (np.abs(nx) ** 4 + np.abs(ny) ** 4) ** 0.25
    alpha = np.clip((1.0 - dist) / max(feather, 1e-4), 0.0, 1.0)
    alpha = alpha * alpha * (3.0 - 2.0 * alpha)
    arr[:, :, 3] *= alpha
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), 'RGBA')


def extract_micro_detail(raw_rgb, detect_wood=False):
    """提取原版高频铆钉/焊缝线，完全剔除低频污渍脏斑。"""
    lum = (0.299 * raw_rgb[:, :, 0] + 0.587 * raw_rgb[:, :, 1] + 0.114 * raw_rgb[:, :, 2]).astype(np.float32)
    blur = cv2.GaussianBlur(lum, (0, 0), sigmaX=6)
    hi = np.clip(lum / np.maximum(blur, 0.08), 0.74, 1.14)
    if not detect_wood:
        return hi
    r, g, b = raw_rgb[:, :, 0], raw_rgb[:, :, 1], raw_rgb[:, :, 2]
    wood = ((r > g * 1.18) & (r > b * 1.35) & (r > 0.15)).astype(np.float32)
    wood = cv2.GaussianBlur(wood, (7, 7), 0)
    return hi, wood


def extract_aircraft_panel_lines(raw_albedo_rgb, raw_normal_rgb=None, line_strength=0.42, pure_normal=False):
    """
    专为战机打造：提取原版航空蒙皮的精密接缝线、铆钉点阵与检修口盖线条，
    完全滤除原版低频迷彩斑块与污渍，返回可直接乘到新漆面的亮度调制因子 [0.68..1.06]。
    当 pure_normal=True（且提供 raw_normal_rgb）时，仅从 4K 切线法线提取纯物理铆钉/蒙皮缝，
    彻底避免原版机身喷涂文字/机徽/数字（如机鼻型号字）渗印到痛机底漆。
    """
    h, w = raw_albedo_rgb.shape[:2]
    if pure_normal and raw_normal_rgb is not None:
        n_arr = raw_normal_rgb
        if n_arr.shape[:2] != (h, w):
            n_arr = cv2.resize(n_arr, (w, h), interpolation=cv2.INTER_LINEAR)
        nx = np.abs(n_arr[:, :, 0] - 0.5)
        ny = np.abs(n_arr[:, :, 1] - 0.5)
        n_mag = np.sqrt(nx * nx + ny * ny)
        combined = np.clip((n_mag - 0.042) * 2.3, 0.0, 0.55)
        return np.clip(1.0 - combined * line_strength, 0.68, 1.04)

    lum = (0.299 * raw_albedo_rgb[:, :, 0] + 0.587 * raw_albedo_rgb[:, :, 1] + 0.114 * raw_albedo_rgb[:, :, 2]).astype(np.float32)
    blur_fine = cv2.GaussianBlur(lum, (0, 0), sigmaX=3.0)
    # Only keep fine dark panel seams & rivets (suppress broad camo color changes)
    dark_seams = np.clip((blur_fine - lum) / np.maximum(blur_fine, 0.12), 0.0, 0.45)

    if raw_normal_rgb is not None:
        n_arr = raw_normal_rgb
        if n_arr.shape[:2] != (h, w):
            n_arr = cv2.resize(n_arr, (w, h), interpolation=cv2.INTER_LINEAR)
        nx = np.abs(n_arr[:, :, 0] - 0.5)
        ny = np.abs(n_arr[:, :, 1] - 0.5)
        n_mag = np.sqrt(nx * nx + ny * ny)
        # Sharp normal creases correspond to physical aircraft panel seams & flush rivets
        n_seams = np.clip((n_mag - 0.045) * 2.2, 0.0, 0.55)
        combined = np.maximum(dark_seams, n_seams * 0.85)
    else:
        combined = dark_seams

    return np.clip(1.0 - combined * line_strength, 0.68, 1.04)


def check_normal_y_orientation(norm_png_path, ao_png_path=None):
    """
    校验解包出的 *_n_normal.png 切线空间 NormalY 通道有效性与统计分布。
    若提供原版 _c/_ao 图，通过垂直梯度与 NormalY 相关性提示是否存在上下翻转趋势。
    """
    n_rgb = np.array(Image.open(norm_png_path).convert('RGB'), dtype=np.float32)
    nx_mean, ny_mean, nz_mean = n_rgb.mean(axis=(0, 1))
    ny_std = float(n_rgb[:, :, 1].std())
    info = {
        "nx_mean": round(float(nx_mean), 2),
        "ny_mean": round(float(ny_mean), 2),
        "nz_mean": round(float(nz_mean), 2),
        "ny_std": round(ny_std, 2),
        "valid_tangent_normal": bool(abs(nx_mean - 128) < 25 and abs(ny_mean - 128) < 25 and nz_mean > 200),
        "suggest_flip_y": False,
    }
    if ao_png_path and os.path.isfile(ao_png_path):
        h, w = n_rgb.shape[:2]
        ao = load_gray(ao_png_path, (w, h))
        gy = cv2.Sobel(ao, cv2.CV_32F, 0, 1, ksize=3)
        ny = (n_rgb[:, :, 1] - 128.0) / 128.0
        corr = float(np.corrcoef(gy[::4, ::4].ravel(), ny[::4, ::4].ravel())[0, 1])
        info["ao_grad_y_corr"] = round(corr, 4)
    return info


def isolate_projection_masks(
    m_left, m_right, m_front, m_rear, m_lfull, m_rfull,
    wheel_mask=None, uv_conflict=None, m_top=None,
    dil_lr=9, dil_wheel=15, dil_conflict=5
):
    """
    陆战多面隔离：100% 隔离左右镜像共享 UV、同侧复用 UV 冲突区（uv_conflict）与轮胎/轮毂共享 UV。
    - m_top=None 时向后兼容返回 5 元组 (m_l, m_r, m_f, m_b, art_union)
    - 传入 m_top（引擎盖/车顶投影）时返回 6 元组 (m_l, m_r, m_f, m_b, m_t, art_union)
    """
    k_lr = np.ones((dil_lr, dil_lr), np.uint8)
    rfull_dil = cv2.dilate((m_rfull > 0.25).astype(np.uint8), k_lr).astype(np.float32)
    lfull_dil = cv2.dilate((m_lfull > 0.25).astype(np.uint8), k_lr).astype(np.float32)

    if wheel_mask is not None:
        k_w = np.ones((dil_wheel, dil_wheel), np.uint8)
        not_wheel = 1.0 - cv2.dilate((wheel_mask > 0.12).astype(np.uint8), k_w).astype(np.float32)
    else:
        not_wheel = 1.0

    if uv_conflict is not None:
        k_c = np.ones((dil_conflict, dil_conflict), np.uint8)
        not_conflict = 1.0 - cv2.dilate((uv_conflict > 0.15).astype(np.uint8), k_c).astype(np.float32)
    else:
        not_conflict = 1.0

    guard = not_wheel * not_conflict
    m_l = cv2.GaussianBlur(np.clip(m_left  * (1.0 - rfull_dil) * guard, 0.0, 1.0), (5, 5), 0)
    m_r = cv2.GaussianBlur(np.clip(m_right * (1.0 - lfull_dil) * guard, 0.0, 1.0), (5, 5), 0)
    lr_u = np.clip(m_l + m_r, 0.0, 1.0)
    m_f = cv2.GaussianBlur(np.clip(m_front * (1.0 - lr_u) * guard, 0.0, 1.0), (7, 7), 0)
    m_b = cv2.GaussianBlur(np.clip(m_rear  * (1.0 - np.clip(lr_u + m_f, 0.0, 1.0)) * guard, 0.0, 1.0), (7, 7), 0)

    if m_top is not None:
        used = np.clip(lr_u + m_f + m_b, 0.0, 1.0)
        m_t = cv2.GaussianBlur(np.clip(m_top * (1.0 - used) * guard, 0.0, 1.0), (5, 5), 0)
        art_union = np.clip(used + m_t, 0.0, 1.0)
        return m_l, m_r, m_f, m_b, m_t, art_union

    art_union = np.clip(lr_u + m_f + m_b, 0.0, 1.0)
    return m_l, m_r, m_f, m_b, art_union


def isolate_decal_layers(
    layers, m_lfull=None, m_rfull=None, wheel_mask=None,
    uv_conflict=None, mech_protect=None,
    dil_lr=9, dil_wheel=15, dil_conflict=5, dil_mech=9
):
    """
    面向声明式引擎（bake_wt_skin.py / compose_wt_skin.py）的通用多层贴花 UV 隔离器（陆战与空战统一）。
    每条 layer 字典包含:
      - id: str
      - zone: str (e.g. left_side, right_side, engine_deck, turret_top, ufp, rear_hull, tail_left, top_planform...)
      - mask: np.ndarray [H, W] float32 in [0..1]
      - z_order: int (大值优先，后画层自动扣净下层，不混脏)
      - allow_uv_conflict: bool (默认 False；为 False 时自动屏蔽复用/重叠 UV 岛)
    返回 (isolated_masks_by_id, art_union, stats_by_id)
    """
    if not layers:
        return {}, None, {}

    ref_shape = layers[0]["mask"].shape
    ones = np.ones(ref_shape, dtype=np.float32)

    rfull_dil = cv2.dilate((m_rfull > 0.25).astype(np.uint8), np.ones((dil_lr, dil_lr), np.uint8)).astype(np.float32) if m_rfull is not None else None
    lfull_dil = cv2.dilate((m_lfull > 0.25).astype(np.uint8), np.ones((dil_lr, dil_lr), np.uint8)).astype(np.float32) if m_lfull is not None else None
    not_wheel = (1.0 - cv2.dilate((wheel_mask > 0.12).astype(np.uint8), np.ones((dil_wheel, dil_wheel), np.uint8)).astype(np.float32)) if wheel_mask is not None else ones
    not_conflict = (1.0 - cv2.dilate((uv_conflict > 0.15).astype(np.uint8), np.ones((dil_conflict, dil_conflict), np.uint8)).astype(np.float32)) if uv_conflict is not None else ones
    not_mech = (1.0 - cv2.dilate((mech_protect > 0.20).astype(np.uint8), np.ones((dil_mech, dil_mech), np.uint8)).astype(np.float32)) if mech_protect is not None else ones

    left_zones = {"left_side", "turret_left", "tail_left", "fuselage_left", "top_wing_left"}
    right_zones = {"right_side", "turret_right", "tail_right", "fuselage_right", "top_wing_right"}

    # Process highest z_order first so higher-priority decals claim clean pixels first
    ordered = sorted(layers, key=lambda d: (-int(d.get("z_order", 10)), str(d.get("id", ""))))
    claimed = np.zeros(ref_shape, dtype=np.float32)
    iso_map = {}
    stats = {}

    for item in ordered:
        lid = item["id"]
        zone = str(item.get("zone", "")).lower()
        raw_m = np.clip(item["mask"].astype(np.float32), 0.0, 1.0)
        raw_px = int((raw_m > 0.15).sum())

        guard = not_wheel * not_mech
        if not item.get("allow_uv_conflict", False):
            guard = guard * not_conflict
        if not item.get("allow_lr_mirror", False):
            if zone in left_zones and rfull_dil is not None:
                guard = guard * (1.0 - rfull_dil)
            elif zone in right_zones and lfull_dil is not None:
                guard = guard * (1.0 - lfull_dil)

        m_clean = np.clip(raw_m * guard * (1.0 - claimed), 0.0, 1.0)
        m_clean = cv2.GaussianBlur(m_clean, (3, 3), 0)
        iso_px = int((m_clean > 0.15).sum())

        claimed = np.clip(claimed + m_clean, 0.0, 1.0)
        iso_map[lid] = m_clean
        retained_pct = round(100.0 * iso_px / max(1, raw_px), 1)
        stats[lid] = {
            "zone": zone,
            "raw_px": raw_px,
            "isolated_px": iso_px,
            "retained_pct": retained_pct,
            "warning": (
                "ZERO_PIXELS_AFTER_ISOLATION" if iso_px == 0
                else ("HIGH_LOSS_CHECK_OCCLUSION_OR_UV_CONFLICT" if retained_pct < 65.0 else None)
            ),
        }

    return iso_map, claimed, stats


def isolate_aircraft_projection_masks(
    m_top, m_bottom, m_tail_l, m_tail_r, m_side_l, m_side_r,
    m_lfull, m_rfull, mech_protect=None, dil_lr=9, dil_mech=9
):
    """
    空战 6 区域高精度隔离：
      - 隔离左右垂尾 / 进气道镜像共享 UV（防止垂尾标语或机徽倒字）
      - 隔离机背（top）与机腹（bottom）投影互穿
      - 扣除外露机械保护区（起落架舱、尾喷口、进气道深腔、机轮），保留原版机械金属细节
    返回 (top, bottom, tail_l, tail_r, side_l, side_r, art_union)
    """
    k_lr = np.ones((dil_lr, dil_lr), np.uint8)
    rfull_dil = cv2.dilate((m_rfull > 0.25).astype(np.uint8), k_lr).astype(np.float32)
    lfull_dil = cv2.dilate((m_lfull > 0.25).astype(np.uint8), k_lr).astype(np.float32)

    if mech_protect is not None:
        k_m = np.ones((dil_mech, dil_mech), np.uint8)
        not_mech = 1.0 - cv2.dilate((mech_protect > 0.20).astype(np.uint8), k_m).astype(np.float32)
    else:
        not_mech = 1.0

    # Priority: vertical tails & fuselage sides (strictly un-mirrored) -> top planform -> bottom belly
    tl = cv2.GaussianBlur(np.clip(m_tail_l * (1.0 - rfull_dil) * not_mech, 0.0, 1.0), (5, 5), 0)
    tr = cv2.GaussianBlur(np.clip(m_tail_r * (1.0 - lfull_dil) * not_mech, 0.0, 1.0), (5, 5), 0)
    sl = cv2.GaussianBlur(np.clip(m_side_l * (1.0 - rfull_dil) * (1.0 - tl) * not_mech, 0.0, 1.0), (5, 5), 0)
    sr = cv2.GaussianBlur(np.clip(m_side_r * (1.0 - lfull_dil) * (1.0 - tr) * not_mech, 0.0, 1.0), (5, 5), 0)
    vert_u = np.clip(tl + tr + sl + sr, 0.0, 1.0)

    tp = cv2.GaussianBlur(np.clip(m_top * (1.0 - vert_u) * not_mech, 0.0, 1.0), (5, 5), 0)
    bt = cv2.GaussianBlur(np.clip(m_bottom * (1.0 - np.clip(vert_u + tp, 0.0, 1.0)) * not_mech, 0.0, 1.0), (5, 5), 0)
    art_union = np.clip(vert_u + tp + bt, 0.0, 1.0)
    return tp, bt, tl, tr, sl, sr, art_union


def apply_3d_ao_and_edge(
    col, ao_3d, micro_hi, edge_wear=None, art_mask=None,
    preset=None, ao_base=None, ao_art=None, gamma=None,
    edge_strength=None, edge_col=None
):
    """合成 Cycles 真实 3D AO、高频铆钉/蒙皮缝线微细节与装甲棱角金属倒角高光。"""
    p = get_pbr_preset(preset) if isinstance(preset, str) else (preset or PBR_PRESETS["gloss_porcelain"])
    _ao_base = p["ao_base"] if ao_base is None else ao_base
    _ao_art  = p["ao_art"]  if ao_art  is None else ao_art
    _gamma   = p["gamma"]   if gamma   is None else gamma
    _estr    = p["edge_strength"] if edge_strength is None else edge_strength
    _ecol    = p["edge_col"] if edge_col is None else edge_col

    ao_clean = np.clip(ao_3d * 0.72 + 0.38, 0.42, 1.08)
    comb_ao = ao_clean * (0.80 + 0.20 * micro_hi)
    s = (_ao_base * (1.0 - art_mask) + _ao_art * art_mask) if art_mask is not None else _ao_base
    s3 = s[:, :, None] if isinstance(s, np.ndarray) else s
    out = col * ((1.0 - s3) + s3 * comb_ao[:, :, None])
    if _gamma != 1.0:
        out = np.power(np.clip(out, 0.0, 1.0), _gamma)
    if edge_wear is not None and _estr > 0:
        ew = cv2.GaussianBlur(edge_wear, (3, 3), 0)
        if art_mask is not None:
            ew = ew * (1.0 - art_mask * 0.85)
        ec = np.array(_ecol, dtype=np.float32)
        out = out * (1.0 - ew[:, :, None] * _estr) + ec * (ew[:, :, None] * _estr)
    return np.clip(out, 0.0, 1.0)


def apply_historical_weathering(
    col, ao_3d, edge_wear=None, art_mask=None,
    panel_variation=0.0, chipping_strength=0.0, dirt_strength=0.0, grime_strength=0.0,
    dirt_color=(0.30, 0.26, 0.20), chip_color=(0.66, 0.68, 0.71), seed=42
):
    """
    面向史实/战术/原铝涂装的物理联动旧化后处理引擎（经 WT Live B1-B4/D3/D5 样本拆解校准）：
      - panel_variation : 蒙皮/装甲分板微色差与光滑度微起伏（消除塑料平面感，复刻 D5/D3）
      - chipping_strength : 沿 3D 棱边生成不规则金属掉漆露钢，并输出 chip_metal_mask 联动 _n.dds 金属度
      - dirt_strength : 沿低 AO 缝隙与中低频斑驳叠加战地积灰/尘泥，并输出 dirt_rough_mask 联动降低 _n.dds 光滑度
      - grime_strength : 沿深缝隙/螺丝孔强化真实油泥暗影（复刻 D3 舰载机/B2 战地旧化）
    返回 (out_rgb, chip_mask, dirt_mask, panel_var_signed[-1..+1])
    """
    h, w = col.shape[:2]
    rng = np.random.default_rng(int(seed))
    out = col.astype(np.float32).copy()
    not_art = (1.0 - np.clip(art_mask, 0.0, 1.0)) if art_mask is not None else np.ones((h, w), dtype=np.float32)

    # 1. Per-panel tonal & roughness variation (quantized multi-scale rectangular cells)
    panel_signed = np.zeros((h, w), dtype=np.float32)
    if panel_variation > 1e-4:
        gy1, gx1 = max(8, h // 128), max(8, w // 128)
        gy2, gx2 = max(16, h // 48), max(16, w // 48)
        c1 = rng.uniform(-1.0, 1.0, (gy1, gx1)).astype(np.float32)
        c2 = rng.uniform(-1.0, 1.0, (gy2, gx2)).astype(np.float32)
        p1 = cv2.resize(c1, (w, h), interpolation=cv2.INTER_NEAREST)
        p2 = cv2.resize(c2, (w, h), interpolation=cv2.INTER_NEAREST)
        panel_signed = cv2.GaussianBlur(0.65 * p1 + 0.35 * p2, (5, 5), 0) * not_art
        out = out * (1.0 + panel_signed[:, :, None] * float(panel_variation))

    # 2. Crevice grime / oil wash (anchored to real Cycles 3D AO cavities)
    dirt_mask = np.zeros((h, w), dtype=np.float32)
    if grime_strength > 1e-4:
        crevice = np.clip((0.78 - ao_3d) / 0.55, 0.0, 1.0)
        n_mid = cv2.resize(rng.uniform(0.4, 1.0, (max(16, h // 24), max(16, w // 24))).astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        grime = np.clip(crevice * n_mid * float(grime_strength), 0.0, 0.72) * not_art
        out = out * (1.0 - grime[:, :, None] * 0.65)
        dirt_mask = np.maximum(dirt_mask, grime * 0.75)

    # 3. Field dust / mud mottling (low-frequency + crevice accumulation)
    if dirt_strength > 1e-4:
        n_lo = cv2.resize(rng.uniform(0.0, 1.0, (max(12, h // 64), max(12, w // 64))).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
        n_hi = cv2.resize(rng.uniform(0.0, 1.0, (max(32, h // 12), max(32, w // 12))).astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        dust_noise = np.clip(0.62 * n_lo + 0.38 * n_hi, 0.0, 1.0)
        crevice_bias = np.clip((0.92 - ao_3d) * 1.15 + 0.25, 0.0, 1.0)
        d_m = np.clip((dust_noise - 0.32) * 1.65, 0.0, 1.0) * crevice_bias * float(dirt_strength) * not_art
        d_col = np.array(dirt_color, dtype=np.float32)[None, None, :]
        out = out * (1.0 - d_m[:, :, None]) + d_col * d_m[:, :, None]
        dirt_mask = np.clip(np.maximum(dirt_mask, d_m), 0.0, 1.0)

    # 4. Irregular bare-steel edge chipping (modulates 3D Cycles edge_wear with crisp micro-noise)
    chip_mask = np.zeros((h, w), dtype=np.float32)
    if chipping_strength > 1e-4 and edge_wear is not None:
        n_chip_lo = cv2.resize(rng.uniform(0.0, 1.0, (max(32, h // 16), max(32, w // 16))).astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        n_chip_hi = cv2.resize(rng.uniform(0.0, 1.0, (max(64, h // 4), max(64, w // 4))).astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        chip_sig = edge_wear * (0.55 * n_chip_lo + 0.45 * n_chip_hi)
        chip_mask = np.clip((chip_sig - 0.16) * 3.8, 0.0, 1.0) * float(chipping_strength) * not_art
        c_col = np.array(chip_color, dtype=np.float32)[None, None, :]
        out = out * (1.0 - chip_mask[:, :, None]) + c_col * chip_mask[:, :, None]

    return np.clip(out, 0.0, 1.0), np.clip(chip_mask, 0.0, 1.0), np.clip(dirt_mask, 0.0, 1.0), panel_signed


def resolve_arachne_target_size(orig_w, orig_h, max_long_edge=4096):
    """
    按 Arachne 战雷工作流分辨率策略计算每张贴图的目标尺寸：
    默认宽高各放大 2 倍，长边上限 4096，严格保留原始宽高比与方向（不强制方图，不做 8K）。
    例：512x512 -> 1024x1024, 2048x1024 -> 4096x2048, 4096x4096 -> 4096x4096。
    """
    ow, oh = max(1, int(orig_w)), max(1, int(orig_h))
    tw, th = ow * 2, oh * 2
    long_edge = max(tw, th)
    if long_edge > max_long_edge:
        scale = float(max_long_edge) / float(long_edge)
        tw = max(4, int(round(tw * scale)))
        th = max(4, int(round(th * scale)))
    # Keep power-of-two friendly when input is power-of-two
    return (tw, th)


def dilate_uv_islands_safe(img_arr, valid_mask, px=3, protect_mask=None):
    """
    保护区感知的 UV 岛边缘安全膨胀（用于消除游戏内拉远/斜视角 UV 接缝黑边）：
      - 严格在原图保护区恢复之后、生成 DX9 Mipmap 之前执行；
      - 仅向岛外空白区域向外延展 `px` 像素（默认 3px），绝不覆盖原始岛内像素、不覆盖邻岛、不侵占 protect_mask。
    支持 float32 [0..1] 或 uint8 [0..255] 的 HxWx3 / HxWx4 数组。
    """
    steps = int(px or 0)
    if steps <= 0 or valid_mask is None:
        return img_arr
    h, w = img_arr.shape[:2]
    is_u8 = (img_arr.dtype == np.uint8)
    out = img_arr.astype(np.float32, copy=True)
    filled = (np.asarray(valid_mask) > 0.5)
    if filled.shape != (h, w):
        filled = cv2.resize(filled.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
    locked = filled.copy()
    if protect_mask is not None:
        pm = (np.asarray(protect_mask) > 0.5)
        if pm.shape != (h, w):
            pm = cv2.resize(pm.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
        locked |= pm

    offsets = [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)]
    weights = [1.0, 1.0, 1.0, 1.0, 0.707, 0.707, 0.707, 0.707]

    for _ in range(steps):
        cand = ~locked
        if not np.any(cand):
            break
        acc = np.zeros_like(out, dtype=np.float32)
        wsum = np.zeros((h, w), dtype=np.float32)
        for (dy, dx), wt in zip(offsets, weights):
            src_y0 = max(0, -dy); src_y1 = min(h, h - dy)
            src_x0 = max(0, -dx); src_x1 = min(w, w - dx)
            dst_y0 = max(0, dy);  dst_y1 = min(h, h + dy)
            dst_x0 = max(0, dx);  dst_x1 = min(w, w + dx)
            m = filled[src_y0:src_y1, src_x0:src_x1]
            if not np.any(m):
                continue
            mf = m.astype(np.float32) * wt
            acc[dst_y0:dst_y1, dst_x0:dst_x1] += out[src_y0:src_y1, src_x0:src_x1] * mf[:, :, None]
            wsum[dst_y0:dst_y1, dst_x0:dst_x1] += mf
        grow = cand & (wsum > 1e-6)
        if not np.any(grow):
            break
        out[grow] = acc[grow] / wsum[grow, None]
        filled[grow] = True
        locked[grow] = True

    if is_u8:
        return np.clip(np.rint(out), 0, 255).astype(np.uint8)
    return out


def _apply_tpdf_dither_u8(rgb_f32, seed=2026):
    """
    Deterministic Triangular-PDF sub-pixel dithering (+/- 0.5 LSB) before 8-bit quantization.
    Eliminates visible 8-bit gradient banding on smooth dark/emerald/noir airframe coats
    without adding noticeable grain or altering Alpha/normal channels.
    """
    arr = np.asarray(rgb_f32, dtype=np.float32)
    h, w = arr.shape[:2]
    rng = np.random.default_rng(seed)
    # Two independent uniform noises summed -> triangular PDF in [-0.5, +0.5] LSB
    noise = (rng.random((h, w, 1), dtype=np.float32) - rng.random((h, w, 1), dtype=np.float32)) * 0.5
    return np.clip(np.rint(arr * 255.0 + noise), 0.0, 255.0).astype(np.uint8)


def compute_fastener_relief_map(norm_png_path, target_size=None, slope_thresh=0.14):
    """
    Clean-room normal-map fastener/hinge/louver relief detector.
    Extracts high-frequency surface relief (rivet clusters, hinges, latches, vents) from unpacked
    *_n_normal.png using tangent-plane slope deviation + Sobel gradient magnitude.
    Returns float32 [0..1] relief density map at target_size (w, h).
    """
    if not norm_png_path or not os.path.isfile(norm_png_path):
        return None
    img = Image.open(norm_png_path).convert("RGB")
    if target_size is not None and img.size != tuple(target_size):
        img = img.resize(tuple(target_size), Image.Resampling.BILINEAR)
    arr = np.asarray(img, dtype=np.float32) / 255.0
    # Unpacked WT normal tangent components live in R/G centered around 0.5
    nx = (arr[:, :, 0] - 0.5) * 2.0
    ny = (arr[:, :, 1] - 0.5) * 2.0
    slope = np.sqrt(nx * nx + ny * ny)
    # High-frequency normal transition (catches recessed panel hinges, bolts, louvers)
    gx = cv2.Sobel(nx, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(ny, cv2.CV_32F, 0, 1, ksize=3)
    hf = np.sqrt(gx * gx + gy * gy) * 0.35
    relief = np.clip((np.maximum(slope, hf) - slope_thresh) / max(1e-4, 0.55 - slope_thresh), 0.0, 1.0)
    # Light morphological smoothing to form coherent avoidance footprints around fasteners
    relief = cv2.GaussianBlur(relief.astype(np.float32), (5, 5), 0)
    return np.clip(relief, 0.0, 1.0)


def audit_shared_island_conflicts(decal_masks, uv_conflict_mask, allow_conflict_ids=None, overlap_threshold=0.12):
    """
    Detect conflicting decal projections that write different artwork/offsets onto the same
    shared/stacked UV island pixels (uv_conflict_mask > 0.25).
    Decals explicitly opting into symmetric stacked painting via `allow_uv_conflict` are exempted.
    Returns a list of conflict records sorted by descending overlap ratio.
    """
    if uv_conflict_mask is None or not decal_masks:
        return []
    allow_set = set(allow_conflict_ids or ())
    conf_bin = np.asarray(uv_conflict_mask, dtype=np.float32) > 0.25
    if int(conf_bin.sum()) == 0:
        return []

    active = {}
    for did, m in decal_masks.items():
        if did in allow_set or m is None:
            continue
        m_arr = np.asarray(m, dtype=np.float32)
        if m_arr.shape != conf_bin.shape:
            m_arr = cv2.resize(m_arr, (conf_bin.shape[1], conf_bin.shape[0]), interpolation=cv2.INTER_NEAREST)
        hit = (m_arr > 0.25) & conf_bin
        cnt = int(hit.sum())
        if cnt >= 24:
            active[did] = (hit, cnt)

    ids = sorted(active.keys())
    conflicts = []
    for i in range(len(ids)):
        id_a = ids[i]
        hit_a, cnt_a = active[id_a]
        for j in range(i + 1, len(ids)):
            id_b = ids[j]
            hit_b, cnt_b = active[id_b]
            inter = int((hit_a & hit_b).sum())
            if inter < 24:
                continue
            ratio = inter / float(min(cnt_a, cnt_b))
            if ratio >= overlap_threshold:
                conflicts.append({
                    "decal_a": id_a,
                    "decal_b": id_b,
                    "shared_overlap_px": inter,
                    "overlap_ratio": round(ratio, 3),
                })
    conflicts.sort(key=lambda x: x["overlap_ratio"], reverse=True)
    return conflicts


def write_dx9_dds(
    rgb_or_bgra, out_path, is_bgra=False, vehicle_type="ground",
    alpha_val=None, alpha_mask=None, generate_mipmaps=True,
    dilate_px=0, uv_valid_mask=None, protect_mask=None, dither=True
):
    """
    输出战雷 100% 兼容的 128 字节经典 DX9 A8R8G8B8 未压缩 DDS（无 DX10 扩展头）。
    - ground 陆战载具 _c.dds 自动采用 alpha_val=0（100% 覆盖默认平铺迷彩）
    - air 空战载具 _c.dds / _a.dds 自动采用 alpha_val=255（完全不透明）
    - alpha_mask: 可选 2D uint8/float [0..1] 阵列，用于 net_* 铁丝网/伪装网/光学镜片保留原始镂空 Alpha！
    - dilate_px: 可选保护区感知 UV 岛边缘外扩像素数（如 Arachne 工作流推荐 3px），严格在 Mipmap 前执行。
    - dither: 默认 True，仅对 float32 Albedo 量化至 8-bit 前施加确定性 TPDF 亚像素抖动（±0.5 LSB），消除渐变暗部色带。
    - generate_mipmaps: 默认 True，逐级生成完整 DX9 Mipmap 链（dwFlags=0x2100F, caps1=0x401008），
      彻底消除远距与斜视角下细条纹、数码像素迷彩和文字的闪烁与摩尔纹。
    """
    if alpha_val is None:
        alpha_val = 0 if vehicle_type == "ground" else 255

    if dilate_px and uv_valid_mask is not None:
        rgb_or_bgra = dilate_uv_islands_safe(rgb_or_bgra, uv_valid_mask, px=dilate_px, protect_mask=protect_mask)

    if not is_bgra:
        h, w, _ = rgb_or_bgra.shape
        if dither and np.issubdtype(np.asarray(rgb_or_bgra).dtype, np.floating):
            u8 = _apply_tpdf_dither_u8(rgb_or_bgra)
        else:
            u8 = np.clip(rgb_or_bgra * 255.0, 0, 255).astype(np.uint8)
        bgra = np.empty((h, w, 4), dtype=np.uint8)
        bgra[:, :, 0] = u8[:, :, 2]
        bgra[:, :, 1] = u8[:, :, 1]
        bgra[:, :, 2] = u8[:, :, 0]
        if alpha_mask is not None:
            am = alpha_mask
            if am.shape[:2] != (h, w):
                am = cv2.resize(am.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
            bgra[:, :, 3] = np.clip(am * 255.0 if am.dtype != np.uint8 else am, 0, 255).astype(np.uint8)
        else:
            bgra[:, :, 3] = alpha_val
    else:
        bgra = rgb_or_bgra
        h, w, _ = bgra.shape

    mips = [bgra]
    if generate_mipmaps and max(w, h) > 1:
        cur = bgra
        cw, ch = w, h
        while cw > 1 or ch > 1:
            nw, nh = max(1, cw // 2), max(1, ch // 2)
            cur = cv2.resize(cur, (nw, nh), interpolation=cv2.INTER_AREA)
            mips.append(cur)
            cw, ch = nw, nh

    mip_count = len(mips)
    dwFlags = 0x1 | 0x2 | 0x4 | 0x8 | 0x1000 | 0x20000
    # Verified byte-exact against War Thunder A8R8G8B8 mipmapped skins (caps1 = 0x401008 when mip_count > 1)
    dwCaps1 = 0x401008 if mip_count > 1 else 0x1000
    header = b'DDS ' + struct.pack(
        '<7I11I8I5I',
        124, dwFlags, h, w, w * 4, 0, mip_count,
        *((0,) * 11),
        32, 0x41, 0, 32, 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000,
        dwCaps1, 0, 0, 0, 0
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(header)
        for m in mips:
            f.write(m.tobytes())
    print(f"WROTE DX9 DDS: {os.path.basename(out_path)} ({w}x{h}, mips={mip_count}, {os.path.getsize(out_path)//1024} KB)")


def build_normal_dds_from_preset(
    norm_png_path, mr_png_path, out_n_path, target_size,
    preset="gloss_porcelain",
    accent_mask=None, dark_mask=None, art_mask=None,
    metal_mask=None, hub_mask=None, rubber_mask=None, wood_mask=None,
    edge_mask=None, mech_preserve_mask=None, preserve_native_mask=None,
    flip_normal_y=False,
    panel_var_mask=None, dirt_mask=None, chip_mask=None, generate_mipmaps=True
):
    """
    基于 wt-unpack 导出的 *_n_normal.png 与 *_n_metal_rough.png，按声明式 PBR 预设无损重构 DX9 _n.dds。
    支持：
      - mech_preserve_mask: 空战起落架舱/尾喷口保护区平滑保留原版金属度与光滑度
      - preserve_native_mask: 声明式原生区域保护（在 Mipmap 生成前完整恢复原版光滑度、金属度与未平滑法线）
      - panel_var_mask: 分板光泽微起伏（[-1..+1]，复刻实机蒙皮板间反光差）
      - dirt_mask: 战地泥尘/烟熏区域局部压低光滑度 R 并将金属度 B 压为 0
      - chip_mask: 写实掉漆露钢区域局部拉升至裸金属（B=metal, R=metal）
    """
    p = get_pbr_preset(preset) if isinstance(preset, str) else preset
    tw, th = target_size
    n_rgb = np.array(Image.open(norm_png_path).convert('RGB').resize((tw, th), Image.Resampling.LANCZOS), dtype=np.uint8)
    mr_rgb = np.array(Image.open(mr_png_path).convert('RGB').resize((tw, th), Image.Resampling.LANCZOS), dtype=np.float32)

    orig_met = mr_rgb[:, :, 2]
    orig_sm = 255.0 - mr_rgb[:, :, 1]
    r_micro = (orig_sm - cv2.GaussianBlur(orig_sm, (0, 0), sigmaX=8)) * 0.10

    R = np.full((th, tw), p["base"][0], dtype=np.float32) + r_micro
    B = np.full((th, tw), p["base"][1], dtype=np.float32)

    def _apply(mask, rb):
        nonlocal R, B
        if mask is None:
            return
        m = np.clip(mask, 0.0, 1.0)
        R = R * (1.0 - m) + rb[0] * m
        B = B * (1.0 - m) + rb[1] * m

    _apply(dark_mask, p["dark"])
    _apply(accent_mask, p["accent"])
    _apply(art_mask, p["art"])

    # 原生裸金属件 + 倒角高光 + 自定义金属件 + 写实掉漆露钢
    bare = np.clip((orig_met - 180.0) / 35.0, 0.0, 1.0)
    m_all = bare
    if edge_mask is not None:
        m_all = np.clip(m_all + edge_mask * 0.45 * (1.0 - (art_mask if art_mask is not None else 0.0)), 0.0, 1.0)
    if chip_mask is not None:
        m_all = np.clip(np.maximum(m_all, chip_mask), 0.0, 1.0)
    if metal_mask is not None:
        m_all = np.clip(np.maximum(m_all, metal_mask), 0.0, 1.0)
    _apply(m_all, p["metal"])

    # 蒙皮分板光泽微起伏（复刻顶级史实/金属涂装 R_std=20..40 的自然质感）
    if panel_var_mask is not None:
        R = R + panel_var_mask * 18.0

    # 战地积灰/烟熏局部降低光滑度并抑制金属反光
    if dirt_mask is not None:
        dm = np.clip(dirt_mask, 0.0, 1.0)
        R = R * (1.0 - dm * 0.58) + 28.0 * (dm * 0.58)
        B = B * (1.0 - dm * 0.90)

    # 橡胶胎优先覆盖，随后叠加金属轮毂与镜面光环
    _apply(rubber_mask, p["rubber"])
    _apply(wood_mask, p["wood"])
    _apply(hub_mask, p["hub"])
    if metal_mask is not None and hub_mask is not None:
        _apply(np.clip(metal_mask * hub_mask, 0.0, 1.0), p["metal"])

    # 空战机械内腔/尾喷口保护区 + 声明式原生区域保护：在 Mipmap 生成前完整恢复原版光滑度、金属度与原版法线
    combined_preserve = None
    if mech_preserve_mask is not None and preserve_native_mask is not None:
        combined_preserve = np.clip(np.maximum(mech_preserve_mask, preserve_native_mask), 0.0, 1.0)
    elif mech_preserve_mask is not None:
        combined_preserve = np.clip(mech_preserve_mask, 0.0, 1.0)
    elif preserve_native_mask is not None:
        combined_preserve = np.clip(preserve_native_mask, 0.0, 1.0)

    if combined_preserve is not None:
        R = R * (1.0 - combined_preserve) + orig_sm * combined_preserve
        B = B * (1.0 - combined_preserve) + orig_met * combined_preserve

    ny_raw = (255 - n_rgb[:, :, 1]) if flip_normal_y else n_rgb[:, :, 1]
    nx_raw = n_rgb[:, :, 0]
    nx, ny = nx_raw, ny_raw
    norm_str = float(p.get("normal_strength", 1.0)) if isinstance(p, dict) else 1.0
    if norm_str < 0.99:
        # Preserve bold armor panel seams & rivets while smoothing tiny gritty paint-chip micro-noise under gloss clearcoats
        nx_f = cv2.bilateralFilter(nx_raw, d=5, sigmaColor=22, sigmaSpace=5).astype(np.float32)
        ny_f = cv2.bilateralFilter(ny_raw, d=5, sigmaColor=22, sigmaSpace=5).astype(np.float32)
        nx_s = np.clip(128.0 + (nx_f - 128.0) * norm_str, 0, 255)
        ny_s = np.clip(128.0 + (ny_f - 128.0) * norm_str, 0, 255)
        if combined_preserve is not None:
            nx = np.clip(nx_s * (1.0 - combined_preserve) + nx_raw.astype(np.float32) * combined_preserve, 0, 255).astype(np.uint8)
            ny = np.clip(ny_s * (1.0 - combined_preserve) + ny_raw.astype(np.float32) * combined_preserve, 0, 255).astype(np.uint8)
        else:
            nx = nx_s.astype(np.uint8)
            ny = ny_s.astype(np.uint8)
    bgra = np.empty((th, tw, 4), dtype=np.uint8)
    bgra[:, :, 0] = np.clip(B, 0, 248).astype(np.uint8)    # B = Metallic
    bgra[:, :, 1] = ny                                      # G = NormalY
    bgra[:, :, 2] = np.clip(R, 12, 248).astype(np.uint8)   # R = Smoothness
    bgra[:, :, 3] = nx                                      # A = NormalX
    write_dx9_dds(bgra, out_n_path, is_bgra=True, generate_mipmaps=generate_mipmaps)


def write_clean_aircraft_detail_overrides(skin_dir, size=512):
    """
    生成空战全局去划痕/去噪点覆写贴图（参考真实高端战机涂装规范）：
      - aircraft_normal_detail_n.dds / aircraft_normal_detail_lo_n.dds：纯净中性平坦法线，消除默认金属微划痕噪点
      - aircraft_metal_detail_c.dds：中性均匀微底，消除默认刮痕斑驳
    返回可直接传入 write_skin_blk(replace_pairs=...) 的映射列表。
    """
    os.makedirs(skin_dir, exist_ok=True)
    # Neutral flat tangent normal (Nx=128, Ny=128, R=128, B=255 or neutral 128)
    bgra_n = np.empty((size, size, 4), dtype=np.uint8)
    bgra_n[:, :, 0] = 128  # B
    bgra_n[:, :, 1] = 128  # G = Ny
    bgra_n[:, :, 2] = 128  # R
    bgra_n[:, :, 3] = 128  # A = Nx
    write_dx9_dds(bgra_n, os.path.join(skin_dir, "aircraft_normal_detail_n.dds"), is_bgra=True)

    # Neutral clean metal detail albedo (neutral grey 128, Alpha=255)
    rgb_m = np.full((size, size, 3), 128.0 / 255.0, dtype=np.float32)
    write_dx9_dds(rgb_m, os.path.join(skin_dir, "aircraft_metal_detail_c.dds"), vehicle_type="air")

    return [
        ("aircraft_normal_detail_n*", "aircraft_normal_detail_n.dds"),
        ("aircraft_normal_detail_lo_n*", "aircraft_normal_detail_n.dds"),
        ("aircraft_metal_detail_c*", "aircraft_metal_detail_c.dds"),
        ("aircraft_metal_scratch_detail_c*", "aircraft_metal_detail_c.dds"),
    ]


def generate_aircraft_afterburner_texture(
    skin_dir, accent_rgb=(90, 195, 255), trim_rgb=(240, 248, 255),
    mode="theme", size=1024, generate_mipmaps=True
):
    """
    生成战机自定义加力尾焰贴图（对照 WT Live C1/C2/C4/D1/D5 实测 4 行动画 UV 布局）：
      - mode="theme": 生成 4 帧马赫激波钻石尾焰（左半 x∈[0.01..0.52]）+ 径向喷口火焰环（右半 x≈0.86），
                      自动匹配整机 accent_stripe / trim_highlight 主题色并带白热等离子核。
      - mode="none" : 生成 4×4 全透明 no_jet_flame.dds（适配 F-86 / MiG-15 等早期无加力喷气机史实涂装）。
    返回可直接并入 write_skin_blk(replace_pairs=...) 的替换对列表。
    """
    os.makedirs(skin_dir, exist_ok=True)
    if str(mode).lower() == "none":
        bgra = np.zeros((4, 4, 4), dtype=np.uint8)
        bgra[:, :, 0:3] = 255
        out_p = os.path.join(skin_dir, "no_jet_flame.dds")
        write_dx9_dds(bgra, out_p, is_bgra=True, generate_mipmaps=generate_mipmaps)
        return [("jet_flame*", "no_jet_flame.dds"), ("jet_flame_diamonds*", "no_jet_flame.dds")]

    S = int(size)
    row_h = S // 4
    acc = np.array([c / 255.0 for c in accent_rgb], dtype=np.float32)
    # Boost saturation slightly so afterburner flame stays vivid against bright daytime sky
    acc_max = max(float(acc.max()), 1e-4)
    acc = np.clip(acc / acc_max, 0.0, 1.0)
    core = np.array([min(1.0, c / 255.0 * 0.45 + 0.58) for c in (trim_rgb or (255, 255, 255))], dtype=np.float32)

    canvas_rgb = np.zeros((S, S, 3), dtype=np.float32)
    canvas_a = np.zeros((S, S), dtype=np.float32)

    for row in range(4):
        y0, y1 = row * row_h, (row + 1) * row_h
        yy, xx = np.mgrid[0:row_h, 0:S].astype(np.float32)
        u = xx / float(S)
        v = (yy / float(row_h)) * 2.0 - 1.0  # [-1..1] centered on flame axis
        phase = row * 0.25

        # 1. Left plume: tapered Mach shock diamonds (u in [0.01..0.52])
        plume_t = np.clip((u - 0.01) / 0.50, 0.0, 1.0)
        in_plume = ((u >= 0.01) & (u <= 0.52)).astype(np.float32)
        half_w = 0.44 * (1.0 - 0.52 * plume_t) + 0.04
        rad_v = np.abs(v) / np.maximum(half_w, 0.02)
        radial_env = np.exp(-2.1 * rad_v * rad_v)
        # 5 crisp oscillating Mach shock diamonds along exhaust axis
        diamonds = 0.48 + 0.52 * np.power(np.clip(np.cos((plume_t * 5.2 - phase * 0.35) * np.pi), 0.0, 1.0), 1.5)
        taper = np.power(1.0 - plume_t, 0.85) * np.clip(plume_t / 0.03, 0.0, 1.0)
        plume_i = in_plume * radial_env * diamonds * taper * 1.15

        # 2. Mid-right small inner flame ring (u≈0.62, 1:1 circular since 1.0 in v = S/8 px -> du*8.0)
        du_m = (u - 0.62) * 8.0
        r_m = np.sqrt(du_m * du_m + v * v)
        mid_ring = np.exp(-((r_m - 0.22) / 0.09) ** 2) * 0.55

        # 3. Far-right circular nozzle afterburner cross-section (u≈0.86, exact 1:1 aspect circle inside u∈[0.74..0.98])
        du_c = (u - 0.86) * 8.0
        r_c = np.sqrt(du_c * du_c + v * v)
        ang = np.arctan2(v, du_c)
        petals = 0.88 + 0.12 * np.cos(18.0 * ang + row * 0.7) * np.cos(7.0 * ang - row * 0.5)
        outer_ring = np.exp(-((r_c - 0.64 * petals) / 0.13) ** 2)
        inner_core = np.exp(-(r_c / 0.42) ** 2) * (0.76 + 0.06 * row)
        nozzle_i = np.clip(outer_ring * 0.95 + inner_core * 0.85, 0.0, 1.0)

        intensity = np.clip(plume_i + mid_ring + nozzle_i, 0.0, 1.0)
        core_mix = np.clip(np.power(intensity, 2.2) + inner_core * 0.55, 0.0, 1.0)
        row_rgb = acc[None, None, :] * (1.0 - core_mix[:, :, None]) + core[None, None, :] * core_mix[:, :, None]
        canvas_rgb[y0:y1, :, :] = row_rgb * np.clip(intensity * 1.25, 0.0, 1.0)[:, :, None]
        canvas_a[y0:y1, :] = np.clip(intensity * 0.96, 0.0, 1.0)

    out_p = os.path.join(skin_dir, "jet_flame_diamonds.dds")
    write_dx9_dds(canvas_rgb, out_p, vehicle_type="air", alpha_mask=canvas_a, generate_mipmaps=generate_mipmaps)
    return [("jet_flame_diamonds*", "jet_flame_diamonds.dds"), ("jet_flame*", "jet_flame_diamonds.dds")]


# ======================== 同族衍生载具多 .blk 家族与 UV 兼容性映射表（P2-6 实测校验） ========================
# 每项: (unit_id, primary_prefix, uv_group, known_extra_slots)
# 同 uv_group 之间共享核心机身/车体/炮塔 UV，可直接生成 .blk 并自动补齐 known_extra_slots 或本地 template 检出的额外挂件槽；
# 跨 uv_group（如单座 F-15J vs 保形油箱双座 F-15E、经典 M1A2 vs 重构车体 M1A2 SEP3）会被自动标为 uv_incompatible 避免贴图错位！
VEHICLE_FAMILY_VARIANTS = {
    "f_15": [
        ("f_15a", "f_15a", "f15_single", []),
        ("f_15a_iaf", "f_15a_baz", "f15_single", []),
        ("f_15c_msip2", "f_15c_msip2", "f15_single", []),
        ("f_15c_baz_msip", "f_15c_baz_msip", "f15_single", []),
        ("f_15c_golden_eagle", "f_15c_golden_eagle", "f15_single", []),
        ("f_15j", "f_15j", "f15_single", []),
        ("f_15j_kai", "f_15j_kai", "f15_single", []),
        ("f_15e", "f_15e", "f15_strike_cft", []),
        ("f_15i_raam", "f_15i_raam", "f15_strike_cft", []),
        ("f_15ex", "f_15ex", "f15_strike_cft", []),
        ("f_15ia", "f_15ia", "f15_strike_cft", []),
    ],
    "f_4": [
        ("f-4c", "f_4c", "f4_short_nose", []),
        ("f-4j", "f_4j", "f4_short_nose", []),
        ("f-4s", "f_4s", "f4_short_nose", []),
        ("f-4e", "f_4e", "f4_long_nose", []),
        ("f-4e_iaf", "f_4e_iaf", "f4_long_nose", []),
        ("f-4e_kurnass_2000", "kurnass_2000", "f4_long_nose", []),
        ("f-4ej", "f_4ej", "f4_long_nose", []),
        ("f-4ej_adtw", "f_4ej_adtw", "f4_long_nose", []),
        ("f-4ej_kai", "f_4ej_kai", "f4_long_nose", []),
        ("f-4f", "f_4f", "f4_long_nose", []),
        ("f-4f_late", "f_4f_late", "f4_long_nose", []),
        ("f-4f_kws_lv", "f_4f_kws_lv", "f4_long_nose", []),
    ],
    "f_14": [
        ("f_14a_early", "f_14a_early", "f14_main", []),
        ("f_14a_iriaf", "f_14a_iriaf", "f14_main", []),
        ("f_14b", "f_14b", "f14_main", []),
        ("f_14d", "f_14d", "f14_main", []),
    ],
    "fa_18": [
        ("fa_18a", "fa_18a", "fa18_single", ["fa_18a_central_pylon"]),
        ("fa_18c_early", "fa_18c_early", "fa18_single", ["fa_18c_central_pylon"]),
        ("fa_18c_late", "fa_18c_late", "fa18_single", ["fa_18c_central_pylon"]),
        ("cf_188a_canada", "cf_188a_canada", "fa18_single", ["fa_18a_central_pylon"]),
        ("fa_18c_finland", "fa_18c_finland", "fa18_single", ["fa_18c_central_pylon"]),
        ("fa_18c_switzerland", "fa_18c_switzerland", "fa18_single", ["fa_18_late_wing_pylons", "fa_18c_central_pylon"]),
        ("fa_18c_late_switzerland", "fa_18c_late_switzerland", "fa18_single", ["fa_18_late_wing_pylons", "fa_18c_central_pylon"]),
        ("fa_18c_mlu_2_finland", "fa_18c_mlu_2_finland", "fa18_single", ["fa_18_late_wing_pylons", "fa_18c_central_pylon"]),
        ("fa_18d_late_malaysia", "fa_18d_late_malaysia", "fa18_twin", ["fa_18c_central_pylon"]),
    ],
    "mig_21": [
        ("mig-21_mf", "mig_21_mf", "mig21_mf_bis", []),
        ("mig-21_bis", "mig_21_bis", "mig21_mf_bis", []),
        ("mig-21_bis_sau", "mig_21_bis_sau", "mig21_mf_bis", []),
        ("mig-21_bis_lazur", "mig_21_bis_lazur", "mig21_mf_bis", []),
        ("mig-21_smt", "mig_21_smt", "mig21_smt_hump", []),
        ("mig-21_s", "mig_21_s", "mig21_early", []),
        ("mig-21_sps_k", "mig_21_sps_k", "mig21_early", []),
        ("j_7d", "j_7d", "mig21_mf_bis", []),
    ],
    "f_86": [
        ("f-86a-5", "f_86", "f86_main", []),
        ("f-86f-25", "f_86", "f86_main", []),
        ("f-86f-30_japan", "f_86", "f86_main", []),
        ("f-86f-2", "f_86", "f86_main", []),
        ("f-86_canadair_german", "f_86_canadair_ger", "f86_main", []),
    ],
    "leopard_2a4": [
        ("germ_leopard_2a4", "leopard_2a4", "leo2a4", []),
        ("germ_leopard_2a4_pzbtl_123", "leopard_2a4", "leo2a4", []),
        ("sw_strv_121", "leopard_2a4", "leo2a4", []),
        ("sw_leopard_2a4_fin", "leopard_2a4", "leo2a4", []),
        ("it_leopard_2a4", "leopard_2a4", "leo2a4", []),
    ],
    "abrams": [
        ("us_m1a1_abrams", "m1a1_abrams", "abrams_m1a1", []),
        ("us_m1a1_aim_abrams", "m1a1_abrams", "abrams_m1a1", []),
        ("us_m1a1_hc_abrams", "m1a1_abrams", "abrams_m1a1", []),
        ("us_m1a1_hc_usmc", "m1a1_abrams", "abrams_m1a1", []),
        ("us_m1a2_abrams", "m1a2_abrams", "abrams_m1a2_classic", []),
        ("us_m1a2_sep_abrams", "m1a2_abrams", "abrams_m1a2_classic", ["m1a2_sep", "m1a2_sep_add"]),
        ("us_m1a2_sep2_abrams", "m1a2_abrams", "abrams_m1a2_classic", ["m1a2_sep", "m1a2_sep2", "m1a2_sep_add"]),
        ("us_m1a2_sep2_abrams_trophy", "m1a2_sep3", "abrams_sep3_hull", ["m1a2_sep2_trophy"]),
        ("us_m1a2_sep3_abrams", "m1a2_sep3", "abrams_sep3_hull", []),
        ("uk_m1a2_sep3_abrams", "m1a2_sep3", "abrams_sep3_hull", []),
    ],
    "panther": [
        ("germ_pzkpfw_V_ausf_a_panther", "pzkpfw_v_ausf_a_panther", "panther_a", []),
        ("germ_pzkpfw_V_ausf_d_panther", "pzkpfw_v_ausf_d_panther", "panther_d", []),
        ("germ_pzkpfw_V_ausf_g_panther", "pzkpfw_v_ausf_g_panther", "panther_g", []),
    ],
    "t_72m1": [
        ("it_t_72m1", "t_72m1", "t72m1", []),
        ("germ_t_72m1", "t_72m1", "t72m1", []),
        ("sw_t_72m1", "t_72m1", "t72m1", []),
    ],
    "t_80ud": [
        ("ussr_t_80ud", "t_80ud", "t80ud", []),
        ("cn_t_80ud_478be", "t_80ud", "t80ud", ["t_80ud_478be"]),
    ],
}


def _collect_local_template_blks(unit_id, userskins_dir=None, template_dir=None):
    """Scan local UserSkins/template_<unit_id> (and sibling template_<variant> dirs) for real .blk slot definitions."""
    found = {}
    cand_dirs = []
    if template_dir and os.path.isdir(template_dir):
        cand_dirs.append(template_dir)
    if userskins_dir and os.path.isdir(userskins_dir):
        t_main = os.path.join(userskins_dir, f"template_{unit_id}")
        if os.path.isdir(t_main) and t_main not in cand_dirs:
            cand_dirs.append(t_main)
    for d in cand_dirs:
        for fn in sorted(os.listdir(d)):
            if fn.lower().endswith(".blk"):
                uid = os.path.splitext(fn)[0]
                found[uid.lower()] = (uid, parse_template_blk(os.path.join(d, fn)))
    return found


def classify_family_variant_compatibility(
    unit_id, base_slots=None, vehicle_type="ground",
    userskins_dir=None, template_dir=None, extra_units=None
):
    """
    P2-6 多衍生型号家族槽位与 UV 兼容性分类器：
      结合内置家族 UV 拓扑分组 + 本地 UserSkins/template_* 真实 .blk 槽位比对，
      将每个同家族衍生型号判定为 3 档：
        - direct_compatible : 核心 UV 与贴图槽完全一致，可直接复用同一套 .dds 生成兼容 .blk
        - addon_slot_gap    : 核心车身/炮塔/机身 UV 一致，但衍生型号多出独立挂件/外挂槽（如 t_80ud_478be / m1a2_sep），
                              输出 exact missing_slots 供自动补齐同色主题贴图
        - uv_incompatible   : 核心车身/炮塔/机身 UV 拓扑不同（如 M1A2 SEP3 重构车体 vs 经典 M1A2、F-15E 保形油箱 vs F-15J），
                              默认跳过避免产出错位糊图 .blk
    """
    ul = unit_id.lower()
    fam_name = None
    fam_members = []
    self_entry = None

    for fk, members in VEHICLE_FAMILY_VARIANTS.items():
        for m in members:
            if m[0].lower() == ul:
                fam_name = fk
                fam_members = list(members)
                self_entry = m
                break
        if fam_name:
            break

    local_blks = _collect_local_template_blks(unit_id, userskins_dir=userskins_dir, template_dir=template_dir)
    base_blk_info = local_blks.get(ul, (None, None))[1]

    # Resolve base armor/airframe slot set (normalized lowercase prefixes)
    base_core = set()
    if base_slots:
        for s in base_slots:
            base_core.add(re.sub(r'(_c|_a|__?n)\*?$', '', str(s).lower()))
    if base_blk_info:
        for p in (base_blk_info.get("ground_armor_prefixes") or []):
            base_core.add(p.lower())
        if base_blk_info.get("airframe_from_prefix"):
            base_core.add(base_blk_info["airframe_from_prefix"].lower())

    # Merge any extra sibling .blks found in template_<unit_id> or explicit extra_units
    seen_u = {ul}
    candidates = []
    self_uv_grp = self_entry[2] if self_entry else None
    self_pref = self_entry[1] if self_entry else None

    for m in fam_members:
        if m[0].lower() not in seen_u:
            candidates.append(m)
            seen_u.add(m[0].lower())
    for k_low, (uid, binfo) in local_blks.items():
        if k_low not in seen_u:
            pref = binfo.get("airframe_from_prefix") or (binfo["ground_armor_prefixes"][0] if binfo.get("ground_armor_prefixes") else uid)
            candidates.append((uid, pref, self_uv_grp, []))
            seen_u.add(k_low)
    for eu in (extra_units or []):
        if eu.lower() not in seen_u:
            candidates.append((eu, eu.replace("-", "_"), self_uv_grp, []))
            seen_u.add(eu.lower())

    # Also check sibling template_<cand_unit> dirs in userskins_dir
    if userskins_dir and os.path.isdir(userskins_dir):
        for cand_u, _, _, _ in candidates:
            if cand_u.lower() not in local_blks:
                sib_blk = os.path.join(userskins_dir, f"template_{cand_u}", f"{cand_u}.blk")
                if os.path.isfile(sib_blk):
                    local_blks[cand_u.lower()] = (cand_u, parse_template_blk(sib_blk))

    classified = []
    for var_unit, var_pref, var_uv_grp, known_extra in candidates:
        vl = var_unit.lower()
        sib_info = local_blks.get(vl, (None, None))[1]
        reasons = []
        missing_slots = list(known_extra or [])

        # 1. Static UV group check
        if self_uv_grp and var_uv_grp and self_uv_grp != var_uv_grp:
            classified.append({
                "unit_id": var_unit,
                "primary_prefix": var_pref,
                "status": "uv_incompatible",
                "uv_group": var_uv_grp,
                "missing_slots": [],
                "reason": f"UV topology mismatch ({self_uv_grp} vs {var_uv_grp})",
            })
            continue

        # 2. Live local template .blk comparison when available
        uv_bad = False
        if sib_info and base_core:
            if vehicle_type == "ground":
                sib_arm = [p.lower() for p in (sib_info.get("ground_armor_prefixes") or [])]
                # Check if core body or turret prefix switched to an unrelated hull/turret family (e.g. m1a2_sep3_body)
                for sp in sib_arm:
                    if sp in base_core:
                        continue
                    if any(sp.endswith(k) for k in ("_body", "_hull", "_turret")) and not any(
                        bp.endswith(sp.split("_")[-1]) and bp == sp for bp in base_core
                    ):
                        # Different hull or turret mesh UV!
                        uv_bad = True
                        reasons.append(f"different core mesh slot '{sp}' not in base {sorted(base_core)}")
                    else:
                        if sp not in [m.lower() for m in missing_slots]:
                            missing_slots.append(sp)
            else:
                # Air: check pylon/store gaps while airframe prefix simply renames
                base_stores = set(p.lower() for p in (base_blk_info.get("store_prefixes") or [])) if base_blk_info else set()
                for st in (sib_info.get("store_prefixes") or []):
                    stl = st.lower()
                    if any(k in stl for k in ("pylon", "fuel_tank", "drop_tank")) and base_stores and stl not in base_stores:
                        if stl not in [m.lower() for m in missing_slots]:
                            missing_slots.append(st)

        if uv_bad:
            classified.append({
                "unit_id": var_unit,
                "primary_prefix": var_pref,
                "status": "uv_incompatible",
                "uv_group": var_uv_grp,
                "missing_slots": [],
                "reason": "; ".join(reasons),
            })
        elif missing_slots:
            classified.append({
                "unit_id": var_unit,
                "primary_prefix": var_pref,
                "status": "addon_slot_gap",
                "uv_group": var_uv_grp,
                "missing_slots": missing_slots,
                "reason": f"core UV compatible; extra variant slots to fill: {', '.join(missing_slots)}",
            })
        else:
            classified.append({
                "unit_id": var_unit,
                "primary_prefix": var_pref,
                "status": "direct_compatible",
                "uv_group": var_uv_grp,
                "missing_slots": [],
                "reason": "core UV & slots compatible",
            })

    return {
        "unit_id": unit_id,
        "family": fam_name,
        "uv_group": self_uv_grp,
        "base_primary_prefix": self_pref,
        "direct_compatible": [c for c in classified if c["status"] == "direct_compatible"],
        "addon_slot_gap": [c for c in classified if c["status"] == "addon_slot_gap"],
        "uv_incompatible": [c for c in classified if c["status"] == "uv_incompatible"],
        "all_variants": classified,
    }


def generate_variant_gap_textures(
    skin_dir, missing_slots, base_rgb, accent_rgb=None,
    pbr_preset="gloss_porcelain", vehicle_type="ground", generate_mipmaps=True
):
    """
    为 `addon_slot_gap` 衍生型号独有的附加装甲/外挂槽（如 t_80ud_478be、m1a2_sep、fa_18_late_wing_pylons）
    生成协调的主题底色 .dds 与共用干净 _n.dds，防止衍生型号切入涂装时露出原版军绿/灰白补丁。
    """
    if not missing_slots:
        return []
    os.makedirs(skin_dir, exist_ok=True)
    p = get_pbr_preset(pbr_preset) if isinstance(pbr_preset, str) else pbr_preset

    n_name = "variant_addon_clean_n.dds"
    n_path = os.path.join(skin_dir, n_name)
    if not os.path.isfile(n_path):
        bgra_n = np.empty((256, 256, 4), dtype=np.uint8)
        bgra_n[:, :, 0] = int(np.clip(p["base"][1], 0, 240))
        bgra_n[:, :, 1] = 128
        bgra_n[:, :, 2] = int(np.clip(p["base"][0], 20, 240))
        bgra_n[:, :, 3] = 128
        write_dx9_dds(bgra_n, n_path, is_bgra=True, generate_mipmaps=generate_mipmaps)

    br = np.array([c / 255.0 for c in base_rgb], dtype=np.float32)
    ar = np.array([c / 255.0 for c in (accent_rgb or base_rgb)], dtype=np.float32)
    pairs = []
    for raw_slot in missing_slots:
        pref = re.sub(r'(_c|_a|__?n)\*?$', '', str(raw_slot).strip(), flags=re.IGNORECASE)
        out_c = f"{pref}_c.dds"
        out_c_p = os.path.join(skin_dir, out_c)
        if not os.path.isfile(out_c_p):
            arr = np.broadcast_to(br[None, None, :], (512, 512, 3)).copy()
            # Subtle accent accentuation stripe on drop tanks / fuel pods
            if any(k in pref.lower() for k in ("fuel_tank", "drop_tank")):
                arr[224:288, :, :] = ar
            write_dx9_dds(arr, out_c_p, vehicle_type=vehicle_type, generate_mipmaps=generate_mipmaps)
        pairs.append((f"{pref}_c*", out_c))
        pairs.append((f"{pref}_n*", n_name))
    return pairs


def build_family_variant_blks(
    unit_id, base_pairs, primary_prefix, extra_units=None,
    vehicle_type="ground", userskins_dir=None, template_dir=None,
    skin_dir=None, base_rgb=None, accent_rgb=None, pbr_preset="gloss_porcelain",
    generate_mipmaps=True, return_report=False
):
    """
    P2-6 升级版同族衍生型号 .blk 生成器：
      - 自动按 classify_family_variant_compatibility() 跳过 `uv_incompatible` 型号（杜绝跨拓扑糊图）
      - 对 `direct_compatible` 直接改写主贴图前缀生成兼容 .blk
      - 对 `addon_slot_gap` 在提供 skin_dir & base_rgb 时自动生成协调主题补齐贴图并写入对应 .blk
    """
    base_slots = [frm for frm, _ in (base_pairs or [])]
    compat = classify_family_variant_compatibility(
        unit_id, base_slots=base_slots, vehicle_type=vehicle_type,
        userskins_dir=userskins_dir, template_dir=template_dir, extra_units=extra_units,
    )

    out = {}
    eff_primary = compat.get("base_primary_prefix") or primary_prefix
    if not eff_primary:
        return (out, compat) if return_report else out

    # Ensure eff_primary actually matches at least one base_pair; otherwise fall back to passed primary_prefix
    if primary_prefix and not any(
        frm.lower().startswith(eff_primary.lower() + "_") or frm.lower().startswith(eff_primary.lower() + "*")
        for frm, _ in (base_pairs or [])
    ):
        eff_primary = primary_prefix

    pp_low = eff_primary.lower()
    eligible = compat["direct_compatible"] + compat["addon_slot_gap"]

    for item in eligible:
        var_unit = item["unit_id"]
        var_pref = item["primary_prefix"]
        var_pairs = []
        existing_from = set()
        for frm, to in base_pairs:
            fl = frm.lower()
            if fl.startswith(pp_low + "_") or fl.startswith(pp_low + "*"):
                new_frm = var_pref + frm[len(eff_primary):]
                var_pairs.append((new_frm, to))
                existing_from.add(new_frm.lower())
            else:
                var_pairs.append((frm, to))
                existing_from.add(fl)

        # Auto-fill variant-only extra addon/store slots when skin_dir & base_rgb are available
        if item["missing_slots"] and skin_dir and base_rgb is not None:
            gap_pairs = generate_variant_gap_textures(
                skin_dir, item["missing_slots"],
                base_rgb=base_rgb, accent_rgb=accent_rgb,
                pbr_preset=pbr_preset, vehicle_type=vehicle_type,
                generate_mipmaps=generate_mipmaps,
            )
            for gf, gt in gap_pairs:
                if gf.lower() not in existing_from:
                    var_pairs.append((gf, gt))
                    existing_from.add(gf.lower())

        out[var_unit] = var_pairs

    return (out, compat) if return_report else out


def generate_aircraft_store_textures(
    skin_dir, store_prefixes, base_rgb, accent_rgb=None,
    pbr_preset="air_itasha_silk", tex_size=(1024, 512)
):
    """
    为战机外挂物（挂架 pylon、副油箱 drop_tank、吊舱 pod、发射架 launcher、导弹 missile）
    一键生成与整机色板协调的纯净 _c.dds 与共用干净 _n.dds，杜绝机腹挂满突兀原版灰白挂载。
    返回可直接并入 write_skin_blk(replace_pairs=...) 的替换列表。
    """
    os.makedirs(skin_dir, exist_ok=True)
    p = get_pbr_preset(pbr_preset) if isinstance(pbr_preset, str) else pbr_preset
    tw, th = tex_size

    # Shared clean flat-normal _n.dds for uniform stores
    bgra_n = np.empty((512, 512, 4), dtype=np.uint8)
    bgra_n[:, :, 0] = int(np.clip(p["base"][1], 0, 240))    # Metallic
    bgra_n[:, :, 1] = 128                                    # Ny
    bgra_n[:, :, 2] = int(np.clip(p["base"][0], 20, 240))   # Smoothness
    bgra_n[:, :, 3] = 128                                    # Nx
    shared_n_name = "air_stores_clean_n.dds"
    write_dx9_dds(bgra_n, os.path.join(skin_dir, shared_n_name), is_bgra=True)

    br = np.array([c / 255.0 for c in base_rgb], dtype=np.float32)
    ar = np.array([c / 255.0 for c in (accent_rgb or base_rgb)], dtype=np.float32)

    pairs = []
    for raw_pref in store_prefixes:
        pref = raw_pref.rstrip("*").removesuffix("_c").removesuffix("_a")
        kl = pref.lower()
        # Drop tanks & pods get a crisp subtle accent band; pylons stay sleek solid base coat
        arr = np.broadcast_to(br[None, None, :], (th, tw, 3)).copy()
        if any(k in kl for k in ("drop_tank", "pod", "missile")):
            y0, y1 = int(th * 0.44), int(th * 0.56)
            arr[y0:y1, :, :] = ar
        out_c = f"{pref}_c.dds"
        write_dx9_dds(arr, os.path.join(skin_dir, out_c), vehicle_type="air")
        pairs.append((f"{pref}_c*", out_c))
        pairs.append((f"{pref}_n*", shared_n_name))
    return pairs


def generate_ground_accessory_textures(
    skin_dir, accessory_prefixes, base_rgb, dark_rgb, metal_rgb=(176, 184, 194),
    pbr_preset="gloss_porcelain", camo_tile_slots=None
):
    """
    专为现代复杂陆战主战坦克打造（参照 M1A2 SEP/SEP2 Trophy/SEP3、M1A1 HC、OF-40 等多挂件实测样本）：
      - 随车帆布挂包（bag_* / bag_roll_*）：自动配深色骨架哑光帆布（R=42, B=2），避免反光塑料感
      - 弹药箱 / 水桶 / 油桶 / 机枪座（ammo_box / water_barrel / gas_jerrycan / mg_mount）：按整车主题漆面烤漆
      - 车顶机枪 / 炮膛（mg_browning / mg_m240 / smooth_barrel）：枪铁精钢质感（保留高金属）
      - 物理履带（phys_track / attch_*_track）：纯哑光深钢履带
      - 国家默认平铺迷彩兜底槽（camo_tile_slots，如 us_camo_olive* / it_camo_olive_green*）：
        输出 256x256 整车主题底色平铺图，防止未展开小零件露出原版军绿！
    注意：自动跳过 net_*（镂空铁丝网/伪装网）与 optic_glass*（光学玻璃），避免破坏其原始 Alpha 镂空通道。
    返回可直接传入 write_skin_blk(replace_pairs=...) 的映射列表。
    """
    os.makedirs(skin_dir, exist_ok=True)
    p = get_pbr_preset(pbr_preset) if isinstance(pbr_preset, str) else pbr_preset

    def _make_clean_n(fname, r_val, b_val):
        bgra_n = np.empty((256, 256, 4), dtype=np.uint8)
        bgra_n[:, :, 0] = int(np.clip(b_val, 0, 245))
        bgra_n[:, :, 1] = 128
        bgra_n[:, :, 2] = int(np.clip(r_val, 16, 245))
        bgra_n[:, :, 3] = 128
        write_dx9_dds(bgra_n, os.path.join(skin_dir, fname), is_bgra=True)

    _make_clean_n("acc_fabric_n.dds", p["rubber"][0], p["rubber"][1])
    _make_clean_n("acc_paint_n.dds", p["base"][0], p["base"][1])
    _make_clean_n("acc_gunmetal_n.dds", 148, 212)

    pairs = []
    skip_alpha_kw = ("net_", "optic_glass", "glass")

    for raw_pref in (accessory_prefixes or []):
        pref = re.sub(r'(_c|__?n)\*$', '', raw_pref.strip(), flags=re.IGNORECASE)
        pref = re.sub(r'(_c|__?n)\.(dds|tga|png)$', '', pref, flags=re.IGNORECASE).rstrip('*')
        kl = pref.lower()
        if any(sk in kl for sk in skip_alpha_kw):
            continue
        if any(k in kl for k in ("bag_", "bag_roll", "tarp", "canvas")):
            col = np.array([c / 255.0 for c in dark_rgb], dtype=np.float32) * 0.85
            n_file = "acc_fabric_n.dds"
            sz = (512, 512)
        elif any(k in kl for k in ("track",)):
            col = np.array([0.16, 0.17, 0.19], dtype=np.float32)
            n_file = "acc_fabric_n.dds"
            sz = (512, 512)
        elif any(k in kl for k in ("mg_", "smooth_barrel")):
            col = np.array([c / 255.0 for c in metal_rgb], dtype=np.float32) * 0.45
            n_file = "acc_gunmetal_n.dds"
            sz = (512, 512)
        else:
            # ammo_box, water_barrel, gas_jerrycan, mg_mount, etc.
            col = np.array([c / 255.0 for c in base_rgb], dtype=np.float32)
            n_file = "acc_paint_n.dds"
            sz = (512, 256)

        arr = np.broadcast_to(col[None, None, :], (sz[1], sz[0], 3)).copy()
        out_c = f"{pref}_c.dds"
        write_dx9_dds(arr, os.path.join(skin_dir, out_c), vehicle_type="ground")
        pairs.append((f"{pref}_c*", out_c))
        pairs.append((f"{pref}_n*", n_file))

    if camo_tile_slots:
        tile_col = np.array([c / 255.0 for c in base_rgb], dtype=np.float32)
        tile_arr = np.broadcast_to(tile_col[None, None, :], (256, 256, 3)).copy()
        tile_name = "ground_camo_tile_fallback.dds"
        write_dx9_dds(tile_arr, os.path.join(skin_dir, tile_name), vehicle_type="ground", alpha_val=255)
        for slot in camo_tile_slots:
            frm = slot if slot.endswith("*") else f"{slot}*"
            pairs.append((frm, tile_name))

    return pairs


def parse_template_blk(blk_path):
    """
    解析 War Thunder 官方或社区 .blk（同时兼容 replace_tex{} 与 set_tex{}），
    精准提取：
      - 空战：机身主贴图槽（含真实后缀 _c 或 _a）、挂载/副油箱/导弹槽、全局细节槽与战损槽
      - 陆战：核心装甲槽（body/turret/gun/add/trophy/sep/era/blade）、随车挂件槽（bag/ammo_box/barrel/mg/track）、
              镂空敏感槽（net_*/optic_glass*）及国家平铺迷彩兜底槽（*_camo_*）
    """
    txt = open(blk_path, "r", encoding="utf-8-sig", errors="ignore").read()
    blocks = re.findall(r'(replace_tex|set_tex)\s*\{([^}]*)\}', txt, flags=re.IGNORECASE | re.DOTALL)
    entries = []
    seen_entry = set()
    for btype, blk in blocks:
        m_from = re.search(r'from:t\s*=\s*"([^"]+)"', blk)
        m_to = re.search(r'to:t\s*=\s*"([^"]+)"', blk)
        m_param = re.search(r'param:t\s*=\s*"([^"]+)"', blk)
        if m_from and m_to:
            key = (btype.lower(), m_from.group(1), m_to.group(1))
            if key in seen_entry:
                continue
            seen_entry.add(key)
            entries.append({
                "block_type": btype.lower(),
                "from": m_from.group(1),
                "to": m_to.group(1),
                "param": m_param.group(1) if m_param else None,
            })

    airframe_albedo = None
    airframe_normal = None
    store_prefixes = []
    detail_slots = []
    dmg_slots = []
    ground_armor_prefixes = []
    ground_accessory_prefixes = []
    alpha_sensitive_prefixes = []
    camo_tile_slots = []

    seen_stores, seen_armor, seen_acc, seen_alpha, seen_camo = set(), set(), set(), set(), set()

    store_kw = ("pylon", "drop_tank", "launcher", "adapter", "missile", "pod", "aim_", "aam", "agm_", "bomb", "rocket")
    detail_kw = ("aircraft_normal_detail", "aircraft_metal_detail", "aircraft_metal_scratch", "jet_flame")
    acc_kw = ("bag_", "bag_roll", "water_barrel", "gas_jerrycan", "ammo_box", "mg_",
              "phys_track", "_track", "attch_", "smooth_barrel")
    alpha_kw = ("net_", "optic_glass", "glass")
    camo_kw = ("_camo_",)

    for e in entries:
        fr = e["from"]
        fl = fr.lower()
        if any(k in fl for k in detail_kw):
            detail_slots.append(e)
            continue
        if "_dmg" in fl:
            dmg_slots.append(e)
            continue
        if any(k in fl for k in camo_kw):
            if fr not in seen_camo:
                seen_camo.add(fr)
                camo_tile_slots.append(fr)
            continue
        if any(k in fl for k in alpha_kw):
            base = re.sub(r'(_c|_a|_n)\*?$', '', fr, flags=re.IGNORECASE)
            if base not in seen_alpha:
                seen_alpha.add(base)
                alpha_sensitive_prefixes.append(base)
            continue
        if any(k in fl for k in store_kw):
            base = re.sub(r'(_c|_a|_n)\*?$', '', fr, flags=re.IGNORECASE)
            if base not in seen_stores:
                seen_stores.add(base)
                store_prefixes.append(base)
            continue
        if any(k in fl for k in acc_kw):
            base = re.sub(r'(_c|__?n)\*?$', '', fr, flags=re.IGNORECASE).rstrip('*')
            if base not in seen_acc:
                seen_acc.add(base)
                ground_accessory_prefixes.append(base)
            continue

        # Armor / Airframe primary slots
        base = re.sub(r'(_c|_a|__?n)\*?$', '', fr, flags=re.IGNORECASE)
        if base and base not in seen_armor:
            seen_armor.add(base)
            ground_armor_prefixes.append(base)

        if re.search(r'_c\*?$', fl) or re.search(r'_a\*?$', fl):
            if airframe_albedo is None:
                airframe_albedo = e
        elif re.search(r'_n\*?$', fl):
            if airframe_normal is None:
                airframe_normal = e

    albedo_suffix = "c"
    airframe_from_prefix = None
    if airframe_albedo:
        m = re.match(r'^(.+)_([ca])\*?$', airframe_albedo["from"], flags=re.IGNORECASE)
        if m:
            airframe_from_prefix = m.group(1)
            albedo_suffix = m.group(2).lower()

    normal_from_prefix = None
    if airframe_normal:
        m = re.match(r'^(.+)_n\*?$', airframe_normal["from"], flags=re.IGNORECASE)
        if m:
            normal_from_prefix = m.group(1)

    return {
        "blk_path": str(blk_path),
        "airframe_from_prefix": airframe_from_prefix,
        "normal_from_prefix": normal_from_prefix or airframe_from_prefix,
        "albedo_suffix": albedo_suffix,
        "uses_camo_param": any(e["param"] == "camo_skin_tex" for e in entries),
        "uses_set_tex": any(e["block_type"] == "set_tex" for e in entries),
        "ground_armor_prefixes": ground_armor_prefixes,
        "ground_accessory_prefixes": ground_accessory_prefixes,
        "alpha_sensitive_prefixes": alpha_sensitive_prefixes,
        "camo_tile_slots": camo_tile_slots,
        "store_prefixes": store_prefixes,
        "detail_slots": detail_slots,
        "dmg_slots": dmg_slots,
        "all_entries": entries,
    }


def write_skin_blk(
    skin_dir, unit_id, tex_prefixes=None, vehicle_type="ground",
    include_dmg=False, albedo_suffix="auto",
    replace_pairs=None, clean_air_detail=False,
    use_camo_param=False, block_type="replace_tex", extra_unit_blks=None
):
    """
    自动生成 <unit_id>.blk（及可选多衍生型号 .blk）：
      - ground: 替换每个前缀的 _c* 与 _n*，支持 replace_tex / set_tex / both（部分现代坦克如 M1A2 SEP3 使用 set_tex + camo_skin_tex）
      - air:    默认现代战机采用 _c* + _n*，兼容早期飞机指定 albedo_suffix="a"；可选附加 _dmg、外挂物映射与去划痕覆写。
      - block_type: "replace_tex" (默认) | "set_tex" | "both"（同时写入 set_tex + replace_tex 双保险）
    """
    os.makedirs(skin_dir, exist_ok=True)
    suf = ("c" if albedo_suffix == "auto" else albedo_suffix.lower())
    all_pairs = []

    for p in (tex_prefixes or []):
        if vehicle_type == "air":
            all_pairs.append((f"{p}_{suf}*", f"{p}_{suf}.dds"))
            all_pairs.append((f"{p}_n*", f"{p}_n.dds"))
            if include_dmg:
                all_pairs.append((f"{p}_{suf}_dmg*", f"{p}_{suf}_dmg.dds"))
                all_pairs.append((f"{p}_n_dmg*", f"{p}_n_dmg.dds"))
        else:
            all_pairs.append((f"{p}_c*", f"{p}_c.dds"))
            all_pairs.append((f"{p}_n*", f"{p}_n.dds"))

    if replace_pairs:
        all_pairs.extend(replace_pairs)

    if vehicle_type == "air" and clean_air_detail:
        detail_pairs = write_clean_aircraft_detail_overrides(skin_dir)
        existing_from = {f for f, _ in all_pairs}
        for df, dt in detail_pairs:
            if df not in existing_from:
                all_pairs.append((df, dt))

    def _emit_blk(target_unit_id, pairs_list):
        lines = ['name:t="user"', '']
        for frm, to in pairs_list:
            is_camo_tile = ("_camo_" in frm.lower())
            is_n_tex = bool(re.search(r'_n\*?$', frm.lower()))
            btypes = ["replace_tex"]
            if block_type == "set_tex" and not is_camo_tile and not is_n_tex:
                btypes = ["set_tex"]
            elif block_type == "both" and not is_camo_tile and not is_n_tex:
                btypes = ["set_tex", "replace_tex"]
            for bt in btypes:
                lines.append(f'{bt}{{')
                lines.append(f'  from:t="{frm}"')
                lines.append(f'  to:t="{to}"')
                if use_camo_param and not is_camo_tile and not any(k in frm.lower() for k in ("detail", "flame", "pylon", "missile", "drop_tank")):
                    lines.append('  param:t="camo_skin_tex"')
                lines.append('}')
                lines.append('')
        out_blk = os.path.join(skin_dir, f"{target_unit_id}.blk")
        with open(out_blk, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        print(f"WROTE BLK: {out_blk} ({len(pairs_list)} entries, block_type={block_type})")

    _emit_blk(unit_id, all_pairs)

    if extra_unit_blks:
        for var_id, var_pairs in extra_unit_blks.items():
            _emit_blk(var_id, var_pairs)


def merge_skin_blk_entries(blk_path, replace_pairs, block_type="replace_tex"):
    """
    安全增量合并/更新已有战机或载具 <unit_id>.blk 中的贴图替换块（用于为已有涂装补做配套导弹/副油箱/吊舱）：
      - 保留原有全部机身/挂架/去划痕条目不动
      - 若某 from:t 槽位已存在则原地更新其 to:t（不产生重复块）
      - 若为新槽位则整齐追加至文件末尾
    """
    os.makedirs(os.path.dirname(os.path.abspath(blk_path)), exist_ok=True)
    if os.path.isfile(blk_path):
        txt = open(blk_path, "r", encoding="utf-8-sig", errors="ignore").read()
    else:
        txt = 'name:t="user"\n'

    added = 0
    updated = 0
    for frm, to in (replace_pairs or []):
        pat = re.compile(
            r'((?:replace_tex|set_tex)\s*\{[^}]*from:t\s*=\s*"' + re.escape(frm) + r'"[^}]*to:t\s*=\s*")([^"]+)(")',
            flags=re.IGNORECASE | re.DOTALL,
        )
        if pat.search(txt):
            txt = pat.sub(lambda m: m.group(1) + to + m.group(3), txt, count=1)
            updated += 1
        else:
            if not txt.endswith("\n"):
                txt += "\n"
            txt += f'\n{block_type}{{\n  from:t="{frm}"\n  to:t="{to}"\n}}\n'
            added += 1

    with open(blk_path, "w", encoding="utf-8") as f:
        f.write(txt)
    print(f"MERGED BLK: {blk_path} (added={added}, updated={updated})")


# ======================== P1-4: 橙色共享像素冲突诊断图 ========================
def build_uv_conflict_diagnostic_map(
    base_rgb, uv_conflict_mask=None, lfull_mask=None, rfull_mask=None,
    preserve_mask=None, out_path=None, max_dim=1024
):
    """
    生成直观的 UV 共享像素冲突与原生保护诊断图：
      - 暗化底图（55%）作为 UV 方位参考
      - 橙色 (255, 136, 0) : 多零件复用 UV 冲突区（uv_conflict，如复用负重轮/ERA/散热栅格）
      - 青色 (0, 210, 255) : 左右镜像共享 UV 区（lfull & rfull）
      - 洋红 (255, 48, 196): 同时命中多零件复用与左右镜像的高危重叠区
      - 翠绿 (40, 224, 128): 声明式 preserve_native_regions 原生纹理保护区
    返回统计字典（含各区占比与输出路径）。
    """
    h0, w0 = base_rgb.shape[:2]
    scale = min(1.0, float(max_dim) / max(1, max(w0, h0)))
    tw, th = max(64, int(round(w0 * scale))), max(64, int(round(h0 * scale)))

    vis = cv2.resize(np.clip(base_rgb, 0.0, 1.0), (tw, th), interpolation=cv2.INTER_AREA) * 0.55

    def _rs(m):
        if m is None:
            return np.zeros((th, tw), dtype=np.bool_)
        arr = cv2.resize(m.astype(np.float32), (tw, th), interpolation=cv2.INTER_AREA)
        return arr > 0.18

    c_conf = _rs(uv_conflict_mask)
    c_lr = (_rs(lfull_mask) & _rs(rfull_mask)) if (lfull_mask is not None and rfull_mask is not None) else np.zeros((th, tw), dtype=np.bool_)
    c_both = c_conf & c_lr
    c_conf_only = c_conf & (~c_lr)
    c_lr_only = c_lr & (~c_conf)
    c_pres = _rs(preserve_mask)

    def _tint(mask_b, rgb_u8, alpha=0.78):
        if not mask_b.any():
            return
        col = np.array(rgb_u8, dtype=np.float32) / 255.0
        vis[mask_b] = vis[mask_b] * (1.0 - alpha) + col * alpha

    _tint(c_conf_only, (255, 136, 0), 0.80)
    _tint(c_lr_only, (0, 210, 255), 0.72)
    _tint(c_both, (255, 48, 196), 0.85)
    _tint(c_pres, (40, 224, 128), 0.65)

    total_px = float(tw * th)
    stats = {
        "uv_conflict_pct": round(100.0 * int(c_conf.sum()) / total_px, 2),
        "lr_mirror_shared_pct": round(100.0 * int(c_lr.sum()) / total_px, 2),
        "both_overlap_pct": round(100.0 * int(c_both.sum()) / total_px, 2),
        "native_preserved_pct": round(100.0 * int(c_pres.sum()) / total_px, 2),
        "out_path": str(out_path) if out_path else None,
    }

    if out_path:
        banner_h = 34
        canvas = Image.new("RGB", (tw, th + banner_h), (18, 22, 30))
        img_vis = Image.fromarray(np.clip(vis * 255.0, 0, 255).astype(np.uint8), "RGB")
        canvas.paste(img_vis, (0, banner_h))
        draw = ImageDraw.Draw(canvas)
        legend = [
            ((255, 136, 0), f"UV Conflict {stats['uv_conflict_pct']}%"),
            ((0, 210, 255), f"L/R Shared {stats['lr_mirror_shared_pct']}%"),
            ((255, 48, 196), f"Both {stats['both_overlap_pct']}%"),
            ((40, 224, 128), f"Native Preserved {stats['native_preserved_pct']}%"),
        ]
        x_cur = 12
        for col_u8, txt in legend:
            draw.rectangle([x_cur, 9, x_cur + 14, 23], fill=col_u8, outline=(240, 240, 240))
            draw.text((x_cur + 20, 10), txt, fill=(235, 240, 248))
            x_cur += max(155, len(txt) * 7 + 34)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        canvas.save(str(out_path))
    return stats


# ======================== P1-3: 交付静态校验、回执与 WT Live 打包 ========================
def _inspect_dds_bytes(hdr, fsize, filename):
    """
    解析并校验 DDS 二进制文件头（支持从磁盘或 .zip 流中仅读取前 148 字节完成极速检验）。
    强制拒绝 DX10 扩展头，验证 2 的幂尺寸、A8R8G8B8 / DXT1-5 / ATI1-2 像素字节与 Mipmap 链完整性。
    """
    issues = []
    warnings = []
    if fsize < 128 or len(hdr) < 128:
        return {
            "ok": False, "file": filename, "format": "UNKNOWN",
            "width": 0, "height": 0, "mip_count": 0, "alpha_capable": False,
            "size_bytes": fsize, "issues": ["FILE_TOO_SMALL_LT_128B"], "warnings": [],
        }
    if hdr[:4] != b"DDS ":
        return {
            "ok": False, "file": filename, "format": "UNKNOWN",
            "width": 0, "height": 0, "mip_count": 0, "alpha_capable": False,
            "size_bytes": fsize, "issues": ["INVALID_DDS_MAGIC"], "warnings": [],
        }

    dwSize, dwFlags, height, width, pitch, depth, mip_count = struct.unpack_from("<7I", hdr, 4)
    pfSize, pfFlags, fourcc_bytes, rgb_bpp, r_mask, g_mask, b_mask, a_mask = struct.unpack_from("<2I4s5I", hdr, 76)
    dwCaps1 = struct.unpack_from("<I", hdr, 108)[0]
    fourcc = fourcc_bytes.decode("ascii", errors="ignore").strip("\x00 ")

    if dwSize != 124:
        issues.append(f"BAD_HEADER_SIZE:{dwSize}")
    if pfSize != 32:
        issues.append(f"BAD_PF_SIZE:{pfSize}")
    if (pfFlags & 0x4) and fourcc == "DX10":
        issues.append("FORBIDDEN_DX10_EXTENDED_HEADER")
    if width < 4 or height < 4 or (width & (width - 1)) != 0 or (height & (height - 1)) != 0:
        issues.append(f"NON_POWER_OF_TWO_DIM:{width}x{height}")

    mips_eff = max(1, mip_count)
    max_possible_mips = max(width, height).bit_length() if (width > 0 and height > 0) else 1
    if mips_eff > max_possible_mips:
        issues.append(f"EXCESSIVE_MIP_COUNT:{mips_eff}>{max_possible_mips}")
    elif mips_eff > 1 and mips_eff < max_possible_mips:
        warnings.append(f"INCOMPLETE_MIP_CHAIN:{mips_eff}/{max_possible_mips}")

    fmt = "UNKNOWN"
    alpha_capable = False
    if (pfFlags & 0x40) and rgb_bpp in (24, 32):
        alpha_capable = bool((pfFlags & 0x1) or a_mask)
        fmt = "DX9_A8R8G8B8" if (rgb_bpp == 32 and alpha_capable) else f"DX9_RGB{rgb_bpp}"
        bpp_bytes = rgb_bpp // 8
        exp_bytes = 128
        cw, ch = width, height
        for _ in range(mips_eff):
            exp_bytes += cw * ch * bpp_bytes
            cw, ch = max(1, cw // 2), max(1, ch // 2)
        if fsize != exp_bytes:
            issues.append(f"BYTE_LENGTH_MISMATCH:actual={fsize},expected={exp_bytes}")
        if mips_eff > 1 and (dwCaps1 & 0x401008) != 0x401008:
            issues.append(f"BAD_MIP_CAPS1:0x{dwCaps1:x}")
    elif pfFlags & 0x4:
        fmt = f"DX9_{fourcc}"
        block_bytes = {
            "DXT1": 8, "DXT2": 16, "DXT3": 16, "DXT4": 16, "DXT5": 16,
            "ATI1": 8, "ATI2": 16, "BC4U": 8, "BC4S": 8, "BC5U": 16, "BC5S": 16,
        }.get(fourcc)
        alpha_capable = fourcc in ("DXT2", "DXT3", "DXT4", "DXT5")
        if block_bytes is not None:
            exp_bytes = 128
            cw, ch = width, height
            for _ in range(mips_eff):
                exp_bytes += ((cw + 3) // 4) * ((ch + 3) // 4) * block_bytes
                cw, ch = max(1, cw // 2), max(1, ch // 2)
            if fsize < exp_bytes:
                issues.append(f"BYTE_LENGTH_TRUNCATED:actual={fsize},expected>={exp_bytes}")
        elif fourcc != "DX10":
            issues.append(f"UNSUPPORTED_FOURCC:{fourcc}")
    else:
        issues.append(f"UNSUPPORTED_PIXEL_FORMAT:flags=0x{pfFlags:x},bpp={rgb_bpp}")

    return {
        "ok": len(issues) == 0,
        "file": filename,
        "format": fmt,
        "width": width,
        "height": height,
        "mip_count": mips_eff,
        "alpha_capable": alpha_capable,
        "caps1_hex": f"0x{dwCaps1:x}",
        "size_bytes": fsize,
        "issues": issues,
        "warnings": warnings,
    }


def _inspect_tga_bytes(hdr, fsize, filename):
    """解析并校验 TGA (8/15/16/24/32-bit, 未压缩/RLE) 文件头与字节完整性。"""
    issues = []
    warnings = []
    if fsize < 18 or len(hdr) < 18:
        return {
            "ok": False, "file": filename, "format": "TGA",
            "width": 0, "height": 0, "mip_count": 1, "alpha_capable": False,
            "size_bytes": fsize, "issues": ["TGA_HEADER_TOO_SMALL"], "warnings": [],
        }
    id_len = hdr[0]
    img_type = hdr[2]
    cmap_len = struct.unpack_from("<H", hdr, 5)[0]
    cmap_depth = hdr[7]
    width, height, bpp = struct.unpack_from("<HHB", hdr, 12)
    if img_type not in (1, 2, 3, 9, 10, 11):
        issues.append(f"TGA_INVALID_TYPE:{img_type}")
    if width < 4 or height < 4:
        issues.append(f"TGA_INVALID_DIM:{width}x{height}")
    if bpp not in (8, 15, 16, 24, 32):
        issues.append(f"TGA_INVALID_BPP:{bpp}")
    pixel_offset = 18 + id_len + cmap_len * ((cmap_depth + 7) // 8)
    if pixel_offset >= fsize:
        issues.append("TGA_NO_PIXEL_DATA")
    elif img_type < 9 and not issues:
        exp_min = pixel_offset + width * height * ((bpp + 7) // 8)
        if fsize < exp_min:
            issues.append(f"TGA_PIXEL_DATA_TRUNCATED:actual={fsize},expected>={exp_min}")
    elif img_type >= 9:
        warnings.append("TGA_RLE_HEADER_ONLY_CHECKED")

    return {
        "ok": len(issues) == 0,
        "file": filename,
        "format": f"TGA{bpp}",
        "width": width,
        "height": height,
        "mip_count": 1,
        "alpha_capable": (bpp == 32),
        "size_bytes": fsize,
        "issues": issues,
        "warnings": warnings,
    }


def inspect_dds_header(dds_path):
    """
    解析并校验经典 DX9 DDS 二进制文件头（拒绝 DX10 扩展头，验证 2 的幂尺寸、A8R8G8B8 字节数与 Mipmap 链完整性）。
    """
    if not os.path.isfile(dds_path):
        return {"ok": False, "path": str(dds_path), "issues": ["FILE_MISSING"]}
    fsize = os.path.getsize(dds_path)
    with open(dds_path, "rb") as f:
        hdr = f.read(148)
    return _inspect_dds_bytes(hdr, fsize, os.path.basename(dds_path))


def inspect_tga_header(tga_path):
    """解析并校验 TGA 文件头。"""
    if not os.path.isfile(tga_path):
        return {"ok": False, "path": str(tga_path), "issues": ["FILE_MISSING"]}
    fsize = os.path.getsize(tga_path)
    with open(tga_path, "rb") as f:
        hdr = f.read(32)
    return _inspect_tga_bytes(hdr, fsize, os.path.basename(tga_path))


def _strip_blk_comments(text):
    """保留引号内字面量，安全剥离 .blk 中的 // 单行注释与 /* ... */ 块注释。"""
    pattern = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*.*?\*/', re.DOTALL)
    return pattern.sub(lambda m: m.group(0) if m.group(0)[0] in ('"', "'") else " ", text)


def _norm_rel_posix(raw_path):
    s = str(raw_path or "").replace("\\", "/").strip()
    if not s or "\x00" in s or ":" in s or s.startswith("/"):
        raise ValueError(f"UNSAFE_RELATIVE_PATH:{s}")
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"PATH_TRAVERSAL:{s}")
    return "/".join(parts)


def _load_profile_hints(profile_path):
    """从 vehicle_profile.json（或兼容结构）提取合法材质贴图键集合与原图宽高提示。"""
    keys = set()
    size_hints = {}
    if not profile_path or not os.path.isfile(profile_path):
        return keys, size_hints
    try:
        data = json.loads(Path(profile_path).read_text(encoding="utf-8-sig"))
    except Exception:
        return keys, size_hints

    # vehicle_profile.json schema (prep_wt_vehicle.py)
    for bucket in ("slots", "texture_slots", "materials"):
        items = data.get(bucket)
        if isinstance(items, list):
            for row in items:
                if not isinstance(row, dict):
                    continue
                for fk in ("c_tex", "n_tex", "a_tex", "color", "surface", "t1", "texture", "prefix", "tex_prefix"):
                    val = row.get(fk)
                    if isinstance(val, str) and val.strip():
                        stem = os.path.splitext(os.path.basename(val.strip()))[0]
                        keys.add(stem)
                        if stem.endswith(("_c", "_n", "_a")):
                            keys.add(stem)
                # Size hint if present
                w = row.get("width") or (row.get("size")[0] if isinstance(row.get("size"), list) and len(row.get("size")) == 2 else None)
                h = row.get("height") or (row.get("size")[1] if isinstance(row.get("size"), list) and len(row.get("size")) == 2 else None)
                if w and h:
                    for fk in ("c_tex", "n_tex", "a_tex", "color", "surface", "prefix"):
                        val = row.get(fk)
                        if isinstance(val, str) and val.strip():
                            size_hints[os.path.splitext(os.path.basename(val.strip()))[0]] = (int(w), int(h))
    # Also inspect unpacked textures dict if present
    tex_map = data.get("textures")
    if isinstance(tex_map, dict):
        for k, v in tex_map.items():
            keys.add(k)
            if isinstance(v, list) and v and isinstance(v[0], dict) and v[0].get("width") and v[0].get("height"):
                size_hints[k] = (int(v[0]["width"]), int(v[0]["height"]))
            elif isinstance(v, dict) and v.get("width") and v.get("height"):
                size_hints[k] = (int(v["width"]), int(v["height"]))
    # Extract stems from unpacked_textures list of file paths
    for p_str in data.get("unpacked_textures", []) or []:
        if isinstance(p_str, str) and os.path.isfile(p_str):
            stem = os.path.splitext(os.path.basename(p_str))[0]
            keys.add(stem)
            try:
                with Image.open(p_str) as im:
                    size_hints[stem] = im.size
            except Exception:
                pass
    return keys, size_hints


def verify_skin_delivery(skin_dir, strict_case=True, unit_id=None, profile_path=None):
    """
    部署前/交付前静态全检（无须启动游戏或 Blender）：
      - 统一支持：UserSkins 涂装目录、单个 .blk 文件、以及 .zip 发布压缩包（免解压校验）
      1. 校验安全与洁净度（拒绝符号链接/junction/路径穿越；目录模式下拒绝 .png/.jpg/.webp/.blend/.json 残留）
      2. 校验 .blk 注释剥离后括号/引号配对、`name:t="user"`、零冲突重复 `from:t`、`set_tex` 必填 `param`、
         以及每个 `to:t` 存在且大小写一致
      3. 逐一校验所有引用 .dds（经典 128B DX9 头、拒绝 DX10、Mipmap 完整性）与 .tga（8/15/16/24/32-bit）
         及 `set_tex` / `*_n` 槽位的 Alpha 通道能力
      4. 可选按 `unit_id` 验证精确 `<unit_id>.blk` 存在性，按 `profile_path` 核验 `from` 通配符命中与宽高比
      5. 为所有有效文件计算 SHA-256 指纹清单，支持幂等校验与回执归档
    """
    import fnmatch
    import stat as _stat
    import zipfile

    errors = []
    warnings = []
    if not skin_dir or not os.path.exists(skin_dir):
        return {
            "verdict": "fail", "skin_dir": str(skin_dir), "source_type": "missing",
            "errors": ["SKIN_PATH_NOT_FOUND"], "warnings": [],
            "blks": [], "dds_files": [], "tga_files": [], "sha256_manifest": {},
        }

    src_path = Path(skin_dir).resolve()
    is_single_blk = src_path.is_file() and src_path.suffix.lower() == ".blk"
    is_zip = src_path.is_file() and src_path.suffix.lower() == ".zip"
    if not (src_path.is_dir() or is_single_blk or is_zip):
        return {
            "verdict": "fail", "skin_dir": str(skin_dir), "source_type": "unsupported",
            "errors": ["UNSUPPORTED_SOURCE_TYPE"], "warnings": [],
            "blks": [], "dds_files": [], "tga_files": [], "sha256_manifest": {},
        }

    source_type = "zip" if is_zip else ("single_blk" if is_single_blk else "dir")
    material_keys, size_hints = _load_profile_hints(profile_path)

    # Virtual file table: rel_posix -> (handle, size_bytes)
    entries = {}
    folded = {}
    zf = None

    def _register(rel_raw, handle, fsize):
        try:
            rel_p = _norm_rel_posix(rel_raw)
        except ValueError as e:
            errors.append(str(e))
            return
        k_low = rel_p.lower()
        if k_low in folded:
            errors.append(f"DUPLICATE_OR_CASE_COLLISION_PATH:{rel_p}")
        folded[k_low] = rel_p
        entries[rel_p] = (handle, fsize)

    def _read_bytes(rel_p, limit=None):
        handle, fsize = entries[rel_p]
        if zf is not None:
            with zf.open(handle, "r") as fh:
                return (fh.read(limit) if limit is not None else fh.read()), fsize
        with open(handle, "rb") as fh:
            return (fh.read(limit) if limit is not None else fh.read()), fsize

    disallowed_ext = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".blend", ".blend1", ".json", ".log", ".tmp"}

    try:
        if is_zip:
            try:
                zf = zipfile.ZipFile(str(src_path), "r")
            except zipfile.BadZipFile:
                return {
                    "verdict": "fail", "skin_dir": str(skin_dir), "source_type": "zip",
                    "errors": ["BAD_ZIP_ARCHIVE"], "warnings": [],
                    "blks": [], "dds_files": [], "tga_files": [], "sha256_manifest": {},
                }
            for info in zf.infolist():
                if _stat.S_ISLNK(info.external_attr >> 16):
                    errors.append(f"ZIP_SYMLINK_FORBIDDEN:{info.filename}")
                    continue
                if info.is_dir():
                    continue
                _register(info.filename, info, info.file_size)
        else:
            root_dir = src_path.parent if is_single_blk else src_path
            for dirpath, dirnames, filenames in os.walk(str(root_dir), followlinks=False):
                dp = Path(dirpath)
                # Detect symlinks / junctions on subdirs
                safe_dirs = []
                for dn in sorted(dirnames):
                    sub = dp / dn
                    is_junc = hasattr(sub, "is_junction") and sub.is_junction()
                    if sub.is_symlink() or is_junc:
                        errors.append(f"SYMLINK_OR_JUNCTION_FORBIDDEN:{sub.relative_to(root_dir).as_posix()}")
                        continue
                    if not is_single_blk and dp == root_dir:
                        warnings.append(f"UNEXPECTED_SUBDIR:{dn}")
                    safe_dirs.append(dn)
                dirnames[:] = safe_dirs
                for fn in sorted(filenames):
                    fp = dp / fn
                    if fp.is_symlink():
                        errors.append(f"SYMLINK_FORBIDDEN:{fp.relative_to(root_dir).as_posix()}")
                        continue
                    rel_p = fp.relative_to(root_dir).as_posix()
                    _register(rel_p, str(fp), fp.stat().st_size)

        # Hygiene check on non-game stray files
        for rel_p in sorted(entries.keys()):
            ext = os.path.splitext(rel_p)[1].lower()
            if ext in disallowed_ext and not is_single_blk:
                errors.append(f"STRAY_NON_GAME_FILE:{rel_p}")

        blk_files = sorted(
            k for k in entries.keys()
            if k.lower().endswith(".blk") and (not is_single_blk or k == src_path.name)
        )
        if not blk_files:
            errors.append("NO_BLK_FILE_FOUND")
        if unit_id:
            want_blk = f"{unit_id.lower()}.blk"
            if not any(os.path.basename(k).lower() == want_blk for k in blk_files):
                errors.append(f"MISSING_EXPECTED_UNIT_BLK:{unit_id}.blk")

        referenced_targets = set()
        target_roles = {}  # actual_rel -> set of ("set_tex" | "normal" | "color")
        target_from_keys = {}  # actual_rel -> set of stripped from keys
        blk_summaries = []

        for bfn in blk_files:
            parts = bfn.split("/")
            max_depth = 2 if is_zip else 1
            if len(parts) > max_depth:
                warnings.append(f"DEEP_BLK_NESTING:{bfn}")

            raw_bytes, _ = _read_bytes(bfn, limit=4 * 1024 * 1024)
            try:
                raw_txt = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                raw_txt = raw_bytes.decode("gb18030", errors="replace")
                warnings.append(f"BLK_NON_UTF8_FALLBACK:{bfn}")

            clean_txt = _strip_blk_comments(raw_txt)
            if clean_txt.count("{") != clean_txt.count("}") or (clean_txt.count('"') % 2) != 0:
                errors.append(f"BLK_UNBALANCED_SYNTAX:{bfn}")
            if not re.search(r'\bname\s*:\s*t\s*=\s*["\']user["\']', clean_txt):
                errors.append(f"BLK_MISSING_USER_HEADER:{bfn}")

            blocks = re.findall(r'\b(replace_tex|set_tex)\s*\{([^{}]*)\}', clean_txt, flags=re.IGNORECASE | re.DOTALL)
            seen_from = {}
            entry_count = 0
            blk_parent = "/".join(parts[:-1])

            for btype, body in blocks:
                kv = re.findall(r'\b(from|to|param)\s*:\s*t\s*=\s*["\']([^"\'\r\n]+)["\']', body, flags=re.IGNORECASE)
                fields = {k.lower(): v.strip() for k, v in kv}
                if "from" not in fields or "to" not in fields or len(fields) != len(kv):
                    errors.append(f"BLK_MALFORMED_BLOCK:{bfn}")
                    continue
                entry_count += 1
                btype_l = btype.lower()
                frm = fields["from"]
                to_raw = fields["to"]
                if btype_l == "set_tex":
                    if "param" not in fields:
                        errors.append(f"BLK_SET_TEX_MISSING_PARAM:{bfn}:{frm}")
                    elif fields["param"] != "camo_skin_tex":
                        warnings.append(f"BLK_UNUSUAL_SET_TEX_PARAM:{bfn}:{frm}:{fields['param']}")

                k_dup = (btype_l, frm.lower())
                if k_dup in seen_from:
                    if seen_from[k_dup] != to_raw:
                        errors.append(f"BLK_CONFLICTING_DUPLICATE_FROM:{bfn}:{frm}")
                    else:
                        warnings.append(f"BLK_DUPLICATE_ENTRY:{bfn}:{frm}")
                else:
                    seen_from[k_dup] = to_raw

                # Optional profile wildcard verification
                frm_stem = frm.rstrip("*")
                if material_keys:
                    if frm_stem not in material_keys:
                        hits = fnmatch.filter(sorted(material_keys), frm)
                        if not hits:
                            warnings.append(f"FROM_PATTERN_UNMATCHED:{bfn}:{frm}")
                        elif len(hits) > 1:
                            warnings.append(f"FROM_WILDCARD_MULTI_HIT:{bfn}:{frm}:hits={len(hits)}")

                try:
                    to_rel = _norm_rel_posix(f"{blk_parent}/{to_raw}" if blk_parent else to_raw)
                except ValueError as e:
                    errors.append(f"BLK_BAD_TO_PATH:{bfn}:{e}")
                    continue

                actual = None
                if to_rel in entries:
                    actual = to_rel
                elif to_rel.lower() in folded:
                    actual = folded[to_rel.lower()]
                    if strict_case:
                        errors.append(f"CASE_MISMATCH_TARGET:{bfn}:{to_rel}!={actual}")
                    else:
                        warnings.append(f"CASE_MISMATCH_TARGET:{bfn}:{to_rel}!={actual}")
                else:
                    errors.append(f"MISSING_TARGET_TEXTURE:{bfn}:{to_raw}")
                    continue

                referenced_targets.add(actual)
                roles = target_roles.setdefault(actual, set())
                if btype_l == "set_tex":
                    roles.add("set_tex")
                if frm_stem.lower().endswith("_n"):
                    roles.add("normal")
                target_from_keys.setdefault(actual, set()).add(frm_stem)

            if entry_count == 0:
                errors.append(f"BLK_ZERO_ENTRIES:{bfn}")
            blk_summaries.append({"file": bfn, "entries": entry_count})

        # Validate all DDS and TGA textures
        dds_present = sorted(k for k in entries.keys() if k.lower().endswith(".dds"))
        tga_present = sorted(k for k in entries.keys() if k.lower().endswith(".tga"))
        dds_reports = []
        tga_reports = []

        for dfn in dds_present:
            hdr, fsize = _read_bytes(dfn, limit=148)
            info = _inspect_dds_bytes(hdr, fsize, dfn)
            dds_reports.append(info)
            for iss in info["issues"]:
                errors.append(f"DDS_INVALID:{dfn}:{iss}")
            for wmsg in info.get("warnings", []):
                warnings.append(f"DDS_WARN:{dfn}:{wmsg}")
            if dfn not in referenced_targets and not is_single_blk:
                warnings.append(f"UNREFERENCED_ORPHAN_DDS:{dfn}")
            roles = target_roles.get(dfn, set())
            if ("set_tex" in roles or "normal" in roles) and not info.get("alpha_capable"):
                warnings.append(f"MISSING_ALPHA_CAPABILITY:{dfn}:{info['format']}")
            if size_hints and info["width"] and info["height"]:
                for fk in target_from_keys.get(dfn, ()):
                    if fk in size_hints:
                        rw, rh = size_hints[fk]
                        if info["width"] * rh != info["height"] * rw:
                            warnings.append(f"ASPECT_RATIO_MISMATCH:{dfn}:{info['width']}x{info['height']}!=ref({rw}x{rh})")

        for tfn in tga_present:
            hdr, fsize = _read_bytes(tfn, limit=32)
            info = _inspect_tga_bytes(hdr, fsize, tfn)
            tga_reports.append(info)
            for iss in info["issues"]:
                errors.append(f"TGA_INVALID:{tfn}:{iss}")
            for wmsg in info.get("warnings", []):
                warnings.append(f"TGA_WARN:{tfn}:{wmsg}")
            if tfn not in referenced_targets and not is_single_blk:
                warnings.append(f"UNREFERENCED_ORPHAN_TGA:{tfn}")
            roles = target_roles.get(tfn, set())
            if ("set_tex" in roles or "normal" in roles) and not info.get("alpha_capable"):
                warnings.append(f"MISSING_ALPHA_CAPABILITY:{tfn}:{info['format']}")
            if size_hints and info["width"] and info["height"]:
                for fk in target_from_keys.get(tfn, ()):
                    if fk in size_hints:
                        rw, rh = size_hints[fk]
                        if info["width"] * rh != info["height"] * rw:
                            warnings.append(f"ASPECT_RATIO_MISMATCH:{tfn}:{info['width']}x{info['height']}!=ref({rw}x{rh})")

        # Compute SHA-256 manifest for game files
        manifest = {}
        for rel_p in sorted(entries.keys()):
            if rel_p.lower().endswith((".blk", ".dds", ".tga")):
                handle, fsize = entries[rel_p]
                if zf is not None:
                    h_sha = hashlib.sha256()
                    with zf.open(handle, "r") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            h_sha.update(chunk)
                    digest = h_sha.hexdigest()
                else:
                    digest = sha256_file(handle)
                manifest[rel_p] = {"size_bytes": fsize, "sha256": digest}
    finally:
        if zf is not None:
            zf.close()

    return {
        "verdict": "pass" if len(errors) == 0 else "fail",
        "skin_dir": str(skin_dir),
        "source_type": source_type,
        "blk_count": len(blk_files),
        "dds_count": len(dds_present),
        "tga_count": len(tga_present),
        "errors": errors,
        "warnings": warnings,
        "blks": blk_summaries,
        "dds_files": dds_reports,
        "tga_files": tga_reports,
        "sha256_manifest": manifest,
    }


def pack_wtlive_zip(
    skin_dir, out_zip_path, skin_name=None, unit_id=None,
    style=None, pbr_preset=None, extra_notes=None
):
    """
    一键生成符合 WT Live 社区规范的纯净双层发布压缩包（<skin_name>/<dds+blk> + 顶层 README.txt）：
      - 打包前强制执行 verify_skin_delivery() 静态校验，不通过直接中止
      - 压缩包内 <skin_name>/ 仅含校验通过的 .dds 与 .blk，零预览图或元数据污染
    """
    ver = verify_skin_delivery(skin_dir, strict_case=True)
    if ver["verdict"] != "pass":
        raise ValueError(f"Refusing to pack WT Live zip: verify_skin_delivery failed with {ver['errors']}")

    s_name = skin_name or os.path.basename(os.path.normpath(skin_dir))
    os.makedirs(os.path.dirname(os.path.abspath(out_zip_path)), exist_ok=True)

    blk_list = [b["file"] for b in ver["blks"]]
    readme_lines = [
        f"============================================================",
        f"War Thunder Custom Skin :: {s_name}",
        f"============================================================",
        f"Unit ID    : {unit_id or 'auto'}",
        f"Style / PBR: {style or 'custom'} / {pbr_preset or 'custom'}",
        f"Variants   : {', '.join(blk_list)}",
        f"DDS Files  : {ver['dds_count']} (Classic DX9 A8R8G8B8, Verified)",
        f"Built At   : {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "[Installation / 安装说明]",
        f"1. Extract the folder '{s_name}/' directly into:",
        "   <War Thunder>/UserSkins/",
        "2. In War Thunder hangar -> Customization -> User Skin -> select this skin.",
        "3. Press Alt+F9 in hangar to hot-reload if the game is already open.",
        "",
        "[SHA-256 Delivery Manifest]",
    ]
    if extra_notes:
        readme_lines.extend(["", str(extra_notes), ""])
    for fn, meta in ver["sha256_manifest"].items():
        readme_lines.append(f"  {meta['sha256']}  {fn} ({meta['size_bytes']:,} bytes)")

    packed = []
    with zipfile.ZipFile(out_zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("README.txt", "\n".join(readme_lines).encode("utf-8"))
        for fn in sorted(ver["sha256_manifest"].keys()):
            fp = os.path.join(skin_dir, fn)
            arc = f"{s_name}/{fn}"
            zf.write(fp, arcname=arc)
            packed.append(arc)

    return {
        "ok": True,
        "zip_path": str(out_zip_path),
        "zip_size_bytes": os.path.getsize(out_zip_path),
        "zip_sha256": sha256_file(out_zip_path),
        "files_packed": len(packed),
        "skin_folder_in_zip": s_name,
        "blk_variants": blk_list,
    }


# ======================== P1-5: 修订快照栈、一键回滚与 A/B 对比拼图 ========================
def _load_rev_index(revisions_dir):
    idx_p = os.path.join(revisions_dir, "index.json")
    if os.path.isfile(idx_p):
        try:
            return json.loads(open(idx_p, "r", encoding="utf-8-sig").read())
        except Exception:
            pass
    return {"schema_version": "1.0", "revisions": []}


def _save_rev_index(revisions_dir, data):
    os.makedirs(revisions_dir, exist_ok=True)
    idx_p = os.path.join(revisions_dir, "index.json")
    with open(idx_p, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def list_revisions(revisions_dir):
    return _load_rev_index(revisions_dir).get("revisions") or []


def save_revision_snapshot(
    revisions_dir, spec_path, qc_report_path=None, preview_6view_path=None,
    compose_report_path=None, label=None, dedup=True
):
    """
    自动将当前 skin_spec.json、6 视图预览图与 qc_report.json 归档为 revisions/rev_NNN/ 快照。
    若 dedup=True 且最新快照的 spec_sha256 与 preview_sha256 完全一致，则复用最新快照避免磁盘膨胀。
    """
    os.makedirs(revisions_dir, exist_ok=True)
    idx = _load_rev_index(revisions_dir)
    revs = idx.get("revisions") or []

    spec_sha = sha256_file(spec_path)
    prev_sha = sha256_file(preview_6view_path) if (preview_6view_path and os.path.isfile(preview_6view_path)) else None
    spec_data = json.loads(open(spec_path, "r", encoding="utf-8-sig").read())

    qc_verdict = "skipped"
    qc_counts = None
    if qc_report_path and os.path.isfile(qc_report_path):
        try:
            qr = json.loads(open(qc_report_path, "r", encoding="utf-8-sig").read())
            qc_verdict = qr.get("verdict", "unknown")
            qc_counts = {"pass": qr.get("passed", 0), "warn": qr.get("warned", 0), "fail": qr.get("failed", 0)}
        except Exception:
            pass

    if dedup and revs:
        last = revs[-1]
        if last.get("spec_sha256") == spec_sha and (prev_sha is None or last.get("preview_sha256") == prev_sha):
            # If preview was newly rendered for the same spec, attach it to the latest rev
            rev_dir = os.path.join(revisions_dir, last["rev_id"])
            if prev_sha and not last.get("preview_sha256") and os.path.isdir(rev_dir):
                dst_p = os.path.join(rev_dir, "preview_6view.png")
                shutil.copy2(preview_6view_path, dst_p)
                last["preview_sha256"] = prev_sha
                last["preview_path"] = dst_p
                _save_rev_index(revisions_dir, idx)
            return {"rev": last["rev"], "rev_id": last["rev_id"], "dedup_reused": True, "rev_dir": rev_dir}

    next_num = (max(r["rev"] for r in revs) + 1) if revs else 1
    rev_id = f"rev_{next_num:03d}"
    rev_dir = os.path.join(revisions_dir, rev_id)
    os.makedirs(rev_dir, exist_ok=True)

    dst_spec = os.path.join(rev_dir, "skin_spec.json")
    shutil.copy2(spec_path, dst_spec)
    dst_qc = None
    if qc_report_path and os.path.isfile(qc_report_path):
        dst_qc = os.path.join(rev_dir, "qc_report.json")
        shutil.copy2(qc_report_path, dst_qc)
    dst_comp = None
    if compose_report_path and os.path.isfile(compose_report_path):
        dst_comp = os.path.join(rev_dir, "compose_report.json")
        shutil.copy2(compose_report_path, dst_comp)
    dst_prev = None
    if preview_6view_path and os.path.isfile(preview_6view_path):
        dst_prev = os.path.join(rev_dir, "preview_6view.png")
        shutil.copy2(preview_6view_path, dst_prev)

    meta = {
        "rev": next_num,
        "rev_id": rev_id,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "label": label or "",
        "skin_name": spec_data.get("skin_name"),
        "style": spec_data.get("style"),
        "pbr_preset": spec_data.get("pbr_preset"),
        "pattern": (spec_data.get("base_coat") or {}).get("pattern", "auto"),
        "decal_count": len(spec_data.get("decals") or []),
        "spec_sha256": spec_sha,
        "preview_sha256": prev_sha,
        "qc_verdict": qc_verdict,
        "qc_counts": qc_counts,
        "spec_path": dst_spec,
        "qc_path": dst_qc,
        "preview_path": dst_prev,
    }
    with open(os.path.join(rev_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    revs.append(meta)
    idx["revisions"] = revs
    _save_rev_index(revisions_dir, idx)
    return {"rev": next_num, "rev_id": rev_id, "dedup_reused": False, "rev_dir": rev_dir}


def _resolve_rev_entry(revisions_dir, rev_ref):
    revs = list_revisions(revisions_dir)
    if not revs:
        raise ValueError(f"No revisions found in {revisions_dir}")
    s = str(rev_ref).strip().lower()
    if s in ("latest", "last", "-1"):
        return revs[-1]
    if s in ("prev", "previous", "-2") and len(revs) >= 2:
        return revs[-2]
    m = re.match(r'^(?:rev_?)?(\d+)$', s)
    if m:
        num = int(m.group(1))
        for r in revs:
            if int(r["rev"]) == num:
                return r
    raise ValueError(f"Revision '{rev_ref}' not found. Available: {[r['rev_id'] for r in revs]}")


def rollback_revision(revisions_dir, rev_ref, target_spec_path):
    """
    安全回滚 skin_spec.json 至指定修订版本（回滚前先为当前未保存的 spec 自动留档安全快照）。
    """
    target_rev = _resolve_rev_entry(revisions_dir, rev_ref)
    src_spec = target_rev.get("spec_path") or os.path.join(revisions_dir, target_rev["rev_id"], "skin_spec.json")
    if not os.path.isfile(src_spec):
        raise FileNotFoundError(f"Snapshot spec missing: {src_spec}")

    backup_info = None
    if os.path.isfile(target_spec_path):
        backup_info = save_revision_snapshot(
            revisions_dir, target_spec_path,
            label=f"auto_backup_before_rollback_to_{target_rev['rev_id']}",
            dedup=True,
        )

    shutil.copy2(src_spec, target_spec_path)
    return {
        "ok": True,
        "rolled_back_to": target_rev["rev_id"],
        "target_spec": str(target_spec_path),
        "backup_snapshot": backup_info,
    }


def diff_skin_specs(spec_a, spec_b):
    """计算两份 skin_spec.json 之间的可读结构化差异（风格/材质/底漆/贴花增删改）。"""
    changes = []
    for k in ("style", "pbr_preset", "afterburner"):
        if spec_a.get(k) != spec_b.get(k):
            changes.append(f"{k}: {spec_a.get(k)} -> {spec_b.get(k)}")
    for k in ("palette_override", "base_coat", "weathering", "preserve_native_regions"):
        if (spec_a.get(k) or None) != (spec_b.get(k) or None):
            changes.append(f"{k}: modified")

    da = {str(d.get("id") or f"idx_{i}"): d for i, d in enumerate(spec_a.get("decals") or [])}
    db = {str(d.get("id") or f"idx_{i}"): d for i, d in enumerate(spec_b.get("decals") or [])}
    added = [k for k in db if k not in da]
    removed = [k for k in da if k not in db]
    modified = [k for k in da if k in db and da[k] != db[k]]
    if added:
        changes.append(f"decals_added: {', '.join(added)}")
    if removed:
        changes.append(f"decals_removed: {', '.join(removed)}")
    if modified:
        changes.append(f"decals_modified: {', '.join(modified)}")
    return {
        "summary_lines": changes or ["No spec parameter differences"],
        "added_decals": added,
        "removed_decals": removed,
        "modified_decals": modified,
    }


def compare_revisions(revisions_dir, rev_a, rev_b, out_png_path=None):
    """
    生成 A/B 并排可视化对比图（左右展示 6 视图预览，顶部标明版本/流派/PBR/QC 结论，底部列出 spec 参数变更）。
    """
    ea = _resolve_rev_entry(revisions_dir, rev_a)
    eb = _resolve_rev_entry(revisions_dir, rev_b)
    sa = json.loads(open(ea["spec_path"], "r", encoding="utf-8-sig").read())
    sb = json.loads(open(eb["spec_path"], "r", encoding="utf-8-sig").read())
    diff = diff_skin_specs(sa, sb)

    out_p = out_png_path or os.path.join(revisions_dir, f"compare_{ea['rev_id']}_vs_{eb['rev_id']}.png")
    pa = ea.get("preview_path")
    pb = eb.get("preview_path")

    def _load_panel(p, title):
        if p and os.path.isfile(p):
            return Image.open(p).convert("RGB")
        im = Image.new("RGB", (960, 640), (26, 30, 38))
        d = ImageDraw.Draw(im)
        d.text((36, 300), f"[{title}] No 6-view preview captured for this revision", fill=(185, 195, 210))
        return im

    ima = _load_panel(pa, ea["rev_id"])
    imb = _load_panel(pb, eb["rev_id"])
    target_w = min(1280, max(ima.width, imb.width))
    target_h = int(round(target_w * (ima.height / max(1, ima.width))))
    ima = ima.resize((target_w, target_h), Image.Resampling.LANCZOS)
    imb = imb.resize((target_w, target_h), Image.Resampling.LANCZOS)

    hdr_h = 54
    gap = 12
    diff_lines = diff["summary_lines"][:8]
    ftr_h = max(46, 20 + len(diff_lines) * 18)
    canvas = Image.new("RGB", (target_w * 2 + gap * 3, hdr_h + target_h + ftr_h + gap), (16, 20, 28))
    draw = ImageDraw.Draw(canvas)

    def _hdr_txt(e, tag):
        lbl = f" ({e['label']})" if e.get("label") else ""
        return f"{tag}: {e['rev_id']}{lbl} | {e.get('style')}/{e.get('pbr_preset')} | QC={e.get('qc_verdict')} | decals={e.get('decal_count')}"

    draw.rectangle([gap, 8, gap + target_w, hdr_h - 6], fill=(30, 42, 62))
    draw.rectangle([gap * 2 + target_w, 8, gap * 2 + target_w * 2, hdr_h - 6], fill=(32, 54, 48))
    draw.text((gap + 14, 22), _hdr_txt(ea, "A [BEFORE]"), fill=(235, 244, 255))
    draw.text((gap * 2 + target_w + 14, 22), _hdr_txt(eb, "B [AFTER]"), fill=(225, 255, 238))

    canvas.paste(ima, (gap, hdr_h))
    canvas.paste(imb, (gap * 2 + target_w, hdr_h))

    y_f = hdr_h + target_h + 10
    draw.text((gap + 8, y_f), "DIFF:", fill=(255, 198, 92))
    for i, line in enumerate(diff_lines):
        draw.text((gap + 56, y_f + i * 18), line[:160], fill=(216, 224, 236))

    os.makedirs(os.path.dirname(os.path.abspath(out_p)), exist_ok=True)
    canvas.save(out_p)
    return {
        "ok": True,
        "rev_a": ea["rev_id"],
        "rev_b": eb["rev_id"],
        "compare_png": str(out_p),
        "diff": diff,
    }


def _cli():
    ap = argparse.ArgumentParser(description="Inspect built-in War Thunder livery styles, PBR presets, and verify/pack skins.")
    ap.add_argument("--list-styles", action="store_true", help="List all 8 livery styles and 12 PBR presets")
    ap.add_argument("--parse-blk", default=None, help="Parse a War Thunder template .blk file and print detected texture slots")
    ap.add_argument("--verify-skin", default=None, help="Static pre-deploy verification of a UserSkins/<skin> directory, single .blk, or .zip (.blk + DX9 DDS/TGA + hygiene)")
    ap.add_argument("--unit", default=None, help="Optional expected unit_id (without .blk) for --verify-skin")
    ap.add_argument("--profile", default=None, help="Optional vehicle_profile.json for wildcard & aspect-ratio checks in --verify-skin")
    ap.add_argument("--pack-wtlive", default=None, help="Pack a verified UserSkins/<skin> directory into a clean WT Live release .zip")
    ap.add_argument("--zip-out", default=None, help="Output .zip path for --pack-wtlive")
    ap.add_argument("--check-family", default=None, help="Classify sibling family variants for a unit_id (direct_compatible / addon_slot_gap / uv_incompatible)")
    ap.add_argument("--userskins-dir", default=None, help="Optional War Thunder UserSkins directory for live template_* scanning")
    ap.add_argument("--vehicle-type", choices=["ground", "air"], default="ground")
    ap.add_argument("--json", action="store_true", help="Output as JSON")
    args = ap.parse_args()

    if args.check_family:
        res = classify_family_variant_compatibility(
            args.check_family, vehicle_type=args.vehicle_type, userskins_dir=args.userskins_dir,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if args.verify_skin:
        res = verify_skin_delivery(
            args.verify_skin, strict_case=True, unit_id=args.unit, profile_path=args.profile,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res["verdict"] != "pass":
            raise SystemExit(1)
        return

    if args.pack_wtlive:
        out_z = args.zip_out or (os.path.normpath(args.pack_wtlive) + "_wtlive.zip")
        res = pack_wtlive_zip(args.pack_wtlive, out_z)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if args.parse_blk:
        info = parse_template_blk(args.parse_blk)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return

    if args.list_styles or args.json:
        payload = {
            "livery_styles": list_livery_styles(),
            "pbr_presets": list_pbr_presets(),
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        print(f"=== Livery Styles ({len(LIVERY_STYLES)}) ===")
        for k, v in LIVERY_STYLES.items():
            print(f"  {k:22s} | {v['label']} | 陆战PBR={v['recommended_pbr']} | 空战PBR={v.get('recommended_air_pbr', v['recommended_pbr'])}")
        print(f"\n=== PBR Surface Presets ({len(PBR_PRESETS)}) ===")
        for k, v in PBR_PRESETS.items():
            print(f"  {k:20s} | [{v['category']}] {v['label']} | base=R{int(v['base'][0])}/B{int(v['base'][1])} | {v['desc']}")
    else:
        ap.print_help()


if __name__ == "__main__":
    _cli()
