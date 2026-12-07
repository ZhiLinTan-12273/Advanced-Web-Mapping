from django.urls import path
from . import views

urlpatterns = [
    path('auth/login/', views.api_login, name='api-login'),
    path('auth/me/', views.api_me, name='api-me'),
    path('auth/signup/', views.api_signup, name='api-signup'),
    path('analytics/summary/', views.analytics_summary, name='analytics-summary'),
    path('places/nearest/', views.find_nearest_places, name='places-nearest'),
    path('places/search/', views.places_text_search, name='places-search'),
    path('places/bbox/', views.places_in_bbox, name='places-bbox'),

    #goat: to show the circle after user click to map (the logic will into view.py[place_within_radius])
    path('places/within-radius/', views.places_within_radius, name='places-within-radius'),

    # using for draw the polygon 
    path('places/polygon-search/', views.polygon_search, name='places-polygon-search'),
    
    path('analysis/intersecting-districts/', views.intersecting_districts, name='analysis-intersecting-districts'),
    path('analysis/buffer/', views.buffer_search, name='analysis-buffer'),

    #map.js come here to get into view.py to open the web and mobile get district and place
    path('districts/<str:district_code>/places/', views.places_in_district, name='places-in-district'), 
    path('districts/geojson/', views.get_districts_geojson, name='districts-geojson'),

    path('districts/create/', views.create_district, name='create_district'),
    path('districts/<str:district_code>/delete/', views.delete_district, name='delete_district'),
    path('places/geojson/', views.get_places_geojson, name='places-geojson'),
    path('places/create/', views.create_place, name='places-create'),
    path('places/<int:place_id>/edit/', views.edit_or_delete_place, name='places-edit'),
    path('places/<int:place_id>/weather/', views.get_place_weather, name='places-weather'),
    path('places/<int:place_id>/reviews/', views.place_reviews, name='places-reviews'),
]