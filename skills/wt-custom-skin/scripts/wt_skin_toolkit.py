"""
War Thunder 3D Custom Skin Production Toolkit (wt_skin_toolkit.py).
Provides:
  - 10 declarative PBR material presets (surface finishes)
  - 8 declarative livery composition styles (art / layout genres) that can be freely mixed with any PBR preset
  - Ground (Alpha=0) & Air (Alpha=255 + optional _dmg slots) DX9 A8R8G8B8 DDS writer
  - Unpacked *_n_normal.png + *_n_metal_rough.png -> multi-zone PBR _n.dds synthesizer
  - NormalY orientation verifier (check_normal_y_orientation)
  - UV mirror & wheel/hub bleed isolator (isolate_projection_masks)
  - Cycles 3D AO + micro-rivet + bevel edge compositor
  - Automatic <unit_id>.blk generator
  - CLI `--list-styles [--json]` to inspect all selectable styles & PBR presets
"""

import argparse
import json
import os
import struct
import numpy as np
import cv2
from PIL import Image


# ======================== 声明式 10 套 PBR 漆面材质预设 ========================
PBR_PRESETS = {
    "gloss_porcelain": {
        "label": "冰瓷钢琴清漆",
        "category": "高光清漆",
        "sample_hex": "#EDF3F8",
        "desc": "高抛光冰瓷钢琴清漆 × 珠光金属 × 镜面冷银（高明度痛车 / 冰雪 / 白蓝清透风）",
        "base":     (222.0, 56.0),
        "accent":   (212.0, 118.0),
        "dark":     (204.0, 88.0),
        "art":      (224.0, 42.0),
        "metal":    (238.0, 235.0),
        "hub":      (214.0, 148.0),
        "rubber":   (46.0,  4.0),
        "wood":     (86.0,  0.0),
        "ao_base":  0.40,
        "ao_art":   0.12,
        "gamma":    0.95,
        "edge_strength": 0.17,
        "edge_col": (0.92, 0.96, 1.00),
    },
    "gloss_metallic": {
        "label": "豪华珠光金属",
        "category": "高光清漆",
        "sample_hex": "#2B56C8",
        "desc": "豪华抛光金属珠光漆 × 镜面香槟金镀层（深蓝 / 星空 / 暗黑礼服 / 奢华黑金风）",
        "base":     (208.0, 96.0),
        "accent":   (212.0, 112.0),
        "dark":     (202.0, 86.0),
        "art":      (224.0, 38.0),
        "metal":    (232.0, 228.0),
        "hub":      (210.0, 142.0),
        "rubber":   (56.0,  6.0),
        "wood":     (82.0,  0.0),
        "ao_base":  0.44,
        "ao_art":   0.14,
        "gamma":    0.93,
        "edge_strength": 0.18,
        "edge_col": (0.93, 0.91, 0.86),
    },
    "candy_clearcoat": {
        "label": "糖果电镀清漆",
        "category": "高光清漆",
        "sample_hex": "#D9386A",
        "desc": "镜面级超跑糖果清漆 × 高金属底漆（樱粉 / 赤红 / 赛车拉花 / 高饱和痛车）",
        "base":     (236.0, 148.0),
        "accent":   (238.0, 168.0),
        "dark":     (218.0, 112.0),
        "art":      (230.0, 44.0),
        "metal":    (244.0, 240.0),
        "hub":      (226.0, 186.0),
        "rubber":   (44.0,  4.0),
        "wood":     (88.0,  0.0),
        "ao_base":  0.36,
        "ao_art":   0.10,
        "gamma":    0.94,
        "edge_strength": 0.19,
        "edge_col": (1.00, 0.94, 0.97),
    },
    "ceramic_pastel": {
        "label": "奶油釉面微光",
        "category": "高光清漆",
        "sample_hex": "#F5D9E6",
        "desc": "温润低金属瓷釉光泽 × 极浅 AO 不脏肤色（马卡龙 / 水彩手绘 / 治愈粉彩痛车）",
        "base":     (188.0, 18.0),
        "accent":   (192.0, 28.0),
        "dark":     (172.0, 24.0),
        "art":      (204.0, 16.0),
        "metal":    (220.0, 212.0),
        "hub":      (196.0, 108.0),
        "rubber":   (48.0,  4.0),
        "wood":     (84.0,  0.0),
        "ao_base":  0.34,
        "ao_art":   0.09,
        "gamma":    0.96,
        "edge_strength": 0.11,
        "edge_col": (0.98, 0.95, 0.96),
    },
    "anodized_titanium": {
        "label": "阳极氧化钛金",
        "category": "金属机能",
        "sample_hex": "#4E5D72",
        "desc": "丝缎感高金属钛合金表面 × 冷峻锐利棱边（赛博机甲 / 科幻重工 / 未来战术风）",
        "base":     (176.0, 214.0),
        "accent":   (186.0, 224.0),
        "dark":     (154.0, 188.0),
        "art":      (194.0, 34.0),
        "metal":    (226.0, 240.0),
        "hub":      (192.0, 218.0),
        "rubber":   (42.0,  4.0),
        "wood":     (68.0,  0.0),
        "ao_base":  0.52,
        "ao_art":   0.18,
        "gamma":    0.98,
        "edge_strength": 0.21,
        "edge_col": (0.82, 0.92, 1.00),
    },
    "bare_aluminum": {
        "label": "拉丝原铝蒙皮",
        "category": "金属机能",
        "sample_hex": "#C8D0D8",
        "desc": "自然拉丝航空原铝蒙皮 × 高金属反射（冷战喷气机 / 二战银翼战机 / 裸金属机身）",
        "base":     (196.0, 226.0),
        "accent":   (184.0, 96.0),
        "dark":     (168.0, 198.0),
        "art":      (198.0, 32.0),
        "metal":    (234.0, 242.0),
        "hub":      (204.0, 222.0),
        "rubber":   (42.0,  4.0),
        "wood":     (70.0,  0.0),
        "ao_base":  0.48,
        "ao_art":   0.16,
        "gamma":    0.97,
        "edge_strength": 0.16,
        "edge_col": (0.94, 0.96, 0.98),
    },
    "tactical_satin": {
        "label": "机能半哑烤漆",
        "category": "金属机能",
        "sample_hex": "#2E3A4A",
        "desc": "工业机能半哑光烤漆 × 丝缎立绘 × 拉丝哑金（现代战术迷彩 / 罗德岛工业风）",
        "base":     (146.0, 48.0),
        "accent":   (152.0, 56.0),
        "dark":     (138.0, 44.0),
        "art":      (182.0, 24.0),
        "metal":    (178.0, 192.0),
        "hub":      (156.0, 92.0),
        "rubber":   (48.0,  4.0),
        "wood":     (62.0,  0.0),
        "ao_base":  0.58,
        "ao_art":   0.22,
        "gamma":    1.00,
        "edge_strength": 0.14,
        "edge_col": (0.80, 0.86, 0.92),
    },
    "carbon_stealth": {
        "label": "碳纤暗夜隐身",
        "category": "暗夜隐身",
        "sample_hex": "#1B2028",
        "desc": "深邃微缎黑漆 × 镜面金银细边反差（暗夜黑武士 / 隐身战机 / 极简黑金风）",
        "base":     (126.0, 62.0),
        "accent":   (198.0, 184.0),
        "dark":     (108.0, 46.0),
        "art":      (192.0, 28.0),
        "metal":    (228.0, 226.0),
        "hub":      (168.0, 152.0),
        "rubber":   (40.0,  3.0),
        "wood":     (58.0,  0.0),
        "ao_base":  0.54,
        "ao_art":   0.18,
        "gamma":    0.98,
        "edge_strength": 0.16,
        "edge_col": (0.92, 0.84, 0.64),
    },
    "weathered_matte": {
        "label": "写实军用哑光",
        "category": "写实战场",
        "sample_hex": "#4A5448",
        "desc": "写实军用低反光哑光漆 × 露钢棱边旧化（历史考证涂装 / 现代陆军实战风）",
        "base":     (92.0,  22.0),
        "accent":   (96.0,  26.0),
        "dark":     (82.0,  20.0),
        "art":      (118.0, 14.0),
        "metal":    (168.0, 198.0),
        "hub":      (110.0, 68.0),
        "rubber":   (38.0,  2.0),
        "wood":     (54.0,  0.0),
        "ao_base":  0.66,
        "ao_art":   0.32,
        "gamma":    1.00,
        "edge_strength": 0.20,
        "edge_col": (0.74, 0.76, 0.78),
    },
    "desert_dusty": {
        "label": "沙尘战损重旧化",
        "category": "写实战场",
        "sample_hex": "#A89372",
        "desc": "极低反光粗颗粒哑光 × 强 3D AO 阴影 × 暖砂砾棱边磨损（沙漠 / 严寒 / 重战损风）",
        "base":     (64.0,  12.0),
        "accent":   (72.0,  16.0),
        "dark":     (58.0,  10.0),
        "art":      (94.0,  10.0),
        "metal":    (148.0, 176.0),
        "hub":      (86.0,  48.0),
        "rubber":   (32.0,  2.0),
        "wood":     (48.0,  0.0),
        "ao_base":  0.72,
        "ao_art":   0.38,
        "gamma":    1.02,
        "edge_strength": 0.24,
        "edge_col": (0.82, 0.76, 0.66),
    },
}


