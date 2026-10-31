"""Road routes to the nearest listed hospital using an OSRM-compatible service."""

import asyncio
import os

import httpx


class RouteUnavailable(Exception):
    """The configured routing provider could not produce a usable route."""


async def _get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict | None = None,
) -> httpx.Response:
    for attempt in range(2):
        try:
            response = await client.get(url, params=params, timeout=20)
            if response.status_code >= 500 and attempt == 0:
                await asyncio.sleep(0.25)
                continue
            response.raise_for_status()
            return response
        except (httpx.TimeoutException, httpx.NetworkError):
            if attempt == 1:
                raise
            await asyncio.sleep(0.25)
    raise RouteUnavailable("The road-routing provider did not respond after retrying.")


def _instruction(step: dict) -> str:
    maneuver = step.get("maneuver") or {}
    kind = str(maneuver.get("type") or "continue").replace("_", " ")
    modifier = maneuver.get("modifier")
    road_name = step.get("name") or ""
    road_ref = step.get("ref") or ""
    road = f"{road_ref} ({road_name})" if road_ref and road_name and road_ref != road_name else road_name or road_ref
    toward = step.get("destinations") or ""

    if kind == "depart":
        text = f"Start on {road}" if road else "Start route"
    elif kind == "arrive":
        text = "Arrive at destination"
    elif kind in {"roundabout", "rotary"}:
        exit_number = maneuver.get("exit")
        text = f"At the roundabout, take exit {exit_number}" if exit_number else "Enter the roundabout"
    elif kind == "turn" and modifier:
        text = f"Turn {modifier}"
    elif kind == "fork" and modifier:
        text = f"Keep {modifier}"
    elif kind == "end of road" and modifier:
        text = f"At the end of the road, turn {modifier}"
    elif kind in {"merge", "on ramp", "off ramp"} and modifier:
        text = f"{kind.capitalize()} {modifier}"
    else:
        text = "Continue" if kind in {"continue", "new name", "notification"} else kind.capitalize()

    if road and kind not in {"depart", "arrive", "roundabout", "rotary"}:
        text += f" onto {road}"
    if toward:
        text += f" toward {toward}"
    return text


async def nearest_hospital_route(
    lat: float,
    lng: float,
    hospitals: list[dict],
    client: httpx.AsyncClient | None = None,
) -> dict:
    usable = [
        hospital for hospital in hospitals
        if hospital.get("name")
        and isinstance(hospital.get("lat"), (int, float))
        and isinstance(hospital.get("lng"), (int, float))
        and hospital.get("availability_status", "unknown") != "unavailable"
    ]
    if not usable:
        raise RouteUnavailable("No hospital coordinates are available.")

    verified = [hospital for hospital in usable if hospital.get("verification_status") == "verified"]
    pool = verified or usable
    available = [hospital for hospital in pool if hospital.get("availability_status") == "available"]
    limited = [hospital for hospital in pool if hospital.get("availability_status") == "limited"]
    candidates = available or limited or pool
    base_url = os.environ.get("SOLVEX_ROUTING_BASE_URL", "https://router.project-osrm.org").rstrip("/")
    points = [(lng, lat), *((hospital["lng"], hospital["lat"]) for hospital in candidates)]
    coordinates = ";".join(f"{point_lng},{point_lat}" for point_lng, point_lat in points)
    table_path = f"{base_url}/table/v1/driving/{coordinates}"
    table_params = {
        "sources": "0",
        "destinations": ";".join(str(index) for index in range(1, len(points))),
        "annotations": "distance,duration",
    }

    async def request_route(http: httpx.AsyncClient) -> dict:
        table_response = await _get_with_retry(http, table_path, params=table_params)
        table = table_response.json()
        distances = table.get("distances")
        if table.get("code") != "Ok" or not distances or not distances[0]:
            raise RouteUnavailable("The routing provider returned no hospital distances.")

        reachable = [
            (float(distance), index)
            for index, distance in enumerate(distances[0])
            if distance is not None
        ]
        if not reachable:
            raise RouteUnavailable("No listed hospital is reachable by the road network.")
        _, target_index = min(reachable)
        hospital = candidates[target_index]
        route_path = f"{base_url}/route/v1/driving/{coordinates.split(';')[0]};{hospital['lng']},{hospital['lat']}"
        route_response = await _get_with_retry(
            http,
            route_path,
            params={"overview": "full", "geometries": "geojson", "steps": "true"},
        )
        result = route_response.json()
        routes = result.get("routes") or []
        if result.get("code") != "Ok" or not routes:
            raise RouteUnavailable("The routing provider returned no route geometry.")

        route = routes[0]
        geometry = route.get("geometry")
        if not geometry or geometry.get("type") != "LineString" or not geometry.get("coordinates"):
            raise RouteUnavailable("The routing provider returned invalid route geometry.")
        legs = route.get("legs") or []
        steps = [
            {
                "instruction": _instruction(step),
                "distance_m": round(float(step.get("distance") or 0)),
                "road": step.get("name") or step.get("ref") or "",
            }
            for leg in legs
            for step in leg.get("steps", [])
        ]
        return {
            "hospital": {
                "name": hospital["name"],
                "lat": hospital["lat"],
                "lng": hospital["lng"],
                "verification_status": hospital.get("verification_status", "unverified"),
                "availability_status": hospital.get("availability_status", "unknown"),
            },
            "distance_km": round(float(route["distance"]) / 1000, 1),
            "duration_min": round(float(route["duration"]) / 60),
            "geometry": geometry,
            "steps": steps,
        }

    try:
        if client is not None:
            return await request_route(client)
        async with httpx.AsyncClient(timeout=20) as http:
            return await request_route(http)
    except RouteUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        raise RouteUnavailable(f"The road-routing provider returned HTTP {exc.response.status_code}.") from exc
    except httpx.TimeoutException as exc:
        raise RouteUnavailable("The road-routing provider timed out.") from exc
    except httpx.HTTPError as exc:
        raise RouteUnavailable("Could not connect to the road-routing provider.") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise RouteUnavailable("The road-routing provider returned invalid route data.") from exc