"""PUT /api/assets/{id} writes a table or column description to Unity Catalog (#1477).

The write runs as the user (their on-behalf-of client) when the admin setting
is on. A failed write still saves the asset, answers with a coded warning, and
the asset reads as not in sync with Unity Catalog.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.service.sql import StatementState

from src.app import app
from src.common.dependencies import get_settings
from src.db_models.assets import AssetDb, AssetTypeDb
from src.tests.uc_comment_fakes import reads_back_comment_writes

TOKEN = {'x-forwarded-access-token': 'user-token', 'X-Forwarded-Email': 'user@example.com'}


def _type(db, name):
    found = db.query(AssetTypeDb).filter(AssetTypeDb.name == name).first()
    if found is None:
        found = AssetTypeDb(name=name, category='data')
        db.add(found)
        db.flush()
    return found


@pytest.fixture
def settings(test_settings):
    test_settings.UC_DESCRIPTION_WRITEBACK_ENABLED = True
    app.dependency_overrides[get_settings] = lambda: test_settings
    yield test_settings
    app.dependency_overrides.pop(get_settings, None)


@pytest.fixture
def table(db_session):
    row = AssetDb(name='orders', asset_type_id=_type(db_session, 'Table').id,
                  platform='databricks', location='main.sales.orders', description='Old',
                  properties={'owner': 'sales'})
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def column(db_session):
    row = AssetDb(name='order_id', asset_type_id=_type(db_session, 'Column').id,
                  platform='databricks', location='main.sales.orders.order_id')
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def user_ws(monkeypatch):
    """The user's (OBO) workspace client; the statement succeeds unless a test says otherwise."""
    from src.routes import assets_routes

    ws = _uc_client()
    monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', lambda request: ws)
    return ws


def _uc_client(comment=None):
    """A workspace client: statements succeed; the table (with a column) reads as ``comment``."""
    ws = MagicMock()
    ws.statement_execution.execute_statement.return_value = SimpleNamespace(
        status=SimpleNamespace(state=StatementState.SUCCEEDED, error=None), statement_id='st-1')
    ws.tables.get.return_value = SimpleNamespace(
        table_type=None, comment=comment, columns=[SimpleNamespace(name='order_id', comment=None)])
    return reads_back_comment_writes(ws)


def _fail_with(ws, message):
    ws.statement_execution.execute_statement.return_value = SimpleNamespace(
        status=SimpleNamespace(state=StatementState.FAILED,
                               error=SimpleNamespace(message=message)),
        statement_id='st-1')


def _record_order(ws, monkeypatch):
    """The order of database commits (any session) and Unity Catalog statement calls."""
    from sqlalchemy.orm import Session

    events = []
    commit = Session.commit

    def recording_commit(session):
        events.append('commit')
        commit(session)

    monkeypatch.setattr(Session, 'commit', recording_commit)
    from src.controller.asset_bulk_manager import AssetBulkManager
    from src.controller.assets_manager import AssetsManager

    # The routes use the startup-wired instance, so patch the class, not the singleton
    update, execute_import = AssetsManager.update_asset, AssetBulkManager.execute_import

    def recording_update(self, *args, **kwargs):
        result = update(self, *args, **kwargs)
        events.append('saved')
        return result

    def recording_import(self, *args, **kwargs):
        result = execute_import(self, *args, **kwargs)
        events.append('saved')
        return result

    monkeypatch.setattr(AssetsManager, 'update_asset', recording_update)
    monkeypatch.setattr(AssetBulkManager, 'execute_import', recording_import)
    done = ws.statement_execution.execute_statement.return_value

    def recording_execute(**kwargs):
        events.append('execute')
        return done

    ws.statement_execution.execute_statement.side_effect = recording_execute
    return events


def _assert_committed_between_save_and_write(events):
    saved, written = events.index('saved'), events.index('execute')
    assert 'commit' in events[saved:written], events


def _statements(ws):
    return [c.kwargs['statement'] for c in ws.statement_execution.execute_statement.call_args_list]


