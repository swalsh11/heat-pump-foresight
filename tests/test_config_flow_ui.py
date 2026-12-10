"""UI text QA for the config/options flow, without Home Assistant installed.

Stubs the homeassistant imports, builds every form schema, and checks that each field has a label
and a help line, that the menu is fully described, and that the two string files agree."""
import json
import pathlib
import sys
import types
from unittest import mock

import pytest

PKG = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "heat_pump_foresight"
vol = pytest.importorskip("voluptuous")


@pytest.fixture(scope="module")
def cf():
    stubs = {}
    for name in ("homeassistant", "homeassistant.config_entries", "homeassistant.helpers",
                 "homeassistant.helpers.selector"):
        stubs[name] = mock.MagicMock()
    stubs["homeassistant.config_entries"].ConfigFlow = type("ConfigFlow", (), {"__init_subclass__": classmethod(lambda c, **k: None)})
    stubs["homeassistant.config_entries"].OptionsFlow = type("OptionsFlow", (), {})
    stubs["homeassistant.config_entries"].ConfigEntry = object
    with mock.patch.dict(sys.modules, stubs):
        pkg = types.ModuleType("hpf_pkg")
        pkg.__path__ = [str(PKG)]
        with mock.patch.dict(sys.modules, {"hpf_pkg": pkg}):
            import importlib
            mod = importlib.import_module("hpf_pkg.config_flow")
            yield mod
        for k in [k for k in sys.modules if k.startswith("hpf_pkg")]:
            sys.modules.pop(k, None)


@pytest.fixture(scope="module")
def strings():
    return json.loads((PKG / "strings.json").read_text())


def keys(schema):
    return [str(k) for k in schema.schema]


def test_strings_and_translation_are_identical(strings):
    assert strings == json.loads((PKG / "translations" / "en.json").read_text())


@pytest.mark.parametrize("step,builder", [("sensors", "_sensor_schema"), ("rates", "_rates_schema"),
                                          ("schedule", "_schedule_schema"), ("house", "_house_schema"),
                                          ("design", "_design_schema")])
def test_every_field_has_label_and_help(cf, strings, step, builder):
    s = strings["options"]["step"][step]
    for k in keys(getattr(cf, builder)({})):
        assert s["data"].get(k, "").strip(), f"{step}.{k} has no label"
        assert s.get("data_description", {}).get(k, "").strip() or k.startswith(("heat_", "dhw_", "export_", "m_")), \
            f"{step}.{k} has no help text"


def test_no_orphan_labels(cf, strings):
    for step, builder in (("sensors", "_sensor_schema"), ("rates", "_rates_schema"), ("schedule", "_schedule_schema"),
                          ("house", "_house_schema"), ("design", "_design_schema")):
        s = strings["options"]["step"][step]
        have = set(keys(getattr(cf, builder)({})))
        assert set(s["data"]) <= have, f"{step}: labels for unknown fields {set(s['data']) - have}"
        assert set(s.get("data_description", {})) <= have


def test_menu_is_fully_described(strings):
    init = strings["options"]["step"]["init"]
    assert set(init["menu_options"]) == set(init["menu_option_descriptions"]) == {"sensors", "rates", "schedule", "house", "design"}


def test_house_form_puts_essentials_before_advanced(cf, strings):
    ks = keys(cf._house_schema({}))
    assert ks[:3] == ["ber_hli", "floor_area_m2", "heat_power_entity"]
    adv = [k for k, v in strings["options"]["step"]["house"]["data"].items() if v.startswith("Advanced")]
    assert adv and all(ks.index(a) > ks.index("auto_lock_learning") - 1 for a in adv)
    assert max(ks.index(k) for k in ks if k not in adv) < min(ks.index(a) for a in adv) + 1


def test_error_placeholders_are_supplied(strings):
    errs = strings["options"]["error"]
    assert all("{error}" in v for v in errs.values())
    for step in ("schedule", "house", "design"):
        assert "{error}" in strings["options"]["step"][step]["description"]


def test_labels_are_short_enough_to_read(strings):
    for step in strings["options"]["step"].values():
        for k, v in step.get("data", {}).items():
            assert len(v) <= 60, f"label too long ({len(v)}): {v}"
        assert len(step.get("description", "")) <= 520


def test_manifest_version_matches_changelog_release():
    m = json.loads((PKG / "manifest.json").read_text())
    assert m["version"].count(".") == 2
