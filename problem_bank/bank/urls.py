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
    path("teach/question-bank/new/", views.question_create, name="question_create"),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/",
        views.question_detail,
        name="question_detail",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/edit/",
        views.question_edit,
        name="question_edit",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/tags/",
        views.question_tags,
        name="question_tags",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/rubric/new/",
        views.question_criterion_create,
        name="question_criterion_create",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/rubric/<int:criterion_id>/edit/",
        views.question_criterion_edit,
        name="question_criterion_edit",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/rubric/<int:criterion_id>/delete/",
        views.question_criterion_delete,
        name="question_criterion_delete",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/publish/",
        views.question_publish,
        name="question_publish",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/new-revision/",
        views.question_new_revision,
        name="question_new_revision",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/retire/",
        views.question_retire,
        name="question_retire",
    ),
    path(
        "teach/question-bank/<uuid:item_id>/revisions/<int:revision_id>/delete/",
        views.question_delete,
        name="question_delete",
    ),
    path("api/me/evidence/", views.evidence_api, name="evidence_api"),
]
