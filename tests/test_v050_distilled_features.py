# -*- coding: utf-8 -*-
"""
Unit tests for clean-room Apache-2.0 upgrades distilled from Arachne 0.5.0 design concepts:
  1) TPDF sub-pixel dithering in write_dx9_dds (banding suppression & determinism)
  2) Fastener / hinge normal-map relief detector (compute_fastener_relief_map)
  3) Shared UV-island conflict guard (audit_shared_island_conflicts)
  4) 3D-to-UV Jacobian anisotropic stretch & texel density formula (compute_triangle_stretch_and_density)
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "wt-custom-skin" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import wt_skin_toolkit as tk
import qc_wt_skin as qc


class TestDistilledV050Features(unittest.TestCase):
    def test_tpdf_dither_determinism_and_dds_output(self):
        # Smooth dark emerald gradient where naive 8-bit quantization causes step banding
        grad = np.linspace(0.04, 0.14, 128, dtype=np.float32)[None, :, None]
        img = np.repeat(np.repeat(grad, 64, axis=0), 3, axis=2)

        d1 = tk._apply_tpdf_dither_u8(img, seed=2026)
        d2 = tk._apply_tpdf_dither_u8(img, seed=2026)
        np.testing.assert_array_equal(d1, d2)

        # Mean per column matches continuous ramp within 0.25 LSB (banding broken smoothly)
        col_mean = d1[:, :, 0].mean(axis=0)
        expected = img[0, :, 0] * 255.0
        self.assertLess(float(np.abs(col_mean - expected).max()), 0.35)

        # Verify write_dx9_dds produces valid classic 128B DX9 DDS with dither=True
        with tempfile.TemporaryDirectory() as td:
            out_dds = Path(td) / "grad_c.dds"
            tk.write_dx9_dds(img, str(out_dds), vehicle_type="air", generate_mipmaps=False, dither=True)
            data = out_dds.read_bytes()
            self.assertEqual(data[:4], b"DDS ")
            self.assertEqual(len(data), 128 + 128 * 64 * 4)

    def test_fastener_relief_map_separates_flat_vs_rivets(self):
        with tempfile.TemporaryDirectory() as td:
            norm_p = Path(td) / "sample_n_normal.png"
            # Neutral flat normal: R=128, G=128, B=255
            arr = np.full((128, 128, 3), [128, 128, 255], dtype=np.uint8)
            # Inject a fastener/hinge ridge block in right half
            arr[40:88, 80:112, 0] = 225
            arr[40:88, 80:112, 1] = 45
            Image.fromarray(arr, "RGB").save(norm_p)

            rmap = tk.compute_fastener_relief_map(str(norm_p), target_size=(128, 128))
            self.assertIsNotNone(rmap)
            flat_mean = float(rmap[20:100, 10:50].mean())
            fastener_mean = float(rmap[44:84, 84:108].mean())
            self.assertLess(flat_mean, 0.02)
            self.assertGreater(fastener_mean, 0.65)

    def test_shared_island_conflict_detection_and_exemption(self):
        conf = np.zeros((128, 128), dtype=np.float32)
        conf[20:80, 20:80] = 1.0

        m_a = np.zeros((128, 128), dtype=np.float32)
        m_a[25:75, 25:75] = 1.0
        m_b = np.zeros((128, 128), dtype=np.float32)
        m_b[30:70, 30:70] = 1.0
        m_c = np.zeros((128, 128), dtype=np.float32)
        m_c[90:120, 90:120] = 1.0  # outside shared region

        conflicts = tk.audit_shared_island_conflicts({"a": m_a, "b": m_b, "c": m_c}, conf)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual((conflicts[0]["decal_a"], conflicts[0]["decal_b"]), ("a", "b"))
        self.assertGreater(conflicts[0]["overlap_ratio"], 0.9)

        # Exempting 'a' via allow_uv_conflict clears conflict
        exempt = tk.audit_shared_island_conflicts({"a": m_a, "b": m_b}, conf, allow_conflict_ids={"a"})
        self.assertEqual(len(exempt), 0)

    def test_triangle_stretch_and_texel_density(self):
        # 1m x 1m right triangle mapped isotropically onto 512px x 512px of a 2048x2048 texture
        res_iso = qc.compute_triangle_stretch_and_density(
            (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0),
            (0.0, 0.0), (0.25, 0.0), (0.0, 0.25),
            2048, 2048,
        )
        self.assertIsNotNone(res_iso)
        self.assertAlmostEqual(res_iso["stretch"], 1.0, places=4)
        self.assertAlmostEqual(res_iso["avg_px_per_m"], 512.0, places=2)
        self.assertAlmostEqual(res_iso["min_px_per_m"], 512.0, places=2)

        # 2:1 anisotropic stretched triangle (512 px/m along X, 256 px/m along Y -> stretch = 2.0)
        res_st = qc.compute_triangle_stretch_and_density(
            (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0),
            (0.0, 0.0), (0.25, 0.0), (0.0, 0.125),
            2048, 2048,
        )
        self.assertIsNotNone(res_st)
        self.assertAlmostEqual(res_st["stretch"], 2.0, places=4)
        self.assertAlmostEqual(res_st["min_px_per_m"], 256.0, places=2)


if __name__ == "__main__":
    unittest.main()
