import json
import time
from collections.abc import Mapping

import requests
from django.conf import settings
from django.contrib.auth import authenticate, login
from django.contrib.auth.forms import UserCreationForm
from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.contrib.gis.measure import D
from django.core.cache import cache
from django.db.models import Avg, Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .models import District, Place, PlaceReview, PolygonAnalysis
from .serializers import (
    DistrictGeoJSONSerializer,
    PlaceGeoJSONSerializer,
    PlaceWriteSerializer,
)
from .validators import in_world, is_number, parse_ring

XWEATHER_URL = "https://data.api.xweather.com/conditions/closest"


def user_has_perm(request, codename):
    """True only for a signed-in user (session or API token) who holds the
    given Django permission on the places app, e.g. "add_place".

    Authorisation is decided on the server from the user's real permissions.
    Nothing the client sends (headers, hidden buttons) can grant access.
    """
    user = request.user
    return bool(user and user.is_authenticated and user.has_perm(f"places.{codename}"))


def forbidden(message):
    return Response({"error": message}, status=status.HTTP_403_FORBIDDEN)


def bad_request(message):
    return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)


def json_object(request):
    """The parsed JSON body if it is an object, else None (e.g. a bare list)."""
    return request.data if isinstance(request.data, Mapping) else None


def parse_search_parameters(data, include_radius=False):
    try:
        lat = float(data["lat"])
        lng = float(data["lng"])
    except (KeyError, TypeError, ValueError):
        return None, Response(
            {"error": "Provide numeric lat and lng values."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    radius_km = None
    if include_radius:
        try:
            radius_km = float(data.get("radius_km", 5))
        except (TypeError, ValueError):
            return None, Response(
                {"error": "radius_km must be a number."},
                status=status.HTTP_400_BAD_REQUEST,
            )

    if not -90 <= lat <= 90 or not -180 <= lng <= 180:
        return None, Response(
            {"error": "Latitude must be between -90 and 90 and longitude between -180 and 180."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if include_radius and not 0 < radius_km <= 20000:
        return None, Response(
            {"error": "radius_km must be greater than 0 and no more than 20000."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    return (lat, lng, radius_km), None


def serialize_place(place, rank=None):
    result = {
        "id": place.id,
        "name": place.name,
        "category": place.category,
        "address": place.address,
        "rating": round(place.rating, 1),
        "district": place.district.name if place.district else None,
        "coordinates": {
            "lat": place.location.y,
            "lng": place.location.x,
        },
    }
    if hasattr(place, "distance") and place.distance is not None:
        result["distance_km"] = round(place.distance.km, 2)
    if rank is not None:
        result["rank"] = rank
    return result


@api_view(["GET"])
@permission_classes([AllowAny])
def places_text_search(request):
    """Search places by name, address or district name: GET /api/places/search/?q=temple"""
    query = request.query_params.get("q", "").strip()
    if not query:
        return bad_request("Provide a search term in q.")
    if len(query) > 100:
        return bad_request("The search term is too long (100 characters at most).")

    started = time.time()
    places = (
        Place.objects.filter(
            Q(name__icontains=query) | Q(address__icontains=query) | Q(district__name__icontains=query)
        )
        .select_related("district")
        .order_by("name")[:50]
    )
    results = [serialize_place(place) for place in places]
    return Response({
        "status": "success",
        "query": query,
        "total_found": len(results),
        "query_time_ms": round((time.time() - started) * 1000, 2),
        "places": results,
    })


@api_view(["POST"])
@permission_classes([AllowAny])
def places_in_bbox(request):
    """Bounding-box search: places whose point lies inside a rectangle (PostGIS ST_Within).

    Body: {"min_lng": .., "min_lat": .., "max_lng": .., "max_lat": .., "category": optional}
    """
    data = json_object(request)
    if data is None:
        return bad_request("Send a JSON object.")

    names = ("min_lng", "min_lat", "max_lng", "max_lat")
    values = [data.get(name) for name in names]
    if not all(is_number(v) for v in values):
        return bad_request("min_lng, min_lat, max_lng and max_lat must all be numbers.")
    min_lng, min_lat, max_lng, max_lat = (float(v) for v in values)

    if not (in_world(min_lat, min_lng) and in_world(max_lat, max_lng)):
        return bad_request("Latitude must be between -90 and 90 and longitude between -180 and 180.")
    if min_lng >= max_lng or min_lat >= max_lat:
        return bad_request("min_lng and min_lat must be smaller than max_lng and max_lat.")

    category = data.get("category")
    if category not in (None, "", "all") and category not in dict(Place.CATEGORY_CHOICES):
        return bad_request("Unknown category.")

    started = time.time()
    box = Polygon.from_bbox((min_lng, min_lat, max_lng, max_lat))
    box.srid = 4326
    places = Place.objects.filter(location__within=box).select_related("district")
    if category not in (None, "", "all"):
        places = places.filter(category=category)
    results = [serialize_place(place) for place in places.order_by("name")]

    return Response({
        "status": "success",
        "bbox": {"min_lng": min_lng, "min_lat": min_lat, "max_lng": max_lng, "max_lat": max_lat},
        "bbox_area_km2": round(area_km2(box), 3),
        "total_found": len(results),
        "query_time_ms": round((time.time() - started) * 1000, 2),
        "places": results,
    })


@api_view(["POST"])
@permission_classes([AllowAny])
def find_nearest_places(request):
    """PostGIS Distance annotation query for top 10 nearest places."""
    parameters, error = parse_search_parameters(request.data)
    if error:
        return error

    lat, lng, _ = parameters
    search_point = Point(lng, lat, srid=4326)

    places = (
        Place.objects.filter(location__isnull=False)
        .annotate(distance=Distance("location", search_point))
        .order_by("distance")[:10]
    )
    results = [serialize_place(place, rank) for rank, place in enumerate(places, 1)]
    return Response({
        "search_point": {"lat": lat, "lng": lng},
        "total_found": len(results),
        "nearest_places": results,
    })


# calling parse_search_parameters in view.py to analyse the lag ,lat n radius_km
# Point(lng, lat, srid=4326) = so (x[lng], y[lat])
@api_view(["POST"])
@permission_classes([AllowAny])
def places_within_radius(request):
    """PostGIS ST_DWithin / distance_lte buffer search around a clicked point."""
    parameters, error = parse_search_parameters(request.data, include_radius=True)
    if error:
        return error

    lat, lng, radius_km = parameters
    search_point = Point(lng, lat, srid=4326)

    places = (
        Place.objects.filter(
            location__isnull=False,
            location__distance_lte=(search_point, D(km=radius_km)),
        )
        .annotate(distance=Distance("location", search_point))
        .order_by("distance")
    )
    #using serialize_place to make place transfer to JSON
    results = [serialize_place(place) for place in places]
    # in the end respone search_point and show the detail
    return Response({
        "search_point": {"lat": lat, "lng": lng},
        "radius_km": radius_km,
        "total_found": len(results),
        "places": results,
    })


@api_view(["GET"])
@permission_classes([AllowAny])
def places_in_district(request, district_code):
    """PostGIS native ST_Within spatial containment query."""
    district = get_object_or_404(District, code=district_code)
    places = Place.objects.filter(location__within=district.geometry)
    serializer = PlaceGeoJSONSerializer(places, many=True)
    return Response(serializer.data)


# send to serializer transfer to GeoJSON, after map.js store it in All place and district
@api_view(["GET", "HEAD"])
@permission_classes([AllowAny])
def get_districts_geojson(request):
    districts = District.objects.all()
    serializer = DistrictGeoJSONSerializer(districts, many=True)
    return Response(serializer.data)

@api_view(["GET", "HEAD"])
@permission_classes([AllowAny])
def get_places_geojson(request):
    places = Place.objects.filter(location__isnull=False)
    serializer = PlaceGeoJSONSerializer(places, many=True)
    return Response(serializer.data)


# --- Lab 7: Real-Time Weather Proxy with Caching & Safe Error Handling ---
@api_view(["GET"])
@permission_classes([AllowAny])
def get_place_weather(request, place_id):
    """Fetch current weather for a place via XWeather API (credentials stay on server)."""
    place = get_object_or_404(Place, id=place_id)

    cache_key = f"place_weather_{place.id}"
    cached_data = cache.get(cache_key)
    if cached_data:
        return Response(cached_data)

    client_id = getattr(settings, "XWEATHER_CLIENT_ID", None)
    client_secret = getattr(settings, "XWEATHER_CLIENT_SECRET", None)

    if not client_id or not client_secret:
        return Response(
            {"error": "XWeather API credentials (XWEATHER_CLIENT_ID and XWEATHER_CLIENT_SECRET) are not configured"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    params = {
        "p": f"{place.location.y},{place.location.x}",
        "client_id": client_id,
        "client_secret": client_secret,
        "units": "metric",
    }

    try:
        response = requests.get(XWEATHER_URL, params=params, timeout=5)
        response.raise_for_status()
        weather_data = response.json()

        period = weather_data["response"][0]["periods"][0]
        result = {
            "place_id": place.id,
            "place_name": place.name,
            "temperature": period.get("tempC"),
            "feels_like": period.get("feelslikeC"),
            "humidity": period.get("humidity"),
            "pressure": period.get("pressureMB"),
            "wind_speed": period.get("windSpeedMPS"),
            "description": period.get("weather"),
            "icon": period.get("icon"),
        }
        cache.set(cache_key, result, 600)
        return Response(result)

    except requests.exceptions.HTTPError as e:
        code = e.response.status_code if e.response is not None else 502
        message = "XWeather rejected the API credentials" if code == 401 else f"XWeather returned HTTP {code}"
        return Response({"error": message}, status=status.HTTP_502_BAD_GATEWAY)
    except requests.exceptions.RequestException:
        return Response({"error": "Could not get a response from XWeather"}, status=status.HTTP_502_BAD_GATEWAY)
    except (KeyError, IndexError):
        return Response({"error": "Unexpected response format from XWeather"}, status=status.HTTP_502_BAD_GATEWAY)


def build_polygon(raw_coordinates):
    """Validate [lng, lat] pairs and build a valid WGS84 Polygon.

    Returns (ring, polygon, None) on success or (None, None, message).
    Rejects malformed numbers, out-of-range values, too few/many points and
    self-intersecting or zero-area shapes (PostGIS cannot reliably query those).
    """
    ring, error = parse_ring(raw_coordinates)
    if error:
        return None, None, error
    try:
        polygon = Polygon(ring, srid=4326)
    except Exception:
        return None, None, "Invalid polygon geometry."
    if not polygon.valid or polygon.area == 0:
        return None, None, "Polygon is invalid (self-intersecting or has no area)."
    return ring, polygon, None


# --- Lab 9: Leaflet.draw Polygon Spatial Search & Analytics ---
# 
@api_view(["POST"])
@permission_classes([AllowAny])
def polygon_search(request):
    """Find all Dublin places within a user-drawn polygon or rectangle using PostGIS ST_Within."""
    start_time = time.time()
    body = json_object(request)
    if body is None:
        return Response({"status": "error", "message": "Expected a JSON object."}, status=status.HTTP_400_BAD_REQUEST)

    coordinates, polygon, error = build_polygon(body.get("coordinates"))
    if error:
        return Response({"status": "error", "message": error}, status=status.HTTP_400_BAD_REQUEST)

    query_start = time.time()
    places_within = list(
        Place.objects.filter(location__isnull=False, location__within=polygon).order_by("-rating", "name")
    )
    query_duration_ms = round((time.time() - query_start) * 1000, 2)

    try:
        polygon_area_km2 = round(area_km2(polygon), 2)
    except Exception:
        polygon_area_km2 = None

    avg_rating = (
        round(sum(p.rating for p in places_within) / len(places_within), 2)
        if places_within
        else None
    )

    PolygonAnalysis.objects.create(
        user=request.user if request.user.is_authenticated else None,
        polygon_coordinates=coordinates,
        polygon_area_km2=polygon_area_km2,
        places_count=len(places_within),
        average_rating=avg_rating,
        query_duration_ms=int(query_duration_ms),
    )

    results = [serialize_place(p) for p in places_within]
    total_time_ms = round((time.time() - start_time) * 1000, 2)

    return Response({
        "status": "success",
        "places_found": len(results),
        "average_rating": avg_rating,
        "polygon_area_km2": polygon_area_km2,
        "query_time_ms": query_duration_ms,
        "total_time_ms": total_time_ms,
        "total_searches_recorded": PolygonAnalysis.objects.count(),
        "places": results,
    })


# EPSG:2157 (Irish Transverse Mercator) measures in metres and is accurate across
# Ireland. Web Mercator (EPSG:3857) inflates areas by about 2.8x at Dublin's latitude.
IRISH_GRID_SRID = 2157
MAX_BUFFER_M = 50_000


def area_km2(geometry):
    """Area of a WGS84 geometry in square kilometres, measured on the Irish grid."""
    return geometry.transform(IRISH_GRID_SRID, clone=True).area / 1_000_000


def buffer_geometry(geometry, distance_m):
    """Grow a WGS84 geometry outwards by distance_m metres (like PostGIS ST_Buffer).

    The buffer is built in a metre-based projection and converted back to WGS84.
    Buffering raw degrees would give an oval instead of a circle at 53 degrees north.
    """
    projected = geometry.transform(IRISH_GRID_SRID, clone=True)
    return projected.buffer(distance_m).transform(4326, clone=True)


def polygonal_part(geometry):
    """The Polygon/MultiPolygon content of a geometry, or None.

    An intersection can return a GeometryCollection that also holds lines or
    points where two shapes only touch. Those have no area and are dropped.
    """
    if geometry.empty:
        return None
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        return geometry
    polygons = [part for part in geometry if part.geom_type == "Polygon"]
    return MultiPolygon(*polygons, srid=4326) if polygons else None


# --- CA1 feedback: more complex PostGIS queries (intersection and buffering) ---
@api_view(["POST"])
@permission_classes([AllowAny])
def intersecting_districts(request):
    """Which districts does a drawn shape overlap, and by how much?

    PostGIS: ST_Intersects narrows the candidates using the GiST index, then
    ST_Intersection gives the shared shape. Areas are measured on the Irish grid.
    Body: {"coordinates": [[lng, lat], ...]}
    """
    body = json_object(request)
    if body is None:
        return bad_request("Expected a JSON object.")
    _, polygon, error = build_polygon(body.get("coordinates"))
    if error:
        return bad_request(error)

    started = time.time()
    districts = []
    for district in District.objects.filter(geometry__intersects=polygon):
        overlap = polygonal_part(district.geometry.intersection(polygon))
        overlap_km2 = area_km2(overlap) if overlap is not None else 0.0
        if round(overlap_km2, 3) == 0:
            continue  # outlines only touch, or overlap by a sliver under 500 m2
        district_km2 = area_km2(district.geometry)
        districts.append({
            "id": district.id,
            "code": district.code,
            "name": district.name,
            "overlap_km2": round(overlap_km2, 3),
            "district_km2": round(district_km2, 3),
            "percent_of_district_covered": round(100 * overlap_km2 / district_km2, 1),
        })
    districts.sort(key=lambda item: item["overlap_km2"], reverse=True)

    return Response({
        "status": "success",
        "districts_found": len(districts),
        "query_polygon_km2": round(area_km2(polygon), 3),
        "query_time_ms": round((time.time() - started) * 1000, 2),
        "districts": districts,
    })


@api_view(["POST"])
@permission_classes([AllowAny])
def buffer_search(request):
    """Find places within a distance of a place or of a whole district.

    Body: {"place_id": 3 | "district_code": "D01", "distance_m": 500}
    The source geometry is buffered by distance_m metres (ST_Buffer on the Irish
    grid), then ST_Within selects the places inside the buffer. The buffer shape
    is returned as GeoJSON so the map can draw it. For a district source, each
    place is flagged inside_source: true if it is in the district itself and
    false if it is only in the surrounding ring.
    """
    body = json_object(request)
    if body is None:
        return bad_request("Expected a JSON object.")

    distance_m = body.get("distance_m")
    if not is_number(distance_m) or not 1 <= distance_m <= MAX_BUFFER_M:
        return bad_request(f"distance_m must be a number between 1 and {MAX_BUFFER_M} metres.")

    place_id, district_code = body.get("place_id"), body.get("district_code")
    if (place_id is None) == (district_code is None):
        return bad_request("Provide exactly one of place_id or district_code.")

    place = district = None
    if place_id is not None:
        if not isinstance(place_id, int) or isinstance(place_id, bool):
            return bad_request("place_id must be an integer.")
        place = get_object_or_404(Place, id=place_id)
        source_geometry = place.location
        source = {"type": "place", "id": place.id, "name": place.name}
    else:
        if not isinstance(district_code, str):
            return bad_request("district_code must be a string.")
        district = get_object_or_404(District, code=district_code)
        source_geometry = district.geometry
        source = {"type": "district", "code": district.code, "name": district.name}

    started = time.time()
    buffered = buffer_geometry(source_geometry, distance_m)
    found = Place.objects.filter(location__within=buffered)

    if place is not None:
        found = (
            found.exclude(id=place.id)
            .annotate(distance=Distance("location", place.location))
            .order_by("distance")
        )
        inside_ids = None
    else:
        found = found.order_by("name")
        inside_ids = set(
            Place.objects.filter(location__within=district.geometry).values_list("id", flat=True)
        )

    places = []
    for item in found:
        data = serialize_place(item)
        if inside_ids is not None:
            data["inside_source"] = item.id in inside_ids
        places.append(data)

    return Response({
        "status": "success",
        "source": source,
        "distance_m": distance_m,
        "buffer_area_km2": round(area_km2(buffered), 3),
        "buffer": json.loads(buffered.geojson),
        "total_found": len(places),
        "query_time_ms": round((time.time() - started) * 1000, 2),
        "places": places,
    })


def unique_district_code(name):
    """Build a short unique code such as "BRA03" from an area name."""
    prefix = "".join(c for c in name if c.isalpha())[:3].upper() or "ARE"
    number = District.objects.count() + 1
    while District.objects.filter(code=f"{prefix}{number:02d}").exists():
        number += 1
    return f"{prefix}{number:02d}"


# --- Lab 10: Authenticated Map Editing (Create / Update / Delete Place & Custom Area) ---
@api_view(["POST"])
@permission_classes([AllowAny])
def create_district(request):
    """Save a user-drawn polygon/rectangle on the map as a new PostGIS District/Area.

    Saving an existing name replaces that area's geometry (HTTP 200); a new
    name creates the area (HTTP 201). Places inside it are linked to it.
    """
    if not user_has_perm(request, "add_district"):
        return forbidden("You do not have permission to create areas.")

    body = json_object(request)
    if body is None:
        return bad_request("Expected a JSON object.")

    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        return bad_request("Area name is required.")
    name = name.strip()
    if len(name) > District._meta.get_field("name").max_length:
        return bad_request("Area name is too long (100 characters maximum).")

    _, polygon, error = build_polygon(body.get("coordinates"))
    if error:
        return bad_request(error)

    geometry = MultiPolygon(polygon, srid=4326)
    district = District.objects.filter(name__iexact=name).first()
    created = district is None
    if created:
        district = District.objects.create(name=name, code=unique_district_code(name), geometry=geometry)
    else:
        district.geometry = geometry
        district.save(update_fields=["geometry"])

    linked_places = Place.objects.filter(location__within=district.geometry).update(district=district)
    return Response(
        {
            "status": "success",
            "id": district.id,
            "code": district.code,
            "name": district.name,
            "linked_places": linked_places,
        },
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )


@api_view(["DELETE"])
@permission_classes([AllowAny])
def delete_district(request, district_code):
    """Delete an existing District/Area (unlinks places safely without deleting places)."""
    if not user_has_perm(request, "delete_district"):
        return forbidden("You do not have permission to delete areas.")

    district = get_object_or_404(District, code=district_code)
    district_name = district.name
    Place.objects.filter(district=district).update(district=None)
    district.delete()
    return Response(
        {"status": "deleted", "code": district_code, "name": district_name},
        status=status.HTTP_200_OK,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def create_place(request):
    """Create a new Dublin place. Requires the places.add_place permission."""
    if not user_has_perm(request, "add_place"):
        return forbidden("You do not have permission to add places.")

    serializer = PlaceWriteSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    place = serializer.save(created_by=request.user)
    return Response(
        {
            "message": "Place created successfully",
            "id": place.id,
            "district": place.district.name if place.district else None,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["PUT", "PATCH", "DELETE"])
@permission_classes([AllowAny])
def edit_or_delete_place(request, place_id):
    """Update or delete a place.

    Allowed for holders of places.change_place / places.delete_place, and for
    the user who created the place. Updates are partial: send only the fields
    that change. Invalid input returns HTTP 400 with per-field messages.
    """
    place = get_object_or_404(Place, id=place_id)

    is_owner = request.user.is_authenticated and place.created_by_id == request.user.id
    needed = "delete_place" if request.method == "DELETE" else "change_place"
    if not (user_has_perm(request, needed) or is_owner):
        return forbidden("You do not have permission to modify this place.")

    if request.method == "DELETE":
        place.delete()
        return Response({"status": "deleted"}, status=status.HTTP_204_NO_CONTENT)

    serializer = PlaceWriteSerializer(place, data=request.data, partial=True)
    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    place = serializer.save()
    return Response(serialize_place(place), status=status.HTTP_200_OK)


@api_view(["GET", "POST"])
def place_reviews(request, place_id):
    """GET reviews for a place, or POST a new rating/check-in (authenticated users only)."""
    place = get_object_or_404(Place, id=place_id)

    if request.method == "GET":
        reviews = place.reviews.select_related("user")[:10]
        return Response({
            "place_id": place.id,
            "average_rating": round(place.rating, 1),
            "reviews": [
                {
                    "user": r.user.username,
                    "rating": r.rating,
                    "comment": r.comment,
                    "created_at": r.created_at.strftime("%Y-%m-%d %H:%M"),
                }
                for r in reviews
            ],
        })

    if not request.user.is_authenticated:
        return Response({"error": "Authentication required to post a review."}, status=status.HTTP_401_UNAUTHORIZED)

    body = json_object(request)
    if body is None:
        return bad_request("Expected a JSON object.")

    try:
        rating = int(body.get("rating", 0))
    except (TypeError, ValueError):
        rating = 0

    if not 1 <= rating <= 5:
        return Response({"error": "Rating must be between 1 and 5."}, status=status.HTTP_400_BAD_REQUEST)

    comment = str(body.get("comment", "")).strip()[:300]
    PlaceReview.objects.create(place=place, user=request.user, rating=rating, comment=comment)

    avg = place.reviews.aggregate(avg_rating=Avg("rating"))["avg_rating"] or 0.0
    place.rating = round(avg, 1)
    place.save(update_fields=["rating"])

    return Response({
        "message": "Review added",
        "new_rating": place.rating,
    }, status=status.HTTP_201_CREATED)


# --- Lab 10: token authentication for the Cordova (non-cookie) client ---
@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def api_login(request):
    """Exchange username/password for an API token (used by the mobile app).

    The browser keeps using Django sessions + CSRF. A Cordova app has no
    session cookie, so it sends "Authorization: Token <key>" instead.
    """
    body = json_object(request)
    if body is None:
        return bad_request("Expected a JSON object.")
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    user = authenticate(request, username=username, password=password)
    if user is None:
        return Response(
            {"error": "Invalid username or password."},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    token, _ = Token.objects.get_or_create(user=user)
    return Response({
        "token": token.key,
        "username": user.get_username(),
        "can_edit": user.has_perm("places.add_place"),
    })


@api_view(["GET"])
@permission_classes([AllowAny])
def api_me(request):
    """Tell the client who it is and what it may do (UI hints only; the
    server re-checks permissions on every write)."""
    user = request.user
    return Response({
        "authenticated": user.is_authenticated,
        "username": user.get_username() if user.is_authenticated else None,
        "can_edit": user_has_perm(request, "add_place"),
    })


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def api_signup(request):
    """Create an ordinary account from the mobile app and sign it in.

    Uses Django's UserCreationForm, so the username rules and the password
    validators in settings apply. New accounts get no permissions: only an
    admin can promote someone to Editor.
    """
    body = json_object(request)
    if body is None:
        return bad_request("Expected a JSON object.")
    form = UserCreationForm({
        "username": str(body.get("username", "")).strip(),
        "password1": str(body.get("password", "")),
        "password2": str(body.get("password2", "")),
    })
    if not form.is_valid():
        errors = {field: [str(e) for e in errs] for field, errs in form.errors.items()}
        first = next(iter(errors.values()))[0]
        return Response({"error": first, "errors": errors}, status=status.HTTP_400_BAD_REQUEST)
    user = form.save()
    token, _ = Token.objects.get_or_create(user=user)
    return Response({
        "token": token.key,
        "username": user.get_username(),
        "can_edit": False,
    }, status=status.HTTP_201_CREATED)


def signup_view(request):
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect("home")
    else:
        form = UserCreationForm()
    return render(request, "registration/signup.html", {"form": form})


@api_view(["GET"])
@permission_classes([AllowAny])
def analytics_summary(request):
    """Aggregate statistics for the analytics page. Anonymous: no usernames or coordinates."""
    labels = dict(Place.CATEGORY_CHOICES)
    categories = [
        {
            "category": row["category"],
            "label": labels.get(row["category"], row["category"]),
            "count": row["n"],
            "avg_rating": round(row["avg"] or 0, 2),
        }
        for row in Place.objects.values("category").annotate(n=Count("id"), avg=Avg("rating")).order_by("-n", "category")
    ]

    districts = []
    for district in District.objects.annotate(n=Count("places")):
        km2 = area_km2(district.geometry) if district.geometry else 0.0
        districts.append({
            "code": district.code,
            "name": district.name,
            "places": district.n,
            "area_km2": round(km2, 2),
            "places_per_km2": round(district.n / km2, 2) if km2 else 0,
        })
    districts.sort(key=lambda row: (-row["places"], row["name"]))

    totals = Place.objects.aggregate(places=Count("id"), avg_rating=Avg("rating"))
    searches = PolygonAnalysis.objects.aggregate(
        total=Count("id"), avg_ms=Avg("query_duration_ms"),
        avg_area=Avg("polygon_area_km2"), avg_places=Avg("places_count"),
    )
    recent = [
        {
            "time": row.analysis_timestamp.isoformat(),
            "area_km2": round(row.polygon_area_km2 or 0, 2),
            "places_count": row.places_count,
            "duration_ms": row.query_duration_ms,
        }
        for row in PolygonAnalysis.objects.order_by("-analysis_timestamp")[:10]
    ]
    top_rated = [
        {"name": p.name, "category": labels.get(p.category, p.category), "rating": p.rating}
        for p in Place.objects.order_by("-rating", "name")[:5]
    ]

    return Response({
        "totals": {
            "places": totals["places"],
            "districts": len(districts),
            "reviews": PlaceReview.objects.count(),
            "avg_rating": round(totals["avg_rating"] or 0, 2),
            "places_without_district": Place.objects.filter(district__isnull=True).count(),
        },
        "by_category": categories,
        "by_district": districts,
        "top_rated": top_rated,
        "searches": {
            "total": searches["total"],
            "avg_duration_ms": round(searches["avg_ms"] or 0, 1),
            "avg_area_km2": round(searches["avg_area"] or 0, 2),
            "avg_places_found": round(searches["avg_places"] or 0, 1),
            "recent": recent,
        },
    })


def analytics_view(request):
    return render(request, "analytics.html")


def map_view(request):
    can_edit_places = request.user.is_authenticated and request.user.has_perm("places.add_place")
    return render(request, "index.html", {"can_edit_places": can_edit_places})