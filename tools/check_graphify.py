"""Verify a portable OSEK source handoff using only Python's standard library."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath

# Check shipped code and UI sources even if a stale index omitted an entire file.
ROOT_INPUTS = ('AGENTS.md', 'PROJECT_STATE.md', 'README.md', 'ИЗМЕНЕНИЯ.md',
               'OSEK-notebook.md', 'run.py', 'requirements.txt', 'web/version.txt')
SOURCE_DIRS = ('sdo_reborn', 'rust/src', 'web', 'tools', 'server', 'tests', 'docs', 'diagnostics')
SOURCE_EXTS = {'.py', '.rs', '.js', '.css', '.html', '.sh', '.ps1', '.md'}
EXCLUDED = {'__pycache__', '.venv', 'node_modules', 'target', 'dist', 'build', 'graphify-out'}


def project_file(root: Path, value: str) -> Path:
    rel = PurePosixPath(value)
    if not value or rel.is_absolute() or PureWindowsPath(value).drive or '..' in rel.parts or '\\' in value:
        raise ValueError(f'not a portable project-relative path: {value!r}')
    p = root.joinpath(*rel.parts)
    if not p.resolve().is_relative_to(root) or not p.is_file():
        raise ValueError(f'missing/outside source: {value}')
    return p


def verify(root: Path) -> tuple[int, int, int]:
    root = root.resolve()
    out = root / 'graphify-out'
    graph = json.loads((out / 'graph.json').read_text(encoding='utf-8'))
    manifest = json.loads((out / 'manifest.json').read_text(encoding='utf-8'))
    if not (out / 'GRAPH_REPORT.md').read_text(encoding='utf-8').strip():
        raise ValueError('missing GRAPH_REPORT.md')
    nodes = graph['nodes']
    edges = graph.get('links', graph.get('edges'))
    if not nodes or not edges or not manifest:
        raise ValueError('empty graph or manifest')
    ids = {n['id'] for n in nodes}
    if len(ids) != len(nodes) or any(e['source'] not in ids or e['target'] not in ids for e in edges):
        raise ValueError('duplicate nodes or dangling edges')
    seen = {n['source_file'] for n in nodes if n.get('source_file')}
    for path in seen:
        project_file(root, path)
    required = set(ROOT_INPUTS)
    for folder in SOURCE_DIRS:
        for p in (root / folder).rglob('*'):
            if p.suffix.lower() in SOURCE_EXTS and not set(p.relative_to(root).parts).intersection(EXCLUDED) and p.is_file():
                required.add(p.relative_to(root).as_posix())
    missing = required.difference(manifest)
    if missing:
        raise ValueError('inputs missing from graph manifest: ' + ', '.join(sorted(missing)))
    # Graphify's own per-file MD5 is a freshness marker, NOT a signing check.
    for name, row in manifest.items():
        p = project_file(root, name)
        fingerprint = hashlib.md5(p.read_bytes(), usedforsecurity=False).hexdigest()
        if row.get('ast_hash') != fingerprint and row.get('semantic_hash') != fingerprint:
            raise ValueError(f'stale manifest entry: {name}')
    for name in ('web/app.js', 'sdo_reborn/curriculum.py', 'sdo_reborn/sections.py', 'PROJECT_STATE.md'):
        if name not in seen:
            raise ValueError(f'no indexed symbols/headings for {name}')
    return len(nodes), len(edges), len(manifest)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    args = cli.parse_args()
    try:
        nodes, edges, files = verify(args.root)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        cli.exit(1, f'Graphify check failed: {exc}\n')
    print(f'Graphify OK: {nodes} nodes, {edges} edges, {files} verified inputs.')


if __name__ == '__main__':
    main()
