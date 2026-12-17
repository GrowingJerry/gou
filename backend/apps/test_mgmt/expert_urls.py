from django.urls import path

from . import expert_views as views
from .expert_materials import materials


urlpatterns = [
    path('receipts/<uuid:key>/', views.expert_receipt),
    path('opinions/', views.opinions),
    path('review-eligibility/', views.review_eligibility),
    path('opinions/<int:pk>/', views.opinion_detail),
    path('opinions/<int:pk>/revisions/', views.revise),
    path('opinions/<int:pk>/reviews/', views.review),
    path('opinions/<int:pk>/links/', views.link),
    path('conflicts/', views.conflicts),
    path('sources/', views.sources),
    path('materials/', materials),
    path('targets/', views.targets),
    path('assets/', views.assets),
    path('assets/<int:pk>/', views.asset_detail),
    path('assets/<int:pk>/versions/', views.asset_revision),
    path('recommendations/', views.recommend),
    path('impacts/', views.impacts),
    path('impacts/<int:pk>/resolve/', views.resolve_impact),
]
