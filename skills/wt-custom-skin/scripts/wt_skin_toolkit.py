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
import json
import os
import re
import struct
import numpy as np
import cv2
from PIL import Image


# ======================== 声明式 12 套 PBR 漆面材质预设 ========================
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
    "air_itasha_silk": {
        "label": "航空丝缎痛机漆",
        "category": "空战专用",
        "sample_hex": "#DCE6F2",
        "desc": "空战强光校准丝缎航空漆（高空直射不过曝泛白，保留机翼立绘通透度 × 哑光雷达罩 × 高金属尾喷口）",
        "base":     (174.0, 34.0),
        "accent":   (182.0, 62.0),
        "dark":     (78.0,  6.0),     # 雷达罩 / 防眩光罩哑光
        "art":      (188.0, 20.0),    # 机背与垂尾立绘区：丝缎高光不反白遮脸
        "metal":    (230.0, 232.0),   # 尾喷口 / 航炮口 / 起落架支柱裸金属
        "hub":      (192.0, 168.0),
        "rubber":   (42.0,  4.0),
        "wood":     (64.0,  0.0),
        "ao_base":  0.38,
        "ao_art":   0.10,
        "gamma":    0.97,
        "edge_strength": 0.10,
        "edge_col": (0.90, 0.94, 0.98),
    },
    "air_stealth_ram": {
        "label": "五代机吸波隐身",
        "category": "空战专用",
        "sample_hex": "#545A62",
        "desc": "参照实机 F-35/J-20 吸波涂层（RAM）实测校准：细腻半哑低金属（R=114/B=32）× 锯齿口盖光泽层次",
        "base":     (114.0, 32.0),
        "accent":   (132.0, 48.0),
        "dark":     (84.0,  14.0),
        "art":      (148.0, 22.0),
        "metal":    (216.0, 226.0),
        "hub":      (144.0, 96.0),
        "rubber":   (38.0,  3.0),
        "wood":     (54.0,  0.0),
        "ao_base":  0.46,
        "ao_art":   0.18,
        "gamma":    1.00,
        "edge_strength": 0.12,
        "edge_col": (0.76, 0.80, 0.85),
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


def write_dx9_dds(rgb_or_bgra, out_path, is_bgra=False, vehicle_type="ground", alpha_val=None, alpha_mask=None):
    """
    输出战雷 100% 兼容的 128 字节经典 DX9 A8R8G8B8 未压缩 DDS（无 DX10 扩展头）。
    - ground 陆战载具 _c.dds 自动采用 alpha_val=0（100% 覆盖默认平铺迷彩）
    - air 空战载具 _c.dds / _a.dds 自动采用 alpha_val=255（完全不透明）
    - alpha_mask: 可选 2D uint8/float [0..1] 阵列，用于 net_* 铁丝网/伪装网/光学镜片保留原始镂空 Alpha！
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

    dwFlags = 0x1 | 0x2 | 0x4 | 0x8 | 0x1000 | 0x20000
    header = b'DDS ' + struct.pack(
        '<7I11I8I5I',
        124, dwFlags, h, w, w * 4, 0, 1,
        *((0,) * 11),
        32, 0x41, 0, 32, 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000,
        0x1000, 0, 0, 0, 0
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(header)
        f.write(bgra.tobytes())
    print(f"WROTE DX9 DDS: {os.path.basename(out_path)} ({w}x{h}, {os.path.getsize(out_path)//1024} KB)")


def build_normal_dds_from_preset(
    norm_png_path, mr_png_path, out_n_path, target_size,
    preset="gloss_porcelain",
    accent_mask=None, dark_mask=None, art_mask=None,
    metal_mask=None, hub_mask=None, rubber_mask=None, wood_mask=None,
    edge_mask=None, mech_preserve_mask=None, flip_normal_y=False
):
    """
    基于 wt-unpack 导出的 *_n_normal.png 与 *_n_metal_rough.png，按声明式 PBR 预设无损重构 DX9 _n.dds。
    若传入 mech_preserve_mask（空战起落架舱/尾喷口等机械保护区），则在该区域平滑保留原版金属度与光滑度。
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

    # 橡胶胎优先覆盖，随后叠加金属轮毂与镜面光环
    _apply(rubber_mask, p["rubber"])
    _apply(wood_mask, p["wood"])
    _apply(hub_mask, p["hub"])
    if metal_mask is not None and hub_mask is not None:
        _apply(np.clip(metal_mask * hub_mask, 0.0, 1.0), p["metal"])

    # 空战机械内腔/尾喷口保护区：平滑保留原版金属度与光滑度
    if mech_preserve_mask is not None:
        mp = np.clip(mech_preserve_mask, 0.0, 1.0)
        R = R * (1.0 - mp) + orig_sm * mp
        B = B * (1.0 - mp) + orig_met * mp

    ny = (255 - n_rgb[:, :, 1]) if flip_normal_y else n_rgb[:, :, 1]
    nx = n_rgb[:, :, 0]
    norm_str = float(p.get("normal_strength", 1.0)) if isinstance(p, dict) else 1.0
    if norm_str < 0.99:
        # Preserve bold armor panel seams & rivets while smoothing tiny gritty paint-chip micro-noise under gloss clearcoats
        nx_f = cv2.bilateralFilter(nx, d=5, sigmaColor=22, sigmaSpace=5).astype(np.float32)
        ny_f = cv2.bilateralFilter(ny, d=5, sigmaColor=22, sigmaSpace=5).astype(np.float32)
        nx = np.clip(128.0 + (nx_f - 128.0) * norm_str, 0, 255).astype(np.uint8)
        ny = np.clip(128.0 + (ny_f - 128.0) * norm_str, 0, 255).astype(np.uint8)
    bgra = np.empty((th, tw, 4), dtype=np.uint8)
    bgra[:, :, 0] = np.clip(B, 0, 248).astype(np.uint8)    # B = Metallic
    bgra[:, :, 1] = ny                                      # G = NormalY
    bgra[:, :, 2] = np.clip(R, 12, 248).astype(np.uint8)   # R = Smoothness
    bgra[:, :, 3] = nx                                      # A = NormalX
    write_dx9_dds(bgra, out_n_path, is_bgra=True)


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


def _cli():
    ap = argparse.ArgumentParser(description="Inspect built-in War Thunder livery styles and PBR presets.")
    ap.add_argument("--list-styles", action="store_true", help="List all 8 livery styles and 12 PBR presets")
    ap.add_argument("--parse-blk", default=None, help="Parse a War Thunder template .blk file and print detected texture slots")
    ap.add_argument("--json", action="store_true", help="Output as JSON")
    args = ap.parse_args()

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
