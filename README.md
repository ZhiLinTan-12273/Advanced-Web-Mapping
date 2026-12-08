# Dublin Explorer

A location-based web app for exploring Dublin. It has a map, spatial search with PostGIS, a REST API, live weather, and a mobile app.

**Module:** CMPU4058 Assignment 2
**Student:** Zhi Lin Tan (D22127032)

**Live site (Azure, HTTPS):** https://dublin-explorer-d22127032.swedencentral.cloudapp.azure.com

- Admin page: `/admin/`
- Health check: `/health/ready/`

Screenshots of all main features are in [`screenshots`](docs(%20screenShort%20)/screenshots.docx)

---

## 1. What the app can do

**Map and search**
- Show Dublin districts and places on a Leaflet map (OpenStreetMap)
- Search by name, address, district, and category
- Search places near a point (radius search)
- Draw a polygon or a rectangle and find the places inside it
- Buffer search: make a shape bigger by some metres, then search again
- Find which districts a shape overlaps

**Users and data**
- Sign up and log in
- Editor role: add, edit, and delete places
- Add reviews with a rating (1 to 5)
- Export results to CSV
- Analytics page with search statistics

**Extra features**
- Live weather for each place (Xweather API, cached for 10 minutes)
- Mobile app (Cordova) that uses the same API
- Offline mode on mobile: it shows saved data and a yellow "Offline (Cached)" badge

---

## 2. How it works

One backend, two front ends. The web app and the mobile app both call the same `/api/` on the Django server.

```
Browser or phone
      |
    Caddy      (HTTPS certificate)
      |
    nginx      (static files, forwards /api/)
      |
    Django     (DRF + GeoDjango)
      |
    PostGIS    (spatial database)
```

| Part | Technology |
|---|---|
| Database | PostgreSQL + PostGIS (`kartoza/postgis:16-3.4`) |
| Backend | Django 5, GeoDjango, Django REST Framework, gunicorn |
| Web server | nginx |
| HTTPS | Caddy (free certificate from Let's Encrypt) |
| Web front end | Leaflet, JavaScript |
| Mobile front end | Cordova (browser preview) |
| Run everything | Docker Compose |

The database is on a private Docker network. It has no public port.

---

## 3. Spatial queries (PostGIS)

All spatial work is done in the database, not in Python.

| Feature | GeoDjango / PostGIS | Function in `places/views.py` |
|---|---|---|
| Places near a point | `distance_lte` (ST_DWithin) | `places_within_radius` |
| Places in a drawn shape | `location__within` | `polygon_search` |
| Places on the screen | `location__within` with a rectangle | `places_in_bbox` |
| Buffer search | buffer in metres (EPSG:2157), then `within` | `buffer_search` |
| Overlapping districts | `geometry__intersects` | `intersecting_districts` |

There are GiST spatial indexes on `Place.location` and `District.geometry`.

---

## 4. Login and permissions

- **Web:** session cookie and CSRF token.
- **Mobile:** API token, sent in the request header.
- New users can look at the data, but they cannot edit it.
- Users in the **Editor** group can add, edit, and delete places.
- The server checks the permission every time. Hiding a button in the browser is not security.
- `PlaceWriteSerializer` checks all input and rejects unknown fields.

---

## 5. Run on your computer

You need Docker Desktop.

**Step 1.** Make the settings file.

```bash
cp .env.example .env
```

Open `.env` and set the database password, `SECRET_KEY`, and your Xweather keys (`XWEATHER_CLIENT_ID`, `XWEATHER_CLIENT_SECRET`). Never commit `.env`.

**Step 2.** Start the containers.

```bash
docker compose -f compose.deploy.yaml up -d --build
```

**Step 3.** Set up the database.

```bash
docker compose -f compose.deploy.yaml exec web python manage.py migrate
docker compose -f compose.deploy.yaml exec web python manage.py load_dublin_data
docker compose -f compose.deploy.yaml exec web python manage.py collectstatic --noinput
docker compose -f compose.deploy.yaml restart nginx
docker compose -f compose.deploy.yaml exec web python manage.py createsuperuser
```

**Step 4.** Open http://localhost:8080

### Mobile app (browser preview)

```bash
docker compose -f compose.cordova.yaml run --rm cordova cordova prepare browser
docker compose -f compose.cordova.yaml up -d
```

Open http://localhost:8090

The mobile app is a client. It has no server of its own. It calls the same API as the web app.

---

## 6. Deployment on Azure

The app runs on an Azure Virtual Machine (Ubuntu 24.04, Docker, Docker Compose) in Sweden Central.

- Only ports 80 and 443 are open to the internet (and 22 for SSH).
- Caddy gets the HTTPS certificate from Let's Encrypt and renews it automatically.
- Settings for the cloud (`DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`) are in the `.env` file on the VM.

To update the app:

1. Copy the changed files to the VM.
2. Run this on the VM:

```bash
docker compose -f compose.deploy.yaml up -d --build web
```

To check that it works:

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://dublin-explorer-d22127032.swedencentral.cloudapp.azure.com/health/ready/
```

The answer should be `200`.

---

## 7. API (main endpoints)

The app has 20 API endpoints. All routes are in `places/urls.py`.

| Endpoint | What it does |
|---|---|
| `GET /api/places/geojson/` | All places as GeoJSON |
| `GET /api/places/search/` | Search by text |
| `POST /api/places/within-radius/` | Places inside a radius |
| `POST /api/places/polygon-search/` | Places inside a drawn polygon |
| `GET /api/places/<id>/weather/` | Live weather (cached 10 minutes) |
| `POST /api/places/<id>/reviews/` | Add a review |
| `POST /api/auth/login/` | Log in and get an API token |

---

## 8. Tests

There are 70 automated tests.

```bash
docker compose -f compose.deploy.yaml run --rm web python manage.py test places
```

---

## 9. Project folders

| Folder or file | What is inside |
|---|---|
| `dublin_explorer/` | Django settings, main URLs, WSGI |
| `places/` | Models, views, serializers, validators, tests, data loader |
| `static/`, `templates/` | Web front end (Leaflet, HTML) |
| `mobile/` | Cordova mobile app |
| `nginx/` | nginx settings |
| `compose.deploy.yaml`, `Dockerfile.deploy` | Docker setup for the full app |
| `docs/` | Screenshots |