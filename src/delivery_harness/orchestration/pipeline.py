import asyncio
import hashlib
import json
import logging
from pathlib import Path

from delivery_harness.agents.discovery import (
    DiscoveryAgent,
)

from delivery_harness.agents.llm import (
    LLMClient,
    TokenUsage,
)

from delivery_harness.agents.mold_generator import (
    MoldGenerator,
)

from delivery_harness.communication.world_client import (
    WorldClient,
)

from delivery_harness.models.contract import (
    SubmitOrderRequest,
    OrderStatusResponse,
)

from delivery_harness.orchestration.order_manager import (
    OrderManager,
)

from delivery_harness.orchestration.stage_router import (
    StageRouter,
)

from delivery_harness.storage.ledger import (
    ExecutionLedger,
)

from delivery_harness.agents.planner import (
    PlannerAgent,
)

from delivery_harness.agents.builder import (
    BuilderAgent,
)

from delivery_harness.infrastructure.repository import (
    RepositoryManager,
)

from delivery_harness.infrastructure.sandbox import (
    Workspace,
)

from delivery_harness.agents.examiner import (
    ExaminerAgent,
)

from delivery_harness.models.verification import (
    VerificationSuite,
)

from delivery_harness.verification.runner import (
    VerificationRunner,
)

from delivery_harness.verification.gate import (
    ReleaseGate,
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

    @staticmethod
    def safe_id(value: str) -> str:

        return hashlib.sha256(
            value.encode()
        ).hexdigest()[:24]
    
    async def verify_product(
        self,
        order,
        mold,
        repository,
        commit_sha,
        suite,
        directory,
        backend,
        attempt=1,
    ):

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="testing",
                stage="verification",
                note="Running independent checks",
            ),
        )

        runner = VerificationRunner(
            backend=backend,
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

        await self.orders.db.execute(
            """
            UPDATE releases
            SET status = 'verified'
            WHERE product_id = ?
            AND version = ?
            AND commit_sha = ?
            AND status = 'candidate'
            """,
            (
                order.product_id,
                mold.version,
                commit_sha,
            ),
        )

        logger.info(
            "Release verified: "
            "product=%s version=%s commit=%s",
            order.product_id,
            mold.version,
            commit_sha,
        )

        return report
    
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

        # Never regenerate tests to make a failing
        # implementation pass.
        if suite_path.exists():

            suite = VerificationSuite.model_validate_json(
                suite_path.read_text(
                    encoding="utf-8"
                )
            )

            return suite, directory

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="testing",
                stage="examining",
                note="Generating independent checks",
            ),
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

        logger.info(
            "Holdout suite created: "
            "order=%s cases=%d",
            order.order_id,
            len(suite.cases),
        )

        return suite, directory
    
    async def build_product(
        self,
        order,
        mold,
    ):

        product_id = order.product_id

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="building",
                stage="repository",
                note="Preparing product repository",
            ),
        )

        base_commit = None

        if order.kind == "change":

            active_release = await self.orders.db.fetchone(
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

            if not active_release:
                raise RuntimeError(
                    "Active release not found"
                )

            base_commit = active_release["commit_sha"]

            if not base_commit:
                raise RuntimeError(
                    "Active release commit is missing"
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
                base_commit=base_commit,
            )

            self.write_json(
                repository.path / "mold.json",
                mold.model_dump(mode="json"),
            )

            ignore_file = (
                repository.path / ".gitignore"
            )

            ignore_file.write_text(
                ".env\n"
                ".venv/\n"
                "__pycache__/\n"
                "*.pyc\n"
                "*.db\n"
                "*.db-wal\n"
                "*.db-shm\n"
                ".pytest_cache/\n"
                "state/\n"
            )

            commit_sha = (
                await manager.commit_and_push(
                    repository,
                    run_id=order.run_id,
                    stage="record product mold",
                )
            )

            execution.commit_sha = commit_sha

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

        workspace = Workspace(repository.path)

        # Planning stage.

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="building",
                stage="planning",
                note="Generating implementation plan",
            ),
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

        # Implementation stage.

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="building",
                stage="implementation",
                note="Generating application code",
            ),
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

        logger.info(
            "Build candidate created: "
            "product=%s version=%s commit=%s",
            product_id,
            mold.version,
            commit_sha,
        )

        return repository, commit_sha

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

    async def execute(
        self,
        order: SubmitOrderRequest,
    ):

        product_id = order.product_id

        if not product_id:
            raise ValueError("Product ID is missing")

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

            if not product or not product["active_version"]:
                raise RuntimeError(
                    "No active release to change"
                )

            version = product["active_version"]

            previous_path = (
                directory
                / "molds"
                / f"{version}.json"
            )

            previous_mold = json.loads(
                previous_path.read_text(
                    encoding="utf-8"
                )
            )

        world = WorldClient(
            order.world,
            role="factory",
        )

        # Stage 1: Requirements discovery.

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="discovering",
                stage="discovery",
                note="Interviewing client employees",
            ),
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

        discovery_usage = TokenUsage()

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
                    usage=discovery_usage,
                    previous_mold=previous_mold,
                )

                self.write_json(
                    order_directory / "discovery.json",
                    discovery.model_dump(mode="json"),
                )

            finally:
                execution.input_tokens = (
                    discovery_usage.input_tokens
                    if discovery_usage.complete
                    else None
                )

                execution.output_tokens = (
                    discovery_usage.output_tokens
                    if discovery_usage.complete
                    else None
                )

        # Stage 2: Mold generation.

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="discovering",
                stage="mold",
                note="Generating product specification",
            ),
        )

        route = self.router.route("mold")

        generator = MoldGenerator(
            llm=self.llm,
            model=route.model,
        )

        mold_usage = TokenUsage()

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
                    usage=mold_usage,
                    previous_mold=previous_mold,
                )

                self.write_json(
                    order_directory / "mold.json",
                    mold.model_dump(mode="json"),
                )

            finally:
                execution.input_tokens = (
                    mold_usage.input_tokens
                    if mold_usage.complete
                    else None
                )

                execution.output_tokens = (
                    mold_usage.output_tokens
                    if mold_usage.complete
                    else None
                )

        logger.info(
            "Mold generated: product=%s version=%s rules=%d",
            product_id,
            mold.version,
            len(mold.business_rules),
        )

        repository, commit_sha = (
            await self.build_product(
                order,
                mold,
            )
        )

        suite, holdout_directory = (
        await self.prepare_holdouts(
                order,
                mold,
            )
        )

        await self.orders.update_status(
            order.order_id,
            OrderStatusResponse(
                state="testing",
                stage="holdouts_ready",
                note=(
                    "Application and independent checks "
                    "generated; execution backend pending"
                ),
            ),
        )


    async def run(self):

        logger.info("Pipeline worker started")

        while True:

            order = await self.orders.next_order()

            try:
                await self.execute(order)

            except asyncio.CancelledError:
                raise

            except Exception as exc:

                logger.error(
                    "Pipeline failed: order=%s error=%s",
                    order.order_id,
                    type(exc).__name__,
                )

                await self.orders.update_status(
                    order.order_id,
                    OrderStatusResponse(
                        state="failed",
                        note=(
                            f"Pipeline failure: "
                            f"{type(exc).__name__}"
                        ),
                    ),
                )
