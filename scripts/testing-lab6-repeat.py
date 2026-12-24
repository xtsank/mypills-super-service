#!/usr/bin/env python3
"""Короткие сопоставимые повторы трёх режимов ЛР №6."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MODES = {
    'base': ('off', 'info'),
    'trace': ('on', 'info'),
    'debug': ('off', 'debug'),
}
ORDERS = (
    ('base', 'trace', 'debug'),
    ('trace', 'debug', 'base'),
    ('debug', 'base', 'trace'),
    ('base', 'debug', 'trace'),
    ('trace', 'base', 'debug'),
)
WARMUP = 20
MEASURE = 70
GRACE = 20


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cycles', type=int, choices=range(1, len(ORDERS) + 1), default=5,
                        help='Число циклов (по умолчанию 5)')
    parser.add_argument('--normal', type=int, default=64, help='Число VU (по умолчанию 64)')
    parser.add_argument('--port', type=int, default=18440)
    args = parser.parse_args()
    if not 1 <= args.normal <= 512:
        parser.error('Число VU должно быть в диапазоне 1–512.')
    batch = datetime.now(timezone.utc).strftime('%Y%m%dt%H%M%Sz-') + uuid4().hex[:6]
    print(f'Пакет: {batch}; циклов: {args.cycles}, по 3 режима; {MEASURE} с измерения, '
          f'{WARMUP} с прогрева, до {GRACE} с завершения на прогон.\n'
          f'Расписание нагрузки не более {(WARMUP + MEASURE + GRACE) * args.cycles * 3} с; '
          'подготовка и экспорт требуют дополнительного времени.', flush=True)
    try:
        for cycle, order in enumerate(ORDERS[:args.cycles], 1):
            cycle_series = f'{batch}-c{cycle:02d}'
            for mode in order:
                tracing, log_level = MODES[mode]
                short_id = f'rep-{batch}-c{cycle:02d}-{mode}'
                run_id = 'lab6-' + short_id
                print(f'\nЦикл {cycle}/{args.cycles}, режим {mode}, RUN={run_id}', flush=True)
                subprocess.run([sys.executable, str(ROOT / 'scripts/lab4-run.py'), 'run',
                    '--lab6', '--profile', 'steady', '--normal', str(args.normal),
                    '--tracing', tracing, '--log-level', log_level,
                    '--measure-seconds', str(MEASURE), '--warmup-seconds', str(WARMUP),
                    '--grace-seconds', str(GRACE), '--port', str(args.port),
                    '--series', cycle_series, '--batch', batch, '--cycle', str(cycle),
                    '--run', short_id], cwd=ROOT, check=True)
                out = ROOT / 'benchmark-results/lab6' / run_id
                meta = json.loads((out / 'run.json').read_text())
                summary = json.loads((out / 'summary.json').read_text())
                issues = summary.get('quality', {}).get('issues', [])
                errors = summary.get('counts', {}).get('unexpected_error', 0)
                phase = next((p for p in summary.get('phases', []) if p.get('name') == 'measure'), {})
                resources = phase.get('resources', {}).get('app', {})
                missing = [key for key in ('cpu_percent', 'ram_bytes', 'rss_bytes', 'cache_bytes')
                           if not resources.get(key, {}).get('count')]
                if meta.get('status') != 'completed' or issues or errors:
                    raise RuntimeError(f'{run_id}: прогон не прошёл контроль качества; '
                                       f'ошибки запросов={errors}, проблемы={issues}.')
                if missing:
                    raise RuntimeError(f'{run_id}: отсутствуют измерения {", ".join(missing)}.')
    finally:
        # Preserve already completed runs and refresh their links even after failure.
        subprocess.run(['make', 'monitoring-up'], cwd=ROOT, check=False)
    print(f'\nПакет завершён: {batch}. Исходные повторы сохранены отдельно.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f'Серия остановлена: {error}', file=sys.stderr)
        sys.exit(1)
