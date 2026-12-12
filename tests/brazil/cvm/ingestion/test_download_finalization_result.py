"""Finalization results can never report success together with a failure."""

import pytest

from globaldatafinance.brazil.cvm.ingestion.download_finalization import (
    DownloadFinalizationResultCVM,
)
from globaldatafinance.brazil.cvm.ingestion.models import (
    DownloadFailureCVM,
    FailureKind,
)

pytestmark = pytest.mark.unit


def test_success_has_no_failure_and_failure_has_its_cause() -> None:
    failure = DownloadFailureCVM(kind=FailureKind.LOCAL, message='disk')

    assert DownloadFinalizationResultCVM(succeeded=True).failure is None
    assert (
        DownloadFinalizationResultCVM(succeeded=False, failure=failure).failure
        is failure
    )


@pytest.mark.parametrize('succeeded', [True, False])
def test_contradictory_finalization_results_are_rejected(
    succeeded: bool,
) -> None:
    failure = (
        DownloadFailureCVM(kind=FailureKind.LOCAL, message='disk')
        if succeeded
        else None
    )

    with pytest.raises(ValueError, match='exactly when it fails'):
        DownloadFinalizationResultCVM(succeeded=succeeded, failure=failure)
