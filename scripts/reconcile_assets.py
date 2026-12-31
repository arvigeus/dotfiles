"""Prepare declared assets for live publication and dry-run comparison."""

from pathlib import Path
import shutil

from reconcile import check_parents, fingerprint


def declared_assets(config, repo, *, home):
    """Yield a checkout source, destination and copy mode (None for links)."""
    for kind in ('files', 'symlinks'):
        for entry in config['extra'][kind]:
            if entry['target'].startswith('home/') != home:
                continue
            target = Path(entry['target'])
            if home:
                target = target.relative_to('home')
            elif not target.is_absolute():
                raise ValueError(f'Expected an absolute system path: {target}')
            if '..' in target.parts or not target.name:
                raise ValueError(f'Invalid asset: {entry}')
            mode = int(entry['mode'], 8) if kind == 'files' else None
            yield repo / entry['source'], target, mode


def prepare_asset(repo, source, prepared, mode):
    if not source.is_file() or not source.resolve().is_relative_to(repo):
        raise ValueError(f'Missing or external asset: {source}')
    if mode is None:
        prepared.symlink_to(source)
    else:
        shutil.copy2(source, prepared)
        prepared.chmod(mode)


def stage_home_assets(config, repo, staging):
    """Build the pre-hook home in a fresh directory."""
    staging.mkdir()
    for source, relative, mode in declared_assets(config, repo, home=True):
        prepared = staging / relative
        check_parents(prepared)
        prepared.parent.mkdir(parents=True, exist_ok=True)
        prepare_asset(repo, source, prepared, mode)


def home_differences(config, repo, home):
    """Compare preflighted assets without writing a temporary home."""
    for source, relative, mode in declared_assets(config, repo, home=True):
        target = home / relative
        check_parents(target)
        if mode is None:
            desired = {'link': str(source)}
        else:
            # copy2 follows source links and the manifest overrides the mode.
            desired = fingerprint(source.resolve(strict=True))
            if desired is None:
                raise ValueError(f'Missing source: {source}')
            desired['mode'] = mode
        if fingerprint(target) != desired:
            yield target


def system_assets(config, repo, staging):
    entries = []
    for source, target, mode in declared_assets(config, repo, home=False):
        prepared = staging / str(len(entries))
        prepare_asset(repo, source, prepared, mode)
        entries.append((prepared, target, 0, 0))
    return entries
