from django.urls import path

from .factory_views import dispatch

urlpatterns = [
    path('templates/', dispatch, {'view': 'templates'}),
    path('templates/<int:pk>/versions/', dispatch, {'view': 'versions'}),
    path('versions/<int:pk>/', dispatch, {'view': 'version'}),
    path('generate/', dispatch, {'view': 'generate'}),
    path('preview/', dispatch, {'view': 'preview'}),
    path('presets/', dispatch, {'view': 'presets'}),
    path('recipes/', dispatch, {'view': 'recipes'}),
    path('recipes/<int:pk>/', dispatch, {'view': 'recipe'}),
    path('runs/', dispatch, {'view': 'runs'}),
    path('runs/<int:pk>/', dispatch, {'view': 'run'}),
    path('runs/<int:pk>/resume/', dispatch, {'view': 'run-action', 'action': 'resume'}),
    path('runs/<int:pk>/hold/', dispatch, {'view': 'run-action', 'action': 'hold'}),
    path('runs/<int:pk>/cleanup/', dispatch, {'view': 'run-action', 'action': 'cleanup'}),
]
