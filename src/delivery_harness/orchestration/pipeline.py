import asyncio
import hashlib
import json
import logging

from pathlib import Path

from delivery_harness.agents.llm import (
    LLMClient,
    TokenUsage,
)

from delivery_harness.agents.discovery import (
    DiscoveryAgent,
)

from delivery_harness.agents.mold_generator import (
    MoldGenerator,
)

from delivery_harness.agents.planner import (
    PlannerAgent,
)

from delivery_harness.agents.builder import (
    BuilderAgent,
)

from delivery_harness.agents.examiner import (
    ExaminerAgent,
)

from delivery_harness.communication.world_client import (
    WorldClient,
)

from delivery_harness.models.contract import (
    SubmitOrderRequest,
    OrderStatusResponse,
)

from delivery_harness.models.product import (
    ImplementationPlan,
)

from delivery_harness.models.verification import (
    VerificationSuite,
    VerificationReport,
)

from delivery_harness.orchestration.order_manager import (
    OrderManager,
)

from delivery_harness.orchestration.stage_router import (
    StageRouter,
)

from delivery_harness.infrastructure.repository import (
    RepositoryManager,
)

from delivery_harness.infrastructure.sandbox import (
    Workspace,
)

from delivery_harness.infrastructure.deployment.process_backend import (
    ProcessBackend,
)

from delivery_harness.infrastructure.deployment.manager import (
    DeploymentManager,
)

from delivery_harness.verification.runner import (
    VerificationRunner,
)

from delivery_harness.verification.gate import (
    ReleaseGate,
    ReleaseRejected,
)

from delivery_harness.storage.ledger import (
    ExecutionLedger,
)


logger = logging.getLogger(__name__)


