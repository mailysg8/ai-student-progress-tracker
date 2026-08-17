"""Domain regression tests for the problem-bank vertical slice.

These tests deliberately exercise application services rather than the UI. The
important contract is that published content is versioned, official evidence is
replayable, and generated work never silently reuses an attempted item family.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    Attempt,
    CriterionKCAlignment,
    CurriculumFramework,
    EvidenceEvent,
    GradeRevision,
    Item,
    ItemKCAlignment,
    ItemRevision,
    KCMapping,
    KnowledgeComponent,
    LearnerEvidenceSnapshot,
    ProblemSet,
    ProblemSetItem,
    RubricCriterion,
    RubricRevision,
    Stimulus,
    UserProfile,
)
from .services import (
    DomainConflict,
    finalize_teacher_grade,
    generate_personalized_set,
    publish_item_revision,
    rebuild_learner_projection,
    submit_attempt,
)


User = get_user_model()


class DomainFixtureMixin:
    """Small object mother that keeps each test's instructional data explicit."""

    def setUp(self) -> None:
        super().setUp()
        self.student = User.objects.create_user(username="student", password="test-only")
        self.teacher = User.objects.create_user(username="teacher", password="test-only")
        self.framework = CurriculumFramework.objects.create(
            code="ap-stats",
            version="test-v1",
            title="AP Statistics test framework",
        )
        self.modeling_kc = KnowledgeComponent.objects.create(
            framework=self.framework,
            code="MKC.U1.TEST",
            title="Describe and summarize distributions",
            level=KnowledgeComponent.Level.MODELING,
            unit="U1",
        )
        self.fine_kc = self.make_fine_kc("KC.U1.TEST", "Read a distribution")

    def make_fine_kc(self, code: str, title: str, *, mapped: bool = True):
        kc = KnowledgeComponent.objects.create(
            framework=self.framework,
            code=code,
            title=title,
            level=KnowledgeComponent.Level.FINE,
            unit="U1",
        )
        if mapped:
            KCMapping.objects.create(fine_kc=kc, modeling_kc=self.modeling_kc)
        return kc

    def make_revision(
        self,
        code: str,
        *,
        family: str | None = None,
        item_type: str = ItemRevision.ItemType.MCQ,
        answer_spec: dict | None = None,
        primary_kc: KnowledgeComponent | None = None,
        criteria: list[dict] | None = None,
        stimulus: Stimulus | None = None,
        calculator_allowed: bool = True,
        publish: bool = True,
    ) -> ItemRevision:
        item = Item.objects.create(
            bank_code=code,
            family_code=family or f"family-{code}",
            title=f"Question {code}",
        )
        if answer_spec is None:
            if item_type == ItemRevision.ItemType.MCQ:
                answer_spec = {
                    "choices": [
                        {"id": "a", "text": "Four"},
                        {"id": "b", "text": "Six"},
                    ],
                    "correct": "b",
                    "explanation": "Six is the correct count.",
                }
            elif item_type == ItemRevision.ItemType.NUMERIC:
                answer_spec = {"expected": 6, "tolerance": 0}
            else:
                answer_spec = {}
        revision = ItemRevision.objects.create(
            item=item,
            version=1,
            item_type=item_type,
            stem="Use the supplied values to justify your answer.",
            answer_spec=answer_spec,
            stimulus=stimulus,
            calculator_allowed=calculator_allowed,
        )

        primary_kc = primary_kc or self.fine_kc
        ItemKCAlignment.objects.create(
            item_revision=revision,
            fine_kc=primary_kc,
            role=ItemKCAlignment.Role.PRIMARY,
        )
        rubric = RubricRevision.objects.create(
            item_revision=revision,
            version=1,
            title=f"Rubric for {code}",
        )
        criterion_specs = criteria or [
            {"key": "answer", "label": "Correct answer", "max_points": 1, "kc": primary_kc}
        ]
        for order, spec in enumerate(criterion_specs, start=1):
            criterion = RubricCriterion.objects.create(
                rubric=rubric,
                key=spec["key"],
                label=spec["label"],
                max_points=spec.get("max_points", 1),
                order=order,
            )
            alignments = spec.get("alignments")
            if alignments is None:
                alignments = [(spec.get("kc", primary_kc), 1.0)]
            for kc, weight in alignments:
                CriterionKCAlignment.objects.create(
                    criterion=criterion,
                    fine_kc=kc,
                    weight=weight,
                )

        if publish:
            revision = publish_item_revision(revision)
        return revision

    def assign_revision(
        self,
        revision: ItemRevision,
        *,
        student=None,
        title: str = "Assigned test set",
    ) -> tuple[ProblemSet, ProblemSetItem]:
        problem_set = ProblemSet.objects.create(
            student=student or self.student,
            title=title,
            status=ProblemSet.Status.ASSIGNED,
        )
        set_item = ProblemSetItem.objects.create(
            problem_set=problem_set,
            item_revision=revision,
            position=1,
            target_modeling_kc=self.modeling_kc,
            selection_type=ProblemSetItem.SelectionType.DIAGNOSE,
            selection_reason="Test assignment",
        )
        return problem_set, set_item


