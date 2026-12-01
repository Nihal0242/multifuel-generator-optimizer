"""
Interactive Streamlit Dashboard for the Multi-Fuel Generator Techno-Economic & Fuel-Mix Optimizer.

Designed for evaluating a Caterpillar C15 (400 kW Prime) captive generator at a
Bangladesh textile/garments factory across Diesel, Natural Gas, and LPG operating modes.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

from src.optimizer import (
    MODE_DIESEL,
    MODE_DUAL_LPG,
    MODE_DUAL_NG,
    SCENARIO_A,
    SCENARIO_B,
    SCENARIO_C,
    compute_diesel_price_sensitivity,
    format_summary_table,
    load_load_profile,
    load_specs,
    run_custom_optimization,
)

# Consistent color palette for operating modes across charts.
MODE_COLORS = {
    MODE_DUAL_NG: "#10B981",   # Emerald green: lowest cost & lowest CO2
    MODE_DUAL_LPG: "#F59E0B",  # Amber: backup dual-fuel during gas shortage
    MODE_DIESEL: "#EF4444",    # Red: 100% diesel fallback
}

# Two-line scenario labels for cleaner axis ticks without clipping in comparison charts.
SHORT_SCENARIO_LABELS = {
    SCENARIO_A: "Scenario A<br>(100% Diesel)",
    SCENARIO_B: "Scenario B<br>(Diesel + NG)",
    SCENARIO_C: "Scenario C<br>(Smart Multi-Fuel)",
}


@st.cache_data
def get_base_inputs() -> tuple[dict, pd.DataFrame]:
    """Load and cache the baseline JSON configuration and 24-hour load profile."""
    return load_specs(), load_load_profile()


def render_sidebar(base_specs: dict) -> dict:
    """Render interactive sensitivity controls in the sidebar and return chosen values."""
    prices = base_specs["fuel_prices_bdt"]
    financial = base_specs["financial"]
    lhv = base_specs["calorific_value_kwh"]
    default_sub_pct = int(round(float(base_specs["dual_fuel_substitution"]["max_gas_ratio"]) * 100))

    st.sidebar.header("Simulation Controls")

    st.sidebar.subheader("Fuel Prices (BDT)")
    diesel_price = st.sidebar.slider(
        "Diesel Price (BDT / L)",
        min_value=80.0,
        max_value=220.0,
        value=float(prices["diesel_per_liter"]),
        step=0.5,
    )
    ng_price = st.sidebar.slider(
        "Natural Gas Price (BDT / m³)",
        min_value=15.0,
        max_value=100.0,
        value=float(prices["natural_gas_per_m3"]),
        step=0.5,
    )
    lpg_price = st.sidebar.slider(
        "LPG Price (BDT / kg)",
        min_value=100.0,
        max_value=260.0,
        value=float(prices["lpg_per_kg"]),
        step=0.01,
    )

    # Display live thermal parity so users can see why the optimizer prefers NG, LPG, or Diesel.
    diesel_th = diesel_price / float(lhv["diesel_per_liter"])
    ng_th = ng_price / float(lhv["natural_gas_per_m3"])
    lpg_th = lpg_price / float(lhv["lpg_per_kg"])
    st.sidebar.caption(
        f"Thermal Cost (BDT/kWh_th): Diesel **{diesel_th:.2f}** | "
        f"NG **{ng_th:.2f}** | LPG **{lpg_th:.2f}**"
    )

    st.sidebar.subheader("Dual-Fuel & Gas Grid")
    max_gas_pct = st.sidebar.slider(
        "Max Gas Substitution Ratio (%)",
        min_value=30,
        max_value=75,
        value=default_sub_pct,
        step=1,
        help="Maximum share of diesel thermal energy displaced by Natural Gas or LPG.",
    )
    gas_outage_window = st.sidebar.slider(
        "Gas Pressure Drop / Outage Window",
        min_value=0,
        max_value=23,
        value=(17, 22),
        step=1,
        help="Inclusive hourly window when piped Natural Gas pressure drops.",
    )
    outage_hours = gas_outage_window[1] - gas_outage_window[0] + 1
    st.sidebar.caption(
        f"Gas offline: **{gas_outage_window[0]:02d}:00–{gas_outage_window[1]:02d}:59** "
        f"({outage_hours} hrs/day)"
    )

    st.sidebar.subheader("Financial Parameters")
    capex_bdt = st.sidebar.number_input(
        "Conversion Kit CAPEX (BDT)",
        min_value=0,
        max_value=10_000_000,
        value=int(financial["conversion_kit_capex_bdt"]),
        step=100_000,
        format="%d",
    )
    operating_days = st.sidebar.slider(
        "Operating Days / Year",
        min_value=150,
        max_value=365,
        value=int(financial["operating_days_per_year"]),
        step=5,
    )

    return {
        "diesel_price_bdt": diesel_price,
        "ng_price_bdt": ng_price,
        "lpg_price_bdt": lpg_price,
        "max_gas_ratio": max_gas_pct / 100.0,
        "gas_outage_window": gas_outage_window,
        "capex_bdt": float(capex_bdt),
        "operating_days_per_year": int(operating_days),
    }


def render_kpi_cards(summary_by_name: pd.DataFrame) -> None:
    """Render top KPI metric cards comparing Scenario C against Scenario A Baseline."""
    scen_a = summary_by_name.loc[SCENARIO_A]
    scen_c = summary_by_name.loc[SCENARIO_C]

    lcoe_delta = float(scen_c["lcoe_bdt_per_kwh"] - scen_a["lcoe_bdt_per_kwh"])
    co2_saved_tonnes = float(scen_a["annual_co2_tonnes"] - scen_c["annual_co2_tonnes"])

    col1, col2, col3, col4 = st.columns(4)

    with col1:
        st.metric(
            label="Optimized LCOE (BDT/kWh)",
            value=f"{scen_c['lcoe_bdt_per_kwh']:.2f}",
            delta=f"{lcoe_delta:+.2f} vs Diesel",
            delta_color="inverse",
        )

    with col2:
        st.metric(
            label="Annual Cost Savings",
            value=f"{scen_c['annual_cost_savings_bdt'] / 1e6:.2f}M BDT",
            delta=f"{scen_c['annual_cost_savings_pct']:.1f}% vs Baseline",
            delta_color="normal",
        )

    with col3:
        if np.isinf(scen_c["payback_months"]):
            payback_value = "N/A"
            payback_delta = "Savings <= 0"
        else:
            payback_value = f"{scen_c['payback_months']:.1f} mo"
            payback_delta = f"{scen_c['payback_years']:.2f} yr"

        st.metric(
            label="Simple Payback Period",
            value=payback_value,
            delta=payback_delta,
            delta_color="off",
        )

    with col4:
        st.metric(
            label="Annual CO2 Reduction",
            value=f"{co2_saved_tonnes:.1f} t/yr",
            delta=f"{scen_c['co2_reduction_pct']:.1f}% vs Baseline",
            delta_color="normal",
        )


def create_dispatch_chart(
    hourly_df: pd.DataFrame,
    outage_window: tuple[int, int],
) -> go.Figure:
    """Build Chart 1: 24-Hour Factory Load & Optimal Fuel Dispatch (Scenario C)."""
    fig = px.bar(
        hourly_df,
        x="hour",
        y="load_kw",
        color="mode",
        color_discrete_map=MODE_COLORS,
        category_orders={"mode": [MODE_DUAL_NG, MODE_DUAL_LPG, MODE_DIESEL]},
        custom_data=["fuel_cost_bdt", "co2_kg", "diesel_l", "ng_m3", "lpg_kg"],
        labels={
            "hour": "Hour of Day",
            "load_kw": "Factory Load (kW)",
            "mode": "Dispatch Mode",
        },
    )

    fig.update_traces(
        hovertemplate=(
            "<b>Hour %{x:02d}:00</b><br>"
            "Mode: %{fullData.name}<br>"
            "Load: %{y:.1f} kW<br>"
            "Fuel Cost: %{customdata[0]:,.0f} BDT/hr<br>"
            "Diesel: %{customdata[2]:.1f} L | NG: %{customdata[3]:.1f} m³ | LPG: %{customdata[4]:.1f} kg<br>"
            "CO2: %{customdata[1]:.1f} kg/hr"
            "<extra></extra>"
        )
    )

    outage_start, outage_end = sorted(outage_window)
    fig.add_vrect(
        x0=outage_start - 0.5,
        x1=outage_end + 0.5,
        fillcolor="rgba(239, 68, 68, 0.12)",
        line_width=1,
        line_dash="dash",
        line_color="rgba(239, 68, 68, 0.65)",
        annotation_text=f"Gas Outage ({outage_start:02d}:00–{outage_end:02d}:59)",
        annotation_position="top left",
    )

    fig.update_layout(
        xaxis=dict(tickmode="linear", tick0=0, dtick=1, range=[-0.6, 23.6]),
        yaxis=dict(rangemode="tozero"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        margin=dict(t=45, b=50, l=50, r=50),
        height=400,
    )
    return fig


def create_scenario_comparison_chart(summary_df: pd.DataFrame) -> go.Figure:
    """Build Chart 2: Grouped Bar Chart comparing Annual Fuel Cost & LCOE across scenarios."""
    labels = [SHORT_SCENARIO_LABELS[s] for s in summary_df["scenario"]]
    fuel_cost_millions = summary_df["annual_fuel_cost_bdt"] / 1_000_000.0
    lcoe_values = summary_df["lcoe_bdt_per_kwh"]

    fig = make_subplots(specs=[[{"secondary_y": True}]])

    fig.add_trace(
        go.Bar(
            name="Annual Fuel Cost (Million BDT)",
            x=labels,
            y=fuel_cost_millions,
            offsetgroup=0,
            marker_color="#3B82F6",
            text=[f"{val:.2f}M" for val in fuel_cost_millions],
            textposition="outside",
            hovertemplate="<b>%{x}</b><br>Annual Fuel Cost: %{y:.2f}M BDT<extra></extra>",
        ),
        secondary_y=False,
    )

    fig.add_trace(
        go.Bar(
            name="LCOE (BDT / kWh)",
            x=labels,
            y=lcoe_values,
            offsetgroup=1,
            marker_color="#10B981",
            text=[f"{val:.2f}" for val in lcoe_values],
            textposition="outside",
            hovertemplate="<b>%{x}</b><br>LCOE: %{y:.2f} BDT/kWh<extra></extra>",
        ),
        secondary_y=True,
    )

    fig.update_layout(
        barmode="group",
        xaxis=dict(tickangle=0),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        margin=dict(t=45, b=50, l=50, r=50),
        height=400,
    )
    fig.update_yaxes(
        title_text="Annual Fuel Cost (Million BDT)",
        range=[0, max(fuel_cost_millions) * 1.2],
        secondary_y=False,
    )
    fig.update_yaxes(
        title_text="LCOE (BDT / kWh)",
        range=[0, max(lcoe_values) * 1.2],
        secondary_y=True,
    )
    return fig


def create_sensitivity_chart(
    sensitivity_df: pd.DataFrame,
    current_diesel_price: float,
) -> go.Figure:
    """Build Chart 3: Diesel Price Sensitivity Analysis (-20% to +30%)."""
    fig = go.Figure()

    fig.add_trace(
        go.Scatter(
            x=sensitivity_df["pct_change"],
            y=sensitivity_df["scenario_c_savings_bdt"] / 1_000_000.0,
            mode="lines+markers",
            name="Scenario C: Smart Multi-Fuel",
            line=dict(color="#10B981", width=3),
            customdata=np.stack(
                [
                    sensitivity_df["diesel_price_bdt"],
                    sensitivity_df["scenario_c_savings_bdt"],
                    sensitivity_df["scenario_c_savings_pct"],
                ],
                axis=-1,
            ),
            hovertemplate=(
                "<b>Scenario C (Smart Multi-Fuel)</b><br>"
                "Diesel Price Change: %{x:+d}% (%{customdata[0]:.2f} BDT/L)<br>"
                "Annual Savings: %{customdata[1]:,.0f} BDT (%{customdata[2]:.1f}%)"
                "<extra></extra>"
            ),
        )
    )

    fig.add_trace(
        go.Scatter(
            x=sensitivity_df["pct_change"],
            y=sensitivity_df["scenario_b_savings_bdt"] / 1_000_000.0,
            mode="lines+markers",
            name="Scenario B: Dual-Fuel (NG Only)",
            line=dict(color="#6366F1", width=2, dash="dash"),
            customdata=np.stack(
                [
                    sensitivity_df["diesel_price_bdt"],
                    sensitivity_df["scenario_b_savings_bdt"],
                    sensitivity_df["scenario_b_savings_pct"],
                ],
                axis=-1,
            ),
            hovertemplate=(
                "<b>Scenario B (Dual-Fuel NG)</b><br>"
                "Diesel Price Change: %{x:+d}% (%{customdata[0]:.2f} BDT/L)<br>"
                "Annual Savings: %{customdata[1]:,.0f} BDT (%{customdata[2]:.1f}%)"
                "<extra></extra>"
            ),
        )
    )

    fig.add_vline(
        x=0,
        line_dash="dot",
        line_color="#64748B",
        annotation_text=f"Selected ({current_diesel_price:.1f} BDT/L)",
        annotation_position="top left",
    )

    fig.update_layout(
        xaxis_title="Diesel Price Change (%)",
        yaxis_title="Annual Cost Savings (Million BDT)",
        xaxis=dict(ticksuffix="%"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        margin=dict(t=45, b=50, l=50, r=50),
        height=400,
    )
    return fig


def render_data_and_export(summary_df: pd.DataFrame, hourly_c_df: pd.DataFrame) -> None:
    """Display the 3-scenario summary table and CSV download for the optimal 24h schedule."""
    st.subheader("Techno-Economic Summary Table")
    display_summary_df = format_summary_table(summary_df)
    st.dataframe(display_summary_df, width="stretch", hide_index=True)

    # Prepare clean rounded CSV export of the 24-hour optimized schedule.
    export_df = hourly_c_df.copy()
    numeric_cols = ["load_kw", "diesel_l", "ng_m3", "lpg_kg", "fuel_cost_bdt", "co2_kg"]
    export_df[numeric_cols] = export_df[numeric_cols].round(2)

    col_info, col_btn = st.columns([3, 1])
    with col_info:
        annual_kwh = summary_df.loc[0, "annual_energy_kwh"]
        st.caption(
            f"Total Annual Electricity Generated: **{annual_kwh:,.0f} kWh/yr** | "
            "Savings (%) reflects Operating Cost (Fuel + O&M) reduction vs. 100% Diesel Baseline."
        )
    with col_btn:
        st.download_button(
            label="Download 24h CSV",
            data=export_df.to_csv(index=False).encode("utf-8"),
            file_name="optimized_dispatch_schedule.csv",
            mime="text/csv",
            width="stretch",
        )

    with st.expander("View 24-Hour Optimized Dispatch Schedule (Scenario C)"):
        st.dataframe(export_df, width="stretch", hide_index=True)


def main() -> None:
    """Initialize Streamlit page layout, run real-time optimization, and render views."""
    st.set_page_config(
        page_title="Multi-Fuel Generator Optimizer",
        page_icon="⚡",
        layout="wide",
    )

    base_specs, base_load_df = get_base_inputs()
    params = render_sidebar(base_specs)

    results = run_custom_optimization(
        base_specs=base_specs,
        base_load_df=base_load_df,
        **params,
    )
    specs = results["specs"]
    summary_df = results["summary_df"]
    summary_by_name = summary_df.set_index("scenario")
    hourly_c_df = results["hourly_results"][SCENARIO_C]

    # Build sensitivity dataset using the exact active load profile (with outage window).
    active_load_df = hourly_c_df[["hour", "load_kw", "gas_available"]].copy()
    sensitivity_df = compute_diesel_price_sensitivity(specs, active_load_df)

    st.title("Multi-Fuel Generator Techno-Economic & Fuel-Mix Optimizer")
    st.caption(
        f"Generator: **{specs['generator']}** | Bangladesh Textile/Garments Factory "
        "Captive Power Simulation (Diesel, Natural Gas & LPG)"
    )

    render_kpi_cards(summary_by_name)
    st.divider()

    st.subheader("24-Hour Factory Load Profile & Optimal Fuel Dispatch (Scenario C)")
    st.plotly_chart(
        create_dispatch_chart(hourly_c_df, params["gas_outage_window"]),
        width="stretch",
    )

    col_left, col_right = st.columns(2)
    with col_left:
        st.subheader("Scenario Comparison: Annual Fuel Cost vs. LCOE")
        st.plotly_chart(create_scenario_comparison_chart(summary_df), width="stretch")
    with col_right:
        st.subheader("Diesel Price Sensitivity (-20% to +30% vs. Current)")
        st.plotly_chart(
            create_sensitivity_chart(sensitivity_df, params["diesel_price_bdt"]),
            width="stretch",
        )

    st.divider()
    render_data_and_export(summary_df, hourly_c_df)


if __name__ == "__main__":
    main()
