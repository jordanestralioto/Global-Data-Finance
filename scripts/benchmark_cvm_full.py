"""Run the opt-in, live CVM download and extraction benchmark."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pyarrow.parquet as pq

from globaldatafinance import FundamentalStocksDataCVM
from scripts.benchmark_support import RssSampler

BASELINE_SECONDS = 906.85
BASELINE_RSS_MIB = 333.91


def main(output_dir: Path) -> int:
    """Measure the full archive history of each supported CVM document."""
    if (
        not output_dir.is_dir()
        or output_dir.is_symlink()
        or any(output_dir.iterdir())
    ):
        sys.stdout.write('Output directory must exist and be empty\n')
        return 2
    client = FundamentalStocksDataCVM()

    sys.stdout.write(
        'Downloading and extracting the full history of each CVM document\n'
    )
    sys.stdout.write(f'Output directory: {output_dir.resolve()}\n')
    sampler = RssSampler()
    sampler.start()
    started = time.perf_counter()
    try:
        result = client.download(
            destination_path=str(output_dir),
            automatic_extractor=True,
        )
    finally:
        sampler.stop()

    elapsed_seconds = time.perf_counter() - started
    parquet_files = list(output_dir.rglob('*.parquet'))
    total_rows = sum(
        pq.ParquetFile(path).metadata.num_rows for path in parquet_files
    )
    total_bytes = sum(path.stat().st_size for path in parquet_files)
    peak_rss_mib = sampler.parent_peak_bytes / (1024 * 1024)

    sys.stdout.write(f'Elapsed time: {elapsed_seconds:.2f} s\n')
    sys.stdout.write(f'Peak parent RSS: {peak_rss_mib:.2f} MiB\n')
    sys.stdout.write(f'Successful ZIPs: {result.success_count_downloads}\n')
    sys.stdout.write(f'Parquet files: {len(parquet_files)}\n')
    sys.stdout.write(f'Rows extracted: {total_rows:,}\n')
    sys.stdout.write(f'Parquet size: {total_bytes / (1024 * 1024):.2f} MiB\n')
    sys.stdout.write(f'Failed downloads: {result.error_count_downloads}\n')
    sys.stdout.write(
        f'Historical 2010-2026 baseline: {BASELINE_SECONDS:.2f} s, '
        f'{BASELINE_RSS_MIB:.2f} MiB peak RSS\n'
    )
    for document_key, error in result.failed_downloads.items():
        sys.stdout.write(f'  {document_key}: {error}\n')
    return 1 if result.error_count_downloads else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    raise SystemExit(main(parser.parse_args().output_dir))
