import hashlib
import logging

from pathlib import Path

from delivery_harness.storage.database import Database


logger = logging.getLogger(__name__)


class DeploymentManager:

    def __init__(
        self,
        settings,
        database: Database,
        backend,
    ):

        self.settings = settings
        self.db = database
        self.backend = backend

    def state_directory(
        self,
        product_id: str,
    ) -> Path:

        suffix = hashlib.sha256(
            product_id.encode()
        ).hexdigest()[:24]

        return (
            Path(self.settings.data_dir)
            / "product-state"
            / suffix
        )

    async def deploy(
        self,
        order,
        mold,
        commit_sha: str,
    ):

        release = await self.db.fetchone(
            """
            SELECT *
            FROM releases
            WHERE product_id = ?
              AND version = ?
              AND commit_sha = ?
              AND status = 'verified'
            """,
            (
                order.product_id,
                mold.version,
                commit_sha,
            ),
        )

        if not release:
            raise RuntimeError(
                "Release has not passed verification"
            )

        if not release["artifact_id"]:
            raise RuntimeError(
                "Verified artifact missing"
            )

        artifact = self.backend.load_artifact(
            artifact_id=release["artifact_id"],
            product_id=order.product_id,
            version=mold.version,
            commit_sha=commit_sha,
        )

        instance = await self.backend.start(
            artifact=artifact,
            world_url=order.world.mcp_url,
            world_token=(
                order.world.app_token
                .get_secret_value()
            ),
            state_directory=self.state_directory(
                order.product_id
            ),
        )

        try:

            await self.backend.wait_healthy(
                instance
            )

            async with self.db.transaction() as conn:

                await conn.execute(
                    """
                    UPDATE releases
                    SET status = 'draining'
                    WHERE product_id = ?
                      AND status = 'live'
                    """,
                    (order.product_id,),
                )

                cursor = await conn.execute(
                    """
                    UPDATE releases
                    SET status = 'live',
                        instance_id = ?,
                        internal_url = ?
                    WHERE product_id = ?
                      AND version = ?
                      AND commit_sha = ?
                      AND status = 'verified'
                    """,
                    (
                        instance.instance_id,
                        instance.internal_url,
                        order.product_id,
                        mold.version,
                        commit_sha,
                    ),
                )

                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "Release activation failed"
                    )

                cursor = await conn.execute(
                    """
                    UPDATE products
                    SET active_version = ?
                    WHERE product_id = ?
                    """,
                    (
                        mold.version,
                        order.product_id,
                    ),
                )

                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "Product registration missing"
                    )

        except BaseException:

            await self.backend.stop(instance)

            raise

        logger.info(
            "Product activated: "
            "product=%s version=%s pid=%s port=%s",
            order.product_id,
            mold.version,
            instance.pid,
            instance.port,
        )

        return instance
