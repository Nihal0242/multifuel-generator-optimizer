"""
Core Techno-Economic & Fuel-Mix Optimization Engine for the Multi-Fuel Generator.

This module loads the generator specifications (`data/specs.json`) and the 24-hour
factory load profile (`data/load_profile.csv`), interpolates baseline diesel fuel
consumption, simulates three operating scenarios (100% Diesel, Dual-Fuel NG, and
Smart Multi-Fuel Optimized), and computes annualized economic and CO2 metrics.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

# Project root paths so the module works cleanly regardless of working directory.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPECS_PATH = PROJECT_ROOT / "data" / "specs.json"
DEFAULT_PROFILE_PATH = PROJECT_ROOT / "data" / "load_profile.csv"

# Supported hourly operating modes.
MODE_DIESEL = "100% Diesel"
MODE_DUAL_NG = "Dual-Fuel (Diesel + NG)"
MODE_DUAL_LPG = "Dual-Fuel (Diesel + LPG)"

# Scenario identifiers used across simulation and summary tables.
SCENARIO_A = "Scenario A: 100% Diesel Baseline"
SCENARIO_B = "Scenario B: Dual-Fuel (Diesel + NG)"
SCENARIO_C = "Scenario C: Smart Multi-Fuel Optimized"


def load_specs(specs_path: Path = DEFAULT_SPECS_PATH) -> dict[str, Any]:
    """Load generator, fuel, emission, and financial parameters from JSON."""
    with Path(specs_path).open("r", encoding="utf-8") as file:
        return json.load(file)


def load_load_profile(profile_path: Path = DEFAULT_PROFILE_PATH) -> pd.DataFrame:
    """Load the 24-hour factory load profile CSV and validate expected columns."""
    df = pd.read_csv(profile_path)
    required_columns = {"hour", "load_kw", "gas_available"}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(f"Load profile is missing required columns: {sorted(missing)}")
    return df


def interpolate_diesel_consumption(load_kw: float, specs: dict[str, Any]) -> float:
    """
    Calculate baseline hourly diesel consumption (L/hr) using linear interpolation.

    Uses `numpy.interp` over the manufacturer's 25%, 50%, 75%, and 100% load points.
    Returns 0.0 when the generator has zero load.
    """
    if load_kw <= 0:
        return 0.0

    rated_power_kw = float(specs["rated_power_kw"])
    curve = specs["diesel_consumption_l_per_hr"]

    # Sort load percentage keys numerically so xp is strictly ascending for np.interp.
    sorted_points = sorted((float(pct), float(liters)) for pct, liters in curve.items())
    load_kw_points = [rated_power_kw * (pct / 100.0) for pct, _ in sorted_points]
    fuel_l_per_hr_points = [liters for _, liters in sorted_points]

    return float(np.interp(load_kw, load_kw_points, fuel_l_per_hr_points))


def calculate_hourly_mode_metrics(
    load_kw: float,
    mode: str,
    specs: dict[str, Any],
) -> dict[str, Any]:
    """
    Compute hourly fuel usage, fuel cost (BDT), and CO2 emissions (kg) for one mode.

    In dual-fuel modes, thermal energy displaced from diesel is converted to
    Natural Gas (m3) or LPG (kg) using Lower Heating Values (LHV) from `specs`.
    """
    baseline_diesel_l = interpolate_diesel_consumption(load_kw, specs)
    lhv = specs["calorific_value_kwh"]
    prices = specs["fuel_prices_bdt"]
    emissions = specs["co2_emission_kg"]
    sub_rules = specs["dual_fuel_substitution"]

    # Total thermal energy equivalent of the baseline diesel flow (kWh_th / hr).
    total_thermal_kwh = baseline_diesel_l * float(lhv["diesel_per_liter"])

    diesel_l = baseline_diesel_l
    ng_m3 = 0.0
    lpg_kg = 0.0

    if mode in (MODE_DUAL_NG, MODE_DUAL_LPG):
        # Respect both max gas substitution and minimum pilot diesel requirement.
        gas_ratio = min(
            float(sub_rules["max_gas_ratio"]),
            1.0 - float(sub_rules["min_pilot_diesel_ratio"]),
        )
        pilot_ratio = 1.0 - gas_ratio

        diesel_l = baseline_diesel_l * pilot_ratio
        displaced_energy_kwh = total_thermal_kwh * gas_ratio

        if mode == MODE_DUAL_NG:
            ng_m3 = displaced_energy_kwh / float(lhv["natural_gas_per_m3"])
        else:
            lpg_kg = displaced_energy_kwh / float(lhv["lpg_per_kg"])
    elif mode != MODE_DIESEL:
        raise ValueError(f"Unsupported operating mode: {mode}")

    fuel_cost_bdt = (
        diesel_l * float(prices["diesel_per_liter"])
        + ng_m3 * float(prices["natural_gas_per_m3"])
        + lpg_kg * float(prices["lpg_per_kg"])
    )
    co2_kg = (
        diesel_l * float(emissions["diesel_per_liter"])
        + ng_m3 * float(emissions["natural_gas_per_m3"])
        + lpg_kg * float(emissions["lpg_per_kg"])
    )

    return {
        "mode": mode,
        "diesel_l": diesel_l,
        "ng_m3": ng_m3,
        "lpg_kg": lpg_kg,
        "fuel_cost_bdt": fuel_cost_bdt,
        "co2_kg": co2_kg,
    }


def select_hourly_mode(
    load_kw: float,
    gas_available: bool,
    scenario: str,
    specs: dict[str, Any],
) -> dict[str, Any]:
    """Select the operating mode and compute hourly metrics for the given scenario."""
    if scenario == SCENARIO_A:
        return calculate_hourly_mode_metrics(load_kw, MODE_DIESEL, specs)

    if scenario == SCENARIO_B:
        # Use Natural Gas dual-fuel when gas is available; otherwise fall back to 100% Diesel.
        chosen_mode = MODE_DUAL_NG if gas_available else MODE_DIESEL
        return calculate_hourly_mode_metrics(load_kw, chosen_mode, specs)

    if scenario == SCENARIO_C:
        # Evaluate all physically available modes for this hour and pick the lowest cost.
        candidate_modes = [MODE_DIESEL, MODE_DUAL_LPG]
        if gas_available:
            candidate_modes.append(MODE_DUAL_NG)

        candidates = [
            calculate_hourly_mode_metrics(load_kw, mode, specs) for mode in candidate_modes
        ]
        return min(candidates, key=lambda item: item["fuel_cost_bdt"])

    raise ValueError(f"Unknown scenario: {scenario}")


def calculate_crf(discount_rate: float, lifetime_years: int) -> float:
    """
    Calculate the Capital Recovery Factor (CRF) to amortize CAPEX over project life.

    CRF = r * (1 + r)^n / ((1 + r)^n - 1)
    """
    if lifetime_years <= 0:
        raise ValueError("Project lifetime must be greater than 0 years.")
    if discount_rate == 0:
        return 1.0 / lifetime_years

    factor = (1.0 + discount_rate) ** lifetime_years
    return (discount_rate * factor) / (factor - 1.0)


def simulate_scenario(
    load_df: pd.DataFrame,
    specs: dict[str, Any],
    scenario: str,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Run an hourly 24-hour simulation and aggregate daily & annual totals."""
    hourly_records = []
    for row in load_df.itertuples(index=False):
        load_kw = float(row.load_kw)
        gas_available = bool(row.gas_available)
        metrics = select_hourly_mode(load_kw, gas_available, scenario, specs)
        hourly_records.append(
            {
                "hour": int(row.hour),
                "load_kw": load_kw,
                "gas_available": gas_available,
                **metrics,
            }
        )

    hourly_df = pd.DataFrame(hourly_records)

    financial = specs["financial"]
    operating_days = int(financial["operating_days_per_year"])
    om_rate = float(financial["om_cost_bdt_per_kwh"])
    discount_rate = float(financial["discount_rate"])
    lifetime_years = int(financial["project_lifetime_years"])

    # Dual-fuel / multi-fuel scenarios require the conversion kit CAPEX; baseline does not.
    requires_kit = scenario != SCENARIO_A
    capex_bdt = float(financial["conversion_kit_capex_bdt"]) if requires_kit else 0.0
    crf = calculate_crf(discount_rate, lifetime_years)
    annualized_capex_bdt = capex_bdt * crf

    daily_energy_kwh = float(hourly_df["load_kw"].sum())
    annual_energy_kwh = daily_energy_kwh * operating_days

    annual_fuel_cost_bdt = float(hourly_df["fuel_cost_bdt"].sum()) * operating_days
    annual_om_cost_bdt = annual_energy_kwh * om_rate
    annual_operating_cost_bdt = annual_fuel_cost_bdt + annual_om_cost_bdt
    annual_total_cost_bdt = annual_operating_cost_bdt + annualized_capex_bdt

    lcoe_bdt_per_kwh = annual_total_cost_bdt / annual_energy_kwh if annual_energy_kwh > 0 else 0.0
    annual_co2_tonnes = (float(hourly_df["co2_kg"].sum()) * operating_days) / 1000.0

    summary = {
        "scenario": scenario,
        "capex_bdt": capex_bdt,
        "annualized_capex_bdt": annualized_capex_bdt,
        "annual_energy_kwh": annual_energy_kwh,
        "annual_diesel_l": float(hourly_df["diesel_l"].sum()) * operating_days,
        "annual_ng_m3": float(hourly_df["ng_m3"].sum()) * operating_days,
        "annual_lpg_kg": float(hourly_df["lpg_kg"].sum()) * operating_days,
        "annual_fuel_cost_bdt": annual_fuel_cost_bdt,
        "annual_om_cost_bdt": annual_om_cost_bdt,
        "annual_operating_cost_bdt": annual_operating_cost_bdt,
        "annual_total_cost_bdt": annual_total_cost_bdt,
        "lcoe_bdt_per_kwh": lcoe_bdt_per_kwh,
        "annual_co2_tonnes": annual_co2_tonnes,
    }
    return hourly_df, summary


