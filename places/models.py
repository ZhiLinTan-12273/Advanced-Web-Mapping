from django.conf import settings
from django.contrib.gis.db import models
from django.contrib.postgres.indexes import GistIndex
from django.core.validators import MaxValueValidator, MinValueValidator
from django.contrib.auth.models import User


class District(models.Model):
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20, unique=True)
    description = models.TextField(blank=True)
    geometry = models.MultiPolygonField(srid=4326)

    class Meta:
        verbose_name = "District"
        verbose_name_plural = "Districts"
        ordering = ['code']
        indexes = [
            GistIndex(fields=['geometry'], name='district_geom_gist_idx'),
        ]

    def __str__(self):
        return f"{self.name} ({self.code})"


class Place(models.Model):
    CATEGORY_CHOICES = [
        ('restaurant', 'Restaurant / Pub'),
        ('shopping', 'Shopping / Market'),
        ('park', 'Park / Outdoors'),
        ('museum', 'Museum'),
        ('attraction', 'Attraction / Culture'),
        ('monument', 'Monument / Landmark'),
        ('transport', 'Transport'),
        ('education', 'Education / Campus'),
    ]

    name = models.CharField(max_length=200)
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES, default='attraction')
    address = models.CharField(max_length=255, blank=True)
    description = models.TextField(blank=True)
    rating = models.FloatField(default=0.0)
    district = models.ForeignKey(
        District,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='places'
    )
    location = models.PointField(srid=4326)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_places'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Place"
        verbose_name_plural = "Places"
        ordering = ['name']
        indexes = [
            GistIndex(fields=['location'], name='place_location_gist_idx'),
        ]

    def __str__(self):
        return self.name


class PlaceReview(models.Model):
    place = models.ForeignKey(Place, on_delete=models.CASCADE, related_name='reviews')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    rating = models.IntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.user.username} -> {self.place.name} ({self.rating}★)"

class PolygonAnalysis(models.Model):
    """Lab 9: Track user-drawn polygon spatial queries and PostGIS performance"""
    analysis_timestamp = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    polygon_coordinates = models.JSONField()
    polygon_area_km2 = models.FloatField(null=True, blank=True)
    places_count = models.IntegerField(default=0)
    average_rating = models.FloatField(null=True, blank=True)
    query_duration_ms = models.IntegerField(null=True, blank=True)

    class Meta:
        ordering = ['-analysis_timestamp']

    def __str__(self):
        return f"Polygon Search ({self.places_count} places, {self.query_duration_ms}ms)"