from django.contrib import admin

from .models import StudentProfile


@admin.register(StudentProfile)
class StudentProfileAdmin(admin.ModelAdmin):
    list_display = ("full_name", "user", "phone_number", "college_name", "department", "graduation_year")
    search_fields = ("full_name", "user__username", "user__email", "phone_number")
    list_filter = ("department", "graduation_year")
