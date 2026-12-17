"""PM read projections. Never dispatch a workflow command against a projected model."""

import re
from collections import defaultdict
from functools import cached_property

from django.contrib.auth import get_user_model

from apps.core.accounts import is_supervisor


def user_ref(pk):
    return f'user-{pk}'


def label(user):
    return user.get_full_name() or user.get_username()


class AccountNames:
    @cached_property
    def aliases(self):
        # Include disabled and non-member accounts: dropping one must not turn a
        # historical homonym into evidence that the other account owned the work.
        aliases = defaultdict(set)
        for pk, login, first, last in get_user_model().objects.values_list('pk', 'username', 'first_name', 'last_name'):
            for alias in (login, f'{first} {last}'.strip()):
                if alias:
                    aliases[alias.strip().casefold()].add(user_ref(pk))
        return aliases


class TaskOwners:
    def __init__(self, project, names=None, operator=None):
        self.project, self.names = project, names or AccountNames()
        self.operator = operator

    @cached_property
    def people(self):
        people = {user_ref(p.pk): p for p in [self.project.owner, *self.project.members.all()]}
        return people

    @cached_property
    def assignees(self):
        if not self.operator or not is_supervisor(self.operator):
            return self.people
        people = self.people.copy()
        people.update((user_ref(p.pk), p) for p in get_user_model().objects.filter(
            is_active=True, platform_account__isnull=False))
        return people

    def resolve(self, task, *, assigning=False):
        if 'ownerId' in task:
            raw = str(task['ownerId'])
            match = re.fullmatch(r'(?:user-)?([1-9][0-9]*)', raw)
            return user_ref(match[1]) if match else None
        alias = task.get('owner')
        if not isinstance(alias, str) or not alias.strip() or alias.strip() == '待分配':
            return None
        candidates = self.names.aliases.get(alias.strip().casefold(), set())
        if len(candidates) == 1:
            ref = next(iter(candidates))
            if ref in (self.assignees if assigning else self.people):
                return ref
        return None

    def related(self, row, uid):
        return row.get('createdBy') == uid or self.resolve(row) == uid

    def options(self):
        return [{'id': ref, 'name': label(p), 'username': p.username, 'external': ref not in self.people} for ref, p in self.assignees.items() if p.is_active]


def owns_pm_task(user, project, task):
    """Identity check for PM/task-linked work logs; callers also enforce project write access."""
    ref = task.get('ownerId')
    if ref:
        return str(ref) == user_ref(user.pk)
    return TaskOwners(project, operator=None).resolve(task) == user_ref(user.pk)


def pick(row, fields):
    return {key: row[key] for key in fields.split() if key in row}


TASK = 'id title owner due stageId status startedAt completedAt evidence verifiedBy createdAt createdBy contributors submittedBy'
CONTEXT = 'id name code classification lifecycle paused start end registeredAt lead leadId'
STAGE = 'id projectId key name status applicable cycle start end'
CASE = 'id code title precondition source steps expected status version revision'
AUDIT = 'id commandId at actor role projectId stageId objectId action type'


