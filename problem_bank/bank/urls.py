from django.urls import path

from . import views

app_name = "bank"

urlpatterns = [
    path("", views.home, name="home"),
    path("learn/", views.student_home, name="student_home"),
    path("learn/sets/new/", views.create_set, name="create_set"),
    path("learn/sets/<int:set_id>/", views.set_overview, name="set_overview"),
    path(
        "learn/sets/<int:set_id>/questions/<int:position>/",
        views.question,
        name="question",
    ),
    path("learn/sets/<int:set_id>/complete/", views.set_complete, name="set_complete"),
    path("learn/progress/unit-1/", views.progress, name="progress"),
    path("teach/review/", views.teacher_queue, name="teacher_queue"),
    path("teach/review/<int:attempt_id>/", views.teacher_grade, name="teacher_grade"),
    path("teach/question-bank/", views.question_bank, name="question_bank"),
    path("api/me/evidence/", views.evidence_api, name="evidence_api"),
]
