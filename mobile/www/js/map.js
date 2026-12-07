document.addEventListener("DOMContentLoaded", () => {

    // ---- Lab 10: token authentication (the Cordova app has no session cookie) ----
    const TOKEN_KEY = "dublin_explorer_token";

    function getToken() {
        try { return localStorage.getItem(TOKEN_KEY); } catch (e) { return null; }
    }

    // Spread into fetch() headers; sends nothing when signed out.
    function authHeaders() {
        const token = getToken();
        return token ? { Authorization: `Token ${token}` } : {};
    }
    const DUBLIN_CENTER = [53.3498, -6.2603];
    const INITIAL_ZOOM = 13;

    let currentUnit = "C"; // 'C' or 'F'
    let allPlaces = [];
    let basePlacesPool = [];
    let currentDisplayedPlaces = [];
    let weatherCache = {};
    let allDistricts = [];
    let districtLayerMap = {};
    let lastDrawnLayer = null;
    let isDrawing = false;

    // 1. Initialize Leaflet Map
    const map = L.map("map").setView(DUBLIN_CENTER, INITIAL_ZOOM);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: "&copy; OpenStreetMap contributors",
        maxZoom: 19,
    }).addTo(map);

    // 預設不把 districtsLayer 加到 map，等側邊欄選區或搜尋時才顯示，避免多邊形擋住地圖點擊
    const districtsLayer = L.layerGroup();
    const placesLayer = L.layerGroup().addTo(map);
    const searchOverlayLayer = L.layerGroup().addTo(map);
    const drawnItems = new L.FeatureGroup().addTo(map);

    // 2. Lab 9: Leaflet.draw Polygon & Rectangle Controls
    const drawControl = new L.Control.Draw({
        draw: {
            polygon: {
                allowIntersection: false,
                shapeOptions: { color: "#2563eb", fillOpacity: 0.2, weight: 3 },
            },
            rectangle: {
                shapeOptions: { color: "#059669", fillOpacity: 0.2, weight: 3 },
            },
            circle: false,
            marker: false,
            polyline: false,
            circlemarker: false,
        },
        edit: {
            featureGroup: drawnItems,
            remove: true,
        },
    });
    map.addControl(drawControl);

    map.on(L.Draw.Event.DRAWSTART, () => {
        isDrawing = true;
    });

    map.on(L.Draw.Event.DRAWSTOP, () => {
        setTimeout(() => {
            isDrawing = false;
        }, 120);
    });

    map.on(L.Draw.Event.CREATED, (e) => {
        drawnItems.clearLayers();
        drawnItems.addLayer(e.layer);
        lastDrawnLayer = e.layer;
        const saveBox = document.getElementById("saveAreaBox");
        if (saveBox) {
            saveBox.classList.remove("d-none");
            const input = document.getElementById("newAreaName");
            if (input) input.focus();
        }
        runPolygonSearch(e.layer);
    });

    map.on(L.Draw.Event.EDITED, (e) => {
        e.layers.eachLayer((layer) => {
            lastDrawnLayer = layer;
            runPolygonSearch(layer);
        });
    });

    map.on(L.Draw.Event.DELETED, () => {
        resetToAllPlaces();
    });

    // ---- Offline cache (Lab 11): keep the last good API responses in localStorage ----
    let usingCachedData = false;

    function setCachedBadge(savedAt) {
        const badge = document.getElementById("networkBadge");
        if (!badge) return;
        if (usingCachedData) {
            badge.className = "badge bg-warning text-dark";
            badge.textContent = savedAt ? `Offline data (saved ${new Date(savedAt).toLocaleString()})` : "Offline data";
        }
    }

    async function cachedJson(url, key) {
        try {
            const res = await fetch(url);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            try {
                localStorage.setItem(key, JSON.stringify({ savedAt: Date.now(), data }));
            } catch (e) { /* storage full or blocked: carry on without a cache */ }
            usingCachedData = false;
            return data;
        } catch (err) {
            let saved = null;
            try { saved = JSON.parse(localStorage.getItem(key)); } catch (e) { /* ignore */ }
            if (!saved) throw err;
            usingCachedData = true;
            setCachedBadge(saved.savedAt);
            return saved.data;
        }
    }

    function haversineKm(lat1, lng1, lat2, lng2) {
        const rad = Math.PI / 180;
        const dLat = (lat2 - lat1) * rad;
        const dLng = (lng2 - lng1) * rad;
        const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLng / 2) ** 2;
        return 12742 * Math.asin(Math.sqrt(a));
    }

    // 共用半徑搜尋函式：無論點在空白地圖或區域多邊形上都走同一條邏輯
    async function handleRadiusSearchAt(lat, lng) {
        if (isDrawing) return;

        // 清除之前的行政區鎖定與多邊形顯示，讓圓圈搜尋乾淨呈現
        const distSelect = document.getElementById("districtFilter");
        if (distSelect && distSelect.value !== "all") {
            distSelect.value = "all";
        }
        if (map.hasLayer(districtsLayer)) {
            map.removeLayer(districtsLayer);
        }

        const latInput = document.getElementById("placeLat");
        const lngInput = document.getElementById("placeLng");
        if (latInput && lngInput) {
            latInput.value = lat.toFixed(6);
            lngInput.value = lng.toFixed(6);
        }

        const radiusInput = document.getElementById("radiusInput");
        const radiusKm = radiusInput ? (parseFloat(radiusInput.value) || 1.5) : 1.5;

        searchOverlayLayer.clearLayers();
        L.circle([lat, lng], {
            radius: radiusKm * 1000,
            color: "#0ea5e9",
            fillColor: "#38bdf8",
            fillOpacity: 0.16,
            weight: 2,
        }).addTo(searchOverlayLayer);

        try {
            const t0 = performance.now();
            const res = await fetch("/api/places/within-radius/", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    ...authHeaders(),
                },
                body: JSON.stringify({ lat, lng, radius_km: radiusKm }),
            });
            const data = await res.json();
            const elapsed = Math.round(performance.now() - t0);
            document.getElementById("statArea").textContent = `${radiusKm} km`;
            document.getElementById("statTime").textContent = `${elapsed} ms`;
            basePlacesPool = data.places || [];
            renderPlaces(basePlacesPool, `Within ${radiusKm} km (${data.total_found || 0})`);
        } catch (err) {
            // Server unreachable: answer from the cached places instead.
            console.error("Radius search failed, using cached places:", err);
            basePlacesPool = allPlaces.filter(
                (p) => haversineKm(lat, lng, p.coordinates.lat, p.coordinates.lng) <= radiusKm
            );
            document.getElementById("statArea").textContent = `${radiusKm} km`;
            document.getElementById("statTime").textContent = "offline";
            renderPlaces(basePlacesPool, `Offline: within ${radiusKm} km (${basePlacesPool.length})`);
        }
    }

    // 3. Load Districts GeoJSON & Places GeoJSON
    async function loadInitialMapData() {
        try {
            const [distData, placeData] = await Promise.all([
                cachedJson("/api/districts/geojson/", "dx_cache_districts"),
                cachedJson("/api/places/geojson/", "dx_cache_places"),
            ]);

            const distGeoJson = distData.features ? distData : (distData.results || { type: "FeatureCollection", features: [] });
            const placeGeoJson = placeData.features ? placeData : (placeData.results || { type: "FeatureCollection", features: [] });

            districtsLayer.clearLayers();
            districtLayerMap = {};
            allDistricts = distGeoJson.features || [];

            const distSelect = document.getElementById("districtFilter");
            if (distSelect) {
                distSelect.innerHTML = `<option value="all">All Areas</option>`;
                const sorted = [...allDistricts].sort((a, b) =>
                    (a.properties.name || "").localeCompare(b.properties.name || "", undefined, { numeric: true })
                );
                sorted.forEach((f) => {
                    const name = f.properties.name;
                    if (name) {
                        const opt = document.createElement("option");
                        opt.value = name;
                        opt.textContent = name;
                        distSelect.appendChild(opt);
                    }
                });
            }

            L.geoJSON(distGeoJson, {
                style: {
                    color: "#2563eb",
                    weight: 2.5,
                    fillColor: "#3b82f6",
                    fillOpacity: 0.14,
                },
                onEachFeature: (feature, layer) => {
                    const p = feature.properties;
                    districtLayerMap[p.name] = layer;
                    layer.bindTooltip(`${p.code || ""}: ${p.name}`, { sticky: true });
                    layer.on("click", async (e) => {
                        if (isDrawing) return;
                        if (e && e.latlng) {
                            await handleRadiusSearchAt(e.latlng.lat, e.latlng.lng);
                        }
                    });
                },
            }).addTo(districtsLayer);

            allPlaces = (placeGeoJson.features || []).map((f) => ({
                id: f.id || f.properties.id,
                name: f.properties.name,
                category: f.properties.category,
                address: f.properties.address,
                rating: f.properties.rating,
                district: f.properties.district_name || f.properties.district || "Dublin",
                coordinates: {
                    lat: f.geometry.coordinates[1],
                    lng: f.geometry.coordinates[0],
                },
            }));

            basePlacesPool = [...allPlaces];
            renderPlaces(basePlacesPool, "All Dublin Places");
        } catch (err) {
            console.error("Failed to load GeoJSON data:", err);
        }
    }

    // 側邊欄選區時，才把該行政區多邊形顯示出來並縮放到邊界
    function filterByDistrict(districtName) {
        searchOverlayLayer.clearLayers();
        drawnItems.clearLayers();
        lastDrawnLayer = null;
        const saveBox = document.getElementById("saveAreaBox");
        if (saveBox) saveBox.classList.add("d-none");

        document.getElementById("statArea").textContent = "-";
        document.getElementById("statTime").textContent = "-";

        districtsLayer.eachLayer((lyr) => {
            districtsLayer.removeLayer(lyr);
        });

        if (!districtName || districtName === "all") {
            if (map.hasLayer(districtsLayer)) {
                map.removeLayer(districtsLayer);
            }
            map.setView(DUBLIN_CENTER, INITIAL_ZOOM);
            basePlacesPool = [...allPlaces];
            renderPlaces(basePlacesPool, "All Dublin Places");
            return;
        }

        const targetLayer = districtLayerMap[districtName];
        if (targetLayer) {
            targetLayer.setStyle({ color: "#2563eb", weight: 3, fillColor: "#3b82f6", fillOpacity: 0.16 });
            districtsLayer.addLayer(targetLayer);
            if (!map.hasLayer(districtsLayer)) {
                districtsLayer.addTo(map);
            }
            map.fitBounds(targetLayer.getBounds(), { padding: [30, 30] });
        }

        const matched = allPlaces.filter((p) => p.district === districtName);
        basePlacesPool = matched;
        renderPlaces(basePlacesPool, `${districtName}`);
    }

    // 4. Render Markers & Sidebar Cards
    function renderPlaces(places, labelText) {
        const category = document.getElementById("categoryFilter").value;
        const filtered = category === "all"
            ? places
            : places.filter((p) => p.category === category);

        currentDisplayedPlaces = filtered;
        placesLayer.clearLayers();

        const listEl = document.getElementById("placesResultsList");
        document.getElementById("resultsLabel").textContent = labelText;
        document.getElementById("statCount").textContent = filtered.length;

        if (filtered.length > 0) {
            const avg = filtered.reduce((acc, p) => acc + (parseFloat(p.rating) || 0), 0) / filtered.length;
            document.getElementById("statRating").textContent = avg.toFixed(1);
        } else {
            document.getElementById("statRating").textContent = "-";
        }

        if (filtered.length === 0) {
            listEl.innerHTML = `<div class="alert alert-light text-center text-muted small">No places match this filter/area.</div>`;
            return;
        }

        listEl.innerHTML = "";
        filtered.forEach((place) => {
            const marker = L.marker([place.coordinates.lat, place.coordinates.lng]).addTo(placesLayer);
            marker.bindPopup(() => buildPopupElement(place));
            marker.on("popupopen", () => fetchAndRenderWeather(place.id));

            const card = document.createElement("div");
            card.className = "card place-card border-0 shadow-sm mb-2";
            card.innerHTML = `
                <div class="card-body py-2 px-3">
                    <div class="d-flex justify-content-between align-items-start">
                        <div>
                            <h6 class="fw-bold mb-0 text-dark">${place.name}</h6>
                            <small class="text-muted">${place.district || "Dublin"} · <span class="text-capitalize">${place.category}</span></small>
                        </div>
                        <span class="badge bg-warning text-dark">★ ${place.rating}</span>
                    </div>
                    <div class="small text-secondary mt-1">${place.address || ""}</div>
                    ${place.distance_km !== undefined ? `<div class="badge bg-info text-dark mt-1">${place.distance_km} km away</div>` : ""}
                    ${window.APP_CONFIG.canEditPlaces ? `
                        <div class="mt-2 d-flex gap-1">
                            <button class="btn btn-outline-primary btn-xs py-0 px-2 small btn-edit-place" data-id="${place.id}">Edit</button>
                            <button class="btn btn-outline-danger btn-xs py-0 px-2 small btn-delete-place" data-id="${place.id}">Delete</button>
                        </div>
                    ` : ""}
                </div>
            `;

            card.addEventListener("click", (e) => {
                if (e.target.classList.contains("btn-edit-place")) {
                    e.stopPropagation();
                    populateEditorForm(place);
                    return;
                }
                if (e.target.classList.contains("btn-delete-place")) {
                    e.stopPropagation();
                    deletePlace(place.id, place.name);
                    return;
                }
                map.setView([place.coordinates.lat, place.coordinates.lng], 16);
                marker.openPopup();
            });

            listEl.appendChild(card);
        });
    }

    // 5. Lab 7: Live Weather Popup + °C/°F Toggle
    function formatTemp(tempC) {
        if (tempC === null || tempC === undefined) return "N/A";
        if (currentUnit === "F") {
            return `${((tempC * 9) / 5 + 32).toFixed(1)} °F`;
        }
        return `${Number(tempC).toFixed(1)} °C`;
    }

    function buildPopupElement(place) {
        const container = document.createElement("div");
        container.style.minWidth = "230px";
        container.innerHTML = `
            <h6 class="fw-bold mb-1">${place.name}</h6>
            <div class="small text-muted mb-1">${place.address || "Dublin"} · ★ ${place.rating}</div>
            <div id="weather-box-${place.id}" class="weather-box small">
                <span class="spinner-border spinner-border-sm text-primary me-1"></span>Loading live weather...
            </div>
            ${window.APP_CONFIG.isAuthenticated ? `
                <hr class="my-2">
                <form class="review-form" data-place-id="${place.id}">
                    <div class="input-group input-group-sm">
                        <select class="form-select review-rating" style="max-width: 70px;">
                            <option value="5">5 ★</option>
                            <option value="4">4 ★</option>
                            <option value="3">3 ★</option>
                            <option value="2">2 ★</option>
                            <option value="1">1 ★</option>
                        </select>
                        <input type="text" class="form-control review-comment" placeholder="Quick review...">
                        <button class="btn btn-primary" type="submit">Post</button>
                    </div>
                </form>
            ` : `<div class="small text-muted mt-2"><a href="/accounts/login/">Login</a> to rate or review.</div>`}
        `;

        // Buffer search around this place (distance comes from the Spatial Analysis card).
        const bufferBtn = document.createElement("button");
        bufferBtn.type = "button";
        bufferBtn.className = "btn btn-sm btn-outline-danger w-100 mt-2";
        bufferBtn.textContent = "Search within buffer distance";
        bufferBtn.addEventListener("click", () => runBuffer({ place_id: place.id }));
        container.appendChild(bufferBtn);

        const form = container.querySelector(".review-form");
        if (form) {
            form.addEventListener("submit", async (e) => {
                e.preventDefault();
                const rating = form.querySelector(".review-rating").value;
                const comment = form.querySelector(".review-comment").value;
                const res = await fetch(`/api/places/${place.id}/reviews/`, {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        ...authHeaders(),
                    },
                    body: JSON.stringify({ rating, comment }),
                });
                if (res.ok) {
                    const updated = await res.json();
                    place.rating = updated.new_rating;
                    alert("Review submitted! New rating: " + updated.new_rating);
                    loadInitialMapData();
                }
            });
        }
        return container;
    }

    async function fetchAndRenderWeather(placeId) {
        const box = document.getElementById(`weather-box-${placeId}`);
        if (!box) return;

        if (weatherCache[placeId]) {
            renderWeatherHtml(box, weatherCache[placeId]);
            return;
        }

        try {
            const res = await fetch(`/api/places/${placeId}/weather/`);
            const data = await res.json();
            if (!res.ok) {
                box.innerHTML = `<span class="text-danger">${data.error || "Weather unavailable"}</span>`;
                return;
            }
            weatherCache[placeId] = data;
            renderWeatherHtml(box, data);
        } catch {
            box.innerHTML = `<span class="text-muted">Offline: Weather cached data unavailable</span>`;
        }
    }

    function renderWeatherHtml(box, w) {
        box.innerHTML = `
            <div class="d-flex justify-content-between align-items-center">
                <strong>${formatTemp(w.temperature)}</strong>
                <span>${w.description || "Clear"}</span>
            </div>
            <div class="text-muted mt-1" style="font-size: 0.78rem;">
                Feels like ${formatTemp(w.feels_like)} · Humidity ${w.humidity}% · Wind ${w.wind_speed} m/s
            </div>
        `;
    }

    // 6. Lab 9: PostGIS Polygon Spatial Query
    async function runPolygonSearch(layer) {
        const coordinates = layer.toGeoJSON().geometry.coordinates[0];
        try {
            const res = await fetch("/api/places/polygon-search/", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    ...authHeaders(),
                },
                body: JSON.stringify({ coordinates }),
            });
            const data = await res.json();
            if (data.status === "success") {
                document.getElementById("statArea").textContent = data.polygon_area_km2 ? `${data.polygon_area_km2} km²` : "-";
                document.getElementById("statTime").textContent = `${data.query_time_ms} ms`;
                basePlacesPool = data.places || [];
                renderPlaces(basePlacesPool, `Polygon Search (${data.places_found})`);
            }
        } catch (err) {
            console.error("Polygon search failed:", err);
        }
    }

    // 7. Map Click: Radius Search
    map.on("click", async (e) => {
        if (isDrawing || !e || !e.latlng) return;
        await handleRadiusSearchAt(e.latlng.lat, e.latlng.lng);
    });

    // 8. Lab 10: Editor Create / Update / Delete Place
    const editorForm = document.getElementById("placeEditorForm");
    if (editorForm) {
        editorForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            const editId = document.getElementById("editPlaceId").value;
            const payload = {
                name: document.getElementById("placeName").value,
                category: document.getElementById("placeCategory").value,
                rating: (parseFloat(document.getElementById("placeRating").value) || 4.0),
                address: document.getElementById("placeAddress").value || "Dublin, Ireland",
                latitude: parseFloat(document.getElementById("placeLat").value),
                longitude: parseFloat(document.getElementById("placeLng").value),
            };

            const url = editId ? `/api/places/${editId}/edit/` : "/api/places/create/";
            const method = editId ? "PUT" : "POST";

            const res = await fetch(url, {
                method,
                headers: {
                    "Content-Type": "application/json",
                    ...authHeaders(),
                },
                body: JSON.stringify(payload),
            });

            if (res.ok) {
                resetEditorForm();
                await loadInitialMapData();
                alert(editId ? "Place updated!" : "New place added to PostGIS!");
            } else {
                const err = await res.json();
                alert("Error: " + JSON.stringify(err));
            }
        });

        document.getElementById("btnCancelEdit").addEventListener("click", resetEditorForm);
    }

    function populateEditorForm(place) {
        document.getElementById("editPlaceId").value = place.id;
        document.getElementById("placeName").value = place.name;
        document.getElementById("placeCategory").value = place.category;
        document.getElementById("placeRating").value = place.rating;
        document.getElementById("placeAddress").value = place.address || "";
        document.getElementById("placeLat").value = place.coordinates.lat;
        document.getElementById("placeLng").value = place.coordinates.lng;
        document.getElementById("btnSavePlace").innerHTML = `<i class="fas fa-check me-1"></i>Update Place`;
        document.getElementById("btnCancelEdit").classList.remove("d-none");
    }

    function resetEditorForm() {
        if (!editorForm) return;
        editorForm.reset();
        document.getElementById("editPlaceId").value = "";
        document.getElementById("btnSavePlace").innerHTML = `<i class="fas fa-save me-1"></i>Save Place`;
        document.getElementById("btnCancelEdit").classList.add("d-none");
    }

    async function deletePlace(placeId, placeName) {
        if (!confirm(`Delete "${placeName}" from Dublin Explorer?`)) return;
        const res = await fetch(`/api/places/${placeId}/edit/`, {
            method: "DELETE",
            headers: {
                ...authHeaders(),
            },
        });
        if (res.ok) {
            await loadInitialMapData();
        } else {
            alert("Failed to delete place.");
        }
    }

    // 9. Save Drawn Polygon / Rectangle as New Area (District)
    const btnSaveDrawnArea = document.getElementById("btnSaveDrawnArea");
    if (btnSaveDrawnArea) {
        btnSaveDrawnArea.addEventListener("click", async () => {
            if (!lastDrawnLayer) {
                alert("Please draw a polygon or rectangle on the map first.");
                return;
            }
            const nameInput = document.getElementById("newAreaName");
            const areaName = nameInput ? nameInput.value.trim() : "";
            if (!areaName) {
                alert("Please enter a name for the new area (e.g., Bray).");
                return;
            }

            const coordinates = lastDrawnLayer.toGeoJSON().geometry.coordinates[0];
            const res = await fetch("/api/districts/create/", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    ...authHeaders(),
                },
                body: JSON.stringify({ name: areaName, coordinates }),
            });

            if (res.ok) {
                const data = await res.json();
                if (nameInput) nameInput.value = "";
                drawnItems.clearLayers();
                lastDrawnLayer = null;
                const saveBox = document.getElementById("saveAreaBox");
                if (saveBox) saveBox.classList.add("d-none");

                await loadInitialMapData();
                const distSelect = document.getElementById("districtFilter");
                if (distSelect) distSelect.value = data.name;
                filterByDistrict(data.name);
                alert(`Area "${data.name}" saved to PostGIS!`);
            } else {
                const err = await res.json();
                alert("Failed to save area: " + (err.error || JSON.stringify(err)));
            }
        });
    }

    // 10. Lab 9: Export CSV & Reset Controls
    document.getElementById("btnExportCsv").addEventListener("click", () => {
        if (!currentDisplayedPlaces.length) {
            alert("No places to export.");
            return;
        }
        const headers = ["ID", "Name", "Category", "District", "Rating", "Address", "Latitude", "Longitude"];
        const rows = [headers.join(",")];
        currentDisplayedPlaces.forEach((p) => {
            rows.push([
                p.id,
                `"${(p.name || "").replace(/"/g, '""')}"`,
                p.category,
                `"${p.district || ""}"`,
                p.rating,
                `"${(p.address || "").replace(/"/g, '""')}"`,
                p.coordinates.lat,
                p.coordinates.lng,
            ].join(","));
        });
        const blob = new Blob([rows.join("\n")], { type: "text/csv;charset=utf-8;" });
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = `dublin_places_${new Date().toISOString().slice(0, 10)}.csv`;
        link.click();
    });

    function resetToAllPlaces() {
        drawnItems.clearLayers();
        searchOverlayLayer.clearLayers();
        lastDrawnLayer = null;
        const saveBox = document.getElementById("saveAreaBox");
        if (saveBox) saveBox.classList.add("d-none");

        document.getElementById("statArea").textContent = "-";
        document.getElementById("statTime").textContent = "-";
        document.getElementById("categoryFilter").value = "all";
        const distSelect = document.getElementById("districtFilter");
        if (distSelect) distSelect.value = "all";

        districtsLayer.eachLayer((lyr) => {
            districtsLayer.removeLayer(lyr);
        });
        if (map.hasLayer(districtsLayer)) {
            map.removeLayer(districtsLayer);
        }

        map.setView(DUBLIN_CENTER, INITIAL_ZOOM);
        basePlacesPool = [...allPlaces];
        renderPlaces(basePlacesPool, "All Dublin Places");
    }

    // ---- CA1 feedback: PostGIS buffer + intersection analysis ----
    // Mobile sends its API token; the web page sends the session's CSRF token.
    function analysisHeaders() {
        const headers = { "Content-Type": "application/json" };
        if (typeof authHeaders === "function") {
            Object.assign(headers, authHeaders());
        } else {
            headers["X-CSRFToken"] = window.APP_CONFIG.csrfToken;
        }
        return headers;
    }

    async function postAnalysis(path, payload) {
        const res = await fetch(path, {
            method: "POST",
            headers: analysisHeaders(),
            body: JSON.stringify(payload),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            throw new Error(data.error || data.message || `Request failed (HTTP ${res.status}).`);
        }
        return data;
    }

    function showAnalysisMessage(text, isError) {
        const box = document.getElementById("analysisResult");
        if (!box) return;
        const note = document.createElement("div");
        note.className = isError ? "small text-danger" : "small text-muted";
        note.textContent = text;
        box.replaceChildren(note);
    }

    // Buffer a place ({place_id}) or a district ({district_code}) and list what lies inside.
    async function runBuffer(source) {
        const distanceKm = parseFloat(document.getElementById("bufferDistance").value);
        if (!Number.isFinite(distanceKm) || distanceKm < 0.1 || distanceKm > 50) {
            showAnalysisMessage("Enter a buffer distance between 0.1 and 50 km.", true);
            return;
        }
        try {
            const data = await postAnalysis("/api/analysis/buffer/", { ...source, distance_m: Math.round(distanceKm * 1000) });
            searchOverlayLayer.clearLayers();
            const ring = L.geoJSON(data.buffer, {
                style: { color: "#dc2626", weight: 2, fillColor: "#f87171", fillOpacity: 0.15 },
            }).addTo(searchOverlayLayer);
            map.fitBounds(ring.getBounds(), { padding: [30, 30] });

            document.getElementById("statArea").textContent = `${data.buffer_area_km2} km²`;
            document.getElementById("statTime").textContent = `${data.query_time_ms} ms`;
            basePlacesPool = data.places;
            renderPlaces(basePlacesPool, `Within ${distanceKm} km of ${data.source.name} (${data.total_found})`);

            const outside = data.places.filter((p) => p.inside_source === false).length;
            showAnalysisMessage(
                data.source.type === "district"
                    ? `${data.total_found} places: ${data.total_found - outside} inside the district, ${outside} in the ${distanceKm} km ring around it.`
                    : `${data.total_found} places within ${distanceKm} km of ${data.source.name}.`,
                false
            );
        } catch (err) {
            showAnalysisMessage(err.message, true);
        }
    }

    document.getElementById("btnBufferDistrict").addEventListener("click", () => {
        const select = document.getElementById("districtFilter");
        const feature = allDistricts.find((f) => f.properties.name === select.value);
        if (!feature) {
            showAnalysisMessage("Pick a district in the filter above first.", true);
            return;
        }
        runBuffer({ district_code: feature.properties.code });
    });

    // Text search with suggestions: name, address or district.
    // Offline it filters the cached places instead of asking the server.
    const placeSearchInput = document.getElementById("placeSearch");
    const suggestionBox = document.getElementById("placeSuggestions");
    let placeSearchTimer = null;
    let suggestionItems = [];
    let activeSuggestion = -1;

    async function findPlaces(term) {
        try {
            const res = await fetch(`/api/places/search/?q=${encodeURIComponent(term)}`);
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
            return data.places;
        } catch (err) {
            const needle = term.toLowerCase();
            return allPlaces.filter((p) =>
                [p.name, p.address, p.district].some((v) => (v || "").toLowerCase().includes(needle))
            );
        }
    }

    function hideSuggestions() {
        suggestionBox.classList.add("d-none");
        suggestionBox.replaceChildren();
        placeSearchInput.setAttribute("aria-expanded", "false");
        suggestionItems = [];
        activeSuggestion = -1;
    }

    function highlightSuggestion(index) {
        suggestionItems.forEach((el, i) => el.classList.toggle("active", i === index));
        activeSuggestion = index;
    }

    function showSuggestions(places) {
        suggestionBox.replaceChildren();
        suggestionItems = [];
        activeSuggestion = -1;
        if (!places.length) {
            const none = document.createElement("div");
            none.className = "list-group-item small text-muted";
            none.textContent = "No matching places";
            suggestionBox.appendChild(none);
        }
        places.slice(0, 8).forEach((place) => {
            const item = document.createElement("button");
            item.type = "button";
            item.className = "list-group-item list-group-item-action py-1";
            item.setAttribute("role", "option");
            const name = document.createElement("div");
            name.className = "small fw-semibold";
            name.textContent = place.name;
            const detail = document.createElement("div");
            detail.className = "small text-muted";
            detail.textContent = [place.district, place.category].filter(Boolean).join(" · ");
            item.append(name, detail);
            // mousedown (not click) so it runs before the input loses focus
            item.addEventListener("mousedown", (e) => {
                e.preventDefault();
                chooseSuggestion(place);
            });
            suggestionBox.appendChild(item);
            suggestionItems.push(item);
            item.place = place;
        });
        suggestionBox.classList.remove("d-none");
        placeSearchInput.setAttribute("aria-expanded", "true");
    }

    function chooseSuggestion(place) {
        placeSearchInput.value = place.name;
        hideSuggestions();
        searchOverlayLayer.clearLayers();
        basePlacesPool = [place];
        renderPlaces(basePlacesPool, `Search "${place.name}" (1)`);
        map.setView([place.coordinates.lat, place.coordinates.lng], 16);
        placesLayer.eachLayer((marker) => marker.openPopup && marker.openPopup());
    }

    async function showAllMatches() {
        const term = placeSearchInput.value.trim();
        hideSuggestions();
        if (!term) {
            searchOverlayLayer.clearLayers();
            basePlacesPool = [...allPlaces];
            renderPlaces(basePlacesPool, "All Dublin Places");
            return;
        }
        const places = await findPlaces(term);
        searchOverlayLayer.clearLayers();
        basePlacesPool = places;
        renderPlaces(basePlacesPool, `Search "${term}" (${places.length})`);
        if (places.length) {
            map.fitBounds(L.latLngBounds(places.map((p) => [p.coordinates.lat, p.coordinates.lng])), { padding: [40, 40], maxZoom: 15 });
        }
    }

    placeSearchInput.addEventListener("input", () => {
        clearTimeout(placeSearchTimer);
        const term = placeSearchInput.value.trim();
        if (!term) {
            showAllMatches();
            return;
        }
        placeSearchTimer = setTimeout(async () => showSuggestions(await findPlaces(term)), 250);
    });

    placeSearchInput.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" && suggestionItems.length) {
            e.preventDefault();
            highlightSuggestion((activeSuggestion + 1) % suggestionItems.length);
        } else if (e.key === "ArrowUp" && suggestionItems.length) {
            e.preventDefault();
            highlightSuggestion((activeSuggestion - 1 + suggestionItems.length) % suggestionItems.length);
        } else if (e.key === "Enter") {
            e.preventDefault();
            if (activeSuggestion >= 0) chooseSuggestion(suggestionItems[activeSuggestion].place);
            else showAllMatches();
        } else if (e.key === "Escape") {
            hideSuggestions();
        }
    });

    placeSearchInput.addEventListener("blur", () => setTimeout(hideSuggestions, 150));

    document.getElementById("btnResetMap").addEventListener("click", () => {
        placeSearchInput.value = "";
        hideSuggestions();
    });

    // Bounding-box search: everything inside the rectangle the map is showing right now.
    document.getElementById("btnBboxView").addEventListener("click", async () => {
        const bounds = map.getBounds();
        const category = document.getElementById("categoryFilter").value;
        try {
            const data = await postAnalysis("/api/places/bbox/", {
                min_lng: bounds.getWest(),
                min_lat: bounds.getSouth(),
                max_lng: bounds.getEast(),
                max_lat: bounds.getNorth(),
                category,
            });
            searchOverlayLayer.clearLayers();
            L.rectangle(bounds, { color: "#6c757d", weight: 2, fillOpacity: 0.05 }).addTo(searchOverlayLayer);
            document.getElementById("statArea").textContent = `${data.bbox_area_km2} km²`;
            document.getElementById("statTime").textContent = `${data.query_time_ms} ms`;
            basePlacesPool = data.places;
            renderPlaces(basePlacesPool, `In map view (${data.total_found})`);
            showAnalysisMessage(`${data.total_found} places inside the visible area.`, false);
        } catch (err) {
            showAnalysisMessage(err.message, true);
        }
    });

    // Which districts does the drawn polygon/rectangle overlap, and how much of each?
    document.getElementById("btnIntersectDrawn").addEventListener("click", async () => {
        if (!lastDrawnLayer) {
            showAnalysisMessage("Draw an area on the map first.", true);
            return;
        }
        try {
            const coordinates = lastDrawnLayer.toGeoJSON().geometry.coordinates[0];
            const data = await postAnalysis("/api/analysis/intersecting-districts/", { coordinates });
            const box = document.getElementById("analysisResult");
            if (data.districts_found === 0) {
                showAnalysisMessage("The drawn area does not overlap any district.", false);
                return;
            }
            const list = document.createElement("ul");
            list.className = "list-group list-group-flush small";
            data.districts.forEach((d) => {
                const row = document.createElement("li");
                row.className = "list-group-item d-flex justify-content-between align-items-center px-0 py-1";
                const label = document.createElement("span");
                label.textContent = `${d.name} · ${d.overlap_km2} km²`;
                const badge = document.createElement("span");
                badge.className = "badge bg-primary";
                badge.textContent = `${d.percent_of_district_covered}%`;
                row.append(label, badge);
                list.appendChild(row);
            });
            const title = document.createElement("div");
            title.className = "small fw-semibold mb-1";
            title.textContent = `Drawn area (${data.query_polygon_km2} km²) overlaps:`;
            box.replaceChildren(title, list);
        } catch (err) {
            showAnalysisMessage(err.message, true);
        }
    });

    document.getElementById("btnResetMap").addEventListener("click", () => {
        const box = document.getElementById("analysisResult");
        if (box) box.replaceChildren();
    });

    // ---- Near me (Lab 11): device geolocation feeds the same radius search ----
    const myLocationLayer = L.layerGroup().addTo(map);

    function locationErrorText(err) {
        if (err.code === 1) return "Location permission was denied.";
        if (err.code === 2) return "Your position is unavailable right now.";
        if (err.code === 3) return "Finding your position timed out.";
        return "Could not get your position.";
    }

    function findMe() {
        const btn = document.getElementById("btnNearMe");
        if (!navigator.geolocation) {
            alert("This device does not support geolocation.");
            return;
        }
        if (!window.isSecureContext) {
            alert("Browsers only share location on HTTPS or localhost. Open the app through https:// or on localhost.");
            return;
        }
        btn.disabled = true;
        navigator.geolocation.getCurrentPosition(
            async (pos) => {
                btn.disabled = false;
                const { latitude, longitude, accuracy } = pos.coords;
                myLocationLayer.clearLayers();
                L.circleMarker([latitude, longitude], {
                    radius: 8, color: "#fff", weight: 2, fillColor: "#2563eb", fillOpacity: 1,
                }).bindTooltip(`You are here (±${Math.round(accuracy)} m)`).addTo(myLocationLayer);
                map.setView([latitude, longitude], 14);
                await handleRadiusSearchAt(latitude, longitude);
            },
            (err) => {
                btn.disabled = false;
                alert(locationErrorText(err));
            },
            { enableHighAccuracy: true, timeout: 10000, maximumAge: 30000 }
        );
    }

    document.getElementById("btnNearMe").addEventListener("click", findMe);

    document.getElementById("btnResetMap").addEventListener("click", resetToAllPlaces);

    const distFilterEl = document.getElementById("districtFilter");
    if (distFilterEl) {
        distFilterEl.addEventListener("change", (e) => {
            filterByDistrict(e.target.value);
        });
    }

    document.getElementById("categoryFilter").addEventListener("change", () => {
        renderPlaces(basePlacesPool, document.getElementById("resultsLabel").textContent);
    });

    // Temperature Unit Toggle Buttons
    document.getElementById("btnCelsius").addEventListener("click", () => {
        currentUnit = "C";
        document.getElementById("btnCelsius").className = "btn btn-info fw-bold";
        document.getElementById("btnFahrenheit").className = "btn btn-outline-light";
        map.closePopup();
    });

    document.getElementById("btnFahrenheit").addEventListener("click", () => {
        currentUnit = "F";
        document.getElementById("btnFahrenheit").className = "btn btn-info fw-bold";
        document.getElementById("btnCelsius").className = "btn btn-outline-light";
        map.closePopup();
    });

    // 11. Lab 12: PWA Service Worker & Online/Offline Indicator
    const netBadge = document.getElementById("networkBadge");
    function updateOnlineStatus() {
        if (navigator.onLine) {
            netBadge.className = "badge bg-success";
            netBadge.innerHTML = `<i class="fas fa-wifi me-1"></i>Online`;
        } else {
            netBadge.className = "badge bg-danger";
            netBadge.innerHTML = `<i class="fas fa-plane me-1"></i>Offline (Cached)`;
        }
    }
    window.addEventListener("online", updateOnlineStatus);
    window.addEventListener("offline", updateOnlineStatus);

    if ("serviceWorker" in navigator) {
        navigator.serviceWorker.register("sw.js").catch(() => {});
    }


    // ---- Lab 10: login / logout UI ----
    function renderAuthArea(me) {
        const area = document.getElementById("authArea");
        if (!area) return;
        area.replaceChildren();
        if (me.authenticated) {
            const label = document.createElement("span");
            label.className = "text-light small";
            label.textContent = me.username + " ";
            if (me.can_edit) {
                const badge = document.createElement("span");
                badge.className = "badge bg-warning text-dark ms-1";
                badge.textContent = "Editor";
                label.appendChild(badge);
            }
            const out = document.createElement("button");
            out.type = "button";
            out.className = "btn btn-sm btn-outline-light";
            out.textContent = "Logout";
            out.addEventListener("click", logout);
            area.append(label, out);
        } else {
            const inBtn = document.createElement("button");
            inBtn.type = "button";
            inBtn.className = "btn btn-sm btn-outline-info";
            inBtn.textContent = "Login";
            inBtn.setAttribute("data-bs-toggle", "modal");
            inBtn.setAttribute("data-bs-target", "#loginModal");
            area.appendChild(inBtn);
        }
    }

    // Ask the server who we are. The server decides can_edit; the UI only mirrors it.
    async function refreshAuthState() {
        const wasEditor = window.APP_CONFIG.canEditPlaces;
        let me = { authenticated: false, username: null, can_edit: false };
        if (getToken()) {
            try {
                const res = await fetch("/api/auth/me/", { headers: authHeaders() });
                if (res.ok) me = await res.json();
            } catch (err) {
                console.warn("Could not reach server to verify login:", err);
            }
            if (!me.authenticated) {
                try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* ignore */ }
            }
        }
        window.APP_CONFIG.isAuthenticated = me.authenticated;
        window.APP_CONFIG.canEditPlaces = me.can_edit;
        renderAuthArea(me);
        const editorCard = document.getElementById("editorCard");
        if (editorCard) editorCard.classList.toggle("d-none", !me.can_edit);
        // Edit/Delete buttons are drawn with the list, so redraw if rights changed.
        if (wasEditor !== me.can_edit) await loadInitialMapData();
    }

    async function login(username, password) {
        const res = await fetch("/api/auth/login/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username, password }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || "Login failed.");
        localStorage.setItem(TOKEN_KEY, data.token);
        await refreshAuthState();
        await loadInitialMapData();
    }

    async function logout() {
        try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* ignore */ }
        await refreshAuthState();
        await loadInitialMapData();
    }

    async function signup(username, password, password2) {
        const res = await fetch("/api/auth/signup/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username, password, password2 }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || "Sign up failed.");
        localStorage.setItem(TOKEN_KEY, data.token);
        await refreshAuthState();
        await loadInitialMapData();
    }

    // The same modal serves "Sign in" and "Create account".
    const loginForm = document.getElementById("loginForm");
    let signupMode = false;

    function setSignupMode(on) {
        signupMode = on;
        document.getElementById("loginTitle").textContent = on ? "Create account" : "Sign in";
        document.getElementById("loginSubmit").textContent = on ? "Sign up" : "Login";
        document.getElementById("loginModeToggle").textContent = on ? "Already have an account? Sign in" : "No account? Create one";
        const repeat = document.getElementById("loginPassword2");
        repeat.classList.toggle("d-none", !on);
        repeat.required = on;
        repeat.value = "";
        document.getElementById("loginPassword").autocomplete = on ? "new-password" : "current-password";
        document.getElementById("loginError").classList.add("d-none");
    }

    if (loginForm) {
        document.getElementById("loginModeToggle").addEventListener("click", () => setSignupMode(!signupMode));
        document.getElementById("loginModal").addEventListener("hidden.bs.modal", () => setSignupMode(false));

        loginForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            const errBox = document.getElementById("loginError");
            errBox.classList.add("d-none");
            const username = document.getElementById("loginUsername").value;
            const password = document.getElementById("loginPassword").value;
            try {
                if (signupMode) {
                    const repeat = document.getElementById("loginPassword2").value;
                    if (password !== repeat) throw new Error("The two passwords do not match.");
                    await signup(username, password, repeat);
                } else {
                    await login(username, password);
                }
                loginForm.reset();
                bootstrap.Modal.getOrCreateInstance(document.getElementById("loginModal")).hide();
            } catch (err) {
                errBox.textContent = err.message;
                errBox.classList.remove("d-none");
            }
        });
    }

    refreshAuthState();

    loadInitialMapData();
});