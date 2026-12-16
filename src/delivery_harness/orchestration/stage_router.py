from dataclasses import dataclass

from delivery_harness.config import Settings


@dataclass(frozen=True)
class StageRoute:
    stage: str
    harness: str
    model: str
    reason: str


class StageRouter:

    def __init__(self, settings: Settings):

        self.routes = {

            "discovery": StageRoute(
                stage="discovery",
                harness="discovery-agent",
                model=settings.builder_model,
                reason=(
                    "Structured reasoning and "
                    "low-cost requirements interviews"
                ),
            ),

            "mold": StageRoute(
                stage="mold",
                harness="mold-generator",
                model=settings.builder_model,
                reason=(
                    "Structured requirements synthesis"
                ),
            ),

            "planning": StageRoute(
                stage="planning",
                harness="planner-agent",
                model=settings.builder_model,
                reason="Implementation planning",
            ),

            "building": StageRoute(
                stage="building",
                harness="builder-agent",
                model=settings.builder_model,
                reason="Software implementation",
            ),

            "examining": StageRoute(
                stage="examining",
                harness="examiner-agent",
                model=settings.examiner_model,
                reason=(
                    "Independent verification of "
                    "client requirements"
                ),
            ),
        }

    def route(self, stage: str) -> StageRoute:

        if stage not in self.routes:
            raise ValueError(
                f"Unknown pipeline stage: {stage}"
            )

        return self.routes[stage]
