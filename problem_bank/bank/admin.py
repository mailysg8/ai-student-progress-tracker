from django.contrib import admin

from .models import (
    Attempt,
    CriterionGrade,
    CriterionKCAlignment,
    CurriculumFramework,
    EvidenceEvent,
    GradeRevision,
    Item,
    ItemKCAlignment,
    ItemRevision,
    KCMapping,
    KCRelation,
    KnowledgeComponent,
    LearnerEvidenceSnapshot,
    ProblemSet,
    ProblemSetItem,
    RubricCriterion,
    RubricRevision,
    Stimulus,
    UserProfile,
)


admin.site.site_header = "Stellar Education Labs administration"
admin.site.site_title = "Stellar Education Labs administration"
admin.site.index_title = "Problem bank administration"

class InstructionalRecordAdmin(admin.ModelAdmin):
    """Keep versioned content mutations inside the transactional authoring UI.

    Django's bulk admin actions can bypass model ``save``/``delete`` guards.
    These records remain inspectable here, but all writes go through the
    teacher workspace where lifecycle and history checks are enforced.
    """

    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


for instructional_model in (
    Stimulus,
    Item,
    ItemRevision,
    ItemKCAlignment,
    RubricRevision,
    RubricCriterion,
    CriterionKCAlignment,
):
    admin.site.register(instructional_model, InstructionalRecordAdmin)


admin.site.register(
    [
        UserProfile,
        CurriculumFramework,
        KnowledgeComponent,
        KCMapping,
        KCRelation,
        ProblemSet,
        ProblemSetItem,
        Attempt,
        GradeRevision,
        CriterionGrade,
        EvidenceEvent,
        LearnerEvidenceSnapshot,
    ]
)
