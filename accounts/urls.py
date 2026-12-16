
from django.urls import path
from . import views
# rupa code
app_name = "accounts"

urlpatterns = [
    path(
        "student/login/",
        views.student_login,
        name="student_login"
    ),
]