def _put(client, asset, description, headers=TOKEN):
    response = client.put(f'/api/assets/{asset.id}', json={'description': description},
                          headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


class TestDescriptionWriteback:
    def test_the_save_is_committed_before_unity_catalog_is_written(
            self, client, settings, table, user_ws, monkeypatch):
        events = _record_order(user_ws, monkeypatch)

        _put(client, table, 'Orders placed online')

        _assert_committed_between_save_and_write(events)

    def test_the_previous_description_is_read_under_the_row_lock(self, client, settings, table,
                                                                 user_ws, monkeypatch):
        from sqlalchemy.orm import Query

        from src.controller.assets_manager import AssetsManager

        events = []
        lock, update = Query.with_for_update, AssetsManager.update_asset

        def recording_lock(query, *args, **kwargs):
            events.append('lock')
            return lock(query, *args, **kwargs)

        def recording_update(self, *args, **kwargs):
            events.append('update')
            return update(self, *args, **kwargs)

        monkeypatch.setattr(Query, 'with_for_update', recording_lock)
        monkeypatch.setattr(AssetsManager, 'update_asset', recording_update)

        _put(client, table, 'New')

        # The save's read, then the save, then the write's own locked re-read
        assert events == ['lock', 'update', 'lock']

    def test_a_table_description_is_written_as_the_user(self, client, settings, table, user_ws):
        body = _put(client, table, 'Orders placed online')

        assert _statements(user_ws) == [
            "COMMENT ON TABLE `main`.`sales`.`orders` IS 'Orders placed online'"]
        assert user_ws.statement_execution.execute_statement.call_args.kwargs[
            'warehouse_id'] == settings.DATABRICKS_WAREHOUSE_ID
        assert body['warnings'] == []
        assert body['description_sync'] is None

    def test_a_column_description_is_written(self, client, settings, column, user_ws):
        _put(client, column, 'Order key')

        assert _statements(user_ws) == [
            "COMMENT ON COLUMN `main`.`sales`.`orders`.`order_id` IS 'Order key'"]

    def test_permission_denied_saves_and_warns(self, client, settings, table, user_ws):
        _fail_with(user_ws, '[INSUFFICIENT_PERMISSIONS] User does not have MODIFY on Table')

        body = _put(client, table, 'Orders placed online')

        assert body['description'] == 'Orders placed online'
        [warning] = body['warnings']
        assert warning['code'] == 'uc_description_permission_denied'
        assert warning['params'] == {'object': 'main.sales.orders'}
        assert body['description_sync']['code'] == 'uc_description_permission_denied'
        read = client.get(f'/api/assets/{table.id}').json()
        assert read['description'] == 'Orders placed online'
        assert read['description_sync']['status'] == 'out_of_sync'
        assert read['properties'] == {'owner': 'sales'}

    def test_a_missing_object_saves_and_warns(self, client, settings, table, user_ws):
        _fail_with(user_ws, '[TABLE_OR_VIEW_NOT_FOUND] The table cannot be found')

        body = _put(client, table, 'Orders placed online')

        assert body['warnings'][0]['code'] == 'uc_description_object_not_found'

    def test_a_later_successful_save_clears_the_warning(self, client, settings, table, user_ws):
        _fail_with(user_ws, 'PERMISSION_DENIED')
        _put(client, table, 'Orders placed online')
        user_ws.statement_execution.execute_statement.return_value = SimpleNamespace(
            status=SimpleNamespace(state=StatementState.SUCCEEDED, error=None),
            statement_id='st-2')

        body = _put(client, table, 'Orders placed online')

        assert body['warnings'] == [] and body['description_sync'] is None
        assert client.get(f'/api/assets/{table.id}').json()['description_sync'] is None

    def test_without_the_user_token_nothing_is_written(self, client, settings, table, user_ws):
        body = _put(client, table, 'Orders placed online', headers={})

        assert body['warnings'][0]['code'] == 'uc_description_user_token_required'
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_with_the_setting_off_nothing_is_written(self, client, settings, table, user_ws):
        settings.UC_DESCRIPTION_WRITEBACK_ENABLED = False

        body = _put(client, table, 'Orders placed online')

        assert body['warnings'] == [] and body['description_sync'] is None
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_a_comment_someone_else_wrote_is_kept_and_the_save_warns(self, client, settings,
                                                                   table, monkeypatch):
        from src.routes import assets_routes

        ws = _uc_client(comment='PII: CRM master, see runbook X')
        monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', lambda request: ws)

        body = _put(client, table, 'Orders placed online')

        assert body['warnings'][0]['code'] == 'uc_description_existing_comment'
        ws.statement_execution.execute_statement.assert_not_called()
        assert client.get(f'/api/assets/{table.id}').json()['description'] == 'Orders placed online'

    def test_a_create_writes_its_description_too(self, client, settings, db_session, user_ws):
        body = client.post('/api/assets', headers=TOKEN, json={
            'name': 'orders', 'asset_type_id': str(_type(db_session, 'Table').id),
            'platform': 'databricks', 'location': 'main.sales.orders',
            'description': 'Orders placed online'}).json()

        assert _statements(user_ws) == [
            "COMMENT ON TABLE `main`.`sales`.`orders` IS 'Orders placed online'"]
        assert body['warnings'] == []

    def test_a_client_cannot_set_the_internal_sync_mark(self, client, settings, table, user_ws):
        mark = {'code': 'uc_description_permission_denied', 'message': 'x', 'params': {}}
        response = client.put(f'/api/assets/{table.id}', headers=TOKEN, json={
            'properties': {'owner': 'sales', 'uc_description_sync': mark}})

        assert response.status_code == 200, response.text
        assert response.json()['description_sync'] is None
        assert client.get(f'/api/assets/{table.id}').json()['description_sync'] is None

    def test_a_create_cannot_set_the_internal_sync_mark(self, client, settings, db_session,
                                                        user_ws):
        mark = {'code': 'uc_description_permission_denied', 'message': 'x', 'params': {}}
        created = client.post('/api/assets', headers=TOKEN, json={
            'name': 'marked', 'asset_type_id': str(_type(db_session, 'Table').id),
            'platform': 'snowflake', 'location': 'db.s.marked',
            'properties': {'uc_description_sync': mark}}).json()

        assert 'uc_description_sync' not in (created.get('properties') or {})
        assert created['description_sync'] is None

    def test_a_write_step_that_raises_still_saves_and_warns(self, client, settings, table,
                                                           user_ws, monkeypatch):
        from src.controller.uc_description_sync_manager import UcDescriptionSyncManager

        def boom(*args, **kwargs):
            raise RuntimeError('unexpected')

        monkeypatch.setattr(UcDescriptionSyncManager, 'sync_after_update', boom)

        body = _put(client, table, 'Orders placed online')

        assert body['warnings'][0]['code'] == 'uc_description_write_failed'
        assert client.get(f'/api/assets/{table.id}').json()['description'] == 'Orders placed online'

    def test_a_failed_write_step_logs_no_traceback_or_error_text(self, client, settings, table,
                                                                 user_ws, monkeypatch, caplog):
        from src.controller.uc_description_sync_manager import UcDescriptionSyncManager

        def boom(*args, **kwargs):
            # As a SQLAlchemy error does: its text carries the bound parameters
            raise RuntimeError("[parameters: ('Secret description',)]")

        monkeypatch.setattr(UcDescriptionSyncManager, 'sync_after_update', boom)

        with caplog.at_level('WARNING'):
            _put(client, table, 'Secret description')

        [record] = [r for r in caplog.records if 'to Unity Catalog failed' in r.getMessage()]
        assert record.exc_info is None
        assert record.getMessage().endswith(': RuntimeError')
        assert 'Secret description' not in caplog.text

    def test_a_create_whose_write_step_raises_still_creates(self, client, settings, db_session,
                                                            user_ws, monkeypatch):
        from src.controller.uc_description_sync_manager import UcDescriptionSyncManager

        def boom(*args, **kwargs):
            raise RuntimeError('unexpected')

        monkeypatch.setattr(UcDescriptionSyncManager, 'sync_after_update', boom)

        response = client.post('/api/assets', headers=TOKEN, json={
            'name': 'orders', 'asset_type_id': str(_type(db_session, 'Table').id),
            'platform': 'databricks', 'location': 'main.sales.orders_new',
            'description': 'Orders placed online'})

        assert response.status_code == 201, response.text
        assert response.json()['warnings'][0]['code'] == 'uc_description_write_failed'

    def test_a_retry_after_a_failed_write_writes_the_agreed_comment_over(
            self, client, settings, table, monkeypatch):
        from src.routes import assets_routes

        ws = _uc_client(comment='Old')
        _fail_with(ws, 'PERMISSION_DENIED')
        monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', lambda request: ws)
        _put(client, table, 'New')
        ws.statement_execution.execute_statement.return_value = SimpleNamespace(
            status=SimpleNamespace(state=StatementState.SUCCEEDED, error=None), statement_id='st-2')

        body = _put(client, table, 'New')

        assert body['warnings'] == [] and body['description_sync'] is None
        assert _statements(ws)[-1] == "COMMENT ON TABLE `main`.`sales`.`orders` IS 'New'"

    def test_with_the_setting_off_an_old_mark_is_not_shown(self, client, settings, table,
                                                            user_ws):
        _fail_with(user_ws, 'PERMISSION_DENIED')
        _put(client, table, 'Orders placed online')
        settings.UC_DESCRIPTION_WRITEBACK_ENABLED = False

        assert client.get(f'/api/assets/{table.id}').json()['description_sync'] is None


def _import_csv(client, csv_text, headers=TOKEN):
    response = client.post(
        '/api/assets/bulk/import', headers=headers,
        files={'file': ('assets.csv', csv_text.encode('utf-8'), 'text/csv')},
    )
    assert response.status_code == 200, response.text
    return response.json()


class TestBulkImportWriteback:
    def test_internal_keys_in_a_csv_are_not_imported(self, client, settings, table, user_ws):
        import csv
        import io
        import json

        props = json.dumps({'owner': 'sales', 'uc_description_sync': {'code': 'fake'},
                            'metric_view': {'spec': 'x'}})
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(['name', 'asset_type', 'platform', 'location', 'description', 'properties'])
        writer.writerow(['orders', 'Table', 'databricks', 'main.sales.orders', 'Old', props])
        writer.writerow(['notes', 'Table', 'snowflake', 'db.s.notes', 'Notes', props])

        body = _import_csv(client, buffer.getvalue())

        assert body['errors'] == 0
        read = client.get(f'/api/assets/{table.id}').json()
        assert read['description_sync'] is None
        assert read['properties'] == {'owner': 'sales'}
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_a_file_without_a_description_column_leaves_the_comments_alone(
            self, client, settings, table, monkeypatch):
        from src.routes import assets_routes

        ws = _uc_client(comment='Old')
        monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', lambda request: ws)

        body = _import_csv(client, 'name,asset_type,platform,location,status\n'
                                   'orders,Table,databricks,main.sales.orders,active\n')

        assert body['errors'] == 0
        assert client.get(f'/api/assets/{table.id}').json()['description'] == 'Old'
        ws.statement_execution.execute_statement.assert_not_called()

    CSV = ('name,asset_type,platform,location,description\n'
           'orders,Table,databricks,main.sales.orders,Orders placed online\n'
           'notes,Table,snowflake,db.s.notes,Not in Unity Catalog\n')

    def test_imported_descriptions_are_written_as_the_user(self, client, settings, table,
                                                          user_ws):
        body = _import_csv(client, self.CSV)

        assert body['updated'] == 1 and body['created'] == 1 and body['errors'] == 0
        assert _statements(user_ws) == [
            "COMMENT ON TABLE `main`.`sales`.`orders` IS 'Orders placed online'"]
        assert all(item['warnings'] == [] for item in body['items'])

    def test_a_failed_write_is_a_row_warning_not_an_error(self, client, settings, table,
                                                         user_ws):
        _fail_with(user_ws, '[INSUFFICIENT_PERMISSIONS] User does not have MODIFY')

        body = _import_csv(client, self.CSV)

        assert body['errors'] == 0 and body['warnings'] == 1
        row = next(i for i in body['items'] if i['name'] == 'orders')
        assert row['action'] == 'update'
        assert [w['code'] for w in row['warnings']] == ['uc_description_permission_denied']
        read = client.get(f'/api/assets/{table.id}').json()
        assert read['description'] == 'Orders placed online'
        assert read['description_sync']['code'] == 'uc_description_permission_denied'

    def test_with_the_setting_off_the_import_writes_nothing(self, client, settings, table,
                                                           user_ws):
        settings.UC_DESCRIPTION_WRITEBACK_ENABLED = False

        body = _import_csv(client, self.CSV)

        assert body['errors'] == 0 and body['warnings'] == 0
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_an_empty_description_cell_removes_the_uc_comment_as_a_save_does(
            self, client, settings, table, user_ws, monkeypatch):
        from src.routes import assets_routes

        # The comment in Unity Catalog is the Ontos description the cell clears
        ws = _uc_client(comment='Old')
        monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', lambda request: ws)

        _import_csv(client, 'name,asset_type,platform,location,description\n'
                            'orders,Table,databricks,main.sales.orders,\n')

        assert _statements(ws) == ['COMMENT ON TABLE `main`.`sales`.`orders` IS NULL']

    def test_an_import_keeps_a_different_comment_someone_else_wrote(self, client, settings,
                                                                   table, monkeypatch):
        from src.routes import assets_routes

        ws = _uc_client(comment='Customer comment')
        monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', lambda request: ws)

        body = _import_csv(client, self.CSV)

        row = next(i for i in body['items'] if i['name'] == 'orders')
        assert [w['code'] for w in row['warnings']] == ['uc_description_existing_comment']
        ws.statement_execution.execute_statement.assert_not_called()

    def test_a_failed_row_rolls_back_its_own_update(self, client, settings, table, user_ws,
                                                    monkeypatch):
        from src.controller.asset_bulk_manager import AssetBulkManager

        def boom(self, db, asset, *args, **kwargs):
            raise RuntimeError('domains failed')

        monkeypatch.setattr(AssetBulkManager, '_set_asset_domains', boom)

        body = _import_csv(client, 'name,asset_type,platform,location,description\n'
                                   'orders,Table,databricks,main.sales.orders,New text\n')

        assert body['errors'] == 1 and body['updated'] == 0
        assert client.get(f'/api/assets/{table.id}').json()['description'] == 'Old'
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_a_row_past_the_import_time_budget_gets_a_warning(self, client, settings, table,
                                                              user_ws, monkeypatch):
        from src.routes import asset_bulk_routes

        monkeypatch.setattr(asset_bulk_routes, 'UC_IMPORT_WRITE_BUDGET_SECONDS', -1)

        body = _import_csv(client, self.CSV)

        row = next(i for i in body['items'] if i['name'] == 'orders')
        assert [w['code'] for w in row['warnings']] == ['uc_description_import_time_budget']
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_a_read_that_outlasts_the_import_time_budget_stops_the_writes(
            self, client, settings, table, user_ws, monkeypatch):
        import threading

        from src.routes import asset_bulk_routes

        monkeypatch.setattr(asset_bulk_routes, 'UC_IMPORT_WRITE_BUDGET_SECONDS', 0.2)
        release = threading.Event()
        user_ws.tables.get.side_effect = lambda **kwargs: release.wait(5)

        try:
            body = _import_csv(client, 'name,asset_type,platform,location,description\n'
                                       'a,Table,databricks,main.s.a,About a\n'
                                       'b,Table,databricks,main.s.b,About b\n')
        finally:
            release.set()

        codes = {i['name']: [w['code'] for w in i['warnings']] for i in body['items']}
        assert codes == {'a': ['uc_description_import_time_budget'],
                         'b': ['uc_description_import_time_budget']}
        assert user_ws.tables.get.call_count == 1
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_the_preview_flags_rows_written_to_unity_catalog(self, client, settings, table,
                                                             user_ws):
        response = client.post(
            '/api/assets/bulk/import/preview',
            files={'file': ('assets.csv', self.CSV.encode('utf-8'), 'text/csv')})

        assert response.status_code == 200, response.text
        flagged = {i['name']: [w['code'] for w in i['warnings']] for i in response.json()['items']}
        assert flagged == {'orders': ['uc_description_import_writes_uc'], 'notes': []}

    def _preview_codes(self, client, csv_text=None):
        response = client.post(
            '/api/assets/bulk/import/preview', headers=TOKEN,
            files={'file': ('assets.csv', (csv_text or self.CSV).encode('utf-8'), 'text/csv')})
        assert response.status_code == 200, response.text
        return {i['name']: [w['code'] for w in i['warnings']] for i in response.json()['items']}

    def test_the_preview_reads_unity_catalog_to_flag_a_replaced_comment(self, client, settings,
                                                                        table, user_ws):
        user_ws.tables.get.return_value.comment = 'Old'  # the description Ontos had

        assert self._preview_codes(client) == {
            'orders': ['uc_description_import_replaces_uc'], 'notes': []}
        user_ws.tables.get.assert_called_once_with(full_name='main.sales.orders')
        user_ws.statement_execution.execute_statement.assert_not_called()

    def test_the_preview_flags_a_row_whose_comment_cannot_be_read(self, client, settings,
                                                                  table, user_ws):
        from databricks.sdk.errors import PermissionDenied

        user_ws.tables.get.side_effect = PermissionDenied('no')

        assert self._preview_codes(client) == {
            'orders': ['uc_description_import_writes_uc'], 'notes': []}

    def test_the_preview_flags_a_comment_the_import_keeps(self, client, settings, table,
                                                         user_ws):
        user_ws.tables.get.return_value.comment = 'Customer comment'

        assert self._preview_codes(client) == {
            'orders': ['uc_description_import_keeps_uc'], 'notes': []}

    def test_the_preview_does_not_flag_a_metric_view(self, client, settings, table, user_ws):
        user_ws.tables.get.return_value.table_type = SimpleNamespace(value='METRIC_VIEW')

        assert self._preview_codes(client) == {'orders': [], 'notes': []}

    def test_the_preview_does_not_flag_a_comment_already_equal(self, client, settings, table,
                                                              user_ws):
        user_ws.tables.get.return_value.comment = 'Orders placed online'

        assert self._preview_codes(client) == {'orders': [], 'notes': []}

    def test_the_preview_reads_no_more_rows_than_the_import_tries(self, client, settings,
                                                                  user_ws):
        settings.UC_DESCRIPTION_IMPORT_WRITE_LIMIT = 1

        codes = self._preview_codes(client, 'name,asset_type,platform,location,description\n'
                                            'a,Table,databricks,main.s.a,About a\n'
                                            'b,Table,databricks,main.s.b,About b\n')

        assert codes == {'a': ['uc_description_import_writes_uc'],
                         'b': ['uc_description_import_writes_uc']}
        assert user_ws.tables.get.call_count == 1

    def test_the_preview_of_a_file_without_descriptions_flags_nothing(self, client, settings,
                                                                     table, user_ws):
        codes = self._preview_codes(client, 'name,asset_type,platform,location\n'
                                            'orders,Table,databricks,main.sales.orders\n')

        assert codes == {'orders': []}
        user_ws.tables.get.assert_not_called()

    def test_a_failing_write_step_never_fails_the_row(self, client, settings, table, user_ws,
                                                      monkeypatch):
        from src.controller.asset_bulk_manager import AssetBulkManager
        from src.controller.uc_description_sync_manager import UcDescriptionSyncManager

        def boom(*args, **kwargs):
            raise RuntimeError('unexpected')

        monkeypatch.setattr(UcDescriptionSyncManager, 'sync_after_update', boom)
        # The shared test session never really commits: indexing after the commit would open
        # a transaction that the failed write's rollback then discards with the fixture rows
        monkeypatch.setattr(AssetBulkManager, 'index_committed_import', lambda *a, **k: None)

        body = _import_csv(client, self.CSV)

        assert body['errors'] == 0 and body['warnings'] == 2
        row = next(i for i in body['items'] if i['name'] == 'orders')
        assert [w['code'] for w in row['warnings']] == ['uc_description_write_failed']
        assert client.get(f'/api/assets/{table.id}').json()['description'] == \
            'Orders placed online'

    def test_a_failed_row_write_logs_no_traceback_or_error_text(self, client, settings, table,
                                                                user_ws, monkeypatch, caplog):
        from src.controller.asset_bulk_manager import AssetBulkManager
        from src.controller.uc_description_sync_manager import UcDescriptionSyncManager

        def boom(*args, **kwargs):
            raise RuntimeError("[parameters: ('Orders placed online',)]")

        monkeypatch.setattr(UcDescriptionSyncManager, 'sync_after_update', boom)
        monkeypatch.setattr(AssetBulkManager, 'index_committed_import', lambda *a, **k: None)

        with caplog.at_level('WARNING'):
            _import_csv(client, self.CSV)

        records = [r for r in caplog.records if 'imported description' in r.getMessage()]
        assert records and all(r.exc_info is None for r in records)
        assert "[parameters: ('Orders placed online',)]" not in caplog.text

    def test_an_imported_column_description_updates_the_table_snapshot(
            self, client, settings, db_session, user_ws):
        table = AssetDb(name='orders', asset_type_id=_type(db_session, 'Table').id,
                        platform='databricks', location='main.sales.orders',
                        properties={'schema': {'columns': [
                            {'name': 'order_id', 'description': 'Old'}]}})
        db_session.add(table)
        db_session.flush()

        _import_csv(client, 'name,asset_type,platform,location,description\n'
                            'order_id,Column,databricks,main.sales.orders.order_id,Order key\n')

        db_session.refresh(table)
        assert table.properties['schema']['columns'][0]['description'] == 'Order key'

    def test_the_import_is_committed_before_unity_catalog_is_written(
            self, client, settings, table, user_ws, monkeypatch):
        events = _record_order(user_ws, monkeypatch)

        _import_csv(client, self.CSV)

        _assert_committed_between_save_and_write(events)

    def test_the_user_client_is_built_once_per_import(self, client, settings, db_session,
                                                      monkeypatch):
        from src.routes import assets_routes

        ws = _uc_client()
        built = []
        monkeypatch.setattr(assets_routes, 'get_obo_workspace_client',
                            lambda request: built.append(1) or ws)

        _import_csv(client, 'name,asset_type,platform,location,description\n'
                            'a,Table,databricks,main.s.a,About a\n'
                            'b,Table,databricks,main.s.b,About b\n')

        assert len(built) == 1
        assert len(_statements(ws)) == 2

    def test_rows_over_the_write_limit_get_a_warning(self, client, settings, user_ws):
        settings.UC_DESCRIPTION_IMPORT_WRITE_LIMIT = 1

        body = _import_csv(client, 'name,asset_type,platform,location,description\n'
                                   'a,Table,databricks,main.s.a,About a\n'
                                   'b,Table,databricks,main.s.b,About b\n')

        assert len(_statements(user_ws)) == 1
        assert body['errors'] == 0 and body['warnings'] == 1
        [limited] = [i for i in body['items'] if i['warnings']]
        assert limited['name'] == 'b'
        assert limited['warnings'][0]['code'] == 'uc_description_import_write_limit'
        assert limited['warnings'][0]['params'] == {'object': 'main.s.b', 'limit': 1}

    def test_a_failing_write_setup_keeps_the_import_result(self, client, settings, table,
                                                           user_ws, monkeypatch):
        from src.routes import asset_bulk_routes

        def boom(*args, **kwargs):
            raise RuntimeError('unexpected')

        monkeypatch.setattr(asset_bulk_routes, 'UcDescriptionSyncManager', boom)

        body = _import_csv(client, self.CSV)

        assert body['updated'] == 1 and body['errors'] == 0
        assert [w['code'] for w in body['warning_messages']] == [
            'uc_description_import_writes_failed']


class TestExpectedUpdatedAtWithWriteback:
    """#1629: the save's own writes (the agreed-comment baseline before the save, the
    sync state after the write-back) are not a concurrent change."""

    def test_a_current_read_lets_a_description_edit_through(
            self, client, settings, table, user_ws, db_session):
        read = client.get(f'/api/assets/{table.id}').json()

        response = client.put(f'/api/assets/{table.id}', headers=TOKEN, json={
            'description': 'Orders placed online', 'expected_updated_at': read['updated_at']})

        assert response.status_code == 200, response.text

    def test_the_answer_carries_the_updated_at_after_the_write_back(
            self, client, settings, table, user_ws, db_session):
        _fail_with(user_ws, '[INSUFFICIENT_PERMISSIONS] User does not have MODIFY on Table')
        first = _put(client, table, 'Orders placed online')
        assert first['warnings']  # the write-back stored its outcome on the row

        db_session.expire_all()
        assert first['updated_at'] == client.get(f'/api/assets/{table.id}').json()['updated_at']
        response = client.put(f'/api/assets/{table.id}', headers=TOKEN, json={
            'description': 'Again', 'expected_updated_at': first['updated_at']})
        assert response.status_code == 200, response.text
