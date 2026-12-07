"""Automated tests for the Dublin Explorer API (Lab 10: authorisation + validation).

Run inside the deployment container (needs PostGIS, so not on the bare host):

    docker compose -f compose.deploy.yaml run --rm web python manage.py test places

What is covered
  * Authorisation  - anonymous / viewer / editor / owner, per-permission checks,
                     the old X-Cordova-App header no longer works, CSRF is enforced
  * Token login    - the flow used by the Cordova app
  * Validation     - bad ratings, coordinates, categories, unknown fields, bad polygons
  * Spatial search - radius, nearest, polygon, area creation (PostGIS queries)
  * Analysis       - district intersection and buffer queries, area measured on the Irish grid
  * Reviews + weather proxy (external API mocked, results cached)
"""
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from .models import District, Place, PlaceReview, PolygonAnalysis
from .validators import parse_ring

User = get_user_model()

# A box around the centre of Dublin, used as the test district and search area.
BOX = [[-6.30, 53.33], [-6.20, 53.33], [-6.20, 53.37], [-6.30, 53.37]]
# A "bow-tie": its edges cross, so the polygon is invalid.
BOW_TIE = [[0, 0], [1, 1], [1, 0], [0, 1]]

VALID_PLACE = {
    "name": "New Cafe",
    "category": "restaurant",
    "address": "1 Test Street",
    "rating": 4.2,
    "latitude": 53.35,
    "longitude": -6.26,
}


def grant(user, *codenames):
    """Give a user specific places.* permissions (the way an admin would)."""
    user.user_permissions.add(
        *Permission.objects.filter(content_type__app_label="places", codename__in=codenames)
    )


class ApiTestCase(TestCase):
    """Shared fixtures: one district, two places, a viewer and an editor."""

    @classmethod
    def setUpTestData(cls):
        ring = BOX + [BOX[0]]
        cls.district = District.objects.create(
            name="Test Centre", code="TST01",
            geometry=MultiPolygon(Polygon(ring, srid=4326), srid=4326),
        )
        cls.near = Place.objects.create(
            name="Near Place", category="park", rating=4.0,
            location=Point(-6.26, 53.35, srid=4326), district=cls.district,
        )
        # About 28 km north-east of the centre: outside BOX, outside a 1 km radius.
        cls.far = Place.objects.create(
            name="Far Place", category="museum", rating=3.0,
            location=Point(-6.10, 53.60, srid=4326),
        )
        cls.viewer = User.objects.create_user("viewer", password="viewer-pass")
        cls.editor = User.objects.create_user("editor", password="editor-pass")
        grant(cls.editor, "add_place", "change_place", "delete_place", "add_district", "delete_district")

    def setUp(self):
        self.client = APIClient()
        cache.clear()  # LocMemCache is shared between tests

    def post(self, name, data, args=None, **extra):
        """POST JSON to a named route; `extra` is passed on as request headers."""
        return self.client.post(reverse(name, args=args), data, format="json", **extra)


