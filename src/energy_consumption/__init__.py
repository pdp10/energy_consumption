"""Home Energy & Heat Pump Dashboard package."""

from energy_consumption._version import __version__
from energy_consumption.analytics import (
    combine_daily_consumption,
    generate_demo_data,
    summarize_consumption,
)
from energy_consumption.config import AppSettings, load_settings
from energy_consumption.melcloud_client import (
    MelCloudAPIError,
    MelCloudConfig,
    fetch_atw_energy_consumption,
)
from energy_consumption.octopus_client import (
    OctopusAPIError,
    OctopusConfig,
    aggregate_daily_consumption,
    fetch_half_hourly_consumption,
)

__all__ = [
    "AppSettings",
    "MelCloudAPIError",
    "MelCloudConfig",
    "OctopusAPIError",
    "OctopusConfig",
    "__version__",
    "aggregate_daily_consumption",
    "combine_daily_consumption",
    "fetch_atw_energy_consumption",
    "fetch_half_hourly_consumption",
    "generate_demo_data",
    "load_settings",
    "summarize_consumption",
]
