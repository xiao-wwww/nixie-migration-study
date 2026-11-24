import ast
import hashlib
import json
import unittest
from pathlib import Path
from run_cache_capacity import MARGIN, stage_projection
from validate_cache_capacity import compare_numerical, NUMERICAL

MIB = 1024**2


class CacheWorkerMathNormalization(ast.NodeTransformer):
    """Remove only the reviewed native guard and observational cache hook."""
    def visit_Import(self, node):
        if len(node.names) == 1 and node.names[0].name == 'subprocess':
            return None
        return node

    def visit_FunctionDef(self, node):
        if node.name == 'trim_cache':
            return None
        return self.generic_visit(node)

    def visit_Expr(self, node):
        value = node.value
        if isinstance(value, ast.Call) and value.args and isinstance(value.args[0], ast.Constant) and value.args[0].value == '--trim-after-first-step':
            return None
        return self.generic_visit(node)

    def visit_If(self, node):
        test = ast.unparse(node.test)
        if test == 'a.trim_after_first_step' or test == "a.backend != 'native' or a.width != 10240 or a.steps != 32":
            return None
        return self.generic_visit(node)

    def visit_Constant(self, node):
        if node.value == 'NATIVE_CACHE_AWARE_REAL_MNIST_SERIAL_COMPUTE':
            node.value = 'REAL_MNIST_CAPACITY_INSTRUMENTED'
        return node


def equivalent_math(original, cache):
    left = ast.parse(original)
    right = CacheWorkerMathNormalization().visit(ast.parse(cache))
    return ast.dump(left, include_attributes=False) == ast.dump(right, include_attributes=False)


class CacheSafetyTests(unittest.TestCase):
    def setUp(self):
        self.cal = dict(stage_peak_reserved_bytes={1:64*MIB,2:512*MIB,3:516*MIB,4:2650*MIB},
                        context_overhead_bytes=128*MIB,margin_bytes=MARGIN)

    def test_measured_stage_replaces_underestimated_formula(self):
        result = stage_projection(dict(stage=4,reserved_bytes=500*MIB,estimated_increment_bytes=1),
                                  dict(gpu_free_bytes=3500*MIB,mem_available_bytes=5000*MIB),self.cal)
        self.assertEqual(result['requested_gpu_bytes'],2406*MIB)
        self.assertTrue(result['admit'])
        result = stage_projection(dict(stage=4,reserved_bytes=500*MIB),
                                  dict(gpu_free_bytes=3429*MIB,mem_available_bytes=5000*MIB),self.cal)
        self.assertFalse(result['admit'])

    def test_stage1_includes_context_and_ram_transient(self):
        result = stage_projection(dict(stage=1,reserved_bytes=0,estimated_host_transient_bytes=500*MIB),
                                  dict(gpu_free_bytes=4000*MIB,mem_available_bytes=2000*MIB),self.cal)
        self.assertEqual(result['requested_gpu_bytes'],448*MIB)
        self.assertFalse(result['admit'])
        self.assertIn('RAM_SAFETY_FLOOR',result['reasons'])

    def test_json_string_stage_keys_and_no_negative_increment(self):
        cal = json.loads(json.dumps(self.cal))
        result = stage_projection(dict(stage=4,reserved_bytes=3000*MIB),
                                  dict(gpu_free_bytes=2000*MIB,mem_available_bytes=5000*MIB),cal)
        self.assertEqual(result['remaining_allocator_bytes'],0)
        self.assertEqual(result['requested_gpu_bytes'],MARGIN)

    def test_unknown_stage_refused(self):
        with self.assertRaises(ValueError):
            stage_projection(dict(stage=5,reserved_bytes=0),dict(gpu_free_bytes=9000*MIB,mem_available_bytes=5000*MIB),self.cal)

    def test_all_losses_and_final_state_required(self):
        losses = [1.0]*32
        actual = {key:'same' for key in NUMERICAL}
        actual['loss_sha256'] = hashlib.sha256(json.dumps(losses).encode()).hexdigest()
        self.assertEqual(compare_numerical(actual,actual.copy(),losses,losses),[])
        changed = actual.copy();changed['final_state_sha256']='changed'
        self.assertTrue(compare_numerical(actual,changed,losses,losses))
        changed_losses = losses.copy();changed_losses[10]=2
        self.assertTrue(compare_numerical(actual,actual.copy(),losses,changed_losses))

    def test_original_training_ast_exactly_preserved(self):
        scripts = Path(__file__).parent
        original = (scripts/'capacity_worker.py').read_text()
        cache = (scripts/'capacity_cache_worker.py').read_text()
        self.assertTrue(equivalent_math(original,cache))
        self.assertFalse(equivalent_math(original,cache.replace('lr=.001','lr=.002')))
        self.assertFalse(equivalent_math(original,cache.replace('loss.backward()','loss.backward(retain_graph=True)')))


if __name__ == '__main__':
    unittest.main()
