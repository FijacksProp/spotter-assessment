import heapq
from dataclasses import dataclass

from routing.services.spatial_index import CandidateStation


EPS = 1e-6


class NoFeasibleFuelPlanError(Exception):
    """Raised when the route cannot be traversed within the 500-mile range constraint."""


@dataclass(frozen=True)
class FuelStopPlan:
    stop_number: int
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    latitude: float
    longitude: float
    mile_marker: float
    detour_miles: float
    price_per_gallon: float
    gallons_purchased: float
    cost_usd: float
    fuel_on_arrival_gallons: float
    fuel_after_fill_gallons: float


@dataclass(frozen=True)
class OptimizationResult:
    total_distance_miles: float
    max_range_miles: float
    vehicle_mpg: float
    tank_capacity_gallons: float
    total_gallons_consumed: float
    gallons_purchased_en_route: float
    starting_tank_gallons_used: float
    en_route_fuel_cost_usd: float
    starting_tank_fuel_cost_usd: float
    total_fuel_cost_usd: float
    starting_reference_station: CandidateStation | None
    fuel_stops: list[FuelStopPlan]
    corridor_miles_used: float
    candidate_stations_considered: int


def _solve_optimal_stops(
    candidates: list[CandidateStation],
    total_distance_miles: float,
    max_range_miles: float,
    mpg: float,
    stop_penalty_usd: float,
) -> list[FuelStopPlan] | None:
    """Pareto-pruned Dijkstra over (station, fuel_remaining) states.

    Finds the minimum-cost sequence of refueling stops respecting the 500-mile tank
    range, using `stop_penalty_usd` during search to avoid unrealistic micro-top-offs
    that save less than the inconvenience of exiting the highway.
    """
    n = len(candidates)
    xs = [c.mile_marker for c in candidates]
    ps = [c.retail_price for c in candidates]

    best: dict[tuple[int, float], float] = {}
    # Each node stores (prev_node_id, station_idx, gallons_bought, stop_cost, arrive_gal, after_gal)
    nodes: dict[int, tuple[int | None, int, float, float, float, float] | None] = {}
    next_id = 0
    pq: list[tuple[float, float, int, float, int]] = []

    first_cands = [j for j in range(n) if xs[j] <= max_range_miles + EPS]
    pareto_first: list[int] = []
    min_p = float('inf')
    for j in reversed(first_cands):
        if ps[j] < min_p - EPS:
            pareto_first.append(j)
            min_p = ps[j]
    pareto_first.reverse()

    for j in pareto_first:
        rem = max(0.0, max_range_miles - xs[j])
        best[(j, round(rem, 2))] = 0.0
        nid = next_id
        next_id += 1
        nodes[nid] = None
        heapq.heappush(pq, (0.0, 0.0, j, rem, nid))

    while pq:
        eff, real, i, arrive_f, nid = heapq.heappop(pq)
        key = (i, round(arrive_f, 2))
        if eff > best.get(key, float('inf')) + 1e-9:
            continue

        if i == n:
            raw_steps: list[tuple[int, float, float, float, float]] = []
            cur_id: int | None = nid
            while cur_id is not None and nodes[cur_id] is not None:
                prev_id, st_idx, gal, cost, arr_g, aft_g = nodes[cur_id]
                raw_steps.append((st_idx, gal, cost, arr_g, aft_g))
                cur_id = prev_id
            raw_steps.reverse()

            plan: list[FuelStopPlan] = []
            for stop_num, (st_idx, gal, cost, arr_g, aft_g) in enumerate(raw_steps, start=1):
                st = candidates[st_idx]
                plan.append(
                    FuelStopPlan(
                        stop_number=stop_num,
                        opis_id=st.opis_id,
                        name=st.name,
                        address=st.address,
                        city=st.city,
                        state=st.state,
                        latitude=st.latitude,
                        longitude=st.longitude,
                        mile_marker=round(st.mile_marker, 2),
                        detour_miles=round(st.detour_miles, 2),
                        price_per_gallon=round(st.retail_price, 4),
                        gallons_purchased=round(gal, 3),
                        cost_usd=round(cost, 2),
                        fuel_on_arrival_gallons=round(arr_g, 3),
                        fuel_after_fill_gallons=round(aft_g, 3),
                    )
                )
            return plan

        xi = xs[i]
        pi = ps[i]

        # Option A: Reach destination directly from station i
        dist_dest = total_distance_miles - xi
        if dist_dest <= max_range_miles + EPS:
            need = max(0.0, dist_dest - arrive_f)
            gal = need / mpg
            cost = gal * pi
            pen = stop_penalty_usd if gal > 1e-3 else 0.0
            new_eff = eff + cost + pen
            new_real = real + cost
            dkey = (n, 0.0)
            if new_eff < best.get(dkey, float('inf')) - 1e-9:
                best[dkey] = new_eff
                if gal > 1e-3:
                    cnid = next_id
                    next_id += 1
                    nodes[cnid] = (nid, i, gal, cost, arrive_f / mpg, dist_dest / mpg)
                else:
                    cnid = nid
                heapq.heappush(pq, (new_eff, new_real, n, 0.0, cnid))

        reach: list[int] = []
        for j in range(i + 1, n):
            dx = xs[j] - xi
            if dx > max_range_miles + EPS:
                break
            reach.append(j)
        if not reach:
            continue

        # Option B: Reach a strictly cheaper station j ahead (skipping i or buying exact minimum)
        min_seen = pi
        for j in reach:
            if ps[j] < min_seen - EPS:
                min_seen = ps[j]
                dx = xs[j] - xi
                if dx <= arrive_f + 1e-3:
                    rem = max(0.0, arrive_f - dx)
                    jkey = (j, round(rem, 2))
                    if eff < best.get(jkey, float('inf')) - 1e-9:
                        best[jkey] = eff
                        heapq.heappush(pq, (eff, real, j, rem, nid))
                else:
                    gal = (dx - arrive_f) / mpg
                    cost = gal * pi
                    new_eff = eff + cost + stop_penalty_usd
                    new_real = real + cost
                    jkey = (j, 0.0)
                    if new_eff < best.get(jkey, float('inf')) - 1e-9:
                        best[jkey] = new_eff
                        cnid = next_id
                        next_id += 1
                        nodes[cnid] = (nid, i, gal, cost, arrive_f / mpg, dx / mpg)
                        heapq.heappush(pq, (new_eff, new_real, j, 0.0, cnid))

        # Option C: Fill tank completely at i and move to Pareto-undominated reachable stations
        fill_miles = max(0.0, max_range_miles - arrive_f)
        fill_gal = fill_miles / mpg
        if fill_gal > 1e-3:
            cost_fill = fill_gal * pi
            new_eff_base = eff + cost_fill + stop_penalty_usd
            new_real_base = real + cost_fill

            pareto_next: list[int] = []
            min_p = float('inf')
            for j in reversed(reach):
                if ps[j] < min_p - EPS:
                    pareto_next.append(j)
                    min_p = ps[j]

            cnid = next_id
            next_id += 1
            nodes[cnid] = (nid, i, fill_gal, cost_fill, arrive_f / mpg, max_range_miles / mpg)

            for j in pareto_next:
                rem = max(0.0, max_range_miles - (xs[j] - xi))
                jkey = (j, round(rem, 2))
                if new_eff_base < best.get(jkey, float('inf')) - 1e-9:
                    best[jkey] = new_eff_base
                    heapq.heappush(pq, (new_eff_base, new_real_base, j, rem, cnid))

    return None


