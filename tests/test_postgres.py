# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline failure-path tests for the rootless migration and retirement hooks."""

import io
import json
import os
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import Mock, patch

loader = SourceFileLoader('postgres', str(Path(__file__).parents[1] / 'imageroot/bin/n8n-postgres'))
pg = module_from_spec(spec_from_loader('postgres', loader))
loader.exec_module(pg)


class MigrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.addCleanup(patch.stopall)
        self.run_command = patch.object(pg, 'run').start()
        self.output = patch.object(pg, 'output').start()
        self.source = {'CreatedAt': 'original', 'Mountpoint': str(Path.cwd() / 'vol/_data'),
                       'files': ['PG_VERSION'], 'marker': 'source-db'}
        self.target = {'Mountpoint': str(Path.cwd() / 'vol18/_data'),
                       'files': ['18'], 'marker': 'migration'}
        self.volumes = {pg.OLD: self.source, pg.NEW: self.target}
        patch.object(pg, 'volume', side_effect=self.volumes.get).start()
        patch.object(pg, 'contents', side_effect=lambda vol: vol.get('files', []) if vol else []).start()
        patch.object(pg, 'identity', side_effect=lambda vol: vol.get('marker') if vol else None).start()
        patch.object(pg, 'check_version').start()
        patch.object(pg, 'verify_server').start()
        patch.object(pg, 'service_active', return_value=False).start()
        self.state = {'phase': 'converting', 'source': 'source-db', 'id': 'migration',
                      'running': False, 'image': 'postgres:16.16'}
        pg.write_json(pg.STATE, self.state)
        Path('database.env').touch()

    def test_incomplete_or_missing_database_blocks_boot(self):
        with self.assertRaises(RuntimeError):
            pg.guard()
        pg.write_json(pg.STATE, {'phase': 'ready'})
        self.volumes.clear()
        with self.assertRaises(RuntimeError):
            pg.guard()

    def test_low_disk_preserves_source_and_running_service(self):
        del self.volumes[pg.NEW]
        self.output.side_effect = ['', str(Path.cwd()), '1024 pgsql-data']
        with patch.object(pg.shutil, 'disk_usage', return_value=Mock(free=1024)):
            with self.assertRaisesRegex(RuntimeError, 'Insufficient space'):
                pg.update()
        self.run_command.assert_not_called()

    def test_unrelated_target_is_never_replaced(self):
        self.target['marker'] = 'another database'
        self.output.return_value = ''
        with self.assertRaisesRegex(RuntimeError, 'unrelated'):
            pg.update()
        self.run_command.assert_not_called()

    def test_interrupted_cutover_never_replays_source_or_starts_stopped_instance(self):
        pg.write_json(pg.STATE, dict(self.state, phase='starting'))
        pg.update()
        self.assertEqual(pg.read_json(pg.STATE)['phase'], 'ready')
        self.run_command.assert_not_called()

    def test_restore_refuses_existing_volumes(self):
        with self.assertRaisesRegex(RuntimeError, 'overwrite'):
            pg.restore_backup()
        self.run_command.assert_not_called()

    def test_interrupted_first_initialization_can_retry(self):
        pg.STATE.unlink()
        Path('database.env').unlink()
        del self.volumes[pg.OLD]
        self.target.update(files=[], marker=None)
        self.output.return_value = ''

        with patch.dict(os.environ, POSTGRES_IMAGE='postgres:18.7'):
            with patch.object(pg, 'isolated_server', side_effect=RuntimeError('interrupted initdb')):
                with self.assertRaisesRegex(RuntimeError, 'interrupted initdb'):
                    pg.prepare_database()
            state = pg.read_json(pg.STATE)
            self.assertEqual(state['phase'], 'initializing')
            Path('database.env').touch()
            pg.guard()  # First failure can leave credentials without a volume.
            self.target.update(files=['18'], marker=state['id'])
            pg.guard()  # Or it can leave an incomplete, owned volume.
            with patch.object(pg, 'isolated_server'):
                pg.prepare_database()
            self.assertTrue(any(call.args[:3] == ('podman', 'unshare', 'find')
                                for call in self.run_command.call_args_list))
            self.assertEqual(pg.read_json(pg.STATE), {'phase': 'ready'})
            self.volumes.clear()
            with self.assertRaisesRegex(RuntimeError, 'Missing database'):
                pg.guard()

    def test_isolated_postgres_output_is_not_forwarded(self):
        with patch.object(pg.subprocess, 'run', return_value=Mock(returncode=0)):
            with pg.isolated_server('postgres:18.7', 18, 'n8n-restore', 'mount'):
                pass
        self.assertIn('--log-driver=none', self.run_command.call_args_list[0].args)

    def prepare_backup(self):
        patch.dict(os.environ, MODULE_ID='n8n1', NODE_ID='1', AGENT_EVENT_SOURCE='node/1').start()
        patch.object(sys, 'argv', ['n8n-postgres', 'dump', '5']).start()
        pg.write_json(pg.STATE, dict(self.state, phase='ready'))
        self.agent = Mock()
        patch.dict(sys.modules, agent=self.agent).start()
        self.output.return_value = json.dumps([{'Name': pg.NEW, 'Destination': '/var/lib/postgresql'}])
        with patch.object(pg, 'dump'), patch.object(pg.time, 'time', return_value=15):
            pg.backup()

    def notify(self, module='n8n1', **values):
        status = dict(start=10, end=20, errors=0, snapshots_count=1)
        status.update(values)
        self.agent.redis_connect().hget.return_value = json.dumps(status)
        event = {'module_id': module, 'node_id': 1, 'backup_id': 5}
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(event))):
            pg.retire()

    def test_only_confirmed_backup_retires_original_volume_once(self):
        self.prepare_backup()
        self.notify()  # No successful snapshot yet.
        pg.cleanup()
        self.notify(errors=1)
        self.notify(snapshots_count=0)
        self.notify(end=14)
        self.notify(start=16)
        self.notify(module='n8n2')
        self.run_command.assert_not_called()
        self.notify()
        self.notify()
        self.run_command.assert_called_once_with('podman', 'volume', 'rm', pg.OLD)

    def test_replaced_source_is_preserved(self):
        self.prepare_backup()
        pg.cleanup()
        self.source['marker'] = 'another database'
        with self.assertRaisesRegex(RuntimeError, 'Source volume changed'):
            self.notify()
        self.run_command.assert_not_called()

    def test_wrong_mount_is_preserved(self):
        self.prepare_backup()
        pg.cleanup()
        self.output.return_value = '[]'
        with self.assertRaisesRegex(RuntimeError, 'not using the expected'):
            self.notify()
        self.run_command.assert_not_called()

    def test_destination_retires_copied_volume_after_its_own_backup(self):
        self.prepare_backup()
        self.target.update(CreatedAt='copied target')
        self.source['CreatedAt'] = 'copied source'
        with patch.object(sys, 'stdin', io.StringIO(json.dumps({'volumes': [pg.OLD, pg.NEW]}))):
            pg.reconcile_clone()
        self.assertFalse(pg.RECEIPT.exists())
        self.notify()
        self.run_command.assert_not_called()
        with patch.object(pg, 'dump'), patch.object(pg.time, 'time', return_value=15):
            pg.backup()
        pg.cleanup()
        self.target['marker'] = 'unrelated'
        with self.assertRaisesRegex(RuntimeError, 'Target volume changed'):
            self.notify()
        self.run_command.assert_not_called()
        self.target['marker'] = 'migration'
        self.notify()
        self.run_command.assert_called_once_with('podman', 'volume', 'rm', pg.OLD)

    def test_idle_bind_volume_uses_device_and_preserves_identity(self):
        bound = Path.cwd() / 'extra/n8n1/pgsql-data/_data'
        self.source.update(Options={'device': str(bound)}, Mountpoint='', CreatedAt='moved')
        self.assertEqual(pg.volume_path(self.source), bound)
        self.assertTrue(pg.source_matches(self.source, self.state))
        with patch.dict(os.environ, MODULE_ID='n8n1'):
            self.assertEqual(pg.target_device(self.source), bound.parents[1] / pg.NEW / '_data')
        self.output.return_value = '1024 pgsql-data'
        with patch.object(pg.shutil, 'disk_usage', return_value=Mock(free=2**31)):
            pg.verify_space(self.source, bound.parents[1])
        self.output.assert_called_once_with('podman', 'unshare', 'du', '-sb', bound)

    def test_new_bind_volume_root_is_traversable_by_postgres(self):
        bound = Path.cwd() / 'extra/n8n1/pgsql-data-v18/_data'
        del self.volumes[pg.NEW]

        def create_volume(*args):
            if args[:3] == ('podman', 'volume', 'create'):
                self.volumes[pg.NEW] = {'Options': {'device': str(bound)}}

        self.run_command.side_effect = create_volume
        mask = os.umask(0o077)
        try:
            pg.prepare_target(self.state, bound)
        finally:
            os.umask(mask)
        self.assertEqual(bound.stat().st_mode & 0o777, 0o755)

    def test_restore_accepts_precreated_empty_volumes(self):
        self.source['files'] = self.target['files'] = []
        pg.BACKUP.touch()
        with patch.object(pg, 'restore') as restore:
            pg.restore_backup()
        restore.assert_called_once()
        self.assertEqual(pg.read_json(pg.STATE), {'phase': 'ready'})

    def test_pre_cutover_backup_can_dump_running_pg16_without_retirement_receipt(self):
        patch.object(sys, 'argv', ['n8n-postgres', 'dump', '5']).start()
        self.output.return_value = json.dumps([
            {'Name': pg.OLD, 'Destination': '/var/lib/postgresql/data'}])
        with patch.object(pg, 'dump') as dump:
            pg.backup()
        dump.assert_called_once()
        pg.verify_server.assert_called_once_with(pg.DB, 16)
        self.assertFalse(pg.RECEIPT.exists())

    def test_retry_waits_for_running_n8n_and_refreshes_previous_service_state(self):
        pg.service_active.return_value = True
        with patch.object(pg, 'convert') as convert:
            def finish_conversion(state, _):
                self.assertTrue(state['running'])
                state['phase'] = 'starting'
                pg.write_json(pg.STATE, state)
            convert.side_effect = finish_conversion
            with patch.dict(os.environ, TCP_PORT='5678'):
                with patch.object(pg.subprocess, 'run', return_value=Mock(returncode=0)) as command:
                    pg.update()
        self.assertEqual(command.call_args.args[0][-1], 'http://127.0.0.1:5678/healthz/readiness')
        self.run_command.assert_not_called()

    def test_transfer_is_rejected_before_stopping_pg16(self):
        with self.assertRaisesRegex(RuntimeError, 'roll back before cloning or moving'):
            pg.check_transfer()
        self.run_command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
