"""End-to-end regression tests for the teacher authoring MVP.

The authoring UI is intentionally exercised through its public routes.  These
tests protect the central contract: drafts are editable, publication freezes a
revision, replacements are deep copies, and already assigned work continues to
use the exact historical revision it was given.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import (
    Attempt,
    CriterionKCAlignment,
    Item,
    ItemKCAlignment,
    ItemRevision,
    KnowledgeComponent,
    ProblemSetItem,
    RubricCriterion,
    Stimulus,
    UserProfile,
)
from .services import generate_personalized_set
from .tests import DomainFixtureMixin


User = get_user_model()


class AuthoringFixtureMixin(DomainFixtureMixin):
    """UI-oriented helpers layered on the existing explicit domain fixture."""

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

    def question_payload(
        self,
        *,
        bank_code: str,
        family_code: str | None = None,
        title: str = "Authored center question",
        stem: str = "What is the median of the displayed values?",
    ) -> dict[str, str]:
        return {
            "bank_code": bank_code,
            "family_code": family_code or f"family-{bank_code}",
            "title": title,
            "item_type": ItemRevision.ItemType.MCQ,
            "stem": stem,
            "difficulty": "2",
            "estimated_minutes": "3",
            "calculator_allowed": "on",
            "source_license": "Original teacher-authored content",
            "stimulus_title": "",
            "stimulus_body": "",
            "dataset_series": "",
            "stimulus_alt_text": "",
            "mcq_choices": "4\n6\n8",
            "correct_choice": "b",
            "numeric_expected": "",
            "numeric_tolerance": "0",
            "answer_label": "",
            "explanation": "Six is the middle value.",
            "sample_response": "",
        }

    def create_draft_through_ui(self, code: str = "AUTH-001") -> ItemRevision:
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("bank:question_create"),
            self.question_payload(bank_code=code),
        )
        self.assertEqual(response.status_code, 302)
        return ItemRevision.objects.select_related("item", "stimulus").get(
            item__bank_code=code,
            version=1,
        )

    def detail_url(self, revision: ItemRevision) -> str:
        return reverse(
            "bank:question_detail",
            kwargs={"item_id": revision.item_id, "revision_id": revision.id},
        )

    def revision_url(self, name: str, revision: ItemRevision) -> str:
        return reverse(
            f"bank:{name}",
            kwargs={"item_id": revision.item_id, "revision_id": revision.id},
        )

    def criterion_url(
        self,
        name: str,
        revision: ItemRevision,
        criterion: RubricCriterion | None = None,
    ) -> str:
        kwargs = {"item_id": revision.item_id, "revision_id": revision.id}
        if criterion is not None:
            kwargs["criterion_id"] = criterion.id
        return reverse(f"bank:{name}", kwargs=kwargs)

    def tag_draft(
        self,
        revision: ItemRevision,
        *,
        primary: KnowledgeComponent | None = None,
        secondary: list[KnowledgeComponent] | None = None,
        context: list[KnowledgeComponent] | None = None,
    ):
        return self.client.post(
            self.revision_url("question_tags", revision),
            {
                "primary_kc": str((primary or self.fine_kc).id),
                "secondary_kcs": [str(kc.id) for kc in (secondary or [])],
                "context_kcs": [str(kc.id) for kc in (context or [])],
            },
        )

    def criterion_payload(
        self,
        *,
        kc_weights: list[tuple[KnowledgeComponent, str]] | None = None,
        key: str = "correct-answer",
        label: str = "Correct answer",
        description: str = "The response gives the requested median.",
        max_points: str = "1",
        order: str = "1",
        initial_forms: str = "0",
    ) -> dict[str, str]:
        kc_weights = kc_weights or [(self.fine_kc, "1")]
        payload = {
            "key": key,
            "label": label,
            "description": description,
            "max_points": max_points,
            "order": order,
            "alignments-TOTAL_FORMS": str(len(kc_weights)),
            "alignments-INITIAL_FORMS": initial_forms,
            "alignments-MIN_NUM_FORMS": "0",
            "alignments-MAX_NUM_FORMS": "1000",
        }
        for index, (kc, weight) in enumerate(kc_weights):
            payload[f"alignments-{index}-fine_kc"] = str(kc.id)
            payload[f"alignments-{index}-weight"] = weight
        return payload

    def add_criterion(
        self,
        revision: ItemRevision,
        *,
        kc_weights: list[tuple[KnowledgeComponent, str]] | None = None,
    ) -> RubricCriterion:
        response = self.client.post(
            self.criterion_url("question_criterion_create", revision),
            self.criterion_payload(kc_weights=kc_weights),
        )
        self.assertEqual(response.status_code, 302)
        return revision.rubrics.get(version=1).criteria.get(key="correct-answer")


class AuthoringAccessTests(AuthoringFixtureMixin, TestCase):
    def test_teacher_can_open_authoring_pages_while_students_cannot(self):
        revision = self.make_revision("AUTH-ACCESS", publish=False)
        criterion = revision.rubrics.get(version=1).criteria.get()

        self.client.logout()
        anonymous = self.client.get(reverse("bank:question_create"))
        self.assertEqual(anonymous.status_code, 302)
        self.assertIn(reverse("login"), anonymous.url)

        student_routes = [
            ("get", reverse("bank:question_create")),
            ("get", self.detail_url(revision)),
            ("get", self.revision_url("question_edit", revision)),
            ("get", self.revision_url("question_tags", revision)),
            ("get", self.revision_url("question_delete", revision)),
            (
                "get",
                self.criterion_url("question_criterion_create", revision),
            ),
            (
                "get",
                self.criterion_url("question_criterion_edit", revision, criterion),
            ),
            ("post", self.revision_url("question_publish", revision)),
            ("post", self.revision_url("question_new_revision", revision)),
            ("post", self.revision_url("question_retire", revision)),
            (
                "post",
                self.criterion_url("question_criterion_delete", revision, criterion),
            ),
        ]
        self.client.force_login(self.student)
        for method, url in student_routes:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 404)

        revision.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.DRAFT)
        self.assertTrue(RubricCriterion.objects.filter(pk=criterion.pk).exists())

        self.client.force_login(self.teacher)
        teacher_routes = [
            reverse("bank:question_create"),
            self.detail_url(revision),
            self.revision_url("question_edit", revision),
            self.revision_url("question_tags", revision),
            self.revision_url("question_delete", revision),
            self.criterion_url("question_criterion_create", revision),
            self.criterion_url("question_criterion_edit", revision, criterion),
        ]
        for url in teacher_routes:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_state_changing_authoring_routes_are_post_only(self):
        draft = self.make_revision("AUTH-METHOD-DRAFT", publish=False)
        published = self.make_revision("AUTH-METHOD-PUBLISHED")
        criterion = draft.rubrics.get(version=1).criteria.get()
        self.client.force_login(self.teacher)

        routes = [
            self.revision_url("question_publish", draft),
            self.revision_url("question_new_revision", published),
            self.revision_url("question_retire", published),
            self.criterion_url("question_criterion_delete", draft, criterion),
        ]
        for url in routes:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 405)

        # Draft deletion deliberately has a readable confirmation page.
        self.assertEqual(
            self.client.get(self.revision_url("question_delete", draft)).status_code,
            200,
        )


class AuthoringCrudTests(AuthoringFixtureMixin, TestCase):
    def test_create_then_edit_keeps_question_as_an_unpublished_draft(self):
        revision = self.create_draft_through_ui("AUTH-CREATE")

        self.assertEqual(revision.status, ItemRevision.Status.DRAFT)
        self.assertIsNone(revision.published_at)
        self.assertEqual(revision.item.family_code, "family-AUTH-CREATE")
        self.assertEqual(revision.item.title, "Authored center question")
        self.assertEqual(revision.answer_spec["correct"], "b")
        self.assertEqual(
            [choice["text"] for choice in revision.answer_spec["choices"]],
            ["4", "6", "8"],
        )
        self.assertEqual(revision.rubrics.count(), 1)
        self.assertEqual(revision.rubrics.get().criteria.count(), 0)
        self.assertEqual(revision.kc_alignments.count(), 0)

        edited_payload = self.question_payload(
            bank_code="AUTH-CREATE",
            family_code="family-AUTH-CREATE-edited",
            title="Edited center question",
            stem="Choose the median of 2, 6, and 10.",
        )
        edited_payload["estimated_minutes"] = "4"
        edited_payload["mcq_choices"] = "2\n6\n10"
        edited_payload.pop("calculator_allowed")
        response = self.client.post(
            self.revision_url("question_edit", revision),
            edited_payload,
        )

        self.assertEqual(response.status_code, 302)
        revision.refresh_from_db()
        revision.item.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.DRAFT)
        self.assertEqual(revision.item.family_code, "family-AUTH-CREATE-edited")
        self.assertEqual(revision.item.title, "Edited center question")
        self.assertEqual(revision.stem, "Choose the median of 2, 6, and 10.")
        self.assertEqual(revision.estimated_minutes, 4)
        self.assertFalse(revision.calculator_allowed)
        self.assertEqual(
            [choice["text"] for choice in revision.answer_spec["choices"]],
            ["2", "6", "10"],
        )

    def test_malformed_create_rerenders_errors_without_partial_records(self):
        self.client.force_login(self.teacher)
        payload = self.question_payload(bank_code="AUTH-BAD")
        payload["mcq_choices"] = "Only one choice"
        payload["correct_choice"] = "z"

        response = self.client.post(reverse("bank:question_create"), payload)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "at least two")
        self.assertFalse(Item.objects.filter(bank_code="AUTH-BAD").exists())
        self.assertFalse(ItemRevision.objects.filter(item__bank_code="AUTH-BAD").exists())

    def test_tag_and_criterion_crud_is_atomic_and_rejects_malformed_weights(self):
        revision = self.create_draft_through_ui("AUTH-RUBRIC")
        secondary = self.make_fine_kc("KC.U1.AUTH.SECOND", "Second authoring KC")
        context = self.make_fine_kc("KC.U1.AUTH.CONTEXT", "Context authoring KC")

        tagged = self.tag_draft(
            revision,
            secondary=[secondary],
            context=[context],
        )
        self.assertEqual(tagged.status_code, 302)
        self.assertEqual(
            set(revision.kc_alignments.values_list("fine_kc_id", "role")),
            {
                (self.fine_kc.id, ItemKCAlignment.Role.PRIMARY),
                (secondary.id, ItemKCAlignment.Role.SECONDARY),
                (context.id, ItemKCAlignment.Role.CONTEXT),
            },
        )

        criterion = self.add_criterion(revision)
        self.assertEqual(criterion.kc_alignments.get().fine_kc, self.fine_kc)
        self.assertEqual(criterion.kc_alignments.get().weight, 1.0)

        edit_payload = self.criterion_payload(
            kc_weights=[(self.fine_kc, "0.7"), (secondary, "0.3")],
            label="Accurate result and method",
            max_points="2",
            initial_forms="1",
        )
        edit_payload["alignments-0-id"] = str(criterion.kc_alignments.get().id)
        edited = self.client.post(
            self.criterion_url("question_criterion_edit", revision, criterion),
            edit_payload,
        )
        self.assertEqual(edited.status_code, 302)
        criterion.refresh_from_db()
        self.assertEqual(criterion.label, "Accurate result and method")
        self.assertEqual(criterion.max_points, 2)
        self.assertEqual(
            set(criterion.kc_alignments.values_list("fine_kc_id", "weight")),
            {(self.fine_kc.id, 0.7), (secondary.id, 0.3)},
        )

        invalid_payload = self.criterion_payload(
            kc_weights=[(self.fine_kc, "0.7"), (secondary, "0.2")],
            label="This must not be saved",
            max_points="3",
            initial_forms="2",
        )
        existing_alignments = list(criterion.kc_alignments.order_by("id"))
        for index, alignment in enumerate(existing_alignments):
            invalid_payload[f"alignments-{index}-id"] = str(alignment.id)
        invalid = self.client.post(
            self.criterion_url("question_criterion_edit", revision, criterion),
            invalid_payload,
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, "sum to 1")
        criterion.refresh_from_db()
        self.assertEqual(criterion.label, "Accurate result and method")
        self.assertEqual(criterion.max_points, 2)
        self.assertEqual(
            set(criterion.kc_alignments.values_list("fine_kc_id", "weight")),
            {(self.fine_kc.id, 0.7), (secondary.id, 0.3)},
        )

        deleted = self.client.post(
            self.criterion_url("question_criterion_delete", revision, criterion)
        )
        self.assertEqual(deleted.status_code, 302)
        self.assertFalse(RubricCriterion.objects.filter(pk=criterion.pk).exists())
        self.assertFalse(
            CriterionKCAlignment.objects.filter(pk__in=[row.pk for row in existing_alignments]).exists()
        )

    def test_tag_editor_rejects_non_fine_kc_without_replacing_valid_tags(self):
        revision = self.create_draft_through_ui("AUTH-TAG-INVALID")
        self.assertEqual(self.tag_draft(revision).status_code, 302)
        original = list(
            revision.kc_alignments.values_list("fine_kc_id", "role", "evidence_weight")
        )

        invalid = self.client.post(
            self.revision_url("question_tags", revision),
            {
                "primary_kc": str(self.modeling_kc.id),
                "secondary_kcs": [],
                "context_kcs": [],
            },
        )

        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(
            list(
                revision.kc_alignments.values_list(
                    "fine_kc_id", "role", "evidence_weight"
                )
            ),
            original,
        )


class PublicationLifecycleTests(AuthoringFixtureMixin, TestCase):
    def test_published_and_retired_revisions_are_read_only(self):
        revision = self.make_revision("AUTH-READ-ONLY")
        criterion = revision.rubrics.get(version=1).criteria.get()
        original_stem = revision.stem
        self.client.force_login(self.teacher)

        read_only_routes = [
            self.revision_url("question_edit", revision),
            self.revision_url("question_tags", revision),
            self.revision_url("question_delete", revision),
            self.criterion_url("question_criterion_create", revision),
            self.criterion_url("question_criterion_edit", revision, criterion),
        ]
        for url in read_only_routes:
            with self.subTest(status="published", url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

        rejected_delete = self.client.post(
            self.criterion_url("question_criterion_delete", revision, criterion)
        )
        self.assertEqual(rejected_delete.status_code, 302)
        self.assertTrue(RubricCriterion.objects.filter(pk=criterion.pk).exists())

        self.assertEqual(
            self.client.post(self.revision_url("question_retire", revision)).status_code,
            302,
        )
        revision.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.RETIRED)
        self.assertEqual(revision.stem, original_stem)
        for url in read_only_routes:
            with self.subTest(status="retired", url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_incomplete_draft_is_not_published_then_ready_draft_is(self):
        revision = self.create_draft_through_ui("AUTH-PUBLISH")

        incomplete = self.client.post(self.revision_url("question_publish", revision))
        self.assertEqual(incomplete.status_code, 302)
        revision.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.DRAFT)
        self.assertIsNone(revision.published_at)

        self.assertEqual(self.tag_draft(revision).status_code, 302)
        self.add_criterion(revision)
        published = self.client.post(self.revision_url("question_publish", revision))

        self.assertEqual(published.status_code, 302)
        revision.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.PUBLISHED)
        self.assertIsNotNone(revision.published_at)
        self.assertEqual(
            ItemRevision.objects.filter(
                item=revision.item,
                status=ItemRevision.Status.PUBLISHED,
            ).count(),
            1,
        )

    def test_invalid_replacement_cannot_retire_the_active_revision(self):
        original = self.make_revision("AUTH-ROLLBACK")
        original_published_at = original.published_at
        self.client.force_login(self.teacher)

        created = self.client.post(
            self.revision_url("question_new_revision", original)
        )
        self.assertEqual(created.status_code, 302)
        draft = ItemRevision.objects.get(item=original.item, version=2)
        criterion = draft.rubrics.get(version=1).criteria.get()
        removed = self.client.post(
            self.criterion_url("question_criterion_delete", draft, criterion)
        )
        self.assertEqual(removed.status_code, 302)

        attempted = self.client.post(self.revision_url("question_publish", draft))

        self.assertEqual(attempted.status_code, 302)
        original.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(original.status, ItemRevision.Status.PUBLISHED)
        self.assertEqual(original.published_at, original_published_at)
        self.assertEqual(draft.status, ItemRevision.Status.DRAFT)
        self.assertIsNone(draft.published_at)
        self.assertEqual(
            ItemRevision.objects.filter(
                item=original.item,
                status=ItemRevision.Status.PUBLISHED,
            ).count(),
            1,
        )

    def test_new_revision_is_a_deep_clone_and_replacement_preserves_history(self):
        stimulus = Stimulus.objects.create(
            title="Historical values",
            body="Use the recorded values.",
            data={"series": [{"name": "L", "values": [1, 4, 6, 8, 20]}]},
            alt_text="Five recorded values.",
        )
        original = self.make_revision("AUTH-VERSION", stimulus=stimulus)
        problem_set, set_item = self.assign_revision(original)
        original_criterion = original.rubrics.get(version=1).criteria.get()
        original_alignment_ids = set(original.kc_alignments.values_list("id", flat=True))
        original_criterion_alignment_ids = set(
            original_criterion.kc_alignments.values_list("id", flat=True)
        )
        self.client.force_login(self.teacher)

        cloned_response = self.client.post(
            self.revision_url("question_new_revision", original)
        )
        self.assertEqual(cloned_response.status_code, 302)
        clone = ItemRevision.objects.select_related("stimulus").get(
            item=original.item,
            version=2,
        )
        clone_criterion = clone.rubrics.get(version=1).criteria.get()

        self.assertEqual(clone.status, ItemRevision.Status.DRAFT)
        self.assertIsNone(clone.published_at)
        self.assertEqual(clone.stem, original.stem)
        self.assertEqual(clone.answer_spec, original.answer_spec)
        self.assertNotEqual(clone.stimulus_id, original.stimulus_id)
        self.assertEqual(clone.stimulus.data, original.stimulus.data)
        self.assertTrue(
            original_alignment_ids.isdisjoint(
                clone.kc_alignments.values_list("id", flat=True)
            )
        )
        self.assertNotEqual(clone_criterion.id, original_criterion.id)
        self.assertTrue(
            original_criterion_alignment_ids.isdisjoint(
                clone_criterion.kc_alignments.values_list("id", flat=True)
            )
        )

        opened_again = self.client.post(
            self.revision_url("question_new_revision", original)
        )
        self.assertEqual(opened_again.status_code, 302)
        self.assertEqual(
            original.item.revisions.filter(status=ItemRevision.Status.DRAFT).count(),
            1,
        )
        self.assertEqual(original.item.revisions.count(), 2)

        replacement_stem = "Choose the median of 1, 4, 7, 9, and 11."
        edit_payload = self.question_payload(
            bank_code=original.item.bank_code,
            family_code=original.item.family_code,
            title=original.item.title,
            stem=replacement_stem,
        )
        edited = self.client.post(
            self.revision_url("question_edit", clone),
            edit_payload,
        )
        self.assertEqual(edited.status_code, 302)
        clone.refresh_from_db()
        original.refresh_from_db()
        self.assertEqual(clone.stem, replacement_stem)
        self.assertNotEqual(original.stem, replacement_stem)
        self.assertTrue(Stimulus.objects.filter(pk=original.stimulus_id).exists())

        replaced = self.client.post(self.revision_url("question_publish", clone))
        self.assertEqual(replaced.status_code, 302)
        original.refresh_from_db()
        clone.refresh_from_db()
        set_item.refresh_from_db()
        self.assertEqual(original.status, ItemRevision.Status.RETIRED)
        self.assertEqual(clone.status, ItemRevision.Status.PUBLISHED)
        self.assertEqual(set_item.item_revision, original)

        # The learner's assigned URL remains pinned to revision 1, including
        # its response contract and rubric, even after revision 2 replaces it.
        self.client.force_login(self.student)
        historical_url = reverse(
            "bank:question",
            kwargs={"set_id": problem_set.id, "position": set_item.position},
        )
        historical = self.client.get(historical_url)
        self.assertEqual(historical.status_code, 200)
        self.assertContains(historical, original.stem)
        self.assertNotContains(historical, replacement_stem)

        submitted = self.client.post(
            historical_url,
            {"choice": "b", "idempotency_key": "historical-revision-submit"},
        )
        self.assertRedirects(submitted, historical_url)
        attempt = Attempt.objects.get(problem_set_item=set_item)
        self.assertEqual(attempt.item_revision, original)
        self.assertEqual(attempt.current_grade.rubric_revision.item_revision, original)

        new_student = User.objects.create_user(
            username="new-authoring-student",
            password="test-only",
        )
        UserProfile.objects.create(
            user=new_student,
            role=UserProfile.Role.STUDENT,
            display_name="New Student",
        )
        new_set = generate_personalized_set(student=new_student, desired_count=1)
        self.assertEqual(new_set.set_items.get().item_revision, clone)

    def test_retirement_stops_future_selection_but_not_assigned_work(self):
        revision = self.make_revision("AUTH-RETIRE")
        problem_set, set_item = self.assign_revision(revision)
        self.client.force_login(self.teacher)
        retire_url = self.revision_url("question_retire", revision)

        self.assertEqual(self.client.get(retire_url).status_code, 405)
        retired = self.client.post(retire_url)
        self.assertEqual(retired.status_code, 302)
        revision.refresh_from_db()
        self.assertEqual(revision.status, ItemRevision.Status.RETIRED)

        self.client.force_login(self.student)
        assigned_url = reverse(
            "bank:question",
            kwargs={"set_id": problem_set.id, "position": set_item.position},
        )
        self.assertEqual(self.client.get(assigned_url).status_code, 200)
        submitted = self.client.post(
            assigned_url,
            {"choice": "b", "idempotency_key": "retired-assignment-submit"},
        )
        self.assertRedirects(submitted, assigned_url)
        self.assertEqual(
            Attempt.objects.get(problem_set_item=set_item).item_revision,
            revision,
        )

        new_student = User.objects.create_user(username="retire-new-student")
        UserProfile.objects.create(
            user=new_student,
            role=UserProfile.Role.STUDENT,
            display_name="Retirement Student",
        )
        generated = generate_personalized_set(student=new_student, desired_count=1)
        self.assertEqual(generated.set_items.count(), 0)


class DraftDeletionTests(AuthoringFixtureMixin, TestCase):
    def test_delete_confirmation_then_post_removes_only_the_draft_graph(self):
        stimulus = Stimulus.objects.create(
            title="Temporary stimulus",
            data={"series": [{"name": "L", "values": [2, 3, 5]}]},
        )
        revision = self.make_revision(
            "AUTH-DELETE",
            stimulus=stimulus,
            publish=False,
        )
        item_id = revision.item_id
        revision_id = revision.id
        stimulus_id = stimulus.id
        criterion_ids = list(
            RubricCriterion.objects.filter(rubric__item_revision=revision).values_list(
                "id", flat=True
            )
        )
        self.client.force_login(self.teacher)
        delete_url = self.revision_url("question_delete", revision)

        confirmation = self.client.get(delete_url)
        self.assertEqual(confirmation.status_code, 200)
        self.assertContains(confirmation, "Delete draft")
        self.assertTrue(ItemRevision.objects.filter(pk=revision_id).exists())

        deleted = self.client.post(delete_url)
        self.assertEqual(deleted.status_code, 302)
        self.assertFalse(ItemRevision.objects.filter(pk=revision_id).exists())
        self.assertFalse(Item.objects.filter(pk=item_id).exists())
        self.assertFalse(Stimulus.objects.filter(pk=stimulus_id).exists())
        self.assertFalse(RubricCriterion.objects.filter(pk__in=criterion_ids).exists())
        self.assertFalse(ItemKCAlignment.objects.filter(item_revision_id=revision_id).exists())
        self.assertFalse(ProblemSetItem.objects.filter(item_revision_id=revision_id).exists())

    def test_deleting_one_draft_does_not_delete_a_shared_stimulus(self):
        shared = Stimulus.objects.create(
            title="Shared source",
            data={"series": [{"name": "L", "values": [1, 2, 3]}]},
        )
        first = self.make_revision("AUTH-DELETE-SHARED-1", stimulus=shared, publish=False)
        second = self.make_revision("AUTH-DELETE-SHARED-2", stimulus=shared, publish=False)
        self.client.force_login(self.teacher)

        response = self.client.post(self.revision_url("question_delete", first))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ItemRevision.objects.filter(pk=first.pk).exists())
        self.assertTrue(ItemRevision.objects.filter(pk=second.pk).exists())
        self.assertTrue(Stimulus.objects.filter(pk=shared.pk).exists())
        second.refresh_from_db()
        self.assertEqual(second.stimulus_id, shared.pk)
