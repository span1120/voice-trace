"""Unit tests for v1.9 cross-source consensus floor (no GPU / model weights needed).

Run:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import unittest

from core.scoring import _evaluate_song_consensus_floor


def _dual(a4: float, a4_cov: float, spectra: float, spectra_cov: float, sofia: float, fused: float = 50.0) -> dict:
    """Build the minimal dual-view structure consumed by the consensus-floor rule."""
    n = 100
    return {
        "applicable": True,
        "views": {
            "vocals": {
                "fused_p_ai_pct": fused,
                "models": {
                    "aasist4": {
                        "p_fake_pct": a4,
                        "n_windows": n,
                        "windows_above_half": round(a4_cov),
                    },
                    "spectra": {
                        "p_fake_pct": spectra,
                        "n_windows": n,
                        "windows_above_half": round(spectra_cov),
                    },
                    "sofia": {"p_fake_pct": sofia},
                },
            }
        },
    }


def _music(p_ai: float = 0.9999, available: bool = True) -> dict:
    return {"available": available, "p_ai": p_ai}


class ConsensusFloorTest(unittest.TestCase):
    def _run(self, dual, music=None, content_type="song", duration=18.4, before=64.66):
        return _evaluate_song_consensus_floor(
            dual,
            music if music is not None else _music(),
            content_type,
            duration,
            before,
        )

    def test_strong_applies_floor_when_diluted(self):
        # Pattern of 4322: AASIST4 vocals very strong, Spectra low, AST-Music high.
        dual = _dual(a4=95.94, a4_cov=100.0, spectra=18.88, spectra_cov=12.5, sofia=53.35, fused=76.55)
        out = self._run(dual, before=64.66)
        self.assertEqual(out["matched"], "strong")
        self.assertTrue(out["applied"])
        self.assertEqual(out["floor_pct"], 86.0)
        self.assertEqual(out["after_pct"], 86.0)
        self.assertAlmostEqual(out["delta_pct"], 21.34, places=2)
        self.assertEqual(out["checks"]["aasist_vocals_pct"], 95.94)
        self.assertEqual(out["checks"]["ast_music_pct"], 99.99)

    def test_strong_does_not_change_score_above_floor(self):
        dual = _dual(a4=98.03, a4_cov=100.0, spectra=53.78, spectra_cov=65.0, sofia=64.58)
        out = self._run(dual, before=87.5)
        self.assertEqual(out["matched"], "strong")
        self.assertFalse(out["applied"])
        self.assertEqual(out["after_pct"], 87.5)
        self.assertEqual(out["delta_pct"], 0.0)

    def test_strong_requires_ast_music_support(self):
        # AASIST4 + SOFIA are strong, but AST-Music rejects; should not trigger.
        dual = _dual(a4=96.0, a4_cov=100.0, spectra=84.0, spectra_cov=100.0, sofia=55.0)
        out = self._run(dual, music=_music(0.0005), before=86.82)
        self.assertIsNone(out["matched"])
        self.assertFalse(out["applied"])
        self.assertEqual(out["after_pct"], 86.82)

    def test_strong_requires_sofia_not_opposing(self):
        # SOFIA below 45% blocks strong; if Spectra also low, convergent also fails.
        dual = _dual(a4=95.0, a4_cov=100.0, spectra=20.0, spectra_cov=10.0, sofia=30.0)
        out = self._run(dual, before=60.0)
        self.assertIsNone(out["matched"])
        self.assertFalse(out["applied"])
        self.assertEqual(out["after_pct"], 60.0)

    def test_convergent_applies_74_floor(self):
        # Pattern of f969: moderate strong AASIST4 + moving Spectra/SOFIA + high AST-Music.
        dual = _dual(a4=69.04, a4_cov=71.4, spectra=51.16, spectra_cov=57.1, sofia=56.79, fused=61.62)
        out = self._run(dual, music=_music(0.995), before=49.69)
        self.assertEqual(out["matched"], "convergent")
        self.assertTrue(out["applied"])
        self.assertEqual(out["floor_pct"], 74.0)
        self.assertEqual(out["after_pct"], 74.0)
        self.assertAlmostEqual(out["delta_pct"], 24.31, places=2)

    def test_real_guard_ast_music_alone_cannot_trigger(self):
        # Pattern of f5f5: AST-Music says 99.51%, but AASIST4/Spectra do not support.
        dual = _dual(a4=55.77, a4_cov=43.8, spectra=1.08, spectra_cov=12.5, sofia=55.33, fused=24.55)
        out = self._run(dual, music=_music(0.9951), before=25.58)
        self.assertIsNone(out["matched"])
        self.assertFalse(out["applied"])
        self.assertEqual(out["after_pct"], 25.58)

    def test_boundaries_and_exclusions(self):
        dual = _dual(a4=95.94, a4_cov=100.0, spectra=18.88, spectra_cov=12.5, sofia=53.35)
        # Non-song is never calibrated.
        out = self._run(dual, content_type="speech", before=60.0)
        self.assertIsNone(out["matched"])
        # Duration below 12 s is excluded.
        out = self._run(dual, duration=11.99, before=60.0)
        self.assertIsNone(out["matched"])
        # Missing whole-track model is excluded.
        out = self._run(dual, music={"available": False, "p_ai": None}, before=60.0)
        self.assertIsNone(out["matched"])
        # Missing dual-view is excluded.
        out = self._run(None, before=60.0)
        self.assertIsNone(out["matched"])
        # Exactly at floor does not rewrite the score.
        out = self._run(dual, before=86.0)
        self.assertEqual(out["matched"], "strong")
        self.assertFalse(out["applied"])
        self.assertEqual(out["after_pct"], 86.0)


if __name__ == "__main__":
    unittest.main()