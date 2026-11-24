from pathlib import Path
root = Path('/home/biubiu/Nixie/src/daemon/src/runtime')
p = root / 'migration/mod.rs'
text = p.read_text()
text = text.replace('mod execution;\n', 'mod execution;\npub(crate) use execution::{DataMigrationTask, MigrationSpec, MigrationSpecEntry};\n')
p.write_text(text)
p = root / 'schedule/scheduler.rs'
text = p.read_text().replace('execution::{DataMigrationTask, MigrationSpec, MigrationSpecEntry},', 'DataMigrationTask, MigrationSpec, MigrationSpecEntry,')
text = text.replace('future.await\n                .map_err(|_| ScheduleError::Unavailable("diagnostic pre-enable residual response missing".to_string()))?',
                    'future.await\n                .ok_or_else(|| ScheduleError::Unavailable("diagnostic pre-enable residual response missing".to_string()))?')
text = text.replace('future.await.map_err(|_| reject("target residual response missing"))?',
                    'future.await.ok_or_else(|| reject("target residual response missing"))?')
p.write_text(text)
print('private execution types reexported within crate; residual Option futures handled correctly')
