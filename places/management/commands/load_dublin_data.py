import json
from pathlib import Path
from django.core.management.base import BaseCommand
from django.contrib.gis.geos import GEOSGeometry, MultiPolygon, Polygon, Point
from places.models import District, Place


class Command(BaseCommand):
    help = "Clear old map data, load official Dublin GeoJSON districts and 22 landmarks"

    def handle(self, *args, **options):
        self.stdout.write("Clearing old places and districts...")
        Place.objects.all().delete()
        District.objects.all().delete()

        district_fields = {f.name for f in District._meta.get_fields()}
        place_fields = {f.name for f in Place._meta.get_fields()}

        cat_field = Place._meta.get_field("category")
        valid_choices = {k.lower(): k for k, _ in (cat_field.choices or [])}

        def resolve_cat(raw_cat):
            return valid_choices.get(raw_cat.lower(), raw_cat)

        geojson_path = Path("places/data/dublin_districts.geojson")
        with open(geojson_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        loaded_districts = 0

        for feature in data.get("features", []):
            props = feature.get("properties", {})
            geom_dict = feature.get("geometry")
            if not geom_dict:
                continue

            geom_type = geom_dict.get("type")
            name = props.get("name")
            if not name or geom_type not in ("Polygon", "MultiPolygon"):
                continue

            geom = GEOSGeometry(json.dumps(geom_dict), srid=4326)
            if isinstance(geom, Polygon):
                geom = MultiPolygon(geom, srid=4326)

            parts = name.split()
            code = f"D{int(parts[1]):02d}" if len(parts) == 2 and parts[1].isdigit() else name[:10]

            defaults = {"geometry": geom}
            if "code" in district_fields:
                defaults["code"] = code
            if "population" in district_fields:
                defaults["population"] = 45000
            if "area_km2" in district_fields:
                defaults["area_km2"] = round(geom.transform(3857, clone=True).area / 1_000_000, 2)

            District.objects.update_or_create(name=name, defaults=defaults)
            loaded_districts += 1

        # 分類完全對齊前端選單: historical, cultural, park, restaurant, shopping
        places_data = [
            # Historical
            ("General Post Office (GPO)", "monument", 4.6, -6.2611, 53.3494, "Historic headquarters of the 1916 Easter Rising on O'Connell Street."),
            ("Trinity College Dublin & Book of Kells", "monument", 4.8, -6.2546, 53.3438, "Ireland's oldest university founded in 1592 and the Long Room library."),
            ("Dublin Castle", "monument", 4.5, -6.2674, 53.3429, "Major Irish government complex and historic 13th-century fortress."),
            ("St Patrick's Cathedral", "monument", 4.7, -6.2715, 53.3395, "Founded in 1191, the largest cathedral in Ireland."),
            ("Kilmainham Gaol", "monument", 4.9, -6.3098, 53.3419, "Former prison pivotal to the history of Irish nationalism."),
            ("Ha'penny Bridge", "monument", 4.7, -6.2631, 53.3464, "Iconic 1816 cast-iron pedestrian bridge spanning the River Liffey."),
            # Cultural
            ("The Spire of Dublin", "attraction", 4.3, -6.2603, 53.3498, "120-metre stainless steel monument on O'Connell Street."),
            ("EPIC The Irish Emigration Museum", "attraction", 4.8, -6.2478, 53.3484, "Interactive museum in the CHQ Building at Custom House Quay."),
            ("National Museum of Ireland - Archaeology", "attraction", 4.7, -6.2550, 53.3402, "Home to prehistoric gold artefacts and bog bodies."),
            ("Bord Gáis Energy Theatre", "attraction", 4.7, -6.2392, 53.3442, "Modern performing arts theatre at Grand Canal Dock."),
            ("TU Dublin Grangegorman Campus", "attraction", 4.8, -6.2788, 53.3547, "Modern sustainable city campus of Technological University Dublin."),
            ("Croke Park Stadium", "attraction", 4.8, -6.2513, 53.3607, "Headquarters of the Gaelic Athletic Association (GAA)."),
            # Park & Nature
            ("St Stephen's Green", "park", 4.8, -6.2591, 53.3382, "Victorian public park in the heart of Dublin city centre."),
            ("Phoenix Park & Dublin Zoo", "park", 4.8, -6.3298, 53.3559, "One of the largest enclosed recreational spaces in any European capital."),
            ("National Botanic Gardens", "park", 4.8, -6.2718, 53.3725, "Historic Victorian glasshouses and plant collections in Glasnevin."),
            ("Herbert Park", "park", 4.7, -6.2345, 53.3268, "Leafy 32-acre public park in Ballsbridge with duck ponds."),
            # Restaurant & Pub
            ("The Temple Bar Pub", "restaurant", 4.4, -6.2643, 53.3455, "World-famous traditional Irish pub with live folk music."),
            ("Guinness Storehouse", "restaurant", 4.7, -6.2867, 53.3419, "Seven-storey visitor experience with the 360-degree Gravity Bar."),
            ("Jameson Distillery Bow St.", "restaurant", 4.8, -6.2773, 53.3484, "Historic whiskey distillery experience in Smithfield Square."),
            ("The Brazen Head", "restaurant", 4.6, -6.2763, 53.3449, "Established in 1198, officially Ireland's oldest pub."),
            # Shopping
            ("Grafton Street", "shopping", 4.6, -6.2602, 53.3418, "Premier pedestrian shopping street famous for street buskers."),
            ("Henry Street & Jervis Shopping Centre", "shopping", 4.5, -6.2655, 53.3489, "Major northside pedestrian retail hub in Dublin 1."),
        ]

        for name, raw_cat, rating, lng, lat, desc in places_data:
            pt = Point(lng, lat, srid=4326)
            matched_district = District.objects.filter(geometry__contains=pt).first()

            place_kwargs = {
                "name": name,
                "location": pt,
            }
            if "category" in place_fields:
                place_kwargs["category"] = resolve_cat(raw_cat)
            if "rating" in place_fields:
                place_kwargs["rating"] = rating
            if "description" in place_fields:
                place_kwargs["description"] = desc
            if "district" in place_fields:
                place_kwargs["district"] = matched_district

            Place.objects.create(**place_kwargs)

        self.stdout.write(
            self.style.SUCCESS(
                f"Done! Loaded {loaded_districts} official Dublin districts and {len(places_data)} places."
            )
        )