# ---------------------------------------------------------------- authorisation
class AuthorisationTests(ApiTestCase):
    def test_anonymous_cannot_write(self):
        edit = reverse("places-edit", args=[self.near.id])
        self.assertEqual(self.post("places-create", VALID_PLACE).status_code, 403)
        self.assertEqual(self.client.put(edit, {"name": "x"}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(edit).status_code, 403)
        self.assertEqual(self.post("create_district", {"name": "A", "coordinates": BOX}).status_code, 403)
        self.assertEqual(self.client.delete(reverse("delete_district", args=["TST01"])).status_code, 403)
        self.assertTrue(Place.objects.filter(id=self.near.id).exists())

    def test_forged_cordova_header_no_longer_grants_access(self):
        """The old client-side 'secret' header must have no effect."""
        before = Place.objects.count()
        response = self.post("places-create", VALID_PLACE, HTTP_X_CORDOVA_APP="DublinExplorerCA2")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Place.objects.count(), before)

    def test_signed_in_user_without_permission_is_denied(self):
        self.client.force_authenticate(self.viewer)
        self.assertEqual(self.post("places-create", VALID_PLACE).status_code, 403)
        edit = reverse("places-edit", args=[self.near.id])
        self.assertEqual(self.client.patch(edit, {"rating": 1}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(edit).status_code, 403)

    def test_each_permission_is_checked_separately(self):
        adder = User.objects.create_user("adder", password="pw-adder-1")
        grant(adder, "add_place")
        self.client.force_authenticate(adder)
        self.assertEqual(self.post("places-create", VALID_PLACE).status_code, 201)
        edit = reverse("places-edit", args=[self.near.id])
        self.assertEqual(self.client.patch(edit, {"rating": 1}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(edit).status_code, 403)

    def test_editor_can_create_edit_and_delete(self):
        self.client.force_authenticate(self.editor)
        created = self.post("places-create", VALID_PLACE)
        self.assertEqual(created.status_code, 201)
        place = Place.objects.get(id=created.json()["id"])
        self.assertEqual(place.created_by, self.editor)
        self.assertEqual(place.district, self.district)  # found by PostGIS ST_Contains

        edit = reverse("places-edit", args=[place.id])
        updated = self.client.put(edit, {"name": "Renamed Cafe", "rating": 3.5}, format="json")
        self.assertEqual(updated.status_code, 200)
        place.refresh_from_db()
        self.assertEqual((place.name, place.rating), ("Renamed Cafe", 3.5))

        self.assertEqual(self.client.delete(edit).status_code, 204)
        self.assertFalse(Place.objects.filter(id=place.id).exists())

    def test_creator_can_edit_own_place_without_change_permission(self):
        mine = Place.objects.create(
            name="Mine", category="park", rating=2.0,
            location=Point(-6.25, 53.35, srid=4326), created_by=self.viewer,
        )
        self.client.force_authenticate(self.viewer)
        response = self.client.patch(reverse("places-edit", args=[mine.id]), {"rating": 4}, format="json")
        self.assertEqual(response.status_code, 200)
        # ...but not someone else's place
        other = reverse("places-edit", args=[self.near.id])
        self.assertEqual(self.client.patch(other, {"rating": 4}, format="json").status_code, 403)

    def test_session_login_still_requires_csrf_token(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertTrue(client.login(username="editor", password="editor-pass"))
        before = Place.objects.count()
        response = client.post(reverse("places-create"), VALID_PLACE, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Place.objects.count(), before)

    def test_editor_form_is_only_rendered_for_users_with_permission(self):
        marker = 'id="placeEditorForm"'
        self.assertNotContains(self.client.get("/"), marker)
        self.client.force_login(self.viewer)
        self.assertNotContains(self.client.get("/"), marker)
        self.client.force_login(self.editor)
        self.assertContains(self.client.get("/"), marker)


# ---------------------------------------------------------------- token login
class TokenAuthTests(ApiTestCase):
    def login(self, username, password):
        return self.post("api-login", {"username": username, "password": password})

    def test_login_returns_token_and_capabilities(self):
        editor = self.login("editor", "editor-pass")
        self.assertEqual(editor.status_code, 200)
        self.assertEqual(len(editor.json()["token"]), 40)
        self.assertTrue(editor.json()["can_edit"])
        self.assertFalse(self.login("viewer", "viewer-pass").json()["can_edit"])

    def test_bad_credentials_are_rejected(self):
        self.assertEqual(self.login("editor", "wrong").status_code, 401)
        self.assertEqual(self.login("nobody", "wrong").status_code, 401)
        self.assertEqual(self.post("api-login", {}).status_code, 401)
        self.assertEqual(self.post("api-login", ["editor"]).status_code, 400)

    def test_token_authorises_writes_like_a_session(self):
        key = self.login("editor", "editor-pass").json()["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {key}")
        self.assertEqual(self.post("places-create", VALID_PLACE).status_code, 201)

    def test_token_of_a_viewer_grants_nothing_extra(self):
        key = self.login("viewer", "viewer-pass").json()["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {key}")
        self.assertEqual(self.post("places-create", VALID_PLACE).status_code, 403)

    def test_invalid_token_is_rejected(self):
        self.client.credentials(HTTP_AUTHORIZATION="Token not-a-real-token")
        self.assertIn(self.post("places-create", VALID_PLACE).status_code, (401, 403))

    def test_me_endpoint_reports_identity(self):
        anonymous = self.client.get(reverse("api-me")).json()
        self.assertEqual((anonymous["authenticated"], anonymous["can_edit"]), (False, False))
        key = self.login("editor", "editor-pass").json()["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {key}")
        me = self.client.get(reverse("api-me")).json()
        self.assertEqual((me["username"], me["can_edit"]), ("editor", True))


# ---------------------------------------------------------------- validation
class PlaceValidationTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.editor)

    def assert_rejected(self, label, **changes):
        payload = {**VALID_PLACE, **changes}
        payload = {k: v for k, v in payload.items() if v is not ...}  # ... = drop the field
        before = Place.objects.count()
        response = self.post("places-create", payload)
        self.assertEqual(response.status_code, 400, f"{label}: {response.content[:200]}")
        self.assertEqual(Place.objects.count(), before, label)

    def test_create_rejects_bad_input_with_400(self):
        self.assert_rejected("rating above 5", rating=6)
        self.assert_rejected("negative rating", rating=-0.1)
        self.assert_rejected("rating is text", rating="abc")
        self.assert_rejected("blank name", name="   ")
        self.assert_rejected("missing name", name=...)
        self.assert_rejected("name too long", name="x" * 201)
        self.assert_rejected("unknown category", category="spaceship")
        self.assert_rejected("latitude above 90", latitude=91)
        self.assert_rejected("longitude above 180", longitude=181)
        self.assert_rejected("latitude is text", latitude="north")
        self.assert_rejected("missing longitude", longitude=...)
        self.assert_rejected("swapped lat/lng", latitude=-6.26, longitude=53.35)
        self.assert_rejected("New York", latitude=40.7, longitude=-74.0)
        self.assert_rejected("unknown field", created_by=self.viewer.id)

    def test_create_rejects_a_body_that_is_not_an_object(self):
        self.assertEqual(self.post("places-create", [1, 2, 3]).status_code, 400)
        self.assertEqual(self.post("places-create", "text").status_code, 400)

    def test_boundary_ratings_and_label_category_are_accepted(self):
        for rating in (0, 5):
            self.assertEqual(self.post("places-create", {**VALID_PLACE, "rating": rating}).status_code, 201)
        label = self.post("places-create", {**VALID_PLACE, "category": "Restaurant / Pub"})
        self.assertEqual(label.status_code, 201)
        self.assertEqual(Place.objects.get(id=label.json()["id"]).category, "restaurant")

    def test_defaults_are_applied_on_create(self):
        minimal = {"name": "Minimal", "latitude": 53.35, "longitude": -6.26}
        place = Place.objects.get(id=self.post("places-create", minimal).json()["id"])
        self.assertEqual((place.rating, place.address), (5.0, "Dublin, Ireland"))

    def test_edit_rejects_bad_input_and_leaves_the_place_unchanged(self):
        edit = reverse("places-edit", args=[self.near.id])
        for label, body in {
            "rating is text": {"rating": "abc"},
            "rating above 5": {"rating": 9},
            "blank name": {"name": " "},
            "latitude without longitude": {"latitude": 53.35},
            "outside Dublin": {"latitude": 40.7, "longitude": -74.0},
            "unknown field": {"is_superuser": True},
        }.items():
            response = self.client.put(edit, body, format="json")
            self.assertEqual(response.status_code, 400, label)
        self.near.refresh_from_db()
        self.assertEqual((self.near.name, self.near.rating), ("Near Place", 4.0))

    def test_partial_edit_changes_only_what_was_sent(self):
        edit = reverse("places-edit", args=[self.near.id])
        self.assertEqual(self.client.patch(edit, {"rating": 1.5}, format="json").status_code, 200)
        self.near.refresh_from_db()
        self.assertEqual((self.near.name, self.near.rating), ("Near Place", 1.5))

    def test_edit_moves_the_location(self):
        edit = reverse("places-edit", args=[self.near.id])
        response = self.client.put(edit, {"latitude": 53.36, "longitude": -6.22}, format="json")
        self.assertEqual(response.status_code, 200)
        self.near.refresh_from_db()
        self.assertAlmostEqual(self.near.location.y, 53.36)
        self.assertAlmostEqual(self.near.location.x, -6.22)

    def test_edit_of_unknown_place_is_404(self):
        self.assertEqual(self.client.put(reverse("places-edit", args=[999999]), {}, format="json").status_code, 404)

    def test_parse_ring_unit(self):
        ring, error = parse_ring(BOX)
        self.assertIsNone(error)
        self.assertEqual(ring[0], ring[-1])
        self.assertIsNotNone(parse_ring([["a", "b"], [1, 2], [3, 4]])[1])


# ---------------------------------------------------------------- spatial queries
class SpatialSearchTests(ApiTestCase):
    def test_radius_search_uses_distance_in_km(self):
        body = {"lat": 53.35, "lng": -6.26, "radius_km": 1}
        names = [p["name"] for p in self.post("places-within-radius", body).json()["places"]]
        self.assertEqual(names, ["Near Place"])
        wide = self.post("places-within-radius", {**body, "radius_km": 100}).json()
        self.assertEqual(wide["total_found"], 2)
        self.assertIn("distance_km", wide["places"][0])

    def test_radius_search_rejects_bad_parameters(self):
        base = {"lat": 53.35, "lng": -6.26, "radius_km": 1}
        for label, change in {
            "zero radius": {"radius_km": 0},
            "negative radius": {"radius_km": -5},
            "radius is text": {"radius_km": "abc"},
            "radius too big": {"radius_km": 20001},
            "latitude out of range": {"lat": 95},
            "latitude is text": {"lat": "x"},
            "missing longitude": {"lng": None},
        }.items():
            response = self.post("places-within-radius", {**base, **change})
            self.assertEqual(response.status_code, 400, label)

    def test_nearest_places_are_ordered_by_distance(self):
        result = self.post("places-nearest", {"lat": 53.35, "lng": -6.26}).json()
        self.assertEqual([p["name"] for p in result["nearest_places"]], ["Near Place", "Far Place"])
        self.assertEqual([p["rank"] for p in result["nearest_places"]], [1, 2])

    def test_polygon_search_finds_places_inside(self):
        result = self.post("places-polygon-search", {"coordinates": BOX})
        self.assertEqual(result.status_code, 200)
        data = result.json()
        self.assertEqual([p["name"] for p in data["places"]], ["Near Place"])
        self.assertGreater(data["polygon_area_km2"], 0)
        self.assertEqual(PolygonAnalysis.objects.count(), 1)

    def test_polygon_search_rejects_bad_geometry(self):
        for label, coords in {
            "text coordinates": [["a", "b"], [1, 2], [3, 4]],
            "numbers as text": [["-6.3", "53.3"], ["-6.2", "53.3"], ["-6.2", "53.4"]],
            "two points": [[-6.3, 53.3], [-6.2, 53.3]],
            "out of bounds": [[-6.3, 53.3], [-6.2, 95], [-6.2, 53.4]],
            "self-intersecting": BOW_TIE,
            "collinear": [[0, 0], [1, 1], [2, 2]],
            "not a list": "box",
        }.items():
            response = self.post("places-polygon-search", {"coordinates": coords})
            self.assertEqual(response.status_code, 400, label)
        self.assertEqual(self.post("places-polygon-search", [1, 2, 3]).status_code, 400)
        self.assertEqual(PolygonAnalysis.objects.count(), 0)  # failed searches are not recorded


class DistrictTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.editor)
        District.objects.all().delete()  # start without the shared fixture district

    def test_create_area_links_the_places_inside_it(self):
        response = self.post("create_district", {"name": "Test Area", "coordinates": BOX})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["linked_places"], 1)
        self.near.refresh_from_db()
        self.assertEqual(self.near.district.name, "Test Area")
        self.far.refresh_from_db()
        self.assertIsNone(self.far.district)

    def test_saving_the_same_name_replaces_the_area_instead_of_duplicating(self):
        self.post("create_district", {"name": "Test Area", "coordinates": BOX})
        again = self.post("create_district", {"name": "test area", "coordinates": BOX})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(District.objects.count(), 1)

    def test_codes_stay_unique_after_a_delete(self):
        # Same 3-letter prefix: a naive "count + 1" would reuse ALP02 here.
        first = self.post("create_district", {"name": "Alpha", "coordinates": BOX}).json()
        self.post("create_district", {"name": "Alpine", "coordinates": BOX})
        self.client.delete(reverse("delete_district", args=[first["code"]]))
        third = self.post("create_district", {"name": "Alpaca", "coordinates": BOX})
        self.assertEqual(third.status_code, 201)
        codes = list(District.objects.values_list("code", flat=True))
        self.assertEqual(len(codes), len(set(codes)))

    def test_create_area_rejects_bad_input(self):
        for label, body in {
            "missing name": {"coordinates": BOX},
            "blank name": {"name": "  ", "coordinates": BOX},
            "name is a number": {"name": 123, "coordinates": BOX},
            "name too long": {"name": "x" * 101, "coordinates": BOX},
            "bad coordinates": {"name": "A", "coordinates": [["a", "b"], [1, 2], [3, 4]]},
            "self-intersecting": {"name": "A", "coordinates": BOW_TIE},
        }.items():
            self.assertEqual(self.post("create_district", body).status_code, 400, label)
        self.assertEqual(self.post("create_district", ["A"]).status_code, 400)
        self.assertEqual(District.objects.count(), 0)

    def test_delete_area_unlinks_places_but_keeps_them(self):
        self.post("create_district", {"name": "Test Area", "coordinates": BOX})
        code = District.objects.get().code
        self.assertEqual(self.client.delete(reverse("delete_district", args=[code])).status_code, 200)
        self.near.refresh_from_db()
        self.assertIsNone(self.near.district)
        self.assertEqual(self.client.delete(reverse("delete_district", args=["NOPE99"])).status_code, 404)


