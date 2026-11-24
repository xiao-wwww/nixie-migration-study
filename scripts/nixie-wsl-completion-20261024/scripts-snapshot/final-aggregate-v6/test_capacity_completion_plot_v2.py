import copy
import unittest
import test_capacity_completion_plot as old
from plot_capacity_completion_v2 import payload


class ExplicitComparisonPlotTests(unittest.TestCase):
    def fixture(self,comparison,requests):
        d,a=old.PlotDataTests().fixture(mixed=True)
        d['groups'][0]['comparison_set']=comparison;a['groups'][0]['comparison_set']=comparison
        for row in a['runs']:row['requests']=requests
        return d,a
    def test_24_and_48_request_groups_are_selected_explicitly_not_combined(self):
        d24,a24=self.fixture('MIXED_REQUEST24_V1',24);d48,a48=self.fixture('MIXED_WINDOW48_V1',48)
        d48['groups'][0]['name']='window48';a48['groups'][0]['name']='window48'
        for row in a48['runs']:row['run_id']='new-'+row['run_id']
        for entry in a48['groups'][0]['entries']:entry['run_id']='new-'+entry['run_id']
        a48['groups'][0]['configuration_cells'][0]['run_ids']=['new-'+r for r in a48['groups'][0]['configuration_cells'][0]['run_ids']]
        design={'groups':d24['groups']+d48['groups']};aggregate={'groups':a24['groups']+a48['groups'],'runs':a24['runs']+a48['runs']}
        for name,n in [('MIXED_REQUEST24_V1',24),('MIXED_WINDOW48_V1',48)]:
            result=payload(design,aggregate,name)
            self.assertEqual(len(result['cells'][0]['points']),3);self.assertEqual(result['requests_per_run'],n)
            self.assertEqual({p['requests'] for p in result['cells'][0]['points']},{n})
    def test_wrong_request_count_or_implicit_comparison_is_rejected(self):
        d,a=self.fixture('MIXED_WINDOW48_V1',24)
        with self.assertRaises(ValueError):payload(d,a,'MIXED_WINDOW48_V1')
        with self.assertRaises(ValueError):payload(d,a,None)
    def test_window_pilot_cannot_become_performance_points(self):
        d,a=self.fixture('MIXED_WINDOW48_V1',48)
        d['groups'][0]['phase']='mixed-window-pilot';a['groups'][0]['phase']='mixed-window-pilot'
        result=payload(d,a,'MIXED_WINDOW48_V1')
        self.assertEqual(result['cells'],[]);self.assertEqual(result['cohorts'],[])


if __name__=='__main__':unittest.main()