class PublicationTests(DomainFixtureMixin, TestCase):
    def test_publish_rejects_item_without_exactly_one_primary_alignment(self):
        revision = self.make_revision("PUB-001", publish=False)
        revision.kc_alignments.all().delete()

        with self.assertRaisesMessage(
            ValidationError, "Publication requires exactly one primary fine KC."
        ):
            publish_item_revision(revision)

        revision.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.DRAFT)

    def test_publish_rejects_criterion_without_active_modeling_mapping(self):
        unmapped = self.make_fine_kc(
            "KC.U1.UNMAPPED", "Unmapped experimental skill", mapped=False
        )
        revision = self.make_revision("PUB-002", primary_kc=unmapped, publish=False)

        with self.assertRaisesMessage(ValidationError, "has no active modeling mapping"):
            publish_item_revision(revision)

        revision.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.DRAFT)

    def test_publish_rejects_criterion_kc_weights_that_do_not_sum_to_one(self):
        second_kc = self.make_fine_kc("KC.U1.SECOND", "Second fine skill")
        revision = self.make_revision(
            "PUB-003",
            criteria=[
                {
                    "key": "reasoning",
                    "label": "Reasoning",
                    "max_points": 2,
                    "alignments": [(self.fine_kc, 0.6), (second_kc, 0.3)],
                }
            ],
            publish=False,
        )

        with self.assertRaisesMessage(ValidationError, "must sum to 1"):
            publish_item_revision(revision)

    def test_published_instructional_content_and_alignments_are_immutable(self):
        revision = self.make_revision("PUB-004")
        revision.stem = "A silently changed prompt"

        with self.assertRaisesMessage(ValidationError, "immutable"):
            revision.save()

        alignment = revision.kc_alignments.get(role=ItemKCAlignment.Role.PRIMARY)
        alignment.evidence_weight = 0.5
        with self.assertRaisesMessage(ValidationError, "immutable"):
            alignment.save()

        revision.refresh_from_db()
        revision.status = ItemRevision.Status.RETIRED
        revision.save(update_fields=["status"])
        revision.stem = "A changed prompt after retirement"
        with self.assertRaisesMessage(ValidationError, "immutable"):
            revision.save()
        alignment.refresh_from_db()
        alignment.rationale = "Changed after retirement"
        with self.assertRaisesMessage(ValidationError, "immutable"):
            alignment.save()


