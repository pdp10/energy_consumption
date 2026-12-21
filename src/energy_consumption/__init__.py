"""Home Energy & Heat Pump Dashboard package."""

from energy_consumption._version import __version__
from energy_consumption.analytics import (
    combine_daily_consumption,
    generate_demo_data,
    summarize_consumption,
)
from energy_consumption.cache_store import (
    EnergyCacheStore,
    compute_missing_ranges,
    default_cache_db_path,
)
from energy_consumption.config import (
    AppSettings,
    WeatherSettings,
    clear_env_credentials,
    default_config_dir,
    default_writable_env_path,
    discover_env_file,
    load_settings,
    save_env_settings,
)
from energy_consumption.melcloud_client import (
    MelCloudAPIError,
    MelCloudConfig,
    fetch_atw_energy_consumption,
)
from energy_consumption.octopus_client import (
    OctopusAPIError,
    OctopusConfig,
    TariffInfo,
    aggregate_daily_consumption,
    apply_tariff_costs,
    extract_product_code,
    fetch_account_electricity_tariff,
    fetch_half_hourly_consumption,
    fetch_standing_charge,
    fetch_tariff_unit_rates,
)
from energy_consumption.secrets_store import (
    delete_secret,
    get_secret,
    is_keyring_available,
    set_secret,
)
from energy_consumption.weather_client import (
    WeatherAPIError,
    WeatherLocation,
    fetch_daily_weather,
    geocode_location,
)

__all__ = [
    "AppSettings",
    "EnergyCacheStore",
    "MelCloudAPIError",
    "MelCloudConfig",
    "OctopusAPIError",
    "OctopusConfig",
    "TariffInfo",
    "WeatherAPIError",
    "WeatherLocation",
    "WeatherSettings",
    "__version__",
    "aggregate_daily_consumption",
    "apply_tariff_costs",
    "clear_env_credentials",
    "combine_daily_consumption",
    "compute_missing_ranges",
    "default_cache_db_path",
    "default_config_dir",
    "default_writable_env_path",
    "delete_secret",
    "discover_env_file",
    "extract_product_code",
    "fetch_account_electricity_tariff",
    "fetch_atw_energy_consumption",
    "fetch_daily_weather",
    "fetch_half_hourly_consumption",
    "fetch_standing_charge",
    "fetch_tariff_unit_rates",
    "generate_demo_data",
    "geocode_location",
    "get_secret",
    "is_keyring_available",
    "load_settings",
    "save_env_settings",
    "set_secret",
    "summarize_consumption",
]
