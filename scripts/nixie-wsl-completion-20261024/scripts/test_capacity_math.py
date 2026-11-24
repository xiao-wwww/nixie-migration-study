import unittest
from capacity_math import MIB, mlp_sizes, pressure_proxy, safety_admission


class CapacityMathTests(unittest.TestCase):
    def test_explicit_three_layer_parameter_count(self):
        self.assertEqual(mlp_sizes(3)['parameters'], (784*3+3)+(3*3+3)+(3*10+10))

    def test_width_growth_is_quadratic_not_holder_bytes(self):
        a, b = mlp_sizes(8192), mlp_sizes(12288)
        self.assertEqual(a['parameters'], 8192**2+796*8192+10)
        self.assertGreater(b['persistent_training_bytes']/a['persistent_training_bytes'], 2)
        self.assertEqual(a['persistent_training_bytes'], 4*a['parameter_bytes'])

    def test_estimate_excludes_unmanaged_overhead(self):
        self.assertIn('NOT included', mlp_sizes(4096)['estimate_scope'])

    def test_safety_boundaries_and_separate_host_gate(self):
        self.assertTrue(safety_admission(2048*MIB, 2048*MIB, 1024*MIB, 512*MIB)['admit'])
        self.assertEqual(safety_admission(2048*MIB-1, 2048*MIB, 1024*MIB)['reasons'], ['GPU_SAFETY_FLOOR'])
        self.assertEqual(safety_admission(4096*MIB, 1536*MIB-1)['reasons'], ['RAM_SAFETY_FLOOR'])

    def test_negative_bytes_rejected(self):
        with self.assertRaises(ValueError):
            safety_admission(100, 100, -1)

    def test_pressure_proxy_preserves_caveat(self):
        p = pressure_proxy([60, 60], 100)
        self.assertEqual(p['rho'], 1.2)
        self.assertIn('need not coincide', p['scope'])


if __name__ == '__main__':
    unittest.main()
