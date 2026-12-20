"""Tests for wiring the read-only official 1.4.54 baseline into wf.studio."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine"
for entry in (str(ROOT), str(ENGINE)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


def _load_run_studio():
    path = ROOT / "deploy" / "scripts" / "run_studio.py"
    spec = importlib.util.spec_from_file_location("wf_cdn_run_studio", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class StudioOfficialRootTest(unittest.TestCase):
    def test_studio_source_uses_explicit_official_root(self) -> None:
        import wf_enhancement_policy
        from wf.studio.source import StudioSource

        class FakeBaseline:
            def __init__(self, root, *, write_cache=False):
                self.root = Path(root)
                self.write_cache = write_cache

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cn"
            root.mkdir()
            source = StudioSource(view=None, official_root=root)
            with mock.patch.object(wf_enhancement_policy, "OfficialBaseline", FakeBaseline):
                baseline = source._official()
            self.assertIsInstance(baseline, FakeBaseline)
            self.assertEqual(baseline.root, root)
            self.assertFalse(baseline.write_cache)
            self.assertIsNone(source.baseline_error)

    def test_build_source_passes_official_root(self) -> None:
        from wf.studio.source import build_source

        class FakeView:
            manifest = Path("manifest.json")
            zips: list[Path] = []
            edges: list[dict] = []
            effective_version = "1.4.54"
            tip = "1.4.54"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cn"
            root.mkdir()
            with mock.patch("wf.view.manifest.ManifestView", return_value=FakeView()):
                source = build_source(
                    tip="1.4.54", manifest=Path(tmp) / "manifest.json",
                    official_root=root,
                )
            self.assertEqual(source.official_root, root)

    def test_run_studio_passes_official_root_argument(self) -> None:
        module = _load_run_studio()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = base / "store"
            static = base / "static"
            official = base / "cn"
            for directory in (store, static, official):
                directory.mkdir()
            (static / "index.html").write_text("<html></html>", encoding="utf-8")
            cmd = module._build_backend_command(
                store=store, static_root=static, base_version="1.4.54",
                origins=["https://cdn.example.invalid"], official_root=official,
            )
            index = cmd.index("--official-root")
            self.assertEqual(cmd[index + 1], str(official))
            cmd_without = module._build_backend_command(
                store=store, static_root=static, base_version="1.4.54",
                origins=["https://cdn.example.invalid"],
            )
            self.assertNotIn("--official-root", cmd_without)


if __name__ == "__main__":
    unittest.main()
