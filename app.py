import streamlit as st
import pandas as pd
import plotly.express as px
import google.generativeai as genai
import re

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

    # Check if wide format (has time columns like 00:00, 00:30)
    time_cols = [c for c in df.columns if re.match(r"^\d{1,2}:\d{2}$", c)]

    if time_cols and "Day" in df.columns:
        id_vars = [c for c in ["Site", "Day"] if c in df.columns]
        melted = df.melt(id_vars=id_vars, value_vars=time_cols,
                         var_name="TimeStr", value_name="kWh")
        melted["kWh"] = pd.to_numeric(melted["kWh"], errors="coerce").fillna(0.0)
        # Combine UK date format (DD/MM/YYYY) with time
        melted["Timestamp"] = pd.to_datetime(
            melted["Day"].astype(str).str.strip() + " " + melted["TimeStr"].str.strip(),
            dayfirst=True,
            errors="coerce"
        )
        melted = melted.dropna(subset=["Timestamp"])
        melted["DayOfWeek"] = melted["Timestamp"].dt.day_name()
        melted["Time"] = melted["Timestamp"].dt.strftime("%H:%M")
        return melted[["Timestamp", "DayOfWeek", "Time", "kWh"]]

    # Fallback: Vertical format
    elif "Timestamp" in df.columns and utility_col_name in df.columns:
        df["Timestamp"] = pd.to_datetime(df["Timestamp"], dayfirst=True, errors="coerce")
        df = df.dropna(subset=["Timestamp"])
        df["DayOfWeek"] = df["Timestamp"].dt.day_name()
        df["Time"] = df["Timestamp"].dt.strftime("%H:%M")
        df["kWh"] = pd.to_numeric(df[utility_col_name], errors="coerce").fillna(0.0)
        return df[["Timestamp", "DayOfWeek", "Time", "kWh"]]

    else:
        return None


if check_password():
    st.title("⚡ GA Energy Portal - Load Profile Dashboard")

    # ----------------------------------------------------
    # 1. BUILDING HOURS & AI API CONFIGURATION
    # ----------------------------------------------------
    st.sidebar.header("⚙️ Building Settings")
    open_time = st.sidebar.time_input("Opening Time", pd.to_datetime("08:00").time())
    close_time = st.sidebar.time_input("Closing Time", pd.to_datetime("18:00").time())

    api_key = st.secrets.get("GEMINI_API_KEY", "")

    # ----------------------------------------------------
    # 2. FILE UPLOADERS (ELECTRICITY & GAS)
    # ----------------------------------------------------
    st.markdown("Upload your supplier half-hourly CSV files below. Both the **UsageReport (`Site`, `Day`, `00:00`–`23:30`)** format and standard **`Timestamp`** format are supported.")

    up_col1, up_col2 = st.columns(2)
    with up_col1:
        elec_file = st.file_uploader("💡 Upload Electricity CSV", type=["csv"], key="elec")
    with up_col2:
        gas_file = st.file_uploader("🔥 Upload Gas CSV", type=["csv"], key="gas")

    days_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    open_str = open_time.strftime("%H:%M")
    close_str = close_time.strftime("%H:%M")

    ooh_elec = 0.0
    ooh_gas = 0.0
    has_data = False

    # ----------------------------------------------------
    # 3. LOAD PROFILE GRAPHS
    # ----------------------------------------------------
    col1, col2 = st.columns(2)

    if elec_file is not None:
        elec_df = load_and_parse_csv(elec_file, "Electricity_kWh")
        if elec_df is not None:
            has_data = True
            with col1:
                st.subheader("💡 Electricity Load Profile (Avg kWh)")
                elec_pivot = elec_df.groupby(["Time", "DayOfWeek"])["kWh"].mean().unstack()
                existing_days = [d for d in days_order if d in elec_pivot.columns]
                elec_pivot = elec_pivot.sort_index()
                fig_elec = px.line(
                    elec_pivot, x=elec_pivot.index, y=existing_days,
                    labels={"value": "Avg kWh", "Time": "Time of Day", "variable": "Day"}
                )
                st.plotly_chart(fig_elec, use_container_width=True)

            ooh_mask = (elec_df["Time"] < open_str) | (elec_df["Time"] > close_str)
            ooh_elec = elec_df[ooh_mask]["kWh"].sum()
        else:
            st.error("Could not recognise the Electricity CSV format.")

    if gas_file is not None:
        gas_df = load_and_parse_csv(gas_file, "Gas_kWh")
        if gas_df is not None:
            has_data = True
            with col2:
                st.subheader("🔥 Gas Load Profile (Avg kWh)")
                gas_pivot = gas_df.groupby(["Time", "DayOfWeek"])["kWh"].mean().unstack()
                existing_days = [d for d in days_order if d in gas_pivot.columns]
                gas_pivot = gas_pivot.sort_index()
                fig_gas = px.line(
                    gas_pivot, x=gas_pivot.index, y=existing_days,
                    labels={"value": "Avg kWh", "Time": "Time of Day", "variable": "Day"}
                )
                st.plotly_chart(fig_gas, use_container_width=True)

            ooh_mask = (gas_df["Time"] < open_str) | (gas_df["Time"] > close_str)
            ooh_gas = gas_df[ooh_mask]["kWh"].sum()
        else:
            st.error("Could not recognise the Gas CSV format.")

    # ----------------------------------------------------
    # 4. OUT-OF-HOURS CONSUMPTION & AI ANALYSIS
    # ----------------------------------------------------
    if has_data:
        st.markdown("---")
        st.subheader("🚨 Out-of-Hours Energy Usage Analysis")

        m1, m2 = st.columns(2)
        m1.metric("Out-of-Hours Electricity", f"{ooh_elec:,.1f} kWh")
        m2.metric("Out-of-Hours Gas", f"{ooh_gas:,.1f} kWh")

        if api_key:
            if st.button("🤖 Run AI Out-of-Hours Waste Audit"):
                genai.configure(api_key=api_key)
                model = genai.GenerativeModel("gemini-1.5-flash")
                prompt = f"""
                Act as an energy auditor for GA Energy Management.
                Analyze these building stats:
                - Building Hours: {open_str} to {close_str}
                - Total Out-of-Hours Electricity Wasted: {ooh_elec:,.1f} kWh
                - Total Out-of-Hours Gas Wasted: {ooh_gas:,.1f} kWh
                Provide a short, professional 3-bullet summary explaining potential waste sources (e.g., HVAC running overnight, lighting left on) and recommended actions to save cost.
                """
                response = model.generate_content(prompt)
                st.info(response.text)
    else:
        st.info("Upload an Electricity or Gas CSV file above to view the load profiles and out-of-hours analysis.")
