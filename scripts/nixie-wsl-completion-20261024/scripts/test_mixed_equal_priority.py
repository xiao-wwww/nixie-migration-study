"""CPU-only isolation checks: never import or execute the experiment runner."""
import ast
import hashlib
from pathlib import Path
import unittest

from prepare_mixed_equal_priority import BASE_SHA256, expected_copy

SCRIPTS = Path(__file__).parent

class DiagnosticIsolationTests(unittest.TestCase):
    def setUp(self):
        self.original = (SCRIPTS / 'run_mixed_capacity.py').read_bytes()
        self.actual = (SCRIPTS / 'run_mixed_equal_priority.py').read_bytes()
        self.tree = ast.parse(self.actual)

    def test_frozen_source_and_only_three_changes(self):
        self.assertEqual(hashlib.sha256(self.original).hexdigest(), BASE_SHA256)
        self.assertEqual(self.actual, expected_copy(self.original))

    def test_truthful_priority_metadata(self):
        values = [keyword.value for node in ast.walk(self.tree) if isinstance(node, ast.Call)
                  for keyword in node.keywords if keyword.arg == 'priority_intent']
        self.assertEqual(len(values), 1)
        intent = values[0]
        self.assertIsInstance(intent, ast.Call)
        self.assertEqual(intent.func.id, 'dict')
        self.assertEqual({item.arg: ast.literal_eval(item.value) for item in intent.keywords},
                         dict(llm='interactive', train0='interactive', train1='interactive'))

    def test_actual_priority_commands_match_metadata(self):
        calls = [node for node in ast.walk(self.tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == 'set_priority']
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(ast.literal_eval(node.args[2]) == 'interactive' for node in calls))
        self.assertEqual(sum(isinstance(node.args[0], ast.Name) and node.args[0].id == 'job'
                             for node in calls), 1)

    def test_attribution_scope_and_stage_gates_unchanged(self):
        self.assertIn('Attribution-only', ast.get_docstring(self.tree))
        self.assertIn('not a formal performance cohort', ast.get_docstring(self.tree))
        baseline = ast.parse(self.original)
        for name in ('should_set_batch_priority', 'require_training_priorities',
                     'runtime_configuration_error', 'arrival_design'):
            before = next(node for node in baseline.body if isinstance(node, ast.FunctionDef) and node.name == name)
            after = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
            self.assertEqual(ast.dump(before), ast.dump(after))

if __name__ == '__main__':
    unittest.main(verbosity=2)