# ---------------------------------------------------------------- reviews + weather
class ReviewTests(ApiTestCase):
    def test_review_requires_login(self):
        response = self.post("places-reviews", {"rating": 5}, args=[self.near.id])
        self.assertEqual(response.status_code, 401)

    def test_review_validation_and_average(self):
        self.client.force_authenticate(self.viewer)
        for bad in (0, 6, "x", None):
            response = self.post("places-reviews", {"rating": bad}, args=[self.near.id])
            self.assertEqual(response.status_code, 400, bad)
        self.assertEqual(self.post("places-reviews", ["x"], args=[self.near.id]).status_code, 400)

        ok = self.post("places-reviews", {"rating": 5, "comment": "Great"}, args=[self.near.id])
        self.assertEqual((ok.status_code, ok.json()["new_rating"]), (201, 5.0))
        self.assertEqual(PlaceReview.objects.filter(place=self.near).count(), 1)


@override_settings(XWEATHER_CLIENT_ID="id", XWEATHER_CLIENT_SECRET="top-secret")
class WeatherProxyTests(ApiTestCase):
    PAYLOAD = {"response": [{"periods": [{
        "tempC": 11, "feelslikeC": 9, "humidity": 80, "pressureMB": 1010,
        "windSpeedMPS": 3, "weather": "Cloudy", "icon": "cloudy.png",
    }]}]}

    def url(self):
        return reverse("places-weather", args=[self.near.id])

    def fake_response(self):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = self.PAYLOAD
        return response

    @override_settings(XWEATHER_CLIENT_ID=None, XWEATHER_CLIENT_SECRET=None)
    def test_missing_credentials_return_503(self):
        self.assertEqual(self.client.get(self.url()).status_code, 503)

    def test_success_is_cached_for_the_next_request(self):
        with patch("places.views.requests.get", return_value=self.fake_response()) as fake_get:
            first = self.client.get(self.url())
            second = self.client.get(self.url())
        self.assertEqual((first.status_code, first.json()["temperature"]), (200, 11))
        self.assertEqual(second.json(), first.json())
        self.assertEqual(fake_get.call_count, 1)  # second answer came from the cache

    def test_upstream_failure_returns_502_without_leaking_secrets(self):
        with patch("places.views.requests.get", side_effect=requests.exceptions.ConnectionError("boom")):
            response = self.client.get(self.url())
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("top-secret", response.content.decode())

    def test_unexpected_upstream_format_returns_502(self):
        broken = self.fake_response()
        broken.json.return_value = {"response": []}
        with patch("places.views.requests.get", return_value=broken):
            self.assertEqual(self.client.get(self.url()).status_code, 502)

    def test_unknown_place_is_404(self):
        self.assertEqual(self.client.get(reverse("places-weather", args=[999999])).status_code, 404)


