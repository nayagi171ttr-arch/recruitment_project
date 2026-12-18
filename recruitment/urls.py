from django.urls import path

from . import views

app_name = "recruitment"

urlpatterns = [
    path("dashboard/", views.admin_dashboard, name="admin_dashboard"),
    path("imports/upload/", views.upload_students, name="upload_students"),
    path("imports/<int:batch_id>/preview/", views.preview_import, name="preview_import"),
    path("imports/<int:batch_id>/confirm/", views.confirm_import_view, name="confirm_import"),
    path("imports/<int:batch_id>/result/", views.import_result, name="import_result"),
    path("imports/<int:batch_id>/errors/", views.download_error_report, name="download_error_report"),
    path("imports/history/", views.import_history, name="import_history"),
    path("students/register/", views.register_student, name="register_student"),
    path("drives/create/", views.create_drive, name="create_drive"),
    path("drives/<int:drive_id>/students/", views.drive_students, name="drive_students"),
    path("drives/<int:drive_id>/status/", views.update_drive_status, name="update_drive_status"),
]
