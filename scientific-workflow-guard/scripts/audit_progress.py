"""Read-only check of required files and versioned review records (Python 3.9+)."""
import argparse
from graphlib import TopologicalSorter
import hashlib
import json
from pathlib import Path, PureWindowsPath
import sys


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate key: {key}')
        result[key] = value
    return result


def load(path):
    value = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_keys)
    if not isinstance(value, dict):
        raise ValueError(f'expected JSON object: {path.name}')
    return value


def text(value):
    return isinstance(value, str) and bool(value.strip())


def index_plan(plan):
    if not text(plan.get('task_id')) or not isinstance(plan.get('requirements'), list):
        raise ValueError('task_id and requirements are required')
    rows = {}
    for row in plan['requirements']:
        if not isinstance(row, dict) or not text(row.get('id')) or row['id'] in rows:
            raise ValueError('missing or duplicate requirement ID')
        name = row['id']
        if row.get('kind') not in ('programmatic', 'semantic', 'human') or not text(row.get('criterion')):
            raise ValueError(f'{name}: specify kind and criterion')
        for key in ('files', 'inputs', 'depends_on'):
            items = row.get(key, [])
            if not isinstance(items, list) or not all(map(text, items)) or (key == 'files' and not items):
                raise ValueError(f'{name}: invalid {key}')
        rows[name] = row
    if not rows:
        raise ValueError('empty requirements')
    return rows


def local_path(root, filename):
    portable = filename.replace('\\', '/')
    candidate = (root / portable).resolve()
    if (PureWindowsPath(filename).anchor or '..' in portable.split('/')
            or not candidate.is_relative_to(root)):
        raise ValueError(f'file outside task directory: {filename}')
    return candidate


def fingerprint(root, filename):
    candidate = local_path(root, filename)
    if not candidate.is_file() or not candidate.stat().st_size:
        return None
    digest = hashlib.sha256()
    with candidate.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1048576), b''):
            digest.update(chunk)
    return digest.hexdigest()


def assess(row, version, record):
    if record is None:
        return 'needs_review'
    if not isinstance(record, dict) or record.get('version') != version:
        return 'stale'
    if record.get('status') in ('blocked', 'failed'):
        return record['status']
    if record.get('status') != 'passed' or not all(text(record.get(k)) for k in ('details', 'evidence')):
        return 'needs_review'
    if row['kind'] == 'human' and not text(record.get('approval_ref')):
        return 'needs_approval'
    return 'recorded'


def original_goals(root, plan):
    if 'goals_file' not in plan:
        return {}
    if not text(plan['goals_file']):
        raise ValueError('goals_file must be a relative path')
    source = load(local_path(root, plan['goals_file']))
    if source.get('task_id') != plan['task_id']:
        raise ValueError('goal and plan task IDs differ')
    goals = source.get('goals')
    if not isinstance(goals, dict) or not goals or not all(text(k) and text(v) for k, v in goals.items()):
        raise ValueError('goals must map each required ID to its original acceptance condition')
    return goals


def audit(root, plan, reviews):
    rows = index_plan(plan)
    goals = original_goals(root, plan)
    missing_goals = {key: value for key, value in goals.items() if key not in rows}
    graph = {key: row.get('depends_on', []) for key, row in rows.items()}
    for key, deps in graph.items():
        unknown = set(deps) - rows.keys()
        if unknown:
            raise ValueError(f'{key}: unknown dependencies {sorted(unknown)}')
    results = {}
    for key in TopologicalSorter(graph).static_order():
        row = rows[key]
        files = {f: fingerprint(root, f) for f in row.get('inputs', []) + row['files']}
        missing = [f for f, digest in files.items() if digest is None]
        waiting = [dep for dep in graph[key] if results[dep]['state'] != 'recorded']
        if missing or waiting:
            results[key] = {'state': 'pending', 'missing_or_empty': missing, 'waiting_for': waiting}
            continue
        upstream = {dep: results[dep]['version'] for dep in graph[key]}
        payload = [plan['task_id'], row, files, upstream]
        if key in goals:
            payload.append(goals[key])
        version = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        results[key] = {'state': assess(row, version, reviews.get(key)), 'version': version}
    return {
        'task_id': plan['task_id'],
        'missing_goals': missing_goals,
        'checks': results,
        'ready_for_final_review': not missing_goals and all(
            result['state'] == 'recorded' for result in results.values()
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--reviews', type=Path, help='Existing JSON object keyed by requirement ID')
    args = parser.parse_args()
    try:
        result = audit(args.plan.resolve().parent, load(args.plan), load(args.reviews) if args.reviews else {})
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ready_for_final_review'] else 1


if __name__ == '__main__':
    sys.exit(main())
