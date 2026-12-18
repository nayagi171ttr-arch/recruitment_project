from django.urls import path
from . import views

app_name = "assessments"

urlpatterns = [
    path("assessments/", views.assessment_list, name="list"),
    path("assessments/drive/<int:drive_id>/", views.assessment_manage, name="manage"),
    path("assessments/<int:assessment_id>/verify/", views.assessment_verify, name="verify"),
    path("assessments/<int:assessment_id>/publish/", views.assessment_publish, name="publish"),
    path("assessments/<int:assessment_id>/start/", views.assessment_start, name="start"),
    path("assessments/<int:assessment_id>/close/", views.assessment_close, name="close"),
    path("assessments/<int:assessment_id>/results/", views.assessment_results, name="results"),
    path("assessments/<int:assessment_id>/questions/", views.student_assessment_questions, name="student_questions"),
    path("assessments/attempts/<int:attempt_id>/", views.attempt_detail, name="attempt_detail"),
    path("assessments/<int:assessment_id>/paper/", views.download_question_paper_admin, name="download_paper"),
    path("assessments/<int:assessment_id>/answer-key/", views.download_answer_key_admin, name="download_answer_key"),

    # Student JSON APIs (session + CSRF)
    path("api/assessments/available/", views.api_available_assessments, name="api_available"),
    path("api/assessments/<int:assessment_id>/questions/", views.api_assessment_questions, name="api_questions"),
    path("api/assessments/<int:assessment_id>/start/", views.api_start_assessment, name="api_start"),
    path("api/assessments/<int:assessment_id>/paper/", views.api_get_paper, name="api_paper"),
    path("api/assessments/<int:assessment_id>/answers/", views.api_save_answers, name="api_save_answers"),
    path("api/assessments/<int:assessment_id>/submit/", views.api_submit_assessment, name="api_submit"),
    path("api/assessments/<int:assessment_id>/attempt/", views.api_attempt_status, name="api_attempt_status"),

    # rupa code
    path(
        "api/assessments/<int:assessment_id>/tab-switch/",
        views.api_tab_switch_violation,
        name="api_tab_switch",
    ),
]
