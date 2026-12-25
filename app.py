import re
import google.generativeai as genai
import pandas as pd
import plotly.express as px
import streamlit as st

# Page Configuration
st.set_page_config(page_title="GA Energy Portal", layout="wide")


# ----------------------------------------------------
# 🔐 FREE PASSWORD PROTECTION
# ----------------------------------------------------
def check_password():
    if "authenticated" not in st.session_state:
        st.session_state["authenticated"] = False

    if not st.session_state["authenticated"]:
        st.title("🔒 GA Energy Portal Login")
        user_password = st.text_input("Enter Portal Password", type="password")
        if st.button("Log In"):
            if user_password == "GAEnergy2026!":
                st.session_state["authenticated"] = True
                st.rerun()
            else:
                st.error("Incorrect password. Please try again.")
        return False
    return True


# ----------------------------------------------------
# 🔄 HELPER: AUTO-DETECT & PARSE CSV FORMAT
# ----------------------------------------------------
def load_and_parse_csv(uploaded_file, utility_col_name):
    """
    Supports two formats:
    1. Wide format: Site, Day, 00:00, 00:30, ..., 23:30
    2. Vertical format: Timestamp, Electricity_kWh, Gas_kWh
    """
    df = pd.read_csv(uploaded_file)
    df.columns = df.columns.astype(str).str.strip()

    time_cols = [c for c in df.columns if re.match(r"^\d{1,2}:\d{2}$", c)]

    if time_cols and "Day" in df.columns:
        id_vars = [c for c in ["Site", "Day"] if c in df.columns]
        melted = df.melt(
            id_vars=id_vars,
            value_vars=time_cols,
            var_name="TimeStr",
            value_name="kWh",
        )
        melted["kWh"] = pd.to_numeric(melted["kWh"], errors="coerce").fillna(0.0)
        melted["Timestamp"] = pd.to_datetime(
            melted["Day"].astype(str).str.strip() + " " + melted["TimeStr"].str.strip(),
            dayfirst=True,
            errors="coerce",
        )
        melted = melted.dropna(subset=["Timestamp"])
        melted["DayOfWeek"] = melted["Timestamp"].dt.day_name()
        melted["Time"] = melted["Timestamp"].dt.strftime("%H:%M")
        return melted[["Timestamp", "DayOfWeek", "Time", "kWh"]]

    if "Timestamp" in df.columns and utility_col_name in df.columns:
        df["Timestamp"] = pd.to_datetime(df["Timestamp"], dayfirst=True, errors="coerce")
        df = df.dropna(subset=["Timestamp"])
        df["DayOfWeek"] = df["Timestamp"].dt.day_name()
        df["Time"] = df["Timestamp"].dt.strftime("%H:%M")
        df["kWh"] = pd.to_numeric(df[utility_col_name], errors="coerce").fillna(0.0)
        return df[["Timestamp", "DayOfWeek", "Time", "kWh"]]

    return None


