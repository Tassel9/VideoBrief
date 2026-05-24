"""Quick smoke test — delete after use."""
import _path_setup  # noqa: F401
from config import Config
Config.MAX_GENERATIONS = 5
Config.POPULATION_SIZE = 10
Config.RL_ENABLED = False

from main_experiment import run_scenario
result = run_scenario(1, num_objectives=2, seeds=[42])
print("Smoke test PASSED")
print("Stats keys:", list(result["stats"].keys()))
for cfg, s in result["stats"].items():
    if cfg == "wilcoxon":
        continue
    print(f"  {cfg}: hv_mean={s['hv']['mean']:.4f}")
