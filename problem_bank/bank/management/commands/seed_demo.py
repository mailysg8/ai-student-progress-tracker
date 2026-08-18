"""Seed an original, one-unit problem-bank demonstration.

The command is deliberately idempotent.  Published instructional revisions are
never edited: a rerun validates their presence and reuses them.  Draft content
left by an interrupted earlier run is rebuilt and then published atomically.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from bank.models import (
    CriterionKCAlignment,
    CurriculumFramework,
    Item,
    ItemKCAlignment,
    ItemRevision,
    KCMapping,
    KCRelation,
    KnowledgeComponent,
    ProblemSet,
    ProblemSetItem,
    RubricCriterion,
    RubricRevision,
    Stimulus,
    UserProfile,
)
from bank.services import publish_item_revision, validate_prerequisite_dag


FRAMEWORK_CODE = "ap-statistics"
FRAMEWORK_VERSION = "unit-1-prototype-v1"
MAPPING_VERSION = "v1.0"
DEMO_PASSWORD = "demo-pass"
STIMULUS_NAMESPACE = uuid.UUID("04a0b574-edf8-46aa-9863-8e1ddc63df90")


@dataclass(frozen=True)
class CriterionSpec:
    key: str
    label: str
    description: str
    max_points: int
    kc_weights: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class ItemSpec:
    code: str
    title: str
    stimulus_key: str
    item_type: str
    stem: str
    answer_spec: dict[str, Any]
    primary_kc: str
    secondary_kcs: tuple[str, ...] = ()
    criteria: tuple[CriterionSpec, ...] = ()
    difficulty: int = 2
    estimated_minutes: int = 2


FINE_KCS = (
    (
        "KC.U1.09.quantitative_display_reading",
        "Reading quantitative displays",
        "Read counts, values, and other directly represented features from a quantitative display.",
    ),
    (
        "KC.U1.10.histogram_shape_features",
        "Shape and features of quantitative distributions",
        "Identify symmetry, skew, clusters, gaps, peaks, and unusual observations in a distribution.",
    ),
    (
        "KC.U1.11.describe_distribution_socs",
        "Describing distributions with SOCS",
        "Describe shape, unusual features, center, and spread in context.",
    ),
    (
        "KC.U1.12.center_mean_median_mode",
        "Measures of center",
        "Calculate and interpret the mean, median, and mode of a quantitative distribution.",
    ),
    (
        "KC.U1.13.spread_iqr_range_sd",
        "Measures of spread",
        "Calculate and interpret range, interquartile range, and standard deviation.",
    ),
    (
        "KC.U1.14.five_number_boxplot",
        "Five-number summaries and boxplots",
        "Determine a five-number summary and connect it to a boxplot.",
    ),
    (
        "KC.U1.15.outlier_rule",
        "The 1.5 × IQR outlier rule",
        "Apply lower and upper fences to identify potential outliers.",
    ),
    (
        "KC.U1.17.compare_distributions",
        "Comparing quantitative distributions",
        "Compare distributions using center, spread, shape, and context.",
    ),
)

MODELING_KCS = (
    (
        "MKC.U1.03.quantitative_displays_description",
        "Quantitative displays and distribution descriptions",
        "A reporting-level component for reading and describing quantitative distributions.",
    ),
    (
        "MKC.U1.04.summary_statistics_outliers",
        "Summary statistics, comparisons, and outliers",
        "A reporting-level component for center, spread, summaries, comparisons, and outlier rules.",
    ),
)

KC_MAPPINGS = {
    "KC.U1.09.quantitative_display_reading": "MKC.U1.03.quantitative_displays_description",
    "KC.U1.10.histogram_shape_features": "MKC.U1.03.quantitative_displays_description",
    "KC.U1.11.describe_distribution_socs": "MKC.U1.03.quantitative_displays_description",
    "KC.U1.17.compare_distributions": "MKC.U1.03.quantitative_displays_description",
    "KC.U1.12.center_mean_median_mode": "MKC.U1.04.summary_statistics_outliers",
    "KC.U1.13.spread_iqr_range_sd": "MKC.U1.04.summary_statistics_outliers",
    "KC.U1.14.five_number_boxplot": "MKC.U1.04.summary_statistics_outliers",
    "KC.U1.15.outlier_rule": "MKC.U1.04.summary_statistics_outliers",
}

STIMULI = {
    "waits": {
        "title": "Downtown shuttle wait times",
        "body": (
            "A transit team recorded the wait time, in minutes, for 12 riders at a "
            "downtown shuttle stop."
        ),
        "kind": Stimulus.Kind.DOTPLOT,
        "data": {
            "x_label": "Wait time (minutes)",
            "series": [
                {
                    "name": "Wait time",
                    "values": [4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 10, 20],
                }
            ],
        },
        "alt_text": (
            "Dotplot of 12 wait times in minutes: 4; 5 twice; 6 twice; 7 twice; "
            "8 twice; 9; 10; and 20."
        ),
    },
    "routes": {
        "title": "Green and Blue bus-route travel times",
        "body": (
            "A transit planner recorded ten travel times, in minutes, for each of two "
            "routes over comparable trips."
        ),
        "kind": Stimulus.Kind.DOTPLOT,
        "data": {
            "x_label": "Travel time (minutes)",
            "series": [
                {
                    "name": "Green Route",
                    "values": [12, 13, 14, 14, 15, 15, 16, 16, 17, 18],
                },
                {
                    "name": "Blue Route",
                    "values": [7, 10, 12, 14, 15, 15, 16, 18, 20, 23],
                },
            ],
        },
        "alt_text": (
            "Two dotplots. Green Route times are 12, 13, 14 twice, 15 twice, 16 "
            "twice, 17, and 18 minutes. Blue Route times are 7, 10, 12, 14, 15 "
            "twice, 16, 18, 20, and 23 minutes."
        ),
    },
}


def mcq(*choices: str, correct: str, explanation: str) -> dict[str, Any]:
    ids = tuple(chr(ord("a") + index) for index in range(len(choices)))
    return {
        "choices": [
            {"id": choice_id, "text": text}
            for choice_id, text in zip(ids, choices, strict=True)
        ],
        "correct": correct,
        "explanation": explanation,
    }


def objective_criterion(
    primary_kc: str, *secondary_weights: tuple[str, float]
) -> tuple[CriterionSpec, ...]:
    secondary_total = sum(weight for _code, weight in secondary_weights)
    return (
        CriterionSpec(
            key="correct-answer",
            label="Correct answer",
            description="The response reaches the requested result from the displayed data.",
            max_points=1,
            kc_weights=((primary_kc, 1.0 - secondary_total), *secondary_weights),
        ),
    )


ITEMS = (
    ItemSpec(
        code="PB-U1-001",
        title="Count values in a dotplot",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.MCQ,
        stem="How many recorded waits are from 6 through 8 minutes, inclusive?",
        answer_spec=mcq(
            "4", "5", "6", "7", correct="c",
            explanation="There are two 6s, two 7s, and two 8s, for a total of 6 waits.",
        ),
        primary_kc="KC.U1.09.quantitative_display_reading",
        criteria=objective_criterion("KC.U1.09.quantitative_display_reading"),
        difficulty=1,
    ),
    ItemSpec(
        code="PB-U1-002",
        title="Identify distribution shape",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.MCQ,
        stem="Which statement best describes the shape and unusual features of the wait-time distribution?",
        answer_spec=mcq(
            "It is approximately symmetric with no unusual values.",
            "It is skewed left because 4 is below the other values.",
            "It is skewed right, with 20 as an isolated high value.",
            "It is uniform because every wait time is equally common.",
            correct="c",
            explanation="Most waits are between 4 and 10 minutes, while 20 creates a long right tail.",
        ),
        primary_kc="KC.U1.10.histogram_shape_features",
        secondary_kcs=("KC.U1.09.quantitative_display_reading",),
        criteria=objective_criterion(
            "KC.U1.10.histogram_shape_features",
            ("KC.U1.09.quantitative_display_reading", 0.25),
        ),
    ),
    ItemSpec(
        code="PB-U1-003",
        title="Find the median wait",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.NUMERIC,
        stem="What is the median wait time, in minutes?",
        answer_spec={
            "expected": 7,
            "tolerance": 0,
            "explanation": "The middle two values are both 7, so the median is 7 minutes.",
        },
        primary_kc="KC.U1.12.center_mean_median_mode",
        criteria=objective_criterion("KC.U1.12.center_mean_median_mode"),
        difficulty=1,
    ),
    ItemSpec(
        code="PB-U1-004",
        title="Calculate the mean wait",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.NUMERIC,
        stem="Calculate the mean wait time. Round your answer to the nearest tenth of a minute.",
        answer_spec={
            "expected": 7.9,
            "tolerance": 0.05,
            "explanation": "The sum is 95 minutes; 95 divided by 12 is about 7.9 minutes.",
        },
        primary_kc="KC.U1.12.center_mean_median_mode",
        criteria=objective_criterion("KC.U1.12.center_mean_median_mode"),
    ),
    ItemSpec(
        code="PB-U1-005",
        title="Calculate the interquartile range",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.NUMERIC,
        stem="What is the interquartile range (IQR) of the wait times, in minutes?",
        answer_spec={
            "expected": 3,
            "tolerance": 0,
            "explanation": "Q1 is 5.5 and Q3 is 8.5, so IQR = 8.5 − 5.5 = 3 minutes.",
        },
        primary_kc="KC.U1.13.spread_iqr_range_sd",
        secondary_kcs=("KC.U1.14.five_number_boxplot",),
        criteria=objective_criterion(
            "KC.U1.13.spread_iqr_range_sd",
            ("KC.U1.14.five_number_boxplot", 0.30),
        ),
    ),
    ItemSpec(
        code="PB-U1-006",
        title="Apply the 1.5 × IQR rule",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.SHORT_TEXT,
        stem=(
            "Use the 1.5 × IQR rule to decide whether any wait times are potential "
            "outliers. Show Q1, Q3, the IQR, and both fences, then state your conclusion."
        ),
        answer_spec={
            "sample_response": (
                "Q1 = 5.5 and Q3 = 8.5, so IQR = 3. The fences are 1 and 13. "
                "Only 20 lies outside the fences, so 20 minutes is the only potential outlier."
            )
        },
        primary_kc="KC.U1.15.outlier_rule",
        secondary_kcs=(
            "KC.U1.13.spread_iqr_range_sd",
            "KC.U1.14.five_number_boxplot",
        ),
        criteria=(
            CriterionSpec(
                "quartiles-and-iqr",
                "Quartiles and IQR",
                "Finds Q1 = 5.5, Q3 = 8.5, and IQR = 3.",
                2,
                (
                    ("KC.U1.13.spread_iqr_range_sd", 0.50),
                    ("KC.U1.14.five_number_boxplot", 0.50),
                ),
            ),
            CriterionSpec(
                "fences",
                "Outlier fences",
                "Computes the lower fence of 1 and upper fence of 13.",
                1,
                (("KC.U1.15.outlier_rule", 1.0),),
            ),
            CriterionSpec(
                "conclusion",
                "Outlier conclusion",
                "Identifies 20, and only 20, as a potential outlier using the fences.",
                1,
                (("KC.U1.15.outlier_rule", 1.0),),
            ),
        ),
        difficulty=3,
        estimated_minutes=5,
    ),
    ItemSpec(
        code="PB-U1-007",
        title="Describe a distribution in context",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.SHORT_TEXT,
        stem=(
            "Describe the wait-time distribution using shape, center, spread, and unusual "
            "features. Use values from the data and write in context."
        ),
        answer_spec={
            "sample_response": (
                "The wait times are skewed right because most are 4–10 minutes and 20 is "
                "isolated. A typical wait is about the median of 7 minutes. The IQR is 3 "
                "minutes, and 20 minutes is a potential outlier."
            )
        },
        primary_kc="KC.U1.11.describe_distribution_socs",
        secondary_kcs=(
            "KC.U1.10.histogram_shape_features",
            "KC.U1.12.center_mean_median_mode",
            "KC.U1.13.spread_iqr_range_sd",
            "KC.U1.15.outlier_rule",
        ),
        criteria=(
            CriterionSpec(
                "shape", "Shape", "Describes the distribution as right-skewed and supports that description.",
                1, (("KC.U1.10.histogram_shape_features", 1.0),),
            ),
            CriterionSpec(
                "center", "Center", "Gives and interprets an appropriate center, such as the median of 7 minutes.",
                1, (("KC.U1.12.center_mean_median_mode", 1.0),),
            ),
            CriterionSpec(
                "spread", "Spread", "Gives a valid measure of spread with units, such as IQR = 3 minutes.",
                1, (("KC.U1.13.spread_iqr_range_sd", 1.0),),
            ),
            CriterionSpec(
                "context-and-unusual",
                "Context and unusual features",
                "Names 20 minutes as an unusual value and communicates the description in context.",
                1,
                (
                    ("KC.U1.11.describe_distribution_socs", 0.70),
                    ("KC.U1.15.outlier_rule", 0.30),
                ),
            ),
        ),
        difficulty=3,
        estimated_minutes=5,
    ),
    ItemSpec(
        code="PB-U1-008",
        title="Choose the five-number summary",
        stimulus_key="waits",
        item_type=ItemRevision.ItemType.MCQ,
        stem="Which is the five-number summary (minimum, Q1, median, Q3, maximum) for the wait times?",
        answer_spec=mcq(
            "(4, 5, 7, 9, 20)",
            "(4, 5.5, 7, 8.5, 20)",
            "(4, 6, 7.5, 9, 20)",
            "(4, 5.5, 7.5, 8.5, 20)",
            correct="b",
            explanation="The five-number summary is (4, 5.5, 7, 8.5, 20).",
        ),
        primary_kc="KC.U1.14.five_number_boxplot",
        criteria=objective_criterion("KC.U1.14.five_number_boxplot"),
    ),
    ItemSpec(
        code="PB-U1-009",
        title="Read a comparison dotplot",
        stimulus_key="routes",
        item_type=ItemRevision.ItemType.MCQ,
        stem="How many Blue Route trips took at least 18 minutes?",
        answer_spec=mcq(
            "2", "3", "4", "5", correct="b",
            explanation="The Blue Route has values of 18, 20, and 23 minutes, so the count is 3.",
        ),
        primary_kc="KC.U1.09.quantitative_display_reading",
        criteria=objective_criterion("KC.U1.09.quantitative_display_reading"),
        difficulty=1,
    ),
    ItemSpec(
        code="PB-U1-010",
        title="Compare shape and spread",
        stimulus_key="routes",
        item_type=ItemRevision.ItemType.MCQ,
        stem="Which statement correctly compares the shapes and spreads of the two route distributions?",
        answer_spec=mcq(
            "Both are symmetric, and the Blue Route is more spread out.",
            "Both are symmetric, and the Green Route is more spread out.",
            "Green is skewed right, while Blue is skewed left.",
            "Blue is skewed right, while Green is approximately uniform.",
            correct="a",
            explanation="Both distributions are symmetric around 15, but the Blue Route values cover a wider interval.",
        ),
        primary_kc="KC.U1.10.histogram_shape_features",
        secondary_kcs=("KC.U1.13.spread_iqr_range_sd",),
        criteria=objective_criterion(
            "KC.U1.10.histogram_shape_features",
            ("KC.U1.13.spread_iqr_range_sd", 0.25),
        ),
    ),
    ItemSpec(
        code="PB-U1-011",
        title="Compare center and variability",
        stimulus_key="routes",
        item_type=ItemRevision.ItemType.MCQ,
        stem="Which statement correctly compares the centers and variability of the two routes?",
        answer_spec=mcq(
            "Green has a larger median and less variability.",
            "Blue has a larger median and more variability.",
            "The routes have the same median, and Blue has more variability.",
            "The routes have the same median and the same variability.",
            correct="c",
            explanation="Both medians are 15 minutes, while the Blue Route has a larger IQR and range.",
        ),
        primary_kc="KC.U1.17.compare_distributions",
        secondary_kcs=(
            "KC.U1.12.center_mean_median_mode",
            "KC.U1.13.spread_iqr_range_sd",
        ),
        criteria=objective_criterion(
            "KC.U1.17.compare_distributions",
            ("KC.U1.12.center_mean_median_mode", 0.20),
            ("KC.U1.13.spread_iqr_range_sd", 0.20),
        ),
    ),
    ItemSpec(
        code="PB-U1-012",
        title="Write a contextual comparison",
        stimulus_key="routes",
        item_type=ItemRevision.ItemType.SHORT_TEXT,
        stem=(
            "Compare the two route travel-time distributions. Address center, spread, and "
            "shape, then give the planner a clear contextual takeaway."
        ),
        answer_spec={
            "sample_response": (
                "Both routes are symmetric with a median of 15 minutes. Green is much less "
                "variable: its IQR is 2 and range is 6, compared with Blue's IQR of 6 and "
                "range of 16. A typical trip is similar, but Green is more consistent."
            )
        },
        primary_kc="KC.U1.17.compare_distributions",
        secondary_kcs=(
            "KC.U1.12.center_mean_median_mode",
            "KC.U1.13.spread_iqr_range_sd",
            "KC.U1.10.histogram_shape_features",
        ),
        criteria=(
            CriterionSpec(
                "center", "Center comparison", "States that both distributions have a median of 15 minutes.",
                1, (("KC.U1.12.center_mean_median_mode", 1.0),),
            ),
            CriterionSpec(
                "spread", "Spread comparison", "Uses valid values to explain that Blue is more variable than Green.",
                1, (("KC.U1.13.spread_iqr_range_sd", 1.0),),
            ),
            CriterionSpec(
                "shape", "Shape comparison", "Describes both distributions as symmetric.",
                1, (("KC.U1.10.histogram_shape_features", 1.0),),
            ),
            CriterionSpec(
                "context", "Contextual takeaway", "Synthesizes the comparison into a clear conclusion about route consistency.",
                1, (("KC.U1.17.compare_distributions", 1.0),),
            ),
        ),
        difficulty=3,
        estimated_minutes=5,
    ),
    ItemSpec(
        code="PB-U1-013",
        title="Identify a boxplot summary",
        stimulus_key="routes",
        item_type=ItemRevision.ItemType.MCQ,
        stem="Which five-number summary would produce the correct boxplot for the Blue Route?",
        answer_spec=mcq(
            "(7, 10, 15, 20, 23)",
            "(7, 12, 15, 18, 23)",
            "(10, 12, 15, 18, 20)",
            "(7, 14, 15, 16, 23)",
            correct="b",
            explanation="For Blue, the five-number summary is (7, 12, 15, 18, 23).",
        ),
        primary_kc="KC.U1.14.five_number_boxplot",
        criteria=objective_criterion("KC.U1.14.five_number_boxplot"),
    ),
    ItemSpec(
        code="PB-U1-014",
        title="Compare ranges",
        stimulus_key="routes",
        item_type=ItemRevision.ItemType.NUMERIC,
        stem="By how many minutes does the range of the Blue Route exceed the range of the Green Route?",
        answer_spec={
            "expected": 10,
            "tolerance": 0,
            "explanation": "Blue's range is 23 − 7 = 16; Green's is 18 − 12 = 6; the difference is 10.",
        },
        primary_kc="KC.U1.13.spread_iqr_range_sd",
        criteria=objective_criterion("KC.U1.13.spread_iqr_range_sd"),
    ),
    ItemSpec(
        code="PB-U1-015",
        title="Recommend the more predictable route",
        stimulus_key="routes",
        item_type=ItemRevision.ItemType.SHORT_TEXT,
        stem=(
            "The transit planner values predictable travel time. Which route should the "
            "planner choose? Justify your recommendation using both center and spread."
        ),
        answer_spec={
            "sample_response": (
                "Choose Green. Both routes have a median of 15 minutes, but Green has the "
                "smaller IQR (2 versus 6) and range (6 versus 16), so its times are more predictable."
            )
        },
        primary_kc="KC.U1.17.compare_distributions",
        secondary_kcs=(
            "KC.U1.12.center_mean_median_mode",
            "KC.U1.13.spread_iqr_range_sd",
        ),
        criteria=(
            CriterionSpec(
                "recommendation", "Recommendation", "Selects the Green Route as more predictable.",
                1, (("KC.U1.17.compare_distributions", 1.0),),
            ),
            CriterionSpec(
                "center", "Use of center", "Recognizes that both routes have the same median of 15 minutes.",
                1, (("KC.U1.12.center_mean_median_mode", 1.0),),
            ),
            CriterionSpec(
                "spread", "Use of spread", "Uses IQR, range, or both to show that Green varies less.",
                1, (("KC.U1.13.spread_iqr_range_sd", 1.0),),
            ),
            CriterionSpec(
                "justification", "Contextual justification", "Connects smaller spread to more predictable travel time.",
                1, (("KC.U1.17.compare_distributions", 1.0),),
            ),
        ),
        difficulty=3,
        estimated_minutes=4,
    ),
)


class Command(BaseCommand):
    help = "Create or repair the idempotent AP Statistics Unit 1 demo dataset."

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            framework = self._seed_framework()
            kcs = self._seed_kcs(framework)
            self._seed_mappings_and_relations(framework, kcs)
            stimuli = self._seed_stimuli()
            revisions = {
                item_spec.code: self._seed_item(item_spec, kcs, stimuli)
                for item_spec in ITEMS
            }
            users = self._seed_users()
            problem_set = self._seed_problem_set(users["demo_student"], revisions)
        except ValidationError as exc:
            raise CommandError(f"Demo data failed domain validation: {exc}") from exc

        self.stdout.write(
            self.style.SUCCESS(
                "Seeded Unit 1 demo: "
                f"{len(kcs)} KCs, {len(revisions)} published items, "
                f"{problem_set.set_items.count()} assigned questions."
            )
        )
        self.stdout.write("Teacher: demo_teacher / demo-pass")
        self.stdout.write("Students: demo_student / demo-pass and new_student / demo-pass")

    def _seed_framework(self) -> CurriculumFramework:
        framework, _ = CurriculumFramework.objects.update_or_create(
            code=FRAMEWORK_CODE,
            version=FRAMEWORK_VERSION,
            defaults={
                "title": "AP Statistics — Unit 1 prototype",
                "is_active": True,
            },
        )
        return framework

    def _seed_kcs(
        self, framework: CurriculumFramework
    ) -> dict[str, KnowledgeComponent]:
        result: dict[str, KnowledgeComponent] = {}
        for code, title, description in FINE_KCS:
            kc, _ = KnowledgeComponent.objects.update_or_create(
                framework=framework,
                code=code,
                defaults={
                    "title": title,
                    "description": description,
                    "level": KnowledgeComponent.Level.FINE,
                    "unit": "Unit 1",
                },
            )
            result[code] = kc
        for code, title, description in MODELING_KCS:
            kc, _ = KnowledgeComponent.objects.update_or_create(
                framework=framework,
                code=code,
                defaults={
                    "title": title,
                    "description": description,
                    "level": KnowledgeComponent.Level.MODELING,
                    "unit": "Unit 1",
                },
            )
            result[code] = kc
        return result

    def _seed_mappings_and_relations(
        self,
        framework: CurriculumFramework,
        kcs: dict[str, KnowledgeComponent],
    ) -> None:
        for fine_code, modeling_code in KC_MAPPINGS.items():
            mapping, _ = KCMapping.objects.update_or_create(
                mapping_version=MAPPING_VERSION,
                fine_kc=kcs[fine_code],
                defaults={"modeling_kc": kcs[modeling_code]},
            )
            mapping.full_clean()
            mapping.save()

        relations = (
            (
                "KC.U1.09.quantitative_display_reading",
                "KC.U1.10.histogram_shape_features",
                "Reading a display is a true prerequisite for interpreting its shape.",
            ),
            (
                "KC.U1.14.five_number_boxplot",
                "KC.U1.15.outlier_rule",
                "Quartiles are needed before applying the 1.5 × IQR rule.",
            ),
        )
        for source_code, target_code, rationale in relations:
            relation, _ = KCRelation.objects.update_or_create(
                source=kcs[source_code],
                target=kcs[target_code],
                relation_type=KCRelation.RelationType.PREREQUISITE,
                defaults={"rationale": rationale, "reviewed": True},
            )
            relation.full_clean()
            relation.save()
        validate_prerequisite_dag(framework.id)

    def _seed_stimuli(self) -> dict[str, Stimulus]:
        result: dict[str, Stimulus] = {}
        for key, values in STIMULI.items():
            stable_id = uuid.uuid5(STIMULUS_NAMESPACE, key)
            stimulus, _ = Stimulus.objects.update_or_create(
                stable_id=stable_id,
                defaults={
                    **values,
                    "source_note": "Original prototype content",
                },
            )
            result[key] = stimulus
        return result

    def _seed_item(
        self,
        spec: ItemSpec,
        kcs: dict[str, KnowledgeComponent],
        stimuli: dict[str, Stimulus],
    ) -> ItemRevision:
        item, _ = Item.objects.update_or_create(
            bank_code=spec.code,
            defaults={"family_code": spec.code, "title": spec.title},
        )
        desired = {
            "stimulus": stimuli[spec.stimulus_key],
            "item_type": spec.item_type,
            "stem": spec.stem,
            "answer_spec": spec.answer_spec,
            "difficulty": spec.difficulty,
            "estimated_minutes": spec.estimated_minutes,
            "calculator_allowed": True,
            "source_license": "Original prototype content",
        }
        revision = ItemRevision.objects.filter(item=item, version=1).first()
        if revision and revision.status == ItemRevision.Status.PUBLISHED:
            return revision
        if revision and revision.status == ItemRevision.Status.RETIRED:
            raise CommandError(
                f"{spec.code} revision 1 is retired; the seed command will not rewrite it."
            )
        if revision is None:
            revision = ItemRevision.objects.create(
                item=item,
                version=1,
                status=ItemRevision.Status.DRAFT,
                **desired,
            )
        else:
            for field, value in desired.items():
                setattr(revision, field, value)
            revision.status = ItemRevision.Status.DRAFT
            revision.published_at = None
            revision.save()

        self._clear_draft_instructional_children(revision)
        ItemKCAlignment.objects.create(
            item_revision=revision,
            fine_kc=kcs[spec.primary_kc],
            role=ItemKCAlignment.Role.PRIMARY,
            evidence_weight=1.0,
            rationale="Primary evidence target for this item.",
        )
        for code in spec.secondary_kcs:
            ItemKCAlignment.objects.create(
                item_revision=revision,
                fine_kc=kcs[code],
                role=ItemKCAlignment.Role.SECONDARY,
                evidence_weight=0.5,
                rationale="Secondary evidence used by one or more rubric criteria.",
            )

        rubric = RubricRevision.objects.create(
            item_revision=revision,
            version=1,
            title=f"{spec.code} analytic rubric",
        )
        for order, criterion_spec in enumerate(spec.criteria, 1):
            criterion = RubricCriterion.objects.create(
                rubric=rubric,
                key=criterion_spec.key,
                label=criterion_spec.label,
                description=criterion_spec.description,
                max_points=criterion_spec.max_points,
                order=order,
            )
            for code, weight in criterion_spec.kc_weights:
                CriterionKCAlignment.objects.create(
                    criterion=criterion,
                    fine_kc=kcs[code],
                    weight=weight,
                )
        return publish_item_revision(revision)

    def _clear_draft_instructional_children(self, revision: ItemRevision) -> None:
        CriterionKCAlignment.objects.filter(
            criterion__rubric__item_revision=revision
        ).delete()
        RubricCriterion.objects.filter(rubric__item_revision=revision).delete()
        RubricRevision.objects.filter(item_revision=revision).delete()
        ItemKCAlignment.objects.filter(item_revision=revision).delete()

    def _seed_users(self) -> dict[str, Any]:
        user_model = get_user_model()
        definitions = {
            "demo_teacher": ("Demo Teacher", UserProfile.Role.TEACHER, True),
            "demo_student": ("Jordan Lee", UserProfile.Role.STUDENT, False),
            "new_student": ("Avery Chen", UserProfile.Role.STUDENT, False),
        }
        result: dict[str, Any] = {}
        for username, (display_name, role, is_staff) in definitions.items():
            user, _ = user_model.objects.get_or_create(username=username)
            user.email = f"{username}@example.com"
            user.first_name = display_name.split()[0]
            user.last_name = " ".join(display_name.split()[1:])
            user.is_active = True
            user.is_staff = is_staff
            user.set_password(DEMO_PASSWORD)
            user.save()
            UserProfile.objects.update_or_create(
                user=user,
                defaults={"role": role, "display_name": display_name},
            )
            result[username] = user
        return result

    def _seed_problem_set(
        self, student, revisions: dict[str, ItemRevision]
    ) -> ProblemSet:
        title = "Unit 1 distributions diagnostic"
        problem_set = ProblemSet.objects.filter(student=student, title=title).first()
        if problem_set is None:
            problem_set = ProblemSet.objects.create(
                student=student,
                title=title,
                status=ProblemSet.Status.ASSIGNED,
                is_diagnostic=True,
                selection_policy_version="selection-v1-seed",
                selection_seed=101,
                generation_reason=(
                    "A balanced starting set across display reading, summaries, outliers, "
                    "and comparisons. Objective items give immediate feedback; short "
                    "responses enter teacher review."
                ),
                estimated_minutes=24,
            )

        has_attempts = problem_set.set_items.filter(attempts__isnull=False).exists()
        if not has_attempts:
            problem_set.set_items.all().delete()
            selected_codes = (
                "PB-U1-001",
                "PB-U1-003",
                "PB-U1-006",
                "PB-U1-009",
                "PB-U1-011",
                "PB-U1-012",
                "PB-U1-014",
                "PB-U1-015",
            )
            mapping_codes = {
                "PB-U1-001": "MKC.U1.03.quantitative_displays_description",
                "PB-U1-003": "MKC.U1.04.summary_statistics_outliers",
                "PB-U1-006": "MKC.U1.04.summary_statistics_outliers",
                "PB-U1-009": "MKC.U1.03.quantitative_displays_description",
                "PB-U1-011": "MKC.U1.03.quantitative_displays_description",
                "PB-U1-012": "MKC.U1.03.quantitative_displays_description",
                "PB-U1-014": "MKC.U1.04.summary_statistics_outliers",
                "PB-U1-015": "MKC.U1.03.quantitative_displays_description",
            }
            modeling_by_code = {
                kc.code: kc
                for kc in KnowledgeComponent.objects.filter(
                    framework__code=FRAMEWORK_CODE,
                    framework__version=FRAMEWORK_VERSION,
                    level=KnowledgeComponent.Level.MODELING,
                )
            }
            for position, code in enumerate(selected_codes, 1):
                ProblemSetItem.objects.create(
                    problem_set=problem_set,
                    item_revision=revisions[code],
                    position=position,
                    target_modeling_kc=modeling_by_code[mapping_codes[code]],
                    selection_type=ProblemSetItem.SelectionType.DIAGNOSE,
                    selection_reason=(
                        "Initial independent evidence for this Unit 1 reporting area."
                    ),
                )
        return problem_set