def optimize_fuel_stops(
    candidates: list[CandidateStation],
    total_distance_miles: float,
    starting_ref_station: CandidateStation | None,
    corridor_miles_used: float,
    max_range_miles: float = 500.0,
    mpg: float = 10.0,
    stop_penalty_usd: float = 0.0,
) -> OptimizationResult:
    """Compute the cost-optimal sequence of fuel stops along a route."""
    tank_capacity_gallons = max_range_miles / mpg
    total_gallons_consumed = total_distance_miles / mpg

    if total_distance_miles <= max_range_miles + EPS:
        ref_station = starting_ref_station or (candidates[0] if candidates else None)
        ref_price = ref_station.retail_price if ref_station else 0.0
        total_cost = round(total_gallons_consumed * ref_price, 2)
        return OptimizationResult(
            total_distance_miles=round(total_distance_miles, 2),
            max_range_miles=max_range_miles,
            vehicle_mpg=mpg,
            tank_capacity_gallons=tank_capacity_gallons,
            total_gallons_consumed=round(total_gallons_consumed, 3),
            gallons_purchased_en_route=0.0,
            starting_tank_gallons_used=round(total_gallons_consumed, 3),
            en_route_fuel_cost_usd=0.0,
            starting_tank_fuel_cost_usd=total_cost,
            total_fuel_cost_usd=total_cost,
            starting_reference_station=ref_station,
            fuel_stops=[],
            corridor_miles_used=corridor_miles_used,
            candidate_stations_considered=len(candidates),
        )

    if not candidates:
        raise NoFeasibleFuelPlanError(
            'No fuel stations found along the route within the corridor radius.'
        )

    stops = _solve_optimal_stops(
        candidates=candidates,
        total_distance_miles=total_distance_miles,
        max_range_miles=max_range_miles,
        mpg=mpg,
        stop_penalty_usd=stop_penalty_usd,
    )
    if stops is None:
        raise NoFeasibleFuelPlanError(
            'Route has a segment exceeding the 500-mile vehicle range without reachable fuel stations.'
        )

    en_route_gallons = sum(s.gallons_purchased for s in stops)
    en_route_cost = sum(s.cost_usd for s in stops)

    starting_gallons_used = max(0.0, total_gallons_consumed - en_route_gallons)
    ref_station = starting_ref_station or (
        min(
            (c for c in candidates if c.mile_marker <= max_range_miles),
            key=lambda c: c.retail_price,
            default=candidates[0],
        )
    )
    starting_cost = starting_gallons_used * ref_station.retail_price
    total_cost = en_route_cost + starting_cost

    return OptimizationResult(
        total_distance_miles=round(total_distance_miles, 2),
        max_range_miles=max_range_miles,
        vehicle_mpg=mpg,
        tank_capacity_gallons=tank_capacity_gallons,
        total_gallons_consumed=round(total_gallons_consumed, 3),
        gallons_purchased_en_route=round(en_route_gallons, 3),
        starting_tank_gallons_used=round(starting_gallons_used, 3),
        en_route_fuel_cost_usd=round(en_route_cost, 2),
        starting_tank_fuel_cost_usd=round(starting_cost, 2),
        total_fuel_cost_usd=round(total_cost, 2),
        starting_reference_station=ref_station,
        fuel_stops=stops,
        corridor_miles_used=corridor_miles_used,
        candidate_stations_considered=len(candidates),
    )