class SubmissionAndGradingTests(DomainFixtureMixin, TestCase):
    def test_correct_objective_submission_creates_final_grade_evidence_and_snapshot(self):
        revision = self.make_revision("OBJ-001")
        problem_set, set_item = self.assign_revision(revision)

        attempt = submit_attempt(
            student=self.student,
            problem_set_item=set_item,
            response={"choice": "b"},
            idempotency_key="submit-obj-001",
        )

        attempt.refresh_from_db()
        problem_set.refresh_from_db()
        self.assertEqual(attempt.status, Attempt.Status.GRADED)
        self.assertEqual(attempt.current_grade.status, GradeRevision.Status.FINAL)
        self.assertEqual(
            attempt.current_grade.grader_type, GradeRevision.GraderType.DETERMINISTIC
        )
        self.assertEqual(
            attempt.current_grade.criterion_grades.get().score, Decimal("1.00")
        )
        event = attempt.current_grade.evidence_events.get()
        self.assertEqual(event.fine_kc, self.fine_kc)
        self.assertAlmostEqual(event.raw_score, 1.0)
        self.assertAlmostEqual(event.evidence_weight, 1.0)

        snapshot = LearnerEvidenceSnapshot.objects.get(
            student=self.student, modeling_kc=self.modeling_kc
        )
        self.assertAlmostEqual(snapshot.numerator, 2.0)
        self.assertAlmostEqual(snapshot.denominator, 3.0)
        self.assertAlmostEqual(snapshot.score, 2 / 3)
        self.assertEqual(snapshot.evidence_count, 1)
        self.assertEqual(snapshot.distinct_dates, 1)
        self.assertTrue(snapshot.limited_evidence)
        self.assertEqual(problem_set.status, ProblemSet.Status.COMPLETED)

    def test_submission_is_idempotent_and_conflicting_reuse_is_rejected(self):
        revision = self.make_revision("OBJ-002")
        _problem_set, set_item = self.assign_revision(revision)

        first = submit_attempt(
            student=self.student,
            problem_set_item=set_item,
            response={"choice": "b"},
            idempotency_key="same-operation",
        )
        repeated = submit_attempt(
            student=self.student,
            problem_set_item=set_item,
            response={"choice": "b"},
            idempotency_key="same-operation",
        )

        self.assertEqual(repeated.pk, first.pk)
        self.assertEqual(Attempt.objects.count(), 1)
        self.assertEqual(GradeRevision.objects.count(), 1)
        self.assertEqual(EvidenceEvent.objects.count(), 1)

        with self.assertRaises(DomainConflict):
            submit_attempt(
                student=self.student,
                problem_set_item=set_item,
                response={"choice": "a"},
                idempotency_key="same-operation",
            )

    def test_short_response_stays_pending_until_teacher_finalizes_it(self):
        revision = self.make_revision("SHORT-001", item_type=ItemRevision.ItemType.SHORT_TEXT)
        problem_set, set_item = self.assign_revision(revision)

        attempt = submit_attempt(
            student=self.student,
            problem_set_item=set_item,
            response={"text": "The value 20 creates a long right tail."},
            idempotency_key="submit-short-001",
        )

        attempt.refresh_from_db()
        problem_set.refresh_from_db()
        self.assertEqual(attempt.status, Attempt.Status.SUBMITTED)
        self.assertIsNone(attempt.current_grade)
        self.assertFalse(attempt.grade_revisions.exists())
        self.assertFalse(attempt.evidence_events.exists())
        self.assertFalse(LearnerEvidenceSnapshot.objects.filter(student=self.student).exists())
        # Completion means the learner has responded to every assigned item;
        # grading can still be pending in the teacher queue.
        self.assertEqual(problem_set.status, ProblemSet.Status.COMPLETED)

        criterion = revision.rubrics.get(version=1).criteria.get()
        grade = finalize_teacher_grade(
            attempt=attempt,
            teacher=self.teacher,
            scores={criterion.id: Decimal("1")},
            criterion_feedback={criterion.id: "The shape claim is supported."},
            overall_feedback="Clear and contextualized.",
            operation_key="teacher-grade-short-001",
        )

        attempt.refresh_from_db()
        self.assertEqual(attempt.status, Attempt.Status.GRADED)
        self.assertEqual(attempt.current_grade, grade)
        self.assertEqual(grade.status, GradeRevision.Status.FINAL)
        self.assertEqual(grade.grader_type, GradeRevision.GraderType.TEACHER)
        self.assertEqual(grade.created_by, self.teacher)
        self.assertEqual(grade.evidence_events.count(), 1)
        self.assertTrue(
            LearnerEvidenceSnapshot.objects.filter(
                student=self.student, modeling_kc=self.modeling_kc
            ).exists()
        )

    def test_teacher_correction_is_append_only_and_projection_uses_current_grade(self):
        revision = self.make_revision(
            "SHORT-002",
            item_type=ItemRevision.ItemType.SHORT_TEXT,
            criteria=[
                {
                    "key": "explanation",
                    "label": "Conceptual explanation",
                    "max_points": 2,
                    "kc": self.fine_kc,
                }
            ],
        )
        _problem_set, set_item = self.assign_revision(revision)
        attempt = submit_attempt(
            student=self.student,
            problem_set_item=set_item,
            response={"text": "Initial response"},
            idempotency_key="submit-short-002",
        )
        criterion = revision.rubrics.get(version=1).criteria.get()
        first_grade = finalize_teacher_grade(
            attempt=attempt,
            teacher=self.teacher,
            scores={criterion.id: Decimal("0")},
            criterion_feedback={criterion.id: "Needs a statistical justification."},
            overall_feedback="Revise the explanation.",
            operation_key="teacher-grade-short-002-r1",
        )
        first_snapshot = LearnerEvidenceSnapshot.objects.get(
            student=self.student, modeling_kc=self.modeling_kc
        )
        self.assertAlmostEqual(first_snapshot.score, 1 / 3)

        with self.assertRaisesMessage(ValidationError, "correction reason is required"):
            finalize_teacher_grade(
                attempt=attempt,
                teacher=self.teacher,
                scores={criterion.id: Decimal("2")},
                criterion_feedback={criterion.id: "Complete."},
                overall_feedback="Corrected.",
                operation_key="teacher-grade-short-002-no-reason",
            )

        corrected = finalize_teacher_grade(
            attempt=attempt,
            teacher=self.teacher,
            scores={criterion.id: Decimal("2")},
            criterion_feedback={criterion.id: "Complete."},
            overall_feedback="Corrected after review.",
            operation_key="teacher-grade-short-002-r2",
            override_reason="The original grade overlooked the second sentence.",
        )

        attempt.refresh_from_db()
        self.assertEqual(corrected.revision_no, 2)
        self.assertEqual(corrected.supersedes, first_grade)
        self.assertEqual(attempt.current_grade, corrected)
        self.assertEqual(attempt.grade_revisions.count(), 2)
        self.assertEqual(attempt.evidence_events.count(), 2)
        snapshot = LearnerEvidenceSnapshot.objects.get(
            student=self.student, modeling_kc=self.modeling_kc
        )
        # The old event remains auditable, but only the current final grade is
        # replayed: Beta(1,1) + one full-weight success = 2/3.
        self.assertAlmostEqual(snapshot.numerator, 2.0)
        self.assertAlmostEqual(snapshot.denominator, 3.0)
        self.assertAlmostEqual(snapshot.score, 2 / 3)


