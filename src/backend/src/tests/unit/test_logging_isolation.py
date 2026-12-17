"""Logging a test reconfigured is put back for the next one.

``_restore_logging`` (``src/tests/conftest.py``): a test that ran the Alembic
migrations left ``fileConfig(alembic.ini)``'s root logger at WARNING, and
``TestLogging::test_setup_logging_default`` failed after it in a serial run.
The tests run in file order; under xdist the second may run on another worker,
and then it passes either way.
"""
import logging
from logging.config import fileConfig
from pathlib import Path

from src.common.logging import setup_logging

ALEMBIC_INI = Path(__file__).resolve().parents[3] / 'alembic.ini'
APP_LOGGER = 'src.tests.unit.test_logging_isolation.app'
ALEMBIC_FORMAT = '%(levelname)-5.5s [%(name)s] %(message)s'


def test_alembics_logging_config_raises_the_root_and_disables_loggers():
    app_logger = logging.getLogger(APP_LOGGER)

    fileConfig(ALEMBIC_INI)  # what alembic/env.py does on every migration run

    assert logging.getLogger().level == logging.WARNING
    assert app_logger.disabled
    setup_logging()  # basicConfig does nothing: the root has a handler
    assert logging.getLogger().level == logging.WARNING


def test_the_next_test_gets_the_logging_back():
    assert not logging.getLogger(APP_LOGGER).disabled
    setup_logging()
    assert logging.getLogger().level <= logging.INFO
    # alembic.ini's console handler is gone
    formats = [getattr(h.formatter, '_fmt', None) for h in logging.getLogger().handlers]
    assert ALEMBIC_FORMAT not in formats