class Pipeline:

    def __init__(
        self,
        settings,
        orders: OrderManager,
        ledger: ExecutionLedger,
        llm: LLMClient,
    ):

        self.settings = settings
        self.orders = orders
        self.ledger = ledger
        self.llm = llm

        self.router = StageRouter(settings)

        self.backend = ProcessBackend(settings)

        self.deployment = DeploymentManager(
            settings=settings,
            database=orders.db,
            backend=self.backend,
        )

    @staticmethod
    def safe_id(value: str) -> str:

        return hashlib.sha256(
            value.encode()
        ).hexdigest()[:24]

    def product_directory(
        self,
        product_id: str,
    ) -> Path:

        directory = (
            Path(self.settings.data_dir)
            / "products"
            / self.safe_id(product_id)
        )

        directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        return directory

    @staticmethod
    def write_json(
        path: Path,
        data: dict,
    ):

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        temporary = path.with_suffix(".tmp")

        temporary.write_text(
            json.dumps(
                data,
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        temporary.replace(path)

    @staticmethod
    def record_usage(
        execution,
        usage,
    ):

        execution.input_tokens = (
            usage.input_tokens
            if usage.complete
            else None
        )

        execution.output_tokens = (
            usage.output_tokens
            if usage.complete
            else None
        )

    async def status(
        self,
        order,
        state,
        stage,
        note,
        release=None,
    ):

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state=state,
                stage=stage,
                note=note,
                release=release,
            ),
        )

    async def execute(
        self,
        order: SubmitOrderRequest,
    ):

        product_id = order.product_id

        if not product_id:
            raise ValueError(
                "Product ID missing"
            )

        logger.info(
            "Pipeline started: order=%s product=%s",
            order.order_id,
            product_id,
        )

        directory = self.product_directory(
            product_id
        )

        order_directory = (
            directory
            / "orders"
            / self.safe_id(order.order_id)
        )

        previous_mold = None

        if order.kind == "change":

            product = await self.orders.db.fetchone(
                """
                SELECT active_version
                FROM products
                WHERE product_id = ?
                """,
                (product_id,),
            )

            if (
                not product
                or not product["active_version"]
            ):
                raise RuntimeError(
                    "No active release to change"
                )

            version = product["active_version"]

            previous_mold = json.loads(
                (
                    directory
                    / "molds"
                    / f"{version}.json"
                ).read_text(encoding="utf-8")
            )

        world = WorldClient(
            order.world,
            role="factory",
        )

        # DISCOVERY

        await self.status(
            order,
            "discovering",
            "discovery",
            "Interviewing client employees",
        )

        route = self.router.route("discovery")

        discovery_agent = DiscoveryAgent(
            database=self.orders.db,
            llm=self.llm,
            model=route.model,
            max_questions=(
                self.settings.max_discovery_questions
            ),
        )

        usage = TokenUsage()

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=product_id,
            stage=route.stage,
            harness=route.harness,
            model=route.model,
        ) as execution:

            try:

                discovery = await discovery_agent.run(
                    order=order,
                    world=world,
                    usage=usage,
                    previous_mold=previous_mold,
                )

                self.write_json(
                    order_directory / "discovery.json",
                    discovery.model_dump(mode="json"),
                )

            finally:
                self.record_usage(execution, usage)

        # MOLD GENERATION

        await self.status(
            order,
            "discovering",
            "mold",
            "Generating product specification",
        )

        route = self.router.route("mold")

        generator = MoldGenerator(
            llm=self.llm,
            model=route.model,
        )

        usage = TokenUsage()

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=product_id,
            stage=route.stage,
            harness=route.harness,
            model=route.model,
        ) as execution:

            try:

                mold = await generator.generate(
                    order=order,
                    discovery=discovery,
                    usage=usage,
                    previous_mold=previous_mold,
                )

                self.write_json(
                    order_directory / "mold.json",
                    mold.model_dump(mode="json"),
                )

            finally:
                self.record_usage(execution, usage)

        # BUILD APPLICATION

        repository, commit_sha = (
            await self.build_product(
                order,
                mold,
            )
        )

        # INDEPENDENT EXAMINATION

        suite, holdout_directory = (
            await self.prepare_holdouts(
                order,
                mold,
            )
        )

        # VERIFICATION AND REPAIR

        commit_sha, report = (
            await self.verify_with_repairs(
                order=order,
                mold=mold,
                repository=repository,
                commit_sha=commit_sha,
                suite=suite,
                holdout_directory=holdout_directory,
            )
        )

        # DEPLOYMENT AND RELEASE

        await self.deploy_product(
            order=order,
            mold=mold,
            repository=repository,
            commit_sha=commit_sha,
            world=world,
        )

    async def build_product(
        self,
        order,
        mold,
    ):

        product_id = order.product_id

        await self.status(
            order,
            "building",
            "repository",
            "Preparing product repository",
        )

        base_commit = None

        if order.kind == "change":

            active_release = (
                await self.orders.db.fetchone(
                    """
                    SELECT r.commit_sha
                    FROM releases r
                    JOIN products p
                      ON p.product_id = r.product_id
                     AND p.active_version = r.version
                    WHERE p.product_id = ?
                    """,
                    (product_id,),
                )
            )

            if not active_release:
                raise RuntimeError(
                    "Active release not found"
                )

            base_commit = active_release[
                "commit_sha"
            ]

            if not base_commit:
                raise RuntimeError(
                    "Active release commit missing"
                )

        manager = RepositoryManager(
            self.settings
        )

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=product_id,
            stage="repository",
            harness="git-repository-manager",
        ) as execution:

            repository = await manager.prepare(
                product_id=product_id,
                order_id=order.order_id,
                run_id=order.run_id,
                version=mold.version,
                client_name=order.client_name,
                request_text=order.request_text,
                base_commit=base_commit,
            )

            self.write_json(
                repository.path / "mold.json",
                mold.model_dump(mode="json"),
            )

            (repository.path / ".gitignore").write_text(
                ".env\n"
                ".venv/\n"
                "__pycache__/\n"
                "*.pyc\n"
                "*.db\n"
                "*.db-wal\n"
                "*.db-shm\n"
                ".pytest_cache/\n"
                "state/\n",
                encoding="utf-8",
            )

            execution.commit_sha = (
                await manager.commit_and_push(
                    repository,
                    run_id=order.run_id,
                    stage="record product mold",
                )
            )

            await self.orders.db.execute(
                """
                UPDATE products
                SET repo_url = ?
                WHERE product_id = ?
                """,
                (
                    repository.repo_url,
                    product_id,
                ),
            )

        workspace = Workspace(
            repository.path
        )

        # PLANNING

        await self.status(
            order,
            "building",
            "planning",
            "Generating implementation plan",
        )

        route = self.router.route("planning")

        planner = PlannerAgent(
            llm=self.llm,
            model=route.model,
        )

        usage = TokenUsage()

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=product_id,
            stage=route.stage,
            harness=route.harness,
            model=route.model,
        ) as execution:

            try:

                plan = await planner.run(
                    mold=mold,
                    usage=usage,
                    existing_files=list(
                        workspace.snapshot()
                    ),
                )

                self.write_json(
                    repository.path / "plan.json",
                    plan.model_dump(mode="json"),
                )

                execution.commit_sha = (
                    await manager.commit_and_push(
                        repository,
                        run_id=order.run_id,
                        stage="record implementation plan",
                    )
                )

            finally:
                self.record_usage(execution, usage)

        # IMPLEMENTATION

        await self.status(
            order,
            "building",
            "implementation",
            "Generating application code",
        )

        route = self.router.route("building")

        builder = BuilderAgent(
            llm=self.llm,
            model=route.model,
            max_attempts=(
                self.settings.max_build_attempts
            ),
        )

        usage = TokenUsage()

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=product_id,
            stage=route.stage,
            harness=route.harness,
            model=route.model,
        ) as execution:

            try:

                await builder.run(
                    mold=mold,
                    plan=plan,
                    workspace=workspace,
                    usage=usage,
                )

                commit_sha = (
                    await manager.commit_and_push(
                        repository,
                        run_id=order.run_id,
                        stage="implement application",
                    )
                )

                execution.commit_sha = commit_sha

            finally:
                self.record_usage(execution, usage)

        await self.orders.db.execute(
            """
            INSERT INTO releases (
                product_id,
                version,
                order_id,
                commit_sha,
                status
            )
            VALUES (?, ?, ?, ?, 'candidate')
            ON CONFLICT(product_id, version)
            DO UPDATE SET
                order_id = excluded.order_id,
                commit_sha = excluded.commit_sha,
                status = 'candidate'
            WHERE releases.status = 'candidate'
            """,
            (
                product_id,
                mold.version,
                order.order_id,
                commit_sha,
            ),
        )

        directory = self.product_directory(
            product_id
        )

        self.write_json(
            directory
            / "molds"
            / f"{mold.version}.json",
            mold.model_dump(mode="json"),
        )

        return repository, commit_sha

    async def prepare_holdouts(
        self,
        order,
        mold,
    ):

        directory = (
            Path(self.settings.data_dir)
            / "holdouts"
            / self.safe_id(order.product_id)
            / self.safe_id(order.order_id)
        )

        directory.mkdir(
            parents=True,
            exist_ok=True,
            mode=0o700,
        )

        suite_path = directory / "suite.json"

        if suite_path.exists():

            suite = (
                VerificationSuite.model_validate_json(
                    suite_path.read_text(
                        encoding="utf-8"
                    )
                )
            )

            return suite, directory

        await self.status(
            order,
            "testing",
            "examining",
            "Generating independent checks",
        )

        route = self.router.route("examining")

        examiner = ExaminerAgent(
            llm=self.llm,
            model=route.model,
        )

        usage = TokenUsage()

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=order.product_id,
            stage=route.stage,
            harness=route.harness,
            model=route.model,
        ) as execution:

            try:

                suite = await examiner.generate(
                    mold=mold,
                    usage=usage,
                )

                self.write_json(
                    suite_path,
                    suite.model_dump(mode="json"),
                )

                suite_path.chmod(0o600)

            finally:
                self.record_usage(execution, usage)

        logger.info(
            "Holdout suite created: "
            "order=%s cases=%d",
            order.order_id,
            len(suite.cases),
        )

        return suite, directory

    async def verify_product(
        self,
        order,
        mold,
        repository,
        commit_sha,
        suite,
        directory,
        attempt=1,
    ):

        await self.status(
            order,
            "testing",
            "verification",
            f"Running independent checks: {attempt}",
        )

        runner = VerificationRunner(
            backend=self.backend
        )

        gate = ReleaseGate()

        manager = RepositoryManager(
            self.settings
        )

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=order.product_id,
            stage="verification",
            harness="deterministic-runner",
        ) as execution:

            execution.commit_sha = commit_sha

            actual_sha = await manager.git(
                repository.path,
                "rev-parse",
                "HEAD",
            )

            dirty = await manager.git(
                repository.path,
                "status",
                "--porcelain",
            )

            if actual_sha != commit_sha or dirty:
                raise RuntimeError(
                    "Candidate workspace changed"
                )

            await self.backend.prepare_verification(
                repository=repository,
                mold=mold,
                commit_sha=commit_sha,
            )

            report = await runner.run(
                repository=repository,
                mold=mold,
                suite=suite,
                commit_sha=commit_sha,
            )

            self.write_json(
                directory
                / f"report-{attempt}.json",
                report.model_dump(mode="json"),
            )

            gate.approve(
                mold=mold,
                suite=suite,
                report=report,
                commit_sha=commit_sha,
            )

            artifact = (
                self.backend.verification_artifact
            )

            # Ensure the tested artifact has not
            # changed before recording approval.
            self.backend.load_artifact(
                artifact_id=artifact.artifact_id,
                product_id=order.product_id,
                version=mold.version,
                commit_sha=commit_sha,
            )

            updated = await self.orders.db.execute(
                """
                UPDATE releases
                SET status = 'verified',
                    artifact_id = ?
                WHERE product_id = ?
                  AND version = ?
                  AND commit_sha = ?
                  AND status = 'candidate'
                """,
                (
                    artifact.artifact_id,
                    order.product_id,
                    mold.version,
                    commit_sha,
                ),
            )

            if updated != 1:
                raise RuntimeError(
                    "Verified release update failed"
                )

        return report

    async def verify_with_repairs(
        self,
        order,
        mold,
        repository,
        commit_sha,
        suite,
        holdout_directory,
    ):

        max_attempts = max(
            1,
            self.settings.max_build_attempts,
        )

        manager = RepositoryManager(
            self.settings
        )

        workspace = Workspace(
            repository.path
        )

        plan = (
            ImplementationPlan.model_validate_json(
                (
                    repository.path / "plan.json"
                ).read_text(encoding="utf-8")
            )
        )

        route = self.router.route("building")

        for attempt in range(
            1,
            max_attempts + 1,
        ):

            try:

                report = await self.verify_product(
                    order=order,
                    mold=mold,
                    repository=repository,
                    commit_sha=commit_sha,
                    suite=suite,
                    directory=holdout_directory,
                    attempt=attempt,
                )

                return commit_sha, report

            except ReleaseRejected:

                if attempt == max_attempts:

                    await self.orders.db.execute(
                        """
                        UPDATE releases
                        SET status = 'rejected'
                        WHERE product_id = ?
                          AND version = ?
                          AND status = 'candidate'
                        """,
                        (
                            order.product_id,
                            mold.version,
                        ),
                    )

                    raise

            report = (
                VerificationReport.model_validate_json(
                    (
                        holdout_directory
                        / f"report-{attempt}.json"
                    ).read_text(encoding="utf-8")
                )
            )

            failed_rules = sorted({
                rule_id
                for result in report.results
                if not result.passed
                for rule_id in result.rule_ids
            } | set(report.missing_rules))

            feedback = {
                "failed_rule_ids": failed_rules,
                "instruction": (
                    "Correct the underlying failed "
                    "business requirements."
                ),
            }

            await self.status(
                order,
                "building",
                "repair",
                f"Repairing candidate {attempt}",
            )

            builder = BuilderAgent(
                llm=self.llm,
                model=route.model,
                max_attempts=2,
            )

            usage = TokenUsage()

            async with self.ledger.record(
                order_id=order.order_id,
                product_id=order.product_id,
                stage="repair",
                harness=route.harness,
                model=route.model,
            ) as execution:

                try:

                    await builder.run(
                        mold=mold,
                        plan=plan,
                        workspace=workspace,
                        usage=usage,
                        repair_feedback=feedback,
                    )

                    commit_sha = (
                        await manager.commit_and_push(
                            repository,
                            run_id=order.run_id,
                            stage=(
                                f"repair candidate "
                                f"{attempt}"
                            ),
                        )
                    )

                    execution.commit_sha = commit_sha

                    updated = (
                        await self.orders.db.execute(
                            """
                            UPDATE releases
                            SET commit_sha = ?
                            WHERE product_id = ?
                              AND version = ?
                              AND status = 'candidate'
                            """,
                            (
                                commit_sha,
                                order.product_id,
                                mold.version,
                            ),
                        )
                    )

                    if updated != 1:
                        raise RuntimeError(
                            "Candidate update failed"
                        )

                finally:
                    self.record_usage(
                        execution,
                        usage,
                    )

        raise ReleaseRejected(
            "Verification attempts exhausted"
        )

    async def deploy_product(
        self,
        order,
        mold,
        repository,
        commit_sha,
        world,
    ):

        await self.status(
            order,
            "deploying",
            "deployment",
            "Starting verified application",
        )

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=order.product_id,
            stage="deployment",
            harness="process-deployment-backend",
        ) as execution:

            execution.commit_sha = commit_sha

            instance = await self.deployment.deploy(
                order=order,
                mold=mold,
                commit_sha=commit_sha,
            )

        async with self.ledger.record(
            order_id=order.order_id,
            product_id=order.product_id,
            stage="release",
            harness="factory-world-client",
        ) as execution:

            execution.commit_sha = commit_sha

            if order.kind == "new_product":

                result = await world.call(
                    "mark_build_complete",
                    {
                        "order_id": order.order_id,
                        "release": {
                            "product_id": (
                                order.product_id
                            ),
                            "version": mold.version,
                            "repo_url": (
                                repository.repo_url
                            ),
                            "commit_sha": commit_sha,
                            "notes": (
                                "Independent checks "
                                "passed; application "
                                "healthy"
                            ),
                        },
                    },
                )

            else:

                result = await world.call(
                    "report_change_live",
                    {
                        "order_id": order.order_id,
                        "version": mold.version,
                        "commit_sha": commit_sha,
                    },
                )

            if not isinstance(result, dict):

                raise RuntimeError(
                    "Unexpected release acknowledgement"
                )

            if (
                result.get("order_id") != order.order_id
                or result.get("version") != mold.version
            ):

                raise RuntimeError(
                    "Release acknowledgement mismatch"
                )

        await self.status(
            order,
            "live",
            "released",
            "Application is live",
            release=mold.version,
        )

        logger.info(
            "Release completed: "
            "product=%s version=%s port=%s",
            order.product_id,
            mold.version,
            instance.port,
        )

        return instance

    async def run(self):

        logger.info(
            "Pipeline worker started"
        )

        while True:

            order = await self.orders.next_order()

            try:

                await self.execute(order)

            except asyncio.CancelledError:
                raise

            except Exception as exc:

                logger.exception(
                    "Pipeline failed: order=%s",
                    order.order_id,
                )

                await self.orders.update_status(
                    order.order_id,
                    OrderStatusResponse(
                        state="failed",
                        note=(
                            "Pipeline failure: "
                            f"{type(exc).__name__}"
                        ),
                    ),
                )

    async def close(self):

        await self.backend.close()
