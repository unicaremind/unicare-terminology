import os
from pathlib import Path
import pytest

from unicare_terminology.importers.atc import parse_atc_release


def test_atc_release_available_and_hierarchical():
    raw_path = os.environ.get("TERMINOLOGY_ATC_PATH", "").strip()
    if not raw_path:
        pytest.skip("TERMINOLOGY_ATC_PATH not configured (licensed external release)")
    release_path = Path(raw_path)
    if not release_path.is_file():
        pytest.skip(f"ATC release file not present at {release_path}")
    rows = parse_atc_release(release_path)
    assert len(rows) > 7000
    assert any(r.code == "J05AF06" and r.level == 5 for r in rows)
    # A parent is the previous level's width, not code[:-1]: ATC levels are
    # 1,3,4,5,7 characters, so J05AF06's parent is J05AF and 'J05AF0' is not a code.
    assert any(r.code == "J05AF06" and r.parent == "J05AF" for r in rows)
    codes = {r.code for r in rows}
    assert not [r.code for r in rows if r.parent and r.parent not in codes]
    assert sorted(r.code for r in rows if r.parent is None) == [
        "A", "B", "C", "D", "G", "H", "J", "L", "M", "N", "P", "R", "S", "V",
    ]
