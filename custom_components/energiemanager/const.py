"""Constants for the Energiemanager integration."""

DOMAIN = "energiemanager"
EVENT_PLAN_REASON = f"{DOMAIN}_plan_reason"

# Input entities (config keys)
CONF_Z1_POWER = "z1_power"
CONF_Z1_IMPORT = "z1_import"
CONF_Z1_EXPORT = "z1_export"
CONF_Z2_POWER = "z2_power"
CONF_Z2_IMPORT = "z2_import"
CONF_Z2_EXPORT = "z2_export"
CONF_Z3_POWER = "z3_power"
CONF_Z3_IMPORT = "z3_import"
CONF_Z3_EXPORT = "z3_export"
CONF_PV_AC_POWER = "pv_ac_power"
CONF_PV_AC_ENERGY = "pv_ac_energy"
CONF_PV_DC_POWER = "pv_dc_power"
CONF_PV_DC_ENERGY = "pv_dc_energy"
CONF_BAT_POWER = "battery_power"
CONF_BAT_SOC = "battery_soc"
CONF_ACIN_POWER = "acin_power"
CONF_HOUSE_POWER = "house_power"
CONF_SPOT_PRICE = "spot_price"
CONF_PV_AC_FORECAST = "pv_ac_forecast"
CONF_PV_DC_FORECAST = "pv_dc_forecast"
CONF_WEATHER = "weather"
CONF_OUTDOOR_TEMP = "outdoor_temp"
CONF_NAME_MAIN = "name_main"
CONF_NAME_SECONDARY = "name_secondary"
CONF_INVERT_BAT = "invert_battery_power"
CONF_INVERT_ACIN = "invert_acin_power"

REQUIRED_POWER = (CONF_Z1_POWER, CONF_Z2_POWER, CONF_Z3_POWER)

DEFAULT_NAME_MAIN = "Wir"
DEFAULT_NAME_SECONDARY = "Markus"

DEFAULTS = {
    CONF_NAME_MAIN: DEFAULT_NAME_MAIN,
    CONF_NAME_SECONDARY: DEFAULT_NAME_SECONDARY,
    CONF_Z1_POWER: "sensor.netzzahler_grid_power",
    CONF_Z1_IMPORT: "sensor.netzzahler_netz_bezug",
    CONF_Z1_EXPORT: "sensor.netzzahler_netz_einspeisung",
    CONF_Z2_POWER: "sensor.z2_power_total",
    CONF_Z2_IMPORT: "sensor.z2_bezug",
    CONF_Z2_EXPORT: "sensor.z2_einspeisung",
    CONF_Z3_POWER: "sensor.z3_power_total",
    CONF_Z3_IMPORT: "sensor.z3_bezug",
    CONF_Z3_EXPORT: "sensor.z3_einspeisung",
    CONF_PV_AC_POWER: "sensor.pv_zahler_pv_suddach_power",
    CONF_PV_AC_ENERGY: "sensor.pv_zahler_pv_suddach_gesamterzeugung",
    CONF_PV_DC_POWER: "sensor.garage_leistung_pv_ertrag",
    CONF_PV_DC_ENERGY: "sensor.victron_solar_charger_gesamterzeugung",
    CONF_BAT_POWER: "sensor.victron_battery_power",
    CONF_BAT_SOC: "sensor.venus_dc_batterie_ladestand",
    CONF_HOUSE_POWER: "sensor.ac_power_consumption",
    CONF_SPOT_PRICE: "sensor.epex_spot_data_market_price",
    CONF_PV_AC_FORECAST: "sensor.energy_production_today_3",
    CONF_PV_DC_FORECAST: "sensor.energy_production_today_4",
    CONF_WEATHER: "weather.wetter_bermatingen",
    CONF_OUTDOOR_TEMP: "sensor.vitocal_7470763204751123_outside_temperature",
}

# Battery / optimizer parameters exposed as number entities (same format)
BATTERY_PARAMS: dict[str, tuple[float, float, float, float, str, float]] = {
    "battery_capacity_kwh": (84.0, 1.0, 500.0, 0.1, "kWh", 1),
    "soc_min": (0.0, 0.0, 100.0, 1.0, "%", 1),
    "soc_max": (100.0, 0.0, 100.0, 1.0, "%", 1),
    "charge_max_kw": (11.0, 0.0, 50.0, 0.1, "kW", 1),
    "discharge_max_kw": (12.0, 0.0, 50.0, 0.1, "kW", 1),
    "eta_charge": (0.95, 0.5, 1.0, 0.001, "%", 100),
    "eta_discharge": (0.95, 0.5, 1.0, 0.001, "%", 100),
    "idle_on_w": (160.0, 0.0, 1000.0, 1.0, "W", 1),
    "idle_standby_w": (80.0, 0.0, 1000.0, 1.0, "W", 1),
    "wear_eur_per_kwh": (0.0119, 0.0, 0.5, 0.0001, "EUR/kWh", 1),
    "switch_cost_eur": (0.05, 0.0, 5.0, 0.01, "EUR", 1),
    "grid_limit_kw": (30.0, 1.0, 100.0, 0.1, "kW", 1),
}

# Forecast
FORECAST_HORIZON_H = 48
HISTORY_DAYS = 56

# Tariff parameters exposed as number entities:
# key -> (default, min, max, step, unit, display factor)
# Shares are stored as 0..1 but displayed in % (display factor 100).
TARIFF_PARAMS: dict[str, tuple[float, float, float, float, str, float]] = {
    "price_buy": (0.2566, 0.0, 1.0, 0.0001, "EUR/kWh", 1),
    "base_fee_month": (14.02, 0.0, 100.0, 0.01, "EUR", 1),
    "tenant_energy_factor": (0.75, 0.0, 1.0, 0.0001, "%", 100),
    "tenant_base_fee_share": (0.5, 0.0, 1.0, 0.0001, "%", 100),
    "ww_share": (0.40, 0.0, 1.0, 0.0001, "%", 100),
    "tenant_ww_share": (1 / 3, 0.0, 1.0, 0.0001, "%", 100),
    "tenant_heat_share": (72 / 209, 0.0, 1.0, 0.0001, "%", 100),
    "feedin_fee_pct": (0.03, 0.0, 0.5, 0.0001, "%", 100),
    "feedin_fixed_month": (8.93, 0.0, 100.0, 0.01, "EUR", 1),
    "marketing_month": (5.0, 0.0, 50.0, 0.01, "EUR", 1),
    "marketing_per_kwh": (0.0, 0.0, 0.1, 0.0001, "EUR/kWh", 1),
    "dyn_fees_per_kwh": (0.17, 0.0, 0.5, 0.0001, "EUR/kWh", 1),
    "wp_pause_backdate_days": (3, 0, 30, 1, "d", 1),
}

# Timing
UPDATE_INTERVAL_S = 10  # periodic integration tick
MIN_RECALC_S = 1.0  # throttle for state-change driven recalculation
MAX_GAP_S = 120.0  # integration gap above which data is considered stale
