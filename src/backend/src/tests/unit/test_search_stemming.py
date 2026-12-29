"""Optional stemming of search terms (#1851): the stemmer, where it applies, and
that with it off search is exactly what it was before."""
import re
import shutil
from pathlib import Path

import pytest
import yaml

from src.common import search_stemming
from src.common.search_config_loader import DEFAULT_CONFIG_PATH, SearchConfigLoader
from src.common.search_interfaces import SearchIndexItem
from src.controller import search_scoring
from src.models.search_config import FieldConfig, MatchType, SearchConfig
from src.repositories import search_scoring_sql
from src.tests.eval import search_eval as ev


@pytest.fixture()
def loader(tmp_path):
    path = tmp_path / "search_config.yaml"
    shutil.copy(DEFAULT_CONFIG_PATH, path)
    return SearchConfigLoader(config_path=path)


def _shipped():
    return SearchConfigLoader(config_path=DEFAULT_CONFIG_PATH).load(force_reload=True).model_copy(deep=True)


def _stemming_on():
    cfg = _shipped()
    cfg.stemming.enabled = True
    return cfg


def _ranked(items, query, cfg):
    return [(s.item.id, s.total_score, s.field_priority) for s in search_scoring.score_and_rank(items, query, cfg)]


# ------------------------------------------------------------------ stemmer

@pytest.mark.parametrize("term, expected", [
    ("customers", "customer"),
    ("policies", "polic"), ("policy", "polic"),         # singular and plural share the stem
    ("categories", "categor"), ("category", "categor"),
    ("batches", "batch"), ("indexes", "index"), ("boxes", "boxes"),   # "box" is too short a stem
    ("statuses", "status"), ("aliases", "alias"), ("databases", "databas"),  # prefix of the singular
    ("sizes", "size"), ("cases", "case"),                # "-es" too short: fall back to "-s"
    ("quizzes", "quiz"), ("classes", "class"),
    ("dashboards", "dashboard"), ("sales", "sale"),
    ("status", "status"), ("class", "class"), ("analysis", "analysis"), ("news", "news"),
    ("data", "data"), ("pos", "pos"), ("v3", "v3"), ("days", "days"), ("key", "key"),
    ("monday", "monday"),                                 # vowel + y is not stemmed
    ("pricing", "pricing"), ("managed", "managed"),       # -ing / -ed are not stemmed
    ("café", "café"), ("customer_id", "customer_id"),    # only plain ASCII words
])
def test_stem(term, expected):
    assert search_stemming.stem(term) == expected


def test_stem_variant_is_none_when_nothing_changes():
    assert search_stemming.stem_variant("customer") is None
    assert search_stemming.stem_variant("customers") == "customer"


# ------------------------------------------------- off: identical to before

def test_shipped_config_has_stemming_off(loader):
    cfg = loader.load(force_reload=True)
    assert cfg.stemming.enabled is False and cfg.stemming.weight == pytest.approx(0.5)
    assert not cfg.uses_stemming()


def test_a_file_without_the_block_has_stemming_off(loader):
    data = yaml.safe_load(Path(loader.config_path).read_text())
    data.pop("stemming")
    Path(loader.config_path).write_text(yaml.safe_dump(data))
    assert not loader.load(force_reload=True).uses_stemming()


def test_off_never_stems_a_term(monkeypatch):
    """With stemming off the scorers don't even compute stems, so both backends run
    exactly the code and SQL they ran before stemming existed."""
    def boom(_):
        raise AssertionError("stem computed with stemming off")
    monkeypatch.setattr(search_scoring, "stem_variant", boom)
    monkeypatch.setattr(search_scoring_sql, "stem_variant", boom)
    cfg, items = _shipped(), ev.load_items()
    queries, _ = ev.load_queries()
    for q in queries:
        search_scoring.score_and_rank(items, q.q, cfg)
        search_scoring_sql.build_scoring_sql(cfg, search_scoring.tokenize(q.q))


def test_off_flags_everywhere_rank_like_the_shipped_config():
    """Explicit ``stemming: false`` on every type, with the global default on, ranks
    every labeled query exactly like the shipped (off) config. (Unconfigured types
    would still stem; the catalog has none.)"""
    items = ev.load_items()
    explicit_off = _stemming_on()
    for a in explicit_off.asset_types.values():
        a.stemming = False
    used_types = {i.type for i in items}
    assert all(not explicit_off.get_stemmed_fields(t) for t in used_types)
    shipped = _shipped()
    queries, _ = ev.load_queries()
    for q in queries:
        assert _ranked(items, q.q, explicit_off) == _ranked(items, q.q, shipped), q.q


def test_off_sql_has_no_stem_terms():
    s = search_scoring_sql.build_scoring_sql(_shipped(), ["customers", "policies"])
    # The stem's quality is its own precomputed column (qs<token>_...), used in the score
    assert re.search(r" AS qs\d", s.quality_select) is None and "b.qs" not in s.score_expr
    assert "customer" not in s.params.values() and "polic" not in s.params.values()


def test_on_sql_scores_the_stem_terms():
    s = search_scoring_sql.build_scoring_sql(_stemming_on(), ["customers", "policies"])
    assert re.search(r" AS qs0_", s.quality_select) and re.search(r" AS qs1_", s.quality_select)
    assert "b.qs0_" in s.score_expr and "b.qs1_" in s.score_expr
    assert "customer" in s.params.values() and "polic" in s.params.values()


# ------------------------------------------------------------ on: behaviour

