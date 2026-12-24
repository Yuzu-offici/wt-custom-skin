# wt-custom-skin · War Thunder 3D Precision Custom Skin Plugin

An open-source [Antigravity](https://antigravity.google) plugin that turns War Thunder custom skin creation (`UserSkins`) into a reproducible, 3D-accurate GPU pipeline powered by `wt-unpack`, Blender 4.x Cycles, declarative multi-zone PBR `_n.dds` synthesis, and classic DX9 `A8R8G8B8` export.

支持战争雷霆**陆战载具（坦克 / IFV / 轮式战车）**与**空战载具（飞机 / 直升机）**。

---

## Key Features

- **Zero-Hardcode Environment Discovery (`wt_env.py`)**: Automatically locates Steam `libraryfolders.vdf` / War Thunder, Blender 4.x (+ bundled Python), and `wt-unpack`, with a built-in `--doctor` diagnostic command.
- **Single-Command 3D Preprocessing (`prep_wt_vehicle.py`)**: Unpacks LOD 0 glTF + raw textures, maps all cross-slot textures (`SLOT_GROUPS`), measures left/right UV mirror overlap, auto-clusters wheel axle centers `(Xc, Zc)` and outer tire radius `R_tire`, pre-bakes 4K Cycles 3D AO & edge bevels, and outputs `vehicle_profile.json`.
- **Declarative Multi-Style & PBR Engine (`wt_skin_toolkit.py`)**:
  - **8 Livery Composition Styles × 10 PBR Surface Presets (80 free combinations)**:
    - Livery Styles: `itasha_clean`, `astral_elegance`, `cyber_mecha`, `racing_livery`, `splinter_camo`, `historical_realistic`, `stealth_blackgold`, `bare_metal_ace`;
    - PBR Presets: `gloss_porcelain`, `gloss_metallic`, `candy_clearcoat`, `ceramic_pastel`, `anodized_titanium`, `bare_aluminum`, `tactical_satin`, `carbon_stealth`, `weathered_matte`, `desert_dusty`;
  - Query all styles anytime with `python ./skills/wt-custom-skin/scripts/wt_skin_toolkit.py --list-styles`;
  - Reconstructs clean 4K/2K `_n.dds` directly from unpacked `*_n_normal.png` (preserving rivets/welds while eliminating stock dirt/oil blotches);
  - 100% UV mirror & wheel/hub bleed isolation (`isolate_projection_masks()`);
  - Ground (`Alpha=0`) & Air (`Alpha=255`, optional `_dmg` slots) 128-byte classic DX9 `A8R8G8B8` DDS writer.
- **BBox-Adaptive 6-View QA Renderer (`render_wt_6view.py`)**: Auto-computes 6 camera angles and studio lighting from `vehicle_profile.json`, links physical clearcoat vs. matte rubber masks, outputs a `3×2` verification sheet + inspectable `.blend`.
- **Image-Driven Style & Color Engine (`analyze_ref_style.py` + `make_concept_board.py`)**:
  - Accepts **1–4 player-provided reference images**, analyzes perceptual visual DNA in CIELAB/HSV (brightness, saturation, warm/cool balance, contrast, edge complexity), and automatically derives a **5-role vehicle engineering palette** (avoiding raw portrait skin tones on main armor) + **4-layer wheel/tire palette** + **Top-3 recommended (Style × PBR) proposals**;
  - Outputs both a `1920×1080` visual concept board and a machine-readable `*_blueprint.json` directly consumable by Blender 3D baking scripts (`wt_skin_toolkit.load_design_blueprint()`).
- **Interactive Visual Handbook (`skills/wt-custom-skin/resources/handbook.html`)**: Includes an interactive 8×10 style mixer, prompt builder, and live PBR shader preview. Works both inside Antigravity's side pane and standalone in any desktop browser or GitHub Pages.
- **Chinese User Guide**: [docs/USER_GUIDE.md](./docs/USER_GUIDE.md)

---

## Prerequisites

Third-party binaries are **not** bundled in this repository. Please install them separately:

1. **War Thunder** (Steam or standalone client)
2. **Blender 4.2 LTS+** — [blender.org/download/lts/4-2](https://www.blender.org/download/lts/4-2/)
3. **`wt-unpack`** — exports `.grp` / `.dxp.bin` directly to glTF 2.0 + clean PNG textures
4. **Python packages** (install into Blender's bundled Python if system Python is read-only): `Pillow`, `numpy`, `opencv-python`
5. *(Optional)* **`dsh-blender` MCP plugin** — enables managed GPU background jobs (`blender_run`) and live GUI viewport attachment.

---

## Installation (Antigravity Plugin)

### Windows (PowerShell)
```powershell
git clone https://github.com/Yuzu-offici/wt-custom-skin.git
cd wt-custom-skin
.\install.ps1
```

### Manual (macOS / Linux / Windows)
Copy the repository folder to:
- Windows: `%USERPROFILE%\.gemini\config\plugins\wt-custom-skin\`
- macOS / Linux: `~/.gemini/config/plugins/wt-custom-skin/`

### Optional Local Configuration
If auto-discovery does not find your custom install path, copy `config.example.json` to `config.json` (or `~/.gemini/config/wt-custom-skin.json`) or set environment variables:
- `WT_GAME_DIR`
- `WT_WORK_DIR`
- `WT_BLENDER_EXE`
- `WT_UNPACK_EXE`

Run the health check:
```powershell
python .\skills\wt-custom-skin\scripts\wt_env.py --doctor
```

---

## Quick Start

```powershell
# 1. Environment check
python .\skills\wt-custom-skin\scripts\wt_env.py --doctor

# 2. Unpack & 3D diagnose any ground/air vehicle (generates vehicle_profile.json + 4K AO)
python .\skills\wt-custom-skin\scripts\prep_wt_vehicle.py --unit it_freccia --model freccia --vehicle-type ground

# 3. Analyze player reference image(s) -> auto-derive style, engineering palette & concept board
python .\skills\wt-custom-skin\scripts\analyze_ref_style.py --ref reference.jpg --out-json design_blueprint.json
python .\skills\wt-custom-skin\scripts\make_concept_board.py --ref reference.jpg --style auto --pbr-preset auto --out concept_board.png

# (Optional) Or inspect all 8x10 built-in presets and override manually
python .\skills\wt-custom-skin\scripts\wt_skin_toolkit.py --list-styles
python .\skills\wt-custom-skin\scripts\make_concept_board.py --ref reference.jpg --style racing_livery --pbr-preset candy_clearcoat --out concept_board.png

# 4. After baking & compositing via wt_skin_toolkit.py, run 6-view GPU QA render
blender -b --python .\skills\wt-custom-skin\scripts\render_wt_6view.py -- `
  --profile vehicle_profile.json --final-dir final_png --out-dir renders_6view --out-blend preview.blend --gloss
```

In War Thunder's hangar, select your generated folder under **UserSkins** and press **`Alt + F9`** to hot-reload.

---

## Repository Structure

```text
wt-custom-skin/
├── plugin.json
├── README.md
├── LICENSE
├── .gitignore
├── config.example.json
├── install.ps1
├── assets/
│   └── logo.svg
├── rules/
│   └── AGENTS.md
└── skills/
    └── wt-custom-skin/
        ├── SKILL.md
        ├── references/
        │   ├── wt_dds_pbr_spec.md
        │   ├── aircraft_dds_spec.md
        │   └── blender_3d_pitfalls.md
        ├── resources/
        │   └── handbook.html
        └── scripts/
            ├── wt_env.py
            ├── analyze_ref_style.py
            ├── prep_wt_vehicle.py
            ├── wt_skin_toolkit.py
            ├── render_wt_6view.py
            └── make_concept_board.py
```

---

## License & Legal Notice

- Plugin source code and documentation are released under the **MIT License** ([LICENSE](./LICENSE)).
- This repository contains **no** copyrighted game assets, unpacked models, textures, or third-party character artwork. War Thunder is a trademark of Gaijin Entertainment.
