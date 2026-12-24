#!/bin/sh
set -eu

repo_root=$(git rev-parse --show-toplevel)
effective_path=$(git -C "$repo_root" config --get core.hooksPath || true)
git_dir=$(git -C "$repo_root" rev-parse --absolute-git-dir)
default_hook="$git_dir/hooks/pre-commit"

if [ -n "$effective_path" ] && [ "$effective_path" != ".githooks" ]; then
    printf 'Refusing to replace effective core.hooksPath=%s\n' "$effective_path" >&2
    printf '%s\n' 'Configure hook chaining manually, or unset it before running make install-hooks.' >&2
    exit 1
fi

if [ -z "$effective_path" ] && [ -e "$default_hook" ]; then
    printf 'Refusing to bypass existing Git hook: %s\n' "$default_hook" >&2
    printf '%s\n' 'Chain it with .githooks/pre-commit manually, then set core.hooksPath to .githooks.' >&2
    exit 1
fi

if [ ! -x "$repo_root/.githooks/pre-commit" ]; then
    printf '%s\n' 'The repository pre-commit hook is missing or not executable.' >&2
    exit 1
fi

git -C "$repo_root" config --local core.hooksPath .githooks
printf '%s\n' 'Installed repository hooks for this checkout.'
