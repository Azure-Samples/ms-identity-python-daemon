import pytest

from maintenance.updater import MANIFESTS, decide, discover, implement


def test_independent_manifests(tmp_path):
    for path in MANIFESTS:
        manifest = tmp_path / path
        manifest.parent.mkdir()
        manifest.write_bytes(b"requests>=2,<3\nmsal>=1.28,<2\n")
    current = discover(tmp_path)
    decisions = decide(current, "1.29.0", ">=3.7", {MANIFESTS[1]})
    assert list(decisions.values()) == ["update", "overlap"]
    implement(tmp_path, dict(current=current, decisions=decisions, evidence={"version": "1.29.0"}))
    assert list(discover(tmp_path).values()) == ["1.29.0", "1.28"]
    assert decide({MANIFESTS[0]: "1.29"}, "1.29.0", ">=3.7", set()) == {MANIFESTS[0]: "current"}
    (tmp_path / MANIFESTS[1]).unlink()
    with pytest.raises(ValueError, match="inventory"):
        discover(tmp_path)


@pytest.mark.parametrize("version,requires", [
    ("1.29.0", ">=3.10"), ("1.29.0", ""), ("1.28.1rc1", ">=3.7"),
    ("2.0.0", ">=3.7"), ("1.27.0", ">=3.7")])
def test_unqualified_candidate_blocks(version, requires):
    with pytest.raises(ValueError):
        decide({MANIFESTS[0]: "1.28"}, version, requires, set())
