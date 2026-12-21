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
        self.source = {'CreatedAt': 'original', 'Mountpoint': str(Path.cwd() / 'vol/_data')}
        self.target = {'Labels': {pg.LABEL: 'migration'}}
        self.volumes = {pg.OLD: self.source, pg.NEW: self.target}
        patch.object(pg, 'volume', side_effect=self.volumes.get).start()
        patch.object(pg, 'check_version').start()
        patch.object(pg, 'verify_server').start()
        self.state = {'phase': 'converting', 'source': 'original', 'id': 'migration',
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
        self.output.side_effect = ['', '1024 pgsql-data']
        with patch.object(pg.shutil, 'disk_usage', return_value=Mock(free=1024)):
            with self.assertRaisesRegex(RuntimeError, 'Insufficient space'):
                pg.update()
        self.run_command.assert_not_called()

    def test_unrelated_target_is_never_replaced(self):
        self.target['Labels'] = {}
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
        self.source['CreatedAt'] = 'another volume'
        with self.assertRaisesRegex(RuntimeError, 'Source volume changed'):
            self.notify()
        self.run_command.assert_not_called()

    def test_wrong_mount_is_preserved(self):
        self.prepare_backup()
        pg.cleanup()
        self.output.return_value = '[]'
        with self.assertRaisesRegex(RuntimeError, 'not using'):
            self.notify()
        self.run_command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
