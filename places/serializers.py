import math
from collections.abc import Mapping

from rest_framework import serializers
from rest_framework_gis.serializers import GeoFeatureModelSerializer
from django.contrib.gis.geos import Point
from .models import District, Place
from .validators import in_dublin


# 1. District Serializers (Polygons)
class DistrictListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for district lists"""
    places_count = serializers.IntegerField(source='places.count', read_only=True)

    class Meta:
        model = District
        fields = ['id', 'name', 'code', 'description', 'places_count']


class DistrictGeoJSONSerializer(GeoFeatureModelSerializer):
    """GeoJSON serializer for district polygons (Mapping)"""
    places_count = serializers.IntegerField(source='places.count', read_only=True)

    class Meta:
        model = District
        geo_field = 'geometry'
        fields = ['id', 'name', 'code', 'description', 'places_count']

class PlaceListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for place lists"""
    district_name = serializers.ReadOnlyField(source='district.name')
    latitude = serializers.SerializerMethodField()
    longitude = serializers.SerializerMethodField()

    class Meta:
        model = Place
        fields = [
            'id', 'name', 'category', 'address', 
            'rating', 'district_name', 'latitude', 'longitude'
        ]

    def get_latitude(self, obj):
        return obj.location.y if obj.location else None

    def get_longitude(self, obj):
        return obj.location.x if obj.location else None


class PlaceDetailSerializer(serializers.ModelSerializer):
    """Comprehensive serializer for place details"""
    district_name = serializers.ReadOnlyField(source='district.name')
    latitude = serializers.SerializerMethodField()
    longitude = serializers.SerializerMethodField()

    class Meta:
        model = Place
        fields = [
            'id', 'name', 'category', 'address', 'description',
            'rating', 'district', 'district_name',
            'latitude', 'longitude'
        ]

    def get_latitude(self, obj):
        return obj.location.y if obj.location else None

    def get_longitude(self, obj):
        return obj.location.x if obj.location else None


class PlaceGeoJSONSerializer(GeoFeatureModelSerializer):
    """GeoJSON serializer for mapping applications"""
    district_name = serializers.SerializerMethodField()

    class Meta:
        model = Place
        geo_field = 'location'
        fields = [
            'id', 'name', 'category', 'address', 
            'description', 'rating', 'district_name'
        ]

    def get_district_name(self, obj):
        if obj.district:
            return obj.district.name
        return "Dublin"