class EvidenceProjectionGoldenTests(DomainFixtureMixin, TestCase):
    def test_weighted_criterion_scores_match_the_documented_smoothing_formula(self):
        first = self.make_revision(
            "GOLD-001",
            item_type=ItemRevision.ItemType.SHORT_TEXT,
            criteria=[
                {"key": "method", "label": "Method", "max_points": 2, "kc": self.fine_kc},
                {
                    "key": "conclusion",
                    "label": "Conclusion",
                    "max_points": 1,
                    "kc": self.fine_kc,
                },
            ],
        )
        _set_one, item_one = self.assign_revision(first, title="Golden set one")
        attempt_one = submit_attempt(
            student=self.student,
            problem_set_item=item_one,
            response={"text": "Partially justified"},
            idempotency_key="gold-submit-1",
        )
        criteria_one = list(first.rubrics.get(version=1).criteria.all())
        finalize_teacher_grade(
            attempt=attempt_one,
            teacher=self.teacher,
            scores={criteria_one[0].id: Decimal("1"), criteria_one[1].id: Decimal("1")},
            criterion_feedback={},
            overall_feedback="One method point and the conclusion point.",
            operation_key="gold-grade-1",
        )
        old_time = timezone.now() - timedelta(days=2)
        EvidenceEvent.objects.filter(attempt=attempt_one).update(occurred_at=old_time)

        second = self.make_revision("GOLD-002")
        _set_two, item_two = self.assign_revision(second, title="Golden set two")
        submit_attempt(
            student=self.student,
            problem_set_item=item_two,
            response={"choice": "b"},
            idempotency_key="gold-submit-2",
        )
        rebuild_learner_projection(self.student)

        snapshot = LearnerEvidenceSnapshot.objects.get(
            student=self.student, modeling_kc=self.modeling_kc
        )
        # Item one contributes (1/2 * 2/3) + (1 * 1/3) = 2/3.
        # Item two contributes 1. Beta(1,1) smoothing gives:
        # (1 + 2/3 + 1) / (2 + 1 + 1) = 2/3.
        self.assertAlmostEqual(snapshot.numerator, 8 / 3)
        self.assertAlmostEqual(snapshot.denominator, 4.0)
        self.assertAlmostEqual(snapshot.score, 2 / 3)
        self.assertEqual(snapshot.evidence_count, 2)
        self.assertEqual(snapshot.distinct_dates, 2)
        self.assertTrue(snapshot.limited_evidence)

    def test_only_first_unhinted_non_preview_attempt_per_family_is_independent(self):
        counted = self.make_revision("FILTER-001", family="shared-family")
        hinted = self.make_revision("FILTER-002", family="hinted-family")
        preview = self.make_revision("FILTER-003", family="preview-family")
        duplicate_family = self.make_revision("FILTER-004", family="shared-family")

        _set_1, set_item_1 = self.assign_revision(counted, title="Counted")
        submit_attempt(
            student=self.student,
            problem_set_item=set_item_1,
            response={"choice": "b"},
            idempotency_key="filter-counted",
        )
        _set_2, set_item_2 = self.assign_revision(hinted, title="Hinted")
        submit_attempt(
            student=self.student,
            problem_set_item=set_item_2,
            response={"choice": "b"},
            hints_used=1,
            idempotency_key="filter-hinted",
        )
        _set_3, set_item_3 = self.assign_revision(preview, title="Preview")
        preview_attempt = submit_attempt(
            student=self.student,
            problem_set_item=set_item_3,
            response={"choice": "b"},
            idempotency_key="filter-preview",
        )
        Attempt.objects.filter(pk=preview_attempt.pk).update(mode=Attempt.Mode.PREVIEW)
        _set_4, set_item_4 = self.assign_revision(duplicate_family, title="Duplicate family")
        submit_attempt(
            student=self.student,
            problem_set_item=set_item_4,
            response={"choice": "a"},
            idempotency_key="filter-duplicate-family",
        )

        rebuild_learner_projection(self.student)
        snapshot = LearnerEvidenceSnapshot.objects.get(
            student=self.student, modeling_kc=self.modeling_kc
        )
        self.assertEqual(snapshot.evidence_count, 1)
        self.assertAlmostEqual(snapshot.numerator, 2.0)
        self.assertAlmostEqual(snapshot.denominator, 3.0)
        self.assertAlmostEqual(snapshot.score, 2 / 3)


