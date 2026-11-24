"""Reproduce locally with bounded sequential stages; never install dependencies."""
import subprocess
import sys
from pathlib import Path
from launcher import command, ENV, ROOT, SCRIPTS, MIRROR

ROOT.mkdir(parents=True,exist_ok=True)
command(ROOT/'tests','rebuild-open-abi',['cc','-std=c11','-O0','-Wall','-Wextra','-Werror',
       '-U_FORTIFY_SOURCE',str(MIRROR/'tests/open_abi_regression.c'),'-ldl','-o',str(MIRROR/'tests/open_abi_regression')])
for script,args in [('build_release.py',[]),('launcher.py',['baseline']),('pilot_matrix.py',[]),
                    ('post_build_validation.py',[]),('diagnostic_migration.py',[]),
                    ('diagnostic_full_residency.py',[]),('finalize.py',[]),('write_reports.py',[])]:
    subprocess.run([sys.executable,'-u',str(SCRIPTS/script),*args],env=ENV,check=True)
