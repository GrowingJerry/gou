"""Public sample evidence; never a source of replay inputs."""

import re
from copy import deepcopy

from apps.test_mgmt.factory_samples import SENSITIVE, legacy_rows

from .perf_inputs import sample_evidence


def manual_sample_manifest(dataset):
    """Describe the selected rows, including those skipped after an unconfirmed write."""
    rows = legacy_rows(dataset) if dataset is not None else [{'row_id': 'default', 'values': {}}]
    return sample_evidence(rows, {'dataset_id': dataset.pk if dataset is not None else None})


def _public_items(fields):
    if isinstance(fields, dict):
        for name, value in fields.items():
            if isinstance(name, str) and not SENSITIVE.search(name):
                yield name, value


def masked_inputs(values):
    return {name: '[已隐藏]' for name, _ in _public_items(values)}


_MASKED_OUTPUT = re.compile(r'\*{3}(?:[A-Za-z0-9_-]{4})?')
_ROW_METADATA = ('row_id', 'input_fingerprint', 'intent', 'expected', 'missing_fields', 'invalid_fields')
_DATA_REFS = ('dataset_id', 'template_version_id', 'recipe_id', 'recipe_run_id')


def _public_row(row):
    if not isinstance(row, dict):
        return {}  # Keep subsequent row ordinals aligned with the stored step results.
    result = {key: row[key] for key in _ROW_METADATA if key in row}
    if 'inputs' in row:
        result['inputs'] = masked_inputs(row['inputs'])
    if 'outputs' in row:
        result['outputs'] = {
            key: value if isinstance(value, str) and _MASKED_OUTPUT.fullmatch(value) else '***'
            for key, value in _public_items(row['outputs'])
        }
    return result


def public_report_summary(summary):
    """Return detached JSON for a reader. Only contract sample evidence is re-projected."""
    public = deepcopy(summary)
    if not isinstance(public, dict) or public.get('workflow') != 'contract':
        return public
    data = public.pop('data', None)
    if isinstance(data, dict):
        public['data'] = {key: data[key] for key in _DATA_REFS if key in data}
        if isinstance(data.get('rows'), list):
            public['data']['rows'] = [_public_row(row) for row in data['rows']]
    return public