class PersonalizedSelectionTests(DomainFixtureMixin, TestCase):
    def test_selection_excludes_every_seen_family_and_records_inventory_shortfall(self):
        seen = self.make_revision("SELECT-001", family="seen-family")
        self.make_revision("SELECT-002", family="seen-family")
        unseen_one = self.make_revision("SELECT-003", family="unseen-family-one")
        unseen_two = self.make_revision("SELECT-004", family="unseen-family-two")

        completed_set, seen_set_item = self.assign_revision(seen, title="Earlier work")
        submit_attempt(
            student=self.student,
            problem_set_item=seen_set_item,
            response={"choice": "b"},
            idempotency_key="selection-seen-attempt",
        )
        completed_set.refresh_from_db()
        self.assertEqual(completed_set.status, ProblemSet.Status.COMPLETED)

        generated = generate_personalized_set(student=self.student, desired_count=3)
        selected = list(
            generated.set_items.select_related("item_revision__item").order_by("position")
        )

        self.assertEqual(len(selected), 2)
        self.assertSetEqual(
            {row.item_revision_id for row in selected},
            {unseen_one.id, unseen_two.id},
        )
        self.assertNotIn(
            "seen-family",
            {row.item_revision.item.family_code for row in selected},
        )
        self.assertEqual(
            generated.inventory_shortfall,
            [
                {
                    "requested": 3,
                    "selected": 2,
                    "reason": "No additional unattempted published items met the current scope.",
                }
            ],
        )
        self.assertTrue(all(row.selection_reason for row in selected))
        self.assertTrue(all(row.target_modeling_kc == self.modeling_kc for row in selected))


