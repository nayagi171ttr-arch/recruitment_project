from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.shortcuts import redirect
from django.urls import include, path


def home(request):
    user = request.user
    if user.is_authenticated:
        if getattr(user, "role", "") == "STUDENT":
            if getattr(user, "must_change_password", False):
                return redirect("accounts:change_password")
            return redirect("students:dashboard")
        return redirect("recruitment:admin_dashboard")
    return redirect("login")


urlpatterns = [
    path("admin/", admin.site.urls),
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(
            template_name="registration/login.html",
            redirect_authenticated_user=True,
        ),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("recruitment.urls")),
    path("", include("assessments.urls")),
    path("", home, name="home"),
    path("", include("accounts.urls")),
    path("student/", include("students.urls")),

]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)