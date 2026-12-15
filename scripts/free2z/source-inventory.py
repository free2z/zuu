#!/usr/bin/env python3
"""Check Free2Z's source census and the human triage recorded against it.

The census (file list, kinds, sha256, AST facts, counts) is derived from the
checkout every time this runs and is never committed: committing it made every
pull request conflict and let a stale count land on main. Only human decisions
are committed, in source-triage.json, one record per triaged file, pinned to the
sha256/kind/subsystem that was reviewed. Every other in-scope file is implicitly
`work-remaining`/`unreviewed-source`.
"""
import argparse
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / 'docs/free2z/modernization/source-triage.json'
# The former committed census. It must not come back via a stale branch.
LEGACY = ROOT / 'docs/free2z/modernization/source-inventory.json'
SCOPE = ROOT / 'scripts/free2z/source-inventory-scope.json'
DEFAULT_TRIAGE = {'owner': 'free2z', 'disposition': 'work-remaining', 'evidence': 'unreviewed-source', 'issue': ''}
RECORD_FIELDS = {'sha256', 'kind', 'subsystem', 'triage'}
FIX = 'python3 scripts/free2z/source-inventory.py --write'


def validate_scope(scope):
    if set(scope) != {'version', 'roots', 'excluded_extensions', 'excluded_names'} or scope['version'] != 1:
        raise ValueError('invalid scope manifest')
    expected = {'django', 'svelte', 'react', 'docs'}
    if set(scope['roots']) != expected or any(not isinstance(v, str) or not v or v.startswith('/') or '..' in Path(v).parts for v in scope['roots'].values()):
        raise ValueError('invalid owned roots')
    if len(set(scope['roots'].values())) != len(expected) or any(not isinstance(v, list) or not all(isinstance(x, str) and x for x in v) for v in (scope['excluded_extensions'], scope['excluded_names'])):
        raise ValueError('invalid exclusions')


def classify(path, scope):
    parts = Path(path).parts
    p = Path(path)
    for name, root in scope['roots'].items():
        if path.startswith(root + '/'):
            break
    else:
        return None, None
    if any(x in parts for x in ('tests', '__tests__', 'migrations', '__pycache__')) or re.search(r'\.(test|spec)\.', p.name):
        return None, 'tests-or-migrations'
    if name == 'django' and 'templates' in parts:
        kind = 'django-template'
    elif name == 'django' and p.suffix == '.py':
        kind = 'django-python'
    elif name == 'svelte' and p.suffix in ('.svelte', '.ts', '.js'):
        kind = 'svelte-route-source' if '/routes/' in path else 'svelte-source'
    elif name == 'react' and p.suffix in ('.tsx', '.ts', '.jsx', '.js'):
        kind = 'classic-react-source'
    elif name == 'docs' and p.suffix in ('.md', '.mdx', '.html', '.svelte', '.tsx', '.jsx'):
        kind = 'public-documentation'
    elif p.suffix in scope['excluded_extensions'] or p.name in scope['excluded_names']:
        return None, 'non-inventory-asset'
    else:
        raise ValueError(f'unclassified file in {name} root: {path}')
    subsystem = parts[4] if name == 'django' and len(parts) > 4 and parts[3] == 'apps' else {'django': 'django-core', 'svelte': 'svelte', 'react': 'classic-react', 'docs': 'documentation'}[name]
    return {'path': path, 'subsystem': subsystem, 'kind': kind}, None


