#!/usr/bin/env python3
"""Run the full testing lab 6 series, sequentially, with explicitly chosen load levels."""
import argparse
import subprocess
import sys
from datetime import datetime, timezone
from uuid import uuid4
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--normal', type=int, required=True)
parser.add_argument('--stress', type=int, required=True)
parser.add_argument('--steps', required=True, help='Comma-separated ramp VU levels')
parser.add_argument('--port', type=int, default=18440)
args = parser.parse_args()
if args.normal < 1 or args.stress <= args.normal or args.stress > 512:
    parser.error('Require 1 <= normal < stress <= 512')
try:
    steps = [int(value) for value in args.steps.split(',')]
except ValueError:
    parser.error('Steps must be comma-separated integers')
if not steps or any(n < 1 or n > 512 for n in steps) or steps != sorted(set(steps)):
    parser.error('Steps must be unique ascending integers in 1..512')
series = datetime.now(timezone.utc).strftime('%Y%m%dt%H%M%Sz-') + uuid4().hex[:6]
print(f'Серия: {series}', flush=True)
for mode, trace, level in [('baseline', 'off', 'info'), ('tracing', 'on', 'info'), ('debug', 'off', 'debug')]:
    for profile in ('ramp', 'stress', 'steady', 'steady-errors10', 'steady-errors20'):
        command = [sys.executable, str(ROOT / 'scripts/lab4-run.py'), 'run', '--lab6',
                   '--profile', profile, '--tracing', trace, '--log-level', level, '--port', str(args.port), '--series', series]
        if profile == 'ramp':
            command += ['--steps', args.steps]
        else:
            command += ['--normal', str(args.normal)]
            if profile == 'stress':
                command += ['--stress', str(args.stress)]
        print(f'\nРежим {mode}; профиль {profile}', flush=True)
        subprocess.run(command, cwd=ROOT, check=True)

subprocess.run(['make', 'monitoring-up'], cwd=ROOT, check=True)
