from delivery_harness.models.mold import (
    ProductMold,
)

from delivery_harness.models.verification import (
    VerificationReport,
    VerificationSuite,
)

from delivery_harness.verification.runner import (
    suite_digest,
)


class ReleaseRejected(RuntimeError):
    pass


class ReleaseGate:

    def approve(
        self,
        mold: ProductMold,
        suite: VerificationSuite,
        report: VerificationReport,
        commit_sha: str,
    ) -> None:

        if report.product_id != mold.product_id:
            raise ReleaseRejected(
                "Product identity mismatch"
            )

        if report.version != mold.version:
            raise ReleaseRejected(
                "Version mismatch"
            )

        if report.commit_sha != commit_sha:
            raise ReleaseRejected(
                "Unverified commit"
            )

        if report.suite_digest != suite_digest(suite):
            raise ReleaseRejected(
                "Verification suite mismatch"
            )

        if not report.passed:
            raise ReleaseRejected(
                "Verification failed"
            )

        required_rules = {
            rule.id
            for rule in mold.business_rules
        }

        covered_rules = set()

        expected_trials = {
            (case.id, trial)
            for case in suite.cases
            for trial in range(
                1,
                3 if case.money_moving else 2,
            )
        }

        actual_trials = [
            (
                result.case_id,
                result.trial,
            )
            for result in report.results
        ]

        if len(actual_trials) != len(
            set(actual_trials)
        ):
            raise ReleaseRejected(
                "Duplicate verification records"
            )

        if set(actual_trials) != expected_trials:
            raise ReleaseRejected(
                "Missing or unexpected trials"
            )

        cases = {
            case.id: case
            for case in suite.cases
        }

        for result in report.results:

            case = cases[result.case_id]

            if set(result.rule_ids) != set(
                case.rule_ids
            ):
                raise ReleaseRejected(
                    "Rule coverage mismatch"
                )

            if not result.passed or result.errors:
                raise ReleaseRejected(
                    "Verification case failed"
                )

            covered_rules.update(
                result.rule_ids
            )

        if not required_rules.issubset(
            covered_rules
        ):
            raise ReleaseRejected(
                "Incomplete rule coverage"
            )