def run_optimization(
    specs: dict[str, Any] | None = None,
    load_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """
    Run all three scenarios and compute comparative savings, payback, and CO2 metrics.

    Returns a dictionary containing:
        - `specs`: loaded configuration dictionary
        - `hourly_results`: mapping of scenario name -> hourly DataFrame
        - `summary_df`: comparison DataFrame across all 3 scenarios
    """
    if specs is None:
        specs = load_specs()
    if load_df is None:
        load_df = load_load_profile()

    scenarios = [SCENARIO_A, SCENARIO_B, SCENARIO_C]
    hourly_results: dict[str, pd.DataFrame] = {}
    summaries: list[dict[str, Any]] = []

    for scenario in scenarios:
        hourly_df, summary = simulate_scenario(load_df, specs, scenario)
        hourly_results[scenario] = hourly_df
        summaries.append(summary)

    # Compare Scenarios B & C against Scenario A (100% Diesel Baseline).
    baseline = summaries[0]
    baseline_fuel_cost = baseline["annual_fuel_cost_bdt"]
    baseline_operating_cost = baseline["annual_operating_cost_bdt"]
    baseline_total_cost = baseline["annual_total_cost_bdt"]
    baseline_co2 = baseline["annual_co2_tonnes"]

    for item in summaries:
        # Annual O&M is identical across scenarios, so fuel savings == operating savings (BDT).
        operating_savings_bdt = baseline_operating_cost - item["annual_operating_cost_bdt"]
        fuel_savings_pct = (
            (operating_savings_bdt / baseline_fuel_cost) * 100.0
            if baseline_fuel_cost > 0
            else 0.0
        )
        operating_savings_pct = (
            (operating_savings_bdt / baseline_operating_cost) * 100.0
            if baseline_operating_cost > 0
            else 0.0
        )
        net_savings_bdt = baseline_total_cost - item["annual_total_cost_bdt"]

        capex = item["capex_bdt"]
        if capex == 0.0:
            payback_years = 0.0
            payback_months = 0.0
        elif operating_savings_bdt > 0:
            # Simple payback measures how fast annual operating cash savings repay CAPEX.
            payback_years = capex / operating_savings_bdt
            payback_months = payback_years * 12.0
        else:
            payback_years = float("inf")
            payback_months = float("inf")

        co2_reduction_pct = (
            ((baseline_co2 - item["annual_co2_tonnes"]) / baseline_co2) * 100.0
            if baseline_co2 > 0
            else 0.0
        )

        item["annual_cost_savings_bdt"] = operating_savings_bdt
        item["annual_cost_savings_pct"] = operating_savings_pct
        item["annual_fuel_savings_pct"] = fuel_savings_pct
        item["annual_net_savings_bdt"] = net_savings_bdt
        item["payback_years"] = payback_years
        item["payback_months"] = payback_months
        item["co2_reduction_pct"] = co2_reduction_pct

    summary_df = pd.DataFrame(summaries)
    return {
        "specs": specs,
        "hourly_results": hourly_results,
        "summary_df": summary_df,
    }


def build_dynamic_inputs(
    base_specs: dict[str, Any] | None = None,
    base_load_df: pd.DataFrame | None = None,
    diesel_price_bdt: float | None = None,
    ng_price_bdt: float | None = None,
    lpg_price_bdt: float | None = None,
    max_gas_ratio: float | None = None,
    capex_bdt: float | None = None,
    operating_days_per_year: int | None = None,
    gas_outage_window: tuple[int, int] | None = None,
) -> tuple[dict[str, Any], pd.DataFrame]:
    """
    Create updated copies of `specs` and `load_df` from interactive UI parameters.

    Any parameter left as `None` retains its value from `specs.json` / `load_profile.csv`.
    """
    specs = copy.deepcopy(base_specs if base_specs is not None else load_specs())
    load_df = (base_load_df if base_load_df is not None else load_load_profile()).copy()

    if diesel_price_bdt is not None:
        specs["fuel_prices_bdt"]["diesel_per_liter"] = float(diesel_price_bdt)
    if ng_price_bdt is not None:
        specs["fuel_prices_bdt"]["natural_gas_per_m3"] = float(ng_price_bdt)
    if lpg_price_bdt is not None:
        specs["fuel_prices_bdt"]["lpg_per_kg"] = float(lpg_price_bdt)

    if max_gas_ratio is not None:
        clamped_ratio = float(np.clip(max_gas_ratio, 0.0, 1.0))
        specs["dual_fuel_substitution"]["max_gas_ratio"] = clamped_ratio
        # Keep pilot diesel ratio complementary so dynamic ratios above 70% take effect.
        specs["dual_fuel_substitution"]["min_pilot_diesel_ratio"] = round(
            1.0 - clamped_ratio, 6
        )

    if capex_bdt is not None:
        specs["financial"]["conversion_kit_capex_bdt"] = float(capex_bdt)
    if operating_days_per_year is not None:
        specs["financial"]["operating_days_per_year"] = int(operating_days_per_year)

    if gas_outage_window is not None:
        start_hr, end_hr = sorted((int(gas_outage_window[0]), int(gas_outage_window[1])))
        load_df["gas_available"] = ~load_df["hour"].between(start_hr, end_hr)

    return specs, load_df


def run_custom_optimization(
    base_specs: dict[str, Any] | None = None,
    base_load_df: pd.DataFrame | None = None,
    diesel_price_bdt: float | None = None,
    ng_price_bdt: float | None = None,
    lpg_price_bdt: float | None = None,
    max_gas_ratio: float | None = None,
    capex_bdt: float | None = None,
    operating_days_per_year: int | None = None,
    gas_outage_window: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Run the 3-scenario optimization with dynamic sidebar/API parameters."""
    specs, load_df = build_dynamic_inputs(
        base_specs=base_specs,
        base_load_df=base_load_df,
        diesel_price_bdt=diesel_price_bdt,
        ng_price_bdt=ng_price_bdt,
        lpg_price_bdt=lpg_price_bdt,
        max_gas_ratio=max_gas_ratio,
        capex_bdt=capex_bdt,
        operating_days_per_year=operating_days_per_year,
        gas_outage_window=gas_outage_window,
    )
    return run_optimization(specs=specs, load_df=load_df)


def compute_diesel_price_sensitivity(
    specs: dict[str, Any],
    load_df: pd.DataFrame,
    pct_changes: list[int] | None = None,
) -> pd.DataFrame:
    """
    Evaluate Annual Savings across diesel price fluctuations (default -20% to +30%).

    Returns a DataFrame suitable for plotting sensitivity curves in the dashboard.
    """
    if pct_changes is None:
        pct_changes = list(range(-20, 35, 5))

    base_diesel_price = float(specs["fuel_prices_bdt"]["diesel_per_liter"])
    records = []

    for pct in pct_changes:
        varied_price = base_diesel_price * (1.0 + pct / 100.0)
        varied_specs = copy.deepcopy(specs)
        varied_specs["fuel_prices_bdt"]["diesel_per_liter"] = varied_price

        summary = run_optimization(specs=varied_specs, load_df=load_df)["summary_df"]
        summary_by_name = summary.set_index("scenario")

        records.append(
            {
                "pct_change": pct,
                "diesel_price_bdt": round(varied_price, 2),
                "scenario_b_savings_bdt": float(
                    summary_by_name.loc[SCENARIO_B, "annual_cost_savings_bdt"]
                ),
                "scenario_c_savings_bdt": float(
                    summary_by_name.loc[SCENARIO_C, "annual_cost_savings_bdt"]
                ),
                "scenario_b_savings_pct": float(
                    summary_by_name.loc[SCENARIO_B, "annual_cost_savings_pct"]
                ),
                "scenario_c_savings_pct": float(
                    summary_by_name.loc[SCENARIO_C, "annual_cost_savings_pct"]
                ),
            }
        )

    return pd.DataFrame(records)


def format_summary_table(summary_df: pd.DataFrame) -> pd.DataFrame:
    """Format the summary DataFrame into a human-readable table for terminal display."""
    display_rows = []
    for row in summary_df.itertuples(index=False):
        if row.capex_bdt == 0:
            payback_str = "N/A (Baseline)"
        elif np.isinf(row.payback_years):
            payback_str = "Never"
        else:
            payback_str = f"{row.payback_months:.1f} mo ({row.payback_years:.2f} yr)"

        display_rows.append(
            {
                "Scenario": row.scenario,
                "Annual Fuel Cost (BDT)": f"{row.annual_fuel_cost_bdt:,.0f}",
                "Annual O&M (BDT)": f"{row.annual_om_cost_bdt:,.0f}",
                "LCOE (BDT/kWh)": f"{row.lcoe_bdt_per_kwh:.2f}",
                "Annual Savings (BDT)": f"{row.annual_cost_savings_bdt:,.0f}",
                "Savings (%)": f"{row.annual_cost_savings_pct:.1f}%",
                "Payback Period": payback_str,
                "CO2 (tonnes/yr)": f"{row.annual_co2_tonnes:,.1f}",
                "CO2 Reduction": f"{row.co2_reduction_pct:.1f}%",
            }
        )
    return pd.DataFrame(display_rows)


def main() -> None:
    """Run the full simulation and print the techno-economic comparison summary."""
    results = run_optimization()
    specs = results["specs"]
    summary_df = results["summary_df"]

    annual_kwh = summary_df.loc[0, "annual_energy_kwh"]
    annual_om = summary_df.loc[0, "annual_om_cost_bdt"]
    kit_capex = float(specs["financial"]["conversion_kit_capex_bdt"])
    annualized_capex = summary_df.loc[1, "annualized_capex_bdt"]
    operating_days = int(specs["financial"]["operating_days_per_year"])

    print("=" * 105)
    print(f"Techno-Economic & Fuel-Mix Summary: {specs['generator']}")
    print("=" * 105)
    print(
        f"Operating Days/Year : {operating_days} days | "
        f"Annual Generation : {annual_kwh:,.0f} kWh/yr | "
        f"Annual O&M Cost : {annual_om:,.0f} BDT/yr"
    )
    print(
        f"Conversion Kit CAPEX: {kit_capex:,.0f} BDT | "
        f"Amortized CAPEX (10 yr @ 10%): {annualized_capex:,.0f} BDT/yr"
    )
    print("-" * 105)

    display_df = format_summary_table(summary_df)
    print(display_df.to_string(index=False))
    print("=" * 105)

    # Show hourly mode distribution for Scenario C to highlight multi-fuel switching.
    mode_counts = results["hourly_results"][SCENARIO_C]["mode"].value_counts().to_dict()
    print("Scenario C Hourly Dispatch Breakdown (hours/day):", mode_counts)


if __name__ == "__main__":
    main()