def task_progress(tasks, done_status='DONE'):
    total = len(tasks)
    done = sum(t.get('status') == done_status for t in tasks)
    return {'total': total, 'done': done, 'percent': (100 * done + total // 2) // total if total else None}


def task_scope(task, stages):
    stage_id = task.get('stageId')
    stage = stages.get(stage_id)
    return stage, not stage_id or bool(stage and stage.get('applicable', True))


def task_submitter(task):
    contributors = task.get('contributors') or []
    return task.get('submittedBy') or (contributors[0] if len(contributors) == 1 else None)


def project_tasks(doc, owners, uid, team, role):
    stages = {s['id']: s for s in doc.get('stages', [])}
    for task in doc.get('tasks', []):
        ref = owners.resolve(task)
        contributors = task.get('contributors') or []
        submitter = task_submitter(task)
        if not team and ref != uid and not (task.get('status') == 'IN_REVIEW' and submitter == uid):
            continue
        stage, applicable = task_scope(task, stages)
        active = applicable and not doc.get('archived')
        pending = bool(active and task.get('status') == 'IN_REVIEW' and (stage or {}).get('status') != 'COMPLETED')
        yield dict(pick(task, TASK), ownerId=ref, applicable=applicable, reviewPending=pending,
                   canRecord=bool(active and role != 'VIEWER' and ref == uid),
                   canWithdraw=pending and role != 'VIEWER' and submitter == uid,
                   canReview=pending and role == 'SUPERVISOR' and uid not in (ref, submitter) and uid not in contributors)


def personal_stage(stage, uid, owners):
    # Keep shared execution inputs (including frozen case versions), not a peer's
    # evidence, prior results, approvals or untyped history embedded inside them.
    projected = pick(stage, STAGE + ' owner scope source contract requirement prototype location safeguards '
                     'configVersion inputRevision actualStart actualEnd dependencies')
    for key, fields in {
        'checks': 'metric contract description requirement prototype status missingReason revision',
        'issues': 'title checkId kind contract metric requirement prototype missingReason raisedBy raisedAt owner due status',
        'defects': 'title severity owner caseId steps evidence discoveredBuild batchId status',
        'impacts': 'title reason sourceType requester sourceReference status revision',
    }.items():
        projected[key] = []
        for row in stage[key]:
            authored = row.get('createdBy') == uid
            if not owners.related(row, uid):
                continue
            entry = dict(pick(row, 'id createdAt ' + fields), history=[])
            if authored:
                entry.update(pick(row, 'createdBy attachmentId attachmentName'))
            else:
                entry.pop('evidence', None)
            projected[key].append(entry)
    projected['docs'] = []
    for d in stage['docs']:
        document = pick(d, 'type label status version requiredVersion documentId sourceRef sourceRevision '
                           'sourceRevisionId sourceLabel template cycle batchId')
        opinions = [pick(i, 'id text owner status') for i in d['opinions'] if owners.related(i, uid)]
        projected['docs'].append(dict(document, history=[], opinions=opinions, contributors=[]))
    projected['cases'] = [dict(pick(c, CASE), history=[], contributors=[]) for c in stage['cases']]
    projected['batches'] = []
    for b in stage['batches']:
        batch = pick(b, 'id code build baseline environment cycle status createdAt inputRevision')
        if b.get('createdBy') == uid:
            batch.update(pick(b, 'attachmentId attachmentName deliveryEvidence'))
        batch['cases'] = [pick(c, CASE) for c in b['cases']]
        batch['docs'] = [pick(d, 'type documentId version') for d in b.get('docs', [])]
        batch['results'] = {cid: pick(r, 'result actual evidence actor actorId at attachmentId caseVersion')
                            for cid, r in b['results'].items() if r.get('actorId') == uid}
        projected['batches'].append(batch)
    ext = stage['external']
    projected['external'] = pick(ext, 'organization contact scope planned')
    if ext.get('contributors') == [uid]:
        projected['external'].update(pick(ext, 'handover report conclusion verified'))
    projected['external']['items'] = [pick(i, 'id title kind owner due status') for i in ext['items'] if owners.related(i, uid)]
    projected['history'] = []
    return projected


def project_view(doc, owners, uid, team, role, revision):
    if doc['classification'] == 'CONTROLLED':
        return dict(pick(doc, 'id name code classification'), stages=[], tasks=[], revision=0)
    tasks = list(project_tasks(doc, owners, uid, team, role))
    if role == 'VIEWER' or not team:
        projected = pick(doc, CONTEXT)
        projected['archived'] = pick(doc['archived'], 'at') if doc.get('archived') else None
        if role == 'VIEWER':
            projected['stages'] = [pick(s, STAGE) for s in doc['stages']]
        else:
            projected.update(pick(doc, 'description basis knownAt knownEvidence chief product technical tester'))
            projected['stages'] = [personal_stage(s, uid, owners) for s in doc['stages']]
    else:
        projected = dict(doc)
    if role in {'SUPERVISOR', 'TESTER'}:
        projected['assignees'] = owners.options()
    return dict(projected, tasks=tasks, taskProgress=task_progress([t for t in tasks if t['applicable']]),
                revision=0 if role == 'VIEWER' else revision)


def audit_view(receipt, team, role, uid, task_ids):
    audit = receipt.audit
    if team and role != 'VIEWER':
        return audit
    if audit.get('type') in ('TASK_CREATE', 'TASK_ACTION'):
        target = f'{receipt.request_id}-object' if audit['type'] == 'TASK_CREATE' else audit.get('objectId')
        if target not in task_ids:
            return None
    elif role == 'VIEWER' or receipt.actor_id != uid:
        return None
    # Even one's own before/after image may contain an entire legacy project.
    return pick(audit, AUDIT)
