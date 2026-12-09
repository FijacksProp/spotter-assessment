import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from routing.models import FuelStation


EARTH_RADIUS_MILES = 3958.7613


@dataclass(frozen=True)
class CandidateStation:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    retail_price: float
    latitude: float
    longitude: float
    mile_marker: float
    detour_miles: float


def _latlon_to_unit_xyz(lats_deg: np.ndarray, lons_deg: np.ndarray) -> np.ndarray:
    lat_r = np.radians(lats_deg)
    lon_r = np.radians(lons_deg)
    cos_lat = np.cos(lat_r)
    x = cos_lat * np.cos(lon_r)
    y = cos_lat * np.sin(lon_r)
    z = np.sin(lat_r)
    return np.column_stack((x, y, z))


def _miles_to_chord(miles: float) -> float:
    angle = min(miles / EARTH_RADIUS_MILES, np.pi)
    return 2.0 * np.sin(angle / 2.0)


def _chord_to_miles(chord: np.ndarray) -> np.ndarray:
    half = np.clip(chord / 2.0, 0.0, 1.0)
    return 2.0 * EARTH_RADIUS_MILES * np.arcsin(half)


def _haversine_segments_miles(lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    if len(lats) < 2:
        return np.array([0.0])
    lat1 = np.radians(lats[:-1])
    lat2 = np.radians(lats[1:])
    dlat = lat2 - lat1
    dlon = np.radians(lons[1:] - lons[:-1])
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * (np.sin(dlon / 2.0) ** 2)
    c = 2.0 * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))
    seg_miles = EARTH_RADIUS_MILES * c
    cum = np.empty(len(lats), dtype=np.float64)
    cum[0] = 0.0
    np.cumsum(seg_miles, out=cum[1:])
    return cum


