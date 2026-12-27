"""The "Ask clarifying questions in Ask Ontos" setting: on by default, saved, reloaded (#2188)."""
from unittest.mock import MagicMock

import pytest

from src.common.config import Settings
from src.controller.settings_manager import SettingsManager
from src.repositories.app_settings_repository import app_settings_repo


def _settings():
    return Settings(DATABRICKS_HOST='https://x', DATABRICKS_WAREHOUSE_ID='wh', ENV='TEST',
                    PGHOST='localhost')


def _manager(db, settings):
    manager = SettingsManager(db=db, settings=settings, workspace_client=MagicMock())
    manager._jobs = MagicMock()
    manager._jobs.list_available_workflows.return_value = []
    return manager


def test_the_setting_is_on_by_default(db_session):
    manager = _manager(db_session, _settings())

    assert manager.get_settings()['llm_clarification_enabled'] is True


def test_turning_it_off_is_stored_and_a_new_manager_loads_it(db_session):
    manager = _manager(db_session, _settings())

    manager.update_settings({'llm_clarification_enabled': False})

    assert manager.get_settings()['llm_clarification_enabled'] is False
    assert app_settings_repo.get_by_key(db_session, 'LLM_CLARIFICATION_ENABLED') == 'false'
    reloaded = _settings()
    _manager(db_session, reloaded)
    assert reloaded.LLM_CLARIFICATION_ENABLED is False


def test_turning_it_back_on_is_stored(db_session):
    manager = _manager(db_session, _settings())
    manager.update_settings({'llm_clarification_enabled': False})

    manager.update_settings({'llm_clarification_enabled': True})

    assert manager.get_settings()['llm_clarification_enabled'] is True
    assert app_settings_repo.get_by_key(db_session, 'LLM_CLARIFICATION_ENABLED') == 'true'


@pytest.mark.parametrize("value", ["false", 0, None])
def test_only_a_boolean_is_accepted(db_session, value):
    manager = _manager(db_session, _settings())

    with pytest.raises(ValueError):
        manager.update_settings({'llm_clarification_enabled': value})

    assert manager.get_settings()['llm_clarification_enabled'] is True


def test_a_bad_value_leaves_the_other_keys_of_the_save_unchanged(db_session):
    manager = _manager(db_session, _settings())
    before = manager.get_settings()['llm_system_prompt']

    with pytest.raises(ValueError):
        manager.update_settings(
            {'llm_system_prompt': 'Changed', 'llm_clarification_enabled': 'yes'}
        )

    assert manager.get_settings()['llm_system_prompt'] == before
    assert app_settings_repo.get_by_key(db_session, 'LLM_SYSTEM_PROMPT') != 'Changed'