class PlaceWriteSerializer(serializers.ModelSerializer):
    """Validates and saves a Place for both creation (POST) and editing (PUT/PATCH).

    Input rules (anything else is rejected with HTTP 400, never a 500):
      * the body must be a JSON object containing only known fields
      * name: non-blank, at most 200 characters
      * category: one of Place.CATEGORY_CHOICES (key or label, any case)
      * rating: finite number from 0 to 5
      * latitude / longitude: finite, in range, inside the Dublin region, and
        always supplied together
    The place's district is detected with a PostGIS ST_Contains lookup unless
    the caller names one explicitly.
    """

    latitude = serializers.FloatField(write_only=True)
    longitude = serializers.FloatField(write_only=True)
    district_name = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Place
        fields = [
            'name', 'category', 'address', 'description',
            'rating', 'district', 'latitude', 'longitude', 'district_name',
        ]
        extra_kwargs = {
            'description': {'required': False, 'allow_blank': True, 'default': ''},
            'district': {'required': False, 'allow_null': True, 'default': None},
            'address': {'required': False, 'allow_blank': True, 'default': 'Dublin, Ireland'},
            'rating': {'required': False, 'default': 5.0},
        }

    def to_internal_value(self, data):
        if not isinstance(data, Mapping):
            raise serializers.ValidationError({'non_field_errors': ['Expected a JSON object.']})

        unknown = sorted(set(data) - set(self.fields))
        if unknown:
            # Reject instead of ignoring: stops mass-assignment such as created_by.
            raise serializers.ValidationError({key: ['Unknown field.'] for key in unknown})

        data = data.copy()
        category = str(data.get('category', '')).strip()
        if category:
            # Accept either the stored key ("park") or its label ("Park / Outdoors").
            for key, label in Place._meta.get_field('category').choices:
                if category.lower() in (str(key).lower(), str(label).lower()):
                    data['category'] = key
                    break
        return super().to_internal_value(data)

    #name cannot be blank, will respone 400 to explain instead of 500
    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Name cannot be blank.')
        return value

    # for rating every place between 0 - 5 only
    def validate_rating(self, value):
        if not math.isfinite(value) or not 0 <= value <= 5:
            raise serializers.ValidationError('Rating must be a number between 0 and 5.')
        return value

    # check the lng and lat
    def validate_latitude(self, value):
        if not math.isfinite(value) or not -90 <= value <= 90:
            raise serializers.ValidationError('Latitude must be between -90 and 90.')
        return value

    def validate_longitude(self, value):
        if not math.isfinite(value) or not -180 <= value <= 180:
            raise serializers.ValidationError('Longitude must be between -180 and 180.')
        return value

    # check is it lat and lng provide together and should be in Dublin
    def validate(self, attrs):
        has_lat, has_lng = 'latitude' in attrs, 'longitude' in attrs
        if has_lat != has_lng:
            raise serializers.ValidationError('Provide latitude and longitude together.')
        if has_lat and not in_dublin(attrs['latitude'], attrs['longitude']):
            raise serializers.ValidationError(
                'Location is outside the Dublin region. Check latitude/longitude are not swapped.'
            )
        return attrs

    @staticmethod
    def _find_district(point, district_name=''):
        """Resolve a District by explicit name/code, else by PostGIS containment."""
        if district_name:
            district = (
                District.objects.filter(name__iexact=district_name).first()
                or District.objects.filter(name__istartswith=district_name).first()
                or District.objects.filter(code__iexact=district_name).first()
            )
            if district:
                return district
        return District.objects.filter(geometry__contains=point).first()

    def create(self, validated_data):
        point = Point(validated_data.pop('longitude'), validated_data.pop('latitude'), srid=4326)
        district_name = validated_data.pop('district_name', '')
        validated_data['location'] = point
        if not validated_data.get('district'):
            validated_data['district'] = self._find_district(point, district_name)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        latitude = validated_data.pop('latitude', None)
        longitude = validated_data.pop('longitude', None)
        district_name = validated_data.pop('district_name', '')
        if latitude is not None and longitude is not None:
            instance.location = Point(longitude, latitude, srid=4326)
            detected = self._find_district(instance.location, district_name)
            if detected:
                validated_data['district'] = detected
        return super().update(instance, validated_data)


# 3. Spatial Query Utility Serializers 

class DistanceSerializer(serializers.Serializer):
    """Serializer for distance-based queries (e.g. nearby search)"""
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    radius_km = serializers.FloatField(min_value=0.1, max_value=100)

    def validate_latitude(self, value):
        if not -90 <= value <= 90:
            raise serializers.ValidationError("Latitude must be between -90 and 90")
        return value

    def validate_longitude(self, value):
        if not -180 <= value <= 180:
            raise serializers.ValidationError("Longitude must be between -180 and 180")
        return value


class BoundingBoxSerializer(serializers.Serializer):
    """Serializer for bounding box queries (Leaflet viewport filtering)"""
    min_longitude = serializers.FloatField()
    min_latitude = serializers.FloatField()
    max_longitude = serializers.FloatField()
    max_latitude = serializers.FloatField()

    def validate(self, data):
        if data['min_longitude'] >= data['max_longitude']:
            raise serializers.ValidationError("min_longitude must be less than max_longitude")

        if data['min_latitude'] >= data['max_latitude']:
            raise serializers.ValidationError("min_latitude must be less than max_latitude")

        for coord in ['min_longitude', 'max_longitude']:
            if not -180 <= data[coord] <= 180:
                raise serializers.ValidationError(f"{coord} must be between -180 and 180")

        for coord in ['min_latitude', 'max_latitude']:
            if not -90 <= data[coord] <= 90:
                raise serializers.ValidationError(f"{coord} must be between -90 and 90")

        return data