class StationSpatialIndex:
    """In-memory KD-tree index over all US fuel stations for sub-5ms corridor queries."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded = False
        self._count = 0
        self._opis_ids: np.ndarray = np.array([])
        self._names: list[str] = []
        self._addresses: list[str] = []
        self._cities: list[str] = []
        self._states: list[str] = []
        self._prices: np.ndarray = np.array([])
        self._lats: np.ndarray = np.array([])
        self._lons: np.ndarray = np.array([])
        self._xyz: np.ndarray = np.empty((0, 3))
        self._tree: cKDTree | None = None

    def ensure_loaded(self, force_reload: bool = False) -> None:
        if self._loaded and not force_reload:
            return
        with self._lock:
            if self._loaded and not force_reload:
                return
            rows = list(
                FuelStation.objects.values_list(
                    'opis_id',
                    'name',
                    'address',
                    'city',
                    'state',
                    'retail_price',
                    'latitude',
                    'longitude',
                )
            )
            if not rows:
                self._count = 0
                self._tree = None
                self._loaded = True
                return

            self._opis_ids = np.array([r[0] for r in rows], dtype=np.int64)
            self._names = [r[1] for r in rows]
            self._addresses = [r[2] for r in rows]
            self._cities = [r[3] for r in rows]
            self._states = [r[4] for r in rows]
            self._prices = np.array([r[5] for r in rows], dtype=np.float64)
            self._lats = np.array([r[6] for r in rows], dtype=np.float64)
            self._lons = np.array([r[7] for r in rows], dtype=np.float64)
            self._xyz = _latlon_to_unit_xyz(self._lats, self._lons)
            self._tree = cKDTree(self._xyz)
            self._count = len(rows)
            self._loaded = True

    def reset(self) -> None:
        with self._lock:
            self._loaded = False

    def find_stations_along_route(
        self,
        route_coords: list[tuple[float, float]],
        total_route_miles: float,
        corridor_miles: float = 15.0,
    ) -> list[CandidateStation]:
        """Return candidate stations within `corridor_miles` of the route, ordered by mile marker."""
        self.ensure_loaded()
        if self._tree is None or self._count == 0 or len(route_coords) < 2:
            return []

        lons = np.array([c[0] for c in route_coords], dtype=np.float64)
        lats = np.array([c[1] for c in route_coords], dtype=np.float64)

        cum_miles = _haversine_segments_miles(lats, lons)
        if cum_miles[-1] > 0:
            cum_miles *= total_route_miles / cum_miles[-1]

        # Downsample very dense route vertices to ~0.35 mile spacing for fast KD-tree queries
        keep_idx = [0]
        last_m = 0.0
        for idx in range(1, len(cum_miles) - 1):
            if cum_miles[idx] - last_m >= 0.35:
                keep_idx.append(idx)
                last_m = cum_miles[idx]
        keep_idx.append(len(cum_miles) - 1)

        s_lats = lats[keep_idx]
        s_lons = lons[keep_idx]
        s_miles = cum_miles[keep_idx]
        route_xyz = _latlon_to_unit_xyz(s_lats, s_lons)

        radius_chord = _miles_to_chord(corridor_miles)
        hits = self._tree.query_ball_point(route_xyz, r=radius_chord)

        candidate_indices = sorted({idx for group in hits for idx in group})
        if not candidate_indices:
            return []

        cand_idx_arr = np.array(candidate_indices, dtype=np.int64)
        cand_xyz = self._xyz[cand_idx_arr]

        route_tree = cKDTree(route_xyz)
        dists_chord, nearest_route_pos = route_tree.query(cand_xyz)
        detour_miles_arr = _chord_to_miles(dists_chord)

        # Deduplicate co-located stations (same city centroid), keeping the lowest retail price
        best_by_coord: dict[tuple[float, float], CandidateStation] = {}
        for i, st_idx in enumerate(cand_idx_arr):
            detour = float(detour_miles_arr[i])
            if detour > corridor_miles:
                continue
            mile_marker = float(s_miles[nearest_route_pos[i]])
            coord_key = (round(float(self._lats[st_idx]), 5), round(float(self._lons[st_idx]), 5))
            cand = CandidateStation(
                opis_id=int(self._opis_ids[st_idx]),
                name=self._names[st_idx],
                address=self._addresses[st_idx],
                city=self._cities[st_idx],
                state=self._states[st_idx],
                retail_price=float(self._prices[st_idx]),
                latitude=float(self._lats[st_idx]),
                longitude=float(self._lons[st_idx]),
                mile_marker=mile_marker,
                detour_miles=detour,
            )
            existing = best_by_coord.get(coord_key)
            if existing is None or cand.retail_price < existing.retail_price:
                best_by_coord[coord_key] = cand

        candidates = list(best_by_coord.values())
        candidates.sort(key=lambda c: (c.mile_marker, c.retail_price))
        return candidates

    def find_cheapest_near_point(
        self,
        lat: float,
        lon: float,
        radius_miles: float = 25.0,
    ) -> CandidateStation | None:
        """Find the cheapest fuel station within `radius_miles` of a given coordinate."""
        self.ensure_loaded()
        if self._tree is None or self._count == 0:
            return None

        point_xyz = _latlon_to_unit_xyz(np.array([lat]), np.array([lon]))[0]
        indices = self._tree.query_ball_point(point_xyz, r=_miles_to_chord(radius_miles))
        if not indices:
            # Fallback to single nearest station anywhere
            dist_chord, st_idx = self._tree.query(point_xyz)
            detour = float(_chord_to_miles(np.array([dist_chord]))[0])
            return CandidateStation(
                opis_id=int(self._opis_ids[st_idx]),
                name=self._names[st_idx],
                address=self._addresses[st_idx],
                city=self._cities[st_idx],
                state=self._states[st_idx],
                retail_price=float(self._prices[st_idx]),
                latitude=float(self._lats[st_idx]),
                longitude=float(self._lons[st_idx]),
                mile_marker=0.0,
                detour_miles=detour,
            )

        best_idx = min(indices, key=lambda idx: float(self._prices[idx]))
        chord = float(np.linalg.norm(self._xyz[best_idx] - point_xyz))
        detour = float(_chord_to_miles(np.array([chord]))[0])
        return CandidateStation(
            opis_id=int(self._opis_ids[best_idx]),
            name=self._names[best_idx],
            address=self._addresses[best_idx],
            city=self._cities[best_idx],
            state=self._states[best_idx],
            retail_price=float(self._prices[best_idx]),
            latitude=float(self._lats[best_idx]),
            longitude=float(self._lons[best_idx]),
            mile_marker=0.0,
            detour_miles=detour,
        )


station_index = StationSpatialIndex()