# ---------------------------------------------------------------- intersection + buffer analysis
class AnalysisTests(ApiTestCase):
    HALF_BOX = [[-6.30, 53.33], [-6.25, 53.33], [-6.25, 53.37], [-6.30, 53.37]]
    ELSEWHERE = [[-6.00, 53.00], [-5.90, 53.00], [-5.90, 53.10], [-6.00, 53.10]]

    def test_polygon_area_is_measured_on_the_irish_grid(self):
        """BOX is about 6.64 km x 4.45 km. Web Mercator would report roughly 82 km2."""
        data = self.post("places-polygon-search", {"coordinates": BOX}).json()
        self.assertAlmostEqual(data["polygon_area_km2"], 29.5, delta=1.0)

    def test_intersecting_districts_reports_overlap(self):
        data = self.post("analysis-intersecting-districts", {"coordinates": BOX}).json()
        self.assertEqual(data["districts_found"], 1)
        district = data["districts"][0]
        self.assertEqual((district["code"], district["name"]), ("TST01", "Test Centre"))
        self.assertAlmostEqual(district["percent_of_district_covered"], 100.0, delta=0.5)
        self.assertAlmostEqual(district["overlap_km2"], 29.5, delta=1.0)

    def test_partial_overlap_is_a_fraction_of_the_district(self):
        data = self.post("analysis-intersecting-districts", {"coordinates": self.HALF_BOX}).json()
        self.assertAlmostEqual(data["districts"][0]["percent_of_district_covered"], 50.0, delta=1.5)

    def test_no_overlap_returns_an_empty_list(self):
        data = self.post("analysis-intersecting-districts", {"coordinates": self.ELSEWHERE}).json()
        self.assertEqual((data["districts_found"], data["districts"]), (0, []))

    def test_sliver_overlaps_are_ignored(self):
        """Shapes that share an edge but overlap by a few cm are not 'overlapping'."""
        sliver = [[-6.2000001, 53.33], [-6.15, 53.33], [-6.15, 53.37], [-6.2000001, 53.37]]
        data = self.post("analysis-intersecting-districts", {"coordinates": sliver}).json()
        self.assertEqual(data["districts_found"], 0)

    def test_districts_are_ordered_by_overlap(self):
        other = [[-6.22, 53.33], [-6.10, 53.33], [-6.10, 53.37], [-6.22, 53.37], [-6.22, 53.33]]
        District.objects.create(
            name="East Side", code="EST01", geometry=MultiPolygon(Polygon(other, srid=4326), srid=4326)
        )
        data = self.post("analysis-intersecting-districts", {"coordinates": BOX}).json()
        self.assertEqual([d["code"] for d in data["districts"]], ["TST01", "EST01"])

    def test_intersection_rejects_bad_geometry(self):
        for label, body in {
            "self-intersecting": {"coordinates": BOW_TIE},
            "text coordinates": {"coordinates": [["a", "b"], [1, 2], [3, 4]]},
            "missing coordinates": {},
        }.items():
            self.assertEqual(self.post("analysis-intersecting-districts", body).status_code, 400, label)
        self.assertEqual(self.post("analysis-intersecting-districts", [1]).status_code, 400)

    def test_buffer_around_a_place(self):
        small = self.post("analysis-buffer", {"place_id": self.near.id, "distance_m": 100}).json()
        self.assertEqual((small["total_found"], small["source"]["name"]), (0, "Near Place"))
        self.assertIn(small["buffer"]["type"], ("Polygon", "MultiPolygon"))
        # a 100 m circle has an area of about 0.031 km2
        self.assertAlmostEqual(small["buffer_area_km2"], 0.031, delta=0.005)

        wide = self.post("analysis-buffer", {"place_id": self.near.id, "distance_m": 40000}).json()
        self.assertEqual([p["name"] for p in wide["places"]], ["Far Place"])  # source place excluded
        self.assertIn("distance_km", wide["places"][0])

    def test_buffer_around_a_district_flags_inside_and_ring(self):
        Place.objects.create(  # about 220 m north of the district's top edge
            name="Edge Place", category="park", rating=3.0, location=Point(-6.25, 53.372, srid=4326)
        )
        ring = self.post("analysis-buffer", {"district_code": "TST01", "distance_m": 500}).json()
        flags = {p["name"]: p["inside_source"] for p in ring["places"]}
        self.assertEqual(flags, {"Edge Place": False, "Near Place": True})

        tight = self.post("analysis-buffer", {"district_code": "TST01", "distance_m": 100}).json()
        self.assertEqual([p["name"] for p in tight["places"]], ["Near Place"])

    def test_buffer_rejects_bad_input(self):
        near = self.near.id
        for label, body in {
            "no source": {"distance_m": 100},
            "two sources": {"place_id": near, "district_code": "TST01", "distance_m": 100},
            "no distance": {"place_id": near},
            "zero distance": {"place_id": near, "distance_m": 0},
            "negative distance": {"place_id": near, "distance_m": -5},
            "distance is text": {"place_id": near, "distance_m": "far"},
            "distance too big": {"place_id": near, "distance_m": 50001},
            "place_id is text": {"place_id": "3", "distance_m": 100},
            "place_id is a bool": {"place_id": True, "distance_m": 100},
            "district_code is a number": {"district_code": 5, "distance_m": 100},
        }.items():
            self.assertEqual(self.post("analysis-buffer", body).status_code, 400, label)
        self.assertEqual(self.post("analysis-buffer", [1]).status_code, 400)

    def test_buffer_unknown_sources_are_404(self):
        self.assertEqual(self.post("analysis-buffer", {"place_id": 999999, "distance_m": 100}).status_code, 404)
        self.assertEqual(self.post("analysis-buffer", {"district_code": "NOPE", "distance_m": 100}).status_code, 404)


