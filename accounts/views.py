
from django.contrib.auth import authenticate, login
from django.shortcuts import render, redirect


from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

User = get_user_model()


# rupa code

def student_login(request):
    if request.user.is_authenticated:
        if request.user.role == "STUDENT":
            if request.user.must_change_password:
                return redirect("accounts:change_password")

            return redirect("students:dashboard")

    error_message = None

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is None:
            # Allow same-name students (different phone numbers) to log in using their name.
            candidates = User.objects.filter(
                role="STUDENT",
                student_profile__full_name__iexact=username,
            ).distinct()
            matched = None
            for candidate in candidates:
                if candidate.check_password(password) and candidate.role == "STUDENT":
                    if matched is not None:
                        matched = None
                        break
                    matched = candidate
            if matched is not None:
                user = matched

        if user is not None and user.role == "STUDENT":
            login(request, user)

            if user.must_change_password:
                return redirect("accounts:change_password")

            return redirect("students:dashboard")

        error_message = "Invalid student username or password."

    return render(
        request,
        "registration/student_login.html",
        {"error_message": error_message}
    )


def change_password(request):
    if not request.user.is_authenticated:
        return redirect("accounts:student_login")

    if request.user.role != "STUDENT":
        return redirect("recruitment:upload_students")

    if not request.user.must_change_password:
        return redirect("students:dashboard")

    error_message = None

    if request.method == "POST":
        new_password = request.POST.get("new_password", "")
        confirm_password = request.POST.get("confirm_password", "")

        if not new_password or not confirm_password:
            error_message = "Both password fields are required."

        elif new_password != confirm_password:
            error_message = "Passwords do not match."

        else:
            try:
                validate_password(new_password, user=request.user)

                request.user.set_password(new_password)
                request.user.must_change_password = False

                request.user.save(
                    update_fields=["password", "must_change_password"]
                )

                logout(request)
                messages.success(
                    request,
                    "Password changed successfully. Please login with your new password."
                )

                return redirect("accounts:student_login")

            except ValidationError as exc:
                error_message = " ".join(exc.messages)

    return render(
        request,
        "registration/change_password.html",
        {"error_message": error_message}
    )
