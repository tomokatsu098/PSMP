"""
Backward compatibility alias for tools.data_loaders.real_data_loader.
"""
from tools.data_loaders.real_data_loader import (
    RealTripDataLoader,
    calculate_haversine_distance_km,
    get_season_name,
)

__all__ = [
    "RealTripDataLoader",
    "calculate_haversine_distance_km",
    "get_season_name",
]