# ----------------------------------------------------
# 🚨 HELPER: AUTOMATED WASTE-FLAG ENGINE
# ----------------------------------------------------
def detect_waste_findings(df, utility_label, open_str, close_str, rate):
    findings = []
    work = df.copy()
    work["kW"] = work["kWh"] * 2.0
    work["Date"] = work["Timestamp"].dt.date
    work["IsWeekend"] = work["Timestamp"].dt.weekday >= 5

    # 1. Peak half-hour demand
    peak_idx = work["kWh"].idxmax()
    peak_row = work.loc[peak_idx]
    findings.append(
        {
            "Utility": utility_label,
            "Issue": "Peak Half-Hour Demand",
            "Evidence": f"{peak_row['kW']:.1f} kW ({peak_row['kWh']:.1f} kWh) at {peak_row['Timestamp']}",
            "Est_Cost_Impact": "High (Capacity/Peak)",
            "Action": "Stagger HVAC, EV, and heavy start-ups across a 30–60 min window.",
        }
    )

    # 2. Baseload creep (daily p10 vs median)
    daily_p10 = work.groupby("Date")["kWh"].quantile(0.10)
    baseline_ref = daily_p10.median()
    high_base_days = daily_p10[daily_p10 > baseline_ref * 1.15]
    if not high_base_days.empty:
        est_extra = float((high_base_days - baseline_ref).sum() * rate)
        findings.append(
            {
                "Utility": utility_label,
                "Issue": "Baseload Creep (>15% above median)",
                "Evidence": f"{len(high_base_days)} days above {baseline_ref:.1f} kWh p10",
                "Est_Cost_Impact": f"~£{est_extra:,.2f}",
                "Action": "Audit always-on plant, refrigeration, servers, and BMS overrides.",
            }
        )

    # 3. Weekend retention
    wkdy = work[~work["IsWeekend"]]["kWh"].mean()
    wknd = work[work["IsWeekend"]]["kWh"].mean()
    if wkdy > 0 and (wknd / wkdy) > 0.45:
        findings.append(
            {
                "Utility": utility_label,
                "Issue": "High Weekend Retention",
                "Evidence": f"Weekend avg is {(wknd / wkdy) * 100:.1f}% of weekday avg",
                "Est_Cost_Impact": "Medium–High",
                "Action": "Verify weekend setback schedules and unoccupied zone shut-offs.",
            }
        )

    # 4. Out-of-hours consumption
    ooh_kwh = float(work[(work["Time"] < open_str) | (work["Time"] > close_str)]["kWh"].sum())
    findings.append(
        {
            "Utility": utility_label,
            "Issue": "Out-of-Hours Consumption",
            "Evidence": f"{ooh_kwh:,.1f} kWh outside {open_str}–{close_str}",
            "Est_Cost_Impact": f"£{ooh_kwh * rate:,.2f}",
            "Action": "Check timeclocks, lighting occupancy sensors, and night purge settings.",
        }
    )

    return pd.DataFrame(findings), ooh_kwh