class ViewFlowTests(DomainFixtureMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        UserProfile.objects.create(
            user=self.student,
            role=UserProfile.Role.STUDENT,
            display_name="Demo Student",
        )
        UserProfile.objects.create(
            user=self.teacher,
            role=UserProfile.Role.TEACHER,
            display_name="Demo Teacher",
        )

    def test_student_question_ui_hides_tags_then_exposes_traceable_evidence(self):
        revision = self.make_revision("VIEW-001")
        problem_set, set_item = self.assign_revision(revision)
        url = reverse(
            "bank:question",
            kwargs={"set_id": problem_set.id, "position": set_item.position},
        )

        self.client.force_login(self.student)
        before = self.client.get(url)
        self.assertEqual(before.status_code, 200)
        self.assertNotContains(before, self.fine_kc.title)

        submitted = self.client.post(
            url,
            {"choice": "b", "idempotency_key": "view-objective-submit"},
        )
        self.assertRedirects(submitted, url)
        after = self.client.get(url)
        self.assertContains(after, "Correct—evidence recorded")
        self.assertContains(after, self.fine_kc.title)

        api_response = self.client.get(reverse("bank:evidence_api"))
        self.assertEqual(api_response.status_code, 200)
        payload = api_response.json()
        self.assertEqual(payload["policy_version"], "evidence-v1")
        self.assertEqual(payload["areas"][0]["independent_items"], 1)

    def test_roles_cannot_cross_student_and_teacher_workspaces(self):
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("bank:student_home")).status_code, 404)
        self.assertEqual(self.client.get(reverse("bank:teacher_queue")).status_code, 200)

        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse("bank:teacher_queue")).status_code, 404)
        self.assertEqual(self.client.get(reverse("bank:student_home")).status_code, 200)

    @override_settings(DESMOS_API_KEY="test-browser-key")
    def test_calculator_question_exposes_safe_list_guidance_and_embed_config(self):
        stimulus = Stimulus.objects.create(
            title="Simple dataset",
            data={
                "series": [
                    {
                        "name": "Observed values",
                        "values": [1, 2, 3, 5, 5, 6, 8, 12, 20],
                    }
                ]
            },
            alt_text="Nine observed values.",
        )
        revision = self.make_revision("VIEW-DESMOS-001", stimulus=stimulus)
        problem_set, set_item = self.assign_revision(revision)
        url = reverse(
            "bank:question",
            kwargs={"set_id": problem_set.id, "position": set_item.position},
        )

        self.client.force_login(self.student)
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="desmos-calculator"', count=1)
        self.assertContains(response, "Open Desmos calculator")
        self.assertContains(response, "L=[1,2,3,5,5,6,8,12,20]")
        self.assertContains(response, "median(L)")
        self.assertNotContains(response, "L.median")
        self.assertContains(response, "bank/desmos.js")
        self.assertEqual(
            response.context["desmos_series"],
            [
                {
                    "name": "Observed values",
                    "variable": "L",
                    "expression": "L=[1,2,3,5,5,6,8,12,20]",
                }
            ],
        )
        config = response.context["desmos_config"]
        self.assertEqual(
            config["apiUrl"],
            "https://www.desmos.com/api/v1.12/calculator.js?apiKey=test-browser-key",
        )
        self.assertTrue(config["hasData"])
        self.assertEqual(config["expressions"][0]["latex"], "L=[1,2,3,5,5,6,8,12,20]")

    @override_settings(DESMOS_API_KEY="test-browser-key")
    def test_multiple_datasets_receive_unique_desmos_list_names(self):
        stimulus = Stimulus.objects.create(
            title="Two routes",
            data={
                "series": [
                    {"name": "Green", "values": [12, 14, 16]},
                    {"name": "Blue", "values": [10, 15, 20]},
                ]
            },
        )
        revision = self.make_revision("VIEW-DESMOS-002", stimulus=stimulus)
        problem_set, set_item = self.assign_revision(revision)

        self.client.force_login(self.student)
        response = self.client.get(
            reverse(
                "bank:question",
                kwargs={"set_id": problem_set.id, "position": set_item.position},
            )
        )

        self.assertEqual(
            [row["expression"] for row in response.context["desmos_series"]],
            ["L_1=[12,14,16]", "L_2=[10,15,20]"],
        )
        self.assertContains(response, "median(L_1)")

    @override_settings(DESMOS_API_KEY="test-browser-key")
    def test_item_that_disallows_calculators_loads_no_desmos_assets_or_data(self):
        stimulus = Stimulus.objects.create(
            title="Assessment data",
            data={"series": [{"name": "Private", "values": [2, 4, 8]}]},
        )
        revision = self.make_revision(
            "VIEW-DESMOS-003",
            stimulus=stimulus,
            calculator_allowed=False,
        )
        problem_set, set_item = self.assign_revision(revision)

        self.client.force_login(self.student)
        response = self.client.get(
            reverse(
                "bank:question",
                kwargs={"set_id": problem_set.id, "position": set_item.position},
            )
        )

        self.assertNotContains(response, "Open Desmos calculator")
        self.assertNotContains(response, "bank/desmos.js")
        self.assertNotContains(response, "L=[2,4,8]")
        self.assertNotIn("desmos_config", response.context)

    @override_settings(DESMOS_API_KEY="")
    def test_missing_api_key_keeps_guidance_and_uses_standalone_fallback(self):
        stimulus = Stimulus.objects.create(
            title="Fallback data",
            data={"series": [{"name": "Values", "values": [1, 3, 9]}]},
        )
        revision = self.make_revision("VIEW-DESMOS-004", stimulus=stimulus)
        problem_set, set_item = self.assign_revision(revision)

        self.client.force_login(self.student)
        response = self.client.get(
            reverse(
                "bank:question",
                kwargs={"set_id": problem_set.id, "position": set_item.position},
            )
        )

        self.assertContains(response, "L=[1,3,9]")
        self.assertContains(response, "embedded calculator is not configured")
        self.assertContains(response, "https://www.desmos.com/calculator")
        self.assertNotContains(response, 'id="desmos-calculator"')
        self.assertNotIn("desmos_config", response.context)

    @override_settings(DESMOS_API_KEY="test-browser-key")
    def test_dataset_labels_are_escaped_and_cannot_inject_script(self):
        stimulus = Stimulus.objects.create(
            title="Escaping test",
            data={
                "series": [
                    {
                        "name": '</script><script id="injected">alert(1)</script>',
                        "values": [1, 2, 3],
                    }
                ]
            },
        )
        revision = self.make_revision("VIEW-DESMOS-005", stimulus=stimulus)
        problem_set, set_item = self.assign_revision(revision)

        self.client.force_login(self.student)
        response = self.client.get(
            reverse(
                "bank:question",
                kwargs={"set_id": problem_set.id, "position": set_item.position},
            )
        )

        self.assertNotContains(response, '<script id="injected">')
        self.assertContains(response, "&lt;/script&gt;&lt;script")

    def test_stellar_education_labs_brand_is_consistent(self):
        login_response = self.client.get(reverse("login"))
        self.assertContains(login_response, "Stellar Education Labs")
        self.assertNotContains(login_response, "Stellar Practice")

        revision = self.make_revision("VIEW-BRAND-001")
        problem_set, set_item = self.assign_revision(revision)
        self.client.force_login(self.student)
        question_response = self.client.get(
            reverse(
                "bank:question",
                kwargs={"set_id": problem_set.id, "position": set_item.position},
            )
        )
        self.assertContains(question_response, "Stellar Education Labs")
        self.assertNotContains(question_response, "Stellar Practice")
