
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.http import Http404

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

    context = {
        "student": student
    }

    return render(
        request,
        "students/dashboard.html",
        context
    )