if check_password():
    st.title("⚡ GA Energy Portal - Load Profile Dashboard")

    # ----------------------------------------------------
    # 1. BUILDING HOURS, TARIFFS & AI API CONFIGURATION
    # ----------------------------------------------------
    st.sidebar.header("⚙️ Building Settings")
    open_time = st.sidebar.time_input("Opening Time", pd.to_datetime("08:00").time())
    close_time = st.sidebar.time_input("Closing Time", pd.to_datetime("18:00").time())

    st.sidebar.header("💷 Waste Cost Rates")
    elec_rate = st.sidebar.number_input(
        "Electricity Rate (£/kWh)", min_value=0.0, value=0.20, step=0.01, format="%.2f"
    )
    gas_rate = st.sidebar.number_input(
        "Gas Rate (£/kWh)", min_value=0.0, value=0.05, step=0.01, format="%.2f"
    )

    api_key = st.secrets.get("GEMINI_API_KEY", "")

    # ----------------------------------------------------
    # 2. FILE UPLOADERS (ELECTRICITY & GAS)
    # ----------------------------------------------------
    st.markdown(
        "Upload your supplier half-hourly CSV files below. Both the "
        "**UsageReport (`Site`, `Day`, `00:00`–`23:30`)** format and standard "
        "**`Timestamp`** format are supported."
    )

    up_col1, up_col2 = st.columns(2)
    with up_col1:
        elec_file = st.file_uploader("💡 Upload Electricity CSV", type=["csv"], key="elec")
    with up_col2:
        gas_file = st.file_uploader("🔥 Upload Gas CSV", type=["csv"], key="gas")

    days_order = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    open_str = open_time.strftime("%H:%M")
    close_str = close_time.strftime("%H:%M")

    ooh_elec = 0.0
    ooh_gas = 0.0
    findings_frames = []

    # ----------------------------------------------------
    # 3. LOAD PROFILE GRAPHS & WASTE ENGINE
    # ----------------------------------------------------
    col1, col2 = st.columns(2)

    if elec_file is not None:
        elec_df = load_and_parse_csv(elec_file, "Electricity_kWh")
        if elec_df is not None:
            with col1:
                st.subheader("💡 Electricity Load Profile (Avg kWh)")
                elec_pivot = elec_df.groupby(["Time", "DayOfWeek"])["kWh"].mean().unstack()
                existing_days = [d for d in days_order if d in elec_pivot.columns]
                elec_pivot = elec_pivot.sort_index()
                fig_elec = px.line(
                    elec_pivot,
                    x=elec_pivot.index,
                    y=existing_days,
                    labels={"value": "Avg kWh", "Time": "Time of Day", "variable": "Day"},
                )
                st.plotly_chart(fig_elec, use_container_width=True)

            elec_findings, ooh_elec = detect_waste_findings(
                elec_df, "Electricity", open_str, close_str, elec_rate
            )
            findings_frames.append(elec_findings)
        else:
            st.error("Could not recognise the Electricity CSV format.")

    if gas_file is not None:
        gas_df = load_and_parse_csv(gas_file, "Gas_kWh")
        if gas_df is not None:
            with col2:
                st.subheader("🔥 Gas Load Profile (Avg kWh)")
                gas_pivot = gas_df.groupby(["Time", "DayOfWeek"])["kWh"].mean().unstack()
                existing_days = [d for d in days_order if d in gas_pivot.columns]
                gas_pivot = gas_pivot.sort_index()
                fig_gas = px.line(
                    gas_pivot,
                    x=gas_pivot.index,
                    y=existing_days,
                    labels={"value": "Avg kWh", "Time": "Time of Day", "variable": "Day"},
                )
                st.plotly_chart(fig_gas, use_container_width=True)

            gas_findings, ooh_gas = detect_waste_findings(
                gas_df, "Gas", open_str, close_str, gas_rate
            )
            findings_frames.append(gas_findings)
        else:
            st.error("Could not recognise the Gas CSV format.")

    # ----------------------------------------------------
    # 4. METRICS, FINDINGS TABLE, EXPORT & AI ANALYSIS
    # ----------------------------------------------------
    if findings_frames:
        all_findings = pd.concat(findings_frames, ignore_index=True)
        cost_elec = ooh_elec * elec_rate
        cost_gas = ooh_gas * gas_rate
        total_waste_cost = cost_elec + cost_gas

        st.markdown("---")
        st.subheader("🚨 Out-of-Hours Energy Usage & Estimated Waste Cost")

        m1, m2, m3 = st.columns(3)
        m1.metric("Out-of-Hours Electricity", f"{ooh_elec:,.1f} kWh", f"£{cost_elec:,.2f}")
        m2.metric("Out-of-Hours Gas", f"{ooh_gas:,.1f} kWh", f"£{cost_gas:,.2f}")
        m3.metric("Total Estimated Waste Cost", f"£{total_waste_cost:,.2f}")

        st.subheader("🔎 Automated Waste-Flag Findings")
        st.dataframe(all_findings, use_container_width=True, hide_index=True)

        findings_md = "\n".join(
            f"- [{r['Utility']}] {r['Issue']}: {r['Evidence']} | Impact: {r['Est_Cost_Impact']} | Action: {r['Action']}"
            for _, r in all_findings.iterrows()
        )

        report_md = (
            f"# GA Energy Management Audit Summary\n\n"
            f"- Building Hours: {open_str} to {close_str}\n"
            f"- Out-of-Hours Electricity: {ooh_elec:,.1f} kWh (£{cost_elec:,.2f} @ £{elec_rate:.2f}/kWh)\n"
            f"- Out-of-Hours Gas: {ooh_gas:,.1f} kWh (£{cost_gas:,.2f} @ £{gas_rate:.2f}/kWh)\n"
            f"- Total Estimated Waste Cost: £{total_waste_cost:,.2f}\n\n"
            f"## Flagged Issues\n{findings_md}\n"
        )
        st.download_button(
            "⬇️ Download Findings Summary (.md)",
            data=report_md,
            file_name="ga_energy_findings.md",
            mime="text/markdown",
        )

        if api_key:
            if st.button("🤖 Run AI Out-of-Hours Waste Audit"):
                genai.configure(api_key=api_key)
                model = genai.GenerativeModel("gemini-1.5-flash")
                prompt = f"""
                Act as an energy auditor for GA Energy Management.
                Analyze these building stats and rule-based findings:
                - Building Hours: {open_str} to {close_str}
                - Out-of-Hours Electricity: {ooh_elec:,.1f} kWh (£{cost_elec:,.2f} at £{elec_rate:.2f}/kWh)
                - Out-of-Hours Gas: {ooh_gas:,.1f} kWh (£{cost_gas:,.2f} at £{gas_rate:.2f}/kWh)
                - Total Estimated Out-of-Hours Waste Cost: £{total_waste_cost:,.2f}
                - Flagged Findings:
                {findings_md}
                Provide a short, professional summary prioritizing the highest-cost waste issues and concrete next steps.
                """
                response = model.generate_content(prompt)
                st.info(response.text)
    else:
        st.info(
            "Upload an Electricity or Gas CSV file above to view the load profiles, "
            "automated waste flags, and out-of-hours analysis."
        )
