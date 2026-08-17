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

admin.site.register(
    [
        UserProfile,
        CurriculumFramework,
        KnowledgeComponent,
        KCMapping,
        KCRelation,
        Stimulus,
        Item,
        ItemRevision,
        ItemKCAlignment,
        RubricRevision,
        RubricCriterion,
        CriterionKCAlignment,
        ProblemSet,
        ProblemSetItem,
        Attempt,
        GradeRevision,
        CriterionGrade,
        EvidenceEvent,
        LearnerEvidenceSnapshot,
    ]
)
