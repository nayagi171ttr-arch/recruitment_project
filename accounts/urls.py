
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

    path("student/change-password/", views.change_password, name="change_password"),
]
