"""Private evidence of the GETs actually sent; never serialize a replay snapshot as a report."""

from hashlib import sha256

from apps.test_mgmt.factory_samples import SENSITIVE, canonical, safe_value

MAX_REQUEST_BYTES = 64 * 1024


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def secret_reference(value):
    if isinstance(value, dict):
        return any(secret_reference(v) for v in value.values())
    if isinstance(value, list):
        return any(secret_reference(v) for v in value)
    return isinstance(value, str) and value.startswith('{{') and value.endswith('}}') and SENSITIVE.search(value[2:-2])


def read_input(row, url, query, expected, *, headers=None, grant_url=None):
    # Unsupported/credential-bearing bindings may still be valid for the original API test.
    # Do not persist them or silently replace them with an empty request for performance testing.
    try:
        if (not isinstance(query, dict) or not isinstance(headers or {}, dict)
                or any(key.lower() not in {'accept', 'content-type', 'x-test-case'} for key in headers or {})
                or type(expected) is not int or not (200 <= expected < 300 or 400 <= expected <= 599)):
            return None
        bound = safe_value({'query': query, 'headers': headers or {}})
        if len(canonical(bound).encode()) > MAX_REQUEST_BYTES:
            return None
        return {**bound, 'method': 'GET', 'row': row, 'url': url, 'grant_url': grant_url or url, 'expected': expected}
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None


def sample_evidence(rows, identifiers):
    return {**identifiers, 'row_count': len(rows), 'row_ids': [r['row_id'] for r in rows],
            'digest': digest([[r['row_id'], r['values']] for r in rows])}


def freeze(project_id, env_id, base_url, source, sample, costs, reads):
    payload = {'project_id': project_id, 'environment_id': env_id, 'base_url': base_url, 'source': source,
               'sample': sample, 'costs': costs, 'reads': reads}
    return {'format': 1, **payload, 'digest': digest(payload)}


def manual_snapshot(project, collection, env, results, reads, *, sample):
    if not reads or None in reads or not results or any(r['outcome'] != 'passed' or r['passed'] is not True for r in results):
        return None
    try:
        return freeze(project.pk, env.pk, env.base_url, {'collection_id': collection.pk}, sample,
                      {'prepare': 0, 'api': len(results), 'health': 0}, reads)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return None


def contract_snapshot(project, submission, snapshot, prepared, steps, evidence, reads, *, fresh_recipe):
    if (evidence['status'] != 'passed' or not reads or None in reads or not evidence['steps']
            or any(step['outcome'] != 'passed' for step in evidence['steps'])):
        return None
    rows = prepared['rows']
    api_calls = len(rows) * len(steps)
    if api_calls != len(evidence['steps']) or api_calls != prepared['case_calls']:
        return None
    identifiers = {}
    selected = prepared['selection']
    if 'template_version_id' in selected:
        sample = snapshot.get('sample', {})
        if sample.get('version_id') != selected['template_version_id']:
            return None
        identifiers = {'template_id': sample['template_id'], 'template_version_id': sample['version_id'],
                       'template_version': sample['version']}
        if 'dataset_id' in sample:
            identifiers['dataset_id'] = sample['dataset_id']
    elif 'dataset_id' in selected:
        identifiers = {'dataset_id': selected['dataset_id']}
    costs = {'api': api_calls, 'prepare': 0, 'health': 1}
    revision = snapshot['contract']
    source = {'submission_id': submission.pk, 'requested_sha': submission.requested_sha, 'actual_sha': submission.actual_sha,
              'contract_revision_id': revision['id'], 'contract_version': revision['version'],
              'contract_digest': revision['digest'], 'upstream_lease_state': 'held_at_execution'}
    if 'recipe_id' in selected:
        from apps.test_mgmt.factory_models import FactoryRun

        recipe = FactoryRun.objects.filter(project=project, pk=prepared.get('recipe_run_id'),
                                           recipe_id=selected['recipe_id'], submission_id=submission.pk,
                                           environment_id=submission.environment_id, actual_sha=submission.actual_sha,
                                           status='ready').first()
        if not fresh_recipe or not recipe or recipe.progress.keys() != {r['row_id'] for r in rows}:
            return None
        # A recovered send may have cost a second verification request. Never guess its cost.
        for progress in recipe.progress.values():
            if not progress or any(s.get('state') != 'done' or s.get('attempts') != 1 or 'first_failure' in s
                                   for s in progress.values()):
                return None
            costs['prepare'] += len(progress)
        source['recipe'] = {k: snapshot['recipe'][k] for k in ('id', 'version', 'run_id')}
    if costs['prepare'] != prepared['prepare_calls']:
        return None
    return freeze(project.pk, submission.environment_id, submission.access_url, source,
                  sample_evidence(rows, identifiers), costs, reads)
