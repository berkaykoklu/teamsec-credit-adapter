from django.urls import include, path
from django.views.generic import TemplateView

urlpatterns = [
    path("api/", include("api.urls")),
    # The page has no data. The browser gets the data from the API with a token.
    path("", TemplateView.as_view(template_name="index.html")),
]