def test_customers_matches_what_customer_matches():
    items, on = ev.load_items(), _stemming_on()
    singular = {s.item.id for s in search_scoring.score_and_rank(items, "customer", on)}
    plural = {s.item.id for s in search_scoring.score_and_rank(items, "customers", on)}
    assert plural == singular and len(singular) > 40
    off_plural = {s.item.id for s in search_scoring.score_and_rank(items, "customers", _shipped())}
    assert len(off_plural) < len(singular) / 4          # the gap #1851 reported


def test_singular_and_plural_policy_find_each_other():
    items, on = ev.load_items(), _stemming_on()
    assert not search_scoring.score_and_rank(items, "policies", _shipped())
    policy = {s.item.id for s in search_scoring.score_and_rank(items, "policy", on)}
    policies = {s.item.id for s in search_scoring.score_and_rank(items, "policies", on)}
    assert policy and policy == policies


def _one(title, description="", type_="team"):
    return SearchIndexItem(id=f"{type_}::1", type=type_, feature_id="teams", title=title,
                           description=description, link="/x", tags=[], extra_data={})


def test_a_stem_only_match_is_scaled_by_the_weight():
    cfg = _stemming_on()
    boost = cfg.defaults.fields.title.boost
    item = _one("Customer Insights")
    (hit,) = search_scoring.score_and_rank([item], "customers", cfg)
    assert hit.total_score == pytest.approx(boost * 1.0 * cfg.stemming.weight)
    cfg.stemming.weight = 1.0
    (hit,) = search_scoring.score_and_rank([item], "customers", cfg)
    assert hit.total_score == pytest.approx(boost * 1.0)


def test_the_exact_form_ranks_above_a_stem_only_match():
    cfg = _stemming_on()
    exact = _one("Customers Hub")
    stem_only = SearchIndexItem(id="team::2", type="team", feature_id="teams", title="Customer Hub",
                                description="", link="/y", tags=[], extra_data={})
    ranked = [s.item.id for s in search_scoring.score_and_rank([stem_only, exact], "customers", cfg)]
    assert ranked == ["team::1", "team::2"]


def test_the_stem_uses_the_field_match_type():
    """An exact field matches the stem only as a whole value."""
    cfg = SearchConfig()
    cfg.stemming.enabled = True
    cfg.defaults.fields.title = FieldConfig(match_type=MatchType.EXACT, boost=1.0)
    assert search_scoring.score_and_rank([_one("customer")], "customers", cfg)
    assert not search_scoring.score_and_rank([_one("customer hub")], "customers", cfg)


# ---------------------------------------------------------- where it applies

def test_most_specific_setting_wins():
    cfg = _shipped()                                            # global off
    cfg.defaults.fields.description.stemming = True              # default field on
    assert "description" in cfg.get_stemmed_fields("team")
    assert "title" not in cfg.get_stemmed_fields("team")
    cfg.asset_types["team"].stemming = False                     # type beats the default field
    assert "description" not in cfg.get_stemmed_fields("team")
    cfg.asset_types["team"].extra_fields["name"].stemming = True  # the type's own field beats the type
    assert cfg.get_stemmed_fields("team") == {"name"}
    cfg.stemming.enabled = True                                  # global only fills unset levels
    assert cfg.get_stemmed_fields("team") == {"name"}
    assert cfg.get_stemmed_fields("data-product") >= {"title", "description", "owner"}


def test_asset_subtypes_use_the_asset_setting():
    cfg = _shipped()
    cfg.asset_types["asset"].stemming = True
    assert "title" in cfg.get_stemmed_fields("asset-table")
    assert not cfg.get_stemmed_fields("team")


def test_only_stemmed_fields_match_the_stem():
    cfg = _shipped()
    cfg.defaults.fields.description.stemming = True
    by_title = _one("Customer Hub", "Owns the hub")
    by_description = SearchIndexItem(id="team::2", type="team", feature_id="teams", title="Hub",
                                     description="For every customer", link="/y", tags=[], extra_data={})
    ranked = [s.item.id for s in search_scoring.score_and_rank([by_title, by_description], "customers", cfg)]
    assert ranked == ["team::2"]


# ------------------------------------------------------------ persistence

def test_flags_round_trip_through_the_yaml(loader):
    loader.update({
        "stemming": {"enabled": True},
        "asset_types": {"team": {"stemming": False, "extra_fields": {"name": {"stemming": True}}}},
        "defaults": {"fields": {"description": {"stemming": True}}},
    })
    cfg = SearchConfigLoader(config_path=loader.config_path).load(force_reload=True)
    assert cfg.stemming.enabled is True and cfg.stemming.weight == pytest.approx(0.5)  # weight kept
    assert cfg.asset_types["team"].stemming is False
    assert cfg.asset_types["team"].extra_fields["name"].stemming is True
    assert cfg.defaults.fields.description.stemming is True
    assert cfg.asset_types["data-product"].stemming is None   # untouched stays unset


def test_null_clears_a_flag(loader):
    loader.update({"asset_types": {"team": {"stemming": True}}})
    loader.update({"asset_types": {"team": {"stemming": None}}})
    cfg = SearchConfigLoader(config_path=loader.config_path).load(force_reload=True)
    assert cfg.asset_types["team"].stemming is None


def test_unset_flags_are_not_written(loader):
    loader.save(loader.load(force_reload=True))
    raw = yaml.safe_load(Path(loader.config_path).read_text())
    assert raw["stemming"] == {"enabled": False, "weight": 0.5}
    assert "stemming" not in raw["defaults"]["fields"]["title"]
    assert all("stemming" not in a for a in raw["asset_types"].values())


def test_out_of_range_weight_is_rejected(loader):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        loader.update({"stemming": {"weight": 1.5}})
