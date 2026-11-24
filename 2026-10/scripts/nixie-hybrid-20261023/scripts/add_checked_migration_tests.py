from pathlib import Path
p=Path('/home/biubiu/Nixie/src/daemon/src/runtime/migration/execution.rs')
t=p.read_text();assert 'fn checked_responses_validate' not in t
marker='    struct TestBuffers {';assert t.count(marker)==1
t=t.replace(marker,Path(__file__).with_name('checked_migration_tests.rs.txt').read_text()+'\n'+marker)
p.write_text(t)
print('CHECKED_MIGRATION_TESTS_ADDED')
