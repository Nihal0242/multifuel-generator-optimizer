"""
Generate a realistic 24-hour load profile for a Bangladesh textile/garments factory.

The script reads the generator's rated capacity from `data/specs.json`, builds an
hourly load profile (Hours 0 to 23) across three factory shifts, models the evening
natural gas pressure drop (17:00 to 22:00), and saves the result to
`data/load_profile.csv`.
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd

# Resolve paths relative to the project root so the script works from any directory.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPECS_PATH = PROJECT_ROOT / "data" / "specs.json"
OUTPUT_PATH = PROJECT_ROOT / "data" / "load_profile.csv"

# Fixed random seed so the generated load profile is reproducible on every run.
DEFAULT_SEED = 42

# Realistic baseline load factors (% of rated power) for each hour of the day:
# - Night base load (23:00-07:00): 30% to 40%
# - Daytime peak (08:00-17:00): 75% to 90% (includes a slight lunch dip around 13:00)
# - Evening shift (18:00-22:00): 55% to 65%
HOURLY_BASE_LOAD_FACTOR = {
    0: 0.33,
    1: 0.32,
    2: 0.31,
    3: 0.31,
    4: 0.32,
    5: 0.34,
    6: 0.37,
    7: 0.39,
    8: 0.78,
    9: 0.84,
    10: 0.87,
    11: 0.89,
    12: 0.88,
    13: 0.77,
    14: 0.86,
    15: 0.89,
    16: 0.87,
    17: 0.81,
    18: 0.64,
    19: 0.62,
    20: 0.60,
    21: 0.58,
    22: 0.56,
    23: 0.35,
}


def load_rated_power(specs_path: Path) -> float:
    """Read the generator rated power (in kW) from the JSON specs file."""
    with specs_path.open("r", encoding="utf-8") as file:
        specs = json.load(file)
    return float(specs["rated_power_kw"])


def get_load_percentage_range(hour: int) -> tuple[float, float]:
    """Return the allowed (min_ratio, max_ratio) load range for a given hour."""
    if 8 <= hour <= 17:
        # Daytime peak shift: 75% to 90% load
        return 0.75, 0.90
    if 18 <= hour <= 22:
        # Evening shift: 55% to 65% load
        return 0.55, 0.65
    # Night base load (23:00 to 07:00): 30% to 40% load
    return 0.30, 0.40


def is_gas_available(hour: int) -> bool:
    """
    Determine whether piped natural gas is available at the given hour.

    In Bangladesh, peak-hour residential/grid demand causes a gas pressure drop
    from 17:00 to 22:00 (inclusive), making gas unavailable for dual-fuel mode.
    """
    return not (17 <= hour <= 22)


def generate_load_profile(rated_power_kw: float, seed: int = DEFAULT_SEED) -> pd.DataFrame:
    """
    Build a 24-hour factory load profile DataFrame.

    Columns:
        - hour: Integer hour of day (0 to 23)
        - load_kw: Electrical load demand in kW
        - gas_available: Boolean indicating piped natural gas availability
    """
    rng = np.random.default_rng(seed)
    rows = []

    for hour in range(24):
        min_ratio, max_ratio = get_load_percentage_range(hour)
        base_ratio = HOURLY_BASE_LOAD_FACTOR[hour]

        # Add small realistic hour-to-hour fluctuation, clipped to the shift bounds.
        variation = rng.uniform(-0.015, 0.015)
        actual_ratio = float(np.clip(base_ratio + variation, min_ratio, max_ratio))
        load_kw = round(rated_power_kw * actual_ratio, 1)

        rows.append(
            {
                "hour": hour,
                "load_kw": load_kw,
                "gas_available": is_gas_available(hour),
            }
        )

    return pd.DataFrame(rows, columns=["hour", "load_kw", "gas_available"])


def main() -> None:
    """Load generator specs, generate the 24-hour CSV, and print a short preview."""
    rated_power_kw = load_rated_power(SPECS_PATH)
    df = generate_load_profile(rated_power_kw=rated_power_kw)

    # Ensure the output folder exists before writing the CSV.
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUTPUT_PATH, index=False)

    print(f"Saved 24-hour load profile ({len(df)} rows) to: {OUTPUT_PATH}")
    print("\nFirst 10 rows:")
    print(df.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
