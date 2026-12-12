"""Codes and params of the per-item batch import messages (#1123).

The frontend translates an item reason from its code; ``message`` keeps the
English text for older clients.
"""
import json
import logging
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from sqlalchemy.orm import Session

from src.controller.data_contracts_manager import DataContractsManager
from src.controller.data_products_manager import DataProductsManager


@pytest.fixture
def products(db_session: Session) -> DataProductsManager:
    return DataProductsManager(
        db=db_session, ws_client=MagicMock(), notifications_manager=MagicMock(),
        tags_manager=MagicMock(),
    )


@pytest.fixture
def contracts() -> DataContractsManager:
    manager = DataContractsManager(data_dir=Path('/tmp'))
    manager._update_search_index = lambda *a, **k: None
    return manager


def _odps(name: str, **fields) -> dict:
    return {
        'apiVersion': 'v1.0.0', 'kind': 'DataProduct', 'name': name, 'version': '1.0.0',
        'status': 'draft', 'productType': 'sourceAligned', 'owner': 'test@example.com', **fields,
    }


def _odcs(name: str, **fields) -> dict:
    return {
        'apiVersion': 'v3.1.0', 'kind': 'DataContract', 'id': str(uuid.uuid4()), 'name': name,
        'version': '1.0.0', 'status': 'draft', **fields,
    }


def _import_products(manager, files, **kwargs):
    return manager.create_products_from_files(files, user='alice@example.com', **kwargs)


def _import_contracts(manager, db, files, **kwargs):
    return manager.create_contracts_from_files(
        db=db, files=[(name, text, 'application/json') for name, text in files],
        current_user='alice@example.com', **kwargs,
    )


def _coded(item):
    return item.status, item.code, item.params


class TestProductItemCodes:
    def test_a_contract_is_skipped_with_its_kind(self, products):
        result = _import_products(products, [('c.json', json.dumps(_odcs('C')).encode())])
        assert _coded(result.items[0]) == ('skipped', 'wrong_entity_kind', {'kind': 'DataContract'})
        assert 'Import it from the Data Contracts page' in result.items[0].message

    def test_an_unrecognized_entity_is_skipped(self, products):
        result = _import_products(products, [('x.yaml', yaml.safe_dump({'foo': 'bar'}).encode())])
        assert _coded(result.items[0]) == (
            'skipped', 'not_recognized', {'expectedKind': 'DataProduct'})

    def test_an_empty_file(self, products):
        result = _import_products(products, [('e.json', b'[]')])
        assert _coded(result.items[0]) == ('failed', 'file_empty', {'expectedKind': 'DataProduct'})
        assert result.items[0].message == 'File contained no data product entities'

    def test_an_entry_that_is_not_an_object(self, products):
        result = _import_products(products, [('p.json', json.dumps(['text']).encode())])
        assert _coded(result.items[0]) == ('failed', 'entity_not_mapping', None)

    def test_an_unparseable_file_keeps_the_parser_text_in_the_log(self, products, caplog):
        with caplog.at_level(logging.WARNING):
            result = _import_products(products, [('broken.json', b'{not json')])
        item = result.items[0]
        assert _coded(item) == ('failed', 'file_unparseable', None)
        assert item.message == 'Could not parse file.'
        assert item.source_file == 'broken.json'
        assert 'Invalid JSON format' in caplog.text

    def test_a_json_file_that_is_not_utf8_is_unparseable(self, products):
        result = _import_products(products, [('bad.json', b'\xff\xfe{}')])
        assert _coded(result.items[0]) == ('failed', 'file_unparseable', None)

    def test_an_unsupported_file_type_keeps_its_message(self, products):
        result = _import_products(products, [('bad.txt', b'whatever')])
        item = result.items[0]
        assert (item.status, item.code) == ('failed', None)
        assert 'Unsupported file type' in item.message

    def test_a_duplicate_id(self, products):
        product_id = str(uuid.uuid4())
        content = json.dumps(_odps('Dup', id=product_id)).encode()
        _import_products(products, [('p.json', content)])

        shown = _import_products(products, [('p.json', content)], reveal_dup_detail=True)
        hidden = _import_products(products, [('p.json', content)], reveal_dup_detail=False)

        assert _coded(shown.items[0]) == ('skipped', 'duplicate_id', None)
        assert _coded(hidden.items[0]) == ('skipped', 'id_not_adoptable', None)

    def test_an_unexpected_failure(self, products, monkeypatch):
        def fail(*args, **kwargs):
            raise RuntimeError('internal detail')

        monkeypatch.setattr(products, '_create_imported_product', fail)
        result = _import_products(products, [('p.json', json.dumps(_odps('P')).encode())])
        item = result.items[0]
        assert _coded(item) == ('failed', 'import_failed', {'expectedKind': 'DataProduct'})
        assert 'internal detail' not in item.message


