import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "matlab" / "spicelib_api_compatibility.json"


def test_spicelib_matlab_manifest_names_existing_classes():
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["reference"] == {"spicelib": "1.6.4"}
    for family in manifest["families"]:
        assert family["python"].startswith("spicelib."), family
        assert family["python"].rsplit(".", 1)[-1] == family["matlab"].rsplit(".", 1)[-1], family
        class_name = family["matlab"].rsplit(".", 1)[-1]
        path = ROOT / "matlab" / "+ltspice" / f"{class_name}.m"
        assert path.is_file(), family
        assert (ROOT.parent / family["test"]).is_file(), family


def test_complete_flag_cannot_hide_partial_families():
    manifest = json.loads(MANIFEST.read_text())
    if manifest["complete"]:
        assert all(family["status"] == "covered" for family in manifest["families"])
