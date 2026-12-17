"""The frozen Windows programs must carry the modules Freefall loads by name.

`providers/__init__.py`, `decide/__init__.py` and `live/__init__.py` each pick a
module with `importlib.import_module(f"{__name__}.{name}")`, which PyInstaller's
static analysis cannot see. Without `collect_submodules("freefall")` in the spec
every provider answered "not available in this build", so the packaged app could
not reach any model at all -- the CLI still captured the screen and read the
element table, then failed in the planner.
"""

from __future__ import annotations

from pathlib import Path

import freefall.providers as providers

SPECS = Path(__file__).resolve().parents[1] / "scripts" / "windows"


def test_every_vendor_names_a_provider_module_that_exists():
    package = Path(providers.__file__).parent
    for vendor, module in providers.VENDORS.items():
        assert (package / f"{module}.py").is_file(), vendor


def test_the_windows_specs_bundle_the_subpackages_loaded_by_name():
    for name in ("freefall.spec", "freefall-onefile.spec"):
        text = (SPECS / name).read_text(encoding="utf-8")
        assert 'collect_submodules("freefall")' in text, name