# ---------------------------------------------------------------- analytics
class AnalyticsTests(ApiTestCase):
    def test_summary_is_public_and_counts_places(self):
        data = self.client.get(reverse("analytics-summary")).json()
        self.assertEqual(data["totals"]["places"], 2)
        self.assertEqual(data["totals"]["districts"], 1)
        self.assertEqual(data["totals"]["places_without_district"], 1)
        self.assertEqual({row["category"]: row["count"] for row in data["by_category"]}, {"park": 1, "museum": 1})

    def test_district_density_uses_metric_area(self):
        row = self.client.get(reverse("analytics-summary")).json()["by_district"][0]
        self.assertEqual((row["code"], row["places"]), ("TST01", 1))
        self.assertAlmostEqual(row["area_km2"], 29.5, delta=1.0)

    def test_search_history_is_summarised_without_user_details(self):
        self.post("places-polygon-search", {"coordinates": BOX})
        data = self.client.get(reverse("analytics-summary")).json()
        self.assertEqual(data["searches"]["total"], 1)
        self.assertEqual(set(data["searches"]["recent"][0]), {"time", "area_km2", "places_count", "duration_ms"})

    def test_analytics_page_renders(self):
        self.assertEqual(self.client.get(reverse("analytics")).status_code, 200)


# ---------------------------------------------------------------- bounding box
class BoundingBoxTests(ApiTestCase):
    NEAR_BOX = {"min_lng": -6.30, "min_lat": 53.33, "max_lng": -6.20, "max_lat": 53.37}

    def test_returns_only_places_inside_the_box(self):
        data = self.post("places-bbox", self.NEAR_BOX).json()
        self.assertEqual([p["name"] for p in data["places"]], ["Near Place"])
        self.assertEqual(data["total_found"], 1)
        self.assertGreater(data["bbox_area_km2"], 0)

    def test_box_that_covers_everything_returns_both(self):
        box = {"min_lng": -7.0, "min_lat": 53.0, "max_lng": -5.8, "max_lat": 53.8}
        self.assertEqual(self.post("places-bbox", box).json()["total_found"], 2)

    def test_category_filter(self):
        box = {"min_lng": -7.0, "min_lat": 53.0, "max_lng": -5.8, "max_lat": 53.8}
        data = self.post("places-bbox", {**box, "category": "museum"}).json()
        self.assertEqual([p["name"] for p in data["places"]], ["Far Place"])

    def test_bad_input_is_a_400_not_a_500(self):
        bad = [
            {},
            {**self.NEAR_BOX, "min_lng": "west"},
            {**self.NEAR_BOX, "max_lat": None},
            {**self.NEAR_BOX, "min_lat": 95},
            {**self.NEAR_BOX, "min_lng": -6.1, "max_lng": -6.3},
            {**self.NEAR_BOX, "category": "spaceport"},
        ]
        for body in bad:
            with self.subTest(body=body):
                self.assertEqual(self.post("places-bbox", body).status_code, 400)
        response = self.client.post(reverse("places-bbox"), [1, 2], format="json")
        self.assertEqual(response.status_code, 400)