class TestContractItemCodes:
    def test_a_product_is_skipped_with_its_kind(self, contracts, db_session):
        result = _import_contracts(contracts, db_session, [('p.json', json.dumps(_odps('P')))])
        assert _coded(result.items[0]) == ('skipped', 'wrong_entity_kind', {'kind': 'DataProduct'})
        assert 'Import it from the Data Products page' in result.items[0].message

    def test_an_unrecognized_entity_is_skipped(self, contracts, db_session):
        result = _import_contracts(contracts, db_session, [('x.yaml', yaml.safe_dump({'foo': 'bar'}))])
        assert _coded(result.items[0]) == (
            'skipped', 'not_recognized', {'expectedKind': 'DataContract'})

    def test_an_empty_file(self, contracts, db_session):
        result = _import_contracts(contracts, db_session, [('e.json', '[]')])
        assert _coded(result.items[0]) == ('failed', 'file_empty', {'expectedKind': 'DataContract'})

    def test_an_entry_that_is_not_an_object(self, contracts, db_session):
        result = _import_contracts(
            contracts, db_session, [('c.json', json.dumps([_odcs('C'), 'text']))])
        assert _coded(result.items[1]) == ('failed', 'entity_not_mapping', None)

    def test_an_unparseable_file_keeps_the_parser_text_in_the_log(
            self, contracts, db_session, caplog):
        with caplog.at_level(logging.WARNING):
            result = _import_contracts(contracts, db_session, [('broken.json', '{not json')])
        item = result.items[0]
        assert _coded(item) == ('failed', 'file_unparseable', None)
        assert item.message == 'Could not parse file.'
        assert 'Invalid JSON' in caplog.text

    def test_a_file_type_or_shape_it_refuses_keeps_its_message(self, contracts, db_session):
        result = contracts.create_contracts_from_files(
            db=db_session, current_user='alice@example.com',
            files=[('notes.txt', 'text', 'text/plain'), ('scalar.yaml', '42', 'application/x-yaml')],
        )
        assert [(i.status, i.code) for i in result.items] == [('failed', None), ('failed', None)]
        assert 'Unsupported file type' in result.items[0].message
        assert 'must contain an ODCS object' in result.items[1].message

    def test_a_duplicate_id(self, contracts, db_session):
        text = json.dumps(_odcs('Dup'))
        _import_contracts(contracts, db_session, [('c.json', text)])

        shown = _import_contracts(contracts, db_session, [('c.json', text)], reveal_dup_detail=True)
        hidden = _import_contracts(
            contracts, db_session, [('c.json', text)], reveal_dup_detail=False)

        assert _coded(shown.items[0]) == ('skipped', 'duplicate_id', None)
        assert _coded(hidden.items[0]) == ('skipped', 'id_not_adoptable', None)

    def test_an_unexpected_failure(self, contracts, db_session, monkeypatch):
        def fail(*args, **kwargs):
            raise RuntimeError('internal detail')

        monkeypatch.setattr(contracts, 'create_from_upload', fail)
        result = _import_contracts(contracts, db_session, [('c.json', json.dumps(_odcs('C')))])
        item = result.items[0]
        assert _coded(item) == ('failed', 'import_failed', {'expectedKind': 'DataContract'})
        assert 'internal detail' not in item.message