# ======================== 声明式 8 套涂装构图流派 ========================
LIVERY_STYLES = {
    "itasha_clean": {
        "label": "清透痛车 · 四面精裁",
        "category": "二次元痛车",
        "recommended_pbr": "gloss_porcelain",
        "alt_pbr": ["ceramic_pastel", "candy_clearcoat", "gloss_metallic"],
        "palette_rule": "60% 浅明基底 + 25% 氛围辅色 + 10% 深色压边 + 5% 高光金属线",
        "geometry_motifs": "超椭圆柔边羽化、首上/两侧/车尾四面精裁构图、斜切留白呼吸感、干净标语排版",
        "desc": "突出角色面部清晰度与通透质感，大面积干净主漆留白配极简几何切线，杜绝杂乱堆叠。",
        "notes": [
            "首上斜面：高明度干净主底漆 + 居中角色特写（避开观察窗与折角）",
            "左右侧甲：大面积通透色块分层 + 等比精裁立绘 + 镜像 UV 零串图隔离",
            "炮塔与武器：前脸深色骨架压重 + 顶面主题徽记 + 抛光金属制退器",
            "车尾与轮组：无遮挡区域居中车尾图 + 3D 径向低反光黑胶胎与定制金属轮毂",
        ],
    },
    "astral_elegance": {
        "label": "星轨礼服 · 典雅几何",
        "category": "二次元痛车",
        "recommended_pbr": "gloss_metallic",
        "alt_pbr": ["gloss_porcelain", "carbon_stealth"],
        "palette_rule": "50% 深邃宝蓝/星渊底 + 28% 礼服亮蓝/冰青 + 14% 珍珠冷白 + 8% 香槟金镀层",
        "geometry_motifs": "炮塔星盘同心金环、对角斜切几何棱面、极细 2px 香槟金/冷银镶边、渐变星空暗纹",
        "desc": "融合深邃珠光车漆、精密星盘同心环与镜面香槟金收边，兼顾高贵礼服感与军事几何张力。",
        "notes": [
            "首上斜面：对称斜切深蓝/冷白双色装甲 + 极细香槟金镶边 + 居中核心视觉",
            "左右侧甲：四段式几何斜切分层 + 贯通鎏金细线 + 角色/主题立绘自然融底",
            "炮塔与武器：顶面逐像素星轨同心金环 + 炮管阶梯镀金环带 + 镜面制退器",
            "车尾与轮组：提亮车尾过渡区块 + 3D 径向深蓝锻造轮毂配金属外唇环",
        ],
    },
    "cyber_mecha": {
        "label": "赛博机甲 · 工业铭文",
        "category": "机能科幻",
        "recommended_pbr": "anodized_titanium",
        "alt_pbr": ["tactical_satin", "carbon_stealth"],
        "palette_rule": "55% 冷灰/钛钢底 + 25% 炭黑结构块 + 12% 冰青/电蓝信号带 + 8% 警示亮黄/橙",
        "geometry_motifs": "硬边多边形装甲分缝、斜向警示条纹、工业编号/机身铭文（NO STEP / CAUTION）、棱边冷银高光",
        "desc": "硬核工业机能美学，用 4K 逐像素硬边折线与精密技术铭文强化装甲块面层次，适合现代战车与战机。",
        "notes": [
            "首上斜面：多边形装甲分色 + 警示斜纹边条 + 编号铭文与主视觉集成",
            "左右侧甲：机能模块分缝 + 等距工业标识与箭头涂装 + 强棱边金属倒角",
            "炮塔与武器：炭黑炮盾骨架 + 光学设备周边高对比信号条 + 钛金拉丝炮管",
            "车尾与轮组：散热口周边警示涂装 + 哑光黑胶胎配阳极氧化钛灰轮毂",
        ],
    },
    "racing_livery": {
        "label": "赛车拉花 · 竞速条纹",
        "category": "竞速潮流",
        "recommended_pbr": "candy_clearcoat",
        "alt_pbr": ["gloss_porcelain", "carbon_stealth"],
        "palette_rule": "50% 糖果主色漆 + 25% 碳黑/冷白对比色 + 18% 高速斜切拉花 + 7% 荧光点缀",
        "geometry_motifs": "车头至车尾贯通双赛车条纹、流线动感斜切色带、车号方框铭牌、高对比轮毂外唇光环",
        "desc": "借鉴 GT 赛车与超跑拉花构图，用贯穿全车的动感速度条纹与撞色轮毂让重装甲呈现极致速度感。",
        "notes": [
            "首上斜面：贯穿式非对称竞速双条纹 + 车头赛车编号牌 + 糖果清漆反光",
            "左右侧甲：大角度高速斜切拉花 + 团队/角色标徽 + 底部碳纤风刀配色",
            "炮塔与武器：流线侧翼拉花延伸 + 撞色炮管分段条纹 + 镜面镀铬制退器",
            "车尾与轮组：车尾大号赛号与尾翼色带 + 黑胶胎配高饱和撞色轮毂外唇环",
        ],
    },
    "splinter_camo": {
        "label": "现代几何 · 碎裂迷彩",
        "category": "现代战术",
        "recommended_pbr": "tactical_satin",
        "alt_pbr": ["weathered_matte", "anodized_titanium"],
        "palette_rule": "40% 主迷彩底色 + 30% 中度冷灰/蓝灰 + 20% 深色折线块 + 10% 浅色破形块",
        "geometry_motifs": "4K 逐像素无锯齿大三角/折线碎裂迷彩（瑞典 M90 / 俄军苏-57 / 现代数码风）、低可视编号",
        "desc": "利用 ShaderNode Position 逐像素数学切割生成绝对锐利的 4K 几何碎裂迷彩，彻底告别低清锯齿与原版油污。",
        "notes": [
            "首上斜面：多角度锐利几何碎裂迷彩无缝跨面板延伸 + 低可视战术编号",
            "左右侧甲：3–4 色冷暖平衡破形几何块 + 干净半哑光无脏斑烤漆质感",
            "炮塔与武器：连贯碎裂迷彩覆盖炮塔与炮管 + 细节螺丝/焊缝保留原版法线",
            "车尾与轮组：全车统一迷彩收尾 + 纯黑低反光橡胶胎与半哑战术涂装轮毂",
        ],
    },
    "historical_realistic": {
        "label": "历史写实 · 原厂战损",
        "category": "写实军事",
        "recommended_pbr": "weathered_matte",
        "alt_pbr": ["desert_dusty", "tactical_satin"],
        "palette_rule": "75% 考证军用标准主漆 + 15% 战术识别带/双色迷彩 + 10% 棱边露钢与真实阴影",
        "geometry_motifs": "考证部队 tactical number、识别白带/条纹、强 3D AO 缝隙积灰、金属棱角轻微掉漆露钢",
        "desc": "还原真实部队历史涂装与干净写实旧化，保留全部 4K 铆钉焊缝法线，同时清除游戏自带的低分辨率糊斑。",
        "notes": [
            "首上斜面：考证军用标准底漆 + 真实 3D AO 焊缝压深 + 棱角露钢微旧化",
            "左右侧甲：历史战术编号与部队徽章（严格避开镜像 UV 倒字）+ 哑光质感",
            "炮塔与武器：炮塔战术标号/识别带 + 炮口熏黑自然过渡 + 裸金属机枪件",
            "车尾与轮组：排气管与散热网自然加深 + 重哑光防滑橡胶胎与军用涂装轮毂",
        ],
    },
    "stealth_blackgold": {
        "label": "暗夜黑武士 · 极简黑金",
        "category": "极简奢华",
        "recommended_pbr": "carbon_stealth",
        "alt_pbr": ["gloss_metallic", "anodized_titanium"],
        "palette_rule": "80% 暗夜碳黑/曜石黑 + 12% 深枪灰结构层 + 8% 香槟金/赤红极细切边",
        "geometry_motifs": "通体曜石黑多层级反光差（哑光黑 vs 抛光黑）、极细香槟金棱线与徽章、零冗余视觉噪点",
        "desc": "以“同色不同光泽”的极简黑武士美学为核心，通过碳黑与亮黑层次叠加极细镜面金线打造高级压迫感。",
        "notes": [
            "首上斜面：深邃碳黑主甲 + 亮黑几何切块 + 极细镜面香槟金棱边勾勒",
            "左右侧甲：极简暗夜一体化侧裙 + 烫金极细标识/剪影 + 无杂乱图案",
            "炮塔与武器：曜石黑炮塔配镜面香槟金炮口环与同心微徽章",
            "车尾与轮组：全黑低反光橡胶胎 + 暗枪灰锻造轮毂配极细香槟金外唇环",
        ],
    },
    "bare_metal_ace": {
        "label": "王牌银翼 · 原铝涂装",
        "category": "空战经典",
        "recommended_pbr": "bare_aluminum",
        "alt_pbr": ["gloss_metallic", "candy_clearcoat"],
        "palette_rule": "68% 多板色差拉丝原铝 + 20% 机鼻/翼尖高可视识别色 + 12% 闪电带与王牌徽章",
        "geometry_motifs": "蒙皮分板轻微明度色差、防眩光哑黑机鼻罩、高可视赤红/宝蓝闪电翼尖带、垂直尾翼徽章",
        "desc": "专为空战飞机与金属原色载具打造，突出真实航空蒙皮金属反射、防眩光机鼻与高识别度王牌条纹。",
        "notes": [
            "机头与座舱：防眩光哑黑机鼻罩 + 金属蒙皮高光反射 + 机鼻王牌识别色",
            "机身与进气道：拉丝原铝蒙皮分板微色差 + 贯通机身闪电条纹与战术编号",
            "主翼与尾翼：高可视翼尖识别带 + 垂直尾翼主题/角色徽章 + Alpha=255 规范",
            "起落架与战损：全金属起落架支柱 + 哑黑机轮 + 可选同步输出 _dmg 战损贴图",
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
            "alt_pbr": v["alt_pbr"],
            "palette_rule": v["palette_rule"],
            "desc": v["desc"],
        }
        for k, v in LIVERY_STYLES.items()
    }


def resolve_style_combo(style=None, pbr_preset=None):
    """
    解析“涂装流派 × PBR 材质预设”自由组合：
    - 仅指定 style 时，自动采用该流派的 recommended_pbr
    - 同时指定 style 与 pbr_preset 时，允许任意跨风格自由混搭
    """
    st_key = style or "itasha_clean"
    st = get_livery_style(st_key)
    pbr_key = pbr_preset or st["recommended_pbr"]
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
    """超椭圆柔和羽化蒙版，将立绘自然过渡至车体涂装背景。"""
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


def isolate_projection_masks(m_left, m_right, m_front, m_rear, m_lfull, m_rfull, wheel_mask=None, dil_lr=9, dil_wheel=15):
    """
    100% 隔离左右镜像共享 UV 与轮胎/轮毂共享 UV，避免镜像倒字与轮毂串图。
    返回 (m_l, m_r, m_f, m_b, art_union)
    """
    k_lr = np.ones((dil_lr, dil_lr), np.uint8)
    rfull_dil = cv2.dilate((m_rfull > 0.25).astype(np.uint8), k_lr).astype(np.float32)
    lfull_dil = cv2.dilate((m_lfull > 0.25).astype(np.uint8), k_lr).astype(np.float32)

    if wheel_mask is not None:
        k_w = np.ones((dil_wheel, dil_wheel), np.uint8)
        not_wheel = 1.0 - cv2.dilate((wheel_mask > 0.12).astype(np.uint8), k_w).astype(np.float32)
    else:
        not_wheel = 1.0

    m_l = cv2.GaussianBlur(np.clip(m_left  * (1.0 - rfull_dil) * not_wheel, 0.0, 1.0), (5, 5), 0)
    m_r = cv2.GaussianBlur(np.clip(m_right * (1.0 - lfull_dil) * not_wheel, 0.0, 1.0), (5, 5), 0)
    lr_u = np.clip(m_l + m_r, 0.0, 1.0)
    m_f = cv2.GaussianBlur(np.clip(m_front * (1.0 - lr_u) * not_wheel, 0.0, 1.0), (7, 7), 0)
    m_b = cv2.GaussianBlur(np.clip(m_rear  * (1.0 - np.clip(lr_u + m_f, 0.0, 1.0)) * not_wheel, 0.0, 1.0), (7, 7), 0)
    art_union = np.clip(m_l + m_r + m_f + m_b, 0.0, 1.0)
    return m_l, m_r, m_f, m_b, art_union


def apply_3d_ao_and_edge(
    col, ao_3d, micro_hi, edge_wear=None, art_mask=None,
    preset=None, ao_base=None, ao_art=None, gamma=None,
    edge_strength=None, edge_col=None
):
    """合成 Cycles 真实 3D AO、高频铆钉微细节与装甲棱角金属倒角高光。"""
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


def write_dx9_dds(rgb_or_bgra, out_path, is_bgra=False, vehicle_type="ground", alpha_val=None):
    """
    输出战雷 100% 兼容的 128 字节经典 DX9 A8R8G8B8 未压缩 DDS（无 DX10 扩展头）。
    - ground 陆战载具 _c.dds 自动采用 alpha_val=0（100% 覆盖默认平铺迷彩）
    - air 空战载具 _c.dds 自动采用 alpha_val=255（避免透明蒙版异常）
    """
    if alpha_val is None:
        alpha_val = 0 if vehicle_type == "ground" else 255

    if not is_bgra:
        h, w, _ = rgb_or_bgra.shape
        u8 = np.clip(rgb_or_bgra * 255.0, 0, 255).astype(np.uint8)
        bgra = np.empty((h, w, 4), dtype=np.uint8)
        bgra[:, :, 0] = u8[:, :, 2]
        bgra[:, :, 1] = u8[:, :, 1]
        bgra[:, :, 2] = u8[:, :, 0]
        bgra[:, :, 3] = alpha_val
    else:
        bgra = rgb_or_bgra
        h, w, _ = bgra.shape

    dwFlags = 0x1 | 0x2 | 0x4 | 0x8 | 0x1000 | 0x20000
    header = b'DDS ' + struct.pack(
        '<7I11I8I5I',
        124, dwFlags, h, w, w * 4, 0, 1,
        *((0,) * 11),
        32, 0x41, 0, 32, 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000,
        0x1000, 0, 0, 0, 0
    )
    with open(out_path, 'wb') as f:
        f.write(header)
        f.write(bgra.tobytes())
    print(f"WROTE DX9 DDS: {os.path.basename(out_path)} ({w}x{h}, {os.path.getsize(out_path)//1024} KB)")


def build_normal_dds_from_preset(
    norm_png_path, mr_png_path, out_n_path, target_size,
    preset="gloss_porcelain",
    accent_mask=None, dark_mask=None, art_mask=None,
    metal_mask=None, hub_mask=None, rubber_mask=None, wood_mask=None,
    edge_mask=None, flip_normal_y=False
):
    """
    基于 wt-unpack 导出的 *_n_normal.png 与 *_n_metal_rough.png，按声明式 PBR 预设无损重构 DX9 _n.dds。
    """
    p = get_pbr_preset(preset) if isinstance(preset, str) else preset
    tw, th = target_size
    n_rgb = np.array(Image.open(norm_png_path).convert('RGB').resize((tw, th), Image.Resampling.LANCZOS), dtype=np.uint8)
    mr_rgb = np.array(Image.open(mr_png_path).convert('RGB').resize((tw, th), Image.Resampling.LANCZOS), dtype=np.float32)

    orig_met = mr_rgb[:, :, 2]
    orig_sm = 255.0 - mr_rgb[:, :, 1]
    r_micro = (orig_sm - cv2.GaussianBlur(orig_sm, (0, 0), sigmaX=8)) * 0.08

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

    # 原生裸金属件 + 倒角高光 + 自定义金属件
    bare = np.clip((orig_met - 180.0) / 35.0, 0.0, 1.0)
    m_all = bare
    if edge_mask is not None:
        m_all = np.clip(m_all + edge_mask * 0.45 * (1.0 - (art_mask if art_mask is not None else 0.0)), 0.0, 1.0)
    if metal_mask is not None:
        m_all = np.clip(np.maximum(m_all, metal_mask), 0.0, 1.0)
    _apply(m_all, p["metal"])

    # 橡胶胎优先覆盖（避免胎面泛塑料高光），随后叠加金属轮毂与镜面光环
    _apply(rubber_mask, p["rubber"])
    _apply(wood_mask, p["wood"])
    _apply(hub_mask, p["hub"])
    if metal_mask is not None and hub_mask is not None:
        _apply(np.clip(metal_mask * hub_mask, 0.0, 1.0), p["metal"])

    ny = (255 - n_rgb[:, :, 1]) if flip_normal_y else n_rgb[:, :, 1]
    bgra = np.empty((th, tw, 4), dtype=np.uint8)
    bgra[:, :, 0] = np.clip(B, 0, 248).astype(np.uint8)    # B = Metallic
    bgra[:, :, 1] = ny                                      # G = NormalY
    bgra[:, :, 2] = np.clip(R, 12, 248).astype(np.uint8)   # R = Smoothness
    bgra[:, :, 3] = n_rgb[:, :, 0]                         # A = NormalX
    write_dx9_dds(bgra, out_n_path, is_bgra=True)


def write_skin_blk(skin_dir, unit_id, tex_prefixes, vehicle_type="ground", include_dmg=False):
    """
    自动生成 <unit_id>.blk：
      - ground: 替换每个前缀的 _c* 与 _n*
      - air:    替换 _a* / _c* 与 _n*，可选附加 _a_dmg* / _c_dmg* / _n_dmg* 战损贴图槽
    """
    lines = ['name:t="user"', '']
    for p in tex_prefixes:
        if vehicle_type == "air":
            pairs = [(f"{p}_a*", f"{p}_a.dds"), (f"{p}_n*", f"{p}_n.dds")]
            if include_dmg:
                pairs.extend([(f"{p}_a_dmg*", f"{p}_a_dmg.dds"), (f"{p}_n_dmg*", f"{p}_n_dmg.dds")])
        else:
            pairs = [(f"{p}_c*", f"{p}_c.dds"), (f"{p}_n*", f"{p}_n.dds")]
        for frm, to in pairs:
            lines.append('replace_tex{')
            lines.append(f'  from:t="{frm}"')
            lines.append(f'  to:t="{to}"')
            lines.append('}')
            lines.append('')
    out_blk = os.path.join(skin_dir, f"{unit_id}.blk")
    with open(out_blk, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print(f"WROTE BLK: {out_blk}")


def _cli():
    ap = argparse.ArgumentParser(description="Inspect built-in War Thunder livery styles and PBR presets.")
    ap.add_argument("--list-styles", action="store_true", help="List all 8 livery styles and 10 PBR presets")
    ap.add_argument("--json", action="store_true", help="Output as JSON")
    args = ap.parse_args()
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
            print(f"  {k:22s} | {v['label']} | 默认PBR={v['recommended_pbr']} | {v['desc']}")
        print(f"\n=== PBR Surface Presets ({len(PBR_PRESETS)}) ===")
        for k, v in PBR_PRESETS.items():
            print(f"  {k:20s} | {v['label']} | base=R{int(v['base'][0])}/B{int(v['base'][1])} | {v['desc']}")
    else:
        ap.print_help()


if __name__ == "__main__":
    _cli()
