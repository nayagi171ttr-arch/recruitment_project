
from django.contrib.auth import authenticate, login
from django.shortcuts import render, redirect

# rupa code
def student_login(request):

    if request.user.is_authenticated:
        if request.user.role == "STUDENT":
            return redirect("students:dashboard")

    error_message = None

    if request.method == "POST":

        username = request.POST.get("username")
        password = request.POST.get("password")

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is not None and user.role == "STUDENT":

            login(request, user)

            return redirect("students:dashboard")

        error_message = "Invalid student username or password."

    return render(
        request,
        "registration/student_login.html",
        {"error_message": error_message}
    )