def facts(path, kind, content):
    result = []
    if kind == 'django-python':
        tree = ast.parse(content, filename=path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                bases = [ast.unparse(x) for x in getattr(node, 'bases', [])]
                decorators = [ast.unparse(x) for x in node.decorator_list]
                if any(re.search(r'(Model|ViewSet|APIView|View|Task)$', x) for x in bases) or any(re.search(r'(^|\.)(shared_task|task)(\(|$)', x) for x in decorators):
                    result.append({'type': 'declaration', 'name': node.name, 'line': node.lineno})
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                if name in ('path', 're_path', 'url', 'include') or name.endswith('.register'):
                    result.append({'type': 'registration', 'name': name, 'line': node.lineno})
    elif kind == 'svelte-route-source':
        result.append({'type': 'route-file', 'name': Path(path).name, 'line': 1})
    elif kind in ('svelte-source', 'classic-react-source') and Path(path).suffix in ('.svelte', '.tsx', '.jsx'):
        result.append({'type': 'component-candidate', 'name': Path(path).name, 'line': 1})
    return sorted(result, key=lambda x: (x['line'], x['type'], x['name']))


def validate_triage(t):
    if set(t) != {'owner', 'disposition', 'evidence', 'issue'} or not isinstance(t['owner'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._-]*', t['owner']):
        raise ValueError('invalid triage fields or owner')
    combinations = {'work-remaining': {'unreviewed-source', 'source-only', 'runtime', 'not-verifiable'}, 'reviewed': {'source-only', 'runtime'}, 'accepted-downstream': {'unreviewed-source', 'source-only', 'runtime', 'not-verifiable'}}
    if t['disposition'] not in combinations or t['evidence'] not in combinations[t['disposition']]:
        raise ValueError('invalid disposition/evidence')
    if not isinstance(t['issue'], str) or (t['issue'] and not re.fullmatch(r'https://github\.com/free2z/zuu/issues/[1-9][0-9]*', t['issue'])) or (t['disposition'] == 'accepted-downstream' and not t['issue']):
        raise ValueError('invalid downstream issue link')


def scan(root, paths, scope):
    """Derive the census from source. Nothing here is committed."""
    validate_scope(scope)
    rows, census = [], Counter()
    root_resolved = root.resolve()
    for path in sorted(set(paths)):
        raw = Path(path)
        # git paths are relative, but scan() also accepts explicit paths.
        # An absolute path or a ".." segment would make `root / path` leave
        # this worktree; never read or hash that target.
        if raw.is_absolute() or '..' in raw.parts:
            raise ValueError(f'path escapes repository: {path}')
        row, excluded = classify(path, scope)
        if row is None and excluded is None:
            continue
        target = root / path
        if target.is_symlink() or any(p.is_symlink() for p in target.parents if p != root and root in p.parents):
            raise ValueError(f'symlink in owned scope: {path}')
        resolved = target.resolve()
        if resolved != root_resolved and root_resolved not in resolved.parents:
            raise ValueError(f'path escapes repository: {path}')
        if excluded:
            census[excluded] += 1
            continue
        content = target.read_bytes()
        row['sha256'] = hashlib.sha256(content).hexdigest()
        row['facts'] = facts(path, row['kind'], content)
        rows.append(row)
        census[row['kind']] += 1
    return rows, dict(sorted(census.items()))


def load_ledger(data):
    """Validate the committed triage ledger; return {path: record}."""
    if not isinstance(data, dict) or set(data) != {'version', 'reviewed'} or data['version'] != 1 or not isinstance(data['reviewed'], dict):
        raise ValueError('invalid triage ledger: expected {"version": 1, "reviewed": {path: record}}')
    for path, record in data['reviewed'].items():
        if not isinstance(record, dict) or set(record) != RECORD_FIELDS:
            raise ValueError(f'invalid triage record fields: {path}')
        if not isinstance(record['sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', record['sha256']):
            raise ValueError(f'invalid triage record sha256: {path}')
        if not isinstance(record['triage'], dict):
            raise ValueError(f'invalid triage fields: {path}')
        try:
            validate_triage(record['triage'])
        except ValueError as exc:
            raise ValueError(f'{exc}: {path}') from None
        if record['triage'] == DEFAULT_TRIAGE:
            raise ValueError(f'redundant triage record (default triage is implicit; remove it): {path}')
    return data['reviewed']


def render_ledger(reviewed):
    return json.dumps({'version': 1, 'reviewed': reviewed}, indent=2, sort_keys=True, ensure_ascii=False) + '\n'


def reconcile(rows, reviewed):
    """Apply ledger triage to derived rows. Return (rows, current, stale).

    A record is current only while its file is still inventoried with the same
    sha256, kind and subsystem; otherwise it is stale and the file counts as
    unreviewed, exactly as a changed source reset triage before.
    """
    by_path = {row['path']: row for row in rows}
    current, stale = {}, []
    for path, record in sorted(reviewed.items()):
        row = by_path.get(path)
        if row is None:
            stale.append((path, 'no longer an inventoried source file'))
        elif (record['sha256'], record['kind'], record['subsystem']) != (row['sha256'], row['kind'], row['subsystem']):
            stale.append((path, 'source or classification changed since triage was recorded'))
        else:
            current[path] = record
    out = [{**row, 'triage': dict(current[row['path']]['triage']) if row['path'] in current else dict(DEFAULT_TRIAGE)} for row in rows]
    return out, current, stale


def inventory(root, paths, scope, reviewed):
    """The full derived inventory document (the former committed format)."""
    rows, census = scan(root, paths, scope)
    rows, _, stale = reconcile(rows, reviewed)
    return {'version': 2, 'granularity': 'source-file', 'census': census, 'rows': rows}, stale


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--write', action='store_true', help='normalize the triage ledger and drop stale records (their files revert to unreviewed)')
    parser.add_argument('--emit', metavar='PATH', help="write the full derived inventory JSON to PATH ('-' for stdout)")
    parser.add_argument('--set', metavar='SOURCE', help='record triage for one inventoried source file at its current sha256 (the default triage clears its record)')
    parser.add_argument('--owner')
    parser.add_argument('--disposition')
    parser.add_argument('--evidence')
    parser.add_argument('--issue', default='')
    args = parser.parse_args()
    triage_args = (args.owner, args.disposition, args.evidence)
    if args.set and None in triage_args or not args.set and (any(x is not None for x in triage_args) or args.issue):
        parser.error('--set requires --owner, --disposition and --evidence (and optionally --issue); they are only valid with --set')
    if args.emit and (args.set or args.write):
        parser.error('--emit only reports; it cannot be combined with --set or --write')
    if args.emit and args.emit != '-' and Path(args.emit).resolve() in (LEDGER.resolve(), LEGACY.resolve()):
        parser.error(f'--emit must not overwrite {LEDGER.relative_to(ROOT)} or {LEGACY.relative_to(ROOT)}')
    try:
        if LEGACY.exists() or LEGACY.is_symlink():
            print(f'inventory error: {LEGACY.relative_to(ROOT)} is no longer committed; the census is derived at check time. '
                  f'Delete it (git rm {LEGACY.relative_to(ROOT)}) and keep any non-default triage in {LEDGER.relative_to(ROOT)}.', file=sys.stderr)
            return 1
        scope = json.loads(SCOPE.read_text())
        if LEDGER.exists():
            text = LEDGER.read_text()
            reviewed = load_ledger(json.loads(text))
        elif args.write or args.set:
            text, reviewed = None, {}
        else:
            print(f'inventory error: missing {LEDGER.relative_to(ROOT)}; run {FIX}', file=sys.stderr)
            return 1
        paths = subprocess.check_output(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=ROOT).decode().split('\0')
        paths = [p for p in paths if p and ((ROOT / p).exists() or (ROOT / p).is_symlink())]
        rows, census = scan(ROOT, paths, scope)
        rows, current, stale = reconcile(rows, reviewed)
        report = sys.stdout
        if args.emit:
            # Report only: the verdict below still decides the exit status.
            data = json.dumps({'version': 2, 'granularity': 'source-file', 'census': census, 'rows': rows}, indent=2, ensure_ascii=False) + '\n'
            if args.emit == '-':
                sys.stdout.write(data)
                report = sys.stderr
            else:
                Path(args.emit).write_text(data)
        if args.set:
            row = next((r for r in rows if r['path'] == args.set), None)
            if row is None:
                raise ValueError(f'not an inventoried source file: {args.set}')
            triage = {'owner': args.owner, 'disposition': args.disposition, 'evidence': args.evidence, 'issue': args.issue}
            validate_triage(triage)
            # Touch only this file's record. Other stale records stay and keep
            # failing the check until each is re-recorded or reset by --write.
            records = {k: v for k, v in reviewed.items() if k != args.set}
            if triage != DEFAULT_TRIAGE:  # the default clears the record
                records[args.set] = {'sha256': row['sha256'], 'kind': row['kind'], 'subsystem': row['subsystem'], 'triage': triage}
            rendered = render_ledger(records)
            if rendered != text:
                LEDGER.write_text(rendered)
                print(f'wrote {LEDGER.relative_to(ROOT)}')
            return 0
        if args.write:
            for path, reason in stale:
                print(f'reset to unreviewed: {path} ({reason})')
            rendered = render_ledger(current)
            if rendered != text:
                LEDGER.write_text(rendered)
                print(f'wrote {LEDGER.relative_to(ROOT)}')
            return 0
        problems = [f'{path}: {reason}' for path, reason in stale]
        if text != render_ledger(reviewed):
            problems.append(f'{LEDGER.relative_to(ROOT)} is not in canonical form')
        if problems:
            print('Free2Z source triage ledger is out of date:', file=sys.stderr)
            for problem in problems:
                print(f'  - {problem}', file=sys.stderr)
            print(f'Re-review a changed file and re-record it with --set, or run `{FIX}` to reset stale records to unreviewed.', file=sys.stderr)
            return 1
        summary = ', '.join(f'{k}={v}' for k, v in census.items())
        print(f'Free2Z source inventory: {len(rows)} source files ({summary}); {len(current)} triage records current', file=report)
    except (ValueError, KeyError, SyntaxError, OSError, subprocess.CalledProcessError) as exc:
        print(f'inventory error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
