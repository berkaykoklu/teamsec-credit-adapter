from django.urls import path

from api import views

urlpatterns = [
    path("auth/token", views.TokenView.as_view()),
    path("upload", views.UploadView.as_view()),
    path("sync", views.SyncView.as_view()),
    path("sync/<uuid:run_id>", views.SyncDetailView.as_view()),
    path("data", views.DataView.as_view()),
    path("profiling", views.ProfilingView.as_view()),
    path("summary", views.SummaryView.as_view()),
    path("category-mappings", views.MappingView.as_view()),
    path("column-mappings", views.ColumnMappingView.as_view()),
    path("column-mappings/<int:mapping_id>", views.ColumnMappingView.as_view()),
]