# ---------------------------------------------------------------- text search
class TextSearchTests(ApiTestCase):
    def search(self, q):
        return self.client.get(reverse("places-search"), {"q": q})

    def test_matches_name_case_insensitively(self):
        data = self.search("near").json()
        self.assertEqual([p["name"] for p in data["places"]], ["Near Place"])

    def test_matches_district_name(self):
        data = self.search("test centre").json()
        self.assertEqual([p["name"] for p in data["places"]], ["Near Place"])

    def test_no_match_is_an_empty_list(self):
        response = self.search("zzz-nothing")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["places"], [])

    def test_missing_blank_or_oversized_term_is_a_400(self):
        self.assertEqual(self.client.get(reverse("places-search")).status_code, 400)
        self.assertEqual(self.search("   ").status_code, 400)
        self.assertEqual(self.search("x" * 101).status_code, 400)

    def test_wildcard_characters_are_plain_text(self):
        self.assertEqual(self.search("%").json()["places"], [])


# ---------------------------------------------------------------- mobile sign-up
class SignupApiTests(ApiTestCase):
    def signup(self, username="newuser", password="a-Good-pass-482", password2=None):
        return self.post("api-signup", {
            "username": username,
            "password": password,
            "password2": password if password2 is None else password2,
        })

    def test_signup_creates_a_viewer_and_returns_a_working_token(self):
        res = self.signup()
        self.assertEqual(res.status_code, 201)
        self.assertFalse(res.json()["can_edit"])
        self.assertTrue(User.objects.filter(username="newuser").exists())
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {res.json()['token']}")
        me = self.client.get(reverse("api-me")).json()
        self.assertEqual((me["authenticated"], me["username"], me["can_edit"]), (True, "newuser", False))

    def test_new_account_cannot_edit(self):
        key = self.signup().json()["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {key}")
        self.assertEqual(self.post("places-create", VALID_PLACE).status_code, 403)

    def test_new_account_can_log_in_afterwards(self):
        self.signup()
        self.assertEqual(self.post("api-login", {"username": "newuser", "password": "a-Good-pass-482"}).status_code, 200)

    def test_duplicate_username_is_rejected(self):
        res = self.signup(username="viewer")
        self.assertEqual(res.status_code, 400)
        self.assertIn("error", res.json())

    def test_bad_passwords_are_rejected(self):
        self.assertEqual(self.signup(password2="something-else-1").status_code, 400)
        self.assertEqual(self.signup(password="12345678").status_code, 400)
        self.assertEqual(self.signup(password="short1").status_code, 400)
        self.assertFalse(User.objects.filter(username="newuser").exists())

    def test_blank_and_malformed_bodies_are_rejected(self):
        self.assertEqual(self.post("api-signup", {}).status_code, 400)
        self.assertEqual(self.signup(username="   ").status_code, 400)
        self.assertEqual(self.post("api-signup", ["newuser"]).status_code, 400)
