"""Input validation helpers shared by the Place / District API views.

These functions are deliberately free of Django imports so they are easy to
unit-test and to reason about. Every function either returns clean data or an
error message; none of them raise on bad user input.
"""
import math
from numbers import Real

# Generous box around County Dublin (+ margin for Bray, Howth, Swords, Maynooth).
# New places outside it are rejected as probable typos, e.g. swapped lat/lng.
DUBLIN_BOUNDS = {"min_lat": 52.8, "max_lat": 53.9, "min_lng": -7.2, "max_lng": -5.7}

# Upper bound on polygon size, so one request cannot ask PostGIS for a huge ring.
MAX_POLYGON_VERTICES = 1000


def is_number(value):
    """True for a finite int/float. Rejects bool, str, None, NaN and +/-inf."""
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def in_world(lat, lng):
    """True when the pair is a valid WGS84 coordinate."""
    return -90 <= lat <= 90 and -180 <= lng <= 180


def in_dublin(lat, lng):
    """True when the point lies inside the Dublin region bounding box."""
    b = DUBLIN_BOUNDS
    return b["min_lat"] <= lat <= b["max_lat"] and b["min_lng"] <= lng <= b["max_lng"]


def parse_ring(coords, min_points=3, max_points=MAX_POLYGON_VERTICES):
    """Validate a GeoJSON-style list of [lng, lat] pairs and close the ring.

    Returns (ring, None) on success, where ring is a new list of [lng, lat]
    floats whose last point equals the first, or (None, message) on failure.
    The caller's list is never modified.
    """
    if not isinstance(coords, list):
        return None, "coordinates must be a list of [longitude, latitude] pairs."
    if len(coords) < min_points:
        return None, f"At least {min_points} [longitude, latitude] points are required."
    if len(coords) > max_points:
        return None, f"At most {max_points} points are allowed."

    ring = []
    for pair in coords:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(is_number(v) for v in pair):
            return None, "Each coordinate must be two numbers: [longitude, latitude]."
        lng, lat = float(pair[0]), float(pair[1])
        if not in_world(lat, lng):
            return None, "Coordinate out of bounds (latitude -90..90, longitude -180..180)."
        ring.append([lng, lat])

    if ring[0] != ring[-1]:
        ring.append(list(ring[0]))
    if len(ring) < 4:
        return None, "A polygon needs at least 3 distinct points."
    return ring, None