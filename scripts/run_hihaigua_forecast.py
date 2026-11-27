"""Run the explicit, frozen UTC archive protocol; never changes source readiness gates."""

import json

from urban_water_research.counter_benchmark import run_benchmark

if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2, ensure_ascii=False))
