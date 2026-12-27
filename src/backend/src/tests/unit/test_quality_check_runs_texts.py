"""Every code of a quality check run (#2236) has its text in all 8 locales: the
refusals of ``POST .../quality-runs`` (errors.json, through server-error-text)
and why a run ended (data-contracts.json ``quality.runs.endCodes``)."""
import json
import re
from pathlib import Path

import pytest

from src.controller import quality_check_runs as runs

FRONTEND = Path(__file__).resolve().parents[4] / 'frontend' / 'src'
LOCALES = ['en', 'de', 'es', 'fr', 'it', 'ja', 'nl', 'pt']
REFUSALS = [runs.QualityRunJobsUnavailableError, runs.QualityRunJobNotEnabledError,
            runs.QualityRunNoExecutableRulesError, runs.QualityRunInProgressError, runs.QualityRunStartError]


def _error_keys():
    text = (FRONTEND / 'lib' / 'server-error-text.ts').read_text(encoding='utf-8')
    return dict(re.findall(r"^\s*(quality_run_\w+): 'errors:(\w+)',", text, re.MULTILINE))


def test_every_refusal_code_is_mapped_to_a_text():
    assert {cls.code for cls in REFUSALS} <= set(_error_keys())


@pytest.mark.parametrize('locale', LOCALES)
def test_every_refusal_and_end_code_has_a_text(locale):
    errors = json.loads((FRONTEND / 'i18n' / 'locales' / locale / 'errors.json').read_text(encoding='utf-8'))
    assert all(errors.get(key) for key in _error_keys().values())
    contracts = json.loads((FRONTEND / 'i18n' / 'locales' / locale / 'data-contracts.json').read_text(encoding='utf-8'))
    end_codes = contracts['quality']['runs']['endCodes']
    assert set(runs.END_CODES) <= set(end_codes)
    assert not any(str(v).startswith('__TODO__') for v in end_codes.values())
