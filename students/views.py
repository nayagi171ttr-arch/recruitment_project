
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.http import Http404
from assessments.models import Assessment
from .models import StudentProfile



@login_required
def dashboard(request):
    if request.user.role != "STUDENT":
        return redirect("recruitment:upload_students")

    # First-time students must change their temporary password.
    if request.user.must_change_password:
        return redirect("accounts:change_password")

    try:
        student = request.user.student_profile
    except StudentProfile.DoesNotExist:
        raise Http404("Student profile not found")

    assessments = Assessment.objects.filter(
        drive__drive_students__student=student,
        status="ACTIVE"
    ).select_related("drive")

    context = {
        "student": student,
        "assessments": assessments
    }

    return render(
        request,
        "students/dashboard.html",
        context
    )
