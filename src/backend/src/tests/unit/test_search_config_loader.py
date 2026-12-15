"""Invalid search_config.yaml is rejected with a logged warning, never silently replaced by defaults."""
from pathlib import Path
from unittest import mock

import pytest

from src.common import search_config_loader as loader_mod
from src.common.search_config_loader import SearchConfigLoader


def _load(tmp_path: Path, text: str):
    path = tmp_path / "search_config.yaml"
    path.write_text(text, encoding="utf-8")
    return SearchConfigLoader(config_path=path).load(force_reload=True)


def test_yaml_list_at_root_is_rejected_with_warning(tmp_path):
    with mock.patch.object(loader_mod.logger, "warning") as warn:
        with pytest.raises(ValueError, match="YAML mapping"):
            _load(tmp_path, "- a\n- b\n")
    assert warn.called and "not a YAML mapping" in warn.call_args[0][0]


def test_malformed_section_is_rejected_with_warning(tmp_path):
    with mock.patch.object(loader_mod.logger, "warning") as warn:
        with pytest.raises(ValueError, match="malformed section"):
            _load(tmp_path, "asset_types: [1, 2]\n")
    assert warn.called


def test_unknown_match_type_warns_and_defaults(tmp_path):
    with mock.patch.object(loader_mod.logger, "warning") as warn:
        cfg = _load(tmp_path, "asset_types:\n  data-product:\n    extra_fields:\n"
                              "      owner:\n        match_type: bogus\n")
    assert "data-product" in cfg.asset_types
    assert any("Unknown match_type" in c[0][0] for c in warn.call_args_list)


@pytest.mark.parametrize("broken", ["key: [unclosed\n", "- a\n- b\n", "asset_types: [1, 2]\n"])
def test_a_broken_hot_reload_keeps_the_last_good_config(tmp_path, broken):
    """A file broken after a good load (e.g. a hand edit) doesn't fail every search:
    the hot reload keeps the last good config and logs it; a fixed file is picked up
    again, and an explicit reload still reports the error."""
    import os

    path = tmp_path / "search_config.yaml"
    path.write_text("asset_types:\n  data-product:\n    enabled: false\n", encoding="utf-8")
    loader = SearchConfigLoader(config_path=path)
    good = loader.load()
    assert good.asset_types["data-product"].enabled is False

    path.write_text(broken, encoding="utf-8")
    os.utime(path, (1, (loader._last_modified or 0) + 10))
    with mock.patch.object(loader_mod.logger, "error") as err:
        assert loader.load() is good
        assert loader.load() is good  # noted once, not re-read on every call
    assert sum("last good config" in c[0][0] for c in err.call_args_list) == 1
    with pytest.raises(ValueError):
        loader.load(force_reload=True)

    path.write_text("asset_types:\n  data-product:\n    enabled: true\n", encoding="utf-8")
    os.utime(path, (1, (loader._last_modified or 0) + 10))
    assert loader.load().asset_types["data-product"].enabled is True


def test_a_broken_file_on_first_load_still_raises(tmp_path):
    path = tmp_path / "search_config.yaml"
    path.write_text("key: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid YAML"):
        SearchConfigLoader(config_path=path).load()


def test_save_keeps_comments_and_key_order(tmp_path):
    """Saving Settings must not drop the file's comments or reorder its keys."""
    text = (
        "# Search Configuration\n"
        "# Header kept across saves\n"
        "version: '1.0'\n"
        "# Ranking note: keep this line\n"
        "ranking:\n"
        "  primary_sort: relevance   # inline note\n"
        "  secondary_sort: title_asc\n"
        "  tertiary_sort: type_asc\n"
        "defaults:\n"
        "  fields:\n"
        "    title:\n"
        "      indexed: true\n"
        "      match_type: prefix\n"
        "      priority: 1\n"
        "      boost: 3.0\n"
        "    description:\n"
        "      indexed: true\n"
        "      match_type: substring\n"
        "      priority: 2\n"
        "      boost: 1.0\n"
        "    tags:\n"
        "      indexed: true\n"
        "      match_type: exact\n"
        "      priority: 3\n"
        "      boost: 1.0\n"
        "asset_types: {}\n"
    )
    path = tmp_path / "search_config.yaml"
    path.write_text(text, encoding="utf-8")
    loader = SearchConfigLoader(config_path=path)
    config = loader.load(force_reload=True)
    config.defaults.fields.title.boost = 7.5

    loader.save(config)

    saved = path.read_text(encoding="utf-8")
    assert "# Header kept across saves" in saved
    assert "# Ranking note: keep this line" in saved
    assert "# inline note" in saved
    assert "boost: 7.5" in saved
    order = [saved.index(k) for k in ("version:", "ranking:", "defaults:", "asset_types:")]
    assert order == sorted(order)
    reloaded = SearchConfigLoader(config_path=path).load(force_reload=True)
    assert reloaded.defaults.fields.title.boost == 7.5
