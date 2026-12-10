import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import dashboard  # noqa: E402


def test_view_file_loads_and_passes_offline_checks():
    assert dashboard.check_offline(dashboard.load_view()) == []


def test_broken_template_is_caught():
    v = dashboard.load_view()
    next(c for c in dashboard.cards(v) if c.get("type") == "markdown")["content"] = "{% if x %}oops"
    assert any("template" in p for p in dashboard.check_offline(v))


def test_wrong_view_type_is_caught():
    v = dashboard.load_view()
    v["type"] = "masonry"
    assert dashboard.check_offline(v)


def test_expected_entities_referenced():
    ents = dashboard.entities(dashboard.load_view())
    for e in ("sensor.anti_short_cycle_guardian", "sensor.hpf_shadow_status", "select.hpf_learning_mode"):
        assert e in ents


def test_no_hardcoded_secrets_or_hosts():
    txt = (dashboard.VIEW_FILE).read_text() + pathlib.Path(dashboard.__file__).read_text()
    assert "eyJ" not in txt and "192.168." not in txt
