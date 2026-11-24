"""Repeatable CPU replay of frozen activity evidence; no import-time writes."""
import json,tempfile,unittest
from pathlib import Path
from analyze_cupti_overlap import analyze

BASE=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
SOURCE=BASE/'cupti-runs/20261024-0304-native13'

class ExistingCuptiEvidence(unittest.TestCase):
    @unittest.skipUnless(SOURCE.is_dir(),'WSL frozen positive-control record is unavailable')
    def test_positive_control_keeps_sm_claim_unknown(self):
        with tempfile.TemporaryDirectory(prefix='nixie-cupti-cpu-') as temporary:
            folder=Path(temporary)
            (folder/'task1').symlink_to(SOURCE,target_is_directory=True)
            (folder/'metadata.json').write_text(json.dumps(dict(backend='native',mode='dual-stream',exit_codes={'1':0},note='CPU replay of immutable evidence')))
            result=analyze(folder)
            self.assertEqual(result['data_status'],'VALID_CUPTI_ACTIVITY_AND_DEVICE_SAMPLES')
            self.assertEqual(result['kernel_count'],8)
            self.assertGreater(result['cupti_activity_envelope_overlap_ns'],0)
            self.assertEqual(result['actual_simultaneous_sm_execution'],'UNKNOWN')

if __name__=='__main__':unittest.main()
