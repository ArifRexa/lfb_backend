from django.urls import re_path, include

urlpatterns = [
    re_path(r"^v1/user/", include("user.urls", namespace="v1:users")),
    re_path(r"^v1/library/", include("library.urls", namespace="v1:library")),
    re_path(r"^v1/learning/", include("learning.urls", namespace="v1:learning")),
]
