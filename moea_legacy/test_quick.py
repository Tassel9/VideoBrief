"""Quick test: scenario 1, 2-obj only"""
import _path_setup  # noqa: F401
import matplotlib; matplotlib.use('Agg')
from main_experiment import run_scenario

results = run_scenario(1, num_objectives=2)
print('\n=== Quick test passed ===')
for k, r in results.items():
    print(f"  {k}: {r['label']}, HV={r['hv']:.4f}, solutions={r['n_solutions']}")
