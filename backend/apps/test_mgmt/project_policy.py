from .models import PmState


def project_policy(project):
    if 'pm_state' in project._state.fields_cache:
        cached = project._state.fields_cache['pm_state']
        state = cached.state if cached else None
    else:
        state = PmState.objects.filter(project=project).values_list('state', flat=True).first()
    detail = (state or {}).get('project', {})
    return detail.get('classification') == 'CONTROLLED', bool(detail.get('archived'))


def business_projects(queryset):
    controlled = PmState.objects.filter(state__project__classification='CONTROLLED').values('project_id')
    return queryset.exclude(pk__in=controlled)
