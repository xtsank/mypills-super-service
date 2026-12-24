#!/usr/bin/env python3
"""Check production Go files and print file-level Halstead metrics."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def run(args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def sources():
    result = []
    for path in sorted(Path('src').rglob('*.go')):
        if path.name.endswith('_test.go') or 'test_util' in path.parts:
            continue
        if 'Code generated' in path.read_text(encoding='utf-8')[:2048]:
            continue
        result.append(str(path))
    if not result:
        raise RuntimeError('No production Go files found')
    return result


def main():
    cyclo, halstead = sys.argv[1:]
    files = sources()
    print('Checking Go formatting', flush=True)
    unformatted = run(['gofmt', '-l', *files], capture_output=True).stdout
    if unformatted:
        raise RuntimeError('Files need gofmt:\n' + unformatted)
    print('Checking Go types and vet diagnostics', flush=True)
    for tag in ('lab6_cabinets', 'lab6_catalog', 'lab6_users'):
        package = json.loads(run(['go', 'list', '-json', '-tags=' + tag, './src/cmd/app'], capture_output=True).stdout)
        paths = [os.path.join(package['Dir'], f) for f in package.get('GoFiles', []) if os.path.relpath(os.path.join(package['Dir'], f)) in files]
        run(['go', 'vet', *paths])
    # go vet normally includes _test.go; package file lists keep this check in scope.
    packages = run(['go', 'list', '-json', './src/...'], capture_output=True).stdout
    decoder = json.JSONDecoder()
    while packages.strip():
        package, end = decoder.raw_decode(packages.lstrip())
        packages = packages.lstrip()[end:]
        if '/test_util' in package['ImportPath']:
            continue
        paths = [os.path.join(package['Dir'], f) for f in package.get('GoFiles', []) + package.get('CgoFiles', [])]
        paths = [p for p in paths if os.path.relpath(p) in files]
        if paths:
            run(['go', 'vet', *paths])
    print('Checking cyclomatic complexity (maximum 10)', flush=True)
    run([cyclo, *files])
    run([cyclo, '-over', '10', *files])
    print('Calculating Halstead metrics', flush=True)
    for path in files:
        content = Path(path).read_text(encoding='utf-8')
        match = re.search(r'^//go:build (lab6_\w+)$', content, re.MULTILINE)
        env = os.environ.copy()
        if match:
            env['GOFLAGS'] = (env.get('GOFLAGS', '') + ' -tags=' + match.group(1)).strip()
        result = run([halstead, '--json', path], capture_output=True, env=env)
        metrics = json.loads(result.stdout)['file']
        print(f"Halstead difficulty={metrics['difficulty']:.2f} volume={metrics['volume']:.2f} file={path}")
    print(f'Halstead: {len(files)} Go files analyzed')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f'Quality check failed: {error}', file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        sys.exit(1)
